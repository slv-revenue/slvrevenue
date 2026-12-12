"""API, isolamento entre clientes (RLS), demanda (sandbox/CSV/pickup), questionário e fila."""

from datetime import timedelta
from decimal import Decimal

from sqlalchemy import func, select, text

from app.db import TenantContext, session_scope
from app.demand import pickup, sync
from app.integrations.demand.base import RateChange
from app.integrations.demand.sandbox import SandboxChannel, preco_justo
from app.jobs import queue
from app.jobs.routine import hoje_local
from app.models import DailyOTB, Hotel, Job, ReservationEvent, Role, Tenant
from tests.conftest import HOJE, criar_usuario, sys_session


def _auth(t):
    return {"Authorization": f"Bearer {t}"}


# ------------------------------------------------------------------ isolamento
def test_rls_dono_nao_ve_outro_cliente(cenario, client):
    with sys_session() as s:
        tb = Tenant(nome="Cliente B")
        s.add(tb)
        s.flush()
        tb_id = tb.id
    dono_a = criar_usuario(Role.owner, cenario["tenant_id"])
    dono_b = criar_usuario(Role.owner, tb_id)
    sup = criar_usuario(Role.supervisor, None)
    h = cenario["hotel_id"]
    assert client.get(f"/hotels/{h}", headers=_auth(dono_a)).status_code == 200
    assert client.get(f"/hotels/{h}", headers=_auth(dono_b)).status_code == 404
    assert client.get("/hotels", headers=_auth(dono_b)).json() == []
    assert len(client.get("/hotels", headers=_auth(sup)).json()) == 1
    # mesmo com SQL direto, o banco não devolve linhas de outro tenant
    with session_scope(TenantContext(tb_id)) as s:
        assert s.scalar(select(func.count()).select_from(Hotel)) == 0
        assert s.execute(text("select count(*) from compset_member")).scalar() == 0
    # e não deixa gravar em nome de outro tenant
    import pytest
    from sqlalchemy.exc import ProgrammingError
    with pytest.raises(ProgrammingError):
        with session_scope(TenantContext(tb_id)) as s:
            s.add(Hotel(tenant_id=cenario["tenant_id"], city_id=cenario["city_id"], nome="invasor", quartos=1))
            s.flush()


def test_sem_token_e_permissoes(cenario, client):
    assert client.get("/hotels").status_code == 401
    dono = criar_usuario(Role.owner, cenario["tenant_id"])
    assert client.get("/usage/searches", headers=_auth(dono)).status_code == 403
    r = client.post("/cities", json={"nome": "X", "uf": "XX"}, headers=_auth(dono))
    assert r.status_code == 403


def test_fluxo_api_calendario(cenario, client):
    from tests.test_market import FakeSource, _tokens
    from app.jobs.routine import rodar_mercado
    toks = _tokens(cenario)
    hoje = hoje_local()
    with sys_session() as s:
        rodar_mercado(s, cenario["city_id"], hoje, source=FakeSource(hoje, {t: 400 for t in toks}))
        sync.aquecer_sandbox(s, s.get(Hotel, cenario["hotel_id"]), hoje, 30)
    dono = criar_usuario(Role.owner, cenario["tenant_id"])
    h = cenario["hotel_id"]
    cal = client.get(f"/hotels/{h}/calendar", params={"mes": f"{hoje:%Y-%m}"}, headers=_auth(dono)).json()
    dia = next(x for x in cal["dias"] if x["data"] == hoje.isoformat())
    assert float(dia["compset_media_ponderada"]) == 400.0
    assert dia["posicao"] in ("mais_caro", "alinhado", "mais_barato")
    assert dia["minha_tarifa"] is not None and dia["ocupacao_pct"] is not None
    det = client.get(f"/hotels/{h}/calendar/{hoje.isoformat()}", headers=_auth(dono)).json()
    assert len(det["concorrentes"]) == 5
    assert abs(sum(c["peso_efetivo"] for c in det["concorrentes"]) - 1) < 1e-3
    hist = client.get(f"/hotels/{h}/market/history/{(hoje + timedelta(days=3)).isoformat()}", headers=_auth(dono))
    assert hist.status_code == 200 and len(hist.json()["curva_compset"]) == 1


def test_limites_validados_e_auditados(cenario, client):
    dono = criar_usuario(Role.owner, cenario["tenant_id"])
    h = cenario["hotel_id"]
    r = client.post(f"/hotels/{h}/limits", json={"piso": 500, "teto": 300}, headers=_auth(dono))
    assert r.status_code == 422
    r = client.post(f"/hotels/{h}/limits", json={"piso": 250, "teto": 900, "max_var_dia_pct": 15}, headers=_auth(dono))
    assert r.status_code == 201
    with sys_session() as s:
        n = s.execute(text("select count(*) from audit_log where entidade='hotel_limits'")).scalar()
    assert n == 1


# ------------------------------------------------------------------ demanda
def test_sandbox_reage_ao_preco(cenario):
    """Preço muito acima do justo vende menos (elasticidade do CM simulado)."""
    vendidos = {}
    for fator in (Decimal("1.0"), Decimal("1.6")):
        with sys_session() as s:
            s.execute(text("delete from reservation_event; delete from sandbox_rate; delete from sandbox_state"))
            h = s.get(Hotel, cenario["hotel_id"])
            sb = SandboxChannel(s)
            sb.inicializar(h, HOJE, 0)
            datas = [HOJE + timedelta(days=i) for i in range(1, 60)]
            sb.push(h, [RateChange("STD", "BAR", d, preco_justo(sb.preco_base, d) * fator) for d in datas])
            sb.avancar_ate(h, HOJE + timedelta(days=30))
            vendidos[fator] = s.scalar(select(func.count()).select_from(ReservationEvent)
                                       .where(ReservationEvent.tipo == "create"))
    assert vendidos[Decimal("1.6")] < vendidos[Decimal("1.0")] * 0.7


def test_sandbox_push_guarda_anterior_para_desfazer(cenario):
    with sys_session() as s:
        h = s.get(Hotel, cenario["hotel_id"])
        sb = SandboxChannel(s)
        sb.inicializar(h, HOJE, 0)
        d = HOJE + timedelta(days=3)
        r = sb.push(h, [RateChange("STD", "BAR", d, Decimal("999"), min_los=2)])
        assert r.ok and r.anteriores[0].preco == preco_justo(sb.preco_base, d)
        atual = [x for x in sb.current_rates(h, d, d)][0]
        assert atual.preco == Decimal("999") and atual.min_los == 2


def test_aquecimento_e_pickup(cenario):
    with sys_session() as s:
        h = s.get(Hotel, cenario["hotel_id"])
        r = sync.aquecer_sandbox(s, h, HOJE, 70)
    assert r["fotos_otb"] == 70
    with sys_session() as s:
        alvo = HOJE + timedelta(days=7)
        pk = pickup.calcular(s, cenario["hotel_id"], [alvo], HOJE)[alvo]
    assert pk.pickup is not None and pk.amostras == 8 and pk.padrao is not None


def test_pickup_calculo_exato(cenario):
    hid, tid = cenario["hotel_id"], cenario["tenant_id"]
    alvo = HOJE + timedelta(days=10)
    with sys_session() as s:
        def foto(stay, snap, vend):
            s.add(DailyOTB(tenant_id=tid, hotel_id=hid, stay_date=stay, snapshot_date=snap, quartos_vendidos=vend,
                           receita=Decimal(vend * 400), quartos_disponiveis=50, fonte="teste"))
        foto(alvo, HOJE, 30)
        foto(alvo, HOJE - timedelta(days=7), 18)  # pickup 12
        for k in range(1, 9):  # padrão: pickup 8 nas semanas anteriores
            foto(alvo - timedelta(weeks=k), HOJE - timedelta(weeks=k), 20)
            foto(alvo - timedelta(weeks=k), HOJE - timedelta(weeks=k, days=7), 12)
    with sys_session() as s:
        pk = pickup.calcular(s, hid, [alvo], HOJE)[alvo]
    assert (pk.pickup, pk.padrao, pk.desvio_pct, pk.amostras) == (12, 8.0, 50.0, 8)


def test_importar_csv(cenario, client):
    dono = criar_usuario(Role.owner, cenario["tenant_id"])
    csv = ("data_estadia;quartos_vendidos;receita;quartos_disponiveis;tarifa\n"
           "10/03/2026;30;12.000,00;50;400,00\n"
           "2026-03-11;abc;1;50;\n")
    r = client.post(f"/hotels/{cenario['hotel_id']}/import/otb", files={"arquivo": ("otb.csv", csv)},
                    headers=_auth(dono)).json()
    assert r["importadas"] == 1 and len(r["erros"]) == 1
    with sys_session() as s:
        o = s.scalar(select(DailyOTB))
    assert o.quartos_vendidos == 30 and o.receita == Decimal("12000.00")


# ------------------------------------------------------------------ questionário
def test_questionario_valida_e_versiona(cenario, client):
    sup = criar_usuario(Role.supervisor, None)
    dono = criar_usuario(Role.owner, cenario["tenant_id"])
    resp = {"esp.comp.normalizacao": [{"item": "café", "valor": 40}]}
    r = client.put("/knowledge/answers", json={"city_id": str(cenario["city_id"]), "respostas": resp}, headers=_auth(dono))
    assert r.status_code == 403  # mercado é do especialista
    for _ in range(2):
        r = client.put("/knowledge/answers", json={"city_id": str(cenario["city_id"]), "respostas": resp}, headers=_auth(sup))
        assert r.status_code == 200
    assert r.json()["gravadas"][0]["versao"] == 2
    ruim = client.put("/knowledge/answers", json={"hotel_id": str(cenario["hotel_id"]),
                                                  "respostas": {"dono.lim.autonomia": "faz tudo"}}, headers=_auth(dono))
    assert ruim.status_code == 422
    ok = client.put("/knowledge/answers", json={"hotel_id": str(cenario["hotel_id"]),
                                                "respostas": {"dono.lim.autonomia": "só sugere"}}, headers=_auth(dono))
    assert ok.status_code == 200
    vig = client.get("/knowledge/answers", params={"hotel_id": str(cenario["hotel_id"])}, headers=_auth(dono)).json()
    # o hotel enxerga as próprias respostas e as de mercado da cidade
    assert vig["dono.lim.autonomia"]["valor"] == "só sugere"
    assert vig["esp.comp.normalizacao"]["versao"] == 2


# ------------------------------------------------------------------ fila
def test_fila_retentativa_e_dead(cenario):
    chamadas = {"n": 0}

    @queue.handler("teste_falha")
    def _falha(s, args):
        chamadas["n"] += 1
        raise RuntimeError("provedor fora do ar")

    with sys_session() as s:
        jid = queue.enfileirar(s, "teste_falha", {}, chave_unica="x", max_tentativas=2)
        assert queue.enfileirar(s, "teste_falha", {}, chave_unica="x") is None  # não duplica
    assert queue.executar_um()
    with sys_session() as s:
        j = s.get(Job, jid)
        assert j.status == "queued" and j.tentativas == 1 and "fora do ar" in j.erro
        j.executar_apos = j.criado_em  # pula a espera
    assert queue.executar_um()
    with sys_session() as s:
        assert s.get(Job, jid).status == "dead"
    assert chamadas["n"] == 2


def test_rotina_diaria_ponta_a_ponta(cenario):
    import app.jobs.routine  # noqa: F401
    with sys_session() as s:
        queue.enfileirar(s, "rotina_diaria", {"data": hoje_local().isoformat()})
    with sys_session() as s:
        h = s.get(Hotel, cenario["hotel_id"])
        SandboxChannel(s).inicializar(h, hoje_local(), 5)
    assert queue.drenar() == 3  # rotina + mercado da cidade + demanda do hotel
    with sys_session() as s:
        assert s.scalar(select(func.count()).select_from(Job).where(Job.status != "done")) == 0
        assert s.scalar(select(func.count()).select_from(DailyOTB)) > 0

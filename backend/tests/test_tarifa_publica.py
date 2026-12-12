"""Tarifa pública do próprio hotel (coletada com o compset) e fonte de cada preço."""

from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select

from app.demand import sync
from app.integrations.rates.base import Engine
from app.jobs.routine import hoje_local, rodar_mercado
from app.config import get_settings
from app.market import collection, compset, tarifa_propria
from app.models import AuditLog, CompsetMember, Hotel, HotelRate, RateSnapshot, RawFetch, Role
from tests.conftest import HOJE, criar_usuario, sys_session
from tests.test_market import FakeSource, _tokens

TOKEN_PROPRIO = "tok-urban"


def _auth(t):
    return {"Authorization": f"Bearer {t}"}


def _vincular(cen, cafe=None, reemb=None):
    with sys_session() as s:
        r = tarifa_propria.vincular(s, s.get(Hotel, cen["hotel_id"]), TOKEN_PROPRIO, "URBAN", cafe, reemb)
        return r["id"]


def _precos(cen, proprio=350):
    return {**{t: 400 for t in _tokens(cen)}, TOKEN_PROPRIO: proprio}


def test_coleta_inclui_proprio_hotel_com_uma_busca(cenario):
    pid = _vincular(cenario)
    src = FakeSource(HOJE, _precos(cenario))
    with sys_session() as s:
        r = rodar_mercado(s, cenario["city_id"], HOJE, source=src)
    cal = [c for c in src.chamadas if c[0] == Engine.CALENDAR]
    assert len(cal) == 6 and (Engine.CALENDAR, TOKEN_PROPRIO, None) in cal  # 5 concorrentes + o próprio
    assert r["buscas_tarifa_propria"] == 1 and r["buscas_calendario"] == 5
    with sys_session() as s:
        raw = s.scalar(select(RawFetch).where(RawFetch.competitor_id == pid))
        assert raw.motivo == "calendar_proprio" and raw.payload  # bruto guardado como qualquer coleta
        snap = s.get(RateSnapshot, (pid, HOJE, HOJE))
        assert snap.preco_bruto == Decimal("350")
        # a tarifa do próprio hotel não entra na média do compset
        c = compset.calcular(s, s.get(Hotel, cenario["hotel_id"]), HOJE, HOJE, ate=HOJE)[HOJE]
        assert c.media_ponderada == Decimal("400.00") and c.n_validos == 5
    with sys_session() as s:  # mesmo dia: não busca de novo
        rodar_mercado(s, cenario["city_id"], HOJE, source=src)
    assert len([c for c in src.chamadas if c[0] == Engine.CALENDAR]) == 6


def test_proprio_cadastrado_no_compset_fica_fora_da_media(cenario):
    pid = _vincular(cenario)
    with sys_session() as s:
        h = s.get(Hotel, cenario["hotel_id"])
        s.add(CompsetMember(tenant_id=h.tenant_id, hotel_id=h.id, competitor_id=pid, peso_manual=5))
    with sys_session() as s:
        rodar_mercado(s, cenario["city_id"], HOJE, source=FakeSource(HOJE, _precos(cenario, proprio=100)))
    with sys_session() as s:
        c = compset.calcular(s, s.get(Hotel, cenario["hotel_id"]), HOJE, HOJE, ate=HOJE)[HOJE]
        assert pid not in {ln.competitor_id for ln in c.linhas}
        assert c.media_ponderada == Decimal("400.00")


def test_sem_busca_de_esgotado_para_o_proprio_hotel(cenario):
    pid = _vincular(cenario)
    d2 = HOJE + timedelta(days=1)
    alvo = HOJE + timedelta(days=5)
    with sys_session() as s:
        rodar_mercado(s, cenario["city_id"], HOJE, source=FakeSource(HOJE, _precos(cenario)))
    src2 = FakeSource(d2, _precos(cenario), esgotadas={TOKEN_PROPRIO: {alvo}})
    with sys_session() as s:
        r = rodar_mercado(s, cenario["city_id"], d2, source=src2)
    assert r["buscas_confirmacao"] == 0
    # (a calibração mensal do próprio hotel pode rodar; a confirmação de esgotado, não)
    assert (Engine.DETAIL, TOKEN_PROPRIO, alvo.isoformat()) not in src2.chamadas
    with sys_session() as s:
        assert s.get(RateSnapshot, (pid, alvo, d2)).status_disponibilidade == "ausente"
        pub = tarifa_propria.tarifas_publicas(s, s.get(Hotel, cenario["hotel_id"]), alvo, alvo, d2)[alvo]
        assert pub["status"] == "ausente" and pub["preco"] is None


def test_proprio_tem_prioridade_de_principal(cenario):
    pid = _vincular(cenario)
    with sys_session() as s:
        plano = collection.planejar_rotina(s, get_settings(), "fake", cenario["city_id"], HOJE)
    cal = [i for i in plano.itens if i.engine == Engine.CALENDAR]
    # principais primeiro (Concorrente 0 e o próprio hotel), coletados todo dia mesmo com orçamento apertado
    assert [i.motivo for i in cal].count("calendar_proprio") == 1
    assert pid in {i.competitor_id for i in cal[:2]}


def test_calendario_mostra_fonte_da_tarifa(cenario, client):
    hoje = hoje_local()
    with sys_session() as s:
        s.get(Hotel, cenario["hotel_id"]).demand_source = "csv"  # sem channel manager
    _vincular(cenario, cafe=False, reemb=True)  # menor tarifa pública sem café
    with sys_session() as s:
        rodar_mercado(s, cenario["city_id"], hoje, source=FakeSource(hoje, _precos(cenario)))
    dono = criar_usuario(Role.owner, cenario["tenant_id"])
    h = cenario["hotel_id"]

    # 1) só a tarifa pública: ela vira "minha tarifa", com a fonte
    cal = client.get(f"/hotels/{h}/calendar", params={"mes": f"{hoje:%Y-%m}"}, headers=_auth(dono)).json()
    dia = next(x for x in cal["dias"] if x["data"] == hoje.isoformat())
    assert float(dia["minha_tarifa"]) == 350.0
    assert float(dia["minha_tarifa_base_mercado"]) == 390.0  # + café do mercado (R$ 40)
    assert dia["minha_tarifa_fonte"]["tipo"] == "google_hotels"
    assert dia["minha_tarifa_fonte"]["coleta_dia"] == hoje.isoformat()
    assert dia["posicao"] == "alinhado" and dia["diferenca_pct"] == -2.5
    assert dia["ocupacao_pct"] is None and dia["pickup_7d"] is None  # vendas continuam dependendo de reservas

    # 2) chega o CSV com a tarifa do hotel: ela passa a valer, a pública fica para conferir paridade
    csv = ("data_estadia;quartos_vendidos;receita;quartos_disponiveis;tarifa\n"
           f"{hoje:%d/%m/%Y};30;12.000,00;50;420,00\n")
    assert client.post(f"/hotels/{h}/import/otb", files={"arquivo": ("otb.csv", csv)},
                       headers=_auth(dono)).json()["importadas"] == 1
    det = client.get(f"/hotels/{h}/calendar/{hoje.isoformat()}", headers=_auth(dono)).json()
    assert float(det["minha_tarifa"]) == 420.0
    assert det["minha_tarifa_fonte"]["tipo"] == "csv" and det["minha_tarifa_fonte"]["rotulo"] == "Importação CSV"
    fontes = det["fontes_minha_tarifa"]
    assert float(fontes["publica"]["preco"]) == 350.0 and fontes["publica"]["fonte"]["tipo"] == "google_hotels"
    assert float(fontes["channel_manager"]["preco"]) == 420.0
    assert fontes["publica_vs_cm_pct"] == -7.1  # 390 na base do mercado vs. 420
    assert len(det["concorrentes"]) == 5  # o próprio hotel não aparece como concorrente


def test_fonte_da_tarifa_do_channel_manager(cenario):
    with sys_session() as s:
        sync.aquecer_sandbox(s, s.get(Hotel, cenario["hotel_id"]), HOJE, 5)
    with sys_session() as s:
        fontes = set(s.scalars(select(HotelRate.fonte)))
        t = tarifa_propria.tarifas_cm(s, s.get(Hotel, cenario["hotel_id"]), HOJE, HOJE)[HOJE]
    assert fontes == {"sandbox"}
    assert t["tipo"] == "channel_manager" and t["rotulo"] == "Channel manager (sandbox)"


def test_api_vincular_e_desvincular(cenario, client):
    sup = criar_usuario(Role.supervisor, None)
    dono = criar_usuario(Role.owner, cenario["tenant_id"])
    h = cenario["hotel_id"]
    body = {"property_token": TOKEN_PROPRIO, "nome": "URBAN", "menor_tarifa_inclui_cafe": False}
    assert client.put(f"/hotels/{h}/public-rate", json=body, headers=_auth(dono)).status_code == 403
    r = client.put(f"/hotels/{h}/public-rate", json=body, headers=_auth(sup))
    assert r.status_code == 200 and r.json()["ja_existia"] is False
    pid = r.json()["propriedade_mercado_id"]
    assert client.get(f"/hotels/{h}", headers=_auth(dono)).json()["propriedade_mercado_id"] == pid
    # repetir reaproveita a mesma propriedade de mercado
    assert client.put(f"/hotels/{h}/public-rate", json=body, headers=_auth(sup)).json()["ja_existia"] is True
    assert client.delete(f"/hotels/{h}/public-rate", headers=_auth(sup)).status_code == 200
    assert client.get(f"/hotels/{h}", headers=_auth(dono)).json()["propriedade_mercado_id"] is None
    with sys_session() as s:
        acoes = [a.acao for a in s.scalars(select(AuditLog).where(AuditLog.entidade_id == str(h)))]
    assert acoes.count("vincular_tarifa_publica") == 2 and "desvincular_tarifa_publica" in acoes
    with sys_session() as s:  # desvinculado: não é mais coletado
        assert not collection.propriedades_proprias(s, cenario["city_id"])


def test_vincular_rejeita_outra_cidade(cenario, client):
    from app.models import City, CompetitorProperty
    with sys_session() as s:
        outra = City(nome="Goiânia", uf="GO")
        s.add(outra)
        s.flush()
        s.add(CompetitorProperty(city_id=outra.id, nome="X", property_token="tok-go"))
    sup = criar_usuario(Role.supervisor, None)
    r = client.put(f"/hotels/{cenario['hotel_id']}/public-rate", json={"property_token": "tok-go"}, headers=_auth(sup))
    assert r.status_code == 422


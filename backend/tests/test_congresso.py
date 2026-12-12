"""Agenda do Congresso: parsers (respostas reais gravadas), coleta, histórico e índice semanal."""

import json
from datetime import date, timedelta
from pathlib import Path

import httpx
from sqlalchemy import func, select

from app.integrations.legislativo import camara, senado
from app.integrations.legislativo.base import COMISSAO, DELIBERATIVA, NAO_DELIBERATIVA
from app.market import congresso
from app.models import AgendaLegislativa, RawFetch, Role
from tests.conftest import criar_usuario, sys_session

FIX = Path(__file__).parent / "fixtures" / "legislativo"


def _fx(nome: str) -> dict:
    return json.loads((FIX / f"{nome}.json").read_text(encoding="utf-8"))


def _transporte(chamadas: list[str]) -> httpx.MockTransport:
    def responder(req: httpx.Request) -> httpx.Response:
        chamadas.append(str(req.url))
        if "dadosabertos.camara" in req.url.host:
            return httpx.Response(200, json=_fx("camara_eventos"))
        if "/plenario/agenda/mes/" in req.url.path:
            return httpx.Response(200, json=_fx("senado_plenario"))
        if "/comissao/agenda/" in req.url.path:
            return httpx.Response(200, json=_fx("senado_comissoes"))
        return httpx.Response(404)
    return httpx.MockTransport(responder)


def test_parsers_com_respostas_reais():
    cd = camara.parse_eventos(_fx("camara_eventos"))
    assert {i.casa for i in cd} == {"CD"}
    delib = [i for i in cd if i.categoria == DELIBERATIVA]
    assert len(delib) == 3 and all(not i.cancelada for i in delib)
    assert any(i.categoria == COMISSAO and i.cancelada for i in cd)
    assert any(i.categoria == NAO_DELIBERATIVA for i in cd)  # sessão solene

    plen = senado.parse_plenario(_fx("senado_plenario"))
    d2 = [i for i in plen if i.data == date(2026, 12, 2) and i.categoria == DELIBERATIVA]
    assert len(d2) == 1 and not d2[0].cancelada
    d1 = [i for i in plen if i.data == date(2026, 12, 1) and i.categoria == DELIBERATIVA]
    assert d1[0].cancelada  # sessão cancelada não conta
    assert any(i.casa == "CN" for i in plen)  # sessão solene do Congresso

    com = senado.parse_comissoes(_fx("senado_comissoes"))
    assert len(com) == 10 and all(i.categoria == COMISSAO for i in com)
    assert sum(i.cancelada for i in com) == 1  # "Não Realizada"; "Suspensa" conta como realizada
    assert all(i.codigo_externo.startswith("com-") for i in com)


def test_objeto_unico_do_senado_vira_lista():
    p = _fx("senado_comissoes")
    p["AgendaReuniao"]["reunioes"]["reuniao"] = p["AgendaReuniao"]["reunioes"]["reuniao"][0]
    assert len(senado.parse_comissoes(p)) == 1


def test_coleta_grava_bruto_sem_custo_e_guarda_primeira_vez():
    chamadas: list[str] = []
    client = httpx.Client(transport=_transporte(chamadas))
    with sys_session() as s:
        r = congresso.coletar(s, date(2026, 12, 1), date(2026, 12, 31), date(2026, 11, 25), client=client)
    assert r["falhas"] == 0 and r["respostas"] == 3 and len(chamadas) == 3
    with sys_session() as s:
        raws = s.scalars(select(RawFetch).where(RawFetch.motivo == "legislativo")).all()
        assert len(raws) == 3 and all(x.cost_units == 0 for x in raws)
        n = s.scalar(select(func.count()).select_from(AgendaLegislativa))
        assert n > 20
    # segunda coleta, dias depois: não duplica e mantém a data em que o item apareceu primeiro
    with sys_session() as s:
        congresso.coletar(s, date(2026, 12, 1), date(2026, 12, 31), date(2026, 11, 28), client=client)
    with sys_session() as s:
        assert s.scalar(select(func.count()).select_from(AgendaLegislativa)) == n
        assert set(s.scalars(select(AgendaLegislativa.primeira_vez_visto)).all()) == {date(2026, 11, 25)}
        assert set(s.scalars(select(AgendaLegislativa.atualizado_em)).all()) == {date(2026, 11, 28)}
        rep = congresso.reprocessar(s)
        assert rep["respostas"] == 6
        assert s.scalar(select(func.count()).select_from(AgendaLegislativa)) == n


def test_falha_do_servico_e_registrada():
    client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(503, text="fora do ar")))
    with sys_session() as s:
        r = congresso.coletar(s, date(2026, 12, 1), date(2026, 12, 10), date(2026, 12, 1), client=client)
    assert r["falhas"] == r["respostas"] == 3


def test_meses_e_recesso():
    assert congresso.meses(date(2026, 12, 20), date(2027, 2, 3)) == [
        (date(2026, 12, 20), date(2026, 12, 31)), (date(2027, 1, 1), date(2027, 1, 31)),
        (date(2027, 2, 1), date(2027, 2, 3))]
    assert congresso.em_recesso(date(2026, 7, 18)) and not congresso.em_recesso(date(2026, 7, 17))
    assert congresso.em_recesso(date(2026, 12, 23)) and not congresso.em_recesso(date(2026, 12, 22))
    assert congresso.em_recesso(date(2027, 2, 1)) and not congresso.em_recesso(date(2027, 2, 2))


def _semana(s, seg: date, comissoes_cd: int, deliberativas: int, visto: date, prefixo: str) -> None:
    itens = []
    for k in range(comissoes_cd):
        itens.append(dict(casa="CD", codigo_externo=f"{prefixo}c{k}", data=seg + timedelta(days=1 + k % 3),
                          categoria=COMISSAO))
    for k in range(deliberativas):
        itens.append(dict(casa="SF", codigo_externo=f"{prefixo}d{k}", data=seg + timedelta(days=1 + k % 3),
                          categoria=DELIBERATIVA))
    for it in itens:
        s.add(AgendaLegislativa(**it, tipo_original="x", cancelada=False, primeira_vez_visto=visto,
                                atualizado_em=visto))
    # reunião cancelada nunca conta
    s.add(AgendaLegislativa(casa="CD", codigo_externo=f"{prefixo}x", data=seg + timedelta(days=1),
                            categoria=COMISSAO, tipo_original="x", cancelada=True, primeira_vez_visto=visto,
                            atualizado_em=visto))


def test_indice_semanal():
    hoje = date(2026, 6, 17)  # quarta
    with sys_session() as s:
        _semana(s, date(2026, 6, 1), 60, 5, date(2026, 5, 25), "a")   # forte
        _semana(s, date(2026, 6, 8), 25, 4, date(2026, 6, 1), "b")    # normal
        _semana(s, date(2026, 6, 15), 50, 4, date(2026, 6, 10), "c")  # semana atual, publicada até quinta
        _semana(s, date(2026, 5, 25), 0, 1, date(2026, 5, 20), "d")   # esvaziada
        _semana(s, date(2026, 5, 18), 2, 3, date(2026, 5, 12), "e")   # fraca (só plenário)
    with sys_session() as s:
        w = {x.inicio: x for x in congresso.semanas(s, date(2026, 5, 11), date(2026, 7, 26), hoje)}
    assert w[date(2026, 5, 11)].status == "sem_agenda"  # antes do início da coleta
    assert w[date(2026, 5, 18)].status == "fraca"
    assert w[date(2026, 5, 25)].status == "esvaziada"
    assert w[date(2026, 6, 1)].status == "forte"
    assert w[date(2026, 6, 1)].comissoes_camara == 60  # a cancelada ficou de fora
    assert w[date(2026, 6, 1)].antecedencia_mediana_dias == 9.0
    assert w[date(2026, 6, 8)].status == "normal"
    assert w[date(2026, 6, 15)].status == "parcial"  # sexta ainda sem agenda publicada
    assert w[date(2026, 6, 22)].status == "sem_agenda"
    assert w[date(2026, 7, 20)].status == "recesso"
    assert "reuniões de comissão" in w[date(2026, 6, 1)].explicacao


def test_recesso_vale_dia_a_dia():
    """Semana de 21/12: segunda e terça ainda têm sessão; a partir de 23/12 é recesso."""
    with sys_session() as s:
        _semana(s, date(2026, 12, 7), 50, 4, date(2026, 12, 1), "r")  # cobertura antes da semana
        s.add(AgendaLegislativa(casa="SF", codigo_externo="r22", data=date(2026, 12, 22), categoria=DELIBERATIVA,
                                tipo_original="x", cancelada=False, primeira_vez_visto=date(2026, 12, 10),
                                atualizado_em=date(2026, 12, 10)))
    with sys_session() as s:
        w = congresso.semanas(s, date(2026, 12, 21), date(2026, 12, 21), date(2027, 1, 10))[0]
        dias = congresso.por_dia(s, date(2026, 12, 21), date(2026, 12, 27), date(2027, 1, 10))
    assert w.status == "recesso"
    assert dias[date(2026, 12, 22)]["semana"] == "esvaziada"  # 1 sessão, nenhuma comissão
    assert dias[date(2026, 12, 23)]["semana"] == "recesso" and dias[date(2026, 12, 23)]["rotulo"] == "Recesso"


def test_calendario_e_api_mostram_congresso(cenario, client):
    # Semana fixa no passado, fora do recesso: o teste não depende da data em que roda
    # (com "semana passada" ele falhava de 23/12 a 1º/02 e na segunda quinzena de julho).
    seg = date(2026, 11, 9)
    with sys_session() as s:
        _semana(s, seg, 50, 4, seg - timedelta(days=7), "z")
    dono = criar_usuario(Role.owner, cenario["tenant_id"])
    h = cenario["hotel_id"]
    cal = client.get(f"/hotels/{h}/calendar", params={"mes": f"{seg + timedelta(days=1):%Y-%m}"},
                     headers={"Authorization": f"Bearer {dono}"}).json()
    dia = next(d for d in cal["dias"] if d["data"] == (seg + timedelta(days=1)).isoformat())
    assert dia["congresso"]["semana"] == "forte" and dia["congresso"]["comissoes_dia"] > 0
    r = client.get("/congresso/semanas", params={"de": seg.isoformat(), "ate": seg.isoformat()},
                   headers={"Authorization": f"Bearer {dono}"})
    assert r.status_code == 200 and r.json()[0]["status"] == "forte"


def test_resposta_que_nao_e_json_vira_falha_sem_derrubar_a_coleta():
    """Página de manutenção em HTML com status 200: registra a falha e segue para os outros serviços."""
    def responder(req: httpx.Request) -> httpx.Response:
        if "/comissao/agenda/" in req.url.path:
            return httpx.Response(200, text="<html>Em manutenção</html>")
        return httpx.Response(200, json=_fx("camara_eventos" if "camara" in req.url.host else "senado_plenario"))
    client = httpx.Client(transport=httpx.MockTransport(responder))
    with sys_session() as s:
        r = congresso.coletar(s, date(2026, 12, 1), date(2026, 12, 31), date(2026, 12, 1), client=client)
    assert r["respostas"] == 3 and r["falhas"] == 1 and r["itens"] > 0
    assert "não é JSON" in r["falhas_detalhe"][0]


def test_textos_longos_sao_cortados_ao_tamanho_das_colunas():
    p = _fx("senado_comissoes")
    p["AgendaReuniao"]["reunioes"]["reuniao"][0]["situacao"] = "S" * 200
    p["AgendaReuniao"]["reunioes"]["reuniao"][0]["colegiadoCriador"]["sigla"] = "X" * 80
    item = senado.parse_comissoes(p)[0]
    assert len(item.situacao) == 60 and len(item.orgao) == 40
    with sys_session() as s:
        assert congresso.gravar_itens(s, [item], None, date(2026, 12, 1)) == 1

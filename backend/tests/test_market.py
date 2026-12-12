"""Coleta, orçamento, normalização, esgotado, compset, histórico e reprocessamento."""

from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select

from app.config import get_settings
from app.integrations.rates.base import Engine, FetchRecord
from app.jobs.routine import reprocessar_bruto, rodar_mercado
from app.market import collection, compset, history, normalization
from app.models import CompetitorProperty, CompsetMember, Hotel, RateObservation, RateSnapshot, RawFetch
from tests.conftest import HOJE, sys_session


class FakeSource:
    """Fonte roteirizada: preço por (token, data) e datas esgotadas por token."""

    provider = "fake"

    def __init__(self, hoje: date, base: dict[str, float], esgotadas: dict[str, set[date]] | None = None,
                 horizonte: int = 30, override: dict[tuple[str, date], float] | None = None,
                 detalhe_reembolsavel: bool = True):
        self.hoje, self.base, self.esg = hoje, base, esgotadas or {}
        self.reembolsavel = detalhe_reembolsavel
        self.h, self.override, self.chamadas = horizonte, override or {}, []

    def request(self, engine, params):
        self.chamadas.append((engine, params.get("property_token"), params.get("check_in_date")))
        tok = params.get("property_token")
        if engine == Engine.CALENDAR:
            dias = [self.hoje + timedelta(days=i) for i in range(self.h)]
            entries = [{"date": d.isoformat(), "extracted_price": self.override.get((tok, d), self.base[tok])}
                       for d in dias if d not in self.esg.get(tok, set())]
            return FetchRecord(self.provider, engine, params, "ok", {"price_calendar": entries}, 200)
        d = date.fromisoformat(params["check_in_date"])
        if d in self.esg.get(tok, set()):
            return FetchRecord(self.provider, engine, params, "ok", {"prices": []}, 200)
        return FetchRecord(self.provider, engine, params, "ok", {"featured_prices": [{
            "source": "Site oficial", "official": True,
            "rooms": [{"name": "Standard com café da manhã", "rate_per_night": {"extracted_lowest": self.base[tok]},
                       "free_cancellation": self.reembolsavel}]}]}, 200)


def _tokens(cen):
    with sys_session() as s:
        return [s.get(CompetitorProperty, c).property_token for c in cen["competitors"]]


def test_coleta_uma_vez_por_dia_e_compartilhada(cenario):
    toks = _tokens(cenario)
    # um segundo hotel (outro cliente) com o mesmo compset não gera buscas extras
    with sys_session() as s:
        from app.models import Tenant
        t2 = Tenant(nome="Cliente B")
        s.add(t2)
        s.flush()
        h2 = Hotel(tenant_id=t2.id, city_id=cenario["city_id"], nome="Hotel B", quartos=30)
        s.add(h2)
        s.flush()
        for cid in cenario["competitors"]:
            s.add(CompsetMember(tenant_id=t2.id, hotel_id=h2.id, competitor_id=cid))
    src = FakeSource(HOJE, {t: 400 for t in toks})
    with sys_session() as s:
        rodar_mercado(s, cenario["city_id"], HOJE, source=src)
    cal = [c for c in src.chamadas if c[0] == Engine.CALENDAR]
    assert len(cal) == 5  # 5 concorrentes únicos, não 10
    with sys_session() as s:  # rodar de novo no mesmo dia não busca de novo o calendário
        rodar_mercado(s, cenario["city_id"], HOJE, source=src)
    assert len([c for c in src.chamadas if c[0] == Engine.CALENDAR]) == 5
    with sys_session() as s:
        assert s.scalar(select(func.count()).select_from(RawFetch)) == len(src.chamadas)  # todo bruto gravado


def test_orcamento_espaca_concorrentes_secundarios(cenario, monkeypatch):
    toks = _tokens(cenario)
    monkeypatch.setattr(get_settings(), "search_budget_month", 3 * 22)  # ~3 buscas/dia
    src = FakeSource(HOJE, {t: 400 for t in toks})
    with sys_session() as s:
        plano = collection.planejar_rotina(s, get_settings(), "fake", cenario["city_id"], HOJE)
    # primeiro dia: ninguém foi coletado ainda, então todos entram (o espaçamento vale a partir do 2º dia)
    assert len([i for i in plano.itens if i.motivo == "calendar_daily"]) == 5
    with sys_session() as s:
        collection.executar(s, src, plano)
        normalization.normalizar_dia(s, cenario["city_id"], HOJE)
    amanha = HOJE + timedelta(days=1)
    with sys_session() as s:
        plano = collection.planejar_rotina(s, get_settings(), "fake", cenario["city_id"], amanha)
    cal = [i for i in plano.itens if i.motivo == "calendar_daily"]
    assert plano.orcamento["intervalo_concorrentes_secundarios_dias"] > 1
    assert len(cal) == 1  # só o principal
    assert {a["motivo"] for a in plano.adiados} == {"intervalo"}


def test_normalizacao_cafe_e_nao_reembolsavel(cenario):
    toks = _tokens(cenario)
    with sys_session() as s:
        c = s.get(CompetitorProperty, cenario["competitors"][1])
        c.menor_tarifa_inclui_cafe = False
        c.menor_tarifa_reembolsavel = False
    src = FakeSource(HOJE, {t: 400 for t in toks})
    with sys_session() as s:
        plano = collection.planejar_rotina(s, get_settings(), "fake", cenario["city_id"], HOJE)
        plano.itens = [i for i in plano.itens if i.motivo == "calendar_daily"]  # sem calibração
        collection.executar(s, src, plano)
        normalization.normalizar_dia(s, cenario["city_id"], HOJE)
        sn = s.get(RateSnapshot, (cenario["competitors"][1], HOJE, HOJE))
    # (400 + 40 café) / (1 - 12%) = 500
    assert sn.preco_norm == Decimal("500.00")


def test_calibracao_atualiza_caracteristicas(cenario):
    toks = _tokens(cenario)
    src = FakeSource(HOJE, {t: 400 for t in toks}, detalhe_reembolsavel=False)
    with sys_session() as s:
        rodar_mercado(s, cenario["city_id"], HOJE, source=src)
    calibrados = [c for c in src.chamadas if c[0] == Engine.DETAIL]
    assert len(calibrados) == 2  # 1 concorrente por dia, 2 datas
    with sys_session() as s:
        c0 = s.get(CompetitorProperty, cenario["competitors"][0])  # principal é o primeiro
        assert c0.fator_calibrado_em is not None and c0.menor_tarifa_reembolsavel is False


def test_promocao_pontual_entra_com_alerta(cenario):
    toks = _tokens(cenario)
    promo_dia = HOJE + timedelta(days=7)
    src = FakeSource(HOJE, {t: 400 for t in toks}, override={(toks[2], promo_dia): 250})
    with sys_session() as s:
        rodar_mercado(s, cenario["city_id"], HOJE, source=src)
        sn = s.get(RateSnapshot, (cenario["competitors"][2], promo_dia, HOJE))
        assert sn.excluded_reason == "promo_pontual"
        h = s.get(Hotel, cenario["hotel_id"])
        dia = compset.calcular(s, h, promo_dia, promo_dia, HOJE)[promo_dia]
    # todos os preços retornados entram na média; a promoção só gera alerta
    assert dia.n_validos == 5 and dia.alertas >= 1
    assert {ln.nome: ln.alerta for ln in dia.linhas}["Concorrente 2"] == "promo_pontual"
    assert dia.media_ponderada < Decimal("400.00")


def test_esgotado_ausente_e_confirmado(cenario):
    toks = _tokens(cenario)
    alvo = HOJE + timedelta(days=5)
    with sys_session() as s:
        rodar_mercado(s, cenario["city_id"], HOJE, source=FakeSource(HOJE, {t: 400 for t in toks}))
    d2 = HOJE + timedelta(days=1)
    # no dia seguinte, os concorrentes 1 e 2 somem para a data-alvo; só o 1 está realmente esgotado
    src = FakeSource(d2, {t: 400 for t in toks}, esgotadas={toks[1]: {alvo}, toks[2]: set()})
    src_cal = FakeSource(d2, {t: 400 for t in toks}, esgotadas={toks[1]: {alvo}, toks[2]: {alvo}})

    class Misto:
        provider = "fake"
        chamadas = []

        def request(self, engine, params):
            self.chamadas.append(engine)
            return (src_cal if engine == Engine.CALENDAR else src).request(engine, params)

    m = Misto()
    with sys_session() as s:
        r = rodar_mercado(s, cenario["city_id"], d2, source=m)
    assert r["normalizacao"]["ausentes"] == 2 and r["buscas_confirmacao"] == 2
    with sys_session() as s:
        s1 = s.get(RateSnapshot, (cenario["competitors"][1], alvo, d2))
        s2 = s.get(RateSnapshot, (cenario["competitors"][2], alvo, d2))
        assert s1.status_disponibilidade == "esgotado_confirmado" and not s1.disponivel
        assert s2.status_disponibilidade == "ok" and s2.preco_norm is not None  # voltou pelo detalhe
        h = s.get(Hotel, cenario["hotel_id"])
        dia = compset.calcular(s, h, alvo, alvo, d2)[alvo]
    assert dia.peso_indisponivel_pct > 0
    # a ausência persiste nos dias seguintes (não "some" da série)
    d3 = d2 + timedelta(days=1)
    with sys_session() as s:
        r3 = rodar_mercado(s, cenario["city_id"], d3, source=FakeSource(d3, {t: 400 for t in toks},
                                                                         esgotadas={toks[1]: {alvo}}))
    assert r3["normalizacao"]["ausentes"] == 1


def test_atipico_no_compset(cenario):
    toks = _tokens(cenario)
    dias = [HOJE + timedelta(days=i) for i in range(30)]
    alvo = dias[10]
    over = {(toks[3], alvo): 900}  # +125% só numa data e só num concorrente
    src = FakeSource(HOJE, {t: 400 + 10 * i for i, t in enumerate(toks)}, override=over)
    with sys_session() as s:
        rodar_mercado(s, cenario["city_id"], HOJE, source=src)
        h = s.get(Hotel, cenario["hotel_id"])
        dia = compset.calcular(s, h, alvo, alvo, HOJE)[alvo]
    alertas = {ln.nome: ln.alerta for ln in dia.linhas}
    assert alertas["Concorrente 3"] == "atipico_compset"
    assert sum(1 for v in alertas.values() if v) == 1 and dia.alertas == 1
    assert dia.n_validos == 5  # o atípico continua na média


def test_historico_e_comparacao_ano_anterior(cenario):
    toks = _tokens(cenario)
    alvo = HOJE + timedelta(days=10)
    for k in range(3):
        d = HOJE + timedelta(days=k)
        with sys_session() as s:
            rodar_mercado(s, cenario["city_id"], d, source=FakeSource(d, {t: 400 + 20 * k for t in toks}))
    with sys_session() as s:
        h = s.get(Hotel, cenario["hotel_id"])
        curva = history.curva_compset(s, h, alvo)
        comp = history.comparar_ano_anterior(s, h, alvo, 10)
    assert [c["antecedencia"] for c in curva] == [10, 9, 8]
    assert [c["media_ponderada"] for c in curva] == [Decimal("400.00"), Decimal("420.00"), Decimal("440.00")]
    assert comp["ano_anterior"] is None  # sem histórico do ano anterior ainda


def test_reprocessar_sem_novas_buscas(cenario):
    toks = _tokens(cenario)
    src = FakeSource(HOJE, {t: 400 for t in toks})
    with sys_session() as s:
        rodar_mercado(s, cenario["city_id"], HOJE, source=src)
        n_obs = s.scalar(select(func.count()).select_from(RateObservation))
        n_raw = s.scalar(select(func.count()).select_from(RawFetch))
    with sys_session() as s:
        r = reprocessar_bruto(s, {"city_id": str(cenario["city_id"]), "de": HOJE.isoformat(), "ate": HOJE.isoformat()})
    with sys_session() as s:
        assert s.scalar(select(func.count()).select_from(RateObservation)) == n_obs
        assert s.scalar(select(func.count()).select_from(RawFetch)) == n_raw  # nenhuma busca nova
    assert r["respostas"] == n_raw


def test_rotina_paga_ignora_concorrentes_demo_e_manda_datas(cenario):
    with sys_session() as s:
        c = s.get(CompetitorProperty, cenario["competitors"][0])
        c.property_token = "demo-abc123"
    with sys_session() as s:
        pago = collection.planejar_rotina(s, get_settings(), "serpapi", cenario["city_id"], HOJE)
        simulado = collection.planejar_rotina(s, get_settings(), "simulated", cenario["city_id"], HOJE)
    cal = [i for i in pago.itens if i.motivo == "calendar_daily"]
    assert len(cal) == 4 and all(not i.params["property_token"].startswith("demo-") for i in cal)
    assert len([i for i in simulado.itens if i.motivo == "calendar_daily"]) == 5
    p = cal[0].params
    assert p["start_date"] == HOJE.isoformat()
    assert p["end_date"] == (HOJE + timedelta(days=get_settings().calendar_dias)).isoformat()


def test_atipico_contra_o_proprio_nivel_com_poucos_concorrentes(cenario):
    # data com só 2 concorrentes com preço, um deles a 5× o próprio nível (ex.: S4 a R$ 2.013):
    # entra na média, com alerta
    toks = _tokens(cenario)
    alvo = HOJE + timedelta(days=10)
    src = FakeSource(HOJE, {t: 400 for t in toks}, override={(toks[1], alvo): 2000},
                     esgotadas={t: {alvo} for t in toks[2:]})
    with sys_session() as s:
        collection.executar(s, src, collection.planejar_rotina(s, get_settings(), "fake", cenario["city_id"], HOJE))
        normalization.normalizar_dia(s, cenario["city_id"], HOJE)
        h = s.get(Hotel, cenario["hotel_id"])
        dia = compset.calcular(s, h, alvo, alvo, HOJE)[alvo]
    alertas = {ln.nome: ln.alerta for ln in dia.linhas}
    assert alertas["Concorrente 1"] == "atipico_proprio_nivel"
    assert dia.n_validos == 2 and dia.alertas == 1
    assert dia.media_ponderada > Decimal("1000")  # a média reflete o preço retornado


def test_mad_com_piso_nao_exclui_variacao_pequena(cenario):
    # 4 concorrentes quase idênticos ao próprio nível; um 8% acima não é atípico (antes: MAD ~0)
    toks = _tokens(cenario)[:4]
    alvo = HOJE + timedelta(days=10)
    src = FakeSource(HOJE, {t: 400 for t in _tokens(cenario)}, override={(toks[2], alvo): 432})
    with sys_session() as s:
        collection.executar(s, src, collection.planejar_rotina(s, get_settings(), "fake", cenario["city_id"], HOJE))
        normalization.normalizar_dia(s, cenario["city_id"], HOJE)
        h = s.get(Hotel, cenario["hotel_id"])
        dia = compset.calcular(s, h, alvo, alvo, HOJE)[alvo]
    assert not any(ln.alerta for ln in dia.linhas) and dia.alertas == 0

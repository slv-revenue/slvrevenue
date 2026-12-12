"""Compset com o preço de um site (Booking.com): rodízio de buscas de detalhe + fator nas demais datas."""

from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select

from app.cli import canal_compset
from app.config import get_settings
from app.integrations.rates.base import Engine, FetchRecord
from app.jobs.routine import rodar_mercado
from app.market import collection, compset
from app.models import AuditLog, City, Hotel, RawFetch, RateSnapshot
from tests.conftest import HOJE, sys_session
from tests.test_market import FakeSource, _tokens
from tests.test_tarifa_publica import TOKEN_PROPRIO, _precos, _vincular


class BookingSource(FakeSource):
    """Detalhe dos concorrentes com vários sites; `sem_booking` = tokens que o Google não lista na Booking."""

    def __init__(self, hoje, base, booking=440, sem_booking=frozenset()):
        super().__init__(hoje, base)
        self.booking, self.sem_booking = booking, sem_booking

    def request(self, engine, params):
        tok = params.get("property_token")
        if engine == Engine.DETAIL and tok != TOKEN_PROPRIO:
            self.chamadas.append((engine, tok, params.get("check_in_date")))
            prices = [{"source": "Expedia", "rate_per_night": {"extracted_lowest": self.base[tok]}}]
            if tok not in self.sem_booking:
                prices.append({"source": "Booking.com", "rate_per_night": {"extracted_lowest": self.booking},
                               "free_cancellation": True})
            return FetchRecord(self.provider, engine, params, "ok", {"prices": prices}, 200)
        return super().request(engine, params)


def _ligar(monkeypatch, canal="Booking.com"):
    monkeypatch.setattr(get_settings(), "canal_compset_datas_dia", 3)
    monkeypatch.setattr(get_settings(), "canal_compset_horizonte", 7)
    return canal_compset(canal)


def test_sem_canal_nao_ha_buscas_de_compset(cenario):
    with sys_session() as s:
        plano = collection.planejar_rotina(s, get_settings(), "fake", cenario["city_id"], HOJE)
    assert not [i for i in plano.itens if i.motivo == "canal_compset"]


def test_booking_no_rodizio_e_fator_nas_demais_datas(cenario, monkeypatch):
    pid = _vincular(cenario)  # o próprio hotel não entra no rodízio do compset
    r = _ligar(monkeypatch)
    assert r["canal_compset"] == "Booking.com"
    toks = _tokens(cenario)
    src = BookingSource(HOJE, _precos(cenario), sem_booking={toks[4]})
    with sys_session() as s:
        res = rodar_mercado(s, cenario["city_id"], HOJE, source=src)
    assert res["buscas_preco_compset"] == 15  # 5 concorrentes × 3 datas
    with sys_session() as s:
        assert not s.scalars(select(RawFetch).where(RawFetch.competitor_id == pid,
                                                    RawFetch.motivo == "canal_compset")).all()
        datas = sorted({x.params["check_in_date"] for x in s.scalars(
            select(RawFetch).where(RawFetch.motivo == "canal_compset"))})
        assert datas == [(HOJE + timedelta(days=i)).isoformat() for i in range(3)]
        c = cenario["competitors"]
        snap = {(x.competitor_id, x.stay_date): x for x in s.scalars(select(RateSnapshot).where(
            RateSnapshot.coleta_dia == HOJE))}
        # data buscada: preço da Booking
        assert snap[(c[0], HOJE)].origem_preco == "canal" and snap[(c[0], HOJE)].preco_bruto == Decimal("440.00")
        # fora do rodízio: menor preço (400) × fator aprendido (440/400 = 1,1)
        s10 = snap[(c[0], HOJE + timedelta(days=10))]
        assert s10.origem_preco == "fator" and s10.preco_bruto == Decimal("440.00")
        # o Google não lista a Booking para este concorrente: fica o menor preço, marcado
        assert snap[(c[4], HOJE)].origem_preco == "menor_preco" and snap[(c[4], HOJE)].preco_bruto == Decimal("400.00")
        # o próprio hotel mantém o menor preço do calendário
        assert snap[(pid, HOJE)].origem_preco is None
        dia = compset.calcular(s, s.get(Hotel, cenario["hotel_id"]), HOJE, HOJE, HOJE)[HOJE]
        assert {ln.origem for ln in dia.linhas} == {"canal", "menor_preco"}
        assert s.scalar(select(AuditLog).where(AuditLog.acao == "escolher_canal_compset")) is not None

    # no dia seguinte o rodízio segue para as datas ainda não buscadas
    d2 = HOJE + timedelta(days=1)
    with sys_session() as s:
        rodar_mercado(s, cenario["city_id"], d2, source=BookingSource(d2, _precos(cenario)))
        datas = sorted({date.fromisoformat(x.params["check_in_date"]) for x in s.scalars(
            select(RawFetch).where(RawFetch.motivo == "canal_compset", RawFetch.coleta_dia == d2))})
    assert datas == [HOJE + timedelta(days=i) for i in range(3, 6)]


def test_compset_respeita_o_ritmo_do_orcamento(cenario, monkeypatch):
    _ligar(monkeypatch)
    st = get_settings()
    monkeypatch.setattr(st, "search_budget_month", 300)  # ~10 buscas/dia de rotina até o fim do mês
    with sys_session() as s:
        plano = collection.planejar_rotina(s, st, "fake", cenario["city_id"], HOJE)
    cal = [i for i in plano.itens if i.engine == Engine.CALENDAR]
    comp = [i for i in plano.itens if i.motivo == "canal_compset"]
    assert len(cal) == 5  # o calendário de todos vem antes (o fator depende dele)
    assert 0 < len(comp) < 15 and plano.orcamento["datas_compset_cortadas"] == 15 - len(comp)
    # intercalado: a primeira data de cada concorrente antes da segunda de qualquer um
    assert len({i.competitor_id for i in comp[:5]}) == min(5, len(comp))


def test_desligar_volta_ao_menor_preco(cenario, monkeypatch):
    _ligar(monkeypatch)
    canal_compset(None)
    with sys_session() as s:
        assert s.get(City, cenario["city_id"]).canal_compset is None

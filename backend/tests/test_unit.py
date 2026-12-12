"""Testes sem banco: feriados, parser da SerpApi, adaptador HTTP."""

from datetime import date
from decimal import Decimal

import httpx

from app.integrations.events.holidays import feriados_df, pascoa
from app.integrations.rates.base import Engine
from app.integrations.rates.serpapi import SerpApiParser, SerpApiRateSource, _num
from app.market.events import _data_evento


def test_pascoa_e_moveis():
    assert pascoa(2026) == date(2026, 4, 5)
    assert pascoa(2027) == date(2027, 3, 28)
    f = {x.data: x for x in feriados_df(2026)}
    assert f[date(2026, 2, 16)].categoria == "ponto_facultativo"  # carnaval segunda
    assert f[date(2026, 4, 3)].nome == "Sexta-feira Santa"
    assert f[date(2026, 6, 4)].nome == "Corpus Christi"
    assert f[date(2026, 11, 30)].nome.startswith("Dia do Evangélico")


def test_emenda_de_feriado_na_terca():
    f = {x.data: x for x in feriados_df(2026)}
    # 21/04/2026 é terça → segunda 20/04 vira emenda
    assert date(2026, 4, 21).weekday() == 1
    assert f[date(2026, 4, 20)].categoria == "emenda"
    assert all(x.impacto_ocup_pct < 0 for x in f.values())  # em Brasília, feriado esvazia


def test_num_formatos():
    assert _num("R$ 1.234,56") == Decimal("1234.56")
    assert _num("$1,234.50") == Decimal("1234.50")
    assert _num(450) == Decimal("450.00")
    assert _num("—") is None
    assert _num(True) is None


def test_parse_calendar_formatos_tolerantes():
    p = SerpApiParser()
    a = {"price_calendar": [{"date": "2026-03-10", "extracted_price": 450},
                            {"date": "2026-03-11", "price": "R$ 480"}]}
    b = {"calendar": {"days": [{"check_in_date": "2026-03-10", "rate_per_night": {"extracted_lowest": 450.0,
                                                                                  "extracted_before_taxes_fees": 400}}]}}
    ra, rb = p.parse_calendar(a), p.parse_calendar(b)
    assert [(r.stay_date, r.preco) for r in ra] == [(date(2026, 3, 10), Decimal("450.00")),
                                                   (date(2026, 3, 11), Decimal("480.00"))]
    assert rb[0].preco_sem_taxas == Decimal("400.00")
    # parâmetros de busca não podem ser confundidos com tarifas
    assert p.parse_calendar({"search_parameters": {"check_in_date": "2026-03-10", "price": 1}}) == []


def test_parse_calendar_formato_real_serpapi():
    # formato real do Price Calendar (12/12/2026), valores fictícios
    payload = {"search_parameters": {"engine": "google_hotels_price_calendar", "start_date": "2026-12-12"},
               "prices": [{"date": "2026-12-12", "currency": "BRL", "display_price": "R$ 338",
                           "extracted_display_price": 338},
                          {"date": "2026-12-13", "currency": "BRL", "display_price": "R$ 1.009",
                           "extracted_display_price": 1009},
                          {"date": "2026-12-14", "currency": "BRL"}]}  # sem preço: ausente
    out = SerpApiParser().parse_calendar(payload)
    assert [(r.stay_date, r.preco) for r in out] == [(date(2026, 12, 12), Decimal("338.00")),
                                                   (date(2026, 12, 13), Decimal("1009.00"))]
    assert SerpApiParser.versao >= 2


def test_parse_detail_flags_e_oficial():
    p = SerpApiParser()
    payload = {
        "featured_prices": [{"source": "Site oficial", "official": True, "rooms": [
            {"name": "Standard com café da manhã", "rate_per_night": {"extracted_lowest": 400}},
            {"name": "Superior", "rate_per_night": {"extracted_lowest": 500}, "free_cancellation": True}]}],
        "prices": [{"source": "Booking.com", "rate_per_night": {"lowest": "R$ 420"}, "label": "Não reembolsável"}],
    }
    det = p.parse_detail(payload, date(2026, 3, 10))
    assert det.disponivel and len(det.ofertas) == 3
    std = det.ofertas[0]
    assert std.inclui_cafe is True and std.oficial is True and std.preco == Decimal("400.00")
    assert det.ofertas[1].reembolsavel is True
    assert det.ofertas[2].reembolsavel is False and det.ofertas[2].preco == Decimal("420.00")
    assert not p.parse_detail({"prices": []}, date(2026, 3, 10)).disponivel


def test_parse_search():
    p = SerpApiParser()
    out = p.parse_search({"properties": [
        {"name": "Hotel X", "property_token": "abc", "hotel_class": "4-star hotel", "overall_rating": 4.4,
         "gps_coordinates": {"latitude": -15.7, "longitude": -47.8}},
        {"name": "Sem token"}]})
    assert len(out) == 1 and out[0].categoria == 4.0 and out[0].lat == -15.7
    # nome único: o Google abre direto a página do hotel, sem properties[]
    direto = p.parse_search({"name": "Go Inn Taguatinga", "property_token": "tok-go", "extracted_hotel_class": 3,
                             "overall_rating": 4.1, "properties": []})
    assert [(c.nome, c.property_token, c.categoria) for c in direto] == [("Go Inn Taguatinga", "tok-go", 3.0)]


def _src(handler):
    return SerpApiRateSource("k", "https://serpapi.test/search.json", client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_adaptador_http_ok_vazio_e_erro():
    def ok(req):
        assert req.url.params["engine"] == "google_hotels"  # DETAIL usa o engine google_hotels
        assert req.url.params["api_key"] == "k"
        return httpx.Response(200, json={"prices": []})
    rec = _src(ok).request(Engine.DETAIL, {"property_token": "t"})
    assert rec.status == "ok" and "api_key" not in rec.params

    vazio = _src(lambda r: httpx.Response(200, json={"error": "Google hasn't returned any results for this query."}))
    assert vazio.request(Engine.CALENDAR, {}).status == "empty"

    erro = _src(lambda r: httpx.Response(401, json={"error": "Invalid API key"}))
    rec = erro.request(Engine.CALENDAR, {})
    assert rec.status == "error" and rec.cost_units == 0 and "Invalid" in rec.erro


def test_data_evento():
    hoje = date(2026, 3, 10)
    assert _data_evento("sex., 12 de dez.", hoje) == date(2026, 12, 12)
    assert _data_evento("Mar 5", hoje) == date(2027, 3, 5)  # já passou este ano
    assert _data_evento("sem data", hoje) is None

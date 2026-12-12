"""Minha tarifa calculada pela escada BAR × fator do canal (números sintéticos)."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.market import collection, escada, tarifa_propria
from app.models import AuditLog, Hotel, HotelRate
from tests.conftest import HOJE, sys_session
from tests.test_tarifa_publica import _vincular


def _cfg(hotel_id, **extra):
    return {"hotel_id": str(hotel_id), "canal": "Site X", "fator_canal": 0.9, "adultos": 1,
            "adulto_adicional": 50, "escada": {"topo": 500, "base": 300, "niveis": 5},
            "plano": [{"de": "2030-01-01", "ate": "2030-01-14", "nivel": 5},
                      {"de": "2030-01-07", "ate": "2030-01-14", "dias": ["seg", "ter"], "nivel": 2}],
            **extra}


def test_escada_linear_e_por_niveis():
    p = escada.precos_escada({"topo": 500, "base": 300, "niveis": 5})
    assert p == {1: Decimal("500.00"), 2: Decimal("450.00"), 3: Decimal("400.00"), 4: Decimal("350.00"),
                 5: Decimal("300.00")}
    assert escada.precos_escada({"precos": {"1": 10, "2": 8}}) == {1: Decimal("10"), 2: Decimal("8")}
    with pytest.raises(escada.PlanoInvalido):
        escada.precos_escada({"topo": 300, "base": 500, "niveis": 5})


def test_plano_posterior_prevalece_e_dias_da_semana():
    precos = escada.calcular(_cfg("x"))
    assert len(precos) == 14
    assert precos[date(2030, 1, 1)] == Decimal("270.00")   # terça da 1ª semana: só a 1ª regra (300 × 0,9)
    assert precos[date(2030, 1, 7)] == Decimal("405.00")   # segunda da 2ª semana: nível 2 (450 × 0,9)
    assert precos[date(2030, 1, 8)] == Decimal("405.00")   # terça
    assert precos[date(2030, 1, 9)] == Decimal("270.00")   # quarta volta ao nível 5
    dois = escada.calcular(_cfg("x", adultos=2))
    assert dois[date(2030, 1, 9)] == Decimal("315.00")     # (300 + 50) × 0,9
    with pytest.raises(escada.PlanoInvalido):
        escada.calcular(_cfg("x", plano=[{"de": "2030-01-01", "ate": "2030-01-02", "nivel": 9}]))


def test_carga_grava_minha_tarifa_e_desliga_busca_por_site(cenario):
    _vincular(cenario)
    cfg = _cfg(cenario["hotel_id"], inclui_cafe=False, reembolsavel=False, desligar_busca_por_site=True,
               plano=[{"de": HOJE.isoformat(), "ate": HOJE.isoformat(), "nivel": 3}])
    with sys_session() as s:
        r = escada.carregar(s, cfg)
    assert r["datas"] == 1 and r["min"] == "360.00"
    with sys_session() as s:
        h = s.get(Hotel, cenario["hotel_id"])
        assert h.canal_tarifa_publica is None and h.ref_inclui_cafe is False and h.ref_reembolsavel is False
        t = tarifa_propria.tarifas_cm(s, h, HOJE, HOJE)[HOJE]
        assert t["preco"] == Decimal("360.00") and t["tipo"] == "escada" and "Escada BAR" in t["rotulo"]
        assert s.scalar(select(AuditLog).where(AuditLog.acao == "carregar_tarifa_escada")) is not None
        plano = collection.planejar_rotina(s, get_settings(), "fake", cenario["city_id"], HOJE)
    assert not [i for i in plano.itens if i.motivo == "canal_proprio"]
    # o calendário público do próprio hotel continua na coleta (paridade)
    assert [i for i in plano.itens if i.motivo == "calendar_proprio"]
    # carga idempotente: rodar de novo atualiza o preço, sem duplicar
    cfg["plano"][0]["nivel"] = 1
    with sys_session() as s:
        escada.carregar(s, cfg)
    with sys_session() as s:
        assert [x.preco for x in s.scalars(select(HotelRate))] == [Decimal("450.00")]

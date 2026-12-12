"""Fontes de tarifa sem custo, para desenvolvimento, testes e demonstração.

- `SimulatedRateSource`: gera respostas no MESMO formato presumido da SerpApi,
  com o padrão de Brasília (terça a quinta forte, fim de semana fraco, feriados
  esvaziando a cidade) e esgotamentos ocasionais. Determinístico (mesma entrada,
  mesma saída).
- `ReplayRateSource`: devolve respostas reais gravadas em arquivos JSON
  (`<engine>__<property_token>.json` ou `<engine>.json`).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from app.integrations.events.holidays import feriados_df
from app.integrations.rates.base import Engine, FetchRecord

# Índice de demanda por dia da semana (seg=0) — hotel corporativo em Brasília
_DOW = {0: 0.85, 1: 1.0, 2: 1.0, 3: 0.8, 4: 0.5, 5: 0.45, 6: 0.55}


def _rnd(*parts: Any) -> float:
    h = hashlib.sha256("|".join(map(str, parts)).encode()).digest()
    return int.from_bytes(h[:8], "big") / 2**64


class SimulatedRateSource:
    provider = "simulated"

    def __init__(self, today: Callable[[], date] = date.today, horizon_days: int = 120,
                 base_prices: dict[str, float] | None = None):
        self._today = today
        self._horizon = horizon_days
        self._base = base_prices or {}

    def _base_price(self, token: str) -> float:
        if token in self._base:
            return self._base[token]
        return 300 + 300 * _rnd("base", token)  # R$ 300–600

    def price_for(self, token: str, d: date, coleta: date) -> float | None:
        """Preço de 1 noite; None = esgotado/sem tarifa."""
        feriados = {f.data for f in feriados_df(d.year)}
        idx = _DOW[d.weekday()]
        if d in feriados:
            idx *= 0.6
        lead = (d - coleta).days
        # esgotamento ocasional em datas fortes e próximas
        if idx >= 1.0 and lead <= 21 and _rnd("soldout", token, d) < 0.06:
            return None
        noise = 0.95 + 0.1 * _rnd("noise", token, d, coleta)
        promo = 0.7 if _rnd("promo", token, d) < 0.03 else 1.0  # promoção pontual (outlier)
        return round(self._base_price(token) * (0.7 + 0.45 * idx) * noise * promo, 2)

    def request(self, engine: str, params: dict[str, Any]) -> FetchRecord:
        coleta = self._today()
        tok = params.get("property_token", "")
        if engine == Engine.CALENDAR:
            entries = []
            for i in range(self._horizon):
                d = coleta + timedelta(days=i)
                p = self.price_for(tok, d, coleta)
                if p is not None:
                    entries.append({"date": d.isoformat(), "price": f"R$ {p:,.0f}".replace(",", "."), "extracted_price": p})
            payload = {"search_parameters": {**params, "engine": engine}, "price_calendar": entries}
            return FetchRecord(self.provider, engine, params, "ok", payload, 200)
        if engine == Engine.DETAIL:
            d = date.fromisoformat(params["check_in_date"])
            p = self.price_for(tok, d, coleta)
            if p is None:
                payload = {"search_parameters": params, "name": tok, "prices": [], "featured_prices": []}
                return FetchRecord(self.provider, engine, params, "ok", payload, 200)
            cafe = _rnd("cafe", tok) < 0.5
            payload = {
                "search_parameters": params,
                "name": tok,
                "featured_prices": [{
                    "source": "Site oficial", "official": True,
                    "rooms": [
                        {"name": "Standard" + (" com café da manhã" if cafe else ""),
                         "rate_per_night": {"extracted_lowest": p},
                         "free_cancellation": _rnd("fc", tok) < 0.5},
                        {"name": "Superior com café da manhã", "rate_per_night": {"extracted_lowest": round(p * 1.25, 2)},
                         "free_cancellation": True},
                    ],
                }],
                "prices": [
                    {"source": "Booking.com", "rate_per_night": {"extracted_lowest": round(p * 1.03, 2)}},
                    {"source": "Expedia", "rate_per_night": {"extracted_lowest": round(p * 1.05, 2)}},
                ],
            }
            return FetchRecord(self.provider, engine, params, "ok", payload, 200)
        if engine == Engine.SEARCH:
            q = params.get("q", "")
            props = [{"name": f"{q} {i}", "property_token": f"sim-{hashlib.md5((q + str(i)).encode()).hexdigest()[:10]}",
                      "extracted_hotel_class": 3 + i % 2, "overall_rating": 4.0 + (i % 5) / 10,
                      "gps_coordinates": {"latitude": -15.79 + i / 500, "longitude": -47.88 + i / 500}} for i in range(5)]
            return FetchRecord(self.provider, engine, params, "ok", {"properties": props}, 200)
        return FetchRecord(self.provider, engine, params, "ok", {"events_results": []}, 200)


class ReplayRateSource:
    provider = "replay"

    def __init__(self, directory: str | Path):
        self._dir = Path(directory)

    def request(self, engine: str, params: dict[str, Any]) -> FetchRecord:
        tok = params.get("property_token")
        for name in ([f"{engine}__{tok}.json"] if tok else []) + [f"{engine}.json"]:
            f = self._dir / name
            if f.exists():
                return FetchRecord(self.provider, engine, params, "ok", json.loads(f.read_text()), 200)
        return FetchRecord(self.provider, engine, params, "error", None, 404, f"fixture ausente para {engine}", cost_units=0)

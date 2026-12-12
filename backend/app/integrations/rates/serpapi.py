"""Adaptador SerpApi (Google Hotels, Price Calendar, Events).

Price Calendar validado com respostas reais em 12/12/2026: a busca exige `start_date` e
`end_date`, e cada dia vem em `prices[]` como {date, currency, display_price,
extracted_display_price}. `parse_calendar` continua tolerante (qualquer lista de objetos com
data e preço numérico). A busca por nome pode cair direto na página do hotel; aí o
`property_token` vem no topo da resposta, sem `properties[]`. Ao mudar o parser, suba `versao`
e rode o reprocessamento (sem custo).
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from app.integrations.rates.base import (
    Engine,
    FetchRecord,
    NightlyRate,
    Offer,
    PropertyCandidate,
    RateDetail,
)

# Mensagens da SerpApi que significam "sem resultados" (não é falha técnica)
_EMPTY_PATTERNS = ("hasn't returned any results", "no results", "não retornou")


def params_hash(engine: str, params: dict[str, Any]) -> str:
    clean = {k: v for k, v in params.items() if k not in ("api_key",)}
    return hashlib.sha256(json.dumps([engine, clean], sort_keys=True, default=str).encode()).hexdigest()


class SerpApiRateSource:
    provider = "serpapi"

    def __init__(self, api_key: str, base_url: str, timeout_s: float = 60.0, client: httpx.Client | None = None):
        if not api_key:
            raise ValueError("RM_SERPAPI_KEY não configurada")
        self._key = api_key
        self._url = base_url
        self._client = client or httpx.Client(timeout=timeout_s)

    def request(self, engine: str, params: dict[str, Any]) -> FetchRecord:
        api_engine = Engine.SEARCH if engine == Engine.DETAIL else engine
        q = {**params, "engine": api_engine, "api_key": self._key}
        try:
            r = self._client.get(self._url, params=q)
        except httpx.HTTPError as e:
            return FetchRecord(self.provider, engine, params, "error", None, None, f"rede: {e}", cost_units=0)
        try:
            payload = r.json()
        except ValueError:
            payload = None
        if r.status_code >= 400 or payload is None:
            err = (payload or {}).get("error") if isinstance(payload, dict) else r.text[:500]
            # 4xx/5xx: a SerpApi não cobra buscas com erro
            return FetchRecord(self.provider, engine, params, "error", payload, r.status_code, str(err), cost_units=0)
        if isinstance(payload, dict) and payload.get("error"):
            msg = str(payload["error"])
            status = "empty" if any(p in msg.lower() for p in _EMPTY_PATTERNS) else "error"
            return FetchRecord(self.provider, engine, params, status, payload, r.status_code, msg,
                               cost_units=1 if status == "empty" else 0)
        return FetchRecord(self.provider, engine, params, "ok", payload, r.status_code)


# ----------------------------------------------------------------------------- parser
_BREAKFAST = re.compile(r"caf[eé] da manh[aã]|breakfast|caf[eé] incluso|café incluído", re.I)
_FREE_CANCEL = re.compile(r"cancelamento gratuito|free cancellation|reembols[aá]vel", re.I)
_NON_REFUND = re.compile(r"n[aã]o reembols[aá]vel|non-refundable|nonrefundable", re.I)
_DATE_KEYS = ("date", "check_in_date", "check_in", "day")
# Price Calendar real (validado em 12/12/2026): prices[] = {date, currency, display_price "R$ 338",
# extracted_display_price 338}
_PRICE_KEYS = ("extracted_price", "extracted_lowest", "extracted_display_price", "extracted_rate", "price_value",
               "display_price")


def _num(v: Any) -> Decimal | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return Decimal(str(v)).quantize(Decimal("0.01"))
    if isinstance(v, str):
        s = re.sub(r"[^\d,\.]", "", v)
        if not s:
            return None
        # "1.234,56" (pt-BR) ou "1,234.56" (en)
        if "," in s and (s.rfind(",") > s.rfind(".")):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
        try:
            return Decimal(s).quantize(Decimal("0.01"))
        except InvalidOperation:
            return None
    return None


def _as_date(v: Any) -> date | None:
    if not isinstance(v, str):
        return None
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", v)
    if not m:
        return None
    try:
        return date(int(m[1]), int(m[2]), int(m[3]))
    except ValueError:
        return None


def _price_of(entry: dict[str, Any]) -> tuple[Decimal | None, Decimal | None]:
    """Extrai (preço com taxas, preço sem taxas) de uma entrada, tolerando formatos."""
    rpn = entry.get("rate_per_night")
    if isinstance(rpn, dict):
        p = _num(rpn.get("extracted_lowest")) or _num(rpn.get("lowest"))
        b = _num(rpn.get("extracted_before_taxes_fees")) or _num(rpn.get("before_taxes_fees"))
        if p is not None:
            return p, b
    p = None
    for k in _PRICE_KEYS:
        p = _num(entry.get(k))
        if p is not None:
            break
    if p is None:
        p = _num(entry.get("price")) if not isinstance(entry.get("price"), dict) else _price_of(entry["price"])[0]
    b = _num(entry.get("extracted_before_taxes_fees")) or _num(entry.get("before_taxes_fees"))
    return p, b


def _text_blob(obj: Any) -> str:
    if isinstance(obj, str):
        return obj
    if isinstance(obj, dict):
        return " ".join(_text_blob(v) for v in obj.values())
    if isinstance(obj, list):
        return " ".join(_text_blob(v) for v in obj)
    return ""


def _flag(entry: dict[str, Any], key: str, positive: re.Pattern, negative: re.Pattern | None = None) -> bool | None:
    if isinstance(entry.get(key), bool):
        return entry[key]
    blob = _text_blob(entry)
    if negative is not None and negative.search(blob):
        return False
    if positive.search(blob):
        return True
    return None


class SerpApiParser:
    versao = 2  # 2: extracted_display_price do Price Calendar; busca que cai direto na página do hotel

    def parse_search(self, payload: dict[str, Any]) -> list[PropertyCandidate]:
        out = []
        props = payload.get("properties") or []
        if not props and payload.get("property_token"):
            # nome único: o Google abre direto a página do hotel e o token vem no topo da resposta
            props = [payload]
        for p in props:
            tok = p.get("property_token")
            if not tok:
                continue
            gps = p.get("gps_coordinates") or {}
            cat = p.get("extracted_hotel_class")
            if cat is None and isinstance(p.get("hotel_class"), str):
                m = re.search(r"(\d)", p["hotel_class"])
                cat = float(m[1]) if m else None
            out.append(PropertyCandidate(
                nome=p.get("name", ""), property_token=tok,
                categoria=float(cat) if cat is not None else None,
                nota=p.get("overall_rating"), lat=gps.get("latitude"), lng=gps.get("longitude"),
            ))
        return out

    def parse_calendar(self, payload: dict[str, Any]) -> list[NightlyRate]:
        entries = self._find_calendar_entries(payload)
        out: dict[date, NightlyRate] = {}
        for e in entries:
            d = next((_as_date(e.get(k)) for k in _DATE_KEYS if _as_date(e.get(k))), None)
            p, b = _price_of(e)
            if d is None or p is None or p <= 0:
                continue
            out[d] = NightlyRate(d, p, b)
        return sorted(out.values(), key=lambda r: r.stay_date)

    def _find_calendar_entries(self, payload: Any) -> list[dict[str, Any]]:
        """Procura, em qualquer nível, a maior lista de objetos com data + preço."""
        best: list[dict[str, Any]] = []

        def walk(o: Any) -> None:
            nonlocal best
            if isinstance(o, dict):
                for k, v in o.items():
                    if k == "search_parameters":
                        continue
                    walk(v)
            elif isinstance(o, list):
                dicts = [x for x in o if isinstance(x, dict)]
                good = [x for x in dicts if any(_as_date(x.get(k)) for k in _DATE_KEYS) and _price_of(x)[0] is not None]
                if len(good) > len(best):
                    best = good
                for x in dicts:
                    walk(x)

        walk(payload)
        return best

    def parse_detail(self, payload: dict[str, Any], stay_date: date) -> RateDetail:
        ofertas: list[Offer] = []
        for src in payload.get("featured_prices") or []:
            canal = src.get("source")
            oficial = src.get("official")
            rooms = src.get("rooms") or []
            if rooms:
                for room in rooms:
                    p, b = _price_of(room)
                    if p:
                        ofertas.append(Offer(canal, p, b, room.get("name"),
                                             _flag(room, "breakfast", _BREAKFAST),
                                             _flag(room, "free_cancellation", _FREE_CANCEL, _NON_REFUND), oficial))
            else:
                p, b = _price_of(src)
                if p:
                    ofertas.append(Offer(canal, p, b, None, _flag(src, "breakfast", _BREAKFAST),
                                         _flag(src, "free_cancellation", _FREE_CANCEL, _NON_REFUND), oficial))
        for src in payload.get("prices") or []:
            p, b = _price_of(src)
            if p:
                ofertas.append(Offer(src.get("source"), p, b, None, _flag(src, "breakfast", _BREAKFAST),
                                     _flag(src, "free_cancellation", _FREE_CANCEL, _NON_REFUND), src.get("official")))
        return RateDetail(stay_date=stay_date, disponivel=bool(ofertas), ofertas=ofertas)

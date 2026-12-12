"""Eventos da cidade: calendário (feriados/pontos facultativos), manual e SerpApi (opcional)."""

from __future__ import annotations

import re
import uuid
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import Settings
from app.integrations.events.holidays import feriados_df
from app.integrations.rates.base import Engine, RateSource
from app.market.collection import gravar_fetch
from app.models import City, MarketEvent

# Consultas semanais de eventos (Google Events). Poucas e amplas, para gastar pouco.
CONSULTAS_EVENTOS = ("eventos em Brasília", "congresso Brasília", "show Brasília")


def semear_calendario(s: Session, city_id: uuid.UUID, anos: list[int]) -> int:
    n = 0
    for ano in anos:
        for f in feriados_df(ano):
            stmt = insert(MarketEvent).values(
                id=uuid.uuid4(), city_id=city_id, nome=f.nome, categoria=f.categoria, inicio=f.data, fim=f.data,
                impacto_ocup_pct=f.impacto_ocup_pct, fonte="calendario", chave_externa=f"{f.categoria}:{f.data.isoformat()}",
            ).on_conflict_do_nothing(index_elements=["city_id", "fonte", "chave_externa"])
            n += s.execute(stmt).rowcount or 0
    return n


def eventos_no_periodo(s: Session, city_id: uuid.UUID, inicio: date, fim: date) -> list[MarketEvent]:
    return list(s.scalars(select(MarketEvent).where(MarketEvent.city_id == city_id, MarketEvent.inicio <= fim,
                                                    MarketEvent.fim >= inicio).order_by(MarketEvent.inicio)))


_MESES = {m: i + 1 for i, m in enumerate(
    ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"])}
_MESES.update({"feb": 2, "apr": 4, "may": 5, "aug": 8, "sep": 9, "oct": 10, "dec": 12})


def _data_evento(txt: str, hoje: date) -> date | None:
    """Interpreta datas como '12 de dez.', 'Dec 12', 'sex., 12 de dez.'."""
    t = txt.lower()
    m = re.search(r"(\d{1,2})\s*(?:de\s*)?([a-zç]{3})", t) or None
    dia = mes = None
    if m and m[2][:3] in _MESES:
        dia, mes = int(m[1]), _MESES[m[2][:3]]
    else:
        m = re.search(r"([a-z]{3})[a-z]*\.?\s+(\d{1,2})", t)
        if m and m[1][:3] in _MESES:
            dia, mes = int(m[2]), _MESES[m[1][:3]]
    if dia is None:
        return None
    ano = hoje.year if (mes, dia) >= (hoje.month, hoje.day) else hoje.year + 1
    try:
        return date(ano, mes, dia)
    except ValueError:
        return None


def coletar_serpapi(s: Session, source: RateSource, settings: Settings, city: City, hoje: date) -> int:
    """Coleta semanal de eventos (desligada por padrão: RM_SERPAPI_EVENTS_ENABLED)."""
    n = 0
    for q in CONSULTAS_EVENTOS:
        rec = source.request(Engine.EVENTS, {"q": q, "gl": settings.gl, "hl": settings.hl})
        raw = gravar_fetch(s, rec, "events", hoje, city_id=city.id)
        if rec.status != "ok" or not raw.payload:
            continue
        for ev in raw.payload.get("events_results") or []:
            when = (ev.get("date") or {}).get("start_date") or (ev.get("date") or {}).get("when") or ""
            d = _data_evento(when, hoje)
            if d is None:
                continue
            chave = f"{ev.get('title', '')[:120]}|{d.isoformat()}"
            stmt = insert(MarketEvent).values(
                id=uuid.uuid4(), city_id=city.id, nome=ev.get("title", "(sem título)")[:300], categoria="outro",
                inicio=d, fim=d, local=", ".join(ev.get("address") or [])[:200] or None, fonte="serpapi",
                chave_externa=chave, raw=ev,
            ).on_conflict_do_nothing(index_elements=["city_id", "fonte", "chave_externa"])
            n += s.execute(stmt).rowcount or 0
    return n


def proximo_domingo(d: date) -> date:
    return d + timedelta(days=(6 - d.weekday()) % 7)

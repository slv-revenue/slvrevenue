"""Pickup e comparação com o padrão histórico.

pickup(d, janela)  = vendidos(d, foto=hoje) − vendidos(d, foto=hoje−janela)
padrão             = média do pickup, na MESMA antecedência e janela, das 8 datas
                     anteriores do mesmo dia da semana (d−7, d−14, …)
desvio_pct         = pickup / padrão − 1
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from app.models import DailyOTB

SEMANAS_BASE = 8


@dataclass
class Pickup:
    stay_date: date
    vendidos: int | None
    disponiveis: int | None
    pickup: int | None
    padrao: float | None
    desvio_pct: float | None
    amostras: int


def _vendidos(s: Session, hotel_id, pares: list[tuple[date, date]]) -> dict[tuple[date, date], DailyOTB]:  # noqa: ANN001
    if not pares:
        return {}
    rows = s.scalars(select(DailyOTB).where(DailyOTB.hotel_id == hotel_id,
                                            tuple_(DailyOTB.stay_date, DailyOTB.snapshot_date).in_(pares))).all()
    return {(r.stay_date, r.snapshot_date): r for r in rows}


def calcular(s: Session, hotel_id, datas: list[date], hoje: date, janela: int = 7) -> dict[date, Pickup]:  # noqa: ANN001
    pares: list[tuple[date, date]] = []
    for d in datas:
        pares += [(d, hoje), (d, hoje - timedelta(days=janela))]
        for k in range(1, SEMANAS_BASE + 1):
            dk, fk = d - timedelta(weeks=k), hoje - timedelta(weeks=k)
            pares += [(dk, fk), (dk, fk - timedelta(days=janela))]
    otb = _vendidos(s, hotel_id, pares)
    out = {}
    for d in datas:
        atual, antes = otb.get((d, hoje)), otb.get((d, hoje - timedelta(days=janela)))
        pk = atual.quartos_vendidos - antes.quartos_vendidos if atual and antes else None
        base = []
        for k in range(1, SEMANAS_BASE + 1):
            dk, fk = d - timedelta(weeks=k), hoje - timedelta(weeks=k)
            a, b = otb.get((dk, fk)), otb.get((dk, fk - timedelta(days=janela)))
            if a and b:
                base.append(a.quartos_vendidos - b.quartos_vendidos)
        padrao = sum(base) / len(base) if base else None
        desvio = None
        if pk is not None and padrao is not None and padrao >= 1:
            desvio = round((pk / padrao - 1) * 100, 1)
        out[d] = Pickup(d, atual.quartos_vendidos if atual else None, atual.quartos_disponiveis if atual else None,
                        pk, round(padrao, 2) if padrao is not None else None, desvio, len(base))
    return out

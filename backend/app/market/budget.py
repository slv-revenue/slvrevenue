"""Medidor e orçamento de buscas pagas."""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import SearchUsage

FREE_PROVIDERS = {"simulated", "replay"}


def mes_de(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def registrar(s: Session, provider: str, motivo: str, unidades: int, hoje: date) -> None:
    if unidades <= 0:
        return
    stmt = insert(SearchUsage).values(mes=mes_de(hoje), provider=provider, motivo=motivo, buscas=unidades)
    stmt = stmt.on_conflict_do_update(
        index_elements=["mes", "provider", "motivo"], set_={"buscas": SearchUsage.buscas + unidades}
    )
    s.execute(stmt)


@dataclass
class Orcamento:
    mes: str
    limite: int
    usado: int
    reserva_pct: float
    dias_restantes: int  # incluindo hoje

    @property
    def restante(self) -> int:
        return max(0, self.limite - self.usado)

    @property
    def por_dia(self) -> float:
        return self.restante / max(1, self.dias_restantes)

    @property
    def por_dia_rotina(self) -> float:
        """Parte diária disponível para o calendário (sem a reserva)."""
        return self.por_dia * (1 - self.reserva_pct)

    @property
    def por_dia_reserva(self) -> float:
        return self.por_dia * self.reserva_pct

    def projecao_mes(self, consumo_diario: float) -> float:
        return self.usado + consumo_diario * self.dias_restantes

    def as_dict(self) -> dict:
        return {"mes": self.mes, "limite": self.limite, "usado": self.usado, "restante": self.restante,
                "dias_restantes": self.dias_restantes, "por_dia": round(self.por_dia, 1)}


def orcamento(s: Session, provider: str, limite: int, reserva_pct: float, hoje: date) -> Orcamento:
    usado = s.scalar(
        select(func.coalesce(func.sum(SearchUsage.buscas), 0)).where(
            SearchUsage.mes == mes_de(hoje), SearchUsage.provider == provider)
    ) or 0
    ultimo = calendar.monthrange(hoje.year, hoje.month)[1]
    if provider in FREE_PROVIDERS:
        limite = 10**9
    return Orcamento(mes_de(hoje), limite, int(usado), reserva_pct, ultimo - hoje.day + 1)

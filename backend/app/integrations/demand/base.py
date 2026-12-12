"""Contratos de 'fonte de demanda' (leitura do PMS/CM) e 'destino de distribuição' (escrita no CM).

Quando o channel manager real for escolhido, basta implementar estes dois
protocolos. O resto do sistema (sync, calendário, motor de decisão) não muda.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Protocol

from app.models import Hotel


@dataclass
class OTBDay:
    stay_date: date
    quartos_vendidos: int
    receita: Decimal
    quartos_disponiveis: int
    cancelados: int = 0
    no_show: int = 0


@dataclass
class RateLine:
    room_type_codigo: str
    rate_plan_codigo: str
    stay_date: date
    preco: Decimal
    min_los: int = 1
    fechado: bool = False


@dataclass
class ReservationChange:
    reserva_ext_id: str
    tipo: str  # create | modify | cancel
    ts: datetime
    chegada: date
    saida: date
    quartos: int
    valor_total: Decimal
    canal: str | None = None
    segmento: str | None = None
    room_type_codigo: str | None = None
    rate_plan_codigo: str | None = None


@dataclass
class RateChange:
    room_type_codigo: str
    rate_plan_codigo: str
    stay_date: date
    preco: Decimal | None = None
    min_los: int | None = None
    fechado: bool | None = None


@dataclass
class PushResult:
    ok: bool
    aplicadas: int
    erros: list[str] = field(default_factory=list)
    anteriores: list[RateLine] = field(default_factory=list)  # para desfazer


@dataclass
class TargetCapabilities:
    precos: bool = True
    min_los: bool = True
    fechar_tarifa: bool = True
    cta_ctd: bool = False


class DemandSource(Protocol):
    def on_the_books(self, hotel: Hotel, inicio: date, fim: date, as_of: date | None = None) -> list[OTBDay]: ...
    def current_rates(self, hotel: Hotel, inicio: date, fim: date) -> list[RateLine]: ...
    def reservations_changed_since(self, hotel: Hotel, ts: datetime) -> list[ReservationChange]: ...


class DistributionTarget(Protocol):
    def capabilities(self) -> TargetCapabilities: ...
    def push(self, hotel: Hotel, changes: list[RateChange]) -> PushResult: ...

"""Contrato de 'fonte de tarifas'.

A fonte faz duas coisas separadas:
1. `request(...)` → devolve a resposta BRUTA (FetchRecord), que é sempre gravada em raw_fetch;
2. um parser (por provedor/engine) transforma o bruto em objetos de domínio.

Separar as duas permite reprocessar todo o histórico gravado quando o parser
melhora, sem gastar nenhuma busca nova.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Protocol


class Engine:
    SEARCH = "google_hotels"  # busca por cidade/nome → property_token
    DETAIL = "google_hotels_detail"  # google_hotels + property_token + datas
    CALENDAR = "google_hotels_price_calendar"
    EVENTS = "google_events"


@dataclass
class FetchRecord:
    provider: str
    engine: str
    params: dict[str, Any]
    status: str  # ok | empty | error
    payload: dict[str, Any] | None
    http_status: int | None = None
    erro: str | None = None
    cost_units: int = 1


@dataclass
class PropertyCandidate:
    nome: str
    property_token: str
    categoria: float | None = None
    nota: float | None = None
    lat: float | None = None
    lng: float | None = None


@dataclass
class NightlyRate:
    stay_date: date
    preco: Decimal
    preco_sem_taxas: Decimal | None = None


@dataclass
class Offer:
    canal: str | None
    preco: Decimal
    preco_sem_taxas: Decimal | None = None
    quarto_desc: str | None = None
    inclui_cafe: bool | None = None
    reembolsavel: bool | None = None
    oficial: bool | None = None


@dataclass
class RateDetail:
    stay_date: date
    disponivel: bool
    ofertas: list[Offer] = field(default_factory=list)


class RateSource(Protocol):
    provider: str

    def request(self, engine: str, params: dict[str, Any]) -> FetchRecord: ...


class RateParser(Protocol):
    versao: int

    def parse_search(self, payload: dict[str, Any]) -> list[PropertyCandidate]: ...
    def parse_calendar(self, payload: dict[str, Any]) -> list[NightlyRate]: ...
    def parse_detail(self, payload: dict[str, Any], stay_date: date) -> RateDetail: ...

"""Modelo de dados — etapa 1.

Convenções:
- Tabelas com `tenant_id` são isoladas por Row-Level Security (ver migrations).
- Tabelas de MERCADO (cidade, concorrentes, coletas, eventos) não têm tenant: são
  compartilhadas entre clientes da mesma cidade. Nenhuma delas guarda qual hotel
  cliente pediu a coleta.
- Nada de mercado é apagado: `raw_fetch` guarda a resposta bruta de toda busca, e
  `rate_snapshot` guarda uma linha por concorrente × data de estadia × dia de coleta.
  É esse histórico que alimenta relatórios e as respostas do agente.
"""

from __future__ import annotations

import enum
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

JSONType = JSON().with_variant(JSONB(), "postgresql")


class Base(DeclarativeBase):
    pass


def _uuid() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _created() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


def _tenant() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), ForeignKey("tenant.id"), index=True)


class Role(str, enum.Enum):
    owner = "owner"
    supervisor = "supervisor"
    admin = "admin"


class Autonomy(str, enum.Enum):
    suggest = "suggest"
    one_click = "one_click"
    auto = "auto"


# --------------------------------------------------------------------------- organização
class Tenant(Base):
    __tablename__ = "tenant"
    id: Mapped[uuid.UUID] = _uuid()
    nome: Mapped[str] = mapped_column(String(200))
    plano: Mapped[str] = mapped_column(String(50), default="piloto")
    criado_em: Mapped[datetime] = _created()


class AppUser(Base):
    """Usuário. `tenant_id` nulo = equipe de supervisão (vê vários tenants)."""

    __tablename__ = "app_user"
    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("tenant.id"), nullable=True)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    nome: Mapped[str] = mapped_column(String(200))
    papel: Mapped[Role] = mapped_column(Enum(Role, name="role"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)
    criado_em: Mapped[datetime] = _created()


# --------------------------------------------------------------------------- mercado (compartilhado)
class City(Base):
    __tablename__ = "city"
    id: Mapped[uuid.UUID] = _uuid()
    nome: Mapped[str] = mapped_column(String(120))
    uf: Mapped[str] = mapped_column(String(2))
    fuso: Mapped[str] = mapped_column(String(64), default="America/Sao_Paulo")
    # Fatores padrão de normalização do mercado (questionário esp.comp.normalizacao)
    cafe_valor: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("40"))
    nao_reembolsavel_desconto_pct: Mapped[float] = mapped_column(Float, default=12.0)
    # Site cujo preço vale para o compset (ex.: Booking.com). Vazio = menor preço do Google.
    canal_compset: Mapped[str | None] = mapped_column(String(80), nullable=True)
    __table_args__ = (UniqueConstraint("nome", "uf"),)


class CompetitorProperty(Base):
    __tablename__ = "competitor_property"
    id: Mapped[uuid.UUID] = _uuid()
    city_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("city.id"), index=True)
    nome: Mapped[str] = mapped_column(String(200))
    property_token: Mapped[str | None] = mapped_column(String(200), unique=True, nullable=True)
    categoria: Mapped[float | None] = mapped_column(Float, nullable=True)  # estrelas
    nota: Mapped[float | None] = mapped_column(Float, nullable=True)  # 0–5
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lng: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Características da menor tarifa (o calendário só traz a menor tarifa da data).
    # Começam com o que se sabe e são recalibradas pelas buscas de detalhe.
    menor_tarifa_inclui_cafe: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    menor_tarifa_reembolsavel: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    fator_normalizacao: Mapped[float] = mapped_column(Float, default=1.0)  # multiplica a tarifa bruta
    fator_calibrado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)
    criado_em: Mapped[datetime] = _created()


class RawFetch(Base):
    """Toda resposta bruta de provedor externo. Nunca apagada (histórico/reprocessamento)."""

    __tablename__ = "raw_fetch"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    provider: Mapped[str] = mapped_column(String(40))
    engine: Mapped[str] = mapped_column(String(60))
    params: Mapped[dict] = mapped_column(JSONType)
    params_hash: Mapped[str] = mapped_column(String(64), index=True)
    competitor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("competitor_property.id"), nullable=True, index=True)
    city_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("city.id"), nullable=True)
    coleta_dia: Mapped[date] = mapped_column(Date, index=True)
    coletado_em: Mapped[datetime] = _created()
    status: Mapped[str] = mapped_column(String(20))  # ok | error | empty
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    erro: Mapped[str | None] = mapped_column(Text, nullable=True)
    cost_units: Mapped[int] = mapped_column(Integer, default=1)
    motivo: Mapped[str] = mapped_column(String(40))  # calendar_daily | calendar_proprio | canal_proprio | soldout_check | calibration | resolve | events
    payload: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    parser_versao: Mapped[int] = mapped_column(Integer, default=1)


class RateObservation(Base):
    """Tarifa extraída de uma resposta bruta (antes da normalização)."""

    __tablename__ = "rate_observation"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    raw_fetch_id: Mapped[int] = mapped_column(ForeignKey("raw_fetch.id"), index=True)
    competitor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("competitor_property.id"), index=True)
    stay_date: Mapped[date] = mapped_column(Date)
    coleta_dia: Mapped[date] = mapped_column(Date)
    fonte: Mapped[str] = mapped_column(String(20))  # calendar | detail
    canal: Mapped[str | None] = mapped_column(String(80), nullable=True)
    quarto_desc: Mapped[str | None] = mapped_column(String(200), nullable=True)
    inclui_cafe: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    reembolsavel: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    oficial: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    preco: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    preco_sem_taxas: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    __table_args__ = (Index("ix_obs_comp_stay", "competitor_id", "stay_date", "coleta_dia"),)


class RateSnapshot(Base):
    """Uma linha por concorrente × data de estadia × dia de coleta (série histórica)."""

    __tablename__ = "rate_snapshot"
    competitor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("competitor_property.id"), primary_key=True)
    stay_date: Mapped[date] = mapped_column(Date, primary_key=True)
    coleta_dia: Mapped[date] = mapped_column(Date, primary_key=True)
    preco_bruto: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    preco_norm: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    disponivel: Mapped[bool] = mapped_column(Boolean, default=True)
    # suspeita de esgotado: sumiu do calendário; confirmado só após busca de detalhe
    status_disponibilidade: Mapped[str] = mapped_column(String(20), default="ok")  # ok|ausente|esgotado_confirmado
    excluded_reason: Mapped[str | None] = mapped_column(String(40), nullable=True)
    antecedencia_dias: Mapped[int] = mapped_column(Integer)
    # de onde veio o preço com city.canal_compset: canal (preço do site) | fator (menor preço × fator
    # aprendido) | menor_preco (sem dado do site). Vazio = menor preço do calendário (sem canal escolhido).
    origem_preco: Mapped[str | None] = mapped_column(String(20), nullable=True)
    __table_args__ = (Index("ix_snap_stay_coleta", "stay_date", "coleta_dia"),)


class MarketEvent(Base):
    __tablename__ = "market_event"
    id: Mapped[uuid.UUID] = _uuid()
    city_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("city.id"), index=True)
    nome: Mapped[str] = mapped_column(String(300))
    categoria: Mapped[str] = mapped_column(String(40))  # feriado|ponto_facultativo|emenda|recesso|congresso|show|jogo|politico|feira|outro
    inicio: Mapped[date] = mapped_column(Date, index=True)
    fim: Mapped[date] = mapped_column(Date)
    local: Mapped[str | None] = mapped_column(String(200), nullable=True)
    porte: Mapped[str | None] = mapped_column(String(20), nullable=True)
    impacto_ocup_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    impacto_adr_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    antecedencia_dias: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fonte: Mapped[str] = mapped_column(String(20))  # calendario|serpapi|manual|legislativo
    chave_externa: Mapped[str | None] = mapped_column(String(200), nullable=True)
    raw: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    criado_por: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    criado_em: Mapped[datetime] = _created()
    __table_args__ = (UniqueConstraint("city_id", "fonte", "chave_externa"),)


class AgendaLegislativa(Base):
    """Agenda do Congresso (Câmara, Senado e sessões conjuntas), extraída dos dados abertos.

    Tabela de mercado (sem tenant). `primeira_vez_visto` mede com quanta antecedência cada
    item apareceu na agenda; serve para aprender quando uma semana "fica clara".
    """

    __tablename__ = "agenda_legislativa"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    casa: Mapped[str] = mapped_column(String(2))  # CD | SF | CN
    codigo_externo: Mapped[str] = mapped_column(String(40))
    data: Mapped[date] = mapped_column(Date, index=True)
    hora: Mapped[str | None] = mapped_column(String(5), nullable=True)
    # sessao_deliberativa | sessao_nao_deliberativa | reuniao_comissao | outro
    categoria: Mapped[str] = mapped_column(String(30))
    tipo_original: Mapped[str] = mapped_column(String(120))
    situacao: Mapped[str | None] = mapped_column(String(60), nullable=True)
    cancelada: Mapped[bool] = mapped_column(Boolean, default=False)
    presencial: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    orgao: Mapped[str | None] = mapped_column(String(40), nullable=True)
    titulo: Mapped[str | None] = mapped_column(String(300), nullable=True)
    raw_fetch_id: Mapped[int | None] = mapped_column(ForeignKey("raw_fetch.id"), nullable=True)
    primeira_vez_visto: Mapped[date] = mapped_column(Date)
    atualizado_em: Mapped[date] = mapped_column(Date)
    __table_args__ = (UniqueConstraint("casa", "codigo_externo"),)


class SearchUsage(Base):
    """Consumo de buscas por mês (medidor de custo)."""

    __tablename__ = "search_usage"
    mes: Mapped[str] = mapped_column(String(7), primary_key=True)  # 2026-12
    provider: Mapped[str] = mapped_column(String(40), primary_key=True)
    motivo: Mapped[str] = mapped_column(String(40), primary_key=True)
    buscas: Mapped[int] = mapped_column(Integer, default=0)


# --------------------------------------------------------------------------- hotel (tenant)
class Hotel(Base):
    __tablename__ = "hotel"
    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    city_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("city.id"))
    nome: Mapped[str] = mapped_column(String(200))
    quartos: Mapped[int] = mapped_column(Integer)
    categoria: Mapped[float | None] = mapped_column(Float, nullable=True)
    nota: Mapped[float | None] = mapped_column(Float, nullable=True)
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lng: Mapped[float | None] = mapped_column(Float, nullable=True)
    moeda: Mapped[str] = mapped_column(String(3), default="BRL")
    autonomia: Mapped[Autonomy] = mapped_column(Enum(Autonomy, name="autonomy"), default=Autonomy.suggest)
    tolerancia_calendario_pct: Mapped[float] = mapped_column(Float, default=5.0)
    # tarifa de referência: inclui café / reembolsável (base da comparação)
    ref_inclui_cafe: Mapped[bool] = mapped_column(Boolean, default=True)
    ref_reembolsavel: Mapped[bool] = mapped_column(Boolean, default=True)
    demand_source: Mapped[str] = mapped_column(String(30), default="sandbox")  # sandbox | csv | <cm>
    # Como o próprio hotel aparece no Google Hotels. Coletado junto com o compset (1 busca
    # de calendário por dia), dá a tarifa pública do hotel sem depender do channel manager.
    propriedade_mercado_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("competitor_property.id"), nullable=True)
    # Site cujo preço (no Google Hotels) vale como "minha tarifa" pública. Nulo = menor preço do Google.
    canal_tarifa_publica: Mapped[str | None] = mapped_column(String(80), nullable=True, default="Booking.com",
                                                             server_default="Booking.com")
    criado_em: Mapped[datetime] = _created()

    city: Mapped[City] = relationship()


class RoomType(Base):
    __tablename__ = "room_type"
    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    hotel_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("hotel.id"), index=True)
    codigo: Mapped[str] = mapped_column(String(40))
    nome: Mapped[str] = mapped_column(String(120))
    quartos: Mapped[int] = mapped_column(Integer)
    is_base: Mapped[bool] = mapped_column(Boolean, default=False)
    __table_args__ = (UniqueConstraint("hotel_id", "codigo"),)


class RatePlan(Base):
    __tablename__ = "rate_plan"
    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    hotel_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("hotel.id"), index=True)
    codigo: Mapped[str] = mapped_column(String(40))
    nome: Mapped[str] = mapped_column(String(120))
    inclui_cafe: Mapped[bool] = mapped_column(Boolean, default=True)
    reembolsavel: Mapped[bool] = mapped_column(Boolean, default=True)
    dinamico: Mapped[bool] = mapped_column(Boolean, default=True)  # False = negociada/governo (agente não mexe)
    derivado_de: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("rate_plan.id"), nullable=True)
    derivacao_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    __table_args__ = (UniqueConstraint("hotel_id", "codigo"),)


class HotelLimits(Base):
    __tablename__ = "hotel_limits"
    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    hotel_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("hotel.id"), index=True)
    piso: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    teto: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    max_var_dia_pct: Mapped[float] = mapped_column(Float, default=15.0)
    vigente_de: Mapped[date | None] = mapped_column(Date, nullable=True)
    vigente_ate: Mapped[date | None] = mapped_column(Date, nullable=True)


class BlockedDate(Base):
    __tablename__ = "blocked_date"
    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    hotel_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("hotel.id"), index=True)
    data: Mapped[date] = mapped_column(Date)
    motivo: Mapped[str | None] = mapped_column(String(200), nullable=True)
    __table_args__ = (UniqueConstraint("hotel_id", "data"),)


class CompsetMember(Base):
    __tablename__ = "compset_member"
    tenant_id: Mapped[uuid.UUID] = _tenant()
    hotel_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("hotel.id"), primary_key=True)
    competitor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("competitor_property.id"), primary_key=True)
    peso_manual: Mapped[float] = mapped_column(Float, default=1.0)
    principal: Mapped[bool] = mapped_column(Boolean, default=False)
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)

    competitor: Mapped[CompetitorProperty] = relationship()


class HotelRate(Base):
    """Tarifa vigente do próprio hotel (lida do channel manager / sandbox / CSV).

    `fonte` diz de onde veio o preço (`sandbox`, `csv` ou o nome do channel manager).
    """

    __tablename__ = "hotel_rate"
    tenant_id: Mapped[uuid.UUID] = _tenant()
    hotel_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("hotel.id"), primary_key=True)
    rate_plan_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("rate_plan.id"), primary_key=True)
    room_type_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("room_type.id"), primary_key=True)
    stay_date: Mapped[date] = mapped_column(Date, primary_key=True)
    preco: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    fonte: Mapped[str] = mapped_column(String(30), default="desconhecida", server_default="desconhecida")
    lido_em: Mapped[datetime] = _created()


class DailyOTB(Base):
    """On-the-books por data de estadia, fotografado a cada dia (permite calcular pickup)."""

    __tablename__ = "daily_otb"
    tenant_id: Mapped[uuid.UUID] = _tenant()
    hotel_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("hotel.id"), primary_key=True)
    stay_date: Mapped[date] = mapped_column(Date, primary_key=True)
    snapshot_date: Mapped[date] = mapped_column(Date, primary_key=True)
    quartos_vendidos: Mapped[int] = mapped_column(Integer)
    receita: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    quartos_disponiveis: Mapped[int] = mapped_column(Integer)
    cancelados: Mapped[int] = mapped_column(Integer, default=0)
    no_show: Mapped[int] = mapped_column(Integer, default=0)
    fonte: Mapped[str] = mapped_column(String(30))


class ReservationEvent(Base):
    __tablename__ = "reservation_event"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id: Mapped[uuid.UUID] = _tenant()
    hotel_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("hotel.id"), index=True)
    reserva_ext_id: Mapped[str] = mapped_column(String(80))
    tipo: Mapped[str] = mapped_column(String(10))  # create | modify | cancel
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    chegada: Mapped[date] = mapped_column(Date)
    saida: Mapped[date] = mapped_column(Date)
    quartos: Mapped[int] = mapped_column(Integer, default=1)
    valor_total: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    canal: Mapped[str | None] = mapped_column(String(60), nullable=True)
    segmento: Mapped[str | None] = mapped_column(String(60), nullable=True)
    room_type_codigo: Mapped[str | None] = mapped_column(String(40), nullable=True)
    rate_plan_codigo: Mapped[str | None] = mapped_column(String(40), nullable=True)
    __table_args__ = (UniqueConstraint("hotel_id", "reserva_ext_id", "tipo", "ts"),)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True, index=True)
    ator: Mapped[str] = mapped_column(String(120))  # user:<id> | system:<job>
    acao: Mapped[str] = mapped_column(String(60))
    entidade: Mapped[str] = mapped_column(String(60))
    entidade_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    antes: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    depois: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    ts: Mapped[datetime] = _created()


# --------------------------------------------------------------------------- conhecimento (questionário)
class KnowledgeAnswer(Base):
    """Respostas do questionário, versionadas. escopo = 'mercado' (city_id) ou 'hotel'."""

    __tablename__ = "knowledge_answer"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # tenant_id nulo para respostas de mercado (do especialista)
    tenant_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("tenant.id"), nullable=True, index=True)
    escopo: Mapped[str] = mapped_column(String(10))
    city_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("city.id"), nullable=True)
    hotel_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("hotel.id"), nullable=True)
    pergunta_id: Mapped[str] = mapped_column(String(80), index=True)
    resposta: Mapped[dict] = mapped_column(JSONType)  # {"valor": ...}
    versao: Mapped[int] = mapped_column(Integer)
    respondido_por: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    respondido_em: Mapped[datetime] = _created()


# --------------------------------------------------------------------------- sandbox do channel manager
class SandboxRate(Base):
    """Tarifas 'publicadas' no channel manager simulado."""

    __tablename__ = "sandbox_rate"
    tenant_id: Mapped[uuid.UUID] = _tenant()
    hotel_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("hotel.id"), primary_key=True)
    room_type_codigo: Mapped[str] = mapped_column(String(40), primary_key=True)
    rate_plan_codigo: Mapped[str] = mapped_column(String(40), primary_key=True)
    stay_date: Mapped[date] = mapped_column(Date, primary_key=True)
    preco: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    min_los: Mapped[int] = mapped_column(Integer, default=1)
    fechado: Mapped[bool] = mapped_column(Boolean, default=False)
    atualizado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class SandboxState(Base):
    __tablename__ = "sandbox_state"
    tenant_id: Mapped[uuid.UUID] = _tenant()
    hotel_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("hotel.id"), primary_key=True)
    hoje_simulado: Mapped[date] = mapped_column(Date)
    seed: Mapped[int] = mapped_column(Integer, default=42)
    seq: Mapped[int] = mapped_column(Integer, default=0)


# --------------------------------------------------------------------------- fila de jobs
class Job(Base):
    __tablename__ = "job"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tipo: Mapped[str] = mapped_column(String(60), index=True)
    args: Mapped[dict] = mapped_column(JSONType, default=dict)
    status: Mapped[str] = mapped_column(String(12), default="queued", index=True)  # queued|running|done|failed|dead
    tentativas: Mapped[int] = mapped_column(Integer, default=0)
    max_tentativas: Mapped[int] = mapped_column(Integer, default=5)
    executar_apos: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    chave_unica: Mapped[str | None] = mapped_column(String(200), unique=True, nullable=True)
    erro: Mapped[str | None] = mapped_column(Text, nullable=True)
    resultado: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    criado_em: Mapped[datetime] = _created()
    atualizado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


TENANT_TABLES = [
    t.__tablename__
    for t in (Hotel, RoomType, RatePlan, HotelLimits, BlockedDate, CompsetMember, HotelRate,
              DailyOTB, ReservationEvent, SandboxRate, SandboxState)
]
# Tabelas com tenant_id opcional (nulo = registro de supervisão/mercado)
TENANT_NULLABLE_TABLES = ["audit_log", "knowledge_answer"]

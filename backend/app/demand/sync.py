"""Sincronização da demanda própria: fonte (sandbox/CM) → daily_otb + hotel_rate."""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.integrations.demand.base import DemandSource
from app.integrations.demand.sandbox import SandboxChannel
from app.models import DailyOTB, Hotel, HotelRate, RatePlan, RoomType

HORIZONTE_OTB = 365


def build_demand_source(s: Session, hotel: Hotel) -> DemandSource | None:
    if hotel.demand_source == "sandbox":
        return SandboxChannel(s)
    if hotel.demand_source == "csv":
        return None  # dados chegam por importação
    raise ValueError(f"fonte de demanda não implementada: {hotel.demand_source}")


def gravar_otb(s: Session, hotel: Hotel, source: DemandSource, foto: date, fonte: str) -> int:
    dias = source.on_the_books(hotel, foto, foto + timedelta(days=HORIZONTE_OTB), as_of=foto)
    if not dias:
        return 0
    rows = [dict(tenant_id=hotel.tenant_id, hotel_id=hotel.id, stay_date=d.stay_date, snapshot_date=foto,
                 quartos_vendidos=d.quartos_vendidos, receita=d.receita, quartos_disponiveis=d.quartos_disponiveis,
                 cancelados=d.cancelados, no_show=d.no_show, fonte=fonte) for d in dias]
    stmt = insert(DailyOTB).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=["hotel_id", "stay_date", "snapshot_date"],
        set_={c: stmt.excluded[c] for c in ("quartos_vendidos", "receita", "quartos_disponiveis", "cancelados", "no_show", "fonte")})
    s.execute(stmt)
    return len(rows)


def gravar_tarifas(s: Session, hotel: Hotel, source: DemandSource, inicio: date, fim: date) -> int:
    rts = {r.codigo: r.id for r in s.scalars(select(RoomType).where(RoomType.hotel_id == hotel.id))}
    rps = {r.codigo: r.id for r in s.scalars(select(RatePlan).where(RatePlan.hotel_id == hotel.id))}
    rows = []
    for ln in source.current_rates(hotel, inicio, fim):
        if ln.room_type_codigo in rts and ln.rate_plan_codigo in rps:
            rows.append(dict(tenant_id=hotel.tenant_id, hotel_id=hotel.id, rate_plan_id=rps[ln.rate_plan_codigo],
                             room_type_id=rts[ln.room_type_codigo], stay_date=ln.stay_date, preco=ln.preco,
                             fonte=hotel.demand_source))
    if rows:
        stmt = insert(HotelRate).values(rows)
        s.execute(stmt.on_conflict_do_update(index_elements=["hotel_id", "rate_plan_id", "room_type_id", "stay_date"],
                                             set_={"preco": stmt.excluded.preco, "fonte": stmt.excluded.fonte,
                                                   "lido_em": func.now()}))
    return len(rows)


def sincronizar(s: Session, hotel: Hotel, hoje: date) -> dict:
    src = build_demand_source(s, hotel)
    if src is None:
        return {"hotel_id": str(hotel.id), "fonte": hotel.demand_source, "otb": 0, "tarifas": 0}
    if isinstance(src, SandboxChannel):
        # o sandbox "vive" junto com o calendário real: simula até hoje
        src.avancar_ate(hotel, hoje)
    otb = gravar_otb(s, hotel, src, hoje, hotel.demand_source)
    tar = gravar_tarifas(s, hotel, src, hoje, hoje + timedelta(days=HORIZONTE_OTB))
    s.flush()
    return {"hotel_id": str(hotel.id), "fonte": hotel.demand_source, "otb": otb, "tarifas": tar}


def aquecer_sandbox(s: Session, hotel: Hotel, hoje: date, dias_historico: int = 90) -> dict:
    """Inicializa o sandbox simulando `dias_historico` dias e grava a foto de OTB de cada dia.

    Assim o pickup já tem histórico de comparação no primeiro dia de uso.
    """
    sb = SandboxChannel(s)
    sb.inicializar(hotel, hoje, dias_historico)
    fotos = 0

    def _foto(d: date) -> None:
        nonlocal fotos
        gravar_otb(s, hotel, sb, d, "sandbox")
        fotos += 1

    sb.avancar_ate(hotel, hoje, on_day=_foto)
    gravar_tarifas(s, hotel, sb, hoje - timedelta(days=dias_historico), hoje + timedelta(days=HORIZONTE_OTB))
    s.flush()
    return {"fotos_otb": fotos}

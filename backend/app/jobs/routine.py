"""Rotina diária do agente (etapa 1: mercado + demanda) e jobs auxiliares."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.demand.sync import sincronizar
from app.integrations.rates.factory import build_rate_source
from app.jobs.queue import enfileirar, handler
from app.market import collection, congresso, events, normalization
from app.models import AuditLog, City, Hotel, RateObservation, RawFetch


def hoje_local() -> date:
    return datetime.now(ZoneInfo(get_settings().default_timezone)).date()


def _dia(args: dict[str, Any]) -> date:
    return date.fromisoformat(args["data"]) if args.get("data") else hoje_local()


@handler("rotina_diaria")
def rotina_diaria(s: Session, args: dict[str, Any]) -> dict:
    """Enfileira a coleta de cada cidade com clientes ativos e a sincronização de cada hotel."""
    d = _dia(args)
    cidades = s.scalars(select(Hotel.city_id).distinct()).all()
    for cid in cidades:
        enfileirar(s, "mercado_cidade", {"city_id": str(cid), "data": d.isoformat()}, chave_unica=f"mercado:{cid}:{d}")
    hoteis = s.scalars(select(Hotel.id)).all()
    for hid in hoteis:
        enfileirar(s, "demanda_hotel", {"hotel_id": str(hid), "data": d.isoformat()}, chave_unica=f"demanda:{hid}:{d}")
    if get_settings().serpapi_events_enabled and d.weekday() == 0:
        for cid in cidades:
            enfileirar(s, "eventos_cidade", {"city_id": str(cid), "data": d.isoformat()}, chave_unica=f"eventos:{cid}:{d}")
    if get_settings().congresso_enabled and cidades:
        enfileirar(s, "agenda_congresso", {"data": d.isoformat()}, chave_unica=f"congresso:{d}")
    return {"cidades": len(cidades), "hoteis": len(hoteis)}


def rodar_mercado(s: Session, city_id: uuid.UUID, d: date, source=None) -> dict:  # noqa: ANN001
    settings = get_settings()
    source = source or build_rate_source(settings)
    # fase 1: calendário + calibração
    plano = collection.planejar_rotina(s, settings, source.provider, city_id, d)
    r1 = collection.executar(s, source, plano)
    norm = normalization.normalizar_dia(s, city_id, d)
    # fase 2: confirmar "esgotados" encontrados hoje
    plano2 = collection.planejar_confirmacoes(s, settings, source.provider, city_id, d)
    r2 = collection.executar(s, source, plano2)
    renorm = normalization.renormalizar_confirmados(s, city_id, d)
    resumo = {
        "data": d.isoformat(), "buscas_calendario": len([i for i in plano.itens if i.motivo == "calendar_daily"]),
        "buscas_tarifa_propria": len([i for i in plano.itens if i.motivo == "calendar_proprio"]),
        "buscas_preco_por_site": len([i for i in plano.itens if i.motivo == "canal_proprio"]),
        "buscas_preco_compset": len([i for i in plano.itens if i.motivo == "canal_compset"]),
        "buscas_calibracao": len([i for i in plano.itens if i.motivo == "calibration"]),
        "buscas_confirmacao": len(plano2.itens), "adiados": plano.adiados, "falhas": r1.falhas + r2.falhas,
        "falhas_detalhe": r1.falhas_detalhe + r2.falhas_detalhe, "normalizacao": norm, "renormalizados": renorm,
        "orcamento": plano.orcamento,
    }
    s.add(AuditLog(tenant_id=None, ator="system:mercado_cidade", acao="coleta_mercado", entidade="city",
                   entidade_id=str(city_id), depois=resumo))
    if r1.falhas and r1.falhas == len(plano.itens):
        # tudo falhou (provedor fora do ar?) → a fila tenta de novo
        raise RuntimeError(f"todas as {r1.falhas} buscas falharam: {r1.falhas_detalhe[:3]}")
    return resumo


@handler("mercado_cidade")
def mercado_cidade(s: Session, args: dict[str, Any]) -> dict:
    return rodar_mercado(s, uuid.UUID(args["city_id"]), _dia(args))


@handler("demanda_hotel")
def demanda_hotel(s: Session, args: dict[str, Any]) -> dict:
    hotel = s.get(Hotel, uuid.UUID(args["hotel_id"]))
    if hotel is None:
        return {"ignorado": "hotel removido"}
    return sincronizar(s, hotel, _dia(args))


@handler("eventos_cidade")
def eventos_cidade(s: Session, args: dict[str, Any]) -> dict:
    settings = get_settings()
    city = s.get(City, uuid.UUID(args["city_id"]))
    n = events.coletar_serpapi(s, build_rate_source(settings), settings, city, _dia(args))
    return {"novos_eventos": n}


@handler("agenda_congresso")
def agenda_congresso(s: Session, args: dict[str, Any]) -> dict:
    """Agenda do Congresso de alguns dias atrás até ~2 meses à frente (sem custo de busca)."""
    settings = get_settings()
    d = _dia(args)
    r = congresso.coletar(s, d - timedelta(days=settings.congresso_dias_atras),
                          d + timedelta(days=settings.congresso_dias_frente), d)
    if r["respostas"] and r["falhas"] == r["respostas"]:
        raise RuntimeError(f"agenda do Congresso indisponível: {r['falhas_detalhe'][:2]}")
    return r


@handler("reprocessar_bruto")
def reprocessar_bruto(s: Session, args: dict[str, Any]) -> dict:
    """Reextrai as tarifas das respostas brutas gravadas (sem novas buscas) e renormaliza.

    Use quando o parser mudar. args: city_id, de, ate (datas de coleta).
    """
    city_id = uuid.UUID(args["city_id"])
    de, ate = date.fromisoformat(args["de"]), date.fromisoformat(args["ate"])
    raws = s.scalars(select(RawFetch).where(RawFetch.city_id == city_id, RawFetch.coleta_dia.between(de, ate),
                                            RawFetch.status == "ok", RawFetch.competitor_id.is_not(None))
                     .order_by(RawFetch.id)).all()
    ids = [r.id for r in raws]
    if ids:
        s.execute(delete(RateObservation).where(RateObservation.raw_fetch_id.in_(ids)))
    n = sum(collection.extrair_observacoes(s, r) for r in raws)
    dias = sorted({r.coleta_dia for r in raws})
    for d in dias:
        normalization.normalizar_dia(s, city_id, d)
    return {"respostas": len(raws), "observacoes": n, "dias": len(dias)}


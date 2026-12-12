"""Normalização do dia de coleta → rate_snapshot (série histórica).

Base comum do mercado: **quarto de referência, com café, reembolsável, com taxas**.
  preco_norm = (preco_bruto + café_se_não_incluso) / (1 - desconto_não_reembolsável) × fator_quarto

O calendário traz só a menor tarifa de cada data, sem dizer se inclui café ou se é
reembolsável. Essas características vêm do cadastro do concorrente e são
recalibradas pelas buscas de detalhe. Quando são desconhecidas, não há ajuste.

Também marca:
- `ausente`: a data estava no calendário anterior e sumiu hoje (suspeita de esgotado);
- `promo_pontual`: preço mais de 25% abaixo da mediana do próprio concorrente para o
  mesmo dia da semana em ±21 dias (promoção pontual ou erro: fica fora da média).
  Altas NÃO são descartadas, porque costumam ser sinal de evento.
"""

from __future__ import annotations

import statistics
import uuid
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.models import City, CompetitorProperty, RateObservation, RateSnapshot

PROMO_LIMIAR = 0.75
JANELA_PROMO = 21
ABSENT_MAX_LEAD = 60


def fator(comp: CompetitorProperty, city: City) -> tuple[Decimal, Decimal]:
    """(somar ao bruto, dividir por) para levar à base do mercado."""
    soma = Decimal("0")
    div = Decimal("1")
    if comp.menor_tarifa_inclui_cafe is False:
        soma = Decimal(city.cafe_valor)
    if comp.menor_tarifa_reembolsavel is False:
        div = Decimal("1") - Decimal(str(city.nao_reembolsavel_desconto_pct)) / 100
    return soma, div


def normalizar_preco(bruto: Decimal, comp: CompetitorProperty, city: City) -> Decimal:
    soma, div = fator(comp, city)
    return ((bruto + soma) / div * Decimal(str(comp.fator_normalizacao))).quantize(Decimal("0.01"))


def _menor_por_data(s: Session, competitor_id: uuid.UUID, coleta: date) -> dict[date, Decimal]:
    rows = s.execute(
        select(RateObservation.stay_date, func.min(RateObservation.preco))
        .where(RateObservation.competitor_id == competitor_id, RateObservation.coleta_dia == coleta,
               RateObservation.fonte == "calendar")
        .group_by(RateObservation.stay_date)
    ).all()
    return {d: p for d, p in rows}


def _coleta_anterior(s: Session, competitor_id: uuid.UUID, coleta: date) -> date | None:
    return s.scalar(
        select(func.max(RateObservation.coleta_dia)).where(
            RateObservation.competitor_id == competitor_id, RateObservation.coleta_dia < coleta,
            RateObservation.fonte == "calendar")
    )


def normalizar_dia(s: Session, city_id: uuid.UUID, coleta: date) -> dict:
    city = s.get(City, city_id)
    comps = s.scalars(select(CompetitorProperty).where(CompetitorProperty.city_id == city_id)).all()
    stats = {"concorrentes": 0, "snapshots": 0, "ausentes": 0, "promos": 0}
    for comp in comps:
        hoje_precos = _menor_por_data(s, comp.id, coleta)
        if not hoje_precos:
            continue  # sem coleta de calendário hoje (adiado ou falhou): mantém o histórico anterior
        stats["concorrentes"] += 1
        # preserva confirmações já feitas hoje (detalhe) antes de recriar
        confirmados = {
            sn.stay_date: sn for sn in s.scalars(select(RateSnapshot).where(
                RateSnapshot.competitor_id == comp.id, RateSnapshot.coleta_dia == coleta,
                RateSnapshot.status_disponibilidade != "ausente"))
            if sn.stay_date not in hoje_precos
        }
        s.execute(delete(RateSnapshot).where(RateSnapshot.competitor_id == comp.id, RateSnapshot.coleta_dia == coleta))

        anterior = _coleta_anterior(s, comp.id, coleta)
        horizonte = max(hoje_precos)
        ausentes: set[date] = set()
        if anterior:
            # datas que existiam na coleta anterior (com preço, ausentes ou esgotadas)
            ant = set(_menor_por_data(s, comp.id, anterior)) | set(s.scalars(
                select(RateSnapshot.stay_date).where(RateSnapshot.competitor_id == comp.id,
                                                     RateSnapshot.coleta_dia == anterior)))
            ausentes = {d for d in ant if coleta <= d <= horizonte and d not in hoje_precos
                        and (d - coleta).days <= ABSENT_MAX_LEAD}

        norm = {d: normalizar_preco(p, comp, city) for d, p in hoje_precos.items()}
        # promoção pontual: comparação com o mesmo dia da semana em ±21 dias
        por_dow: dict[int, list[tuple[date, Decimal]]] = defaultdict(list)
        for d, p in norm.items():
            por_dow[d.weekday()].append((d, p))

        for d, p in norm.items():
            vizinhos = [x for dd, x in por_dow[d.weekday()] if dd != d and abs((dd - d).days) <= JANELA_PROMO]
            excl = None
            if len(vizinhos) >= 2 and p < Decimal(str(statistics.median(vizinhos))) * Decimal(str(PROMO_LIMIAR)):
                excl = "promo_pontual"
                stats["promos"] += 1
            s.add(RateSnapshot(competitor_id=comp.id, stay_date=d, coleta_dia=coleta, preco_bruto=hoje_precos[d],
                               preco_norm=p, disponivel=True, status_disponibilidade="ok", excluded_reason=excl,
                               antecedencia_dias=(d - coleta).days))
            stats["snapshots"] += 1
        for d in ausentes:
            conf = confirmados.get(d)
            if conf is not None:
                s.add(RateSnapshot(competitor_id=comp.id, stay_date=d, coleta_dia=coleta,
                                   preco_bruto=conf.preco_bruto,
                                   preco_norm=normalizar_preco(conf.preco_bruto, comp, city) if conf.preco_bruto else None,
                                   disponivel=conf.disponivel, status_disponibilidade=conf.status_disponibilidade,
                                   antecedencia_dias=(d - coleta).days))
            else:
                s.add(RateSnapshot(competitor_id=comp.id, stay_date=d, coleta_dia=coleta, preco_bruto=None,
                                   preco_norm=None, disponivel=False, status_disponibilidade="ausente",
                                   antecedencia_dias=(d - coleta).days))
                stats["ausentes"] += 1
        s.flush()
    return stats


def renormalizar_confirmados(s: Session, city_id: uuid.UUID, coleta: date) -> int:
    """Depois das confirmações de detalhe: recalcula preco_norm dos snapshots atualizados."""
    city = s.get(City, city_id)
    n = 0
    rows = s.execute(
        select(RateSnapshot, CompetitorProperty)
        .join(CompetitorProperty, CompetitorProperty.id == RateSnapshot.competitor_id)
        .where(CompetitorProperty.city_id == city_id, RateSnapshot.coleta_dia == coleta,
               RateSnapshot.preco_bruto.is_not(None), RateSnapshot.preco_norm.is_(None))
    ).all()
    for snap, comp in rows:
        snap.preco_norm = normalizar_preco(snap.preco_bruto, comp, city)
        n += 1
    s.flush()
    return n


def ultima_visao(s: Session, competitor_ids: list[uuid.UUID], stay_dates: tuple[date, date],
                 ate: date) -> dict[tuple[uuid.UUID, date], RateSnapshot]:
    """Snapshot mais recente (coleta <= `ate`) por concorrente × data de estadia.

    Concorrentes adiados pelo orçamento continuam aparecendo com a coleta anterior.
    """
    if not competitor_ids:
        return {}
    sub = (
        select(RateSnapshot.competitor_id, RateSnapshot.stay_date, func.max(RateSnapshot.coleta_dia).label("c"))
        .where(RateSnapshot.competitor_id.in_(competitor_ids), RateSnapshot.stay_date >= stay_dates[0],
               RateSnapshot.stay_date <= stay_dates[1], RateSnapshot.coleta_dia <= ate,
               RateSnapshot.coleta_dia >= ate - timedelta(days=7))
        .group_by(RateSnapshot.competitor_id, RateSnapshot.stay_date)
        .subquery()
    )
    rows = s.scalars(
        select(RateSnapshot).join(sub, (RateSnapshot.competitor_id == sub.c.competitor_id)
                                  & (RateSnapshot.stay_date == sub.c.stay_date)
                                  & (RateSnapshot.coleta_dia == sub.c.c))
    ).all()
    return {(r.competitor_id, r.stay_date): r for r in rows}

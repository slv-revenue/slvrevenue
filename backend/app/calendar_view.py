"""Monta o calendário comparativo (visão mensal) e o detalhe de um dia."""

from __future__ import annotations

import calendar as cal
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.demand import pickup
from app.market import compset, congresso, events
from app.models import City, DailyOTB, Hotel, HotelRate, RatePlan, RoomType


def _tarifas_ref(s: Session, hotel: Hotel, inicio: date, fim: date) -> dict[date, Decimal]:
    rt = s.scalar(select(RoomType).where(RoomType.hotel_id == hotel.id, RoomType.is_base.is_(True)))
    rp = s.scalar(select(RatePlan).where(RatePlan.hotel_id == hotel.id, RatePlan.dinamico.is_(True),
                                         RatePlan.derivado_de.is_(None)))
    if rt is None or rp is None:
        return {}
    rows = s.execute(select(HotelRate.stay_date, HotelRate.preco).where(
        HotelRate.hotel_id == hotel.id, HotelRate.room_type_id == rt.id, HotelRate.rate_plan_id == rp.id,
        HotelRate.stay_date.between(inicio, fim))).all()
    return dict(rows)


def _otb_atual(s: Session, hotel: Hotel, inicio: date, fim: date, hoje: date) -> dict[date, DailyOTB]:
    """Foto mais recente (<= hoje) de cada data; datas passadas ficam com a foto do próprio dia."""
    rows = s.scalars(select(DailyOTB).where(DailyOTB.hotel_id == hotel.id, DailyOTB.stay_date.between(inicio, fim),
                                            DailyOTB.snapshot_date <= hoje)
                     .order_by(DailyOTB.stay_date, DailyOTB.snapshot_date)).all()
    out: dict[date, DailyOTB] = {}
    for r in rows:
        if r.snapshot_date <= r.stay_date or r.stay_date not in out:
            out[r.stay_date] = r
    return out


def mes(s: Session, hotel: Hotel, ano: int, mes_: int, hoje: date) -> dict:
    inicio = date(ano, mes_, 1)
    fim = date(ano, mes_, cal.monthrange(ano, mes_)[1])
    city = s.get(City, hotel.city_id)
    comp = compset.calcular(s, hotel, inicio, fim, ate=hoje)
    tarifas = _tarifas_ref(s, hotel, inicio, fim)
    otb = _otb_atual(s, hotel, inicio, fim, hoje)
    futuras = [d for d in comp if d >= hoje]
    pk = pickup.calcular(s, hotel.id, futuras, hoje) if futuras else {}
    evs = events.eventos_no_periodo(s, hotel.city_id, inicio, fim)
    cong = congresso.por_dia(s, inicio, fim, hoje) if city.uf == "DF" else {}
    dias = []
    for d, c in comp.items():
        minha = tarifas.get(d)
        base = compset.preco_hotel_na_base(minha, hotel, city) if minha is not None else None
        pos, dif = compset.posicao(base, c.media_ponderada, hotel.tolerancia_calendario_pct)
        o = otb.get(d)
        p = pk.get(d)
        dias.append({
            "data": d, "dia_semana": d.weekday(),
            "minha_tarifa": minha, "minha_tarifa_base_mercado": base,
            "tarifa_sugerida": None, "tarifa_aplicada": None,  # etapa 2 (motor de decisão)
            "compset_media_ponderada": c.media_ponderada, "compset_mediana": c.mediana,
            "compset_n": c.n_validos, "compset_indisponivel_pct": c.peso_indisponivel_pct,
            "compset_alertas": c.alertas,
            "posicao": pos, "diferenca_pct": dif,
            "ocupacao_pct": round(100 * o.quartos_vendidos / o.quartos_disponiveis, 1) if o and o.quartos_disponiveis else None,
            "quartos_vendidos": o.quartos_vendidos if o else None,
            "pickup_7d": p.pickup if p else None, "pickup_desvio_pct": p.desvio_pct if p else None,
            "eventos": [{"nome": e.nome, "categoria": e.categoria, "impacto_ocup_pct": e.impacto_ocup_pct}
                        for e in evs if e.inicio <= d <= e.fim],
            "congresso": cong.get(d),
        })
    return {"hotel_id": hotel.id, "ano": ano, "mes": mes_, "tolerancia_pct": hotel.tolerancia_calendario_pct,
            "dias": dias}


def dia(s: Session, hotel: Hotel, d: date, hoje: date) -> dict:
    city = s.get(City, hotel.city_id)
    c = compset.calcular(s, hotel, d, d, ate=hoje)[d]
    minha = _tarifas_ref(s, hotel, d, d).get(d)
    base = compset.preco_hotel_na_base(minha, hotel, city) if minha is not None else None
    pos, dif = compset.posicao(base, c.media_ponderada, hotel.tolerancia_calendario_pct)
    p = pickup.calcular(s, hotel.id, [d], hoje).get(d) if d >= hoje else None
    return {
        "data": d, "minha_tarifa": minha, "minha_tarifa_base_mercado": base, "posicao": pos, "diferenca_pct": dif,
        "compset_media_ponderada": c.media_ponderada, "compset_mediana": c.mediana,
        "compset_indisponivel_pct": c.peso_indisponivel_pct, "compset_alertas": c.alertas,
        "concorrentes": sorted([{
            "competitor_id": ln.competitor_id, "nome": ln.nome, "preco_bruto": ln.preco_bruto,
            "preco_normalizado": ln.preco_norm, "status": ln.status, "alerta": ln.alerta,
            "peso_efetivo": round(ln.peso_efetivo, 4), "fatores_peso": ln.fatores, "coleta_dia": ln.coleta_dia,
        } for ln in c.linhas], key=lambda x: (x["preco_normalizado"] is None, x["preco_normalizado"] or 0)),
        "pickup": p.__dict__ if p else None,
        "eventos": [{"nome": e.nome, "categoria": e.categoria, "impacto_ocup_pct": e.impacto_ocup_pct, "fonte": e.fonte}
                    for e in events.eventos_no_periodo(s, hotel.city_id, d, d)],
        "congresso": congresso.por_dia(s, d, d, hoje).get(d) if city.uf == "DF" else None,
        "justificativa": None,  # etapa 2
        "normalizacao": {"base": "quarto de referência, com café, reembolsável, com taxas",
                         "cafe_valor": city.cafe_valor, "nao_reembolsavel_desconto_pct": city.nao_reembolsavel_desconto_pct},
    }

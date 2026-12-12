"""Consultas sobre o histórico gravado de mercado.

São a base que, nas próximas etapas, alimenta os relatórios semanais e as respostas
do agente (ex.: "como está o Réveillon?" → curva de preço do compset para 31/12
comparada com a do ano anterior na mesma antecedência). Tudo vem do que já foi
gravado e não gasta nenhuma busca.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.market.compset import peso
from app.models import CompetitorProperty, CompsetMember, Hotel, RateSnapshot


def curva_concorrente(s: Session, competitor_id: uuid.UUID, stay_date: date) -> list[dict]:
    """Como o preço de um concorrente para uma data evoluiu a cada coleta."""
    rows = s.scalars(select(RateSnapshot).where(RateSnapshot.competitor_id == competitor_id,
                                                RateSnapshot.stay_date == stay_date)
                     .order_by(RateSnapshot.coleta_dia)).all()
    return [{"coleta_dia": r.coleta_dia, "antecedencia": r.antecedencia_dias,
             "preco_norm": r.preco_norm, "status": r.status_disponibilidade, "excluido": r.excluded_reason}
            for r in rows]


def _pesos_base(s: Session, hotel: Hotel) -> dict[uuid.UUID, tuple[float, str]]:
    membros = s.execute(select(CompsetMember, CompetitorProperty)
                        .join(CompetitorProperty, CompetitorProperty.id == CompsetMember.competitor_id)
                        .where(CompsetMember.hotel_id == hotel.id, CompsetMember.ativo.is_(True))).all()
    return {c.id: (peso(hotel, m, c)[0], c.nome) for m, c in membros}


def curva_compset(s: Session, hotel: Hotel, stay_date: date) -> list[dict]:
    """Média ponderada do compset para uma data, a cada dia de coleta (curva por antecedência)."""
    pesos = _pesos_base(s, hotel)
    if not pesos:
        return []
    rows = s.scalars(select(RateSnapshot).where(RateSnapshot.competitor_id.in_(list(pesos)),
                                                RateSnapshot.stay_date == stay_date)).all()
    por_coleta: dict[date, list[RateSnapshot]] = defaultdict(list)
    for r in rows:
        por_coleta[r.coleta_dia].append(r)
    out = []
    for coleta in sorted(por_coleta):
        snaps = por_coleta[coleta]
        val = [(pesos[r.competitor_id][0], r.preco_norm) for r in snaps
               if r.preco_norm is not None and not r.excluded_reason and r.status_disponibilidade == "ok"]
        sw = sum(w for w, _ in val)
        media = (sum(Decimal(str(w / sw)) * p for w, p in val).quantize(Decimal("0.01")) if sw else None)
        indisp = [pesos[r.competitor_id][1] for r in snaps if r.status_disponibilidade != "ok"]
        out.append({"coleta_dia": coleta, "antecedencia": (stay_date - coleta).days, "media_ponderada": media,
                    "n": len(val), "indisponiveis": indisp})
    return out


def mesma_data_ano_anterior(stay_date: date) -> date:
    """Mesma data do ano anterior alinhada pelo dia da semana (364 dias antes)."""
    return stay_date - timedelta(days=364)


def comparar_ano_anterior(s: Session, hotel: Hotel, stay_date: date, antecedencia: int) -> dict:
    """Compset desta data vs. a data equivalente do ano anterior, na mesma antecedência."""
    atual = {p["antecedencia"]: p for p in curva_compset(s, hotel, stay_date)}
    ly_date = mesma_data_ano_anterior(stay_date)
    anterior = {p["antecedencia"]: p for p in curva_compset(s, hotel, ly_date)}

    def mais_proximo(curva: dict[int, dict]) -> dict | None:
        if not curva:
            return None
        k = min(curva, key=lambda a: abs(a - antecedencia))
        return curva[k] if abs(k - antecedencia) <= 3 else None

    a, b = mais_proximo(atual), mais_proximo(anterior)
    var = None
    if a and b and a["media_ponderada"] and b["media_ponderada"]:
        var = round(float(a["media_ponderada"] / b["media_ponderada"] - 1) * 100, 1)
    return {"stay_date": stay_date, "data_ano_anterior": ly_date, "antecedencia": antecedencia,
            "atual": a, "ano_anterior": b, "variacao_pct": var}


def resumo_concorrentes(s: Session, hotel: Hotel, inicio: date, fim: date, coleta: date) -> list[dict]:
    """Por concorrente, no período: índice médio vs. compset, esgotamentos e promoções."""
    pesos = _pesos_base(s, hotel)
    rows = s.scalars(select(RateSnapshot).where(RateSnapshot.competitor_id.in_(list(pesos) or [uuid.uuid4()]),
                                                RateSnapshot.coleta_dia == coleta,
                                                RateSnapshot.stay_date.between(inicio, fim))).all()
    por_data: dict[date, list[RateSnapshot]] = defaultdict(list)
    for r in rows:
        por_data[r.stay_date].append(r)
    idx: dict[uuid.UUID, list[float]] = defaultdict(list)
    for snaps in por_data.values():
        val = [r for r in snaps if r.preco_norm is not None and r.status_disponibilidade == "ok" and not r.excluded_reason]
        if len(val) < 2:
            continue
        media = sum(float(r.preco_norm) for r in val) / len(val)
        for r in val:
            idx[r.competitor_id].append(float(r.preco_norm) / media)
    out = []
    for cid, (_w, nome) in pesos.items():
        mine = [r for r in rows if r.competitor_id == cid]
        out.append({
            "competitor_id": cid, "nome": nome,
            "indice_medio_vs_compset": round(sum(idx[cid]) / len(idx[cid]), 3) if idx[cid] else None,
            "datas_esgotado": sorted(r.stay_date for r in mine if r.status_disponibilidade == "esgotado_confirmado"),
            "datas_ausente": sorted(r.stay_date for r in mine if r.status_disponibilidade == "ausente"),
            "promocoes": sorted(r.stay_date for r in mine if r.excluded_reason == "promo_pontual"),
        })
    return out

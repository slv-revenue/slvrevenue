"""Monta o calendário comparativo (visão mensal) e o detalhe de um dia."""

from __future__ import annotations

import calendar as cal
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.demand import pickup
from app.market import compset, congresso, events, tarifa_propria
from app.models import City, DailyOTB, Hotel


def _minha(cm: dict | None, pub: dict | None, hotel: Hotel, city: City) -> dict:
    """Escolhe a tarifa que entra na comparação e diz de onde ela veio.

    Prioridade: channel manager/CSV (oficial); sem ela, a tarifa pública coletada no Google.
    """
    pub_ok = pub if pub and pub["status"] == "ok" and pub["preco"] is not None else None
    if cm is not None:
        base = compset.preco_hotel_na_base(cm["preco"], hotel, city)
        return {"preco": cm["preco"], "base": base, "fonte": _fonte(cm),
                "publica_vs_cm_pct": tarifa_propria.diferenca_pct(pub_ok["preco_base_mercado"], base) if pub_ok else None}
    if pub_ok is not None:
        return {"preco": pub_ok["preco"], "base": pub_ok["preco_base_mercado"], "fonte": _fonte(pub_ok),
                "publica_vs_cm_pct": None}
    return {"preco": None, "base": None, "fonte": None, "publica_vs_cm_pct": None}


def _fonte(t: dict) -> dict:
    return {"tipo": t["tipo"], "rotulo": t["rotulo"], "em": t["em"], "coleta_dia": t.get("coleta_dia")}


def _publica(pub: dict | None, completo: bool = False) -> dict | None:
    if pub is None:
        return None
    out = {"preco": pub["preco"], "preco_base_mercado": pub["preco_base_mercado"], "status": pub["status"],
           "canal": pub.get("canal"), "fonte": _fonte(pub)}
    if completo:  # detalhe do dia: o menor preço do Google e o preço de cada site
        mg = pub.get("menor_google")
        out["menor_google"] = ({"preco": mg["preco"], "preco_base_mercado": mg["preco_base_mercado"],
                                "status": mg["status"], "fonte": _fonte(mg)} if mg else None)
        out["sites"] = pub.get("sites", [])
    return out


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
    cm = tarifa_propria.tarifas_cm(s, hotel, inicio, fim)
    pub = tarifa_propria.tarifas_publicas(s, hotel, inicio, fim, hoje)
    otb = _otb_atual(s, hotel, inicio, fim, hoje)
    futuras = [d for d in comp if d >= hoje]
    pk = pickup.calcular(s, hotel.id, futuras, hoje) if futuras else {}
    evs = events.eventos_no_periodo(s, hotel.city_id, inicio, fim)
    cong = congresso.por_dia(s, inicio, fim, hoje) if city.uf == "DF" else {}
    dias = []
    for d, c in comp.items():
        m = _minha(cm.get(d), pub.get(d), hotel, city)
        pos, dif = compset.posicao(m["base"], c.media_ponderada, hotel.tolerancia_calendario_pct)
        o = otb.get(d)
        p = pk.get(d)
        dias.append({
            "data": d, "dia_semana": d.weekday(),
            "minha_tarifa": m["preco"], "minha_tarifa_base_mercado": m["base"], "minha_tarifa_fonte": m["fonte"],
            "tarifa_publica": _publica(pub.get(d)), "publica_vs_cm_pct": m["publica_vs_cm_pct"],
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
    cm = tarifa_propria.tarifas_cm(s, hotel, d, d).get(d)
    pub = tarifa_propria.tarifas_publicas(s, hotel, d, d, hoje).get(d)
    m = _minha(cm, pub, hotel, city)
    pos, dif = compset.posicao(m["base"], c.media_ponderada, hotel.tolerancia_calendario_pct)
    p = pickup.calcular(s, hotel.id, [d], hoje).get(d) if d >= hoje else None
    return {
        "data": d, "minha_tarifa": m["preco"], "minha_tarifa_base_mercado": m["base"],
        "minha_tarifa_fonte": m["fonte"], "posicao": pos, "diferenca_pct": dif,
        # todas as fontes da tarifa do hotel nesta data, para conferir paridade
        "fontes_minha_tarifa": {
            "channel_manager": ({"preco": cm["preco"], "preco_base_mercado": compset.preco_hotel_na_base(
                cm["preco"], hotel, city), "fonte": _fonte(cm)} if cm else None),
            "publica": _publica(pub, completo=True),
            "publica_vs_cm_pct": m["publica_vs_cm_pct"],
            "canal_selecionado": hotel.canal_tarifa_publica,
            "propriedade_mercado_vinculada": hotel.propriedade_mercado_id is not None,
        },
        "compset_media_ponderada": c.media_ponderada, "compset_mediana": c.mediana,
        "compset_indisponivel_pct": c.peso_indisponivel_pct, "compset_alertas": c.alertas,
        "canal_compset": city.canal_compset,
        "concorrentes": sorted([{
            "competitor_id": ln.competitor_id, "nome": ln.nome, "preco_bruto": ln.preco_bruto,
            "preco_normalizado": ln.preco_norm, "status": ln.status, "alerta": ln.alerta,
            "peso_efetivo": round(ln.peso_efetivo, 4), "fatores_peso": ln.fatores, "coleta_dia": ln.coleta_dia,
            "origem_preco": ln.origem,
        } for ln in c.linhas], key=lambda x: (x["preco_normalizado"] is None, x["preco_normalizado"] or 0)),
        "pickup": p.__dict__ if p else None,
        "eventos": [{"nome": e.nome, "categoria": e.categoria, "impacto_ocup_pct": e.impacto_ocup_pct, "fonte": e.fonte}
                    for e in events.eventos_no_periodo(s, hotel.city_id, d, d)],
        "congresso": congresso.por_dia(s, d, d, hoje).get(d) if city.uf == "DF" else None,
        "justificativa": None,  # etapa 2
        "normalizacao": {"base": "quarto de referência, com café, reembolsável, com taxas",
                         "cafe_valor": city.cafe_valor, "nao_reembolsavel_desconto_pct": city.nao_reembolsavel_desconto_pct},
    }

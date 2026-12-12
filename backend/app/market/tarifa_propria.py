"""Tarifa do próprio hotel e a fonte de cada preço.

Há duas origens possíveis para "minha tarifa":

1. **Channel manager / CSV** (`hotel_rate`): a tarifa de referência que o hotel publica
   (quarto base, tarifa dinâmica). É a fonte oficial e a que o motor vai alterar na etapa 2.
2. **Tarifa pública** (`rate_snapshot` da `hotel.propriedade_mercado_id`): a menor tarifa
   que o Google Hotels mostra para o hotel, coletada na mesma busca diária do compset e
   normalizada na mesma base do mercado. Não depende de integração e serve para conferir
   paridade (o que o hóspede vê vs. o que está no channel manager).

Quando há as duas, a posição no calendário usa a do channel manager/CSV; sem ela, usa a
pública. Pickup e ocupação continuam dependendo de reservas (CM ou CSV): a busca pública
mostra preço, não vendas.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.integrations.rates.base import Engine
from app.market.normalization import ultima_visao
from app.models import CompetitorProperty, Hotel, HotelRate, RatePlan, RawFetch, RoomType

ROTULO_PROVEDOR = {
    "serpapi": "Google Hotels (via SerpApi)",
    "simulated": "Google Hotels (simulado)",
    "replay": "Google Hotels (resposta gravada)",
}
ROTULO_CM = {
    "sandbox": "Channel manager (sandbox)",
    "csv": "Importação CSV",
    "omnibees": "Omnibees",
}


def rotulo_cm(fonte: str | None) -> str:
    if not fonte or fonte == "desconhecida":
        return "Channel manager/CSV"
    return ROTULO_CM.get(fonte, f"Channel manager ({fonte})")


def tipo_cm(fonte: str | None) -> str:
    return "csv" if fonte == "csv" else "channel_manager"


def tarifas_cm(s: Session, hotel: Hotel, inicio: date, fim: date) -> dict[date, dict]:
    """Tarifa de referência (quarto base × tarifa dinâmica) lida do CM ou do CSV."""
    rt = s.scalar(select(RoomType).where(RoomType.hotel_id == hotel.id, RoomType.is_base.is_(True)))
    rp = s.scalar(select(RatePlan).where(RatePlan.hotel_id == hotel.id, RatePlan.dinamico.is_(True),
                                         RatePlan.derivado_de.is_(None)))
    if rt is None or rp is None:
        return {}
    rows = s.execute(select(HotelRate.stay_date, HotelRate.preco, HotelRate.fonte, HotelRate.lido_em).where(
        HotelRate.hotel_id == hotel.id, HotelRate.room_type_id == rt.id, HotelRate.rate_plan_id == rp.id,
        HotelRate.stay_date.between(inicio, fim))).all()
    return {d: {"preco": p, "tipo": tipo_cm(f), "fonte": f, "rotulo": rotulo_cm(f), "em": em}
            for d, p, f, em in rows}


def tarifas_publicas(s: Session, hotel: Hotel, inicio: date, fim: date, ate: date) -> dict[date, dict]:
    """Última tarifa pública coletada do próprio hotel por data (sem nenhuma busca nova)."""
    pid = hotel.propriedade_mercado_id
    if pid is None:
        return {}
    snaps = ultima_visao(s, [pid], (inicio, fim), ate)
    if not snaps:
        return {}
    coletas = {sn.coleta_dia for sn in snaps.values()}
    fetches: dict[date, tuple[str, datetime]] = {
        dia: (prov, em) for dia, prov, em in s.execute(
            select(RawFetch.coleta_dia, func.min(RawFetch.provider), func.max(RawFetch.coletado_em))
            .where(RawFetch.competitor_id == pid, RawFetch.engine == Engine.CALENDAR,
                   RawFetch.coleta_dia.in_(list(coletas)), RawFetch.status.in_(("ok", "empty")))
            .group_by(RawFetch.coleta_dia)).all()
    }
    out: dict[date, dict] = {}
    for (_, d), sn in snaps.items():
        prov, em = fetches.get(sn.coleta_dia, (None, None))
        out[d] = {
            "preco": sn.preco_bruto, "preco_base_mercado": sn.preco_norm, "status": sn.status_disponibilidade,
            "tipo": "google_hotels", "fonte": prov, "rotulo": ROTULO_PROVEDOR.get(prov or "", "Google Hotels"),
            "coleta_dia": sn.coleta_dia, "em": em,
        }
    return out


def diferenca_pct(a: Decimal | None, b: Decimal | None) -> float | None:
    """Quanto `a` está acima (+) ou abaixo (−) de `b`, em %."""
    if a is None or b is None or b == 0:
        return None
    return round(float(a / b - 1) * 100, 1)


def vincular(s: Session, hotel: Hotel, property_token: str, nome: str | None = None,
             inclui_cafe: bool | None = None, reembolsavel: bool | None = None) -> dict:
    """Liga o hotel à sua propriedade no Google Hotels (cria a propriedade de mercado se preciso).

    A propriedade é de mercado (sem tenant): se outro cliente já tem esse hotel no compset,
    a mesma coleta serve aos dois. Nada na tabela de mercado registra qual cliente é o hotel.
    """
    prop = s.scalar(select(CompetitorProperty).where(CompetitorProperty.property_token == property_token))
    ja_existia = prop is not None
    if prop is None:
        prop = CompetitorProperty(city_id=hotel.city_id, nome=nome or hotel.nome, property_token=property_token,
                                  categoria=hotel.categoria, nota=hotel.nota, lat=hotel.lat, lng=hotel.lng,
                                  menor_tarifa_inclui_cafe=inclui_cafe, menor_tarifa_reembolsavel=reembolsavel)
        s.add(prop)
        s.flush()
    else:
        if prop.city_id != hotel.city_id:
            raise ValueError("a propriedade encontrada é de outra cidade")
        if inclui_cafe is not None:
            prop.menor_tarifa_inclui_cafe = inclui_cafe
        if reembolsavel is not None:
            prop.menor_tarifa_reembolsavel = reembolsavel
        prop.ativo = True
    anterior = hotel.propriedade_mercado_id
    hotel.propriedade_mercado_id = prop.id
    s.flush()
    return {"id": prop.id, "ja_existia": ja_existia, "anterior": str(anterior) if anterior else None}

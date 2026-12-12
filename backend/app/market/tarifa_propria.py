"""Tarifa do próprio hotel e a fonte de cada preço.

Há duas origens possíveis para "minha tarifa":

1. **Channel manager / CSV** (`hotel_rate`): a tarifa de referência que o hotel publica
   (quarto base, tarifa dinâmica). É a fonte oficial e a que o motor vai alterar na etapa 2.
2. **Tarifa pública** (`hotel.propriedade_mercado_id` no Google Hotels). Por padrão vale o
   preço de **um site** (`hotel.canal_tarifa_publica`, padrão Booking.com), que vem da busca
   de detalhe em rodízio (poucas datas por dia). Sem canal escolhido, vale o menor preço do
   Google, da busca diária de calendário do compset. Tudo levado à base do mercado. Não
   depende de integração e serve para conferir paridade (o hóspede vê vs. channel manager).

Quando há as duas, a posição no calendário usa a do channel manager/CSV; sem ela, usa a
pública. Pickup e ocupação continuam dependendo de reservas (CM ou CSV): a busca pública
mostra preço, não vendas.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.integrations.rates.base import Engine
from app.market.normalization import ultima_visao
from app.models import City, CompetitorProperty, Hotel, HotelRate, RatePlan, RateObservation, RawFetch, RoomType

ROTULO_PROVEDOR = {
    "serpapi": "Google Hotels (via SerpApi)",
    "simulated": "Google Hotels (simulado)",
    "replay": "Google Hotels (resposta gravada)",
}
ROTULO_CM = {
    "sandbox": "Channel manager (sandbox)",
    "csv": "Importação CSV",
    "omnibees": "Omnibees",
    "escada": "Escada BAR × fator do canal (plano de carga)",
}


def rotulo_cm(fonte: str | None) -> str:
    if not fonte or fonte == "desconhecida":
        return "Channel manager/CSV"
    return ROTULO_CM.get(fonte, f"Channel manager ({fonte})")


def tipo_cm(fonte: str | None) -> str:
    if fonte in ("csv", "escada"):
        return fonte
    return "channel_manager"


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


JANELA_DETALHE = 30  # dias: preço por site mais antigo que isso não vale mais


def _canal_igual(escolhido: str | None, canal: str | None) -> bool:
    if not escolhido or not canal:
        return False
    a, b = escolhido.strip().casefold(), canal.strip().casefold()
    return a == b or b.startswith(a)


def normalizar_oferta(preco: Decimal, inclui_cafe: bool | None, reembolsavel: bool | None,
                      prop: CompetitorProperty, city: City) -> Decimal:
    """Leva o preço de um site à base do mercado. Sem a informação na oferta, usa o cadastro do hotel."""
    cafe = inclui_cafe if inclui_cafe is not None else prop.menor_tarifa_inclui_cafe
    reemb = reembolsavel if reembolsavel is not None else prop.menor_tarifa_reembolsavel
    p = Decimal(preco)
    if cafe is False:
        p += Decimal(city.cafe_valor)
    if reemb is False:
        p = p / (Decimal("1") - Decimal(str(city.nao_reembolsavel_desconto_pct)) / 100)
    return (p * Decimal(str(prop.fator_normalizacao))).quantize(Decimal("0.01"))


def precos_por_site(s: Session, hotel: Hotel, inicio: date, fim: date, ate: date) -> dict[date, dict]:
    """Preço de cada site (busca de detalhe mais recente por data). {data: {coleta_dia, em, sites}}."""
    pid = hotel.propriedade_mercado_id
    if pid is None:
        return {}
    prop = s.get(CompetitorProperty, pid)
    city = s.get(City, hotel.city_id)
    obs = s.scalars(
        select(RateObservation)
        .where(RateObservation.competitor_id == pid, RateObservation.fonte == "detail",
               RateObservation.stay_date.between(inicio, fim), RateObservation.coleta_dia <= ate,
               RateObservation.coleta_dia >= ate - timedelta(days=JANELA_DETALHE))
    ).all()
    # buscas de detalhe sem nenhuma oferta (hotel sem disponibilidade no Google)
    vazias = s.execute(select(RawFetch.params, RawFetch.coleta_dia, RawFetch.coletado_em).where(
        RawFetch.competitor_id == pid, RawFetch.engine == Engine.DETAIL, RawFetch.status.in_(("ok", "empty")),
        RawFetch.coleta_dia <= ate, RawFetch.coleta_dia >= ate - timedelta(days=JANELA_DETALHE))).all()
    ultima: dict[date, tuple[date, datetime]] = {}
    for params, coleta, em in vazias:
        try:
            d = date.fromisoformat(params["check_in_date"])
        except (KeyError, TypeError, ValueError):
            continue
        if inicio <= d <= fim and (d not in ultima or (coleta, em) > ultima[d]):
            ultima[d] = (coleta, em)
    out: dict[date, dict] = {d: {"coleta_dia": c, "em": em, "sites": {}} for d, (c, em) in ultima.items()}
    for o in obs:
        atual = out.get(o.stay_date)
        if atual is None or o.coleta_dia != atual["coleta_dia"]:
            continue  # só a busca mais recente da data
        canal = o.canal or "Google Hotels"
        site = {"canal": canal, "preco": o.preco, "quarto": o.quarto_desc, "inclui_cafe": o.inclui_cafe,
                "reembolsavel": o.reembolsavel, "oficial": bool(o.oficial),
                "preco_base_mercado": normalizar_oferta(o.preco, o.inclui_cafe, o.reembolsavel, prop, city)}
        if canal not in atual["sites"] or o.preco < atual["sites"][canal]["preco"]:
            atual["sites"][canal] = site
    for v in out.values():
        v["sites"] = sorted(v["sites"].values(), key=lambda x: x["preco"])
    return out


def tarifas_publicas(s: Session, hotel: Hotel, inicio: date, fim: date, ate: date) -> dict[date, dict]:
    """Tarifa pública do próprio hotel por data (sem nenhuma busca nova).

    Com `hotel.canal_tarifa_publica` (padrão Booking.com), vale o preço desse site na busca de
    detalhe mais recente; sem preço do site para a data, `preco` fica vazio e `status` explica.
    Com o canal vazio, vale o menor preço do Google (calendário). Em todos os casos o menor preço
    do Google e a lista de sites vão junto, para conferência.
    """
    pid = hotel.propriedade_mercado_id
    if pid is None:
        return {}
    snaps = ultima_visao(s, [pid], (inicio, fim), ate)
    por_site = precos_por_site(s, hotel, inicio, fim, ate)
    coletas = {sn.coleta_dia for sn in snaps.values()}
    fetches: dict[date, tuple[str, datetime]] = {
        dia: (prov, em) for dia, prov, em in s.execute(
            select(RawFetch.coleta_dia, func.min(RawFetch.provider), func.max(RawFetch.coletado_em))
            .where(RawFetch.competitor_id == pid, RawFetch.engine == Engine.CALENDAR,
                   RawFetch.coleta_dia.in_(list(coletas) or [date.min]), RawFetch.status.in_(("ok", "empty")))
            .group_by(RawFetch.coleta_dia)).all()
    }
    canal = hotel.canal_tarifa_publica
    out: dict[date, dict] = {}
    for d in sorted({d for _, d in snaps} | set(por_site)):
        sn = snaps.get((pid, d))
        menor = None
        if sn is not None:
            prov, em = fetches.get(sn.coleta_dia, (None, None))
            menor = {"preco": sn.preco_bruto, "preco_base_mercado": sn.preco_norm, "status": sn.status_disponibilidade,
                     "tipo": "google_hotels", "fonte": prov, "canal": None,
                     "rotulo": "Menor preço no " + ROTULO_PROVEDOR.get(prov or "", "Google Hotels"),
                     "coleta_dia": sn.coleta_dia, "em": em}
        det = por_site.get(d)
        sites = det["sites"] if det else []
        if not canal:
            if menor is None:
                continue
            item = dict(menor)
        else:
            escolhido = next((x for x in sites if _canal_igual(canal, x["canal"])), None)
            base = {"tipo": "google_hotels", "fonte": "google_hotels", "canal": canal,
                    "rotulo": f"{canal} (via Google Hotels)",
                    "coleta_dia": det["coleta_dia"] if det else None, "em": det["em"] if det else None}
            if escolhido is not None:
                item = {**base, "preco": escolhido["preco"], "preco_base_mercado": escolhido["preco_base_mercado"],
                        "status": "ok"}
            else:
                # sem_coleta: a data ainda não entrou no rodízio; sem_site: o site não apareceu na busca
                item = {**base, "preco": None, "preco_base_mercado": None,
                        "status": "sem_site" if det else "sem_coleta"}
        item["menor_google"] = menor
        item["sites"] = sites
        out[d] = item
    return out


def canais_vistos(s: Session, hotel: Hotel, hoje: date) -> list[str]:
    if hotel.propriedade_mercado_id is None:
        return []
    return sorted(c for c in s.scalars(select(RateObservation.canal).distinct().where(
        RateObservation.competitor_id == hotel.propriedade_mercado_id, RateObservation.fonte == "detail",
        RateObservation.canal.is_not(None), RateObservation.coleta_dia >= hoje - timedelta(days=JANELA_DETALHE))))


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

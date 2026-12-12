"""Compset ponderado por hotel.

Peso de cada concorrente:
    w = peso_manual × (1,5 se principal) × f_categoria × f_distância × f_nota
    f_categoria = 1 / (1 + 0,5·|Δ estrelas|)
    f_distância = 1 / (1 + km/5)
    f_nota      = 1 / (1 + |Δ nota|)
Fatores sem dado (categoria, coordenadas ou nota ausentes) valem 1. Os pesos são
renormalizados por data, só entre os concorrentes com tarifa válida.

A média usa SEMPRE todos os preços que a consulta trouxe (decisão do especialista,
12/12/2026). Preços fora do padrão não saem da média: ganham um `alerta` na linha e a
data conta quantos alertas tem (`CompsetDia.alertas`), para revisão antes de usar.

Alertas (o preço de cada concorrente é dividido pelo seu próprio nível típico, mediana
em ±28 dias, o que torna comparáveis hotéis de categorias diferentes):
  - "promo_pontual": marcado na normalização (preço bem abaixo do mesmo dia da semana).
  - "atipico_proprio_nivel": índice acima de 2,5× ou abaixo de 0,4× o próprio nível
    (vale com qualquer número de concorrentes).
  - "atipico_compset": z robusto (MAD, piso de 0,10 no índice) acima de 3,5 entre os
    concorrentes da data (mínimo de 4).
"""

from __future__ import annotations

import math
import statistics
import uuid
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.market.normalization import ultima_visao
from app.models import City, CompetitorProperty, CompsetMember, Hotel

Z_LIMIAR = 3.5
JANELA_NIVEL = 28
INDICE_MAX = 2.5   # preço > 2,5× o nível típico do próprio concorrente
INDICE_MIN = 0.4   # preço < 0,4× o nível típico
MAD_PISO = 0.10    # piso do MAD do índice no teste entre concorrentes


def _km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def peso(hotel: Hotel, m: CompsetMember, c: CompetitorProperty) -> tuple[float, dict]:
    f_cat = 1 / (1 + 0.5 * abs(c.categoria - hotel.categoria)) if c.categoria and hotel.categoria else 1.0
    f_dist, km = 1.0, None
    if None not in (c.lat, c.lng, hotel.lat, hotel.lng):
        km = _km(hotel.lat, hotel.lng, c.lat, c.lng)
        f_dist = 1 / (1 + km / 5)
    f_nota = 1 / (1 + abs(c.nota - hotel.nota)) if c.nota and hotel.nota else 1.0
    w = m.peso_manual * (1.5 if m.principal else 1.0) * f_cat * f_dist * f_nota
    return w, {"manual": m.peso_manual, "principal": m.principal, "categoria": round(f_cat, 3),
               "distancia": round(f_dist, 3), "km": round(km, 2) if km is not None else None, "nota": round(f_nota, 3)}


def membros_ativos(s: Session, hotel: Hotel) -> list[tuple[CompsetMember, CompetitorProperty]]:
    """Membros ativos do compset. O próprio hotel nunca entra na média, mesmo se cadastrado nele."""
    q = (select(CompsetMember, CompetitorProperty)
         .join(CompetitorProperty, CompetitorProperty.id == CompsetMember.competitor_id)
         .where(CompsetMember.hotel_id == hotel.id, CompsetMember.ativo.is_(True)))
    if hotel.propriedade_mercado_id is not None:
        q = q.where(CompetitorProperty.id != hotel.propriedade_mercado_id)
    return [(m, c) for m, c in s.execute(q).all()]


@dataclass
class LinhaConcorrente:
    competitor_id: uuid.UUID
    nome: str
    peso_base: float
    fatores: dict
    preco_bruto: Decimal | None
    preco_norm: Decimal | None
    status: str  # ok | ausente | esgotado_confirmado | sem_dado
    alerta: str | None  # promo_pontual | atipico_proprio_nivel | atipico_compset (continua na média)
    coleta_dia: date | None
    peso_efetivo: float = 0.0
    origem: str | None = None  # canal | fator | menor_preco (com city.canal_compset)


@dataclass
class CompsetDia:
    stay_date: date
    media_ponderada: Decimal | None
    mediana: Decimal | None
    n_validos: int
    peso_indisponivel_pct: float  # % do peso do compset sem disponibilidade (compressão)
    linhas: list[LinhaConcorrente] = field(default_factory=list)
    alertas: int = 0  # concorrentes com preço fora do padrão na data (entram na média)


def calcular(s: Session, hotel: Hotel, inicio: date, fim: date, ate: date) -> dict[date, CompsetDia]:
    membros = membros_ativos(s, hotel)
    pesos = {c.id: (peso(hotel, m, c), c) for m, c in membros}
    # janela ampliada: o nível típico não pode depender só do período pedido
    # (no detalhe de um único dia, o próprio preço atípico viraria a referência)
    snaps = ultima_visao(s, list(pesos), (inicio - timedelta(days=JANELA_NIVEL), fim + timedelta(days=JANELA_NIVEL)), ate)

    # nível típico de cada concorrente (mediana na janela) para o índice relativo
    nivel: dict[uuid.UUID, float] = {}
    for cid in pesos:
        vals = [float(sn.preco_norm) for (c2, _), sn in snaps.items()
                if c2 == cid and sn.preco_norm is not None and not sn.excluded_reason]
        if vals:
            nivel[cid] = statistics.median(vals)

    out: dict[date, CompsetDia] = {}
    d = inicio
    while d <= fim:
        linhas: list[LinhaConcorrente] = []
        for cid, ((w, fat), c) in pesos.items():
            sn = snaps.get((cid, d))
            if sn is None:
                linhas.append(LinhaConcorrente(cid, c.nome, w, fat, None, None, "sem_dado", None, None))
                continue
            linhas.append(LinhaConcorrente(cid, c.nome, w, fat, sn.preco_bruto, sn.preco_norm,
                                           sn.status_disponibilidade, sn.excluded_reason, sn.coleta_dia,
                                           origem=sn.origem_preco))
        validos = [ln for ln in linhas if ln.status == "ok" and ln.preco_norm is not None]
        idx = {ln.competitor_id: float(ln.preco_norm) / nivel[ln.competitor_id]
               for ln in validos if nivel.get(ln.competitor_id)}
        # 1. contra o próprio nível típico (independe de quantos concorrentes há na data)
        fora_do_nivel = set()
        for ln in validos:
            v = idx.get(ln.competitor_id)
            if v is not None and not (INDICE_MIN <= v <= INDICE_MAX):
                ln.alerta = "atipico_proprio_nivel"
                fora_do_nivel.add(ln.competitor_id)
        # 2. contra os outros concorrentes da data (sem os já marcados no passo 1)
        pares = {cid: v for cid, v in idx.items() if cid not in fora_do_nivel}
        if len(pares) >= 4:
            med = statistics.median(pares.values())
            mad = max(statistics.median(abs(v - med) for v in pares.values()), MAD_PISO)
            for ln in validos:
                v = pares.get(ln.competitor_id)
                if v is not None and abs(0.6745 * (v - med) / mad) > Z_LIMIAR:
                    ln.alerta = "atipico_compset"
        soma_w = sum(ln.peso_base for ln in validos)
        for ln in validos:
            ln.peso_efetivo = ln.peso_base / soma_w if soma_w else 0
        media = (sum(Decimal(str(ln.peso_efetivo)) * ln.preco_norm for ln in validos).quantize(Decimal("0.01"))
                 if validos else None)
        mediana = Decimal(str(statistics.median([float(ln.preco_norm) for ln in validos]))).quantize(Decimal("0.01")) \
            if validos else None
        w_total = sum(ln.peso_base for ln in linhas if ln.status != "sem_dado") or 0
        w_indisp = sum(ln.peso_base for ln in linhas if ln.status in ("ausente", "esgotado_confirmado"))
        out[d] = CompsetDia(d, media, mediana, len(validos),
                            round(100 * w_indisp / w_total, 1) if w_total else 0.0, linhas,
                            alertas=sum(1 for ln in validos if ln.alerta))
        d += timedelta(days=1)
    return out


def preco_hotel_na_base(preco: Decimal, hotel: Hotel, city: City) -> Decimal:
    """Leva a tarifa de referência do hotel para a base do mercado (com café, reembolsável)."""
    p = preco
    if not hotel.ref_inclui_cafe:
        p += Decimal(city.cafe_valor)
    if not hotel.ref_reembolsavel:
        p = p / (Decimal("1") - Decimal(str(city.nao_reembolsavel_desconto_pct)) / 100)
    return p.quantize(Decimal("0.01"))


def posicao(preco_base: Decimal | None, media: Decimal | None, tolerancia_pct: float) -> tuple[str | None, float | None]:
    if preco_base is None or media is None or media == 0:
        return None, None
    dif = float(preco_base / media - 1) * 100
    if dif > tolerancia_pct:
        return "mais_caro", round(dif, 1)
    if dif < -tolerancia_pct:
        return "mais_barato", round(dif, 1)
    return "alinhado", round(dif, 1)

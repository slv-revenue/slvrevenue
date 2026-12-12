"""Planejamento e execução da coleta de mercado, com o mínimo de buscas.

Princípios:
1. **Uma coleta por concorrente por cidade**, não por hotel cliente. O concorrente é
   coletado uma vez por dia, mesmo que esteja no compset de 5 clientes.
2. **O calendário é a base.** Uma busca do Price Calendar cobre o horizonte inteiro de
   datas, então a política "diário para 30 dias e semanal para o resto" sai de graça.
3. **Busca de detalhe só com motivo:** confirmar "esgotado" (sumiu do calendário) ou
   calibrar a normalização (1 vez por mês por concorrente, 2 datas).
4. **Orçamento:** o planejador nunca passa do limite mensal. Se a projeção estourar,
   concorrentes de menor peso passam a ser coletados a cada 2 ou 3 dias.
5. **O próprio hotel entra na mesma coleta:** quem tem `hotel.propriedade_mercado_id`
   ganha 1 busca de calendário por dia (motivo `calendar_proprio`), com prioridade de
   concorrente principal. Assim a tarifa pública do hotel sai do mesmo lugar e na mesma
   base que a do compset. Não há confirmação de "esgotado" para ele (o hotel sabe a
   própria disponibilidade).
   O preço **por site** (Booking.com, site oficial...) só vem da busca de detalhe, 1 busca
   por data: `canal_proprio` busca `RM_CANAL_PROPRIO_DATAS_DIA` datas por dia em rodízio nos
   próximos `RM_CANAL_PROPRIO_HORIZONTE` dias, sempre as que estão há mais tempo sem coleta.
   O mesmo rodízio vale para os **concorrentes** quando a cidade escolhe um site para o compset
   (`city.canal_compset`, ex.: Booking.com): `canal_compset` busca `RM_CANAL_COMPSET_DATAS_DIA` datas
   por concorrente por dia nos próximos `RM_CANAL_COMPSET_HORIZONTE` dias. As demais datas usam o
   menor preço do calendário ajustado pelo fator site/menor preço aprendido (normalização).
6. **Nunca repetir busca no mesmo dia:** se já há coleta OK hoje, não busca de novo.
   Falhas são retentadas pela fila; o bruto de toda resposta fica em raw_fetch.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.integrations.rates.base import Engine, FetchRecord, RateSource
from app.integrations.rates.factory import parser_for
from app.integrations.rates.serpapi import params_hash
from app.market import budget
from app.models import (
    City,
    CompetitorProperty,
    CompsetMember,
    Hotel,
    RateObservation,
    RateSnapshot,
    RawFetch,
)

SOLDOUT_MAX_LEAD = 60
CALIBRATION_DAYS = 30
MAX_DETAIL_PER_DAY = 6  # teto de buscas de detalhe por dia (esgotado + calibração)
CALIBRATION_PER_DAY = 2


@dataclass
class PlanItem:
    motivo: str  # calendar_daily | soldout_check | calibration
    engine: str
    competitor_id: uuid.UUID
    params: dict[str, Any]
    stay_date: date | None = None
    prioridade: float = 0.0


@dataclass
class Plano:
    cidade_id: uuid.UUID
    hoje: date
    itens: list[PlanItem] = field(default_factory=list)
    adiados: list[dict] = field(default_factory=list)  # concorrentes adiados por orçamento
    orcamento: dict = field(default_factory=dict)


def _base_params(settings: Settings) -> dict[str, Any]:
    return {"gl": settings.gl, "hl": settings.hl, "currency": settings.currency}


# Tokens criados por `python -m app.cli demo`: não existem no Google e nunca vão para um provedor pago.
TOKEN_DEMO = "demo-"
PROVEDORES_SEM_CUSTO = ("simulated", "replay")


def concorrentes_ativos(s: Session, city_id: uuid.UUID,
                        provider: str | None = None) -> list[tuple[CompetitorProperty, float, bool]]:
    """(concorrente, soma de pesos manuais nos compsets, é principal de alguém).

    Com um provedor pago, os concorrentes do ambiente demo (token "demo-...") ficam de fora.
    """
    filtros = [CompetitorProperty.city_id == city_id, CompetitorProperty.ativo.is_(True),
               CompsetMember.ativo.is_(True), CompetitorProperty.property_token.is_not(None)]
    if provider is not None and provider not in PROVEDORES_SEM_CUSTO:
        filtros.append(CompetitorProperty.property_token.not_like(f"{TOKEN_DEMO}%"))
    rows = s.execute(
        select(CompetitorProperty, func.sum(CompsetMember.peso_manual), func.bool_or(CompsetMember.principal))
        .join(CompsetMember, CompsetMember.competitor_id == CompetitorProperty.id)
        .where(*filtros)
        .group_by(CompetitorProperty.id)
    ).all()
    return [(c, float(w or 0), bool(p)) for c, w, p in rows]


def params_calendario(settings: Settings, property_token: str, hoje: date) -> dict[str, Any]:
    """Price Calendar: a SerpApi exige start_date e end_date (sem eles a busca falha sem custo)."""
    return {**_base_params(settings), "property_token": property_token, "adults": settings.adults,
            "start_date": hoje.isoformat(),
            "end_date": (hoje + timedelta(days=settings.calendar_dias)).isoformat()}


def propriedades_proprias(s: Session, city_id: uuid.UUID) -> set[uuid.UUID]:
    """Propriedades de mercado que são hotéis clientes (tarifa pública do próprio hotel)."""
    return set(s.scalars(select(Hotel.propriedade_mercado_id).where(
        Hotel.city_id == city_id, Hotel.propriedade_mercado_id.is_not(None))))


def _com_proprias(s: Session, city_id: uuid.UUID, comps: list[tuple[CompetitorProperty, float, bool]],
                  provider: str | None = None) -> list[tuple[CompetitorProperty, float, bool]]:
    """Acrescenta à lista de coleta os hotéis clientes (como principais), sem duplicar."""
    proprias = propriedades_proprias(s, city_id)
    ja = {c.id for c, _, _ in comps}
    filtros = [CompetitorProperty.id.in_(list(proprias - ja) or [uuid.uuid4()]), CompetitorProperty.ativo.is_(True),
               CompetitorProperty.property_token.is_not(None)]
    if provider is not None and provider not in PROVEDORES_SEM_CUSTO:
        filtros.append(CompetitorProperty.property_token.not_like(f"{TOKEN_DEMO}%"))
    extra = s.scalars(select(CompetitorProperty).where(*filtros)).all()
    out = [(c, w, p or c.id in proprias) for c, w, p in comps]
    return out + [(c, 0.0, True) for c in extra]


def datas_canal_proprio(s: Session, settings: Settings, competitor_id: uuid.UUID, hoje: date) -> list[date]:
    return datas_rodizio(s, competitor_id, "canal_proprio", settings.canal_proprio_datas_dia,
                         settings.canal_proprio_horizonte, hoje)


def datas_rodizio(s: Session, competitor_id: uuid.UUID, motivo: str, n: int, h: int, hoje: date) -> list[date]:
    """Datas do rodízio de hoje: as há mais tempo sem busca de detalhe (nunca buscadas primeiro, depois as
    mais próximas). Não repete data já buscada hoje."""
    if n <= 0 or h <= 0:
        return []
    ultima: dict[date, date] = {}
    for params, coleta in s.execute(select(RawFetch.params, RawFetch.coleta_dia).where(
            RawFetch.competitor_id == competitor_id, RawFetch.motivo == motivo,
            RawFetch.status.in_(("ok", "empty")), RawFetch.coleta_dia >= hoje - timedelta(days=h))):
        try:
            d = date.fromisoformat(params["check_in_date"])
        except (KeyError, TypeError, ValueError):
            continue
        ultima[d] = max(coleta, ultima.get(d, coleta))
    candidatas = [hoje + timedelta(days=i) for i in range(h)]
    candidatas = [d for d in candidatas if ultima.get(d) != hoje]
    candidatas.sort(key=lambda d: (ultima.get(d, date.min), d))
    return candidatas[:n]


def _ultima_coleta_ok(s: Session, competitor_id: uuid.UUID, engine: str) -> date | None:
    return s.scalar(
        select(func.max(RawFetch.coleta_dia)).where(
            RawFetch.competitor_id == competitor_id, RawFetch.engine == engine,
            RawFetch.status.in_(("ok", "empty")))
    )


def planejar_rotina(s: Session, settings: Settings, provider: str, city_id: uuid.UUID, hoje: date) -> Plano:
    orc = budget.orcamento(s, provider, settings.search_budget_month, settings.search_budget_reserve_pct, hoje)
    plano = Plano(city_id, hoje, orcamento=orc.as_dict())
    proprias = propriedades_proprias(s, city_id)
    comps = _com_proprias(s, city_id, concorrentes_ativos(s, city_id, provider), provider)
    base = _base_params(settings)

    # --- 1. calendário: ordenado por importância
    comps.sort(key=lambda t: (not t[2], -t[1]))
    pendentes = []
    for c, peso, principal in comps:
        ultima = _ultima_coleta_ok(s, c.id, Engine.CALENDAR)
        if ultima == hoje:
            continue  # já coletado hoje
        dias_desde = (hoje - ultima).days if ultima else 999
        pendentes.append((c, peso, principal, dias_desde))

    # preço por site do próprio hotel: entra no ritmo diário antes de espaçar os concorrentes,
    # para o orçamento não acabar no fim do mês. Os principais (incluindo o calendário do próprio
    # hotel) são sempre coletados; o que sobra do ritmo diário vai para as datas por site.
    n_principais = sum(1 for _, _, p, _ in pendentes if p)
    vaga_canal = max(0, int(orc.por_dia_rotina) - n_principais)
    canal_hoje: list[tuple[str, CompetitorProperty, date]] = []
    # só para hotéis com canal escolhido: canal vazio (ex.: minha tarifa pela escada BAR) = sem busca por site
    com_canal = set(s.scalars(select(Hotel.propriedade_mercado_id).where(
        Hotel.city_id == city_id, Hotel.propriedade_mercado_id.is_not(None),
        Hotel.canal_tarifa_publica.is_not(None), Hotel.canal_tarifa_publica != "")))
    for c, _, _ in comps:
        if c.id in proprias and c.id in com_canal:
            canal_hoje += [("canal_proprio", c, d) for d in datas_canal_proprio(s, settings, c.id, hoje)]
    if len(canal_hoje) > vaga_canal:
        plano.orcamento["datas_por_site_cortadas"] = len(canal_hoje) - vaga_canal
        canal_hoje = canal_hoje[:vaga_canal]
    # preço do site escolhido para o compset (ex.: Booking.com): rodízio por concorrente, intercalado
    # (1ª data de cada um, depois a 2ª...), principais primeiro; o próprio hotel fica de fora. Só usa o
    # que sobra do ritmo diário depois do calendário de todos (o fator depende do calendário).
    city = s.get(City, city_id)
    if city is not None and city.canal_compset:
        listas = [[("canal_compset", c, d) for d in datas_rodizio(
            s, c.id, "canal_compset", settings.canal_compset_datas_dia, settings.canal_compset_horizonte, hoje)]
            for c, _, _ in comps if c.id not in proprias]
        compset_hoje = []
        for i in range(max((len(x) for x in listas), default=0)):
            compset_hoje += [x[i] for x in listas if i < len(x)]
        vaga_compset = max(0, int(orc.por_dia_rotina) - len(pendentes) - len(canal_hoje))
        if len(compset_hoje) > vaga_compset:
            plano.orcamento["datas_compset_cortadas"] = len(compset_hoje) - vaga_compset
            compset_hoje = compset_hoje[:vaga_compset]
        canal_hoje += compset_hoje

    capacidade = orc.por_dia_rotina - len(canal_hoje)
    n = len(comps)
    # Se coletar todos todo dia estoura o orçamento, espaça os de menor prioridade.
    # Intervalo necessário: menor k em {1,2,3,7} com n/k <= capacidade.
    intervalo_baixo = 1
    if n > capacidade:
        for k in (2, 3, 7):
            intervalo_baixo = k
            n_alto = sum(1 for _, _, p, _ in pendentes if p)
            if n_alto + (n - n_alto) / k <= capacidade:
                break
    plano.orcamento["intervalo_concorrentes_secundarios_dias"] = intervalo_baixo
    usados = 0
    for c, peso, principal, dias_desde in pendentes:
        intervalo = 1 if principal else intervalo_baixo
        if dias_desde < intervalo:
            plano.adiados.append({"competitor_id": str(c.id), "nome": c.nome, "motivo": "intervalo",
                                  "dias_desde": dias_desde})
        elif usados >= orc.restante:
            plano.adiados.append({"competitor_id": str(c.id), "nome": c.nome, "motivo": "orcamento_esgotado"})
        else:
            motivo = "calendar_proprio" if c.id in proprias else "calendar_daily"
            plano.itens.append(PlanItem(motivo, Engine.CALENDAR, c.id,
                                        params_calendario(settings, c.property_token, hoje), prioridade=peso))
            usados += 1

    # --- 1b. preço por site (próprio hotel e compset), busca de detalhe em rodízio
    for motivo, c, d in canal_hoje:
        if usados >= orc.restante:
            plano.adiados.append({"competitor_id": str(c.id), "nome": c.nome, "motivo": "orcamento_esgotado",
                                  "stay_date": d.isoformat()})
            break
        plano.itens.append(PlanItem(motivo, Engine.DETAIL, c.id, {
            **base, "q": c.nome, "property_token": c.property_token, "adults": settings.adults,
            "check_in_date": d.isoformat(), "check_out_date": (d + timedelta(days=1)).isoformat()},
            stay_date=d))
        usados += 1

    # --- 2. calibração mensal: no máximo 1 concorrente por dia (2 buscas: uma terça e um
    # sábado a partir de +14 dias). Com 25 concorrentes, cada um é calibrado ~1x/mês.
    # As confirmações de "esgotado" (fase 2) têm prioridade sobre o resto da reserva.
    livre = orc.restante - usados
    reserva = min(CALIBRATION_PER_DAY, int(orc.por_dia_reserva), livre) if livre > 0 else 0

    limite_cal = datetime.now(timezone.utc) - timedelta(days=CALIBRATION_DAYS)
    for c, _, _ in comps:
        if reserva < 2:
            break
        if c.fator_calibrado_em and c.fator_calibrado_em > limite_cal:
            continue
        ja_hoje = s.scalar(select(func.count()).select_from(RawFetch).where(
            RawFetch.competitor_id == c.id, RawFetch.motivo == "calibration", RawFetch.coleta_dia == hoje))
        if ja_hoje:
            continue
        ref = hoje + timedelta(days=14)
        terca = ref + timedelta(days=(1 - ref.weekday()) % 7)
        sabado = ref + timedelta(days=(5 - ref.weekday()) % 7)
        for d in (terca, sabado):
            plano.itens.append(PlanItem("calibration", Engine.DETAIL, c.id, {
                **base, "q": c.nome, "property_token": c.property_token, "adults": settings.adults,
                "check_in_date": d.isoformat(), "check_out_date": (d + timedelta(days=1)).isoformat()},
                stay_date=d))
            reserva -= 1
    return plano


def planejar_confirmacoes(s: Session, settings: Settings, provider: str, city_id: uuid.UUID,
                          hoje: date) -> Plano:
    """Fase 2 (após a normalização do dia): confirma concorrentes que sumiram do calendário."""
    orc = budget.orcamento(s, provider, settings.search_budget_month, settings.search_budget_reserve_pct, hoje)
    plano = Plano(city_id, hoje, orcamento=orc.as_dict())
    ja_hoje = s.scalar(select(func.count()).select_from(RawFetch).where(
        RawFetch.city_id == city_id, RawFetch.engine == Engine.DETAIL, RawFetch.coleta_dia == hoje)) or 0
    reserva = min(MAX_DETAIL_PER_DAY - ja_hoje, max(1, int(orc.por_dia_reserva)), orc.restante)
    if reserva <= 0:
        return plano
    proprias = propriedades_proprias(s, city_id)
    comps = {c.id: c for c, _, _ in concorrentes_ativos(s, city_id, provider) if c.id not in proprias}
    suspeitos = s.execute(
        select(RateSnapshot.competitor_id, RateSnapshot.stay_date)
        .where(RateSnapshot.status_disponibilidade == "ausente", RateSnapshot.coleta_dia == hoje,
               RateSnapshot.stay_date <= hoje + timedelta(days=SOLDOUT_MAX_LEAD),
               RateSnapshot.competitor_id.in_(list(comps) or [uuid.uuid4()]))
    ).all()
    por_data: dict[date, list[uuid.UUID]] = {}
    for cid, d in suspeitos:
        por_data.setdefault(d, []).append(cid)
    # prioriza datas com mais concorrentes ausentes (sinal de compressão) e mais próximas
    for d, cids in sorted(por_data.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        for cid in cids:
            if reserva <= 0:
                return plano
            c = comps[cid]
            plano.itens.append(PlanItem("soldout_check", Engine.DETAIL, cid, {
                **_base_params(settings), "q": c.nome, "property_token": c.property_token,
                "adults": settings.adults, "check_in_date": d.isoformat(),
                "check_out_date": (d + timedelta(days=1)).isoformat()}, stay_date=d))
            reserva -= 1
    return plano


def gravar_fetch(s: Session, rec: FetchRecord, motivo: str, hoje: date,
                 competitor_id: uuid.UUID | None = None, city_id: uuid.UUID | None = None) -> RawFetch:
    raw = RawFetch(
        provider=rec.provider, engine=rec.engine, params=rec.params, params_hash=params_hash(rec.engine, rec.params),
        competitor_id=competitor_id, city_id=city_id, coleta_dia=hoje, status=rec.status,
        http_status=rec.http_status, erro=rec.erro, cost_units=rec.cost_units, motivo=motivo, payload=rec.payload,
        parser_versao=parser_for(rec.provider).versao,
    )
    s.add(raw)
    s.flush()
    budget.registrar(s, rec.provider, motivo, rec.cost_units, hoje)
    return raw


def extrair_observacoes(s: Session, raw: RawFetch, stay_date: date | None = None) -> int:
    """Transforma uma resposta bruta em rate_observation. Reutilizado no reprocessamento."""
    if raw.status != "ok" or not raw.payload or raw.competitor_id is None:
        return 0
    parser = parser_for(raw.provider)
    n = 0
    if raw.engine == Engine.CALENDAR:
        for r in parser.parse_calendar(raw.payload):
            s.add(RateObservation(raw_fetch_id=raw.id, competitor_id=raw.competitor_id, stay_date=r.stay_date,
                                  coleta_dia=raw.coleta_dia, fonte="calendar", preco=r.preco,
                                  preco_sem_taxas=r.preco_sem_taxas))
            n += 1
    elif raw.engine == Engine.DETAIL:
        d = stay_date or date.fromisoformat(raw.params["check_in_date"])
        det = parser.parse_detail(raw.payload, d)
        for o in det.ofertas:
            s.add(RateObservation(raw_fetch_id=raw.id, competitor_id=raw.competitor_id, stay_date=d,
                                  coleta_dia=raw.coleta_dia, fonte="detail", canal=o.canal, quarto_desc=o.quarto_desc,
                                  inclui_cafe=o.inclui_cafe, reembolsavel=o.reembolsavel, oficial=o.oficial,
                                  preco=o.preco, preco_sem_taxas=o.preco_sem_taxas))
            n += 1
    s.flush()
    return n


@dataclass
class ResultadoColeta:
    executadas: int = 0
    falhas: int = 0
    buscas_pagas: int = 0
    falhas_detalhe: list[dict] = field(default_factory=list)


def executar(s: Session, source: RateSource, plano: Plano) -> ResultadoColeta:
    res = ResultadoColeta()
    for item in plano.itens:
        rec = source.request(item.engine, item.params)
        raw = gravar_fetch(s, rec, item.motivo, plano.hoje, competitor_id=item.competitor_id, city_id=plano.cidade_id)
        res.buscas_pagas += rec.cost_units if rec.provider not in budget.FREE_PROVIDERS else 0
        if rec.status == "error":
            res.falhas += 1
            res.falhas_detalhe.append({"competitor_id": str(item.competitor_id), "motivo": item.motivo, "erro": rec.erro})
            continue
        res.executadas += 1
        extrair_observacoes(s, raw, item.stay_date)
        if item.motivo in ("soldout_check", "calibration"):
            _aplicar_detalhe(s, raw, item)
    return res


def _aplicar_detalhe(s: Session, raw: RawFetch, item: PlanItem) -> None:
    parser = parser_for(raw.provider)
    det = parser.parse_detail(raw.payload or {}, item.stay_date) if raw.status == "ok" else None
    comp = s.get(CompetitorProperty, item.competitor_id)
    if item.motivo == "soldout_check":
        snap = s.get(RateSnapshot, (item.competitor_id, item.stay_date, raw.coleta_dia))
        if snap is None:
            return
        if det is None or not det.disponivel:
            snap.status_disponibilidade = "esgotado_confirmado"
            snap.disponivel = False
        else:
            menor = min(det.ofertas, key=lambda o: o.preco)
            snap.status_disponibilidade = "ok"
            snap.disponivel = True
            snap.preco_bruto = menor.preco
            snap.preco_norm = None  # recalculado na normalização
    elif item.motivo == "calibration" and det and det.disponivel and comp:
        menor = min(det.ofertas, key=lambda o: o.preco)
        if menor.inclui_cafe is not None:
            comp.menor_tarifa_inclui_cafe = menor.inclui_cafe
        if menor.reembolsavel is not None:
            comp.menor_tarifa_reembolsavel = menor.reembolsavel
        comp.fator_calibrado_em = datetime.now(timezone.utc)


def resolver_concorrente(s: Session, source: RateSource, settings: Settings, city: City, nome: str,
                         hoje: date) -> list[dict]:
    """Busca o property_token pelo nome (1 busca). Devolve candidatos para o usuário escolher."""
    params = {**_base_params(settings), "q": f"{nome} {city.nome}", "adults": settings.adults,
              "check_in_date": (hoje + timedelta(days=7)).isoformat(),
              "check_out_date": (hoje + timedelta(days=8)).isoformat()}
    rec = source.request(Engine.SEARCH, params)
    raw = gravar_fetch(s, rec, "resolve", hoje, city_id=city.id)
    if rec.status != "ok" or not raw.payload:
        return []
    return [c.__dict__ for c in parser_for(rec.provider).parse_search(raw.payload)]

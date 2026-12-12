"""Agenda do Congresso: coleta diária (dados abertos, sem custo), histórico e índice semanal.

Brasília enche quando o Congresso está em semana cheia e esvazia em recesso, feriado e
"semana branca". O índice semanal resume a agenda em: forte, normal, fraca, esvaziada,
recesso, parcial (agenda ainda sendo publicada) ou sem_agenda.

Régua inicial calibrada com a agenda de 2025: em semanas cheias a Câmara teve de 45 a 70
reuniões de comissão; em Semana Santa, São João e semanas com feriado, de 1 a 25; no recesso,
perto de zero. No começo do ano as comissões ainda não estão instaladas e só o plenário
funciona (fica "fraca"). Ajustar os limites com as respostas do questionário e, depois, com a
ocupação real dos hotéis.
"""

from __future__ import annotations

import hashlib
import json
import statistics
from calendar import monthrange
from dataclasses import asdict, dataclass
from datetime import date, timedelta

import httpx
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.integrations.legislativo import camara, senado
from app.integrations.legislativo.base import COMISSAO, DELIBERATIVA, ItemAgenda, RespostaBruta
from app.models import AgendaLegislativa, RawFetch

MOTIVO = "legislativo"

# Limites do índice semanal (reuniões de comissão da Câmara não canceladas, seg–dom).
LIMIAR_FORTE = 45
LIMIAR_NORMAL = 20
LIMIAR_FRACA = 5
# Sessões deliberativas nos plenários que, sozinhas, evitam a classificação "esvaziada".
MIN_DELIBERATIVAS_FRACA = 3
# Uma data conta como "agenda publicada" quando já tem ao menos esta quantidade de reuniões de comissão.
MIN_ITENS_DIA_PUBLICADO = 3

ROTULOS = {
    "forte": "Congresso cheio", "normal": "Congresso normal", "fraca": "Congresso fraco",
    "esvaziada": "Congresso esvaziado", "recesso": "Recesso", "parcial": "Agenda parcial",
    "sem_agenda": "Sem agenda",
}


# ---------------------------------------------------------------- recesso (Constituição, art. 57)

EXPLICACAO_RECESSO = "Recesso parlamentar (Constituição, art. 57): Congresso sem sessões."


def em_recesso(d: date) -> bool:
    """Sessões de 2/fev a 17/jul e de 1/ago a 22/dez; fora disso é recesso."""
    return ((d.month == 7 and d.day >= 18) or (d.month == 12 and d.day >= 23) or d.month == 1
            or (d.month == 2 and d.day == 1))


# ---------------------------------------------------------------- coleta

def meses(de: date, ate: date) -> list[tuple[date, date]]:
    """Recorta [de, ate] em pedaços de um mês (os serviços do Senado respondem por mês)."""
    out = []
    ini = de
    while ini <= ate:
        fim_mes = date(ini.year, ini.month, monthrange(ini.year, ini.month)[1])
        out.append((ini, min(fim_mes, ate)))
        ini = fim_mes + timedelta(days=1)
    return out


def _hash(engine: str, params: dict) -> str:
    return hashlib.sha256(f"{engine}|{json.dumps(params, sort_keys=True)}".encode()).hexdigest()


def _versao(provider: str) -> int:
    return camara.PARSER_VERSAO if provider == "camara" else senado.PARSER_VERSAO


def gravar_bruto(s: Session, r: RespostaBruta, hoje: date) -> RawFetch:
    raw = RawFetch(provider=r.provider, engine=r.engine, params=r.params, params_hash=_hash(r.engine, r.params),
                   competitor_id=None, city_id=None, coleta_dia=hoje, status=r.status, http_status=r.http_status,
                   erro=r.erro, cost_units=0, motivo=MOTIVO, payload=r.payload, parser_versao=_versao(r.provider))
    s.add(raw)
    s.flush()
    return raw


def extrair(raw: RawFetch) -> list[ItemAgenda]:
    if raw.status != "ok" or not raw.payload:
        return []
    if raw.provider == "camara":
        return camara.parse_eventos(raw.payload)
    if raw.engine == "plenario_mes":
        return senado.parse_plenario(raw.payload)
    if raw.engine == "comissao_agenda":
        return senado.parse_comissoes(raw.payload)
    return []


def gravar_itens(s: Session, itens: list[ItemAgenda], raw_id: int | None, dia: date) -> int:
    t = AgendaLegislativa.__table__
    n = 0
    for it in itens:
        valores = asdict(it)
        stmt = insert(AgendaLegislativa).values(**valores, raw_fetch_id=raw_id, primeira_vez_visto=dia,
                                                atualizado_em=dia)
        stmt = stmt.on_conflict_do_update(
            index_elements=["casa", "codigo_externo"],
            set_={**{k: stmt.excluded[k] for k in valores if k not in ("casa", "codigo_externo")},
                  "raw_fetch_id": stmt.excluded.raw_fetch_id,
                  "atualizado_em": func.greatest(t.c.atualizado_em, stmt.excluded.atualizado_em),
                  "primeira_vez_visto": func.least(t.c.primeira_vez_visto, stmt.excluded.primeira_vez_visto)},
        )
        s.execute(stmt)
        n += 1
    return n


def coletar(s: Session, de: date, ate: date, hoje: date, client: httpx.Client | None = None,
            settings: Settings | None = None) -> dict:
    """Consulta Câmara e Senado mês a mês, grava as respostas brutas e atualiza a agenda."""
    settings = settings or get_settings()
    proprio = client is None
    client = client or httpx.Client(timeout=settings.legislativo_timeout_s,
                                    headers={"User-Agent": "agente-rm/0.1 (dados abertos)"})
    respostas = itens = falhas = 0
    falhas_detalhe: list[str] = []
    try:
        for ini, fim in meses(de, ate):
            lote = camara.buscar_eventos(client, settings.camara_base_url, ini, fim)
            lote.append(senado.buscar_plenario_mes(client, settings.senado_base_url, ini))
            lote.append(senado.buscar_comissoes(client, settings.senado_base_url, ini, fim))
            for r in lote:
                raw = gravar_bruto(s, r, hoje)
                respostas += 1
                if r.status != "ok":
                    falhas += 1
                    falhas_detalhe.append(f"{r.provider}/{r.engine} {r.params}: {r.http_status} {r.erro or ''}"[:200])
                    continue
                itens += gravar_itens(s, extrair(raw), raw.id, hoje)
    finally:
        if proprio:
            client.close()
    return {"de": de.isoformat(), "ate": ate.isoformat(), "respostas": respostas, "itens": itens,
            "falhas": falhas, "falhas_detalhe": falhas_detalhe[:5]}


def reprocessar(s: Session) -> dict:
    """Relê todas as respostas brutas da agenda (sem novas consultas). Use quando o parser mudar."""
    raws = s.scalars(select(RawFetch).where(RawFetch.motivo == MOTIVO, RawFetch.status == "ok")
                     .order_by(RawFetch.id)).all()
    n = sum(gravar_itens(s, extrair(r), r.id, r.coleta_dia) for r in raws)
    return {"respostas": len(raws), "itens": n}


# ---------------------------------------------------------------- índice semanal

@dataclass
class SemanaCongresso:
    inicio: date  # segunda-feira
    fim: date  # domingo
    status: str
    rotulo: str
    explicacao: str
    comissoes_camara: int
    comissoes_senado: int
    sessoes_deliberativas: int
    dias_uteis_em_recesso: int
    antecedencia_mediana_dias: float | None
    # classificação pelos números, ignorando o recesso (vale para os dias da semana fora dele)
    status_fora_do_recesso: str
    explicacao_fora_do_recesso: str


def segunda(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _limites_cobertura(s: Session) -> tuple[date | None, date | None]:
    """(primeira data coletada, última data com agenda publicada) da Câmara."""
    inicio = s.scalar(select(func.min(AgendaLegislativa.data)).where(AgendaLegislativa.casa == "CD"))
    horizonte = s.scalar(
        select(AgendaLegislativa.data).where(AgendaLegislativa.casa == "CD",
                                             AgendaLegislativa.categoria == COMISSAO)
        .group_by(AgendaLegislativa.data).having(func.count() >= MIN_ITENS_DIA_PUBLICADO)
        .order_by(AgendaLegislativa.data.desc()).limit(1))
    return inicio, horizonte


def _n(n: int, um: str, varios: str) -> str:
    return f"{n} {um if n == 1 else varios}"


def _classificar(c: int, p: int) -> str:
    if c >= LIMIAR_FORTE:
        return "forte"
    if c >= LIMIAR_NORMAL:
        return "normal"
    if c >= LIMIAR_FRACA or p >= MIN_DELIBERATIVAS_FRACA:
        return "fraca"
    return "esvaziada"


def semanas(s: Session, de: date, ate: date, hoje: date) -> list[SemanaCongresso]:
    ini, fim = segunda(de), segunda(ate) + timedelta(days=6)
    itens = s.scalars(select(AgendaLegislativa).where(AgendaLegislativa.data.between(ini, fim),
                                                      AgendaLegislativa.cancelada.is_(False))).all()
    cobertura_ini, horizonte = _limites_cobertura(s)
    out = []
    seg = ini
    while seg <= fim:
        dom, sex = seg + timedelta(days=6), seg + timedelta(days=4)
        da_semana = [i for i in itens if seg <= i.data <= dom]
        c = sum(1 for i in da_semana if i.casa == "CD" and i.categoria == COMISSAO)
        cs = sum(1 for i in da_semana if i.casa != "CD" and i.categoria == COMISSAO)
        p = sum(1 for i in da_semana if i.categoria == DELIBERATIVA)
        recesso = sum(1 for k in range(5) if em_recesso(seg + timedelta(days=k)))
        leads = [(i.data - i.primeira_vez_visto).days for i in da_semana if i.primeira_vez_visto <= i.data]
        numeros = (f"{_n(c, 'reunião', 'reuniões')} de comissão na Câmara, {cs} no Senado e "
                   f"{_n(p, 'sessão deliberativa', 'sessões deliberativas')} nos plenários.")
        if cobertura_ini is None or dom < cobertura_ini or (horizonte is None and seg > hoje) or \
                (horizonte is not None and seg > horizonte and seg > hoje):
            status, expl = "sem_agenda", ("Agenda ainda não publicada (a Câmara costuma divulgar a pauta na "
                                          "semana anterior)." if seg > hoje else "Sem dados coletados para esta semana.")
        elif sex >= hoje and (horizonte is None or sex > horizonte):
            status, expl = "parcial", f"Agenda ainda sendo publicada; números provisórios: {numeros}"
        else:
            status = _classificar(c, p)
            expl = numeros
        status_fora, expl_fora = status, expl
        if recesso >= 3:
            status, expl = "recesso", EXPLICACAO_RECESSO
        out.append(SemanaCongresso(
            inicio=seg, fim=dom, status=status, rotulo=ROTULOS[status], explicacao=expl, comissoes_camara=c,
            comissoes_senado=cs, sessoes_deliberativas=p, dias_uteis_em_recesso=recesso,
            antecedencia_mediana_dias=float(statistics.median(leads)) if leads else None,
            status_fora_do_recesso=status_fora, explicacao_fora_do_recesso=expl_fora,
        ))
        seg += timedelta(days=7)
    return out


def por_dia(s: Session, de: date, ate: date, hoje: date) -> dict[date, dict]:
    """Resumo da semana + números do próprio dia, para o calendário."""
    sems = {w.inicio: w for w in semanas(s, de, ate, hoje)}
    rows = s.execute(select(AgendaLegislativa.data, AgendaLegislativa.categoria, func.count())
                     .where(AgendaLegislativa.data.between(de, ate), AgendaLegislativa.cancelada.is_(False))
                     .group_by(AgendaLegislativa.data, AgendaLegislativa.categoria)).all()
    contagem: dict[tuple[date, str], int] = {(d, cat): n for d, cat, n in rows}
    out = {}
    d = de
    while d <= ate:
        w = sems[segunda(d)]
        # o recesso vale dia a dia (ex.: 21 e 22/12 ainda têm sessão; 23/12 já é recesso)
        if em_recesso(d):
            st, expl = "recesso", EXPLICACAO_RECESSO
        elif w.status == "recesso":
            st, expl = w.status_fora_do_recesso, w.explicacao_fora_do_recesso
        else:
            st, expl = w.status, w.explicacao
        out[d] = {"semana": st, "rotulo": ROTULOS[st], "explicacao": expl,
                  "comissoes_dia": contagem.get((d, COMISSAO), 0),
                  "sessoes_deliberativas_dia": contagem.get((d, DELIBERATIVA), 0)}
        d += timedelta(days=1)
    return out

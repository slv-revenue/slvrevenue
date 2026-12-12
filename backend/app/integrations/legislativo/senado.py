"""Senado Federal — dados abertos: agenda do plenário (Senado e Congresso) e das comissões."""

from __future__ import annotations

from datetime import date, datetime

import httpx

from app.integrations.legislativo.base import (
    COMISSAO,
    DELIBERATIVA,
    NAO_DELIBERATIVA,
    ItemAgenda,
    RespostaBruta,
    como_lista,
)

PARSER_VERSAO = 1
SITUACOES_NAO_REALIZADAS = {"cancelada", "sessão não realizada", "não realizada", "adiada"}


def _get(client: httpx.Client, url: str, engine: str, params: dict) -> RespostaBruta:
    try:
        r = client.get(url, headers={"Accept": "application/json"})
    except httpx.HTTPError as e:
        return RespostaBruta("senado", engine, params, "error", None, None, str(e)[:500])
    if r.status_code != 200:
        return RespostaBruta("senado", engine, params, "error", r.status_code, None, r.text[:500])
    try:
        j = r.json()
    except ValueError:  # página de manutenção em HTML, XML etc.: registra como falha, não derruba a coleta
        return RespostaBruta("senado", engine, params, "error", r.status_code, None,
                             f"resposta não é JSON: {r.text[:300]}")
    # Campos longos que não interessam à demanda hoteleira (sem eles a resposta cai de ~2 MB para
    # poucos KB): a lista de oradores do plenário e a pauta completa ("partes") das comissões.
    if engine == "plenario_mes":
        for sessao in como_lista(((j.get("AgendaPlenario") or {}).get("Sessoes") or {}).get("Sessao")):
            sessao.pop("Oradores", None)
    elif engine == "comissao_agenda":
        for reuniao in como_lista(((j.get("AgendaReuniao") or {}).get("reunioes") or {}).get("reuniao")):
            reuniao.pop("partes", None)
    return RespostaBruta("senado", engine, params, "ok", 200, j)


def buscar_plenario_mes(client: httpx.Client, base_url: str, inicio_mes: date) -> RespostaBruta:
    """Agenda do plenário de `inicio_mes` até o fim daquele mês."""
    return _get(client, f"{base_url}/plenario/agenda/mes/{inicio_mes:%Y%m%d}", "plenario_mes",
                {"inicio": inicio_mes.isoformat()})


def buscar_comissoes(client: httpx.Client, base_url: str, de: date, ate: date) -> RespostaBruta:
    """Reuniões de comissões (o serviço só devolve até o fim do mês de `de`)."""
    return _get(client, f"{base_url}/comissao/agenda/{de:%Y%m%d}/{ate:%Y%m%d}", "comissao_agenda",
                {"de": de.isoformat(), "ate": ate.isoformat()})


def _curto(v: str | None, n: int) -> str | None:
    return v.strip()[:n] or None if isinstance(v, str) else None


def _nao_realizada(situacao: str | None) -> bool:
    return (situacao or "").strip().lower() in SITUACOES_NAO_REALIZADAS


def parse_plenario(payload: dict) -> list[ItemAgenda]:
    itens = []
    for x in como_lista(((payload.get("AgendaPlenario") or {}).get("Sessoes") or {}).get("Sessao")):
        if not x.get("Data") or not x.get("CodigoSessao"):
            continue
        tipo = (x.get("TipoSessao") or "").strip()
        t = tipo.upper()
        deliberativa = ("DELIBERATIVA" in t and "NÃO DELIBERATIVA" not in t) or "CONJUNTA" in t
        presenca = x.get("DescricaoTipoPresenca")
        itens.append(ItemAgenda(
            casa=(x.get("Casa") or "SF")[:2], codigo_externo=str(x["CodigoSessao"]),
            data=date.fromisoformat(x["Data"]), hora=(x.get("Hora") or None) and x["Hora"][:5],
            categoria=DELIBERATIVA if deliberativa else NAO_DELIBERATIVA, tipo_original=tipo[:120],
            situacao=_curto(x.get("SituacaoSessao"), 60), cancelada=_nao_realizada(x.get("SituacaoSessao")),
            presencial=(presenca == "Presencial") if presenca else None, orgao="PLEN",
            titulo=(x.get("Comunicado") or None) and x["Comunicado"][:300],
        ))
    return itens


def parse_comissoes(payload: dict) -> list[ItemAgenda]:
    itens = []
    reunioes = ((payload.get("AgendaReuniao") or {}).get("reunioes") or {}).get("reuniao")
    for x in como_lista(reunioes):
        if not x.get("dataInicio") or not x.get("codigo"):
            continue
        dt = datetime.fromisoformat(x["dataInicio"][:19])
        col = x.get("colegiadoCriador") or {}
        presenca = x.get("tipoPresenca")
        itens.append(ItemAgenda(
            casa=(col.get("siglaCasa") or "SF")[:2], codigo_externo=f"com-{x['codigo']}", data=dt.date(),
            hora=dt.strftime("%H:%M"), categoria=COMISSAO, tipo_original=(x.get("titulo") or "Reunião")[:120],
            situacao=_curto(x.get("situacao"), 60), cancelada=_nao_realizada(x.get("situacao")),
            presencial=(presenca == "Presencial") if presenca else None, orgao=_curto(col.get("sigla"), 40),
            titulo=(col.get("nome") or None) and col["nome"][:300],
        ))
    return itens

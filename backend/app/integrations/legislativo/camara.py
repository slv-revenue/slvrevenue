"""Câmara dos Deputados — API de dados abertos v2 (/eventos)."""

from __future__ import annotations

from datetime import date, datetime

import httpx

from app.integrations.legislativo.base import (
    COMISSAO,
    DELIBERATIVA,
    NAO_DELIBERATIVA,
    OUTRO,
    ItemAgenda,
    RespostaBruta,
)

PARSER_VERSAO = 1
TAMANHO_DESCRICAO = 300  # a descrição vem em HTML longo; guardamos só o começo

TIPOS_COMISSAO = {
    "Reunião Deliberativa", "Audiência Pública", "Reunião", "Reunião Técnica",
    "Reunião de Comparecimento de Ministro(a)", "Reunião de Eleição",
}


def buscar_eventos(client: httpx.Client, base_url: str, de: date, ate: date) -> list[RespostaBruta]:
    """Todas as páginas de eventos entre `de` e `ate` (uma RespostaBruta por página)."""
    params: dict = {"dataInicio": de.isoformat(), "dataFim": ate.isoformat(), "itens": 100,
                    "ordem": "ASC", "ordenarPor": "dataHoraInicio", "pagina": 1}
    out: list[RespostaBruta] = []
    while True:
        try:
            r = client.get(f"{base_url}/eventos", params=params, headers={"Accept": "application/json"})
        except httpx.HTTPError as e:
            out.append(RespostaBruta("camara", "eventos", dict(params), "error", None, None, str(e)[:500]))
            return out
        if r.status_code != 200:
            out.append(RespostaBruta("camara", "eventos", dict(params), "error", r.status_code, None, r.text[:500]))
            return out
        try:
            j = r.json()
        except ValueError:  # página de manutenção em HTML etc.: registra como falha, não derruba a coleta
            out.append(RespostaBruta("camara", "eventos", dict(params), "error", r.status_code, None,
                                     f"resposta não é JSON: {r.text[:300]}"))
            return out
        for e in j.get("dados") or []:
            if isinstance(e.get("descricao"), str):
                e["descricao"] = e["descricao"][:TAMANHO_DESCRICAO]
        out.append(RespostaBruta("camara", "eventos", dict(params), "ok", 200, j))
        tem_proxima = any(lk.get("rel") == "next" for lk in j.get("links") or [])
        if not j.get("dados") or not tem_proxima or params["pagina"] >= 50:
            return out
        params["pagina"] += 1


def _categoria(tipo: str) -> str:
    if tipo == "Sessão Deliberativa":
        return DELIBERATIVA
    if tipo.startswith("Sessão"):
        return NAO_DELIBERATIVA
    if tipo in TIPOS_COMISSAO:
        return COMISSAO
    return OUTRO


def parse_eventos(payload: dict) -> list[ItemAgenda]:
    itens = []
    for e in payload.get("dados") or []:
        ini = e.get("dataHoraInicio")
        if not ini or e.get("id") is None:
            continue
        dt = datetime.fromisoformat(ini)
        tipo = (e.get("descricaoTipo") or "").strip()
        orgaos = e.get("orgaos") or []
        situacao = e.get("situacao")
        itens.append(ItemAgenda(
            casa="CD", codigo_externo=str(e["id"]), data=dt.date(), hora=dt.strftime("%H:%M"),
            categoria=_categoria(tipo), tipo_original=tipo[:120], situacao=(situacao or None) and situacao[:60],
            cancelada=(situacao or "").startswith("Cancelad"), presencial=None,
            orgao=((orgaos[0].get("sigla") or None) and orgaos[0]["sigla"][:40]) if orgaos else None,
            titulo=((e.get("descricao") or "").split("\n")[0].strip()[:300] or None),
        ))
    return itens

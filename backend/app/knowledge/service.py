"""Gravação e leitura das respostas do questionário (versionadas, nunca sobrescritas)."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.knowledge.questionnaire import PERGUNTAS_POR_ID
from app.models import City, Hotel, KnowledgeAnswer


class RespostaInvalida(ValueError):
    pass


# Situação de cada resposta. "validar" e "estimado" são rascunhos: o motor (etapa 2) deve
# tratá-las como provisórias (só sugerir, nunca aplicar com base nelas sem revisão).
STATUS = ("confirmada", "validar", "estimado")
STATUS_PADRAO = "confirmada"


def _validar_meta(pergunta_id: str, meta: dict | None) -> dict:
    meta = dict(meta or {})
    extras = set(meta) - {"status", "observacao", "fonte"}
    if extras:
        raise RespostaInvalida(f"{pergunta_id}: metadados desconhecidos {sorted(extras)}; use status, observacao, fonte")
    status = meta.get("status", STATUS_PADRAO)
    if status not in STATUS:
        raise RespostaInvalida(f"{pergunta_id}: status válidos: {', '.join(STATUS)}")
    meta["status"] = status
    for k in ("observacao", "fonte"):
        if k in meta and not isinstance(meta[k], str):
            raise RespostaInvalida(f"{pergunta_id}: {k} deve ser texto")
    return {k: v for k, v in meta.items() if v not in (None, "")}


def _validar(pergunta_id: str, valor: Any) -> None:
    p = PERGUNTAS_POR_ID.get(pergunta_id)
    if p is None:
        raise RespostaInvalida(f"pergunta desconhecida: {pergunta_id}")
    if valor is None or valor == "" or valor == []:
        raise RespostaInvalida(f"{pergunta_id}: resposta vazia")
    if p.tipo in ("numero", "percentual", "moeda") and not isinstance(valor, (int, float)):
        raise RespostaInvalida(f"{pergunta_id}: esperado número")
    if p.tipo == "sim_nao" and not isinstance(valor, bool):
        raise RespostaInvalida(f"{pergunta_id}: esperado true/false")
    if p.tipo == "escolha" and valor not in p.opcoes:
        raise RespostaInvalida(f"{pergunta_id}: opções válidas: {', '.join(p.opcoes)}")
    if p.tipo == "multipla" and (not isinstance(valor, list) or any(v not in p.opcoes for v in valor)):
        raise RespostaInvalida(f"{pergunta_id}: lista com opções de {', '.join(p.opcoes)}")
    if p.tipo == "tabela":
        if not isinstance(valor, list) or not all(isinstance(r, dict) for r in valor):
            raise RespostaInvalida(f"{pergunta_id}: esperado lista de linhas (objetos)")
        extras = {k for r in valor for k in r} - set(p.colunas)
        if extras:
            raise RespostaInvalida(f"{pergunta_id}: colunas desconhecidas {sorted(extras)}; use {list(p.colunas)}")
    if p.tipo == "lista" and not isinstance(valor, list):
        raise RespostaInvalida(f"{pergunta_id}: esperado lista")


def gravar(s: Session, respostas: dict[str, Any], *, user_id: uuid.UUID | None,
           city: City | None = None, hotel: Hotel | None = None,
           meta: dict[str, dict] | None = None, pular_iguais: bool = False) -> list[KnowledgeAnswer]:
    """Grava uma nova versão de cada resposta.

    `meta[pergunta_id]` aceita status (confirmada/validar/estimado), observacao e fonte.
    Com `pular_iguais`, não cria versão nova quando a vigente já é idêntica (cargas repetidas).
    """
    if (city is None) == (hotel is None):
        raise RespostaInvalida("informe a cidade (parte especialista) OU o hotel (parte dono)")
    escopo = "mercado" if city else "hotel"
    parte = "especialista" if city else "dono"
    meta = meta or {}
    desconhecidas = set(meta) - set(respostas)
    if desconhecidas:
        raise RespostaInvalida(f"metadados sem resposta: {sorted(desconhecidas)}")
    out = []
    for pid, valor in respostas.items():
        _validar(pid, valor)
        m = _validar_meta(pid, meta.get(pid))
        if PERGUNTAS_POR_ID[pid].parte != parte:
            raise RespostaInvalida(f"{pid} pertence à parte '{PERGUNTAS_POR_ID[pid].parte}'")
        resposta = {"valor": valor, **m}
        filtro = (KnowledgeAnswer.city_id == city.id) if city else (KnowledgeAnswer.hotel_id == hotel.id)
        atual = s.scalars(select(KnowledgeAnswer).where(filtro, KnowledgeAnswer.pergunta_id == pid)
                          .order_by(KnowledgeAnswer.versao.desc()).limit(1)).first()
        if pular_iguais and atual is not None and atual.resposta == resposta:
            continue
        v = (atual.versao if atual else 0) + 1
        ka = KnowledgeAnswer(tenant_id=hotel.tenant_id if hotel else None, escopo=escopo,
                             city_id=city.id if city else None, hotel_id=hotel.id if hotel else None,
                             pergunta_id=pid, resposta=resposta, versao=v, respondido_por=user_id)
        s.add(ka)
        out.append(ka)
    s.flush()
    return out


def vigentes(s: Session, *, city_id: uuid.UUID | None = None, hotel_id: uuid.UUID | None = None) -> dict[str, dict]:
    """Última versão de cada resposta. Para um hotel, inclui as de mercado da cidade dele."""
    filtros = []
    if hotel_id:
        filtros.append(KnowledgeAnswer.hotel_id == hotel_id)
    if city_id:
        filtros.append(KnowledgeAnswer.city_id == city_id)
    rows = s.scalars(select(KnowledgeAnswer).where(*filtros[:1]) if len(filtros) == 1 else
                     select(KnowledgeAnswer).where(filtros[0] | filtros[1])).all()
    out: dict[str, KnowledgeAnswer] = {}
    for r in rows:
        if r.pergunta_id not in out or r.versao > out[r.pergunta_id].versao:
            out[r.pergunta_id] = r
    return {pid: {"valor": r.resposta["valor"], "status": r.resposta.get("status", STATUS_PADRAO),
                  "observacao": r.resposta.get("observacao"), "fonte": r.resposta.get("fonte"),
                  "versao": r.versao, "respondido_em": r.respondido_em, "escopo": r.escopo}
            for pid, r in out.items()}


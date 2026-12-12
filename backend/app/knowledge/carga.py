"""Carga do questionário a partir de um arquivo JSON (questionário preenchido fora do sistema).

Formato do arquivo:

    {
      "fonte": "questionario_preenchido.md de 12/12/2026",      # opcional, vai para o audit_log
      "cidade": {"nome": "Brasília", "uf": "DF"},                # parte especialista
      "especialista": {"esp.semana.indice_dia": {"valor": [...], "status": "validar",
                                                  "observacao": "...", "fonte": "..."}},
      "dono": {"dono.lim.variacao": {"valor": 15, "status": "estimado"}}
    }

`status` segue `service.STATUS`: "validar" e "estimado" ficam gravadas como rascunho.
A carga é idempotente: rodar de novo o mesmo arquivo não cria versões novas; mudar uma
resposta cria a versão seguinte (nada é sobrescrito). Respostas reais de clientes não devem
ser versionadas no repositório: guarde o JSON fora dele e passe o caminho.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.knowledge import service
from app.models import AuditLog, City, Hotel


def _separar(bloco: dict[str, Any]) -> tuple[dict[str, Any], dict[str, dict]]:
    respostas, meta = {}, {}
    for pid, item in bloco.items():
        if not isinstance(item, dict) or "valor" not in item:
            raise service.RespostaInvalida(f"{pid}: esperado objeto com 'valor'")
        respostas[pid] = item["valor"]
        meta[pid] = {k: v for k, v in item.items() if k != "valor"}
    return respostas, meta


def carregar(s: Session, dados: dict[str, Any], *, hotel_id: uuid.UUID | None = None,
             ator: str = "system:carga_questionario") -> dict[str, Any]:
    """Grava as partes presentes em `dados`. A parte do dono só entra com `hotel_id`."""
    resumo: dict[str, Any] = {"especialista": None, "dono": None}

    if dados.get("especialista"):
        cid = dados.get("cidade") or {}
        city = s.scalar(select(City).where(City.nome == cid.get("nome"), City.uf == cid.get("uf")))
        if city is None:
            raise service.RespostaInvalida(f"cidade não encontrada: {cid}")
        respostas, meta = _separar(dados["especialista"])
        gravadas = service.gravar(s, respostas, user_id=None, city=city, meta=meta, pular_iguais=True)
        resumo["especialista"] = _resumo(respostas, meta, gravadas)
        _auditar(s, ator, str(city.id), None, dados.get("fonte"), resumo["especialista"])

    if dados.get("dono"):
        if hotel_id is None:
            resumo["dono"] = {"pulada": "informe --hotel-id para carregar a parte do dono"}
        else:
            hotel = s.get(Hotel, hotel_id)
            if hotel is None:
                raise service.RespostaInvalida(f"hotel não encontrado: {hotel_id}")
            respostas, meta = _separar(dados["dono"])
            gravadas = service.gravar(s, respostas, user_id=None, hotel=hotel, meta=meta, pular_iguais=True)
            resumo["dono"] = _resumo(respostas, meta, gravadas)
            _auditar(s, ator, str(hotel.id), hotel.tenant_id, dados.get("fonte"), resumo["dono"])
    return resumo


def carregar_arquivo(s: Session, caminho: str | Path, **kw: Any) -> dict[str, Any]:
    return carregar(s, json.loads(Path(caminho).read_text(encoding="utf-8")), **kw)


def _resumo(respostas: dict, meta: dict, gravadas: list) -> dict[str, Any]:
    por_status: dict[str, int] = {}
    for pid in respostas:
        st = meta.get(pid, {}).get("status", service.STATUS_PADRAO)
        por_status[st] = por_status.get(st, 0) + 1
    return {"respostas": len(respostas), "versoes_novas": len(gravadas), "por_status": por_status}


def _auditar(s: Session, ator: str, entidade_id: str, tenant_id: uuid.UUID | None,
             fonte: str | None, resumo: dict) -> None:
    s.add(AuditLog(tenant_id=tenant_id, ator=ator, acao="carregar_questionario", entidade="knowledge",
                   entidade_id=entidade_id, depois={"fonte": fonte, **resumo}))

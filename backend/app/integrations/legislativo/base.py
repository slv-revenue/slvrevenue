"""Contratos comuns aos conectores legislativos.

A busca (HTTP) fica separada da leitura (parser), como nas tarifas: a resposta bruta é
gravada em `raw_fetch` e pode ser relida quando o parser mudar, sem nova consulta.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

# Categorias normalizadas usadas pelo índice semanal.
DELIBERATIVA = "sessao_deliberativa"
NAO_DELIBERATIVA = "sessao_nao_deliberativa"
COMISSAO = "reuniao_comissao"
OUTRO = "outro"


@dataclass
class ItemAgenda:
    casa: str  # CD | SF | CN
    codigo_externo: str
    data: date
    hora: str | None
    categoria: str
    tipo_original: str
    situacao: str | None
    cancelada: bool
    presencial: bool | None
    orgao: str | None
    titulo: str | None


@dataclass
class RespostaBruta:
    provider: str  # camara | senado
    engine: str  # eventos | plenario_mes | comissao_agenda
    params: dict[str, Any]
    status: str  # ok | error
    http_status: int | None
    payload: dict | None
    erro: str | None = None


def como_lista(v: Any) -> list:
    """Os serviços do Senado devolvem objeto quando há um item só e lista quando há vários."""
    if v is None:
        return []
    return v if isinstance(v, list) else [v]

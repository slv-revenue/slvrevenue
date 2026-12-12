"""Eventos da cidade: listagem e cadastro/ajuste manual."""

from __future__ import annotations

import uuid
from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session

from app.api.deps import Usuario, exigir_supervisor, sessao, usuario_atual
from app.api.routes_admin import auditar
from app.market import events
from app.models import City, MarketEvent

router = APIRouter(prefix="/cities/{city_id}/events")

CATEGORIAS = "feriado|ponto_facultativo|emenda|recesso|congresso|show|jogo|politico|feira|outro"


class EventoIn(BaseModel):
    nome: str
    categoria: str = Field(pattern=f"^({CATEGORIAS})$")
    inicio: date
    fim: date
    local: str | None = None
    porte: str | None = Field(None, pattern="^(pequeno|medio|grande|muito_grande)$")
    impacto_ocup_pct: float | None = Field(None, ge=-100, le=200)
    impacto_adr_pct: float | None = Field(None, ge=-100, le=300)
    antecedencia_dias: int | None = Field(None, ge=0, le=365)

    @model_validator(mode="after")
    def _ok(self) -> "EventoIn":
        if self.fim < self.inicio:
            raise ValueError("fim antes do início")
        return self


@router.get("")
def listar(city_id: uuid.UUID, de: date, ate: date, _: Usuario = Depends(usuario_atual),
           s: Session = Depends(sessao)) -> list[dict]:
    return [{"id": e.id, "nome": e.nome, "categoria": e.categoria, "inicio": e.inicio, "fim": e.fim, "local": e.local,
             "porte": e.porte, "impacto_ocup_pct": e.impacto_ocup_pct, "impacto_adr_pct": e.impacto_adr_pct,
             "antecedencia_dias": e.antecedencia_dias, "fonte": e.fonte}
            for e in events.eventos_no_periodo(s, city_id, de, ate)]


@router.post("", status_code=201)
def criar(city_id: uuid.UUID, body: EventoIn, u: Usuario = Depends(exigir_supervisor), s: Session = Depends(sessao)) -> dict:
    if not s.get(City, city_id):
        raise HTTPException(404, "cidade não encontrada")
    e = MarketEvent(city_id=city_id, fonte="manual", criado_por=u.id, **body.model_dump())
    s.add(e)
    s.flush()
    auditar(s, u, "criar", "market_event", str(e.id), depois=body.model_dump(mode="json"))
    return {"id": e.id}


@router.patch("/{event_id}")
def ajustar(city_id: uuid.UUID, event_id: uuid.UUID, body: EventoIn, u: Usuario = Depends(exigir_supervisor),
            s: Session = Depends(sessao)) -> dict:
    e = s.get(MarketEvent, event_id)
    if e is None or e.city_id != city_id:
        raise HTTPException(404, "evento não encontrado")
    antes = {k: str(getattr(e, k)) for k in body.model_dump()}
    for k, v in body.model_dump().items():
        setattr(e, k, v)
    auditar(s, u, "ajustar", "market_event", str(e.id), antes=antes, depois=body.model_dump(mode="json"))
    return {"ok": True}

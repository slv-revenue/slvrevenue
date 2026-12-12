"""Questionário de calibração: perguntas e respostas versionadas."""

from __future__ import annotations

import uuid
from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import Usuario, hotel_ou_404, sessao, usuario_atual
from app.api.routes_admin import auditar
from app.knowledge import service
from app.knowledge.questionnaire import PERGUNTAS
from app.models import City

router = APIRouter(prefix="/knowledge")


@router.get("/questions")
def perguntas(parte: str | None = None, _: Usuario = Depends(usuario_atual)) -> list[dict]:
    return [asdict(p) for p in PERGUNTAS if parte is None or p.parte == parte]


class RespostasIn(BaseModel):
    city_id: uuid.UUID | None = None
    hotel_id: uuid.UUID | None = None
    respostas: dict[str, Any]
    # opcional, por pergunta: {"status": "confirmada|validar|estimado", "observacao": "...", "fonte": "..."}
    meta: dict[str, dict] = {}


@router.put("/answers")
def responder(body: RespostasIn, u: Usuario = Depends(usuario_atual), s: Session = Depends(sessao)) -> dict:
    city = hotel = None
    if body.city_id:
        if not u.supervisor:
            raise HTTPException(403, "respostas de mercado são do especialista")
        city = s.get(City, body.city_id)
        if city is None:
            raise HTTPException(404, "cidade não encontrada")
    if body.hotel_id:
        hotel = hotel_ou_404(s, body.hotel_id)
    try:
        gravadas = service.gravar(s, body.respostas, user_id=u.id, city=city, hotel=hotel, meta=body.meta)
    except service.RespostaInvalida as e:
        raise HTTPException(422, str(e)) from e
    auditar(s, u, "responder_questionario", "knowledge", str(body.hotel_id or body.city_id),
            depois={"perguntas": list(body.respostas),
                    "status": {p: (body.meta.get(p) or {}).get("status", service.STATUS_PADRAO) for p in body.respostas}}, tenant_id=hotel.tenant_id if hotel else None)
    return {"gravadas": [{"pergunta_id": g.pergunta_id, "versao": g.versao} for g in gravadas]}


@router.get("/answers")
def respostas(city_id: uuid.UUID | None = None, hotel_id: uuid.UUID | None = None,
              _: Usuario = Depends(usuario_atual), s: Session = Depends(sessao)) -> dict:
    if hotel_id:
        h = hotel_ou_404(s, hotel_id)
        return service.vigentes(s, city_id=h.city_id, hotel_id=h.id)
    if city_id:
        return service.vigentes(s, city_id=city_id)
    raise HTTPException(422, "informe city_id ou hotel_id")

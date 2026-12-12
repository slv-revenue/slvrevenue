"""Agenda do Congresso: índice semanal (forte/normal/fraca/esvaziada/recesso)."""

from __future__ import annotations

from dataclasses import asdict
from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import Usuario, sessao, usuario_atual
from app.jobs.routine import hoje_local
from app.market import congresso

router = APIRouter(prefix="/congresso")


@router.get("/semanas")
def semanas(de: date, ate: date, _: Usuario = Depends(usuario_atual), s: Session = Depends(sessao)) -> list[dict]:
    if ate < de or (ate - de).days > 800:
        raise HTTPException(422, "período inválido (máximo de ~2 anos)")
    return [asdict(w) for w in congresso.semanas(s, de, ate, hoje_local())]

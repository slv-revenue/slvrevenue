"""Autenticação (token Bearer) e sessão com contexto de tenant."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from collections.abc import Iterator
from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import TenantContext, new_session
from app.models import AppUser, Hotel, Role


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def novo_token() -> str:
    return "rm_" + secrets.token_urlsafe(32)


@dataclass(frozen=True)
class Usuario:
    id: uuid.UUID
    tenant_id: uuid.UUID | None
    papel: Role
    nome: str

    @property
    def supervisor(self) -> bool:
        return self.papel in (Role.supervisor, Role.admin)

    @property
    def ctx(self) -> TenantContext:
        return TenantContext(self.tenant_id, supervisor=self.supervisor)


def usuario_atual(authorization: str = Header(default="")) -> Usuario:
    if not authorization.lower().startswith("bearer "):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "token ausente")
    token = authorization[7:].strip()
    s = new_session(None)  # app_user não tem RLS: a busca por hash é global
    try:
        u = s.scalar(select(AppUser).where(AppUser.token_hash == hash_token(token), AppUser.ativo.is_(True)))
        if u is None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "token inválido")
        return Usuario(u.id, u.tenant_id, u.papel, u.nome)
    finally:
        s.close()


def sessao(u: Usuario = Depends(usuario_atual)) -> Iterator[Session]:
    s = new_session(u.ctx)
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def exigir_supervisor(u: Usuario = Depends(usuario_atual)) -> Usuario:
    if not u.supervisor:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "apenas supervisão")
    return u


def hotel_ou_404(s: Session, hotel_id: uuid.UUID) -> Hotel:
    # Com RLS, um hotel de outro tenant simplesmente não existe para quem consulta.
    h = s.get(Hotel, hotel_id)
    if h is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "hotel não encontrado")
    return h

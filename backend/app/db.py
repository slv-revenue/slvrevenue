"""Sessões de banco com contexto de tenant.

Toda transação começa com `set_config('app.tenant_id', ...)` e
`set_config('app.is_supervisor', ...)` (escopo da transação). As políticas de RLS
(ver migrations/versions/0001_inicial.py) usam essas variáveis, então um dono de
hotel nunca lê dados de outro tenant, nem por erro de código.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings


@dataclass(frozen=True)
class TenantContext:
    tenant_id: uuid.UUID | None
    supervisor: bool = False

    @classmethod
    def system(cls) -> "TenantContext":
        """Contexto dos jobs internos: enxerga todos os tenants."""
        return cls(tenant_id=None, supervisor=True)


_engine: Engine | None = None
_factory: sessionmaker[Session] | None = None


def get_engine() -> Engine:
    global _engine, _factory
    if _engine is None:
        _engine = create_engine(get_settings().database_url, pool_pre_ping=True)
        _factory = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


def reset_engine(url: str | None = None) -> None:
    """Usado nos testes para apontar para outro banco."""
    global _engine, _factory
    if _engine is not None:
        _engine.dispose()
    _engine = create_engine(url or get_settings().database_url, pool_pre_ping=True)
    _factory = sessionmaker(bind=_engine, expire_on_commit=False)


@event.listens_for(Session, "after_begin")
def _apply_tenant(session: Session, transaction, connection) -> None:  # noqa: ANN001
    ctx: TenantContext | None = session.info.get("tenant_ctx")
    if ctx is None:
        # Sem contexto = sem acesso a dados de tenant (RLS devolve zero linhas).
        connection.execute(text("select set_config('app.tenant_id', '', true), set_config('app.is_supervisor', 'off', true)"))
        return
    connection.execute(
        text("select set_config('app.tenant_id', :t, true), set_config('app.is_supervisor', :s, true)"),
        {"t": str(ctx.tenant_id) if ctx.tenant_id else "", "s": "on" if ctx.supervisor else "off"},
    )


def new_session(ctx: TenantContext | None) -> Session:
    get_engine()
    assert _factory is not None
    s = _factory()
    s.info["tenant_ctx"] = ctx
    return s


@contextmanager
def session_scope(ctx: TenantContext | None) -> Iterator[Session]:
    s = new_session(ctx)
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()

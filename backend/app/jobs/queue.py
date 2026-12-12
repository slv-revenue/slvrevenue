"""Fila de jobs no próprio Postgres (sem Redis no piloto).

- `enfileirar` com `chave_unica` evita duplicar o mesmo job (ex.: coleta da cidade no dia).
- O worker pega jobs com `FOR UPDATE SKIP LOCKED` (vários workers podem rodar em paralelo).
- Falha → nova tentativa com espera exponencial (1, 2, 4, 8… min); depois de
  `max_tentativas`, o job vira `dead` e aparece no painel para reprocessar.
"""

from __future__ import annotations

import logging
import traceback
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db import TenantContext, session_scope
from app.models import Job

log = logging.getLogger("rm.jobs")
Handler = Callable[[Session, dict[str, Any]], dict | None]
HANDLERS: dict[str, Handler] = {}


def handler(tipo: str) -> Callable[[Handler], Handler]:
    def deco(fn: Handler) -> Handler:
        HANDLERS[tipo] = fn
        return fn
    return deco


def enfileirar(s: Session, tipo: str, args: dict[str, Any], chave_unica: str | None = None,
               executar_apos: datetime | None = None, max_tentativas: int = 5) -> int | None:
    stmt = insert(Job).values(tipo=tipo, args=args, chave_unica=chave_unica, max_tentativas=max_tentativas,
                              executar_apos=executar_apos or datetime.now(timezone.utc))
    stmt = stmt.on_conflict_do_nothing(index_elements=["chave_unica"]).returning(Job.id)
    return s.execute(stmt).scalar()


def _pegar(s: Session) -> Job | None:
    job = s.scalars(select(Job).where(Job.status == "queued", Job.executar_apos <= datetime.now(timezone.utc))
                    .order_by(Job.executar_apos, Job.id).limit(1).with_for_update(skip_locked=True)).first()
    if job:
        job.status = "running"
        job.tentativas += 1
    return job


def executar_um() -> bool:
    """Executa um job pendente. Retorna False se a fila estava vazia."""
    ctx = TenantContext.system()
    with session_scope(ctx) as s:
        job = _pegar(s)
        if job is None:
            return False
        job_id, tipo, args = job.id, job.tipo, dict(job.args)
    fn = HANDLERS.get(tipo)
    try:
        if fn is None:
            raise RuntimeError(f"handler não registrado: {tipo}")
        with session_scope(ctx) as s:
            resultado = fn(s, args)
        with session_scope(ctx) as s:
            s.execute(update(Job).where(Job.id == job_id).values(status="done", resultado=resultado, erro=None))
    except Exception as e:  # noqa: BLE001 — qualquer falha vira retentativa
        log.exception("job %s (%s) falhou", job_id, tipo)
        with session_scope(ctx) as s:
            job = s.get(Job, job_id)
            dead = job.tentativas >= job.max_tentativas
            job.status = "dead" if dead else "queued"
            job.erro = f"{e!r}\n{traceback.format_exc()[-2000:]}"
            if not dead:
                job.executar_apos = datetime.now(timezone.utc) + timedelta(minutes=2 ** (job.tentativas - 1))
    return True


def drenar(limite: int = 1000) -> int:
    n = 0
    while n < limite and executar_um():
        n += 1
    return n


def reprocessar(s: Session, job_id: int) -> None:
    job = s.get(Job, job_id)
    if job and job.status in ("dead", "failed", "done"):
        job.status, job.tentativas, job.executar_apos = "queued", 0, datetime.now(timezone.utc)

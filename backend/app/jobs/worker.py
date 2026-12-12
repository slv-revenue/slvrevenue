"""Worker + agendador.

    python -m app.jobs.worker            # loop contínuo
    python -m app.jobs.worker --once     # executa o que estiver na fila e sai

Agenda: todo dia às 03:00 (fuso RM_DEFAULT_TIMEZONE) enfileira `rotina_diaria`.
A chave única impede duplicar a rotina do dia, mesmo com vários workers.
"""

from __future__ import annotations

import argparse
import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import app.jobs.routine  # noqa: F401 — registra os handlers
from app.config import get_settings
from app.db import TenantContext, session_scope
from app.jobs.queue import drenar, enfileirar

HORA_ROTINA = 3


def agendar_se_preciso() -> None:
    agora = datetime.now(ZoneInfo(get_settings().default_timezone))
    if agora.hour >= HORA_ROTINA:
        d = agora.date()
        with session_scope(TenantContext.system()) as s:
            enfileirar(s, "rotina_diaria", {"data": d.isoformat()}, chave_unica=f"rotina:{d}")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    a = ap.parse_args()
    if a.once:
        print(f"jobs executados: {drenar()}")
        return
    while True:
        agendar_se_preciso()
        if drenar(limite=50) == 0:
            time.sleep(30)


if __name__ == "__main__":
    main()

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

import app.jobs.routine  # noqa: F401 — registra os handlers da fila
from app.api import routes_admin, routes_congresso, routes_events, routes_hotels, routes_knowledge

app = FastAPI(title="Agente de RM — Inteligência de Preço", version="0.1.0")
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173"], allow_methods=["*"],
                   allow_headers=["*"])
app.include_router(routes_admin.router, tags=["supervisão"])
app.include_router(routes_hotels.router, tags=["hotéis"])
app.include_router(routes_events.router, tags=["eventos"])
app.include_router(routes_knowledge.router, tags=["questionário"])
app.include_router(routes_congresso.router, tags=["congresso"])


@app.get("/health")
def health() -> dict:
    return {"ok": True}

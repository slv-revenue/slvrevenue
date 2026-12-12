"""Comandos de administração.

    python -m app.cli migrate                 # aplica as migrações (usa RM_DATABASE_ADMIN_URL)
    python -m app.cli bootstrap EMAIL NOME    # cria o primeiro usuário de supervisão e mostra o token
    python -m app.cli demo [--dias 21]        # cria Brasília + hotel demo com dados simulados (sem custo)
    python -m app.cli congresso [--desde 2024-01-01]  # agenda do Congresso (dados abertos, sem custo)
    python -m app.cli questionario ARQUIVO.json [--hotel-id UUID]  # carga do questionário preenchido
"""

from __future__ import annotations

import argparse
import json
import uuid
from datetime import date, timedelta

from alembic import command
from alembic.config import Config
from sqlalchemy import select

from app.api.deps import hash_token, novo_token
from app.config import get_settings
from app.db import TenantContext, session_scope
from app.demand import sync
from app.integrations.rates.simulated import SimulatedRateSource
from app.jobs.routine import hoje_local, rodar_mercado
from app.knowledge import carga
from app.market import congresso, events
from app.models import AppUser, City, CompetitorProperty, CompsetMember, Hotel, RatePlan, Role, RoomType, Tenant

CONCORRENTES_DEMO = [
    # nome, categoria, nota, lat, lng, café incluso na menor tarifa, reembolsável
    ("Hotel Eixo Norte", 4, 4.4, -15.7868, -47.8836, True, True),
    ("Executivo Setor Sul", 4, 4.2, -15.7975, -47.8919, True, False),
    ("Plaza Esplanada", 5, 4.6, -15.7912, -47.8822, True, True),
    ("Business Asa Sul", 3, 4.0, -15.8040, -47.8960, False, True),
    ("Torre Brasília", 4, 4.3, -15.7890, -47.8870, True, True),
    ("Conforto Setor Norte", 3, 4.1, -15.7850, -47.8890, False, False),
    ("Grand Congresso", 5, 4.7, -15.7995, -47.8640, True, True),
    ("Pousada Lago", 3, 4.5, -15.8300, -47.8400, True, True),
]


def migrate(url: str | None = None) -> None:
    cfg = Config("alembic.ini")
    cfg.attributes["url"] = url or get_settings().database_admin_url
    command.upgrade(cfg, "head")


def bootstrap(email: str, nome: str) -> str:
    token = novo_token()
    with session_scope(TenantContext.system()) as s:
        s.add(AppUser(email=email, nome=nome, papel=Role.admin, tenant_id=None, token_hash=hash_token(token)))
    return token


def demo(dias: int = 21, hoje: date | None = None) -> dict:
    """Cria um ambiente completo com coletas SIMULADAS dos últimos `dias` dias (sem custo)."""
    hoje = hoje or hoje_local()
    with session_scope(TenantContext.system()) as s:
        city = s.scalar(select(City).where(City.nome == "Brasília", City.uf == "DF"))
        if city is None:
            city = City(nome="Brasília", uf="DF")
            s.add(city)
            s.flush()
            events.semear_calendario(s, city.id, [hoje.year - 1, hoje.year, hoje.year + 1])
        tenant = Tenant(nome="Cliente Demo")
        s.add(tenant)
        s.flush()
        hotel = Hotel(tenant_id=tenant.id, city_id=city.id, nome="Hotel Demo Brasília", quartos=80, categoria=4,
                      nota=4.3, lat=-15.7930, lng=-47.8850, demand_source="sandbox")
        s.add(hotel)
        s.flush()
        s.add(RoomType(tenant_id=tenant.id, hotel_id=hotel.id, codigo="STD", nome="Standard", quartos=80, is_base=True))
        s.add(RatePlan(tenant_id=tenant.id, hotel_id=hotel.id, codigo="BAR", nome="Melhor tarifa", dinamico=True))
        s.flush()
        for i, (nome, cat, nota, lat, lng, cafe, reemb) in enumerate(CONCORRENTES_DEMO):
            c = CompetitorProperty(city_id=city.id, nome=nome, property_token=f"demo-{uuid.uuid4().hex[:12]}",
                                   categoria=cat, nota=nota, lat=lat, lng=lng, menor_tarifa_inclui_cafe=cafe,
                                   menor_tarifa_reembolsavel=reemb)
            s.add(c)
            s.flush()
            s.add(CompsetMember(tenant_id=tenant.id, hotel_id=hotel.id, competitor_id=c.id, principal=i < 2))
        token = novo_token()
        s.add(AppUser(email=f"dono+{tenant.id.hex[:6]}@demo.local", nome="Dono Demo", papel=Role.owner,
                      tenant_id=tenant.id, token_hash=hash_token(token)))
        s.flush()
        # demanda: 90 dias de histórico simulado no CM sandbox
        sync.aquecer_sandbox(s, hotel, hoje, 90)
        city_id, hotel_id = city.id, hotel.id

    # mercado: coletas simuladas dia a dia (constrói o histórico de snapshots)
    for k in range(dias, -1, -1):
        d = hoje - timedelta(days=k)
        with session_scope(TenantContext.system()) as s:
            rodar_mercado(s, city_id, d, source=SimulatedRateSource(today=lambda d=d: d))
    return {"city_id": str(city_id), "hotel_id": str(hotel_id), "token_dono": token, "dias_de_coleta": dias + 1}


def coletar_congresso(desde: date | None = None, hoje: date | None = None) -> dict:
    """Agenda do Congresso de `desde` (padrão: 7 dias atrás) até ~2 meses à frente, mês a mês."""
    hoje = hoje or hoje_local()
    st = get_settings()
    desde = desde or hoje - timedelta(days=st.congresso_dias_atras)
    ate = hoje + timedelta(days=st.congresso_dias_frente)
    total = {"respostas": 0, "itens": 0, "falhas": 0}
    for ini, fim in congresso.meses(desde, ate):
        with session_scope(TenantContext.system()) as s:  # um mês por transação
            r = congresso.coletar(s, ini, fim, hoje, settings=st)
        for k in total:
            total[k] += r[k]
    return {"de": desde.isoformat(), "ate": ate.isoformat(), **total}


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate")
    b = sub.add_parser("bootstrap")
    b.add_argument("email")
    b.add_argument("nome")
    d = sub.add_parser("demo")
    d.add_argument("--dias", type=int, default=21)
    c = sub.add_parser("congresso")
    c.add_argument("--desde", type=date.fromisoformat, default=None)
    q = sub.add_parser("questionario")
    q.add_argument("arquivo")
    q.add_argument("--hotel-id", type=uuid.UUID, default=None)
    a = ap.parse_args()
    if a.cmd == "migrate":
        migrate()
        print("migrações aplicadas")
    elif a.cmd == "bootstrap":
        print(f"token de supervisão (guarde, não é exibido de novo):\n{bootstrap(a.email, a.nome)}")
    elif a.cmd == "demo":
        r = demo(a.dias)
        print("ambiente demo criado:")
        for k, v in r.items():
            print(f"  {k}: {v}")
    elif a.cmd == "congresso":
        print(f"agenda do Congresso: {coletar_congresso(a.desde)}")
    elif a.cmd == "questionario":
        with session_scope(TenantContext.system()) as s:
            r = carga.carregar_arquivo(s, a.arquivo, hotel_id=a.hotel_id)
        print(json.dumps(r, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

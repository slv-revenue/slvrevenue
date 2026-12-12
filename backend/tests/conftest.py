import os

# Banco de teste (separado). A aplicação conecta como rm_app (sem superusuário) para o RLS valer.
os.environ.setdefault("RM_DATABASE_URL", "postgresql+psycopg://rm_app:rm_app@localhost:5432/agente_rm_test")
os.environ.setdefault("RM_DATABASE_ADMIN_URL", "postgresql+psycopg://postgres@localhost:5432/agente_rm_test")
os.environ["RM_RATE_PROVIDER"] = "simulated"
os.environ["RM_SEARCH_BUDGET_MONTH"] = "1000"
os.environ["RM_CONGRESSO_ENABLED"] = "false"  # testes nunca acessam a internet

import uuid  # noqa: E402
from datetime import date  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

from app.api.deps import hash_token, novo_token  # noqa: E402
from app.cli import migrate  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import TenantContext, reset_engine, session_scope  # noqa: E402
from app.models import (  # noqa: E402
    AppUser,
    City,
    CompetitorProperty,
    CompsetMember,
    Hotel,
    RatePlan,
    Role,
    RoomType,
    Tenant,
)

HOJE = date(2026, 3, 10)  # uma terça-feira


@pytest.fixture(scope="session", autouse=True)
def _schema():
    admin = create_engine(get_settings().database_admin_url)
    with admin.begin() as c:
        c.execute(text("drop schema public cascade; create schema public; grant all on schema public to public"))
    admin.dispose()
    migrate(get_settings().database_admin_url)
    reset_engine(get_settings().database_url)
    yield


@pytest.fixture(autouse=True)
def _limpar():
    yield
    admin = create_engine(get_settings().database_admin_url)
    with admin.begin() as c:
        tabelas = c.execute(text("select tablename from pg_tables where schemaname='public' "
                                 "and tablename <> 'alembic_version'")).scalars().all()
        c.execute(text(f"truncate {', '.join(tabelas)} restart identity cascade"))
    admin.dispose()


def sys_session():
    return session_scope(TenantContext.system())


@pytest.fixture
def cenario():
    """Cidade + tenant + hotel + 5 concorrentes no compset."""
    with sys_session() as s:
        city = City(nome="Brasília", uf="DF")
        s.add(city)
        s.flush()
        t = Tenant(nome="Cliente A")
        s.add(t)
        s.flush()
        h = Hotel(tenant_id=t.id, city_id=city.id, nome="Hotel A", quartos=50, categoria=4, nota=4.3,
                  lat=-15.79, lng=-47.88, demand_source="sandbox")
        s.add(h)
        s.flush()
        s.add(RoomType(tenant_id=t.id, hotel_id=h.id, codigo="STD", nome="Standard", quartos=50, is_base=True))
        s.add(RatePlan(tenant_id=t.id, hotel_id=h.id, codigo="BAR", nome="BAR"))
        comps = []
        for i in range(5):
            c = CompetitorProperty(city_id=city.id, nome=f"Concorrente {i}", property_token=f"tok-{i}",
                                   categoria=4, nota=4.2, lat=-15.79 + i / 1000, lng=-47.88,
                                   menor_tarifa_inclui_cafe=True, menor_tarifa_reembolsavel=True)
            s.add(c)
            s.flush()
            s.add(CompsetMember(tenant_id=t.id, hotel_id=h.id, competitor_id=c.id, principal=(i == 0)))
            comps.append(c.id)
        return {"city_id": city.id, "tenant_id": t.id, "hotel_id": h.id, "competitors": comps}


def criar_usuario(papel: Role, tenant_id: uuid.UUID | None) -> str:
    token = novo_token()
    with sys_session() as s:
        s.add(AppUser(email=f"{uuid.uuid4().hex[:8]}@t.local", nome="u", papel=papel, tenant_id=tenant_id,
                      token_hash=hash_token(token)))
    return token


@pytest.fixture
def client():
    from app.main import app
    return TestClient(app)

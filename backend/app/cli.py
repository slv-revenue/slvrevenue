"""Comandos de administração.

    python -m app.cli migrate                 # aplica as migrações (usa RM_DATABASE_ADMIN_URL)
    python -m app.cli bootstrap EMAIL NOME    # cria o primeiro usuário de supervisão e mostra o token
    python -m app.cli demo [--dias 21]        # cria Brasília + hotel demo com dados simulados (sem custo)
    python -m app.cli congresso [--desde 2024-01-01]  # agenda do Congresso (dados abertos, sem custo)
    python -m app.cli questionario ARQUIVO.json [--hotel-id UUID]  # carga do questionário preenchido
    python -m app.cli tarifa-publica --buscar "Urban Brasília"     # acha o hotel no Google Hotels (1 busca)
    python -m app.cli tarifa-publica --token TOKEN [--hotel-id UUID] [--cafe sim|nao] [--reembolsavel sim|nao]
                                              # coleta a tarifa pública do próprio hotel com o compset
    python -m app.cli tarifa-escada ARQUIVO.json   # minha tarifa = BAR do plano de carga × fator do canal (sem busca)
    python -m app.cli canal-compset "Booking.com" [--cidade-id UUID]   # compset usa o preço desse site
    python -m app.cli canal-compset --desligar [--cidade-id UUID]      # volta ao menor preço do Google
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
from app.integrations.rates.factory import build_rate_source
from app.integrations.rates.simulated import SimulatedRateSource
from app.jobs.routine import hoje_local, rodar_mercado
from app.knowledge import carga
from app.market import collection, congresso, events, tarifa_propria
from app.models import AppUser, AuditLog, City, CompetitorProperty, CompsetMember, Hotel, RatePlan, Role, RoomType, Tenant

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
        # tarifa pública do próprio hotel (simulada), coletada junto com o compset
        tarifa_propria.vincular(s, hotel, f"demo-proprio-{uuid.uuid4().hex[:12]}", inclui_cafe=False,
                                reembolsavel=False)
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


def _hotel_unico(s, hotel_id: uuid.UUID | None) -> Hotel:  # noqa: ANN001
    if hotel_id:
        h = s.get(Hotel, hotel_id)
        if h is None:
            raise SystemExit(f"hotel {hotel_id} não encontrado")
        return h
    hoteis = s.scalars(select(Hotel)).all()
    if len(hoteis) != 1:
        raise SystemExit(f"há {len(hoteis)} hotéis cadastrados: informe --hotel-id")
    return hoteis[0]


def canal_compset(canal: str | None, cidade_id: uuid.UUID | None = None) -> dict:
    """Escolhe o site cujo preço vale para o compset da cidade (rodízio de buscas de detalhe + fator)."""
    with session_scope(TenantContext.system()) as s:
        if cidade_id:
            city = s.get(City, cidade_id)
            if city is None:
                raise SystemExit(f"cidade {cidade_id} não encontrada")
        else:
            cidades = s.scalars(select(City)).all()
            if len(cidades) != 1:
                raise SystemExit(f"há {len(cidades)} cidades cadastradas: informe --cidade-id")
            city = cidades[0]
        antes = city.canal_compset
        city.canal_compset = canal.strip() if canal else None
        s.add(AuditLog(tenant_id=None, ator="system:cli", acao="escolher_canal_compset", entidade="city",
                       entidade_id=str(city.id), antes={"canal_compset": antes},
                       depois={"canal_compset": city.canal_compset}))
        return {"cidade": city.nome, "canal_compset": city.canal_compset, "antes": antes}


def tarifa_publica(hotel_id: uuid.UUID | None = None, buscar: str | None = None, token: str | None = None,
                   cafe: bool | None = None, reembolsavel: bool | None = None) -> dict:
    """Procura o hotel no Google Hotels (--buscar, 1 busca) ou liga o hotel ao token (--token)."""
    with session_scope(TenantContext.system()) as s:
        h = _hotel_unico(s, hotel_id)
        if buscar:
            st = get_settings()
            cands = collection.resolver_concorrente(s, build_rate_source(st), st, h.city, buscar, hoje_local())
            return {"hotel": h.nome, "candidatos": cands, "custo_buscas": 1,
                    "proximo_passo": "rode de novo com --token <property_token do candidato certo>"}
        if not token:
            raise SystemExit("informe --buscar NOME ou --token TOKEN")
        r = tarifa_propria.vincular(s, h, token, inclui_cafe=cafe, reembolsavel=reembolsavel)
        s.add(AuditLog(tenant_id=h.tenant_id, ator="system:cli", acao="vincular_tarifa_publica", entidade="hotel",
                       entidade_id=str(h.id), antes={"propriedade_mercado_id": r["anterior"]},
                       depois={"property_token": token, "propriedade_mercado_id": str(r["id"]),
                               "menor_tarifa_inclui_cafe": cafe, "menor_tarifa_reembolsavel": reembolsavel}))
        return {"hotel": h.nome, "propriedade_mercado_id": str(r["id"]), "ja_existia": r["ja_existia"],
                "aviso": "a tarifa pública entra na próxima coleta diária (+1 busca por dia)"}


def _sim_nao(v: str) -> bool:
    if v.lower() in ("sim", "s", "true", "1"):
        return True
    if v.lower() in ("nao", "não", "n", "false", "0"):
        return False
    raise argparse.ArgumentTypeError("use sim ou nao")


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
    tp = sub.add_parser("tarifa-publica")
    tp.add_argument("--hotel-id", type=uuid.UUID, default=None)
    tp.add_argument("--buscar", default=None)
    tp.add_argument("--token", default=None)
    tp.add_argument("--cafe", type=_sim_nao, default=None, help="a menor tarifa pública inclui café? sim|nao")
    tp.add_argument("--reembolsavel", type=_sim_nao, default=None, help="a menor tarifa pública é reembolsável? sim|nao")
    te = sub.add_parser("tarifa-escada")
    te.add_argument("arquivo")
    cc = sub.add_parser("canal-compset")
    cc.add_argument("canal", nargs="?", default=None)
    cc.add_argument("--desligar", action="store_true")
    cc.add_argument("--cidade-id", type=uuid.UUID, default=None)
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
    elif a.cmd == "tarifa-publica":
        r = tarifa_publica(a.hotel_id, a.buscar, a.token, a.cafe, a.reembolsavel)
        print(json.dumps(r, ensure_ascii=False, indent=2, default=str))
    elif a.cmd == "canal-compset":
        if bool(a.canal) == a.desligar:
            raise SystemExit("informe o nome do site (ex.: Booking.com) ou --desligar")
        print(json.dumps(canal_compset(a.canal, a.cidade_id), ensure_ascii=False, indent=2, default=str))
    elif a.cmd == "tarifa-escada":
        from app.market import escada

        with session_scope(TenantContext.system()) as s:
            r = escada.carregar_arquivo(s, a.arquivo)
        print(json.dumps(r, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()

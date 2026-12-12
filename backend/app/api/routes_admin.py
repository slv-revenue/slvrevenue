"""Rotas de supervisão: clientes, usuários, cidades, concorrentes, fila e consumo de buscas."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import Usuario, exigir_supervisor, hash_token, novo_token, sessao, usuario_atual
from app.config import get_settings
from app.integrations.rates.factory import build_rate_source
from app.jobs import queue
from app.jobs.routine import hoje_local
from app.market import budget, collection, events
from app.models import AppUser, AuditLog, City, CompetitorProperty, Job, RawFetch, Role, SearchUsage, Tenant

router = APIRouter()


def auditar(s: Session, u: Usuario, acao: str, entidade: str, entidade_id: str | None,
            antes: dict | None = None, depois: dict | None = None, tenant_id: uuid.UUID | None = None) -> None:
    s.add(AuditLog(tenant_id=tenant_id if tenant_id is not None else u.tenant_id, ator=f"user:{u.id}", acao=acao,
                   entidade=entidade, entidade_id=entidade_id, antes=antes, depois=depois))


@router.get("/me")
def me(u: Usuario = Depends(usuario_atual)) -> dict:
    return {"id": u.id, "nome": u.nome, "papel": u.papel, "tenant_id": u.tenant_id}


# ------------------------------------------------------------------ clientes e usuários
class TenantIn(BaseModel):
    nome: str = Field(min_length=2)
    plano: str = "piloto"


@router.post("/tenants", status_code=201)
def criar_tenant(body: TenantIn, u: Usuario = Depends(exigir_supervisor), s: Session = Depends(sessao)) -> dict:
    t = Tenant(nome=body.nome, plano=body.plano)
    s.add(t)
    s.flush()
    auditar(s, u, "criar", "tenant", str(t.id), depois=body.model_dump(), tenant_id=t.id)
    return {"id": t.id, "nome": t.nome}


@router.get("/tenants")
def listar_tenants(_: Usuario = Depends(exigir_supervisor), s: Session = Depends(sessao)) -> list[dict]:
    return [{"id": t.id, "nome": t.nome, "plano": t.plano} for t in s.scalars(select(Tenant).order_by(Tenant.nome))]


class UserIn(BaseModel):
    email: EmailStr
    nome: str
    papel: Role
    tenant_id: uuid.UUID | None = None


@router.post("/users", status_code=201)
def criar_usuario(body: UserIn, u: Usuario = Depends(exigir_supervisor), s: Session = Depends(sessao)) -> dict:
    if body.papel == Role.owner and body.tenant_id is None:
        raise HTTPException(422, "dono de hotel precisa de tenant_id")
    if body.papel != Role.owner and body.tenant_id is not None:
        raise HTTPException(422, "usuários de supervisão não pertencem a um tenant")
    token = novo_token()
    nu = AppUser(email=body.email, nome=body.nome, papel=body.papel, tenant_id=body.tenant_id,
                 token_hash=hash_token(token))
    s.add(nu)
    s.flush()
    auditar(s, u, "criar", "app_user", str(nu.id), depois={"email": body.email, "papel": body.papel.value},
            tenant_id=body.tenant_id)
    return {"id": nu.id, "token": token, "aviso": "guarde o token: ele não é exibido de novo"}


# ------------------------------------------------------------------ cidades
class CityIn(BaseModel):
    nome: str
    uf: str = Field(min_length=2, max_length=2)
    fuso: str = "America/Sao_Paulo"
    cafe_valor: Decimal = Decimal("40")
    nao_reembolsavel_desconto_pct: float = Field(12.0, ge=0, lt=60)


@router.get("/cities")
def listar_cidades(_: Usuario = Depends(usuario_atual), s: Session = Depends(sessao)) -> list[dict]:
    return [{"id": c.id, "nome": c.nome, "uf": c.uf, "cafe_valor": c.cafe_valor,
             "nao_reembolsavel_desconto_pct": c.nao_reembolsavel_desconto_pct} for c in s.scalars(select(City))]


@router.post("/cities", status_code=201)
def criar_cidade(body: CityIn, u: Usuario = Depends(exigir_supervisor), s: Session = Depends(sessao)) -> dict:
    c = City(**body.model_dump())
    s.add(c)
    s.flush()
    hoje = hoje_local()
    n = events.semear_calendario(s, c.id, [hoje.year, hoje.year + 1])
    auditar(s, u, "criar", "city", str(c.id), depois=body.model_dump(mode="json"))
    return {"id": c.id, "feriados_cadastrados": n}


class CityPatch(BaseModel):
    cafe_valor: Decimal | None = None
    nao_reembolsavel_desconto_pct: float | None = Field(None, ge=0, lt=60)


@router.patch("/cities/{city_id}")
def ajustar_cidade(city_id: uuid.UUID, body: CityPatch, u: Usuario = Depends(exigir_supervisor),
                   s: Session = Depends(sessao)) -> dict:
    c = s.get(City, city_id) or _404("cidade")
    antes = {"cafe_valor": str(c.cafe_valor), "nao_reembolsavel_desconto_pct": c.nao_reembolsavel_desconto_pct}
    for k, v in body.model_dump(exclude_none=True).items():
        setattr(c, k, v)
    auditar(s, u, "ajustar_normalizacao", "city", str(c.id), antes=antes, depois=body.model_dump(mode="json", exclude_none=True))
    return {"ok": True, "aviso": "vale para as próximas normalizações; rode reprocessar_bruto para refazer o histórico"}


# ------------------------------------------------------------------ concorrentes
class ResolverIn(BaseModel):
    city_id: uuid.UUID
    nome: str


@router.post("/competitors/resolve")
def resolver(body: ResolverIn, _: Usuario = Depends(exigir_supervisor), s: Session = Depends(sessao)) -> dict:
    """Procura o hotel no Google Hotels (custa 1 busca) e devolve candidatos com property_token."""
    city = s.get(City, body.city_id) or _404("cidade")
    settings = get_settings()
    cands = collection.resolver_concorrente(s, build_rate_source(settings), settings, city, body.nome, hoje_local())
    return {"candidatos": cands, "custo_buscas": 1}


class CompetitorIn(BaseModel):
    city_id: uuid.UUID
    nome: str
    property_token: str
    categoria: float | None = None
    nota: float | None = Field(None, ge=0, le=5)
    lat: float | None = None
    lng: float | None = None
    menor_tarifa_inclui_cafe: bool | None = None
    menor_tarifa_reembolsavel: bool | None = None
    fator_normalizacao: float = Field(1.0, gt=0.5, lt=2.0)


@router.post("/competitors", status_code=201)
def criar_concorrente(body: CompetitorIn, u: Usuario = Depends(exigir_supervisor), s: Session = Depends(sessao)) -> dict:
    existente = s.scalar(select(CompetitorProperty).where(CompetitorProperty.property_token == body.property_token))
    if existente:
        return {"id": existente.id, "ja_existia": True}
    c = CompetitorProperty(**body.model_dump())
    s.add(c)
    s.flush()
    auditar(s, u, "criar", "competitor", str(c.id), depois=body.model_dump(mode="json"))
    return {"id": c.id, "ja_existia": False}


@router.get("/competitors")
def listar_concorrentes(city_id: uuid.UUID, _: Usuario = Depends(usuario_atual), s: Session = Depends(sessao)) -> list[dict]:
    return [{"id": c.id, "nome": c.nome, "categoria": c.categoria, "nota": c.nota, "ativo": c.ativo,
             "menor_tarifa_inclui_cafe": c.menor_tarifa_inclui_cafe,
             "menor_tarifa_reembolsavel": c.menor_tarifa_reembolsavel, "fator_calibrado_em": c.fator_calibrado_em}
            for c in s.scalars(select(CompetitorProperty).where(CompetitorProperty.city_id == city_id)
                               .order_by(CompetitorProperty.nome))]


# ------------------------------------------------------------------ consumo, coletas e fila
@router.get("/usage/searches")
def consumo(_: Usuario = Depends(exigir_supervisor), s: Session = Depends(sessao)) -> dict:
    settings = get_settings()
    hoje = hoje_local()
    provider = "serpapi" if settings.rate_provider == "serpapi" else settings.rate_provider
    orc = budget.orcamento(s, provider, settings.search_budget_month, settings.search_budget_reserve_pct, hoje)
    detalhe = s.execute(select(SearchUsage.motivo, SearchUsage.buscas)
                        .where(SearchUsage.mes == orc.mes, SearchUsage.provider == provider)).all()
    dias_passados = hoje.day
    ritmo = orc.usado / dias_passados if dias_passados else 0
    return {**orc.as_dict(), "provider": provider, "por_motivo": dict(detalhe),
            "projecao_fim_do_mes": round(orc.usado + ritmo * (orc.dias_restantes - 1))}


@router.get("/fetches")
def coletas(city_id: uuid.UUID, dia: date | None = None, _: Usuario = Depends(exigir_supervisor),
            s: Session = Depends(sessao)) -> list[dict]:
    d = dia or hoje_local()
    rows = s.scalars(select(RawFetch).where(RawFetch.city_id == city_id, RawFetch.coleta_dia == d)
                     .order_by(RawFetch.id)).all()
    return [{"id": r.id, "engine": r.engine, "motivo": r.motivo, "status": r.status, "erro": r.erro,
             "competitor_id": r.competitor_id, "cost_units": r.cost_units, "coletado_em": r.coletado_em} for r in rows]


class RodarIn(BaseModel):
    data: date | None = None


@router.post("/jobs/daily", status_code=202)
def disparar_rotina(body: RodarIn, u: Usuario = Depends(exigir_supervisor), s: Session = Depends(sessao)) -> dict:
    d = body.data or hoje_local()
    jid = queue.enfileirar(s, "rotina_diaria", {"data": d.isoformat()}, chave_unica=f"rotina:{d}")
    auditar(s, u, "disparar", "job", str(jid), depois={"tipo": "rotina_diaria", "data": d.isoformat()})
    return {"job_id": jid, "ja_enfileirado": jid is None}


class ReprocIn(BaseModel):
    city_id: uuid.UUID
    de: date
    ate: date


@router.post("/jobs/reprocess", status_code=202)
def reprocessar(body: ReprocIn, u: Usuario = Depends(exigir_supervisor), s: Session = Depends(sessao)) -> dict:
    jid = queue.enfileirar(s, "reprocessar_bruto", body.model_dump(mode="json"))
    auditar(s, u, "disparar", "job", str(jid), depois={"tipo": "reprocessar_bruto", **body.model_dump(mode="json")})
    return {"job_id": jid}


@router.get("/jobs")
def listar_jobs(status: str | None = None, _: Usuario = Depends(exigir_supervisor), s: Session = Depends(sessao)) -> list[dict]:
    q = select(Job).order_by(Job.id.desc()).limit(100)
    if status:
        q = q.where(Job.status == status)
    return [{"id": j.id, "tipo": j.tipo, "status": j.status, "tentativas": j.tentativas, "args": j.args,
             "erro": (j.erro or "")[:500] or None, "resultado": j.resultado, "atualizado_em": j.atualizado_em}
            for j in s.scalars(q)]


@router.post("/jobs/{job_id}/retry")
def retentar(job_id: int, _: Usuario = Depends(exigir_supervisor), s: Session = Depends(sessao)) -> dict:
    queue.reprocessar(s, job_id)
    return {"ok": True}


def _404(oque: str):  # noqa: ANN202
    raise HTTPException(404, f"{oque} não encontrado(a)")

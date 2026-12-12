"""Rotas do hotel: cadastro, limites, compset, calendário, histórico, importação e sandbox."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app import calendar_view
from app.api.deps import Usuario, exigir_supervisor, hotel_ou_404, sessao, usuario_atual
from app.api.routes_admin import auditar
from app.demand import sync
from app.integrations.demand.base import RateChange
from app.integrations.demand.csv_import import importar_otb
from app.integrations.demand.sandbox import SandboxChannel
from app.jobs.routine import hoje_local
from app.market import history, tarifa_propria
from app.models import (
    Autonomy,
    BlockedDate,
    City,
    CompetitorProperty,
    CompsetMember,
    Hotel,
    HotelLimits,
    RatePlan,
    RoomType,
    SandboxState,
)

router = APIRouter(prefix="/hotels")


class HotelIn(BaseModel):
    nome: str
    city_id: uuid.UUID
    quartos: int = Field(gt=0)
    categoria: float | None = Field(None, ge=1, le=5)
    nota: float | None = Field(None, ge=0, le=5)
    lat: float | None = None
    lng: float | None = None
    tolerancia_calendario_pct: float = Field(5.0, ge=0, le=50)
    ref_inclui_cafe: bool = True
    ref_reembolsavel: bool = True
    demand_source: str = Field("sandbox", pattern="^(sandbox|csv)$")
    # supervisão cria hotéis para um cliente; o dono cria no próprio tenant
    tenant_id: uuid.UUID | None = None
    # quarto e tarifa de referência criados junto
    quarto_ref_codigo: str = "STD"
    quarto_ref_nome: str = "Standard"
    tarifa_ref_codigo: str = "BAR"
    tarifa_ref_nome: str = "Melhor tarifa disponível"


def _hotel_dict(h: Hotel) -> dict:
    return {"id": h.id, "tenant_id": h.tenant_id, "nome": h.nome, "city_id": h.city_id, "quartos": h.quartos,
            "categoria": h.categoria, "nota": h.nota, "autonomia": h.autonomia, "demand_source": h.demand_source,
            "tolerancia_calendario_pct": h.tolerancia_calendario_pct, "ref_inclui_cafe": h.ref_inclui_cafe,
            "ref_reembolsavel": h.ref_reembolsavel, "propriedade_mercado_id": h.propriedade_mercado_id,
            "canal_tarifa_publica": h.canal_tarifa_publica}


@router.get("")
def listar(_: Usuario = Depends(usuario_atual), s: Session = Depends(sessao)) -> list[dict]:
    return [_hotel_dict(h) for h in s.scalars(select(Hotel).order_by(Hotel.nome))]


@router.post("", status_code=201)
def criar(body: HotelIn, u: Usuario = Depends(usuario_atual), s: Session = Depends(sessao)) -> dict:
    tenant_id = body.tenant_id if u.supervisor else u.tenant_id
    if tenant_id is None:
        raise HTTPException(422, "informe tenant_id")
    if not s.get(City, body.city_id):
        raise HTTPException(404, "cidade não encontrada")
    dados = body.model_dump(exclude={"tenant_id", "quarto_ref_codigo", "quarto_ref_nome", "tarifa_ref_codigo", "tarifa_ref_nome"})
    h = Hotel(tenant_id=tenant_id, **dados)
    s.add(h)
    s.flush()
    s.add(RoomType(tenant_id=tenant_id, hotel_id=h.id, codigo=body.quarto_ref_codigo, nome=body.quarto_ref_nome,
                   quartos=body.quartos, is_base=True))
    s.add(RatePlan(tenant_id=tenant_id, hotel_id=h.id, codigo=body.tarifa_ref_codigo, nome=body.tarifa_ref_nome,
                   inclui_cafe=body.ref_inclui_cafe, reembolsavel=body.ref_reembolsavel, dinamico=True))
    auditar(s, u, "criar", "hotel", str(h.id), depois=body.model_dump(mode="json"), tenant_id=tenant_id)
    return _hotel_dict(h)


@router.get("/{hotel_id}")
def obter(hotel_id: uuid.UUID, _: Usuario = Depends(usuario_atual), s: Session = Depends(sessao)) -> dict:
    return _hotel_dict(hotel_ou_404(s, hotel_id))


class AutonomiaIn(BaseModel):
    autonomia: Autonomy


@router.put("/{hotel_id}/autonomy")
def autonomia(hotel_id: uuid.UUID, body: AutonomiaIn, u: Usuario = Depends(usuario_atual),
              s: Session = Depends(sessao)) -> dict:
    h = hotel_ou_404(s, hotel_id)
    antes = h.autonomia.value
    h.autonomia = body.autonomia
    auditar(s, u, "alterar_autonomia", "hotel", str(h.id), {"autonomia": antes}, {"autonomia": body.autonomia.value},
            tenant_id=h.tenant_id)
    return {"autonomia": h.autonomia, "aviso": "a aplicação automática passa a valer na etapa 2"}


# ------------------------------------------------------------------ limites e datas bloqueadas
class LimitsIn(BaseModel):
    piso: Decimal = Field(gt=0)
    teto: Decimal = Field(gt=0)
    max_var_dia_pct: float = Field(15.0, gt=0, le=100)
    vigente_de: date | None = None
    vigente_ate: date | None = None

    @model_validator(mode="after")
    def _ok(self) -> "LimitsIn":
        if self.piso >= self.teto:
            raise ValueError("piso deve ser menor que o teto")
        if self.vigente_de and self.vigente_ate and self.vigente_de > self.vigente_ate:
            raise ValueError("período inválido")
        return self


@router.get("/{hotel_id}/limits")
def ver_limites(hotel_id: uuid.UUID, _: Usuario = Depends(usuario_atual), s: Session = Depends(sessao)) -> dict:
    hotel_ou_404(s, hotel_id)
    lims = s.scalars(select(HotelLimits).where(HotelLimits.hotel_id == hotel_id)).all()
    bloq = s.scalars(select(BlockedDate).where(BlockedDate.hotel_id == hotel_id).order_by(BlockedDate.data)).all()
    return {"limites": [{"id": x.id, "piso": x.piso, "teto": x.teto, "max_var_dia_pct": x.max_var_dia_pct,
                         "vigente_de": x.vigente_de, "vigente_ate": x.vigente_ate} for x in lims],
            "datas_bloqueadas": [{"data": b.data, "motivo": b.motivo} for b in bloq]}


@router.post("/{hotel_id}/limits", status_code=201)
def criar_limite(hotel_id: uuid.UUID, body: LimitsIn, u: Usuario = Depends(usuario_atual),
                 s: Session = Depends(sessao)) -> dict:
    h = hotel_ou_404(s, hotel_id)
    lim = HotelLimits(tenant_id=h.tenant_id, hotel_id=h.id, **body.model_dump())
    s.add(lim)
    s.flush()
    auditar(s, u, "criar", "hotel_limits", str(lim.id), depois=body.model_dump(mode="json"), tenant_id=h.tenant_id)
    return {"id": lim.id}


class BloqueioIn(BaseModel):
    datas: list[date]
    motivo: str | None = None


@router.put("/{hotel_id}/blocked-dates")
def bloquear(hotel_id: uuid.UUID, body: BloqueioIn, u: Usuario = Depends(usuario_atual),
             s: Session = Depends(sessao)) -> dict:
    h = hotel_ou_404(s, hotel_id)
    for d in body.datas:
        if not s.scalar(select(BlockedDate).where(BlockedDate.hotel_id == h.id, BlockedDate.data == d)):
            s.add(BlockedDate(tenant_id=h.tenant_id, hotel_id=h.id, data=d, motivo=body.motivo))
    auditar(s, u, "bloquear_datas", "hotel", str(h.id), depois=body.model_dump(mode="json"), tenant_id=h.tenant_id)
    return {"ok": True}


@router.delete("/{hotel_id}/blocked-dates/{d}")
def desbloquear(hotel_id: uuid.UUID, d: date, u: Usuario = Depends(usuario_atual), s: Session = Depends(sessao)) -> dict:
    h = hotel_ou_404(s, hotel_id)
    s.execute(delete(BlockedDate).where(BlockedDate.hotel_id == h.id, BlockedDate.data == d))
    auditar(s, u, "desbloquear_data", "hotel", str(h.id), antes={"data": d.isoformat()}, tenant_id=h.tenant_id)
    return {"ok": True}


# ------------------------------------------------------------------ compset
class MembroIn(BaseModel):
    competitor_id: uuid.UUID
    peso_manual: float = Field(1.0, ge=0, le=5)
    principal: bool = False
    ativo: bool = True


@router.get("/{hotel_id}/compset")
def ver_compset(hotel_id: uuid.UUID, _: Usuario = Depends(usuario_atual), s: Session = Depends(sessao)) -> list[dict]:
    hotel_ou_404(s, hotel_id)
    rows = s.execute(select(CompsetMember, CompetitorProperty)
                     .join(CompetitorProperty, CompetitorProperty.id == CompsetMember.competitor_id)
                     .where(CompsetMember.hotel_id == hotel_id)).all()
    return [{"competitor_id": c.id, "nome": c.nome, "peso_manual": m.peso_manual, "principal": m.principal,
             "ativo": m.ativo, "categoria": c.categoria, "nota": c.nota} for m, c in rows]


@router.put("/{hotel_id}/compset")
def definir_compset(hotel_id: uuid.UUID, body: list[MembroIn], u: Usuario = Depends(usuario_atual),
                    s: Session = Depends(sessao)) -> dict:
    h = hotel_ou_404(s, hotel_id)
    for m in body:
        c = s.get(CompetitorProperty, m.competitor_id)
        if c is None or c.city_id != h.city_id:
            raise HTTPException(422, f"concorrente {m.competitor_id} não existe nesta cidade")
    antes = ver_compset(hotel_id, _=u, s=s)
    s.execute(delete(CompsetMember).where(CompsetMember.hotel_id == h.id))
    for m in body:
        s.add(CompsetMember(tenant_id=h.tenant_id, hotel_id=h.id, **m.model_dump()))
    auditar(s, u, "definir_compset", "hotel", str(h.id), antes={"membros": [
        {k: str(v) for k, v in x.items()} for x in antes]}, depois={"membros": [m.model_dump(mode="json") for m in body]},
        tenant_id=h.tenant_id)
    return {"membros": len(body)}


# ------------------------------------------------------------------ tarifa pública do próprio hotel
class PropriedadePublicaIn(BaseModel):
    """Como o hotel aparece no Google Hotels. O token sai de POST /competitors/resolve (1 busca)."""

    property_token: str = Field(min_length=3)
    nome: str | None = None
    # características da menor tarifa pública (para levar à base do mercado); vazio = sem ajuste
    menor_tarifa_inclui_cafe: bool | None = None
    menor_tarifa_reembolsavel: bool | None = None


@router.put("/{hotel_id}/public-rate")
def vincular_tarifa_publica(hotel_id: uuid.UUID, body: PropriedadePublicaIn, u: Usuario = Depends(exigir_supervisor),
                            s: Session = Depends(sessao)) -> dict:
    """Passa a coletar a tarifa pública do próprio hotel junto com o compset (+1 busca/dia)."""
    h = hotel_ou_404(s, hotel_id)
    try:
        r = tarifa_propria.vincular(s, h, body.property_token, body.nome, body.menor_tarifa_inclui_cafe,
                                    body.menor_tarifa_reembolsavel)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    auditar(s, u, "vincular_tarifa_publica", "hotel", str(h.id), antes={"propriedade_mercado_id": r["anterior"]},
            depois=body.model_dump(mode="json") | {"propriedade_mercado_id": str(r["id"])}, tenant_id=h.tenant_id)
    return {"propriedade_mercado_id": r["id"], "ja_existia": r["ja_existia"],
            "aviso": "a tarifa pública aparece no calendário a partir da próxima coleta diária"}


@router.delete("/{hotel_id}/public-rate")
def desvincular_tarifa_publica(hotel_id: uuid.UUID, u: Usuario = Depends(exigir_supervisor),
                               s: Session = Depends(sessao)) -> dict:
    h = hotel_ou_404(s, hotel_id)
    antes = h.propriedade_mercado_id
    h.propriedade_mercado_id = None
    auditar(s, u, "desvincular_tarifa_publica", "hotel", str(h.id),
            antes={"propriedade_mercado_id": str(antes) if antes else None}, tenant_id=h.tenant_id)
    return {"ok": True}


class CanalIn(BaseModel):
    """Site do Google Hotels que vale como "minha tarifa" (ex.: Booking.com). Vazio = menor preço do Google."""

    canal: str | None = Field(None, max_length=80)


@router.put("/{hotel_id}/public-rate/channel")
def escolher_canal(hotel_id: uuid.UUID, body: CanalIn, u: Usuario = Depends(usuario_atual),
                   s: Session = Depends(sessao)) -> dict:
    h = hotel_ou_404(s, hotel_id)
    antes = h.canal_tarifa_publica
    h.canal_tarifa_publica = (body.canal or "").strip() or None
    auditar(s, u, "escolher_canal_tarifa_publica", "hotel", str(h.id), {"canal": antes},
            {"canal": h.canal_tarifa_publica}, tenant_id=h.tenant_id)
    return {"canal": h.canal_tarifa_publica}


@router.get("/{hotel_id}/public-rate/channels")
def canais(hotel_id: uuid.UUID, _: Usuario = Depends(usuario_atual), s: Session = Depends(sessao)) -> dict:
    """Sites que apareceram nas buscas de detalhe do hotel nos últimos 30 dias (para escolher)."""
    h = hotel_ou_404(s, hotel_id)
    return {"canal_selecionado": h.canal_tarifa_publica, "canais": tarifa_propria.canais_vistos(s, h, hoje_local())}


# ------------------------------------------------------------------ calendário e histórico
@router.get("/{hotel_id}/calendar")
def calendario(hotel_id: uuid.UUID, mes: str | None = None, _: Usuario = Depends(usuario_atual),
               s: Session = Depends(sessao)) -> dict:
    h = hotel_ou_404(s, hotel_id)
    hoje = hoje_local()
    ano, m = (int(x) for x in mes.split("-")) if mes else (hoje.year, hoje.month)
    return calendar_view.mes(s, h, ano, m, hoje)


@router.get("/{hotel_id}/calendar/{d}")
def calendario_dia(hotel_id: uuid.UUID, d: date, _: Usuario = Depends(usuario_atual),
                   s: Session = Depends(sessao)) -> dict:
    return calendar_view.dia(s, hotel_ou_404(s, hotel_id), d, hoje_local())


@router.get("/{hotel_id}/market/history/{d}")
def historico_data(hotel_id: uuid.UUID, d: date, _: Usuario = Depends(usuario_atual),
                   s: Session = Depends(sessao)) -> dict:
    """Evolução do compset para a data e comparação com o ano anterior (sem custo de busca)."""
    h = hotel_ou_404(s, hotel_id)
    hoje = hoje_local()
    curva = history.curva_compset(s, h, d)
    return {"stay_date": d, "curva_compset": curva,
            "ano_anterior": history.comparar_ano_anterior(s, h, d, max(0, (d - hoje).days))}


@router.get("/{hotel_id}/market/competitors")
def resumo_concorrentes(hotel_id: uuid.UUID, dias: int = 30, _: Usuario = Depends(usuario_atual),
                        s: Session = Depends(sessao)) -> list[dict]:
    h = hotel_ou_404(s, hotel_id)
    hoje = hoje_local()
    return history.resumo_concorrentes(s, h, hoje, hoje + timedelta(days=dias), hoje)


# ------------------------------------------------------------------ demanda: importação e sandbox
@router.post("/{hotel_id}/import/otb")
async def importar(hotel_id: uuid.UUID, arquivo: UploadFile = File(...), u: Usuario = Depends(usuario_atual),
                   s: Session = Depends(sessao)) -> dict:
    h = hotel_ou_404(s, hotel_id)
    bruto = await arquivo.read()
    try:
        texto = bruto.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto = bruto.decode("latin-1")
    res = importar_otb(s, h, texto, hoje_local())
    auditar(s, u, "importar_otb", "hotel", str(h.id), depois={"arquivo": arquivo.filename, "linhas": res.linhas,
                                                              "importadas": res.importadas, "erros": res.erros[:20]},
            tenant_id=h.tenant_id)
    return res.__dict__


class SandboxInitIn(BaseModel):
    dias_historico: int = Field(90, ge=0, le=400)


@router.post("/{hotel_id}/sandbox/init")
def sandbox_init(hotel_id: uuid.UUID, body: SandboxInitIn, u: Usuario = Depends(usuario_atual),
                 s: Session = Depends(sessao)) -> dict:
    h = hotel_ou_404(s, hotel_id)
    if h.demand_source != "sandbox":
        raise HTTPException(422, "hotel não usa o channel manager sandbox")
    if s.get(SandboxState, h.id):
        raise HTTPException(409, "sandbox já inicializado")
    r = sync.aquecer_sandbox(s, h, hoje_local(), body.dias_historico)
    auditar(s, u, "sandbox_init", "hotel", str(h.id), depois=r, tenant_id=h.tenant_id)
    return r


class SandboxPushIn(BaseModel):
    stay_date: date
    preco: Decimal | None = Field(None, gt=0)
    min_los: int | None = Field(None, ge=1, le=14)
    fechado: bool | None = None


@router.post("/{hotel_id}/sandbox/push")
def sandbox_push(hotel_id: uuid.UUID, body: list[SandboxPushIn], u: Usuario = Depends(exigir_supervisor),
                 s: Session = Depends(sessao)) -> dict:
    """Publica tarifas/restrições no CM sandbox (o mesmo caminho que o motor usará na etapa 2)."""
    h = hotel_ou_404(s, hotel_id)
    rt = s.scalar(select(RoomType).where(RoomType.hotel_id == h.id, RoomType.is_base.is_(True)))
    rp = s.scalar(select(RatePlan).where(RatePlan.hotel_id == h.id, RatePlan.dinamico.is_(True),
                                         RatePlan.derivado_de.is_(None)))
    res = SandboxChannel(s).push(h, [RateChange(rt.codigo, rp.codigo, b.stay_date, b.preco, b.min_los, b.fechado)
                                     for b in body])
    sync.gravar_tarifas(s, h, SandboxChannel(s), min(b.stay_date for b in body), max(b.stay_date for b in body))
    auditar(s, u, "push_tarifas", "hotel", str(h.id),
            antes={"linhas": [x.__dict__ for x in res.anteriores]}, depois={"linhas": [b.model_dump(mode="json") for b in body]},
            tenant_id=h.tenant_id)
    return {"ok": res.ok, "aplicadas": res.aplicadas, "erros": res.erros}

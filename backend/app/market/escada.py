"""Minha tarifa calculada pela escada BAR e pelo plano de carga do channel manager.

Para hotéis cujas tarifas são todas um fator fixo sobre a BAR do dia (ex.: tarifa das OTAs =
fator × BAR), o preço que o hóspede vê num canal sai de uma conta exata:

    preço no canal = (BAR do nível do dia + adulto adicional × (adultos − 1)) × fator do canal

O resultado é gravado em `hotel_rate` com `fonte = "escada"`, a mesma tabela da tarifa do
channel manager e do CSV. Por isso ele aparece como "minha tarifa" no calendário e tem
prioridade sobre a tarifa pública do Google. Não custa busca. Vale até o channel manager real
ser ligado; ao mudar o plano de carga, basta rodar a carga de novo.

Os valores da escada e do plano são dados comerciais do cliente: ficam num JSON fora do
repositório. Formato:

    {
      "hotel_id": "uuid",
      "fonte": "texto livre para o audit_log",
      "canal": "Site X",
      "fator_canal": 0.9,
      "adultos": 2, "adulto_adicional": 50,
      "inclui_cafe": false, "reembolsavel": false,       # como é a tarifa do canal
      "escada": {"topo": 500, "base": 300, "niveis": 5}, # ou {"precos": {"1": 500, ..., "5": 300}}
      "plano": [                                          # entradas posteriores prevalecem
        {"de": "2030-01-01", "ate": "2030-03-31", "nivel": 5},
        {"de": "2030-02-01", "ate": "2030-03-31", "dias": ["ter", "qua"], "nivel": 4}
      ],
      "desligar_busca_por_site": true                     # para as buscas pagas de preço por site
    }
"""

from __future__ import annotations

import json
import uuid
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import AuditLog, Hotel, HotelRate, RatePlan, RoomType

FONTE = "escada"
DIAS = {"seg": 0, "ter": 1, "qua": 2, "qui": 3, "sex": 4, "sab": 5, "sáb": 5, "dom": 6}
MAX_DIAS = 800


class PlanoInvalido(ValueError):
    pass


def _dec(v: Any, campo: str) -> Decimal:
    try:
        return Decimal(str(v))
    except Exception as e:  # noqa: BLE001
        raise PlanoInvalido(f"{campo}: número inválido ({v!r})") from e


def precos_escada(escada: dict[str, Any]) -> dict[int, Decimal]:
    """Preço da BAR em cada nível. Nível 1 é o mais caro."""
    if "precos" in escada:
        out = {int(k): _dec(v, f"escada.precos.{k}") for k, v in escada["precos"].items()}
    else:
        topo, base = _dec(escada.get("topo"), "escada.topo"), _dec(escada.get("base"), "escada.base")
        n = int(escada.get("niveis", 0))
        if n < 2 or topo <= base:
            raise PlanoInvalido("escada: informe topo > base e niveis >= 2 (ou precos por nível)")
        passo = (topo - base) / (n - 1)
        out = {i: (topo - passo * (i - 1)).quantize(Decimal("0.01"), ROUND_HALF_UP) for i in range(1, n + 1)}
    if not out or any(p <= 0 for p in out.values()):
        raise PlanoInvalido("escada: preços devem ser positivos")
    return out


def niveis_por_data(plano: list[dict[str, Any]]) -> dict[date, int]:
    out: dict[date, int] = {}
    for i, item in enumerate(plano):
        try:
            de, ate = date.fromisoformat(item["de"]), date.fromisoformat(item["ate"])
            nivel = int(item["nivel"])
        except (KeyError, TypeError, ValueError) as e:
            raise PlanoInvalido(f"plano[{i}]: use de, ate (AAAA-MM-DD) e nivel") from e
        dias = item.get("dias", "todos")
        if dias == "todos":
            semana = set(range(7))
        else:
            try:
                semana = {DIAS[str(x).lower()] for x in dias}
            except KeyError as e:
                raise PlanoInvalido(f"plano[{i}]: dias válidos: seg, ter, qua, qui, sex, sab, dom") from e
        if ate < de or (ate - de).days > MAX_DIAS:
            raise PlanoInvalido(f"plano[{i}]: período inválido")
        d = de
        while d <= ate:
            if d.weekday() in semana:
                out[d] = nivel
            d += timedelta(days=1)
    return out


def calcular(cfg: dict[str, Any]) -> dict[date, Decimal]:
    """Preço no canal para cada data do plano."""
    escada = precos_escada(cfg.get("escada") or {})
    fator = _dec(cfg.get("fator_canal", 1), "fator_canal")
    if not Decimal("0.3") <= fator <= Decimal("1.5"):
        raise PlanoInvalido("fator_canal fora do intervalo 0,3–1,5")
    adultos = int(cfg.get("adultos", 1))
    adicional = _dec(cfg.get("adulto_adicional", 0), "adulto_adicional")
    out = {}
    for d, nivel in niveis_por_data(cfg.get("plano") or []).items():
        if nivel not in escada:
            raise PlanoInvalido(f"{d}: nível {nivel} não existe na escada")
        bar = escada[nivel] + adicional * max(adultos - 1, 0)
        out[d] = (bar * fator).quantize(Decimal("0.01"), ROUND_HALF_UP)
    return out


def carregar(s: Session, cfg: dict[str, Any], *, ator: str = "system:tarifa_escada") -> dict[str, Any]:
    try:
        hotel_id = uuid.UUID(str(cfg["hotel_id"]))
    except (KeyError, ValueError) as e:
        raise PlanoInvalido("hotel_id ausente ou inválido") from e
    hotel = s.get(Hotel, hotel_id)
    if hotel is None:
        raise PlanoInvalido(f"hotel não encontrado: {hotel_id}")
    rt = s.scalar(select(RoomType).where(RoomType.hotel_id == hotel.id, RoomType.is_base.is_(True)))
    rp = s.scalar(select(RatePlan).where(RatePlan.hotel_id == hotel.id, RatePlan.dinamico.is_(True),
                                         RatePlan.derivado_de.is_(None)))
    if rt is None or rp is None:
        raise PlanoInvalido("hotel sem quarto de referência ou tarifa dinâmica")
    precos = calcular(cfg)
    if not precos:
        raise PlanoInvalido("plano vazio")
    for d, p in precos.items():
        s.execute(insert(HotelRate).values(tenant_id=hotel.tenant_id, hotel_id=hotel.id, rate_plan_id=rp.id,
                                           room_type_id=rt.id, stay_date=d, preco=p, fonte=FONTE)
                  .on_conflict_do_update(index_elements=["hotel_id", "rate_plan_id", "room_type_id", "stay_date"],
                                         set_={"preco": p, "fonte": FONTE, "lido_em": func.now()}))
    antes = {"ref_inclui_cafe": hotel.ref_inclui_cafe, "ref_reembolsavel": hotel.ref_reembolsavel,
             "canal_tarifa_publica": hotel.canal_tarifa_publica}
    # a "minha tarifa" passa a ser a do canal: a comparação com o mercado usa as condições dela
    if cfg.get("inclui_cafe") is not None:
        hotel.ref_inclui_cafe = bool(cfg["inclui_cafe"])
    if cfg.get("reembolsavel") is not None:
        hotel.ref_reembolsavel = bool(cfg["reembolsavel"])
    if cfg.get("desligar_busca_por_site"):
        hotel.canal_tarifa_publica = None
    depois = {"ref_inclui_cafe": hotel.ref_inclui_cafe, "ref_reembolsavel": hotel.ref_reembolsavel,
              "canal_tarifa_publica": hotel.canal_tarifa_publica}
    resumo = {"datas": len(precos), "de": min(precos).isoformat(), "ate": max(precos).isoformat(),
              "min": str(min(precos.values())), "max": str(max(precos.values())), "canal": cfg.get("canal"),
              "fator_canal": str(cfg.get("fator_canal")), "adultos": cfg.get("adultos", 1)}
    s.add(AuditLog(tenant_id=hotel.tenant_id, ator=ator, acao="carregar_tarifa_escada", entidade="hotel",
                   entidade_id=str(hotel.id), antes=antes, depois={**depois, **resumo, "fonte": cfg.get("fonte")}))
    s.flush()
    return {"hotel": hotel.nome, **resumo, "hotel_config": depois}


def carregar_arquivo(s: Session, caminho: str | Path) -> dict[str, Any]:
    return carregar(s, json.loads(Path(caminho).read_text(encoding="utf-8")))

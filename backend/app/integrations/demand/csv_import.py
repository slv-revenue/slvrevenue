"""Importação de on-the-books por planilha (exportação do PMS), para hotéis sem integração.

Colunas (CSV com cabeçalho; separador `,` ou `;`; decimais com `.` ou `,`):
  data_estadia, quartos_vendidos, receita, quartos_disponiveis      (obrigatórias)
  data_foto (padrão: hoje), cancelados, no_show, tarifa              (opcionais)
`tarifa` = tarifa vigente do quarto/tarifa de referência naquela data.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import DailyOTB, Hotel, HotelRate, RatePlan, RoomType

OBRIGATORIAS = ("data_estadia", "quartos_vendidos", "receita", "quartos_disponiveis")


@dataclass
class ResultadoImport:
    linhas: int = 0
    importadas: int = 0
    erros: list[str] = field(default_factory=list)


def _dec(v: str) -> Decimal:
    v = v.strip().replace("R$", "").replace(" ", "")
    if "," in v and v.rfind(",") > v.rfind("."):
        v = v.replace(".", "").replace(",", ".")
    return Decimal(v)


def _data(v: str) -> date:
    v = v.strip()
    if "/" in v:
        d, m, a = v.split("/")
        return date(int(a), int(m), int(d))
    return date.fromisoformat(v)


def importar_otb(s: Session, hotel: Hotel, conteudo: str, hoje: date) -> ResultadoImport:
    amostra = conteudo[:2000]
    sep = ";" if amostra.count(";") > amostra.count(",") else ","
    reader = csv.DictReader(io.StringIO(conteudo), delimiter=sep)
    cols = {c.strip().lower() for c in (reader.fieldnames or [])}
    faltando = [c for c in OBRIGATORIAS if c not in cols]
    res = ResultadoImport()
    if faltando:
        res.erros.append(f"colunas obrigatórias ausentes: {', '.join(faltando)}")
        return res
    rt = s.scalar(select(RoomType).where(RoomType.hotel_id == hotel.id, RoomType.is_base.is_(True)))
    rp = s.scalar(select(RatePlan).where(RatePlan.hotel_id == hotel.id, RatePlan.dinamico.is_(True),
                                         RatePlan.derivado_de.is_(None)))
    for i, row in enumerate(reader, start=2):
        res.linhas += 1
        row = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
        try:
            stay = _data(row["data_estadia"])
            foto = _data(row["data_foto"]) if row.get("data_foto") else hoje
            vals = dict(
                tenant_id=hotel.tenant_id, hotel_id=hotel.id, stay_date=stay, snapshot_date=foto,
                quartos_vendidos=int(_dec(row["quartos_vendidos"])), receita=_dec(row["receita"]),
                quartos_disponiveis=int(_dec(row["quartos_disponiveis"])),
                cancelados=int(_dec(row["cancelados"])) if row.get("cancelados") else 0,
                no_show=int(_dec(row["no_show"])) if row.get("no_show") else 0, fonte="csv")
        except (KeyError, ValueError, InvalidOperation) as e:
            res.erros.append(f"linha {i}: {e!r}")
            continue
        s.execute(insert(DailyOTB).values(**vals).on_conflict_do_update(
            index_elements=["hotel_id", "stay_date", "snapshot_date"],
            set_={k: vals[k] for k in ("quartos_vendidos", "receita", "quartos_disponiveis", "cancelados", "no_show", "fonte")}))
        if row.get("tarifa") and rt and rp:
            try:
                preco = _dec(row["tarifa"])
            except InvalidOperation:
                res.erros.append(f"linha {i}: tarifa inválida")
            else:
                s.execute(insert(HotelRate).values(tenant_id=hotel.tenant_id, hotel_id=hotel.id, rate_plan_id=rp.id,
                                                   room_type_id=rt.id, stay_date=stay, preco=preco, fonte="csv")
                          .on_conflict_do_update(index_elements=["hotel_id", "rate_plan_id", "room_type_id", "stay_date"],
                                                 set_={"preco": preco, "fonte": "csv", "lido_em": func.now()}))
        res.importadas += 1
    s.flush()
    return res

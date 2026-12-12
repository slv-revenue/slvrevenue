"""Channel manager SANDBOX: um channel manager simulado dentro do sistema.

Ele implementa os mesmos contratos de um CM real (DemandSource + DistributionTarget):
- recebe tarifas e restrições (push), como faria um CM;
- gera reservas e cancelamentos que REAGEM ao preço publicado (elasticidade),
  com o padrão de Brasília (terça a quinta forte, fim de semana e feriados fracos);
- permite simular o passado ("aquecimento" de 90 dias) para já haver histórico de pickup.

Serve para testar a rotina inteira, inclusive a autonomia total, antes de existir
integração real. Ao escolher o CM, troca-se `hotel.demand_source` e nada mais.
"""

from __future__ import annotations

import math
import random
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.integrations.demand.base import (
    OTBDay,
    PushResult,
    RateChange,
    RateLine,
    ReservationChange,
    TargetCapabilities,
)
from app.integrations.events.holidays import feriados_df
from app.models import Hotel, RatePlan, ReservationEvent, RoomType, SandboxRate, SandboxState

DOW = {0: 0.85, 1: 1.0, 2: 1.0, 3: 0.8, 4: 0.5, 5: 0.45, 6: 0.55}
HORIZONTE = 120
OCUP_BASE = 0.82  # ocupação final esperada numa terça "normal" ao preço justo
LEAD_MEDIO = 12.0  # dias (perfil corporativo)
ELASTICIDADE = 1.3
P_CANCEL_DIA = 0.004


def _fator_data(d: date) -> float:
    f = DOW[d.weekday()]
    especiais = {x.data: x for x in feriados_df(d.year)}
    if d in especiais:
        f *= 1 + especiais[d].impacto_ocup_pct / 100
    return f


def preco_justo(base: Decimal, d: date) -> Decimal:
    return (base * Decimal(str(0.7 + 0.45 * DOW[d.weekday()]))).quantize(Decimal("1"))


class SandboxChannel:
    """DemandSource + DistributionTarget simulados."""

    def __init__(self, s: Session, preco_base: Decimal = Decimal("420")):
        self.s = s
        self.preco_base = preco_base

    # ------------------------------------------------------------------ setup
    def _ref(self, hotel: Hotel) -> tuple[RoomType, RatePlan]:
        rt = self.s.scalar(select(RoomType).where(RoomType.hotel_id == hotel.id, RoomType.is_base.is_(True)))
        rp = self.s.scalar(select(RatePlan).where(RatePlan.hotel_id == hotel.id, RatePlan.dinamico.is_(True),
                                                  RatePlan.derivado_de.is_(None)))
        if rt is None or rp is None:
            raise ValueError("hotel precisa de um tipo de quarto base e de um rate plan dinâmico sem derivação")
        return rt, rp

    def inicializar(self, hotel: Hotel, hoje: date, dias_historico: int = 90, seed: int = 42) -> SandboxState:
        st = self.s.get(SandboxState, hotel.id)
        inicio = hoje - timedelta(days=dias_historico)
        if st is None:
            st = SandboxState(tenant_id=hotel.tenant_id, hotel_id=hotel.id, hoje_simulado=inicio, seed=seed)
            self.s.add(st)
            self.s.flush()
        rt, rp = self._ref(hotel)
        fim = hoje + timedelta(days=365)
        d = inicio
        rows = []
        while d <= fim:
            rows.append({"tenant_id": hotel.tenant_id, "hotel_id": hotel.id, "room_type_codigo": rt.codigo,
                         "rate_plan_codigo": rp.codigo, "stay_date": d, "preco": preco_justo(self.preco_base, d)})
            d += timedelta(days=1)
        self.s.execute(insert(SandboxRate).values(rows).on_conflict_do_nothing())
        self.s.flush()
        return st

    # ------------------------------------------------------------------ simulação
    def avancar_ate(self, hotel: Hotel, alvo: date, on_day=None) -> int:  # noqa: ANN001
        """Simula dia a dia até `alvo`. `on_day(d)` é chamado ao fim de cada dia simulado."""
        st = self.s.get(SandboxState, hotel.id)
        if st is None:
            raise ValueError("sandbox não inicializado")
        rt, rp = self._ref(hotel)
        n = 0
        while st.hoje_simulado < alvo:
            st.hoje_simulado += timedelta(days=1)
            self._simular_dia(hotel, st, rt, rp, st.hoje_simulado)
            self.s.flush()
            if on_day:
                on_day(st.hoje_simulado)
            n += 1
        return n

    def _ativas(self, hotel: Hotel, ate_ts: datetime | None = None) -> dict[str, ReservationEvent]:
        q = select(ReservationEvent).where(ReservationEvent.hotel_id == hotel.id)
        if ate_ts is not None:
            q = q.where(ReservationEvent.ts <= ate_ts)
        ativas: dict[str, ReservationEvent] = {}
        for ev in self.s.scalars(q.order_by(ReservationEvent.ts, ReservationEvent.id)):
            if ev.tipo == "cancel":
                ativas.pop(ev.reserva_ext_id, None)
            else:
                ativas[ev.reserva_ext_id] = ev
        return ativas

    def _simular_dia(self, hotel: Hotel, st: SandboxState, rt: RoomType, rp: RatePlan, hoje: date) -> None:
        rng = random.Random(f"{st.seed}-{hotel.id}-{hoje.isoformat()}")
        ts = datetime.combine(hoje, time(12), tzinfo=timezone.utc)
        ativas = self._ativas(hotel)
        ocup: dict[date, int] = defaultdict(int)
        for ev in ativas.values():
            d = ev.chegada
            while d < ev.saida:
                ocup[d] += ev.quartos
                d += timedelta(days=1)

        # cancelamentos
        for ev in list(ativas.values()):
            if ev.chegada > hoje and rng.random() < P_CANCEL_DIA:
                self.s.add(ReservationEvent(tenant_id=hotel.tenant_id, hotel_id=hotel.id, reserva_ext_id=ev.reserva_ext_id,
                                            tipo="cancel", ts=ts, chegada=ev.chegada, saida=ev.saida, quartos=ev.quartos,
                                            valor_total=ev.valor_total, canal=ev.canal, segmento=ev.segmento,
                                            room_type_codigo=ev.room_type_codigo, rate_plan_codigo=ev.rate_plan_codigo))
                d = ev.chegada
                while d < ev.saida:
                    ocup[d] -= ev.quartos
                    d += timedelta(days=1)

        tarifas = {r.stay_date: r for r in self.s.scalars(select(SandboxRate).where(
            SandboxRate.hotel_id == hotel.id, SandboxRate.room_type_codigo == rt.codigo,
            SandboxRate.rate_plan_codigo == rp.codigo, SandboxRate.stay_date >= hoje,
            SandboxRate.stay_date <= hoje + timedelta(days=HORIZONTE)))}
        q = LEAD_MEDIO / (LEAD_MEDIO + 1)
        for lead in range(HORIZONTE + 1):
            d = hoje + timedelta(days=lead)
            tr = tarifas.get(d)
            if tr is None or tr.fechado:
                continue
            demanda_final = rt.quartos * OCUP_BASE * _fator_data(d)
            densidade = (1 - q) * q**lead
            efeito_preco = (float(tr.preco) / float(preco_justo(self.preco_base, d))) ** (-ELASTICIDADE)
            lam = demanda_final * densidade * efeito_preco
            for _ in range(_poisson(rng, lam)):
                los = rng.choices((1, 2, 3), weights=(0.55, 0.3, 0.15))[0]
                if los < tr.min_los:
                    if rng.random() > 0.4:  # boa parte desiste com estadia mínima
                        continue
                    los = tr.min_los
                noites = [d + timedelta(days=i) for i in range(los)]
                if any(ocup[n] >= rt.quartos for n in noites):
                    continue
                st.seq += 1
                valor = sum((tarifas[n].preco if n in tarifas else tr.preco) for n in noites)
                canal = rng.choices(("direto", "Booking.com", "Expedia", "corporativo"), weights=(0.3, 0.35, 0.15, 0.2))[0]
                self.s.add(ReservationEvent(
                    tenant_id=hotel.tenant_id, hotel_id=hotel.id, reserva_ext_id=f"SBX-{st.seq:07d}", tipo="create",
                    ts=ts, chegada=d, saida=d + timedelta(days=los), quartos=1, valor_total=valor, canal=canal,
                    segmento="corporativo" if d.weekday() < 4 else "lazer",
                    room_type_codigo=rt.codigo, rate_plan_codigo=rp.codigo))
                for n in noites:
                    ocup[n] += 1

    # ------------------------------------------------------------------ DemandSource
    def on_the_books(self, hotel: Hotel, inicio: date, fim: date, as_of: date | None = None) -> list[OTBDay]:
        ate_ts = datetime.combine(as_of, time(23, 59), tzinfo=timezone.utc) if as_of else None
        ativas = self._ativas(hotel, ate_ts)
        q = select(ReservationEvent).where(ReservationEvent.hotel_id == hotel.id, ReservationEvent.tipo == "cancel")
        if ate_ts is not None:
            q = q.where(ReservationEvent.ts <= ate_ts)
        cancel = defaultdict(int)
        for ev in self.s.scalars(q):
            d = ev.chegada
            while d < ev.saida:
                cancel[d] += ev.quartos
                d += timedelta(days=1)
        vend: dict[date, int] = defaultdict(int)
        rec: dict[date, Decimal] = defaultdict(Decimal)
        for ev in ativas.values():
            noites = (ev.saida - ev.chegada).days
            d = ev.chegada
            while d < ev.saida:
                vend[d] += ev.quartos
                rec[d] += Decimal(ev.valor_total) / noites
                d += timedelta(days=1)
        rt, _ = self._ref(hotel)
        out = []
        d = inicio
        while d <= fim:
            out.append(OTBDay(d, vend[d], rec[d].quantize(Decimal("0.01")), rt.quartos, cancel[d]))
            d += timedelta(days=1)
        return out

    def current_rates(self, hotel: Hotel, inicio: date, fim: date) -> list[RateLine]:
        rows = self.s.scalars(select(SandboxRate).where(SandboxRate.hotel_id == hotel.id,
                                                        SandboxRate.stay_date.between(inicio, fim)))
        return [RateLine(r.room_type_codigo, r.rate_plan_codigo, r.stay_date, r.preco, r.min_los, r.fechado) for r in rows]

    def reservations_changed_since(self, hotel: Hotel, ts: datetime) -> list[ReservationChange]:
        rows = self.s.scalars(select(ReservationEvent).where(ReservationEvent.hotel_id == hotel.id,
                                                             ReservationEvent.ts > ts).order_by(ReservationEvent.ts))
        return [ReservationChange(r.reserva_ext_id, r.tipo, r.ts, r.chegada, r.saida, r.quartos, r.valor_total,
                                  r.canal, r.segmento, r.room_type_codigo, r.rate_plan_codigo) for r in rows]

    # ------------------------------------------------------------------ DistributionTarget
    def capabilities(self) -> TargetCapabilities:
        return TargetCapabilities(precos=True, min_los=True, fechar_tarifa=True, cta_ctd=False)

    def push(self, hotel: Hotel, changes: list[RateChange]) -> PushResult:
        anteriores, erros, n = [], [], 0
        for ch in changes:
            r = self.s.get(SandboxRate, (hotel.id, ch.room_type_codigo, ch.rate_plan_codigo, ch.stay_date))
            if r is None:
                if ch.preco is None:
                    erros.append(f"{ch.stay_date}: sem tarifa existente e sem preço")
                    continue
                r = SandboxRate(tenant_id=hotel.tenant_id, hotel_id=hotel.id, room_type_codigo=ch.room_type_codigo,
                                rate_plan_codigo=ch.rate_plan_codigo, stay_date=ch.stay_date, preco=ch.preco)
                self.s.add(r)
            else:
                anteriores.append(RateLine(r.room_type_codigo, r.rate_plan_codigo, r.stay_date, r.preco, r.min_los, r.fechado))
            if ch.preco is not None:
                if ch.preco <= 0:
                    erros.append(f"{ch.stay_date}: preço inválido")
                    continue
                r.preco = ch.preco
            if ch.min_los is not None:
                r.min_los = ch.min_los
            if ch.fechado is not None:
                r.fechado = ch.fechado
            n += 1
        self.s.flush()
        return PushResult(ok=not erros, aplicadas=n, erros=erros, anteriores=anteriores)


def _poisson(rng: random.Random, lam: float) -> int:
    if lam <= 0:
        return 0
    if lam > 30:
        return max(0, int(round(rng.gauss(lam, math.sqrt(lam)))))
    lim, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= lim:
            return k
        k += 1

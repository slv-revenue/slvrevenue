"""Feriados nacionais, do DF e pontos facultativos federais.

Em Brasília, feriados e pontos facultativos federais ESVAZIAM a demanda
corporativa, ao contrário de praças de lazer. Por isso cada item vem com uma
categoria e um impacto padrão negativo, que o questionário do especialista
substitui (esp.cal.feriado_efeito / esp.cal.ponto_facultativo).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta


@dataclass(frozen=True)
class DataEspecial:
    data: date
    nome: str
    categoria: str  # feriado | ponto_facultativo | emenda
    impacto_ocup_pct: float


def pascoa(ano: int) -> date:
    """Algoritmo de Meeus/Jones/Butcher (calendário gregoriano)."""
    a = ano % 19
    b, c = divmod(ano, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7  # noqa: E741
    m = (a + 11 * h + 22 * l) // 451
    mes = (h + l - 7 * m + 114) // 31
    dia = ((h + l - 7 * m + 114) % 31) + 1
    return date(ano, mes, dia)


# Impactos padrão (substituídos pelas respostas do especialista)
IMPACTO_FERIADO = -35.0
IMPACTO_PONTO_FACULTATIVO = -25.0
IMPACTO_EMENDA = -25.0


def feriados_df(ano: int) -> list[DataEspecial]:
    p = pascoa(ano)
    fixos = [
        (date(ano, 1, 1), "Confraternização Universal"),
        (date(ano, 4, 21), "Tiradentes / Aniversário de Brasília"),
        (date(ano, 5, 1), "Dia do Trabalho"),
        (date(ano, 9, 7), "Independência do Brasil"),
        (date(ano, 10, 12), "Nossa Senhora Aparecida"),
        (date(ano, 11, 2), "Finados"),
        (date(ano, 11, 15), "Proclamação da República"),
        (date(ano, 11, 20), "Dia Nacional de Zumbi e da Consciência Negra"),
        (date(ano, 11, 30), "Dia do Evangélico (DF)"),
        (date(ano, 12, 25), "Natal"),
        (p - timedelta(days=2), "Sexta-feira Santa"),
    ]
    out = [DataEspecial(d, n, "feriado", IMPACTO_FERIADO) for d, n in fixos]
    facultativos = [
        (p - timedelta(days=48), "Carnaval (segunda)"),
        (p - timedelta(days=47), "Carnaval (terça)"),
        (p - timedelta(days=46), "Quarta-feira de Cinzas (até 14h)"),
        (p + timedelta(days=60), "Corpus Christi"),
        (date(ano, 10, 28), "Dia do Servidor Público"),
        (date(ano, 12, 24), "Véspera de Natal (após 14h)"),
        (date(ano, 12, 31), "Véspera de Ano Novo (após 14h)"),
    ]
    out += [DataEspecial(d, n, "ponto_facultativo", IMPACTO_PONTO_FACULTATIVO) for d, n in facultativos]

    # Emendas: feriado na terça → segunda; feriado na quinta → sexta
    datas = {x.data for x in out}
    for x in list(out):
        if x.categoria != "feriado":
            continue
        ponte = None
        if x.data.weekday() == 1:
            ponte = x.data - timedelta(days=1)
        elif x.data.weekday() == 3:
            ponte = x.data + timedelta(days=1)
        if ponte and ponte not in datas:
            out.append(DataEspecial(ponte, f"Emenda de {x.nome}", "emenda", IMPACTO_EMENDA))
            datas.add(ponte)
    return sorted(out, key=lambda x: x.data)

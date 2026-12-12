"""Gera docs/questionario.md a partir de questionnaire.py.

Uso: python -m app.knowledge.render_questionnaire > ../docs/questionario.md
"""

from itertools import groupby

from app.knowledge.questionnaire import PERGUNTAS

TITULOS = {
    "especialista": "Parte 1 — Especialista (regras de mercado de Brasília)",
    "dono": "Parte 2 — Dono do hotel (perfil, concorrentes e limites)",
}

INTRO = """# Questionário de calibração do Agente de RM

As respostas viram parâmetros e regras do agente e ficam gravadas com histórico de versões.
A **Parte 1** é respondida por você uma vez por mercado (Brasília). A **Parte 2** é respondida
por cada hotel na implantação.

Cada pergunta tem um código (ex.: `esp.semana.indice_dia`). Envie as respostas pela API
(`PUT /knowledge/answers`) ou preencha este documento e eu converto. "Uso" indica onde a
resposta entra no sistema.
"""


def render() -> str:
    out = [INTRO]
    for parte, perguntas in groupby(PERGUNTAS, key=lambda p: p.parte):
        out.append(f"\n## {TITULOS[parte]}\n")
        for secao, itens in groupby(perguntas, key=lambda p: p.secao):
            out.append(f"\n### {secao}\n")
            for p in itens:
                out.append(f"**`{p.id}`** — {p.pergunta}\n")
                detalhes = [f"*Tipo:* {p.tipo}"]
                if p.colunas:
                    detalhes.append(f"*Colunas:* {', '.join(p.colunas)}")
                if p.opcoes:
                    detalhes.append(f"*Opções:* {' / '.join(p.opcoes)}")
                detalhes.append(f"*Uso:* {p.uso}")
                out.append("- " + " · ".join(detalhes))
                if p.exemplo:
                    out.append(f"- *Exemplo:* {p.exemplo}")
                out.append("- *Resposta:* \n")
    return "\n".join(out)


if __name__ == "__main__":
    print(render())

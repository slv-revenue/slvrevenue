"""Questionário de calibração do agente.

Fonte única das perguntas: daqui sai o documento (docs/questionario.md, via
`python -m app.knowledge.render_questionnaire`) e o formato das respostas.

As respostas são gravadas em `knowledge_answer` com escopo:
  - parte "especialista" → escopo de mercado (cidade), escritas por você/sua equipe;
  - parte "dono"         → escopo de hotel, escritas pelo dono (ou por você na implantação).

Cada pergunta indica `uso`: onde a resposta entra no sistema (parâmetro, regra,
relatório ou contexto do agente). Respostas antigas nunca são apagadas: cada
envio cria uma nova versão, para que o agente saiba o que valia em cada data.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

Tipo = Literal["texto", "numero", "percentual", "moeda", "sim_nao", "escolha", "multipla", "tabela", "lista"]
Parte = Literal["especialista", "dono"]


@dataclass(frozen=True)
class Pergunta:
    id: str
    parte: Parte
    secao: str
    pergunta: str
    tipo: Tipo
    uso: str
    opcoes: tuple[str, ...] = ()
    colunas: tuple[str, ...] = ()  # para tipo "tabela"
    exemplo: str = ""
    obrigatoria: bool = True
    ajuda: str = field(default="")


P = Pergunta

PERGUNTAS: tuple[Pergunta, ...] = (
    # ------------------------------------------------------------------ ESPECIALISTA
    # A. Ritmo semanal de Brasília
    P("esp.semana.indice_dia", "especialista", "A. Ritmo semanal",
      "Para um hotel corporativo típico de Brasília, qual é o índice de demanda de cada dia da semana (noite de chegada), com terça = 100?",
      "tabela", "Matriz dia-da-semana do preço-base (etapa 2) e baseline de pickup.",
      colunas=("dia", "indice_semana_legislativa", "indice_semana_sem_sessao"),
      exemplo="dom 55/45 · seg 85/60 · ter 100/70 · qua 100/70 · qui 80/55 · sex 50/45 · sáb 45/40"),
    P("esp.semana.legislativa_fonte", "especialista", "A. Ritmo semanal",
      "Como você identifica hoje se uma semana é 'de sessão' ou 'esvaziada' no Congresso? Com quantos dias de antecedência isso fica claro?",
      "texto", "Fonte de eventos 'calendário legislativo' e antecedência do sinal."),
    P("esp.semana.fds_estrategia", "especialista", "A. Ritmo semanal",
      "No fim de semana, a estratégia padrão é: (a) baixar para ocupar com lazer/eventos, (b) manter e aceitar ocupação baixa, (c) depende do hotel? Até quanto abaixo da tarifa de dia útil você aceita ir?",
      "texto", "Regra 'fim de semana' e piso relativo sugerido."),

    # B. Calendário especial
    P("esp.cal.feriado_efeito", "especialista", "B. Feriados, emendas e recessos",
      "Qual é o efeito típico em ocupação de um feriado nacional em Brasília, e da emenda (ponte) quando o feriado cai na terça ou na quinta?",
      "tabela", "Impacto padrão dos eventos de feriado (negativo em Brasília).",
      colunas=("situacao", "efeito_ocupacao_pct", "efeito_adr_pct", "observacao"),
      exemplo="feriado nacional: -35% ocup. · emenda: -25% · véspera: -10%"),
    P("esp.cal.ponto_facultativo", "especialista", "B. Feriados, emendas e recessos",
      "Pontos facultativos federais (Carnaval, Quarta de Cinzas, Corpus Christi, Dia do Servidor, 24 e 31/12) afetam a demanda como um feriado? Em quanto?",
      "tabela", "Impacto padrão dos pontos facultativos.",
      colunas=("data", "efeito_ocupacao_pct")),
    P("esp.cal.recesso", "especialista", "B. Feriados, emendas e recessos",
      "Nos recessos parlamentares (meados de julho e de 22/12 a 01/02), quanto cai a demanda e o que você faz com preço e restrições?",
      "texto", "Evento 'recesso' com impacto e regra de estratégia."),
    P("esp.cal.datas_fortes", "especialista", "B. Feriados, emendas e recessos",
      "Quais datas ou períodos recorrentes são FORTES em Brasília (ex.: posse presidencial, Marcha dos Prefeitos, grandes feiras anuais)? Informe o mês, o impacto e a antecedência típica.",
      "tabela", "Cadastro inicial de eventos recorrentes.",
      colunas=("evento", "mes_ou_data", "impacto_adr_pct", "antecedencia_dias", "min_los")),

    # C. Eventos
    P("esp.evt.porte", "especialista", "C. Eventos",
      "Como você classifica o porte de um evento (pequeno, médio, grande, muito grande) e qual é o impacto típico em ADR de cada porte, para hotéis a até 5 km do local?",
      "tabela", "Tabela de impacto por porte (peso de eventos no motor).",
      colunas=("porte", "criterio", "impacto_adr_pct", "impacto_ocup_pct")),
    P("esp.evt.antecedencia", "especialista", "C. Eventos",
      "Com quanta antecedência o público de cada tipo de evento costuma reservar?",
      "tabela", "Janela em que a regra de evento começa a agir.",
      colunas=("tipo", "antecedencia_dias"),
      exemplo="congresso médico 60 · show 21 · jogo 10 · evento político 7"),
    P("esp.evt.local_raio", "especialista", "C. Eventos",
      "A que distância do local um evento ainda impacta o hotel (ex.: Centro de Convenções, Mané Garrincha, Esplanada)?",
      "tabela", "Raio de impacto por local.", colunas=("local", "raio_km")),

    # D. Compset e concorrência
    P("esp.comp.seguir", "especialista", "D. Concorrência",
      "Em que situações você NÃO segue um concorrente que baixou o preço? (ex.: só um concorrente baixou, data a mais de 60 dias, meu pickup está forte)",
      "lista", "Regras 'não seguir concorrente'."),
    P("esp.comp.reacao", "especialista", "D. Concorrência",
      "Quando você decide seguir o mercado, quanto do movimento do compset você repassa (ex.: 50% da variação) e com que atraso (ex.: espera 2 coletas)?",
      "texto", "Fator de repasse e histerese do preço-base."),
    P("esp.comp.esgotado", "especialista", "D. Concorrência",
      "Quando um ou mais concorrentes esgotam numa data, quanto você sobe? A regra muda se for o concorrente principal?",
      "texto", "Regra 'compressão de mercado'."),
    P("esp.comp.normalizacao", "especialista", "D. Concorrência",
      "Valores padrão para normalizar tarifas em Brasília: quanto vale o café da manhã por quarto (R$) e qual é a diferença típica entre tarifa não reembolsável e flexível (%)?",
      "tabela", "Fatores de normalização do compset (etapa 1).",
      colunas=("item", "valor"), exemplo="café R$ 40/quarto · não reembolsável -12%"),

    # E. Pickup
    P("esp.pick.forte_fraco", "especialista", "E. Pickup",
      "O que é pickup 'acima do normal' e 'abaixo do normal'? Informe o desvio (%) e a janela de observação.",
      "tabela", "Limiares do sinal de pickup.",
      colunas=("faixa_antecedencia", "janela_dias", "acima_pct", "abaixo_pct"),
      exemplo="0–14 dias: 3 dias, +30%/-30% · 15–60: 7 dias, +25%/-25%"),
    P("esp.pick.reacao", "especialista", "E. Pickup",
      "Qual é a sua reação padrão (em % de preço) a pickup forte e a pickup fraco em cada faixa de antecedência?",
      "tabela", "Ajustes das regras de pickup.",
      colunas=("faixa_antecedencia", "pickup_forte_ajuste_pct", "pickup_fraco_ajuste_pct")),

    # F. Restrições e canais
    P("esp.restr.minlos", "especialista", "F. Restrições e canais",
      "Quando você aplica estadia mínima em Brasília (eventos de vários dias, ponte de feriado)? Com qual valor e até quantos dias antes da data você a remove?",
      "texto", "Regra de MinLOS e liberação."),
    P("esp.restr.promo", "especialista", "F. Restrições e canais",
      "Quando fechar tarifas promocionais e não reembolsáveis? (ex.: ocupação acima de 75% ou evento grande)",
      "texto", "Regra de fechamento de tarifas."),
    P("esp.restr.canal_direto", "especialista", "F. Restrições e canais",
      "Com demanda alta, como priorizar a venda direta (fechar OTAs, paridade, desconto no site)? Há algum limite contratual com as OTAs que precisamos respeitar?",
      "texto", "Regra de mix de canais."),
    P("esp.restr.overbooking", "especialista", "F. Restrições e canais",
      "Você usa overbooking? Até quantos quartos ou que % do no-show histórico, e em que tipo de data nunca?",
      "texto", "Limite de overbooking (sempre com confirmação)."),

    # G. Governança
    P("esp.gov.critico", "especialista", "G. Governança",
      "O que deve SEMPRE exigir a sua aprovação, mesmo no modo autônomo? (ex.: variação acima de 15%, mudança nas próximas 48h, fechar canal)",
      "lista", "Lista de ações críticas."),
    P("esp.gov.alerta_supervisor", "especialista", "G. Governança",
      "Quais situações devem gerar alerta para você (não para o dono)?",
      "lista", "Alertas do painel de supervisão."),

    # ------------------------------------------------------------------ DONO
    # H. Perfil
    P("dono.perfil.segmentos", "dono", "H. Perfil do hotel",
      "Qual é o mix aproximado de hóspedes, em %?",
      "tabela", "Peso dos sinais corporativos vs. lazer; contexto do agente.",
      colunas=("segmento", "percentual"),
      exemplo="corporativo/empresas 45 · governo/servidores 20 · eventos 15 · lazer 15 · grupos 5"),
    P("dono.perfil.tarifas_fixas", "dono", "H. Perfil do hotel",
      "Há tarifas negociadas ou de governo (diária com teto) que o agente NÃO pode mexer? Quais e qual é o valor?",
      "tabela", "Rate plans excluídos da precificação dinâmica.",
      colunas=("tarifa", "valor", "observacao")),
    P("dono.perfil.canais", "dono", "H. Perfil do hotel",
      "Qual é a participação de cada canal nas reservas (%), e qual é a comissão de cada um?",
      "tabela", "Custo de canal na decisão de mix e no ROI.",
      colunas=("canal", "participacao_pct", "comissao_pct")),
    P("dono.perfil.sistemas", "dono", "H. Perfil do hotel",
      "Qual PMS e qual channel manager o hotel usa hoje? Quem tem acesso a eles?",
      "texto", "Escolha da integração (etapa 3)."),
    P("dono.perfil.tarifa_padrao", "dono", "H. Perfil do hotel",
      "A tarifa principal vendida inclui café da manhã? É reembolsável? Qual é o quarto de referência (o mais vendido)?",
      "texto", "Base de comparação com o compset (normalização)."),

    # I. Concorrentes
    P("dono.comp.lista", "dono", "I. Concorrentes",
      "Quem você considera concorrente direto? Para cada um, ele é mais forte, igual ou mais fraco que o seu hotel?",
      "tabela", "Compset e pesos iniciais.",
      colunas=("hotel", "comparacao", "observacao")),
    P("dono.comp.posicionamento", "dono", "I. Concorrentes",
      "Onde você quer estar em preço em relação a esses concorrentes: abaixo, alinhado ou acima? Isso muda em dia útil e em fim de semana?",
      "tabela", "Posicionamento-alvo do preço-base.",
      colunas=("periodo", "posicionamento_pct"), exemplo="dia útil +5% · fim de semana -10%"),

    # J. Limites
    P("dono.lim.piso_teto", "dono", "J. Limites",
      "Qual é o menor e o maior preço que você aceita para o quarto de referência? Há valores diferentes por temporada?",
      "tabela", "Piso e teto (limites do dono).",
      colunas=("periodo", "piso", "teto")),
    P("dono.lim.variacao", "dono", "J. Limites",
      "Quanto o preço de uma data pode mudar em um único dia, no máximo (%)?",
      "percentual", "Variação máxima por dia.", exemplo="15%"),
    P("dono.lim.datas_bloqueadas", "dono", "J. Limites",
      "Há datas em que o agente não deve mexer de jeito nenhum (grupos fechados, contratos)?",
      "lista", "Datas bloqueadas."),
    P("dono.lim.autonomia", "dono", "J. Limites",
      "Como você quer começar: o agente só sugere, aplica com a sua aprovação em um clique, ou aplica sozinho dentro dos limites?",
      "escolha", "Nível de autonomia.", opcoes=("só sugere", "aprovação em um clique", "aplica sozinho")),

    # K. Histórico e metas
    P("dono.hist.ano_anterior", "dono", "K. Histórico e metas",
      "Você consegue exportar do PMS a ocupação e a receita diária dos últimos 24 meses? (é a base do ano anterior e da elasticidade)",
      "sim_nao", "Importação de histórico (KPIs ano anterior)."),
    P("dono.hist.datas_marcantes", "dono", "K. Histórico e metas",
      "Quais datas dos últimos 2 anos foram muito boas ou muito ruins, e por quê?",
      "tabela", "Calibração de eventos e contexto do agente.",
      colunas=("data", "resultado", "motivo")),
    P("dono.meta.objetivo", "dono", "K. Histórico e metas",
      "O que é sucesso para você nos próximos 6 meses: mais ocupação, diária maior, mais receita total ou menos dependência de OTA?",
      "multipla", "Função-objetivo e foco do relatório.",
      opcoes=("ocupação", "diária média", "receita total (RevPAR)", "venda direta")),
)

PERGUNTAS_POR_ID = {p.id: p for p in PERGUNTAS}

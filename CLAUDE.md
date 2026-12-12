# CLAUDE.md — Agente de RM (Inteligência de Preço)

Contexto para quem continuar este projeto, pessoa ou Claude Code. Leia junto com
`README.md` (como rodar), `docs/proposta.md` (arquitetura, custos, plano) e
`docs/questionario.md` (regras que alimentam o motor).

## O produto

HUB de Revenue Management hoteleiro. O dono do hotel contrata um **agente de RM** que
faz o trabalho de um profissional (sem encargos de funcionário), supervisionado por um
especialista com mais de 10 anos de RM (o idealizador do projeto). O primeiro módulo é
o **Agente de Inteligência de Preço**: monitora o mercado, decide preços e restrições,
aplica dentro dos limites aprovados pelo dono, explica cada decisão e mede o resultado.

## Decisões já tomadas (não reabrir sem motivo)

- **Mercado inicial: Brasília.** Demanda corporativa e governamental: terça a quinta fortes,
  fim de semana fraco. **Feriados, emendas e pontos facultativos esvaziam a cidade**, então o
  impacto padrão é negativo. Recessos do Congresso (julho e 22/12–01/02) derrubam a demanda.
  Regras de praças de lazer ("véspera de feriado sobe preço") não valem aqui.
- **Piloto: 1 a 5 hotéis**, ~25 concorrentes únicos.
- **Stack:** Python 3.12+/FastAPI, SQLAlchemy 2, PostgreSQL 16, React + Vite + TypeScript.
- **Channel manager: sandbox** (`app/integrations/demand/sandbox.py`) até a escolha do CM
  real. Ele implementa os mesmos contratos de um CM real (`DemandSource` + `DistributionTarget`);
  trocar de CM = escrever um adaptador novo e mudar `hotel.demand_source`.
- **Buscas pagas mínimas** (SerpApi): Price Calendar 1×/dia por concorrente (uma busca cobre
  o horizonte inteiro); busca de detalhe **só** para calibrar a normalização (1 concorrente/dia)
  ou confirmar "esgotado". Orçamento mensal rígido (`RM_SEARCH_BUDGET_MONTH`, hoje 1.000).
  Exceção decidida pelo especialista em 12/12/2026: o compset de Brasília usa o **preço da Booking**
  (`city.canal_compset`), com busca de detalhe em rodízio (5 datas por concorrente por dia, próximos 14 dias)
  e fator site/menor preço nas demais datas.
- **Toda resposta bruta é guardada para sempre** em `raw_fetch` e vira série histórica em
  `rate_snapshot`. Relatórios e respostas do agente devem consultar esse histórico
  (`app/market/history.py`), nunca fazer busca nova para responder pergunta.
- **WhatsApp fica na etapa 4.**
- **O LLM não decide preço.** O motor é determinístico (regras explicáveis → depois
  estatística em modo sombra). LLM só para conversa e redação de relatórios.
- **Respostas do questionário são versionadas** (`knowledge_answer`); nunca sobrescrever.

## Estado atual

**Etapa 1 concluída:** multi-tenant com RLS, coleta com orçamento, normalização, compset
ponderado, esgotado, CM sandbox, importação CSV, pickup, feriados do DF, questionário,
fila de jobs com rotina diária e calendário comparativo.

**Agenda do Congresso (depois da etapa 1):** coleta diária gratuita dos dados abertos da
Câmara e do Senado (`app/integrations/legislativo/`, `app/market/congresso.py`), histórico em
`agenda_legislativa` e índice semanal (cheio/normal/fraco/esvaziado/recesso) no calendário.
Limites calibrados com 2025; revisar com o questionário (`esp.cal.recesso` e afins). Testes
usam respostas reais gravadas em `backend/tests/fixtures/legislativo/` e nunca acessam a
internet (`RM_CONGRESSO_ENABLED=false` no `conftest.py`).

**Tarifa pública do próprio hotel (depois da agenda do Congresso):** `hotel.propriedade_mercado_id` liga o
hotel à sua propriedade no Google Hotels; ela entra na coleta diária do compset (motivo `calendar_proprio`,
+1 busca/dia, prioridade de principal, sem confirmação de esgotado) e fica fora da média do próprio compset.
`app/market/tarifa_propria.py` junta as fontes: CM/CSV (`hotel_rate.fonte`) tem prioridade; sem ela, vale a
pública. O calendário devolve `minha_tarifa_fonte` e, no detalhe, `fontes_minha_tarifa` (paridade). Ligar:
`python -m app.cli tarifa-publica --buscar NOME` e depois `--token TOKEN`, ou `PUT /hotels/{id}/public-rate`.
Pickup e ocupação continuam dependendo de reservas. Preço por site: `hotel.canal_tarifa_publica` (padrão
Booking.com) usa a busca de detalhe do Google (motivo `canal_proprio`, `RM_CANAL_PROPRIO_DATAS_DIA`=7 datas/dia em
rodízio nos próximos `RM_CANAL_PROPRIO_HORIZONTE`=14 dias, ~210 buscas/mês); sem preço do site na data, não há
"minha tarifa" pública (status `sem_site`/`sem_coleta`); canal vazio = menor preço do Google.

**Minha tarifa pela escada BAR (sem busca):** quando todas as tarifas do hotel são um fator fixo sobre a BAR do
dia, `app/market/escada.py` calcula o preço do canal = (BAR do nível do plano de carga + adulto adicional) ×
`fator_canal` e grava em `hotel_rate` com `fonte = "escada"` (prioridade sobre a pública, sigla "BAR" no
calendário). Carga: `python -m app.cli tarifa-escada ARQUIVO.json` (idempotente; JSON **fora do repositório**,
são dados comerciais). Com `desligar_busca_por_site` o canal do hotel fica vazio e a rotina não faz as buscas
`canal_proprio`; a busca de calendário do próprio hotel continua.

**Compset com o preço de um site (Booking.com):** `city.canal_compset` (CLI `python -m app.cli canal-compset
"Booking.com"`, ou `--desligar`). A rotina faz buscas de detalhe `canal_compset` em rodízio
(`RM_CANAL_COMPSET_DATAS_DIA`=5 datas por concorrente por dia, nos próximos `RM_CANAL_COMPSET_HORIZONTE`=14 dias,
intercaladas entre concorrentes, só com o que sobra do ritmo diário depois do calendário de todos; ~600/mês com 4
concorrentes). Na normalização, cada snapshot ganha `origem_preco`: `canal` (preço do site da busca mais recente
da data, até 4 dias), `fator` (menor preço × mediana site/menor preço do concorrente nos últimos 30 dias, mínimo 3
pares, limitado a 0,8–1,6) ou `menor_preco` (o Google não lista o site para o concorrente). O próprio hotel fica
de fora. O detalhe do dia mostra a origem de cada concorrente. 65 testes passando.

**Pendências conhecidas:**
1. **SerpApi validado com respostas reais em 12/12/2026** (parser versão 2): o Price Calendar exige
   `start_date`/`end_date` (`RM_CALENDAR_DIAS`, padrão 90) e traz `prices[].extracted_display_price`;
   a busca por nome pode cair direto na página do hotel (token no topo). Com provedor pago, a rotina
   ignora concorrentes do demo (token `demo-...`). Falta gravar respostas reais anonimizadas em
   `backend/tests/fixtures/serpapi/`.
2. **Questionário preenchido em rascunho (12/12/2026).** Respostas da Parte 1 (Brasília) e da
   Parte 2 (primeiro hotel) existem num JSON **fora do repositório** (o repositório é público e as
   respostas são know-how do especialista e dados comerciais do cliente). Carga:
   `python -m app.cli questionario ARQUIVO.json [--hotel-id UUID]` (idempotente). Cada resposta tem
   `status`: `confirmada`, `validar` (sugestão de mercado a confirmar) ou `estimado` (suposição sobre
   o hotel). O motor da etapa 2 deve tratar `validar`/`estimado` como provisórias. Validar uma
   resposta = gravar de novo com `status: confirmada` (vira nova versão).
3. **Preços de SerpApi/WhatsApp** vieram de fontes de terceiros; confirmar antes de contratar.

## Próximo passo: etapa 2

Motor de decisão com regras editáveis sem programar (JSON versionado no banco, escopo
global → mercado → hotel), justificativa em linguagem simples montada por template,
limites do dono (piso, teto, variação diária, datas bloqueadas), ações críticas sempre com
confirmação, estados de decisão (`suggested → pending_approval → approved → applied →
reverted`), aplicação no CM sandbox com desfazer, medição de resultado de cada decisão e
painel de supervisão. Os campos `tarifa_sugerida`, `tarifa_aplicada` e `justificativa` já
existem no calendário. Detalhes em `docs/proposta.md` §1.6–1.7 e §3.

## Convenções do código

- **Isolamento:** toda tabela de hotel tem `tenant_id` e política de RLS
  (`migrations/versions/0001_inicial.py`). A aplicação conecta como `rm_app`, que **não** é
  superusuário (senão o RLS não vale). Use `session_scope(TenantContext(...))`; jobs internos
  usam `TenantContext.system()`. Tabela nova de hotel → acrescentar em `TENANT_TABLES`
  (`app/models.py`) e criar migração com a política.
- Tabelas de **mercado** (cidade, concorrentes, coletas, eventos) não têm tenant: são
  compartilhadas por cidade e nunca registram qual cliente pediu a coleta.
- **Chaves e URLs só por variável de ambiente** (prefixo `RM_`, ver `.env.example`).
- Toda alteração de configuração feita por usuário vai para `audit_log` (helper `auditar`).
- Provedores externos ficam atrás de interfaces (`RateSource`, `DemandSource`,
  `DistributionTarget`). Parser separado da requisição, para permitir reprocessar o bruto.
- Datas "de hoje" usam `hoje_local()` (fuso `America/Sao_Paulo`), não `date.today()`.
- Código, nomes e mensagens em português, como no restante do projeto.
- Migrações novas: a `0001` cria tudo com `create_all`, então uma tabela nova precisa de migração
  própria com `checkfirst=True` e `grant` para `rm_app` (ver `0002_agenda_legislativa.py`).
  O `iniciar.bat` roda `migrate` a cada abertura.

## Repositório

`github.com/slv-revenue/slvrevenue` (organização slv-revenue). Trabalhe em branches e abra
pull request para a `main`.

## Rodar e testar

```bash
cd backend && . .venv/bin/activate
python -m pytest -q                         # usa o banco agente_rm_test (precisa existir)
ruff check app tests --select F,E9,B --ignore B008
cd ../frontend && npm run build             # checagem de tipos + build
```

No Windows, `iniciar.bat` (chama `iniciar.ps1`) faz a instalação na primeira vez e sobe
banco, API e tela; `parar.bat` desliga o banco. Ver README.

Sem chave da SerpApi, use `RM_RATE_PROVIDER=simulated` e `python -m app.cli demo` para ter
dados de Brasília simulados (sem custo).

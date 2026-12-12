# slvrevenue — Hub Hoteleiro

HUB de soluções de Revenue Management hoteleiro. Primeiro módulo: **Agente de Inteligência de Preço**.

## Agente de RM — Inteligência de Preço (etapa 1)

A etapa 1 entrega a **fundação, o mercado e o calendário comparativo**:

- Estrutura multi-cliente com isolamento por **Row-Level Security** no Postgres. Um dono de hotel não lê dados de outro cliente, nem por erro de código.
- **Coleta de mercado com o mínimo de buscas** (SerpApi atrás de uma interface), com orçamento mensal rígido. Toda resposta bruta fica gravada para histórico e reprocessamento.
- **Compset inteligente:** pesos por concorrente, normalização (café, cancelamento, quarto), descarte de promoções pontuais e de preços atípicos, e detecção e confirmação de "esgotado".
- **Channel manager sandbox:** um CM simulado que recebe tarifas e gera reservas que reagem ao preço. Permite testar a rotina inteira antes da integração real. Também há importação de OTB por CSV.
- **Pickup** comparado com o padrão das 8 semanas anteriores.
- **Feriados, pontos facultativos e emendas do DF**, todos com impacto negativo por padrão (em Brasília, feriado esvazia a cidade), além do cadastro manual de eventos.
- **Questionário de calibração** (`docs/questionario.md`), com as respostas gravadas e versionadas.
- **Fila de jobs no Postgres** com rotina diária, retentativa com espera exponencial e reprocessamento.
- **Calendário comparativo** em React, com cores por posição, detalhe do dia e curva do compset por antecedência.

Documentos: `docs/proposta.md` (arquitetura, custos e plano) e `docs/questionario.md`.

## Abrir no Windows (um comando)

1. Instale uma vez: [Docker Desktop](https://www.docker.com/products/docker-desktop/),
   [Python 3.12+](https://www.python.org/downloads/) (marque "Add python.exe to PATH"),
   [Node.js LTS](https://nodejs.org/) e [Git](https://git-scm.com/download/win).
2. Abra o Docker Desktop e espere ele ficar pronto.
3. Baixe o projeto: `git clone https://github.com/slv-revenue/slvrevenue.git`
4. Dê dois cliques em `iniciar.bat`.

Na primeira vez o script instala tudo, cria o banco, pede seu e-mail e nome (usuário de
supervisão), gera o hotel demo de Brasília e grava os tokens de acesso em
`tokens-locais.txt` (fora do Git). Nas próximas vezes ele só liga o sistema. O navegador abre
em http://localhost:5173; cole o token no campo de acesso. Três janelas ficam abertas (API,
tela e rotina diária, que coleta as tarifas às 03:00 ou ao abrir, se já passou desse horário):
feche-as e rode `parar.bat` para desligar o banco.

## Como rodar

Requisitos: Python 3.12 ou mais recente, Node 20 ou mais recente e PostgreSQL 16 (ou `docker compose up -d db`).

```bash
# 1. Banco
docker compose up -d db

# 2. Backend
cd backend
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env          # ajuste as URLs do banco; RM_RATE_PROVIDER=simulated não gasta buscas
python -m app.cli migrate     # cria tabelas, o papel rm_app e as políticas de RLS
python -m app.cli bootstrap voce@exemplo.com "Seu Nome"   # mostra o token de supervisão
python -m app.cli demo        # opcional: Brasília + hotel demo + 22 dias de coletas simuladas
uvicorn app.main:app --reload # API em http://localhost:8000 (documentação em /docs)
python -m app.jobs.worker     # em outro terminal: worker + rotina diária às 03:00

# 3. Frontend
cd ../frontend && npm install && npm run dev   # http://localhost:5173, entre com o token
```

Testes (usam o banco `agente_rm_test`, que precisa existir):

```bash
cd backend && python -m pytest -q
```

## Usando a SerpApi de verdade

1. No `.env`: `RM_RATE_PROVIDER=serpapi`, `RM_SERPAPI_KEY=...` e `RM_SEARCH_BUDGET_MONTH` com o tamanho do plano.
2. Cadastre os concorrentes: `POST /competitors/resolve` (1 busca, devolve candidatos com `property_token`) e depois `POST /competitors`.
3. Monte o compset do hotel com `PUT /hotels/{id}/compset`, marcando 1 ou 2 concorrentes como `principal`.
4. **Primeira execução: confira o parser.** Não consegui acessar a documentação da SerpApi durante o desenvolvimento, então o parser do *Price Calendar* procura as datas e os preços de forma tolerante. Depois da primeira coleta, veja `GET /fetches?city_id=...` e o `payload` em `raw_fetch`. Se algum campo vier diferente, ajuste `app/integrations/rates/serpapi.py`, aumente `SerpApiParser.versao` e rode `POST /jobs/reprocess`, que refaz o histórico **sem novas buscas**.

## Consumo de buscas (piloto: 5 hotéis, ~25 concorrentes)

| Uso | Regra | Buscas/mês |
|---|---|---|
| Calendário | 1 por concorrente por dia (uma busca cobre o horizonte inteiro) | ~750 |
| Calibração | 1 concorrente por dia, 2 datas (cada um é recalibrado ~1×/mês) | ~60 |
| Confirmação de esgotado | só quando um concorrente some do calendário (até ~4/dia) | 30–120 |
| Eventos (opcional) | 3 consultas semanais | ~13 |
| **Total** | | **~850–950** |

Cabe no plano de 1.000 buscas. Se a projeção estourar, o planejador coleta os concorrentes não principais a cada 2, 3 ou 7 dias e mostra quem foi adiado. O consumo e a projeção ficam em `GET /usage/searches`.

## Agenda do Congresso (Brasília)

O agente coleta todo dia, de graça, a agenda da Câmara e do Senado pelos dados abertos
(sessões de plenário e reuniões de comissão), de 7 dias atrás até 60 dias à frente. Guarda as
respostas brutas em `raw_fetch` e o histórico em `agenda_legislativa`. Cada semana recebe um
índice que aparece no calendário e no detalhe do dia:

| Índice | Regra inicial (reuniões de comissão da Câmara na semana) |
|---|---|
| Congresso cheio | 45 ou mais |
| normal | 20 a 44 |
| fraco | 5 a 19, ou só o plenário funcionando (3+ sessões deliberativas) |
| esvaziado | menos que isso |
| recesso | 18 a 31/07 e 23/12 a 01/02 (Constituição, art. 57), dia a dia |
| agenda parcial / sem agenda | semana ainda não publicada (a Câmara divulga com 1 a 2 semanas) |

A régua foi calibrada com a agenda de 2025 e, sem ajuste, já marca como esvaziadas as semanas
de Carnaval, Semana Santa e Tiradentes, e o recesso branco da eleição de 2026 (agosto a
outubro). Os limites ficam em `app/market/congresso.py`; ajuste com o questionário e, depois,
com a ocupação real. `primeira_vez_visto` registra com quanta antecedência cada item apareceu.

```bash
python -m app.cli congresso                      # atualiza (7 dias atrás até 60 à frente)
python -m app.cli congresso --desde 2025-01-01   # baixa histórico
```

API: `GET /congresso/semanas?de=AAAA-MM-DD&ate=AAAA-MM-DD`. A agenda é nacional, mas o índice só
aparece no calendário de hotéis do DF.

## Estrutura

```
backend/app/
  integrations/rates/    fonte de tarifas (SerpApi, simulada, replay) + parser versionado
  integrations/demand/   contratos de PMS/CM, CM sandbox e importação de CSV
  integrations/events/   feriados nacionais/DF, pontos facultativos e emendas
  integrations/legislativo/  agenda da Câmara e do Senado (dados abertos) + parsers
  market/                planejamento/coleta com orçamento, normalização, compset, histórico, eventos
  demand/                sincronização de OTB e pickup
  knowledge/             questionário (fonte única), respostas versionadas e carga por JSON
  jobs/                  fila no Postgres, rotina diária e worker
  api/                   rotas FastAPI (supervisão, hotéis, eventos, questionário)
backend/migrations/      esquema + papel rm_app + políticas de RLS
frontend/src/            calendário comparativo
```

## O que fica para a etapa 2

Motor de decisão com regras editáveis e justificativa, limites aplicados, aprovação em um clique, envio das tarifas ao CM (sandbox) com desfazer, medição de resultado e painel de supervisão. Os campos `tarifa_sugerida`, `tarifa_aplicada` e `justificativa` já estão reservados no calendário.

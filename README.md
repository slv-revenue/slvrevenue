# slvrevenue — Hub Hoteleiro

HUB de soluções de Revenue Management hoteleiro. Primeiro módulo: **Agente de Inteligência de Preço**.

## Agente de RM — Inteligência de Preço (etapa 1)

A etapa 1 entrega a **fundação, o mercado e o calendário comparativo**:

- Estrutura multi-cliente com isolamento por **Row-Level Security** no Postgres. Um dono de hotel não lê dados de outro cliente, nem por erro de código.
- **Coleta de mercado com o mínimo de buscas** (SerpApi atrás de uma interface), com orçamento mensal rígido. Toda resposta bruta fica gravada para histórico e reprocessamento.
- **Compset inteligente:** pesos por concorrente, normalização (café, cancelamento, quarto), descarte de promoções pontuais e de preços atípicos, e detecção e confirmação de "esgotado".
- **Channel manager sandbox:** um CM simulado que recebe tarifas e gera reservas que reagem ao preço. Permite testar a rotina inteira antes da integração real. Também há importação de OTB por CSV.
- **Tarifa pública do próprio hotel:** o hotel entra na mesma coleta do compset (Google Hotels via SerpApi, +1 busca por dia) e o calendário mostra a fonte de cada preço (Google Hotels, CSV ou channel manager).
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

## Tarifa pública do próprio hotel

Sem channel manager integrado, "minha tarifa" vinha só do CSV. Agora o próprio hotel pode ser coletado
junto com o compset, na mesma busca de calendário do Google Hotels (1 busca por dia cobre o horizonte inteiro):

```bash
python -m app.cli tarifa-publica --buscar "Urban Brasília"        # 1 busca: lista candidatos com property_token
python -m app.cli tarifa-publica --token TOKEN --cafe nao --reembolsavel nao   # liga o hotel ao token
```

(Pela API: `PUT /hotels/{id}/public-rate` com `property_token`; `DELETE` desliga.) `--cafe` e `--reembolsavel`
descrevem a menor tarifa que o Google mostra, para levá-la à base do mercado; a calibração mensal confirma.

Como o calendário usa cada fonte:

- **Channel manager ou CSV** é a fonte oficial: quando existe, é ela que entra na comparação com o compset.
- **Google Hotels** entra quando não há tarifa do CM/CSV para a data. Quando há as duas, o detalhe do dia mostra
  a diferença (paridade: o que o hóspede vê vs. o que está no CM).
- Cada preço traz a fonte e quando foi coletado ou lido (`minha_tarifa_fonte` na API; sigla G, CSV ou CM na tela).
- **Preço de um site (padrão: Booking.com).** A busca de calendário só traz o menor preço do dia, sem dizer de
  qual site. O preço por site vem da busca de detalhe, 1 busca por data: a rotina busca
  `RM_CANAL_PROPRIO_DATAS_DIA` datas por dia (padrão 7) em rodízio nos próximos `RM_CANAL_PROPRIO_HORIZONTE`
  dias (padrão 14), sempre as há mais tempo sem busca. Cada data é atualizada a cada ~2 dias; além de 14 dias
  não há preço do site. O site é escolhido por hotel (`hotel.canal_tarifa_publica`), na tela ("usar este" no
  detalhe do dia) ou em `PUT /hotels/{id}/public-rate/channel` (`{"canal": null}` volta ao menor preço do
  Google). O detalhe do dia mostra o preço de cada site e o menor preço do Google para conferência.
- O Google mostra o preço da Booking sem descontos de login (Genius) ou de aplicativo; pode diferir do que
  aparece no site da Booking com a conta logada.
- **Ocupação e pickup continuam dependendo das reservas** (CM ou CSV): a busca pública mostra preço, não vendas.
- O próprio hotel nunca entra na média do próprio compset e não gera buscas de confirmação de "esgotado".

### Minha tarifa pela escada BAR (sem busca)

Quando todas as tarifas do hotel são um fator fixo sobre a BAR do dia (ex.: tarifa das OTAs = um fator × BAR),
o preço que o hóspede vê no canal pode ser calculado, sem gastar busca:

```bash
python -m app.cli tarifa-escada ARQUIVO.json    # idempotente: rode de novo quando o plano de carga mudar
```

O JSON (guarde fora do repositório: são dados comerciais do hotel) traz a escada (`topo`, `base`, `niveis` ou
os preços de cada nível), o plano de carga (períodos, dias da semana e nível; o item posterior prevalece),
`fator_canal`, `adultos`, `adulto_adicional`, se a tarifa do canal inclui café e é reembolsável, e
`desligar_busca_por_site`. O formato está no topo de `app/market/escada.py`. O preço vai para "minha tarifa"
com a sigla **BAR** e tem prioridade sobre a tarifa pública; com `desligar_busca_por_site` a rotina deixa de
fazer as buscas de preço por site do próprio hotel.

### Compset com o preço de um site (ex.: Booking.com)

O calendário do Google traz só o menor preço de cada data, sem dizer de qual site. Para o compset usar o
preço de um site específico:

```bash
python -m app.cli canal-compset "Booking.com"   # --desligar volta ao menor preço do Google
```

A rotina passa a buscar o detalhe de cada concorrente em `RM_CANAL_COMPSET_DATAS_DIA` datas por dia (padrão
5), em rodízio nos próximos `RM_CANAL_COMPSET_HORIZONTE` dias (padrão 14), sempre depois do calendário de
todos. Nas datas sem busca recente, o preço é o menor preço do calendário × o fator (preço do site / menor
preço) aprendido de cada concorrente. Se o Google não lista o site para um concorrente, fica o menor preço,
marcado. O detalhe do dia mostra a origem de cada preço.

## Consumo de buscas (piloto: 5 hotéis, ~25 concorrentes)

| Uso | Regra | Buscas/mês |
|---|---|---|
| Calendário | 1 por concorrente por dia (uma busca cobre o horizonte inteiro) | ~750 |
| Tarifa pública do próprio hotel | 1 por hotel cliente por dia (se ligada) | ~30 por hotel |
| Preço por site do próprio hotel (Booking) | 7 datas por dia em rodízio nos próximos 14 dias (zero com a escada BAR) | ~210 por hotel |
| Preço de um site para o compset (Booking) | 5 datas por concorrente por dia nos próximos 14 dias (se ligado) | ~150 por concorrente |
| Calibração | 1 concorrente por dia, 2 datas (cada um é recalibrado ~1×/mês) | ~60 |
| Confirmação de esgotado | só quando um concorrente some do calendário (até ~4/dia) | 30–120 |
| Eventos (opcional) | 3 consultas semanais | ~13 |
| **Total** | | **~850–950** (+240 por hotel com tarifa pública e preço por site) |

Sem o preço por site, cabe no plano de 1.000 buscas. Com ele (1 hotel e ~25 concorrentes), a conta passa de 1.000: o planejador reserva no ritmo diário os concorrentes principais, depois as datas por site (cortando as que não couberem) e espaça os concorrentes não principais; para não espaçar, aumente o plano ou reduza `RM_CANAL_PROPRIO_DATAS_DIA`. Se a projeção estourar, o planejador coleta os concorrentes não principais a cada 2, 3 ou 7 dias e mostra quem foi adiado. O consumo e a projeção ficam em `GET /usage/searches`.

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

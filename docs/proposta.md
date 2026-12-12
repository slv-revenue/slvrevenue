# Agente de RM — Inteligência de Preço
## Proposta de arquitetura, custos e plano de MVP

Premissas confirmadas:
- **Stack:** Python 3.12 + FastAPI, React (Vite + TypeScript) e PostgreSQL 16.
- **Mercado inicial:** Brasília.
- **Escala:** piloto com 1 a 5 hotéis.
- **Channel manager/PMS:** ainda não definido.

Data de referência dos preços: dezembro de 2026. Confira os preços de terceiros nas fontes listadas no fim antes de contratar.

---

## 0. Antes de tudo: o que muda por ser Brasília

O padrão de demanda de Brasília é diferente do de uma praça de lazer. As regras iniciais precisam refletir isso, e elas são onde a sua experiência entra:

| Fator | Efeito típico | Implicação no sistema |
|---|---|---|
| Semana legislativa (ter–qui) | Demanda corporativa e governamental forte; sexta a domingo fracos | Dia da semana é um sinal de primeira ordem. O preço-base sai de uma matriz dia-da-semana × temporada, e não só do compset |
| Recessos do Congresso (meados de julho; fim de dezembro a janeiro) | Queda forte da demanda corporativa | Usar o calendário legislativo como "fonte de eventos" com impacto negativo |
| Congressos e feiras (Centro de Convenções Ulysses Guimarães, Mané Garrincha, Nilson Nelson) | Picos curtos, com antecedência de reserva de 30 a 90 dias | Antecedência por tipo de evento (já prevista na especificação) |
| Feriados e "emendas" | Esvaziam a cidade, ao contrário de praças de lazer | A regra "véspera de feriado sobe o preço" vale **ao contrário** aqui. Prova de que as regras precisam ser por hotel ou mercado, não globais |
| Posses, votações e grandes manifestações na Esplanada | Picos imprevisíveis e de curto prazo | Cadastro manual rápido de eventos, inclusive pelo WhatsApp ("tem posse dia 12") |
| Tarifas corporativas e de governo (diária com teto) | Parte do mix não responde a preço | O motor separa segmentos com tarifa negociada dos segmentos de varejo |

---

## 1. Arquitetura

### 1.1 Visão geral

Começo com um **monólito modular** (um serviço FastAPI e um worker), e não com microsserviços. Para cinco hotéis isso basta e reduz custo operacional. As fronteiras entre módulos são as interfaces pedidas, então dá para separar serviços depois sem reescrever.

```
                 ┌────────────────────────── Provedores externos ──────────────────────────┐
                 │ SerpApi (Hotels, Price Calendar, Events) · Feriados · Calendário Legislativo │
                 │ Channel manager/PMS · WhatsApp Cloud API · LLM (Claude)                  │
                 └───────────────▲──────────────────────▲───────────────────▲──────────────┘
                                 │ adapters (interfaces) │                   │
┌────────────────────────────────┴───────────────────────┴───────────────────┴──────────────┐
│ CAMADA DE INTEGRAÇÃO                                                                      │
│  RateSource   EventSource   DemandSource (leitura)   DistributionTarget (escrita)          │
│  MessagingChannel                                                                         │
├───────────────────────────────────────────────────────────────────────────────────────────┤
│ CAMADA DE MERCADO (compartilhada por cidade, sem tenant)                                  │
│  Coleta agendada → cache bruto → normalização → snapshots de tarifa por concorrente/data   │
│  Eventos da cidade                                                                        │
├───────────────────────────────────────────────────────────────────────────────────────────┤
│ CAMADA DO HOTEL (isolada por tenant, com RLS no Postgres)                                 │
│  Compset ponderado · On-the-books/pickup · Elasticidade · Limites · Regras                 │
│                ↓                                                                          │
│  MOTOR DE DECISÃO: sinais → preço-base → ajustes por regra → restrições → limites           │
│                ↓                       (cada passo gera um fragmento de justificativa)      │
│  Decisão (sugerida / aprovada / aplicada / revertida) → Log de auditoria                   │
│                ↓                                                                          │
│  Aplicação (DistributionTarget) · Alertas · Relatórios · Medição de resultado               │
├───────────────────────────────────────────────────────────────────────────────────────────┤
│ INTERFACES: Painel do dono (React) · Painel de supervisão (React) · WhatsApp               │
└───────────────────────────────────────────────────────────────────────────────────────────┘
 Infra: FastAPI (API) · Worker + agendador com fila em Postgres (Procrastinate) · PostgreSQL
```

**Fila:** uso o próprio Postgres (biblioteca Procrastinate), com retentativas, filas separadas e jobs periódicos. Assim não há Redis para operar no piloto. Se o volume crescer, a troca por Celery + Redis fica atrás de uma interface `JobQueue`.

### 1.2 Interfaces (contratos)

```python
class RateSource(Protocol):            # SerpApi hoje; amanhã outro provedor ou scraping próprio
    def resolve_property(self, name: str, city: str) -> PropertyRef: ...
    def nightly_calendar(self, prop: PropertyRef, currency: str) -> list[RawNightlyRate]: ...
    def rate_detail(self, prop: PropertyRef, check_in: date, nights: int = 1) -> RawRateDetail: ...
    # quota/custo: cada chamada devolve `cost_units` para o medidor de consumo

class EventSource(Protocol):
    def fetch(self, city: str, start: date, end: date) -> list[RawEvent]: ...

class DemandSource(Protocol):          # leitura do PMS/channel manager
    def on_the_books(self, hotel: HotelRef, start: date, end: date) -> list[DailyOTB]: ...
    def reservations_changed_since(self, hotel: HotelRef, ts: datetime) -> list[ReservationEvent]: ...
    def current_rates(self, hotel: HotelRef, start: date, end: date) -> list[RatePlanRate]: ...

class DistributionTarget(Protocol):    # escrita no channel manager
    def push_rates(self, hotel: HotelRef, changes: list[RateChange]) -> PushResult: ...
    def push_restrictions(self, hotel: HotelRef, changes: list[RestrictionChange]) -> PushResult: ...
    def capabilities(self) -> TargetCapabilities: ...   # ex.: suporta MinLOS? CTA? fechar rate plan?

class DecisionStrategy(Protocol):      # regras hoje; modelo estatístico/ML depois
    def decide(self, ctx: DecisionContext) -> list[DecisionProposal]: ...

class MessagingChannel(Protocol):
    def send(self, to: Contact, msg: OutboundMessage) -> MessageReceipt: ...
    def parse_inbound(self, payload: dict) -> InboundMessage: ...
```

Como o channel manager ainda não foi escolhido, o primeiro adaptador de `DemandSource` é um **importador de CSV/planilha** (exportação do PMS) e o primeiro `DistributionTarget` é um **modo manual**: gera a lista "aplicar no CM" e o dono ou a sua equipe marca como aplicado. O resto do sistema não sabe a diferença. Quando o CM for escolhido, basta escrever o adaptador.

### 1.3 Fluxo de dados — rotina diária (madrugada)

1. **03:00 · Coleta de mercado** (por cidade, não por hotel): o conjunto de concorrentes é a **união** dos compsets dos hotéis da cidade, com deduplicação pelo `property_token`. Os jobs vão para a fila com retentativa exponencial. As respostas brutas ficam guardadas (`raw_payload`) para reprocessamento.
2. **03:40 · Normalização:** taxas, café, cancelamento, equivalência de quarto (ver 1.5), outliers. Gera `rate_snapshot`.
3. **04:00 · Demanda própria:** importação de on-the-books, pickup e cancelamentos.
4. **04:20 · Sinais:** compset ponderado por data, desvio de pickup versus curva histórica, eventos ativos, "concorrente sumiu".
5. **04:30 · Decisão:** a `DecisionStrategy` gera propostas, os limites são aplicados e o resultado depende do nível de autonomia:
   - *Só sugere:* grava como `suggested`.
   - *Um clique:* grava como `pending_approval` e notifica.
   - *Autônomo:* `approved` → push no CM → `applied`.
6. **05:00 · Alertas:** apenas exceções que pedem ação.
7. **D+1 em diante · Medição:** para cada data passada, liga decisão → resultado (ocupação, ADR, receita).

### 1.4 Coleta de tarifas: o que a SerpApi entrega e onde estão os limites

- **Google Hotels Price Calendar** (`engine=google_hotels_price_calendar`, com `property_token`): **uma chamada devolve várias datas** do seletor de datas do Google, com a melhor tarifa de uma noite **com taxas**. Isso deixa o monitoramento diário muito barato. Na prática, "diário para 30 dias e semanal para o resto" custa o mesmo que diário para tudo, porque uma chamada cobre o horizonte. Ainda assim, mantenho a política de frequência configurável.
- **Limitação importante:** o calendário dá **só a menor tarifa da data**, sem tipo de quarto, sem café, sem política de cancelamento e sem canal. Por isso:
  - Para a **normalização** (café, cancelamento, quarto equivalente, canal), uso a chamada de detalhe da propriedade (`engine=google_hotels` com `property_token` + check-in/check-out), que traz preços por fonte (Booking, Expedia, site oficial) e, quando o Google mostra, por quarto. Ela custa **uma busca por propriedade por data**, então só é feita com motivo: **calibração** (1 concorrente por dia, 2 datas; cada concorrente é recalibrado ~1×/mês) e **confirmação de esgotado**.
  - A calibração aprende as características da menor tarifa de cada concorrente (inclui café? é reembolsável?), e essas características normalizam todas as datas do calendário.
- **"Concorrente esgotado":** a documentação avisa que datas **ainda não precificadas** podem simplesmente não vir no calendário. Ausência no calendário **não** basta para concluir que esgotou. A regra fica assim: a data sumiu do calendário **e** estava presente na coleta anterior **e** está dentro de 60 dias. Isso dispara uma chamada de detalhe para confirmar. Só então vira sinal `competitor_unavailable`, com confiança.
- **Cache e reprocessamento:** a chave é `(provider, property_token, engine, params_hash, coleta_dia)`. A resposta bruta fica em `raw_fetch` (JSONB, guardada para sempre: é o histórico de mercado). A normalização pode ser refeita sobre o bruto quando a lógica muda, sem gastar busca.

### 1.5 Compset inteligente

- **Peso por concorrente:** `w = w_manual × f(categoria) × f(distância) × f(nota) × f(similaridade de preço histórica)`, normalizado para somar 1. Você ajusta o peso manual na tela. Os demais fatores têm padrões editáveis.
- **Normalização** para uma base comum, "quarto standard, café incluso, reembolsável, com taxas": `tarifa_norm = tarifa × fator_café × fator_cancelamento × fator_quarto`. Os fatores começam com valores definidos por você por mercado (ex.: café = +R$ 35 por quarto, não reembolsável = −10%) e depois são estimados das amostras.
- **Outliers:** por data, descarta tarifas fora de `mediana ± k × MAD` do próprio concorrente nos últimos 28 dias (promoção pontual ou erro) **e** fora do intervalo do compset na data. A tarifa descartada não some: fica marcada (`excluded_reason`) e aparece no detalhe do dia.
- **Mudança de estratégia:** para cada concorrente, a série "tarifa normalizada ÷ média do compset" passa por um teste de mudança de nível (CUSUM). Se o deslocamento for sustentado por 10 ou mais dias de coleta, gera um alerta para você, não para o dono: "Hotel X reposicionou cerca de 8% abaixo do mercado desde 14/11".

### 1.6 Motor de decisão (regras explicáveis → ML)

O pipeline é determinístico. Cada passo devolve **valor + fragmento de justificativa**:

1. **Preço-base:** posicionamento-alvo versus o compset ponderado (ex.: "+5% sobre o compset") e a matriz dia-da-semana × temporada do hotel.
2. **Ajustes por regra:** cada regra tem condição + ação + texto. Exemplos:
   ```yaml
   - id: pickup_forte
     quando: pickup_7d_vs_historico >= 0.25 and dias_ate_chegada <= 30
     ação: { preço: "+8%", restrição: null }
     texto: "o pickup dos últimos 7 dias está {pickup_pct} acima do normal"
     prioridade: 50
   - id: nao_seguir_queda_isolada
     quando: compset_variacao_1d <= -0.10 and concorrentes_que_baixaram <= 1
     ação: { ignorar_sinal: compset_queda }
     texto: "não acompanhei a queda do {concorrente}: foi um movimento isolado"
   - id: evento_grande
     quando: evento.porte in ['grande','muito_grande'] and dias_ate_chegada <= evento.antecedencia_tipica
     ação: { preço: "+{evento.impacto_estimado_pct}", min_los: 2 }
     texto: "há {evento.nome} na data"
   ```
   As regras ficam no banco (JSON versionado) e são editadas numa **tela de regras** com formulário (campo, operador, valor), sem programar. Há um **simulador** que mostra "o que esta regra teria feito nos últimos 60 dias" antes de você ativá-la. As regras têm escopo **global → mercado → hotel**, e o mais específico vence.
3. **Restrições e mix:** MinLOS, CTA/CTD, fechamento de tarifas promocionais, priorização do canal direto (ex.: fechar a tarifa não reembolsável nas OTAs e manter no site), overbooking controlado. O overbooking fica sempre atrás de confirmação e limitado a `taxa_noshow_histórica × quartos × fator_segurança`.
4. **Limites do dono:** piso, teto, variação máxima diária e datas bloqueadas. Quando um limite corta a decisão, isso também vira justificativa ("seria R$ 520; limitei ao teto de R$ 480").
5. **Justificativa final:** os fragmentos são montados por template, de forma determinística, sem LLM. Exemplo: *"Subi para R$ 450 porque o compset está em R$ 420, há congresso na data e o pickup está 30% acima do normal."* O LLM entra só para conversar e para os relatórios, nunca para decidir preço.

**Caminho para ML:** a interface `DecisionStrategy` recebe o mesmo `DecisionContext`. Um `StatisticalStrategy` futuro (ex.: preço ótimo por demanda × elasticidade) roda **em modo sombra** ao lado das regras. O sistema grava as duas propostas e compara depois, para você só promover o modelo quando ele provar valor. Isso exige que **todo contexto de decisão fique gravado desde o primeiro dia**, e o modelo de dados já prevê isso.

**Elasticidade:** com poucos meses de histórico, a estimativa é fraca. Começo com elasticidade **por faixa** (alta/média/baixa demanda), definida por você, e passo a estimar quando houver de 6 a 12 meses de dados de preço × pickup. A confiança da estimativa aparece na tela.

### 1.7 Autonomia, segurança e desfazer

- Estados de decisão: `suggested → pending_approval → approved → applying → applied | failed → reverted`.
- **Ações críticas sempre pedem confirmação**, mesmo no modo autônomo: variação acima de X%, fechar canal, overbooking, mudança em data com mais de N reservas, e qualquer coisa nas próximas 48h.
- **Desfazer:** toda aplicação guarda o estado anterior (`previous_value`). "Reverter" gera uma nova decisão inversa, também auditada; o histórico nunca é apagado.
- **Trava de segurança:** se a coleta de mercado falhar ou vier incompleta (menos de 60% do compset), o motor **não** aplica nada automaticamente naquele dia. Ele só sugere e alerta você.

### 1.8 Modelo de dados (principal)

```
-- Organização e acesso
tenant(id, nome, plano, criado_em)
app_user(id, email, nome, papel[owner|supervisor|admin])
user_hotel_access(user_id, hotel_id, papel)

-- Hotel
hotel(id, tenant_id, nome, cidade_id, quartos, categoria, lat, lng, moeda,
      autonomia[suggest|one_click|auto], tolerancia_calendario_pct, fuso)
room_type(id, hotel_id, codigo, nome, quartos, is_base)
rate_plan(id, hotel_id, codigo, nome, inclui_cafe, reembolsavel, canal, derivado_de, regra_derivacao)
hotel_limits(id, hotel_id, piso, teto, max_var_dia_pct, vigente_de, vigente_ate)
blocked_date(id, hotel_id, data, motivo)

-- Mercado (compartilhado; sem tenant_id)
city(id, nome, uf, fuso)
competitor_property(id, city_id, nome, property_token, categoria, nota, lat, lng, ativo)
compset_member(hotel_id, competitor_id, peso_manual, quarto_equivalente, ativo)
raw_fetch(id, provider, engine, params_hash, competitor_id, coletado_em, status, cost_units, payload jsonb)
rate_observation(id, competitor_id, stay_date, coletado_em, fonte[calendar|detail],
                 canal, quarto_desc, inclui_cafe, reembolsavel, preco, preco_sem_taxas, raw_fetch_id)
rate_snapshot(competitor_id, stay_date, coleta_dia, preco_norm, disponivel bool,
              excluded_reason, confianca)                -- 1 linha por concorrente × data × dia de coleta
market_event(id, city_id, nome, categoria, inicio, fim, local, porte, impacto_estimado_pct,
             antecedencia_dias, fonte[serpapi|feriados|legislativo|manual], criado_por, raw jsonb)

-- Demanda própria (tenant)
daily_otb(hotel_id, stay_date, snapshot_date, quartos_vendidos, receita, cancelados,
          no_show, disponivel)                           -- série que permite calcular pickup
reservation_event(id, hotel_id, reserva_ext_id, tipo[create|modify|cancel], ts, chegada,
                  saida, quartos, valor, canal, segmento)

-- Decisão e auditoria (tenant)
rule(id, escopo[global|mercado|hotel], escopo_id, versao, definicao jsonb, ativa, criado_por)
decision_run(id, hotel_id, iniciado_em, strategy, strategy_versao, status)
decision(id, run_id, hotel_id, stay_date, room_type_id, rate_plan_id, tipo[price|min_los|cta|
         close_plan|overbooking], valor_anterior, valor_proposto, valor_final, estado,
         justificativa_texto, justificativa jsonb, contexto jsonb, shadow bool)
decision_action(id, decision_id, acao[approve|reject|edit|apply|fail|revert], por_usuario,
                via[web|whatsapp|auto], ts, detalhe jsonb)
audit_log(id, tenant_id, ator, acao, entidade, entidade_id, antes jsonb, depois jsonb, ts)

-- Resultado
decision_outcome(decision_id, stay_date, ocupacao_final, adr_final, revpar_final,
                 pickup_pos_decisao, calculado_em)
hotel_daily_kpi(hotel_id, data, ocupacao, adr, revpar, receita, ano_anterior jsonb)

-- Comunicação
contact(id, hotel_id, user_id, whatsapp_e164, opt_in_em)
message_log(id, contact_id, direcao, tipo[template|service], conteudo, custo, ts)
alert(id, hotel_id, tipo, severidade, stay_date, mensagem, acao_sugerida, status)
```

**Isolamento:** toda tabela do hotel tem `tenant_id`, com **Row-Level Security** no Postgres (`SET app.tenant_id` por requisição). Supervisores usam um papel que lê vários tenants de forma explícita. As tabelas de mercado não têm tenant porque são o que se compartilha. Um cliente nunca vê quais outros hotéis estão na mesma cidade.

---

## 2. Estimativa de custo das APIs (piloto: 5 hotéis em Brasília)

### 2.1 SerpApi (revisado: buscas minimizadas)

Premissa: 5 hotéis com compsets de cerca de 8 concorrentes. A sobreposição em Brasília é alta (setores hoteleiros Norte e Sul), então estimo **cerca de 25 concorrentes únicos**. Cada concorrente é coletado uma vez por cidade, não uma vez por hotel cliente.

| Uso | Regra | Buscas/mês |
|---|---|---|
| Price Calendar | 1 por concorrente por dia (uma busca cobre o horizonte inteiro) | ~750 |
| Calibração da normalização (detalhe) | 1 concorrente por dia, 2 datas, ou seja, cada um ~1×/mês | ~60 |
| Confirmação de "esgotado" (detalhe) | só quando um concorrente some do calendário (teto diário) | 30–120 |
| Google Events | desligado por padrão; se ligado, 3 consultas por semana | 0–13 |
| **Total** | | **~850–950** |

- **Cabe no plano de 1.000 buscas** (Starter, US$ 25/mês, nos preços consultados). O orçamento é configurável, e o planejador **nunca ultrapassa** o limite: se a projeção estourar, os concorrentes não principais passam a ser coletados a cada 2, 3 ou 7 dias.
- Abrimos mão da busca de detalhe diária nos próximos 7 dias da versão anterior (~3.100 buscas/mês). A normalização passa a usar características calibradas por concorrente: a menor tarifa dele inclui café? É reembolsável?
- **Toda resposta bruta é gravada para sempre** (`raw_fetch`) e vira série histórica (`rate_snapshot`, uma linha por concorrente × data × dia de coleta). Relatórios e respostas do agente consultam esse histórico sem gastar buscas. Se o parser melhorar, o histórico é reprocessado a partir do bruto.
- Para 10 a 30 hotéis em 2 a 3 cidades: ~2.000 a 3.000 buscas (Developer, US$ 75/mês).

### 2.2 WhatsApp (Meta Cloud API, direto e sem BSP)

Desde julho de 2025 a cobrança é **por mensagem**. Os valores para o Brasil variam entre as fontes; use como ordem de grandeza:
- **Utilidade** (alertas, relatório semanal, pedido de aprovação): ~R$ 0,035 por mensagem. Quando a mensagem cai dentro de uma janela de atendimento de 24h aberta pelo dono, ela não é cobrada.
- **Marketing:** ~R$ 0,32. **O agente não precisa usar essa categoria.**
- **Respostas de serviço** (o dono pergunta e o agente responde): gratuitas, com mudanças anunciadas para o fim de 2026 (há fontes que falam em 1.000 gratuitas por mês e depois o preço de utilidade). Confirme no rate card da Meta.

Estimativa por hotel: ~60 templates de utilidade por mês → **cerca de R$ 2 por hotel/mês**. No piloto, **menos de R$ 15/mês**. Usando um BSP (Twilio, 360dialog, Blip), some a taxa dele: de US$ 0,005 por mensagem a cerca de € 50/mês por número. Para o piloto, a recomendação é a Cloud API direta.

### 2.3 LLM (conversa no WhatsApp e redação de relatórios)

Preços da Anthropic por milhão de tokens: Claude Opus 5.5 custa US$ 4 de entrada e US$ 20 de saída. Claude Haiku 5.5 custa US$ 0,10 de entrada e US$ 0,50 de saída.
- Turno de conversa (~8 mil tokens de contexto + 500 de resposta): ~US$ 0,04 no Opus 5.5.
- 5 hotéis × ~100 turnos por mês + 20 relatórios semanais: **~US$ 25/mês no Opus 5.5**. No Haiku 5.5 seria ~US$ 1/mês. Decidimos quando chegarmos à etapa do WhatsApp, medindo a qualidade.

### 2.4 Channel manager / PMS

Depende do fornecedor, e por isso a decisão é importante:
- Alguns têm **API aberta para parceiros** com sandbox, sem taxa ou com taxa baixa (ex.: Cloudbeds via marketplace; Channex cobra por propriedade).
- Outros exigem **credenciamento comercial** e às vezes taxa de certificação ou mensalidade por hotel conectado. Prazos de 1 a 3 meses são comuns.
- **Recomendação:** escolher o CM que **os hotéis do piloto já usam**. Trocar o CM do cliente é uma barreira de venda.
- **Decisão atual:** até a escolha, usamos um **channel manager sandbox** (simulado, dentro do sistema). Ele implementa os mesmos contratos de um CM real, recebe tarifas e gera reservas que reagem ao preço. Também há importação por planilha. Custo: R$ 0.

### 2.5 Infraestrutura

API + worker + Postgres gerenciado (Render, Railway, Fly ou uma VM pequena com Postgres gerenciado): **US$ 30 a 60/mês** no piloto.

### Resumo mensal (piloto)

| Item | Custo/mês |
|---|---|
| SerpApi (1.000 buscas) | US$ 25 |
| WhatsApp | < R$ 15 |
| LLM | ~US$ 25 (ou ~US$ 1) |
| Infraestrutura | US$ 30–60 |
| Channel manager | R$ 0 até a escolha |
| **Total** | **~US$ 80–110 (~R$ 450–650)** |

Isso dá cerca de R$ 90 a 130 por hotel no piloto, caindo bastante com escala por causa da coleta compartilhada.

---

## 3. Plano de MVP em etapas

As prioridades da especificação são integração com o CM, normalização do compset, regras explicáveis, limites e autonomia, e medição de resultado. Como o CM ainda está em aberto, a integração entra **pela interface desde a etapa 1** (importação), e o adaptador real entra assim que o CM for definido, sem reescrever nada.

### Etapa 1 — Fundação + mercado + calendário ✅ entregue (ver README)
- Multi-tenant com RLS, autenticação por token e auditoria.
- Cadastro de hotel, quarto e tarifa de referência, limites, datas bloqueadas e compset com pesos.
- `RateSource` SerpApi com planejador de orçamento, resposta bruta gravada, retentativa e reprocessamento sem custo.
- Normalização, descarte de promoções pontuais e de atípicos, compset ponderado, "esgotado" confirmado.
- **Channel manager sandbox** (leitura e escrita) + importação de OTB por CSV → pickup vs. padrão.
- Feriados, pontos facultativos e emendas do DF + cadastro manual de eventos.
- Questionário de calibração com respostas versionadas.
- Calendário comparativo (React) e histórico por antecedência.

### Etapa 2 — Motor de regras + limites + autonomia (3 semanas)
- Motor de decisão com pipeline explicável e justificativa em linguagem simples, partindo das respostas do questionário.
- Tela de regras sem programação + simulador retroativo.
- Limites do dono e ações críticas com confirmação.
- Estados de decisão, aprovação em um clique (web), log de auditoria completo.
- Aplicação no **CM sandbox** com desfazer. Os três níveis de autonomia podem ser testados ponta a ponta antes do CM real.
- **Medição desde já:** grava contexto, aceitação e resultado de cada decisão. O sandbox permite comparar estratégias em simulação.
- Painel de supervisão v1.

### Etapa 3 — Integração real com o channel manager + medição de ROI (3–5 semanas, depende do fornecedor)
- Adaptadores `DemandSource` e `DistributionTarget` do CM escolhido, trocando o sandbox sem mudar o resto.
- Modo autônomo em produção, com trava de segurança e reversão automática.
- Relatório de resultado e **ROI do agente** (receita incremental estimada, ajustada pela elasticidade, e comparação com o ano anterior), identificado como estimativa.

### Etapa 4 — WhatsApp (2–3 semanas) — confirmado nesta posição
- Alertas acionáveis e aprovação de decisões pelo WhatsApp ("Aprovar R$ 450 para 12/03? Responda SIM").
- Relatório semanal em linguagem simples.
- Conversa ("como está o Réveillon?") e ordens ("segura o preço do feriado"). As ordens viram **decisões ou regras temporárias auditadas**, sempre com confirmação.

### Etapa 5 — Inteligência adicional (contínuo)
- Google Events + calendário legislativo + calibração do impacto real por tipo de evento.
- Detecção de mudança de estratégia de concorrente.
- Elasticidade estimada, forecast de 90 dias e fechamento mensal.
- `StatisticalStrategy` em modo sombra.

---

## 4. Decisões registradas

1. **WhatsApp fica na etapa 4.**
2. **Channel manager:** sandbox (simulado) até a escolha do CM real.
3. **Regras de Brasília:** vêm do questionário (`docs/questionario.md`), Parte 1 respondida por você e Parte 2 por hotel.
4. **Buscas mínimas e histórico gravado:** calendário diário + detalhe só com motivo, orçamento rígido, resposta bruta guardada para sempre e consultas de histórico para relatórios e para o agente.

---

### Fontes
- SerpApi — Google Hotels Price Calendar API: https://serpapi.com/google-hotels-price-calendar-api
- SerpApi — Google Hotels API: https://serpapi.com/google-hotels-api
- SerpApi — preços: https://serpapi.com/pricing · https://serpapi.com/blog/breakdown-of-serpapis-subscriptions/
- Meta — preços da WhatsApp Business Platform: https://developers.facebook.com/docs/whatsapp/pricing
- Referências de terceiros para os valores no Brasil: https://chatmaxima.com/whatsapp-api-pricing/brazil/ · https://help.sleekflow.io/pt_BR/whatsapp/pricing · https://support.zenvia.com/kb/en/article/600343/preguntas-frecuentes-nuevas-reglas-de-cobro-de-whatsapp-business

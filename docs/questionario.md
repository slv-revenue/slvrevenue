# Questionário de calibração do Agente de RM

As respostas viram parâmetros e regras do agente e ficam gravadas com histórico de versões.
A **Parte 1** é respondida por você uma vez por mercado (Brasília). A **Parte 2** é respondida
por cada hotel na implantação.

Cada pergunta tem um código (ex.: `esp.semana.indice_dia`). Envie as respostas pela API
(`PUT /knowledge/answers`) ou preencha este documento e eu converto. "Uso" indica onde a
resposta entra no sistema.


## Parte 1 — Especialista (regras de mercado de Brasília)


### A. Ritmo semanal

**`esp.semana.indice_dia`** — Para um hotel corporativo típico de Brasília, qual é o índice de demanda de cada dia da semana (noite de chegada), com terça = 100?

- *Tipo:* tabela · *Colunas:* dia, indice_semana_legislativa, indice_semana_sem_sessao · *Uso:* Matriz dia-da-semana do preço-base (etapa 2) e baseline de pickup.
- *Exemplo:* dom 55/45 · seg 85/60 · ter 100/70 · qua 100/70 · qui 80/55 · sex 50/45 · sáb 45/40
- *Resposta:* 

**`esp.semana.legislativa_fonte`** — Como você identifica hoje se uma semana é 'de sessão' ou 'esvaziada' no Congresso? Com quantos dias de antecedência isso fica claro?

- *Tipo:* texto · *Uso:* Fonte de eventos 'calendário legislativo' e antecedência do sinal.
- *Resposta:* 

**`esp.semana.fds_estrategia`** — No fim de semana, a estratégia padrão é: (a) baixar para ocupar com lazer/eventos, (b) manter e aceitar ocupação baixa, (c) depende do hotel? Até quanto abaixo da tarifa de dia útil você aceita ir?

- *Tipo:* texto · *Uso:* Regra 'fim de semana' e piso relativo sugerido.
- *Resposta:* 


### B. Feriados, emendas e recessos

**`esp.cal.feriado_efeito`** — Qual é o efeito típico em ocupação de um feriado nacional em Brasília, e da emenda (ponte) quando o feriado cai na terça ou na quinta?

- *Tipo:* tabela · *Colunas:* situacao, efeito_ocupacao_pct, efeito_adr_pct, observacao · *Uso:* Impacto padrão dos eventos de feriado (negativo em Brasília).
- *Exemplo:* feriado nacional: -35% ocup. · emenda: -25% · véspera: -10%
- *Resposta:* 

**`esp.cal.ponto_facultativo`** — Pontos facultativos federais (Carnaval, Quarta de Cinzas, Corpus Christi, Dia do Servidor, 24 e 31/12) afetam a demanda como um feriado? Em quanto?

- *Tipo:* tabela · *Colunas:* data, efeito_ocupacao_pct · *Uso:* Impacto padrão dos pontos facultativos.
- *Resposta:* 

**`esp.cal.recesso`** — Nos recessos parlamentares (meados de julho e de 22/12 a 01/02), quanto cai a demanda e o que você faz com preço e restrições?

- *Tipo:* texto · *Uso:* Evento 'recesso' com impacto e regra de estratégia.
- *Resposta:* 

**`esp.cal.datas_fortes`** — Quais datas ou períodos recorrentes são FORTES em Brasília (ex.: posse presidencial, Marcha dos Prefeitos, grandes feiras anuais)? Informe o mês, o impacto e a antecedência típica.

- *Tipo:* tabela · *Colunas:* evento, mes_ou_data, impacto_adr_pct, antecedencia_dias, min_los · *Uso:* Cadastro inicial de eventos recorrentes.
- *Resposta:* 


### C. Eventos

**`esp.evt.porte`** — Como você classifica o porte de um evento (pequeno, médio, grande, muito grande) e qual é o impacto típico em ADR de cada porte, para hotéis a até 5 km do local?

- *Tipo:* tabela · *Colunas:* porte, criterio, impacto_adr_pct, impacto_ocup_pct · *Uso:* Tabela de impacto por porte (peso de eventos no motor).
- *Resposta:* 

**`esp.evt.antecedencia`** — Com quanta antecedência o público de cada tipo de evento costuma reservar?

- *Tipo:* tabela · *Colunas:* tipo, antecedencia_dias · *Uso:* Janela em que a regra de evento começa a agir.
- *Exemplo:* congresso médico 60 · show 21 · jogo 10 · evento político 7
- *Resposta:* 

**`esp.evt.local_raio`** — A que distância do local um evento ainda impacta o hotel (ex.: Centro de Convenções, Mané Garrincha, Esplanada)?

- *Tipo:* tabela · *Colunas:* local, raio_km · *Uso:* Raio de impacto por local.
- *Resposta:* 


### D. Concorrência

**`esp.comp.seguir`** — Em que situações você NÃO segue um concorrente que baixou o preço? (ex.: só um concorrente baixou, data a mais de 60 dias, meu pickup está forte)

- *Tipo:* lista · *Uso:* Regras 'não seguir concorrente'.
- *Resposta:* 

**`esp.comp.reacao`** — Quando você decide seguir o mercado, quanto do movimento do compset você repassa (ex.: 50% da variação) e com que atraso (ex.: espera 2 coletas)?

- *Tipo:* texto · *Uso:* Fator de repasse e histerese do preço-base.
- *Resposta:* 

**`esp.comp.esgotado`** — Quando um ou mais concorrentes esgotam numa data, quanto você sobe? A regra muda se for o concorrente principal?

- *Tipo:* texto · *Uso:* Regra 'compressão de mercado'.
- *Resposta:* 

**`esp.comp.normalizacao`** — Valores padrão para normalizar tarifas em Brasília: quanto vale o café da manhã por quarto (R$) e qual é a diferença típica entre tarifa não reembolsável e flexível (%)?

- *Tipo:* tabela · *Colunas:* item, valor · *Uso:* Fatores de normalização do compset (etapa 1).
- *Exemplo:* café R$ 40/quarto · não reembolsável -12%
- *Resposta:* 


### E. Pickup

**`esp.pick.forte_fraco`** — O que é pickup 'acima do normal' e 'abaixo do normal'? Informe o desvio (%) e a janela de observação.

- *Tipo:* tabela · *Colunas:* faixa_antecedencia, janela_dias, acima_pct, abaixo_pct · *Uso:* Limiares do sinal de pickup.
- *Exemplo:* 0–14 dias: 3 dias, +30%/-30% · 15–60: 7 dias, +25%/-25%
- *Resposta:* 

**`esp.pick.reacao`** — Qual é a sua reação padrão (em % de preço) a pickup forte e a pickup fraco em cada faixa de antecedência?

- *Tipo:* tabela · *Colunas:* faixa_antecedencia, pickup_forte_ajuste_pct, pickup_fraco_ajuste_pct · *Uso:* Ajustes das regras de pickup.
- *Resposta:* 


### F. Restrições e canais

**`esp.restr.minlos`** — Quando você aplica estadia mínima em Brasília (eventos de vários dias, ponte de feriado)? Com qual valor e até quantos dias antes da data você a remove?

- *Tipo:* texto · *Uso:* Regra de MinLOS e liberação.
- *Resposta:* 

**`esp.restr.promo`** — Quando fechar tarifas promocionais e não reembolsáveis? (ex.: ocupação acima de 75% ou evento grande)

- *Tipo:* texto · *Uso:* Regra de fechamento de tarifas.
- *Resposta:* 

**`esp.restr.canal_direto`** — Com demanda alta, como priorizar a venda direta (fechar OTAs, paridade, desconto no site)? Há algum limite contratual com as OTAs que precisamos respeitar?

- *Tipo:* texto · *Uso:* Regra de mix de canais.
- *Resposta:* 

**`esp.restr.overbooking`** — Você usa overbooking? Até quantos quartos ou que % do no-show histórico, e em que tipo de data nunca?

- *Tipo:* texto · *Uso:* Limite de overbooking (sempre com confirmação).
- *Resposta:* 


### G. Governança

**`esp.gov.critico`** — O que deve SEMPRE exigir a sua aprovação, mesmo no modo autônomo? (ex.: variação acima de 15%, mudança nas próximas 48h, fechar canal)

- *Tipo:* lista · *Uso:* Lista de ações críticas.
- *Resposta:* 

**`esp.gov.alerta_supervisor`** — Quais situações devem gerar alerta para você (não para o dono)?

- *Tipo:* lista · *Uso:* Alertas do painel de supervisão.
- *Resposta:* 


## Parte 2 — Dono do hotel (perfil, concorrentes e limites)


### H. Perfil do hotel

**`dono.perfil.segmentos`** — Qual é o mix aproximado de hóspedes, em %?

- *Tipo:* tabela · *Colunas:* segmento, percentual · *Uso:* Peso dos sinais corporativos vs. lazer; contexto do agente.
- *Exemplo:* corporativo/empresas 45 · governo/servidores 20 · eventos 15 · lazer 15 · grupos 5
- *Resposta:* 

**`dono.perfil.tarifas_fixas`** — Há tarifas negociadas ou de governo (diária com teto) que o agente NÃO pode mexer? Quais e qual é o valor?

- *Tipo:* tabela · *Colunas:* tarifa, valor, observacao · *Uso:* Rate plans excluídos da precificação dinâmica.
- *Resposta:* 

**`dono.perfil.canais`** — Qual é a participação de cada canal nas reservas (%), e qual é a comissão de cada um?

- *Tipo:* tabela · *Colunas:* canal, participacao_pct, comissao_pct · *Uso:* Custo de canal na decisão de mix e no ROI.
- *Resposta:* 

**`dono.perfil.sistemas`** — Qual PMS e qual channel manager o hotel usa hoje? Quem tem acesso a eles?

- *Tipo:* texto · *Uso:* Escolha da integração (etapa 3).
- *Resposta:* 

**`dono.perfil.tarifa_padrao`** — A tarifa principal vendida inclui café da manhã? É reembolsável? Qual é o quarto de referência (o mais vendido)?

- *Tipo:* texto · *Uso:* Base de comparação com o compset (normalização).
- *Resposta:* 


### I. Concorrentes

**`dono.comp.lista`** — Quem você considera concorrente direto? Para cada um, ele é mais forte, igual ou mais fraco que o seu hotel?

- *Tipo:* tabela · *Colunas:* hotel, comparacao, observacao · *Uso:* Compset e pesos iniciais.
- *Resposta:* 

**`dono.comp.posicionamento`** — Onde você quer estar em preço em relação a esses concorrentes: abaixo, alinhado ou acima? Isso muda em dia útil e em fim de semana?

- *Tipo:* tabela · *Colunas:* periodo, posicionamento_pct · *Uso:* Posicionamento-alvo do preço-base.
- *Exemplo:* dia útil +5% · fim de semana -10%
- *Resposta:* 


### J. Limites

**`dono.lim.piso_teto`** — Qual é o menor e o maior preço que você aceita para o quarto de referência? Há valores diferentes por temporada?

- *Tipo:* tabela · *Colunas:* periodo, piso, teto · *Uso:* Piso e teto (limites do dono).
- *Resposta:* 

**`dono.lim.variacao`** — Quanto o preço de uma data pode mudar em um único dia, no máximo (%)?

- *Tipo:* percentual · *Uso:* Variação máxima por dia.
- *Exemplo:* 15%
- *Resposta:* 

**`dono.lim.datas_bloqueadas`** — Há datas em que o agente não deve mexer de jeito nenhum (grupos fechados, contratos)?

- *Tipo:* lista · *Uso:* Datas bloqueadas.
- *Resposta:* 

**`dono.lim.autonomia`** — Como você quer começar: o agente só sugere, aplica com a sua aprovação em um clique, ou aplica sozinho dentro dos limites?

- *Tipo:* escolha · *Opções:* só sugere / aprovação em um clique / aplica sozinho · *Uso:* Nível de autonomia.
- *Resposta:* 


### K. Histórico e metas

**`dono.hist.ano_anterior`** — Você consegue exportar do PMS a ocupação e a receita diária dos últimos 24 meses? (é a base do ano anterior e da elasticidade)

- *Tipo:* sim_nao · *Uso:* Importação de histórico (KPIs ano anterior).
- *Resposta:* 

**`dono.hist.datas_marcantes`** — Quais datas dos últimos 2 anos foram muito boas ou muito ruins, e por quê?

- *Tipo:* tabela · *Colunas:* data, resultado, motivo · *Uso:* Calibração de eventos e contexto do agente.
- *Resposta:* 

**`dono.meta.objetivo`** — O que é sucesso para você nos próximos 6 meses: mais ocupação, diária maior, mais receita total ou menos dependência de OTA?

- *Tipo:* multipla · *Opções:* ocupação / diária média / receita total (RevPAR) / venda direta · *Uso:* Função-objetivo e foco do relatório.
- *Resposta:* 


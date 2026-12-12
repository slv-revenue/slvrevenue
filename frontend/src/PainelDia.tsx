import { useEffect, useState, type ReactNode } from "react";
import { api, brl, CurvaPonto, DetalheDia, pct, quandoFonte } from "./api";

const STATUS: Record<string, string> = {
  ok: "disponível",
  ausente: "sumiu da busca (a confirmar)",
  esgotado_confirmado: "esgotado",
  sem_dado: "sem coleta",
};
// Preços fora do padrão continuam na média; o alerta é só para revisão.
const ALERTA: Record<string, string> = {
  promo_pontual: "⚠ promoção pontual",
  atipico_proprio_nivel: "⚠ fora do nível normal do hotel",
  atipico_compset: "⚠ fora do padrão dos concorrentes",
};
// De onde veio o preço do concorrente quando o compset usa um site (ex.: Booking.com).
const ORIGEM: Record<string, (canal: string) => string> = {
  canal: (c) => `preço ${c}`,
  fator: (c) => `estimado (${c} ≈ menor preço × fator)`,
  menor_preco: (c) => `menor preço do Google (sem ${c})`,
};

export function PainelDia({ cli, hotelId, data, onFechar, onAlterado }: {
  cli: ReturnType<typeof api>; hotelId: string; data: string; onFechar: () => void; onAlterado?: () => void;
}) {
  const [det, setDet] = useState<DetalheDia | null>(null);
  const [curva, setCurva] = useState<CurvaPonto[]>([]);
  const [erro, setErro] = useState<string | null>(null);

  const [versao, setVersao] = useState(0);

  async function escolherCanal(canal: string | null) {
    try {
      await cli.escolherCanal(hotelId, canal);
      setVersao((v) => v + 1);
      onAlterado?.();
    } catch (e) {
      setErro(String((e as Error).message));
    }
  }

  useEffect(() => setDet(null), [hotelId, data]);

  useEffect(() => {
    setErro(null);
    cli.day(hotelId, data).then(setDet).catch((e) => setErro(String(e.message)));
    cli.history(hotelId, data).then((h) => setCurva(h.curva_compset)).catch(() => setCurva([]));
  }, [cli, hotelId, data, versao]);

  const titulo = new Date(`${data}T12:00`).toLocaleDateString("pt-BR", { weekday: "long", day: "numeric", month: "long" });

  return (
    <aside className="painel">
      <div className="painel-cab">
        <h2>{titulo}</h2>
        <button className="link" onClick={onFechar} aria-label="Fechar">✕</button>
      </div>
      {erro && <div className="erro">{erro}</div>}
      {!det ? <p>Carregando…</p> : (
        <>
          <div className="kpis">
            <Kpi rotulo="Minha tarifa" valor={brl(det.minha_tarifa)}
                 extra={det.minha_tarifa_fonte ? det.minha_tarifa_fonte.rotulo : undefined} />
            <Kpi rotulo="Compset ponderado" valor={brl(det.compset_media_ponderada)} extra={`mediana ${brl(det.compset_mediana)}`} />
            <Kpi rotulo="Diferença" valor={pct(det.diferenca_pct)} cls={det.posicao ?? ""} />
            <Kpi rotulo="Pickup 7 dias" valor={det.pickup?.pickup ?? "—"}
                 extra={det.pickup?.desvio_pct != null ? `${pct(det.pickup.desvio_pct)} vs. padrão (${det.pickup.padrao})` : undefined} />
          </div>

          <MinhaTarifa det={det} onEscolher={escolherCanal} />

          {det.eventos.length > 0 && (
            <div className="bloco">
              <h3>Eventos</h3>
              <ul>{det.eventos.map((e) => (
                <li key={e.nome}>{e.nome} <small>({e.categoria}{e.impacto_ocup_pct != null ? `, ocupação ${pct(e.impacto_ocup_pct)}` : ""})</small></li>
              ))}</ul>
            </div>
          )}

          {det.congresso && (
            <div className="bloco">
              <h3>Congresso</h3>
              <p><span className={`tag cn ${det.congresso.semana}`}>{det.congresso.rotulo}</span>{" "}
                <small>na semana</small></p>
              <p className="nota">{det.congresso.explicacao}</p>
              {(det.congresso.comissoes_dia > 0 || det.congresso.sessoes_deliberativas_dia > 0) && (
                <p className="nota">Neste dia: {plural(det.congresso.comissoes_dia, "reunião", "reuniões")} de comissão e{" "}
                  {plural(det.congresso.sessoes_deliberativas_dia, "sessão deliberativa", "sessões deliberativas")}.</p>
              )}
            </div>
          )}

          <div className="bloco">
            <h3>Concorrentes</h3>
            <table>
              <thead><tr><th>Hotel</th><th>Bruto</th><th>Normalizado</th><th>Peso</th><th>Situação</th></tr></thead>
              <tbody>
                {det.concorrentes.map((c) => (
                  <tr key={c.competitor_id} className={c.status !== "ok" ? "apagado" : c.alerta ? "com-alerta" : ""}>
                    <td>{c.nome}</td>
                    <td>{brl(c.preco_bruto)}
                      {c.origem_preco && det.canal_compset && <small className="origem"><br />{ORIGEM[c.origem_preco]?.(det.canal_compset) ?? c.origem_preco}</small>}</td>
                    <td>{brl(c.preco_normalizado)}</td>
                    <td>{c.peso_efetivo ? `${(c.peso_efetivo * 100).toFixed(0)}%` : "—"}</td>
                    <td>{STATUS[c.status] ?? c.status}{c.alerta && <> · <strong>{ALERTA[c.alerta] ?? c.alerta}</strong></>}
                      {c.coleta_dia && c.coleta_dia !== new Date().toLocaleDateString("sv-SE", { timeZone: "America/Sao_Paulo" }) &&
                        <small> · coleta {c.coleta_dia.slice(8)}/{c.coleta_dia.slice(5, 7)}</small>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {det.canal_compset && <p className="nota">O compset usa o preço de {det.canal_compset}: buscado em poucas
              datas por dia nos próximos 14 dias; nas demais, o menor preço do Google ajustado pelo fator
              aprendido de cada concorrente.</p>}
            <p className="nota">Normalizado para: {det.normalizacao.base} (café R$ {det.normalizacao.cafe_valor},
              não reembolsável −{det.normalizacao.nao_reembolsavel_desconto_pct}%).</p>
          </div>

          {curva.length > 1 && (
            <div className="bloco">
              <h3>Como o compset evoluiu para esta data</h3>
              <Curva pontos={curva} />
            </div>
          )}

          <div className="bloco">
            <h3>Decisão do agente</h3>
            <p className="nota">{det.justificativa ?? "O motor de decisão (etapa 2) vai mostrar aqui a tarifa sugerida e a justificativa."}</p>
          </div>
        </>
      )}
    </aside>
  );
}

const STATUS_PUBLICA: Record<string, string> = {
  ausente: "não apareceu no Google para esta data",
  esgotado_confirmado: "sem disponibilidade no Google",
  sem_site: "o site não apareceu no Google para esta data",
  sem_coleta: "data ainda sem busca por site (rodízio diário)",
};

function MinhaTarifa({ det, onEscolher }: { det: DetalheDia; onEscolher: (canal: string | null) => void }) {
  const f = det.fontes_minha_tarifa;
  const pub = f.publica;
  const sites = pub?.sites ?? [];
  const escolhido = f.canal_selecionado;
  return (
    <div className="bloco">
      <h3>De onde vem minha tarifa</h3>
      <table>
        <thead><tr><th>Fonte</th><th>Preço</th><th>Base mercado</th><th>Quando</th></tr></thead>
        <tbody>
          <tr className={f.channel_manager ? "" : "apagado"}>
            <td>{f.channel_manager?.fonte.rotulo ?? "Channel manager / CSV"}</td>
            <td>{brl(f.channel_manager?.preco ?? null)}</td>
            <td>{brl(f.channel_manager?.preco_base_mercado ?? null)}</td>
            <td>{f.channel_manager ? quandoFonte(f.channel_manager.fonte) : "sem dado"}</td>
          </tr>
          <tr className={pub && pub.status === "ok" ? "" : "apagado"}>
            <td>{pub?.fonte.rotulo ?? "Google Hotels (tarifa pública)"}</td>
            <td>{pub && pub.status !== "ok" ? STATUS_PUBLICA[pub.status] ?? pub.status : brl(pub?.preco ?? null)}</td>
            <td>{brl(pub?.preco_base_mercado ?? null)}</td>
            <td>{pub ? quandoFonte(pub.fonte)
                     : f.propriedade_mercado_vinculada ? "sem coleta" : "não configurada"}</td>
          </tr>
        </tbody>
      </table>
      {f.propriedade_mercado_vinculada && (
        <>
          <h4>Preço de cada site no Google</h4>
          {sites.length === 0 ? (
            <p className="nota">{pub?.status === "sem_coleta" || !pub ? "Esta data ainda não teve busca por site." : "Nenhum site com preço nesta busca."}</p>
          ) : (
            <table>
              <thead><tr><th>Site</th><th>Preço</th><th>Base mercado</th><th></th></tr></thead>
              <tbody>
                {sites.map((x) => {
                  const atual = !!escolhido && x.canal.toLowerCase().startsWith(escolhido.toLowerCase());
                  return (
                    <tr key={x.canal} className={atual ? "escolhido" : ""}>
                      <td>{x.canal}{x.oficial && <small> · oficial</small>}
                        {x.reembolsavel === false && <small> · não reembolsável</small>}
                        {x.inclui_cafe === true && <small> · com café</small>}</td>
                      <td>{brl(x.preco)}</td>
                      <td>{brl(x.preco_base_mercado)}</td>
                      <td>{atual ? <small>minha tarifa</small>
                        : <button className="link" onClick={() => onEscolher(x.canal)}>usar este</button>}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
          {pub?.menor_google && (
            <p className="nota">Menor preço do Google nesta data: {brl(pub.menor_google.preco)}{" "}
              {escolhido ? <button className="link" onClick={() => onEscolher(null)}>usar o menor preço</button>
                         : <small>(em uso como minha tarifa)</small>}</p>
          )}
        </>
      )}
      {f.publica_vs_cm_pct !== null && (
        <p className="nota">O que o hóspede vê no Google está{" "}
          {f.publica_vs_cm_pct === 0 ? "igual à" : `${pct(Math.abs(f.publica_vs_cm_pct), false)} ${f.publica_vs_cm_pct > 0 ? "acima da" : "abaixo da"}`}{" "}
          tarifa {f.channel_manager?.fonte.tipo === "csv" ? "do CSV" : f.channel_manager?.fonte.tipo === "escada" ? "calculada pela escada BAR" : "do channel manager"} (na base do mercado).</p>
      )}
      <p className="nota">A comparação com o compset usa {det.minha_tarifa_fonte?.rotulo ?? "a tarifa do hotel"}.
        {escolhido ? ` A tarifa pública usa o preço de ${escolhido} no Google, buscado em poucas datas por dia.`
                   : " A tarifa pública é o menor preço que o Google mostra para o hotel, de qualquer site."}
        {" "}Ocupação e pickup continuam vindo das reservas (channel manager ou CSV).</p>
    </div>
  );
}

function plural(n: number, um: string, varios: string) {
  return `${n} ${n === 1 ? um : varios}`;
}

function Kpi({ rotulo, valor, extra, cls }: { rotulo: string; valor: ReactNode; extra?: string; cls?: string }) {
  return (
    <div className={`kpi ${cls ?? ""}`}>
      <span>{rotulo}</span>
      <b>{valor}</b>
      {extra && <small>{extra}</small>}
    </div>
  );
}

function Curva({ pontos }: { pontos: CurvaPonto[] }) {
  const vals = pontos.filter((p) => p.media_ponderada !== null);
  if (vals.length < 2) return null;
  const W = 320, H = 90, P = 6;
  const ys = vals.map((p) => Number(p.media_ponderada));
  const xs = vals.map((p) => p.antecedencia);
  const [minY, maxY] = [Math.min(...ys), Math.max(...ys)];
  const [minX, maxX] = [Math.min(...xs), Math.max(...xs)];
  const sx = (x: number) => P + ((maxX - x) / Math.max(1, maxX - minX)) * (W - 2 * P);
  const sy = (y: number) => H - P - ((y - minY) / Math.max(1, maxY - minY)) * (H - 2 * P);
  const d = vals.map((p, i) => `${i ? "L" : "M"}${sx(p.antecedencia).toFixed(1)},${sy(Number(p.media_ponderada)).toFixed(1)}`).join(" ");
  return (
    <figure className="curva">
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label="Média do compset por antecedência">
        <path d={d} fill="none" stroke="currentColor" strokeWidth="2" />
      </svg>
      <figcaption>
        {maxX} dias antes: {brl(ys[0])} → {minX} dias antes: {brl(ys[ys.length - 1])}
      </figcaption>
    </figure>
  );
}

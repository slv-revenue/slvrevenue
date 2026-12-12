import { useEffect, useState, type ReactNode } from "react";
import { api, brl, CurvaPonto, DetalheDia, pct } from "./api";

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

export function PainelDia({ cli, hotelId, data, onFechar }: {
  cli: ReturnType<typeof api>; hotelId: string; data: string; onFechar: () => void;
}) {
  const [det, setDet] = useState<DetalheDia | null>(null);
  const [curva, setCurva] = useState<CurvaPonto[]>([]);
  const [erro, setErro] = useState<string | null>(null);

  useEffect(() => {
    setDet(null);
    setErro(null);
    cli.day(hotelId, data).then(setDet).catch((e) => setErro(String(e.message)));
    cli.history(hotelId, data).then((h) => setCurva(h.curva_compset)).catch(() => setCurva([]));
  }, [cli, hotelId, data]);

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
                 extra={det.minha_tarifa_base_mercado !== det.minha_tarifa ? `base mercado ${brl(det.minha_tarifa_base_mercado)}` : undefined} />
            <Kpi rotulo="Compset ponderado" valor={brl(det.compset_media_ponderada)} extra={`mediana ${brl(det.compset_mediana)}`} />
            <Kpi rotulo="Diferença" valor={pct(det.diferenca_pct)} cls={det.posicao ?? ""} />
            <Kpi rotulo="Pickup 7 dias" valor={det.pickup?.pickup ?? "—"}
                 extra={det.pickup?.desvio_pct != null ? `${pct(det.pickup.desvio_pct)} vs. padrão (${det.pickup.padrao})` : undefined} />
          </div>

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
                    <td>{brl(c.preco_bruto)}</td>
                    <td>{brl(c.preco_normalizado)}</td>
                    <td>{c.peso_efetivo ? `${(c.peso_efetivo * 100).toFixed(0)}%` : "—"}</td>
                    <td>{STATUS[c.status] ?? c.status}{c.alerta && <> · <strong>{ALERTA[c.alerta] ?? c.alerta}</strong></>}
                      {c.coleta_dia && c.coleta_dia !== new Date().toLocaleDateString("sv-SE", { timeZone: "America/Sao_Paulo" }) &&
                        <small> · coleta {c.coleta_dia.slice(8)}/{c.coleta_dia.slice(5, 7)}</small>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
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

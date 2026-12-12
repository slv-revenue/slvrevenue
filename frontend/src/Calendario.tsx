import { brl, descreverFonte, Dia, Mes, pct, SIGLA_FONTE } from "./api";

const SEMANA = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"];

interface Props {
  mes: Mes;
  hoje: string;
  selecionado: string | null;
  onSelecionar: (d: string) => void;
}

export function Calendario({ mes, hoje, selecionado, onSelecionar }: Props) {
  const vazios = mes.dias.length ? mes.dias[0].dia_semana : 0; // backend: seg=0
  return (
    <div className="grade" role="grid">
      {SEMANA.map((d) => <div key={d} className="cab">{d}</div>)}
      {Array.from({ length: vazios }).map((_, i) => <div key={`v${i}`} className="vazio" />)}
      {mes.dias.map((d) => (
        <Celula key={d.data} d={d} passado={d.data < hoje} hoje={d.data === hoje}
                selecionado={d.data === selecionado} onClick={() => onSelecionar(d.data)} />
      ))}
    </div>
  );
}

// "normal", "parcial" e "sem agenda" ficam só no detalhe do dia, para não poluir o calendário.
const CONGRESSO_NA_CELULA = new Set(["forte", "fraca", "esvaziada", "recesso"]);

function Celula({ d, passado, hoje, selecionado, onClick }: {
  d: Dia; passado: boolean; hoje: boolean; selecionado: boolean; onClick: () => void;
}) {
  const cls = ["dia", d.posicao ?? "sem-dado", passado && "passado", hoje && "hoje", selecionado && "sel"]
    .filter(Boolean).join(" ");
  const compressao = d.compset_indisponivel_pct >= 20;
  return (
    <button className={cls} onClick={onClick} title={`Clique para ver o detalhe de ${d.data}`}>
      <div className="topo">
        <span className="num">{Number(d.data.slice(8))}</span>
        {d.ocupacao_pct !== null && <span className="ocup">{Math.round(d.ocupacao_pct)}%</span>}
      </div>
      <div className="linha" title={d.minha_tarifa_fonte ? descreverFonte(d.minha_tarifa_fonte) : undefined}>
        <span>minha{d.minha_tarifa_fonte && (
          <small className={`fonte ${d.minha_tarifa_fonte.tipo}`}>{SIGLA_FONTE[d.minha_tarifa_fonte.tipo]}</small>
        )}</span>
        <b>{brl(d.minha_tarifa)}</b>
      </div>
      <div className="linha"><span>compset</span><b>{brl(d.compset_media_ponderada)}</b></div>
      {d.diferenca_pct !== null && <div className="dif">{pct(d.diferenca_pct)}</div>}
      <div className="sinais">
        {d.pickup_desvio_pct !== null && Math.abs(d.pickup_desvio_pct) >= 25 && (
          <span className={`tag ${d.pickup_desvio_pct > 0 ? "up" : "down"}`}>
            pickup {pct(d.pickup_desvio_pct)}
          </span>
        )}
        {compressao && <span className="tag alerta">{Math.round(d.compset_indisponivel_pct)}% esgotado</span>}
        {d.compset_alertas > 0 && (
          <span className="tag alerta" title="Há preço fora do padrão nesta data. Ele entra na média; confira no detalhe.">
            ⚠ preço atípico</span>
        )}
        {d.eventos.map((e) => <span key={e.nome} className={`tag ev ${e.categoria}`} title={e.nome}>{e.nome}</span>)}
        {d.congresso && d.dia_semana < 5 && CONGRESSO_NA_CELULA.has(d.congresso.semana) && (
          <span className={`tag cn ${d.congresso.semana}`} title={d.congresso.explicacao}>{d.congresso.rotulo}</span>
        )}
      </div>
    </button>
  );
}

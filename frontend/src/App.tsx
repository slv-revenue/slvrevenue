import { useEffect, useMemo, useState } from "react";
import { api, ApiError, Hotel, Mes } from "./api";
import { Calendario } from "./Calendario";
import { PainelDia } from "./PainelDia";

const hojeISO = () => new Date().toLocaleDateString("sv-SE", { timeZone: "America/Sao_Paulo" });

export function App() {
  const [token, setToken] = useState(() => localStorage.getItem("rm_token") ?? "");
  const [entrada, setEntrada] = useState("");
  const [usuario, setUsuario] = useState<{ nome: string; papel: string } | null>(null);
  const [hoteis, setHoteis] = useState<Hotel[]>([]);
  const [hotelId, setHotelId] = useState<string>("");
  const [mes, setMes] = useState(() => hojeISO().slice(0, 7));
  const [dados, setDados] = useState<Mes | null>(null);
  const [diaSel, setDiaSel] = useState<string | null>(null);
  const [erro, setErro] = useState<string | null>(null);
  const [carregando, setCarregando] = useState(false);
  const [versao, setVersao] = useState(0);
  const cli = useMemo(() => api(token), [token]);

  useEffect(() => {
    if (!token) return;
    cli.me()
      .then((u) => {
        setUsuario(u);
        return cli.hotels();
      })
      .then((hs) => {
        setHoteis(hs);
        setHotelId((atual) => atual || hs[0]?.id || "");
      })
      .catch((e) => {
        if (e instanceof ApiError && e.status === 401) sair();
        setErro(String(e.message));
      });
  }, [cli]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!hotelId) return;
    setCarregando(true);
    setErro(null);
    cli.month(hotelId, mes)
      .then(setDados)
      .catch((e) => setErro(String(e.message)))
      .finally(() => setCarregando(false));
  }, [cli, hotelId, mes, versao]);

  function sair() {
    localStorage.removeItem("rm_token");
    setToken("");
    setUsuario(null);
    setHoteis([]);
    setDados(null);
  }

  function mudarMes(delta: number) {
    const [a, m] = mes.split("-").map(Number);
    const d = new Date(a, m - 1 + delta, 1);
    setMes(`${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`);
    setDiaSel(null);
  }

  if (!token) {
    return (
      <main className="login">
        <h1>Agente de RM</h1>
        <p>Informe o seu token de acesso.</p>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            localStorage.setItem("rm_token", entrada.trim());
            setToken(entrada.trim());
          }}
        >
          <input value={entrada} onChange={(e) => setEntrada(e.target.value)} placeholder="rm_..." autoFocus />
          <button type="submit" disabled={!entrada.trim()}>Entrar</button>
        </form>
      </main>
    );
  }

  const hotel = hoteis.find((h) => h.id === hotelId);
  const nomeMes = new Date(`${mes}-15`).toLocaleDateString("pt-BR", { month: "long", year: "numeric" });

  return (
    <div className="app">
      <header>
        <div className="marca">Agente de RM <span>Inteligência de Preço</span></div>
        <div className="controles">
          <select value={hotelId} onChange={(e) => { setHotelId(e.target.value); setDiaSel(null); }}>
            {hoteis.map((h) => <option key={h.id} value={h.id}>{h.nome}</option>)}
          </select>
          <div className="nav-mes">
            <button onClick={() => mudarMes(-1)} aria-label="Mês anterior">‹</button>
            <strong>{nomeMes}</strong>
            <button onClick={() => mudarMes(1)} aria-label="Próximo mês">›</button>
          </div>
          <span className="usuario">{usuario?.nome} · {usuario?.papel}</span>
          <button className="link" onClick={sair}>sair</button>
        </div>
      </header>
      {erro && <div className="erro">{erro}</div>}
      <section className="conteudo">
        <div className="calendario-wrap">
          <Legenda tolerancia={dados?.tolerancia_pct ?? hotel?.tolerancia_calendario_pct ?? 5} />
          {carregando && !dados ? <p>Carregando…</p> : dados && (
            <Calendario mes={dados} hoje={hojeISO()} selecionado={diaSel} onSelecionar={setDiaSel} />
          )}
        </div>
        {diaSel && hotelId && <PainelDia cli={cli} hotelId={hotelId} data={diaSel} onFechar={() => setDiaSel(null)}
                                          onAlterado={() => setVersao((v) => v + 1)} />}
      </section>
    </div>
  );
}

function Legenda({ tolerancia }: { tolerancia: number }) {
  return (
    <div className="legenda">
      <span><i className="sw mais_caro" /> mais caro que o compset (&gt; +{tolerancia}%)</span>
      <span><i className="sw alinhado" /> alinhado (±{tolerancia}%)</span>
      <span><i className="sw mais_barato" /> mais barato (&lt; −{tolerancia}%)</span>
      <span className="nota">Comparação na base do mercado: com café, reembolsável, com taxas.</span>
    </div>
  );
}

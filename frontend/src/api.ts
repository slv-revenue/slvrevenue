export type Num = string | number | null;

export interface Hotel {
  id: string;
  nome: string;
  quartos: number;
  tolerancia_calendario_pct: number;
}

export interface Evento {
  nome: string;
  categoria: string;
  impacto_ocup_pct: number | null;
  fonte?: string;
}

export interface CongressoDia {
  semana: "forte" | "normal" | "fraca" | "esvaziada" | "recesso" | "parcial" | "sem_agenda";
  rotulo: string;
  explicacao: string;
  comissoes_dia: number;
  sessoes_deliberativas_dia: number;
}

export interface FontePreco {
  tipo: "google_hotels" | "channel_manager" | "csv" | "escada";
  rotulo: string;
  em: string | null; // quando foi coletado/lido
  coleta_dia: string | null;
}

export interface PrecoSite {
  canal: string;
  preco: Num;
  preco_base_mercado: Num;
  quarto: string | null;
  inclui_cafe: boolean | null;
  reembolsavel: boolean | null;
  oficial: boolean;
}

export interface TarifaPublica {
  preco: Num;
  preco_base_mercado: Num;
  status: string; // ok | sem_site | sem_coleta | ausente | esgotado_confirmado
  canal: string | null; // site escolhido (ex.: Booking.com); nulo = menor preço do Google
  fonte: FontePreco;
  // só no detalhe do dia
  menor_google?: { preco: Num; preco_base_mercado: Num; status: string; fonte: FontePreco } | null;
  sites?: PrecoSite[];
}

export interface Dia {
  data: string;
  dia_semana: number;
  minha_tarifa: Num;
  minha_tarifa_base_mercado: Num;
  minha_tarifa_fonte: FontePreco | null;
  tarifa_publica: TarifaPublica | null;
  publica_vs_cm_pct: number | null;
  tarifa_sugerida: Num;
  tarifa_aplicada: Num;
  compset_media_ponderada: Num;
  compset_mediana: Num;
  compset_n: number;
  compset_indisponivel_pct: number;
  compset_alertas: number;
  posicao: "mais_caro" | "alinhado" | "mais_barato" | null;
  diferenca_pct: number | null;
  ocupacao_pct: number | null;
  quartos_vendidos: number | null;
  pickup_7d: number | null;
  pickup_desvio_pct: number | null;
  eventos: Evento[];
  congresso: CongressoDia | null;
}

export interface Mes {
  ano: number;
  mes: number;
  tolerancia_pct: number;
  dias: Dia[];
}

export interface Concorrente {
  competitor_id: string;
  nome: string;
  preco_bruto: Num;
  preco_normalizado: Num;
  status: string;
  alerta: string | null; // preço fora do padrão; continua na média
  origem_preco?: "canal" | "fator" | "menor_preco" | null; // com canal do compset escolhido
  peso_efetivo: number;
  coleta_dia: string | null;
}

export interface DetalheDia {
  data: string;
  minha_tarifa: Num;
  minha_tarifa_base_mercado: Num;
  minha_tarifa_fonte: FontePreco | null;
  fontes_minha_tarifa: {
    channel_manager: { preco: Num; preco_base_mercado: Num; fonte: FontePreco } | null;
    publica: TarifaPublica | null;
    publica_vs_cm_pct: number | null;
    propriedade_mercado_vinculada: boolean;
    canal_selecionado: string | null;
  };
  posicao: Dia["posicao"];
  diferenca_pct: number | null;
  compset_media_ponderada: Num;
  compset_mediana: Num;
  compset_indisponivel_pct: number;
  compset_alertas: number;
  canal_compset?: string | null; // site cujo preço vale para o compset (vazio = menor preço do Google)
  concorrentes: Concorrente[];
  pickup: { pickup: number | null; padrao: number | null; desvio_pct: number | null; vendidos: number | null;
            disponiveis: number | null; amostras: number } | null;
  eventos: Evento[];
  congresso: CongressoDia | null;
  justificativa: string | null;
  normalizacao: { base: string; cafe_valor: Num; nao_reembolsavel_desconto_pct: number };
}

export interface CurvaPonto {
  coleta_dia: string;
  antecedencia: number;
  media_ponderada: Num;
  n: number;
  indisponiveis: string[];
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

export function api(token: string) {
  async function get<T>(path: string): Promise<T> {
    const r = await fetch(`/api${path}`, { headers: { Authorization: `Bearer ${token}` } });
    if (!r.ok) {
      const body = await r.json().catch(() => ({}));
      throw new ApiError(r.status, body.detail ?? r.statusText);
    }
    return r.json() as Promise<T>;
  }
  async function put<T>(path: string, body: unknown): Promise<T> {
    const r = await fetch(`/api${path}`, {
      method: "PUT",
      headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!r.ok) {
      const b = await r.json().catch(() => ({}));
      throw new ApiError(r.status, typeof b.detail === "string" ? b.detail : r.statusText);
    }
    return r.json() as Promise<T>;
  }
  return {
    escolherCanal: (hotelId: string, canal: string | null) =>
      put<{ canal: string | null }>(`/hotels/${hotelId}/public-rate/channel`, { canal }),
    me: () => get<{ nome: string; papel: string }>("/me"),
    hotels: () => get<Hotel[]>("/hotels"),
    month: (hotelId: string, mes: string) => get<Mes>(`/hotels/${hotelId}/calendar?mes=${mes}`),
    day: (hotelId: string, d: string) => get<DetalheDia>(`/hotels/${hotelId}/calendar/${d}`),
    history: (hotelId: string, d: string) =>
      get<{ curva_compset: CurvaPonto[] }>(`/hotels/${hotelId}/market/history/${d}`),
  };
}

export const brl = (v: Num) =>
  v === null || v === undefined
    ? "—"
    : Number(v).toLocaleString("pt-BR", { style: "currency", currency: "BRL", maximumFractionDigits: 0 });

export const pct = (v: number | null, sinal = true) =>
  v === null || v === undefined ? "—" : `${sinal && v > 0 ? "+" : ""}${v.toLocaleString("pt-BR")}%`;

export const SIGLA_FONTE: Record<FontePreco["tipo"], string> = {
  google_hotels: "G",
  channel_manager: "CM",
  csv: "CSV",
  escada: "BAR",
};

/** "coletado em 12/12 às 06:10" (ou só a data, se não houver horário) */
export function quandoFonte(f: FontePreco): string {
  const verbo = f.tipo === "google_hotels" ? "coletado" : f.tipo === "escada" ? "calculado" : "lido";
  if (f.em) {
    const d = new Date(f.em);
    const dia = d.toLocaleDateString("pt-BR", { day: "2-digit", month: "2-digit", timeZone: "America/Sao_Paulo" });
    const hora = d.toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit", timeZone: "America/Sao_Paulo" });
    return `${verbo} em ${dia} às ${hora}`;
  }
  if (f.coleta_dia) return `${verbo} em ${f.coleta_dia.slice(8)}/${f.coleta_dia.slice(5, 7)}`;
  return "";
}

/** "Google Hotels (via SerpApi), coletado em 12/12 às 06:10" */
export function descreverFonte(f: FontePreco | null): string {
  if (!f) return "sem fonte";
  const q = quandoFonte(f);
  return q ? `${f.rotulo}, ${q}` : f.rotulo;
}

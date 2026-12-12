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

export interface Dia {
  data: string;
  dia_semana: number;
  minha_tarifa: Num;
  minha_tarifa_base_mercado: Num;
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
  peso_efetivo: number;
  coleta_dia: string | null;
}

export interface DetalheDia {
  data: string;
  minha_tarifa: Num;
  minha_tarifa_base_mercado: Num;
  posicao: Dia["posicao"];
  diferenca_pct: number | null;
  compset_media_ponderada: Num;
  compset_mediana: Num;
  compset_indisponivel_pct: number;
  compset_alertas: number;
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
  return {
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

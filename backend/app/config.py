from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuração via variáveis de ambiente (ou .env). Nenhuma chave fica no código."""

    model_config = SettingsConfigDict(env_file=".env", env_prefix="RM_", extra="ignore")

    # Banco: a aplicação conecta com um papel SEM superusuário, para o RLS valer.
    database_url: str = "postgresql+psycopg://rm_app:rm_app@localhost:5432/agente_rm"
    # Usado só por migrações/administração (cria papéis, políticas).
    database_admin_url: str = "postgresql+psycopg://postgres@localhost:5432/agente_rm"

    serpapi_key: str = ""
    serpapi_base_url: str = "https://serpapi.com/search.json"
    serpapi_timeout_s: float = 60.0
    # Provedor de tarifas: "serpapi" (real) ou "replay" (respostas gravadas; testes/demonstração).
    rate_provider: str = "serpapi"
    replay_dir: str = "tests/fixtures/serpapi"

    # Orçamento de buscas (mensal, global). O planejador nunca ultrapassa.
    search_budget_month: int = 1000
    # Reserva do orçamento para confirmações de "esgotado" e calibração.
    search_budget_reserve_pct: float = 0.15

    # Parâmetros de busca do Google Hotels
    gl: str = "br"
    hl: str = "pt-br"
    currency: str = "BRL"
    adults: int = 2
    # Price Calendar: dias à frente cobertos por uma busca (start_date = hoje, end_date = hoje + N)
    calendar_dias: int = 90
    # Preço por site (ex.: Booking.com) do próprio hotel: busca de detalhe do Google Hotels,
    # 1 busca por data. Quantas datas por dia e até quantos dias à frente (rodízio).
    canal_proprio_datas_dia: int = 7
    canal_proprio_horizonte: int = 14
    # preço de um site para os concorrentes (city.canal_compset): datas por concorrente por dia,
    # em rodízio nos próximos N dias; nas demais datas, menor preço × fator aprendido
    canal_compset_datas_dia: int = 5
    canal_compset_horizonte: int = 14

    # Eventos via SerpApi: desligado por padrão (minimização de buscas).
    serpapi_events_enabled: bool = False

    # Agenda do Congresso (dados abertos da Câmara e do Senado, gratuitos). Coletada todo dia.
    congresso_enabled: bool = True
    camara_base_url: str = "https://dadosabertos.camara.leg.br/api/v2"
    senado_base_url: str = "https://legis.senado.leg.br/dadosabertos"
    legislativo_timeout_s: float = 60.0
    congresso_dias_atras: int = 7
    congresso_dias_frente: int = 60

    default_timezone: str = "America/Sao_Paulo"


@lru_cache
def get_settings() -> Settings:
    return Settings()

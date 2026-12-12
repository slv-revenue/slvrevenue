from app.config import Settings
from app.integrations.rates.base import RateParser, RateSource
from app.integrations.rates.serpapi import SerpApiParser, SerpApiRateSource
from app.integrations.rates.simulated import ReplayRateSource, SimulatedRateSource


def build_rate_source(settings: Settings) -> RateSource:
    if settings.rate_provider == "serpapi":
        return SerpApiRateSource(settings.serpapi_key, settings.serpapi_base_url, settings.serpapi_timeout_s)
    if settings.rate_provider == "replay":
        return ReplayRateSource(settings.replay_dir)
    if settings.rate_provider == "simulated":
        return SimulatedRateSource()
    raise ValueError(f"rate_provider desconhecido: {settings.rate_provider}")


def parser_for(provider: str) -> RateParser:
    # Simulado e replay usam o formato da SerpApi.
    return SerpApiParser()

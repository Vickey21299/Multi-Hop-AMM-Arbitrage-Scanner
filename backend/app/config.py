"""All runtime configuration comes from environment variables / backend/.env."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BACKEND_DIR / ".env", env_file_encoding="utf-8", extra="ignore")

    # RPC / chain
    rpc_url: str = "https://ethereum-rpc.publicnode.com"
    chain_id: int = 1
    rpc_batch_size: int = 100
    rpc_timeout_s: float = 30.0
    rpc_max_concurrency: int = 2
    multicall_address: str = "0xcA11bde05977b3631167028862bE2a173976CA11"  # Multicall3 (same on most EVM chains)
    multicall_chunk: int = 300

    # data
    data_source: str = "cache"  # onchain | synthetic | cache
    pool_cache_path: str = "data/pools_cache.json"
    tokens_file: str = "data/tokens_ethereum.json"
    dexes_file: str = "data/dexes_ethereum.json"
    min_tvl_eth: float = 1.0

    # solver
    max_hops: int = 4
    base_tokens: str = "WETH,USDC,USDT,DAI,WBTC"
    fee_multiplier: float = 1.0
    min_profit_eth: float = 0.0
    gas_price_gwei: float = 10.0
    gas_per_hop: int = 100_000
    naive_max_pools: int = 1500
    watchlist_max: int = 3_000_000
    max_results: int = 200

    # synthetic
    synthetic_pools: int = 500
    synthetic_seed: int = 42
    synthetic_noise: float = 0.003

    # optional LLM intelligence layer (provider-agnostic)
    ai_enabled: bool = True
    llm_provider: str = "ollama"  # ollama | anthropic | gemini
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen3.5:2b"
    ollama_think: bool = False
    ollama_timeout_s: float = 180.0
    ollama_num_ctx: int = 16384  # context window; Ollama's small default truncates long JSON answers
    ollama_num_predict: int = -1  # max output tokens (-1 = until done)
    gemini_api_key: str | None = None
    gemini_model: str | None = None
    anthropic_model: str = "claude-opus-5-5"
    anthropic_api_key: str | None = None  # optional; otherwise ANTHROPIC_API_KEY env or `ant auth login`
    ai_effort: str = "medium"
    ai_max_candidates: int = 10
    ai_max_tool_turns: int = 8
    ai_timeout_s: float = 120.0

    # server
    host: str = "127.0.0.1"
    port: int = 8000
    cors_origins: str = "http://localhost:5173"
    cors_origin_regex: str = r"^http://(localhost|127\.0\.0\.1)(:\d+)?$"  # any local dev port (5173, 5174, ...)
    log_level: str = "INFO"

    def path(self, p: str) -> Path:
        q = Path(p)
        return q if q.is_absolute() else BACKEND_DIR / q

    @property
    def base_token_list(self) -> list[str]:
        return [t.strip() for t in self.base_tokens.split(",") if t.strip()]

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def public_dict(self) -> dict:
        """Settings safe to expose to the UI (RPC URL may carry an API key -> hidden)."""
        d = self.model_dump()
        d.pop("rpc_url", None)
        d.pop("anthropic_api_key", None)
        d.pop("gemini_api_key", None)
        return d


@lru_cache
def get_settings() -> Settings:
    return Settings()

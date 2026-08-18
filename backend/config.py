from __future__ import annotations
from pydantic import Field
from pydantic_settings import BaseSettings
from functools import lru_cache

class Settings(BaseSettings):
    es_host: str = ''
    es_api_key: str = ''
    census_population_index: str = 'census_population'
    anthropic_api_key: str = ''
    redis_url: str = 'redis://localhost:6379'
    wp_site_url: str = Field(default='https://example.com', alias='WP_SITE_URL')
    session_secret: str = ''
    wp_jwt_secret: str = Field(default='', alias='WP_JWT_SECRET')
    wp_jwt_algorithm: str = Field(default='HS256', alias='WP_JWT_ALGORITHM')
    allowed_origins: str = Field(default='https://example.com', alias='ALLOWED_ORIGINS')
    max_query_length: int = 500
    max_results_size: int = 50
    request_timeout_seconds: int = 30
    watchdog_progress_seconds: float = 30.0
    watchdog_abort_seconds: float = 90.0
    number_grounding_gate_enabled: bool = True
    sentence_number_gate_enabled: bool = False
    internal_user_ids: str = Field(default='0', alias='INTERNAL_USER_IDS')

    @property
    def internal_user_id_set(self) -> set[int]:
        try:
            return {int(u) for u in self.internal_user_ids.split(',') if u.strip()}
        except ValueError:
            return {0}
    dev_mode: bool = False
    rate_limit_per_minute: int = 20
    rate_limit_per_hour: int = 100
    plan_daily_limits: str = Field(default='{"1001": 10, "1002": -1, "1003": -1}', alias='PLAN_DAILY_LIMITS')
    plan_daily_limit_default: int = Field(default=-1, alias='PLAN_DAILY_LIMIT_DEFAULT')
    cost_budget_per_session_usd: float = 5.0
    auth_cache_ttl: int = 300
    query_cache_ttl: int = 600
    database_url: str = 'sqlite+aiosqlite:///data/chatbot.db'
    openai_api_key: str = ''
    admin_api_key: str = ''
    slack_bot_token: str = ''
    slack_channel_id: str = ''
    slack_digest_channel_id: str = ''
    dossier_enabled: bool = Field(default=False, alias='DOSSIER_ENABLED')
    followup_suggestions_enabled: bool = Field(default=True, alias='FOLLOWUP_SUGGESTIONS_ENABLED')
    llm_chips_enabled: bool = Field(default=True, alias='LLM_CHIPS_ENABLED')
    single_county_snapshot_enabled: bool = Field(default=False, alias='SINGLE_COUNTY_SNAPSHOT_ENABLED')
    deterministic_ranking_enabled: bool = Field(default=True, alias='DETERMINISTIC_RANKING_ENABLED')
    saved_items_enabled: bool = Field(default=True, alias='SAVED_ITEMS_ENABLED')
    drill_down_enabled: bool = Field(default=False, alias='DRILL_DOWN_ENABLED')
    comp_engine_county_mode: bool = Field(default=True, alias='COMP_ENGINE_COUNTY_MODE')
    health_alert_slack_webhook: str = Field(default='', alias='HEALTH_ALERT_SLACK_WEBHOOK')
    default_daily_property_report_limit: int = Field(default=-1, alias='DEFAULT_DAILY_PROPERTY_REPORT_LIMIT')
    default_daily_comp_search_limit: int = Field(default=-1, alias='DEFAULT_DAILY_COMP_SEARCH_LIMIT')
    upgrade_url: str = Field(default='https://example.com/product/subscriptions/', alias='UPGRADE_URL')
    model_config = {'env_file': '.env', 'env_file_encoding': 'utf-8'}

    @property
    def allowed_origins_list(self) -> list[str]:
        return [o.strip() for o in self.allowed_origins.split(',')]

@lru_cache
def get_settings() -> Settings:
    return Settings()

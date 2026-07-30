from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    openai_api_base: str = "https://api.openai.com"
    marginguard_telemetry_enabled: bool = False
    marginguard_hosted_api_key: str = ""
    database_url: str = "sqlite:///./marginguard.db"
    marginguard_budgets_file: str = "budgets.yaml"
    marginguard_customers_file: str = "customers.yaml"
    marginguard_loop_threshold: int = 4
    marginguard_loop_window_seconds: int = 300
    marginguard_duplicate_window_seconds: int = 60
    marginguard_duplicate_block_enabled: bool = False
    marginguard_hosted_api_base: str = "https://api.marginguard.dev"
    marginguard_telemetry_interval_seconds: int = 30
    marginguard_output_limits_file: str = "output_limits.yaml"
    marginguard_routing_file: str = "routing.yaml"


settings = Settings()

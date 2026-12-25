from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    port: int = 8000
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-120b"
    mongodb_uri: str = ""
    tms_base_url: str = "https://d2fx6o52qv8n2b.cloudfront.net"
    tms_api_key: str = ""
    enable_eval_endpoints: bool = True
    reminder_delay_minutes: int = 15
    enable_ndr_polling: bool = False
    ndr_poll_interval_seconds: int = 60
    phone_hash_secret: str = ""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()

from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import SecretStr


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Required PostgreSQL database URLs (must be provided via .env or environment variables)
    database_url: SecretStr
    test_database_url: SecretStr

    secret_key: SecretStr
    algorithm: str = "HS256"
    access_token_expire_minutes: int = 20

    # File Attachment settings
    upload_dir: str = "media/attachments"
    max_file_size_bytes: int = 15 * 1024 * 1024  # 15 MB


settings = Settings()

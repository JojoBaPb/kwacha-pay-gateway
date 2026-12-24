from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """
    Holds application settings. Every value can be overridden with an
    environment variable or a .env file.
    """

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # -------------------------------
    # General
    # -------------------------------
    environment: str = "development"  # "development" or "production"
    base_url: str = "http://localhost:8000"

    # -------------------------------
    # Database
    # -------------------------------
    database_url: str = "sqlite+aiosqlite:///./kwacha_pay.db"  # Local default, no setup needed
    sql_echo: bool = False  # Log every SQL query (debugging only)

    # -------------------------------
    # Logging
    # -------------------------------
    log_level: str = "INFO"
    log_json: bool = False

    def check_safe(self) -> None:
        """Refuses to start in production with development defaults."""
        if self.environment == "production" and self.database_url.startswith("sqlite"):
            raise RuntimeError("Production must use PostgreSQL, not SQLite (set DATABASE_URL)")


# Create a single, reusable instance of the settings
settings = Settings()

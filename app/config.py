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

    # -------------------------------
    # Security
    # -------------------------------
    admin_token: str = "dev-admin-token"  # Protects /v1/admin (change in production)
    secret_pepper: str = "dev-only-change-me"  # Mixed into every key fingerprint, never change it

    # -------------------------------
    # Merchants
    # -------------------------------
    default_fee_basis_points: int = 250  # 2.5% per successful payment

    # -------------------------------
    # Mobile-money providers
    # -------------------------------
    provider_mode: str = "simulator"  # "simulator" or "mtn_sandbox"
    simulator_approval_seconds: int = 3  # How long the simulated customer takes to approve
    worker_interval_seconds: float = 1.0  # How often the worker looks for work

    # MTN MoMo sandbox (momodeveloper.mtn.com). Only used when PROVIDER_MODE=mtn_sandbox.
    mtn_base_url: str = "https://sandbox.momodeveloper.mtn.com"
    mtn_subscription_key: str = ""
    mtn_api_user: str = ""
    mtn_api_key: str = ""
    mtn_target_environment: str = "sandbox"
    mtn_currency: str = "EUR"  # The MTN sandbox only accepts EUR

    def check_safe(self) -> None:
        """Refuses to start in production with development defaults."""
        if self.environment != "production":
            return
        if self.database_url.startswith("sqlite"):
            raise RuntimeError("Production must use PostgreSQL, not SQLite (set DATABASE_URL)")
        if self.admin_token == "dev-admin-token" or self.secret_pepper == "dev-only-change-me":
            raise RuntimeError("Set ADMIN_TOKEN and SECRET_PEPPER to real secrets in production")


# Create a single, reusable instance of the settings
settings = Settings()

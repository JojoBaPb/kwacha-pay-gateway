from datetime import date
from decimal import Decimal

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
    metrics_token: str = "dev-metrics-token"  # Prometheus sends this to read /metrics
    # Fernet keys for personal data at rest. First key encrypts; older keys still decrypt
    # (rotation). Generate one with: python -c "from app.crypto import new_key; print(new_key())"
    data_encryption_keys: list[str] = ["l19FFVXsc0n2QEAbWX7sskLnAW50q4n8Ztodx1BlfPk="]  # DEV ONLY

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
    worker_metrics_port: int = 9100  # The worker's own /metrics (0 = off)

    # MTN MoMo sandbox (momodeveloper.mtn.com). Only used when PROVIDER_MODE=mtn_sandbox.
    mtn_base_url: str = "https://sandbox.momodeveloper.mtn.com"
    mtn_subscription_key: str = ""
    mtn_api_user: str = ""
    mtn_api_key: str = ""
    mtn_target_environment: str = "sandbox"
    mtn_currency: str = "EUR"  # The MTN sandbox only accepts EUR

    # -------------------------------
    # Compliance (re-check every figure against current BoZ/FIC rules before real use)
    # -------------------------------
    payer_daily_limit_ngwee: int = 2_000_000  # K20,000: Tier 1 wallet daily limit (BoZ 2020)
    aml_threshold_usd: int = 10_000  # FIC SI 53/2022 reporting threshold
    usd_to_zmw_rate: Decimal = Decimal("26.00")  # Update daily from the Bank of Zambia rate
    record_retention_years: int = 10  # FIC + E-Money Directive 40

    # -------------------------------
    # Settlement (BoZ E-Money Directive 31: pay merchants within 2 business days)
    # -------------------------------
    settlement_business_days: int = 2
    # Zambian public holidays. CONFIRM EACH YEAR against the Government Gazette:
    # the President can declare extra days, and sources disagree on some dates.
    public_holidays: list[date] = [
        date(2026, 1, 1),  # New Year's Day
        date(2026, 3, 9),  # Women's Day (8 March is a Sunday)
        date(2026, 3, 12),  # Youth Day
        date(2026, 4, 3),  # Good Friday
        date(2026, 4, 4),  # Holy Saturday
        date(2026, 4, 6),  # Easter Monday
        date(2026, 4, 28),  # Kenneth Kaunda Day
        date(2026, 5, 1),  # Labour Day
        date(2026, 5, 25),  # Africa Freedom Day
        date(2026, 7, 6),  # Heroes' Day
        date(2026, 7, 7),  # Unity Day
        date(2026, 8, 3),  # Farmers' Day
        date(2026, 8, 13),  # General Election Day (one-off)
        date(2026, 10, 19),  # National Day of Prayer (18 October is a Sunday)
        date(2026, 10, 24),  # Independence Day
        date(2026, 12, 25),  # Christmas Day
    ]

    def check_safe(self) -> None:
        """Refuses to start in production with development defaults."""
        if self.environment != "production":
            return
        if self.database_url.startswith("sqlite"):
            raise RuntimeError("Production must use PostgreSQL, not SQLite (set DATABASE_URL)")
        if self.admin_token == "dev-admin-token" or self.secret_pepper == "dev-only-change-me":
            raise RuntimeError("Set ADMIN_TOKEN and SECRET_PEPPER to real secrets in production")
        if self.metrics_token == "dev-metrics-token":
            raise RuntimeError("Set METRICS_TOKEN to a real secret in production")
        if "l19FFVXsc0n2QEAbWX7sskLnAW50q4n8Ztodx1BlfPk=" in self.data_encryption_keys:
            raise RuntimeError("Set DATA_ENCRYPTION_KEYS to your own key in production")


# Create a single, reusable instance of the settings
settings = Settings()

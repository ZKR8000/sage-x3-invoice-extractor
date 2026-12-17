"""Settings, from environment variables prefixed with EXTRACTOR_ (or a .env file)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from invoice_extractor.llm.costs import Price


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="EXTRACTOR_", env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./data/extractor.db"
    storage_dir: Path = Path("./data/files")

    reader: Literal["claude", "replay"] = "replay"
    """claude: the Claude API (needs an API key). replay: recorded answers, for tests and demos."""
    anthropic_api_key: SecretStr | None = None
    recordings_dir: Path = Path("evaluation/recordings")
    primary_model: str = "claude-haiku-5-5"
    strong_model: str = "claude-sonnet-5-5"
    model_prices: dict[str, tuple[Decimal, Decimal]] = Field(
        default_factory=lambda: {
            "claude-haiku-5-5": (Decimal("0.10"), Decimal("0.50")),
            "claude-sonnet-5-5": (Decimal("2"), Decimal("10")),
        }
    )
    """US dollars per million input and output tokens. Set them from your own price list."""
    daily_budget_usd: Decimal = Decimal("5")
    """Above this spend in a UTC day, documents wait for the next day instead of being read."""

    max_file_mb: int = 10
    max_pages: int = 20
    retention_days: int = 90
    max_attempts: int = 5
    worker_poll_seconds: float = 2.0

    hub_invoices_url: str | None = None
    """For example http://localhost:8080/api/v1/invoices. Unset: invoices stay ready to download."""
    hub_token_url: str | None = None
    hub_client_id: str = "invoice-extractor"
    hub_client_secret: SecretStr | None = None

    auth: Literal["oidc", "disabled"] = "oidc"
    oidc_issuer: str = "http://localhost:8180/realms/invoice-hub"
    oidc_jwks_url: str = "http://localhost:8180/realms/invoice-hub/protocol/openid-connect/certs"
    review_username: str = "reviewer"
    review_password: SecretStr | None = None
    """Password of the review pages (HTTP Basic). Unset: the review pages are closed."""
    secret_key: SecretStr = SecretStr("change-me")
    """Signs the forms of the review pages (CSRF)."""

    @model_validator(mode="after")
    def _consistent(self) -> Settings:
        if self.reader == "claude" and self.anthropic_api_key is None:
            raise ValueError("EXTRACTOR_ANTHROPIC_API_KEY is required with EXTRACTOR_READER=claude")
        if self.review_password is not None and self.secret_key.get_secret_value() == "change-me":
            raise ValueError("Set EXTRACTOR_SECRET_KEY to a random value to open the review pages")
        if self.reader == "claude" and self.auth == "disabled":
            raise ValueError("Anyone could spend the API budget: keep EXTRACTOR_AUTH=oidc")
        if self.hub_invoices_url and not (self.hub_token_url and self.hub_client_secret):
            raise ValueError(
                "The hub needs EXTRACTOR_HUB_TOKEN_URL and EXTRACTOR_HUB_CLIENT_SECRET"
            )
        return self

    def prices(self) -> dict[str, Price]:
        return {model: Price(i, o) for model, (i, o) in self.model_prices.items()}

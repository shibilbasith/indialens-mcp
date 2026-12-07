"""Settings, read from environment variables (and an optional .env file).

No dotenv dependency: the small parser below handles the KEY=value lines we need.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# data.gov.in resource ids. Both use the same free data.gov.in API key.
# Mandi: "Current Daily Price of Various Commodities from Various Markets (Mandi)", latest day only.
MANDI_RESOURCE_ID = "9ef84268-d588-465a-a308-a864a43d0070"
# AQI: "Real time Air Quality Index from various locations" (CPCB), hourly, no history.
AQI_RESOURCE_ID = "3b01bcb8-0b14-4abf-b6f2-c1bfd384ba69"

# Identify the client generically; never put a personal email in a User-Agent.
DEFAULT_USER_AGENT = "indialens-mcp/0.1 (open-source MCP server)"


def _load_dotenv(path: Path) -> None:
    """Load KEY=value lines into os.environ without overriding real environment variables."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


@dataclass(frozen=True)
class Settings:
    data_gov_api_key: str | None
    mandi_resource_id: str
    aqi_resource_id: str
    db_path: Path
    page_size: int
    user_agent: str
    gold_import_duty_pct: float
    telegram_bot_token: str | None
    telegram_chat_id: str | None


def load_settings() -> Settings:
    _load_dotenv(Path.cwd() / ".env")
    _load_dotenv(Path(__file__).resolve().parents[2] / ".env")  # project root when run from source

    return Settings(
        data_gov_api_key=os.environ.get("DATA_GOV_IN_API_KEY") or None,
        mandi_resource_id=os.environ.get("MANDI_RESOURCE_ID", MANDI_RESOURCE_ID),
        aqi_resource_id=os.environ.get("AQI_RESOURCE_ID", AQI_RESOURCE_ID),
        db_path=Path(os.environ.get("INDIALENS_DB_PATH", Path.home() / ".indialens" / "indialens.db")).expanduser(),
        page_size=int(os.environ.get("DATA_GOV_IN_PAGE_SIZE", "1000")),
        user_agent=os.environ.get("INDIALENS_USER_AGENT", DEFAULT_USER_AGENT),
        # Basic customs duty + AIDC on gold. Set by the Union Budget and changes; check the current rate.
        gold_import_duty_pct=float(os.environ.get("GOLD_IMPORT_DUTY_PCT", "6")),
        telegram_bot_token=os.environ.get("TELEGRAM_BOT_TOKEN") or None,
        telegram_chat_id=os.environ.get("TELEGRAM_CHAT_ID") or None,
    )

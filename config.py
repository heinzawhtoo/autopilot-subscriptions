import os
import re
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

BOT_TOKEN: str = os.getenv("BOT_TOKEN", "")
ADMIN_IDS: list[int] = [
    int(x.strip())
    for x in os.getenv("ADMIN_IDS", "").split(",")
    if x.strip().isdigit()
]

OUTLINE_API_URL: str = os.getenv("OUTLINE_API_URL", "").rstrip("/")
OUTLINE_CERT_SHA256: str = os.getenv("OUTLINE_CERT_SHA256", "").strip()


def _decode_outline_prefix(raw: str | None) -> str:
    """Decode unicode/hex escape sequences in OUTLINE_PREFIX without stripping spaces."""
    if not raw:
        return ""
    # Strip wrapping quotes if user provided them
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ('"', "'"):
        raw = raw[1:-1]

    def _replace_escape(match: re.Match) -> str:
        hex_val = match.group(1) or match.group(2) or match.group(3)
        return chr(int(hex_val, 16))

    return re.sub(
        r"\\u([0-9a-fA-F]{4})|\\U([0-9a-fA-F]{8})|\\x([0-9a-fA-F]{2})",
        _replace_escape,
        raw,
    )


OUTLINE_PREFIX: str = _decode_outline_prefix(os.getenv("OUTLINE_PREFIX", ""))

DB_PATH: str = os.getenv("DB_PATH", str(BASE_DIR / "database" / "vpn_bot.db"))
METRICS_DB_PATH: str = os.getenv(
    "METRICS_DB_PATH", str(Path(DB_PATH).resolve().parent / "metrics.db")
)
SCHEMA_PATH: str = str(BASE_DIR / "database" / "schema.sql")

DYNAMIC_KEY_BASE_URL: str = os.getenv(
    "DYNAMIC_KEY_BASE_URL", "ssconf://keys.example.com"
).rstrip("/")

# Cloudflare Pages dynamic key auto-sync settings
CF_SYNC_ENABLED: bool = os.getenv("CF_SYNC_ENABLED", "false").lower() in (
    "1",
    "true",
    "yes",
)
CF_PAGES_PROJECT: str = os.getenv("CF_PAGES_PROJECT", "demo-keys").strip()
CF_PAGES_DIR: Path = Path(
    os.getenv("CF_PAGES_DIR", str(BASE_DIR / "cf_pages_dist"))
)
CLOUDFLARE_API_TOKEN: str = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
CLOUDFLARE_ACCOUNT_ID: str = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
WRANGLER_BIN: str = os.getenv("WRANGLER_BIN", "wrangler").strip()

# Executive Summary Dashboard settings
DASHBOARD_USERNAME: str = os.getenv("DASHBOARD_USERNAME", "admin").strip()
DASHBOARD_PASSWORD: str = os.getenv("DASHBOARD_PASSWORD", "").strip()
DASHBOARD_SERVER_NAME: str = os.getenv("DASHBOARD_SERVER_NAME", "node-sg-01").strip()
SERVER_MONTHLY_COST_MMK: int = int(os.getenv("SERVER_MONTHLY_COST_MMK", "15000"))


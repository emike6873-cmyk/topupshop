"""Configuration loader for the Top-Up & Account Selling Bot."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _parse_admin_ids(raw: str) -> set[int]:
    ids: set[int] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if cleaned.isdigit():
            ids.add(int(cleaned))
    return ids


@dataclass(frozen=True)
class Config:
    bot_token: str
    admin_ids: set[int]
    db_path: Path
    currency_code: str
    currency_symbol: str
    default_etb_rate: float
    telebirr_info: str
    ebirr_info: str
    usdt_info: str
    support_contact: str
    channel_link: str = ""
    channel_force_join: bool = False
    proxy_url: str = ""
    web_host: str = "127.0.0.1"
    web_port: int = 5000
    web_secret_key: str = "change-me-in-env-secret-key"
    admin_username: str = "admin"
    admin_password: str = "admin123"
    https_only: bool = False
    trust_proxy: bool = True
    cbebirr_info: str = "CBE Birr: 09XXXXXXXX | Account Name"
    bank_info: str = "CBE: 1000XXXXXXXXX | Abyssinia: 123XXXXXX | Name: Your Name"
    chapa_secret_key: str = ""
    stripe_secret_key: str = ""
    nowpayments_api_key: str = ""


_PLACEHOLDER_SECRETS = {
    "",
    "change-me-in-env-secret-key",
    "replace-with-a-random-secret-string",
    "topupgameshop-web-secret-8f4d2c9a1b6e",
}


def _resolve_secret_key(db_path: Path, raw_secret: str) -> str:
    cleaned = raw_secret.strip()
    if cleaned not in _PLACEHOLDER_SECRETS and len(cleaned) >= 24:
        return cleaned
    key_file = db_path.parent / ".secret_key"
    key_file.parent.mkdir(parents=True, exist_ok=True)
    if key_file.exists():
        stored = key_file.read_text(encoding="utf-8").strip()
        if len(stored) >= 32:
            return stored
    generated = secrets.token_hex(32)
    key_file.write_text(generated, encoding="utf-8")
    return generated


def load_config() -> Config:
    db_raw = os.getenv("DB_PATH", "data/bot.db")
    db_path = Path(db_raw)
    if not db_path.is_absolute():
        db_path = BASE_DIR / db_path

    # Cloud hosts (Render/Railway/Fly) inject PORT and require binding 0.0.0.0
    cloud_port = os.getenv("PORT", "").strip()
    web_port = int(cloud_port or os.getenv("WEB_PORT", "5000"))
    default_host = "0.0.0.0" if cloud_port else "127.0.0.1"
    web_host = os.getenv("WEB_HOST", default_host).strip() or default_host

    return Config(
        bot_token=os.getenv("BOT_TOKEN", "").strip(),
        admin_ids=_parse_admin_ids(os.getenv("ADMIN_IDS", "")),
        db_path=db_path,
        currency_code=os.getenv("CURRENCY_CODE", "USD").strip() or "USD",
        currency_symbol=os.getenv("CURRENCY_SYMBOL", "$").strip() or "$",
        default_etb_rate=float(os.getenv("DEFAULT_ETB_RATE", "125.0")),
        telebirr_info=os.getenv("TELEBIRR_INFO", "Not configured yet. Contact admin."),
        ebirr_info=os.getenv("EBIRR_INFO", "Not configured yet. Contact admin."),
        usdt_info=os.getenv("USDT_INFO", "Not configured yet. Contact admin."),
        support_contact=os.getenv("SUPPORT_CONTACT", "Contact administrator."),
        channel_link=os.getenv("CHANNEL_LINK", "").strip(),
        channel_force_join=os.getenv("CHANNEL_FORCE_JOIN", "0").strip() in ("1", "true", "True"),
        proxy_url=os.getenv("PROXY_URL", "").strip(),
        web_host=web_host,
        web_port=web_port,
        web_secret_key=_resolve_secret_key(db_path, os.getenv("WEB_SECRET_KEY", "")),
        admin_username=os.getenv("ADMIN_USERNAME", "admin").strip() or "admin",
        admin_password=os.getenv("ADMIN_PASSWORD", "admin123").strip() or "admin123",
        https_only=os.getenv("HTTPS_ONLY", "0").strip() in ("1", "true", "True"),
        trust_proxy=os.getenv("TRUST_PROXY", "1").strip() in ("1", "true", "True"),
        cbebirr_info=os.getenv("CBEBIRR_INFO", "CBE Birr: 09XXXXXXXX | Account Name"),
        bank_info=os.getenv("BANK_INFO", "CBE: 1000XXXXXXXXX | Abyssinia: 123XXXXXX | Name: Your Name"),
        chapa_secret_key=os.getenv("CHAPA_SECRET_KEY", "").strip(),
        stripe_secret_key=os.getenv("STRIPE_SECRET_KEY", "").strip(),
        nowpayments_api_key=os.getenv("NOWPAYMENTS_API_KEY", "").strip(),
    )

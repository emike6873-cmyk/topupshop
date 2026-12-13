"""Marketplace services: i18n, multi-currency, payment gateways, webhooks, and AI assistant."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import httpx

from config import Config
from database import Database
from utils import cents_to_str

TRANSLATIONS = {
    "en": {
        "nav_shop": "Marketplace",
        "nav_topup": "Wallet & Top Up",
        "nav_cart": "Cart",
        "nav_orders": "Orders",
        "nav_account": "Dashboard",
        "nav_support": "Support",
        "nav_developers": "Developers API",
        "nav_admin": "Admin",
        "hero_cta_topup": "Top Up Wallet",
        "hero_cta_shop": "Explore Catalog",
        "featured": "Featured Products",
        "popular_games": "Popular Game Top-Ups",
        "trending": "Trending Now",
        "offers": "Special Offers & Flash Sales",
        "new_arrivals": "New Arrivals",
        "categories": "Browse Categories",
        "recently_viewed": "Recently Viewed",
        "buy_now": "Instant Checkout",
        "add_to_cart": "Add to Cart",
        "out_of_stock": "Out of Stock",
    },
    "am": {
        "nav_shop": "ገበያ",
        "nav_topup": "ዋሌት መሙላት",
        "nav_cart": "ጋሪ",
        "nav_orders": "ትዕዛዞች",
        "nav_account": "ዳሽቦርድ",
        "nav_support": "ድጋፍ",
        "nav_developers": "API",
        "nav_admin": "አስተዳዳሪ",
        "hero_cta_topup": "ዋሌት ይሙሉ",
        "hero_cta_shop": "ምርቶችን ይመልከቱ",
        "featured": "ተመራጭ ምርቶች",
        "popular_games": "ታዋቂ የጨዋታ ቶፕ-አፕ",
        "trending": "ተወዳጅ ምርቶች",
        "offers": "ልዩ ቅናሾች",
        "new_arrivals": "አዳዲስ ምርቶች",
        "categories": "ምድቦች",
        "recently_viewed": "በቅርብ የታዩ",
        "buy_now": "አሁኑኑ ይግዙ",
        "add_to_cart": "ወደ ጋሪ ጨምር",
        "out_of_stock": "አልቋል",
    },
}


def tr(lang: str, key: str) -> str:
    table = TRANSLATIONS.get(lang, TRANSLATIONS["en"])
    return table.get(key, TRANSLATIONS["en"].get(key, key))


def convert_cents(usd_cents: int, target_currency: str, rates: dict[str, float]) -> tuple[str, float]:
    code = target_currency.upper()
    if code == "ETB":
        val = (usd_cents / 100.0) * rates.get("ETB", 125.0)
        return f"{val:,.2f} ETB", val
    if code == "EUR":
        val = (usd_cents / 100.0) * rates.get("EUR", 0.92)
        return f"€{val:,.2f}", val
    if code == "GBP":
        val = (usd_cents / 100.0) * rates.get("GBP", 0.79)
        return f"£{val:,.2f}", val
    return cents_to_str(usd_cents, "$"), usd_cents / 100.0


def get_currency_rates(db: Database) -> dict[str, float]:
    def _pos(key: str, default: float) -> float:
        try:
            val = float(db.get_setting(key, str(default)))
            return val if val > 0 else default
        except ValueError:
            return default

    return {
        "USD": 1.0,
        "ETB": _pos("etb_rate", 125.0),
        "EUR": _pos("eur_rate", 0.92),
        "GBP": _pos("gbp_rate", 0.79),
    }


def get_payment_catalog(db: Database, cfg: Config) -> list[dict[str, object]]:
    """Return configured Ethiopia & International payment methods (manual & live-gateway)."""
    methods = [
        {
            "id": "telebirr",
            "name": "Telebirr",
            "region": "Ethiopia",
            "currency": "ETB",
            "mode": "manual",
            "enabled": db.get_setting("telebirr_enabled", "1") == "1",
            "instructions": db.get_setting("telebirr_info", cfg.telebirr_info),
            "badge": "Ethiopia Mobile Money",
        },
        {
            "id": "cbebirr",
            "name": "CBE Birr",
            "region": "Ethiopia",
            "currency": "ETB",
            "mode": "manual",
            "enabled": db.get_setting("cbebirr_enabled", "1") == "1",
            "instructions": db.get_setting("cbebirr_info", cfg.cbebirr_info),
            "badge": "CBE Mobile Wallet",
        },
        {
            "id": "ebirr",
            "name": "Ebirr",
            "region": "Ethiopia",
            "currency": "ETB",
            "mode": "manual",
            "enabled": db.get_setting("ebirr_enabled", "1") == "1",
            "instructions": db.get_setting("ebirr_info", cfg.ebirr_info),
            "badge": "Mobile Money",
        },
        {
            "id": "bank",
            "name": "Ethiopian Bank Transfer",
            "region": "Ethiopia",
            "currency": "ETB",
            "mode": "manual",
            "enabled": db.get_setting("bank_enabled", "1") == "1",
            "instructions": db.get_setting("bank_info", cfg.bank_info),
            "badge": "CBE / Abyssinia / Awash",
        },
        {
            "id": "usdt",
            "name": "USDT (TRC20 / BEP20)",
            "region": "International",
            "currency": "USDT",
            "mode": "manual",
            "enabled": db.get_setting("usdt_enabled", "1") == "1",
            "instructions": db.get_setting("usdt_info", cfg.usdt_info),
            "badge": "Global Crypto",
        },
    ]

    if cfg.chapa_secret_key:
        methods.append(
            {
                "id": "chapa",
                "name": "Chapa Checkout (Telebirr / CBE / Cards)",
                "region": "Ethiopia",
                "currency": "ETB",
                "mode": "gateway",
                "enabled": True,
                "instructions": "Automated checkout via Chapa API.",
                "badge": "Live Gateway",
            }
        )
    if cfg.stripe_secret_key:
        methods.append(
            {
                "id": "stripe",
                "name": "Stripe Card Checkout",
                "region": "International",
                "currency": "USD",
                "mode": "gateway",
                "enabled": True,
                "instructions": "Visa / Mastercard via Stripe.",
                "badge": "Live Gateway",
            }
        )
    return methods


def initiate_chapa_checkout(
    cfg: Config,
    tx_ref: str,
    amount_etb: float,
    email: str,
    full_name: str,
    callback_url: str,
    return_url: str,
) -> str:
    """Create a real Chapa checkout session when CHAPA_SECRET_KEY is configured."""
    if not cfg.chapa_secret_key:
        raise RuntimeError("Chapa secret key is not configured.")
    first, _, last = full_name.strip().partition(" ")
    payload = {
        "amount": f"{amount_etb:.2f}",
        "currency": "ETB",
        "email": email or "customer@topupshop.local",
        "first_name": first or "Customer",
        "last_name": last or "User",
        "tx_ref": tx_ref,
        "callback_url": callback_url,
        "return_url": return_url,
        "customization": {
            "title": "TOPUPSHOP Wallet Top-Up",
            "description": f"Deposit {tx_ref}",
        },
    }
    resp = httpx.post(
        "https://api.chapa.co/v1/transaction/initialize",
        headers={"Authorization": f"Bearer {cfg.chapa_secret_key}"},
        json=payload,
        timeout=15.0,
    )
    data = resp.json()
    if resp.status_code >= 400 or data.get("status") != "success":
        raise RuntimeError(data.get("message") or "Chapa gateway rejected request.")
    return str(data["data"]["checkout_url"])


def verify_chapa_transaction(cfg: Config, tx_ref: str) -> dict[str, object] | None:
    """Verify a real Chapa transaction server-side before crediting wallet."""
    if not cfg.chapa_secret_key:
        return None
    resp = httpx.get(
        f"https://api.chapa.co/v1/transaction/verify/{tx_ref}",
        headers={"Authorization": f"Bearer {cfg.chapa_secret_key}"},
        timeout=15.0,
    )
    if resp.status_code >= 400:
        return None
    body = resp.json()
    if body.get("status") == "success" and body.get("data", {}).get("status") == "success":
        return body["data"]
    return None


def dispatch_webhook_event(db: Database, user_id: int, event_name: str, payload: dict[str, object]) -> str:
    """Send a signed webhook POST to the developer's configured endpoint if present."""
    hook = db.get_webhook(user_id)
    if not hook or not hook["is_active"]:
        return "no_active_webhook"
    body_bytes = json.dumps({"event": event_name, "data": payload}).encode("utf-8")
    sig = hmac.new(
        str(hook["signing_secret"]).encode("utf-8"),
        body_bytes,
        hashlib.sha256,
    ).hexdigest()
    try:
        resp = httpx.post(
            str(hook["url"]),
            content=body_bytes,
            headers={
                "Content-Type": "application/json",
                "X-TopUpShop-Event": event_name,
                "X-TopUpShop-Signature": f"sha256={sig}",
            },
            timeout=5.0,
        )
        status_note = f"HTTP {resp.status_code}"
    except Exception as exc:
        status_note = f"Error: {type(exc).__name__}"

    with db._connect() as conn:
        conn.execute(
            "UPDATE webhooks SET last_status = ? WHERE id = ?",
            (status_note[:100], int(hook["id"])),
        )
    return status_note


def assistant_reply(db: Database, cfg: Config, user_message: str, user_id: int | None = None) -> str:
    """Grounded AI-style support assistant answering strictly from live database state."""
    msg = user_message.strip()
    lower = msg.lower()
    if not msg:
        return "Ask me about game top-ups, prices, Telebirr/CBE Birr/USDT payments, order tracking, or developer API keys."

    # 1. Check explicit order lookup (#12)
    order_match = re.search(r"#?(\d{1,8})", lower)
    if ("order" in lower or "track" in lower or "status" in lower) and order_match and user_id is not None:
        oid = int(order_match.group(1))
        details = db.get_order_details(oid, user_id=user_id)
        if details:
            order, _ = details
            return (
                f"Order #{order['id']} ({order['product_name']}) is currently "
                f"**{order['status'].upper()}** (Tracking: {order['tracking_code'] or 'N/A'}, "
                f"Paid: {cents_to_str(int(order['total_cents']), cfg.currency_symbol)}). "
                f"Open /orders/{order['id']} to view full details or download your receipt."
            )
        return f"I couldn't find order #{oid} under your account. Check /orders for your order list."

    # 2. Payment / rate / deposit questions
    if any(k in lower for k in ("pay", "telebirr", "cbe", "ebirr", "bank", "usdt", "topup", "top up", "deposit", "rate")):
        rate = db.get_etb_rate()
        methods = [m["name"] for m in get_payment_catalog(db, cfg) if m["enabled"]]
        return (
            f"Enabled payment methods: {', '.join(methods)}. "
            f"Current exchange rate: 1 {cfg.currency_code} = {rate:g} ETB. "
            f"Go to /topup to copy the exact payment account, submit your amount & Transaction ID, "
            f"and upload a receipt screenshot for verification."
        )

    # 3. Refund / cancellation questions
    if any(k in lower for k in ("refund", "cancel", "wrong id")):
        return (
            "If your order has an issue or is still pending fulfillment, open the order under /orders "
            "and submit a Refund Request with your reason. Our support team reviews all requests in the Admin Panel."
        )

    # 4. API / developer questions
    if any(k in lower for k in ("api", "developer", "webhook", "key", "sandbox")):
        return (
            "Visit /developers to generate Live or Sandbox API keys, inspect /api/v1/products, "
            "/api/v1/balance, and /api/v1/orders endpoints, configure HMAC-SHA256 webhooks, and test requests."
        )

    # 5. Catalog search match
    products = db.list_products(active_only=True, search=msg)
    if not products:
        for word in re.findall(r"[a-zA-Z0-9]{3,}", lower):
            products = db.list_products(active_only=True, search=word)
            if products:
                break

    if products:
        lines = []
        for p in products[:4]:
            eff, pkg = db.resolve_unit_price_cents(p)
            price_str = cents_to_str(eff, cfg.currency_symbol)
            pkg_hint = f" starting at {pkg} ({price_str})" if pkg else f" ({price_str})"
            lines.append(f"• {p['name']}{pkg_hint} — {p['delivery_method']} [/product/{p['id']}]")
        return "Here is what I found in our live catalog:\n" + "\n".join(lines)

    support = db.get_setting("support_contact", cfg.support_contact)
    return (
        f"I can help with prices (e.g. 'PUBG UC price', 'Free Fire'), payment methods (Telebirr, CBE Birr, Bank, USDT), "
        f"order status ('track order #1'), refunds, or API docs (/developers). "
        f"For human support, open a ticket at /support or contact {support}."
    )

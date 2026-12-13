"""End-to-end tests for TOPUPSHOP marketplace, cart, coupons, referrals, API, support, and security."""

from __future__ import annotations

import io
from pathlib import Path
import re
import pytest

from config import Config
from security import SlidingWindowRateLimiter, is_valid_image_bytes, sanitize_hex_color
from web_app import create_web_app


def _extract_csrf(html_bytes: bytes) -> str:
    match = re.search(rb'name="csrf_token"\s+value="([^"]+)"', html_bytes)
    assert match is not None, "CSRF token not found in page"
    return match.group(1).decode("utf-8")


@pytest.fixture()
def client(tmp_path: Path):
    cfg = Config(
        bot_token="",
        admin_ids=set(),
        db_path=tmp_path / "web_test.db",
        currency_code="USD",
        currency_symbol="$",
        default_etb_rate=125.0,
        telebirr_info="0911000000 | Test",
        ebirr_info="0922000000 | Test",
        usdt_info="TRC20 | TTest",
        support_contact="@support",
        web_secret_key="test-secret-key-for-pytest-only-1234",
        admin_username="admin",
        admin_password="secret123",
    )
    app = create_web_app(cfg, seed_catalog=False)
    app.config["TESTING"] = True
    return app.test_client()


@pytest.fixture()
def seeded_client(tmp_path: Path):
    cfg = Config(
        bot_token="",
        admin_ids=set(),
        db_path=tmp_path / "seeded_test.db",
        currency_code="USD",
        currency_symbol="$",
        default_etb_rate=125.0,
        telebirr_info="0911000000 | Test",
        ebirr_info="0922000000 | Test",
        usdt_info="TRC20 | TTest",
        support_contact="@support",
        web_secret_key="test-secret-key-for-pytest-only-5678",
        admin_username="admin",
        admin_password="secret123",
    )
    app = create_web_app(cfg, seed_catalog=True)
    app.config["TESTING"] = True
    return app.test_client()


def test_security_helpers() -> None:
    assert is_valid_image_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 10) is True
    assert is_valid_image_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 10) is True
    assert is_valid_image_bytes(b"RIFF\x00\x00\x00\x00WEBP") is True
    assert is_valid_image_bytes(b"<script>alert(1)</script>") is False

    assert sanitize_hex_color("#ff2e54") == "#ff2e54"
    assert sanitize_hex_color("red;background:url(x)") == "#5b8cff"

    limiter = SlidingWindowRateLimiter()
    assert limiter.allow("login", "1.2.3.4", 2, 60) is True
    assert limiter.allow("login", "1.2.3.4", 2, 60) is True
    assert limiter.allow("login", "1.2.3.4", 2, 60) is False


def test_health_seo_and_security_headers(seeded_client) -> None:
    r = seeded_client.get("/health")
    assert r.status_code == 200
    assert r.get_json()["status"] == "ok"
    assert r.headers.get("X-Frame-Options") == "DENY"
    assert r.headers.get("X-Content-Type-Options") == "nosniff"
    assert "script-src 'self'" in r.headers.get("Content-Security-Policy", "")

    assert seeded_client.get("/robots.txt").status_code == 200
    sm = seeded_client.get("/sitemap.xml")
    assert sm.status_code == 200
    assert b"/product/" in sm.data


def test_seeded_marketplace_catalog_and_ai_assistant(seeded_client) -> None:
    home = seeded_client.get("/")
    assert home.status_code == 200
    for expected in (
        b"PUBG Mobile UC",
        b"Free Fire Diamonds",
        b"Mobile Legends Diamonds",
        b"Telegram Premium",
        b"Discord Nitro",
        b"Steam Gift Cards",
    ):
        assert expected in home.data

    # Product detail page
    pd = seeded_client.get("/product/1")
    assert pd.status_code == 200
    assert b"PUBG Mobile UC" in pd.data
    assert b"60 UC" in pd.data
    csrf = _extract_csrf(pd.data)

    # AI Assistant grounded reply
    ai_resp = seeded_client.post(
        "/assistant/ask",
        json={"message": "PUBG UC price"},
        headers={"X-CSRF-Token": csrf},
    )
    assert ai_resp.status_code == 200
    assert "PUBG" in ai_resp.get_json()["reply"]

    # Language & currency preference switching
    r = seeded_client.post(
        "/prefs",
        data={"csrf_token": csrf, "lang": "am", "currency": "ETB", "next": "/"},
        follow_redirects=True,
    )
    assert r.status_code == 200
    assert b"ETB" in r.data


def test_full_web_storefront_customization_service_orders_and_security(client) -> None:
    # 1. Admin signs in
    r = client.get("/admin/login")
    csrf = _extract_csrf(r.data)

    r = client.post(
        "/admin/login",
        data={"csrf_token": csrf, "username": "admin", "password": "secret123"},
        follow_redirects=True,
    )
    assert b"TOPUPSHOP Admin Control Center" in r.data
    csrf = _extract_csrf(r.data)

    # 2. Admin customizes branding, payment settings, and support
    r = client.post(
        "/admin/settings",
        data={
            "csrf_token": csrf,
            "store_name": "TOPUPSHOP PRO",
            "store_emoji": "🔥",
            "accent_color": "#ff2e54",
            "hero_title": "Fast Accounts & Diamonds",
            "hero_subtitle": "Pay with Telebirr, CBE Birr or USDT",
            "announcement": "Flash Sale Active!",
            "footer_text": "TOPUPSHOP 2026",
            "telebirr_enabled": "1",
            "cbebirr_enabled": "1",
            "ebirr_enabled": "1",
            "bank_enabled": "1",
            "usdt_enabled": "1",
            "telebirr_info": "0915980737 | Chala",
            "cbebirr_info": "0915980737 | CBE",
            "ebirr_info": "0915980737 | Chala",
            "bank_info": "CBE 1000123456",
            "usdt_info": "TRC20 | TRealAddress",
            "etb_rate": "125",
            "min_topup_usd": "1.00",
            "referral_bonus_percent": "5",
            "support_contact": "@chala_support",
            "channel_link": "@chalashop",
        },
        follow_redirects=True,
    )
    assert b"Store appearance, branding, and payment settings saved!" in r.data
    assert b"TOPUPSHOP PRO" in r.data
    assert b"Flash Sale Active!" in r.data

    # 3. Admin rotates password and creates coupon
    r = client.post(
        "/admin/security/password",
        data={
            "csrf_token": csrf,
            "current_password": "secret123",
            "new_password": "NewStrongPassword99",
            "confirm_password": "NewStrongPassword99",
        },
        follow_redirects=True,
    )
    assert b"Admin password updated!" in r.data

    r = client.post(
        "/admin/coupons/create",
        data={"csrf_token": csrf, "code": "SAVE20", "discount_type": "percent", "discount_value": "20", "max_uses": "5"},
        follow_redirects=True,
    )
    assert b"SAVE20" in r.data

    # 4. Admin creates category, account product + stock, and service product
    client.post(
        "/admin/categories/create",
        data={"csrf_token": csrf, "name": "Free Fire", "description": "Accounts & Gems"},
        follow_redirects=True,
    )
    client.post(
        "/admin/products/create",
        data={
            "csrf_token": csrf,
            "category_id": "1",
            "product_type": "account",
            "name": "FF Pro Account",
            "price": "5.00",
            "description": "Full access",
        },
        follow_redirects=True,
    )
    client.post(
        "/admin/products/1/stock",
        data={"csrf_token": csrf, "stock_lines": "ff1@mail.com:pass1\nff2@mail.com:pass2"},
        follow_redirects=True,
    )
    client.post(
        "/admin/products/create",
        data={
            "csrf_token": csrf,
            "category_id": "1",
            "product_type": "service",
            "input_label": "Free Fire UID",
            "name": "310 Diamonds",
            "price": "5.00",
            "description": "UID instant top-up",
        },
        follow_redirects=True,
    )

    # 5. Referrer registers, then buyer registers with referral code
    client.post("/logout", data={"csrf_token": csrf}, follow_redirects=True)
    r = client.get("/register")
    csrf = _extract_csrf(r.data)
    client.post(
        "/register",
        data={
            "csrf_token": csrf,
            "username": "referrer1",
            "full_name": "Referrer One",
            "password": "password123",
            "confirm_password": "password123",
        },
        follow_redirects=True,
    )
    ref_page = client.get("/account")
    ref_match = re.search(rb"Code:\s*<code>(TOP[A-F0-9]+)</code>", ref_page.data)
    assert ref_match is not None
    ref_code = ref_match.group(1).decode("utf-8")

    client.post("/logout", data={"csrf_token": csrf}, follow_redirects=True)
    r = client.get(f"/register?ref={ref_code}")
    csrf = _extract_csrf(r.data)
    client.post(
        "/register",
        data={
            "csrf_token": csrf,
            "username": "buyer1",
            "full_name": "Buyer One",
            "referral_code": ref_code,
            "password": "password123",
            "confirm_password": "password123",
        },
        follow_redirects=True,
    )

    # 6. Fake receipt rejected; valid CBE Birr top-up submitted ($10 = 1250 ETB)
    r = client.get("/topup")
    csrf = _extract_csrf(r.data)
    r = client.post(
        "/topup",
        data={
            "csrf_token": csrf,
            "method": "cbebirr",
            "amount": "1250",
            "reference_id": "CBE998877",
            "screenshot": (io.BytesIO(b"not-an-image"), "evil.png"),
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert b"Receipt must be a valid image file" in r.data

    r = client.post(
        "/topup",
        data={"csrf_token": csrf, "method": "cbebirr", "amount": "1250", "reference_id": "CBE998877"},
        follow_redirects=True,
    )
    assert b"Top-up request #1 submitted" in r.data

    # 7. Admin approves topup -> buyer gets $10, referrer gets 5% ($0.50)
    client.post("/logout", data={"csrf_token": csrf}, follow_redirects=True)
    r = client.get("/admin/login")
    csrf = _extract_csrf(r.data)
    r = client.post(
        "/admin/login",
        data={"csrf_token": csrf, "username": "admin", "password": "NewStrongPassword99"},
        follow_redirects=True,
    )
    csrf = _extract_csrf(r.data)
    client.post("/admin/topups/1/approve", data={"csrf_token": csrf}, follow_redirects=True)

    # 8. Buyer adds both items to cart and checks out with 20% SAVE20 coupon ($10 -> $8.00)
    client.post("/logout", data={"csrf_token": csrf}, follow_redirects=True)
    r = client.get("/login")
    csrf = _extract_csrf(r.data)
    client.post(
        "/login",
        data={"csrf_token": csrf, "username": "buyer1", "password": "password123"},
        follow_redirects=True,
    )
    r = client.get("/account")
    assert b"$10.00" in r.data
    csrf = _extract_csrf(r.data)

    client.post("/cart/add/1", data={"csrf_token": csrf, "quantity": "1"}, follow_redirects=True)
    client.post(
        "/cart/add/2",
        data={"csrf_token": csrf, "quantity": "1", "delivery_input": "987654321"},
        follow_redirects=True,
    )
    r = client.post(
        "/cart/checkout",
        data={"csrf_token": csrf, "coupon_code": "SAVE20"},
        follow_redirects=True,
    )
    assert b"Checkout complete! Created 2 order(s)." in r.data
    assert b"ff1@mail.com:pass1" in r.data

    # Downloadable receipt
    rcp = client.get("/orders/1/receipt")
    assert rcp.status_code == 200
    assert b"Official Receipt" in rcp.data

    # Buyer requests refund on order #2 + opens support ticket
    client.post(
        "/orders/2/refund",
        data={"csrf_token": csrf, "reason": "Wrong UID entered"},
        follow_redirects=True,
    )
    client.post(
        "/support",
        data={"csrf_token": csrf, "subject": "Check order #2", "message": "Please refund order 2"},
        follow_redirects=True,
    )

    # 9. Developer API: generate Sandbox & Live keys and test /api/v1/*
    r = client.post(
        "/developers/keys/create",
        data={"csrf_token": csrf, "name": "Sandbox Key", "environment": "sandbox"},
        follow_redirects=True,
    )
    sbox_match = re.search(rb'id="new-api-key-val">([^<]+)<', r.data)
    assert sbox_match is not None
    sbox_key = sbox_match.group(1).decode("utf-8")

    r = client.post(
        "/developers/keys/create",
        data={"csrf_token": csrf, "name": "Live Key", "environment": "live"},
        follow_redirects=True,
    )
    live_match = re.search(rb'id="new-api-key-val">([^<]+)<', r.data)
    assert live_match is not None
    live_key = live_match.group(1).decode("utf-8")

    # Sandbox dry-run order doesn't charge balance
    api_sbox = client.post(
        "/api/v1/orders",
        json={"product_id": 1, "quantity": 1},
        headers={"Authorization": f"Bearer {sbox_key}"},
    )
    assert api_sbox.status_code == 200
    assert api_sbox.get_json()["dry_run"] is True

    # Live API balance check ($2.00 remaining from $10 - $8)
    api_bal = client.get("/api/v1/balance", headers={"Authorization": f"Bearer {live_key}"})
    assert api_bal.status_code == 200
    assert api_bal.get_json()["balance_cents"] == 200

    # 10. Admin approves refund #1 and exports CSV report
    client.post("/logout", data={"csrf_token": csrf}, follow_redirects=True)
    r = client.get("/admin/login")
    csrf = _extract_csrf(r.data)
    r = client.post(
        "/admin/login",
        data={"csrf_token": csrf, "username": "admin", "password": "NewStrongPassword99"},
        follow_redirects=True,
    )
    csrf = _extract_csrf(r.data)
    r = client.post("/admin/refunds/1/approve", data={"csrf_token": csrf}, follow_redirects=True)
    assert b"Refund request #1 approved." in r.data

    csv_resp = client.get("/admin/reports/orders.csv")
    assert csv_resp.status_code == 200
    assert b"Order ID,User,Product" in csv_resp.data

    # Verify referrer1 received 5% of $10 ($0.50 = 50 cents)
    client.post("/logout", data={"csrf_token": csrf}, follow_redirects=True)
    r = client.get("/login")
    csrf = _extract_csrf(r.data)
    r = client.post(
        "/login",
        data={"csrf_token": csrf, "username": "referrer1", "password": "password123"},
        follow_redirects=True,
    )
    assert b"$0.50" in r.data

"""Unit tests for database, top-up workflow, and atomic stock delivery."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import pytest

from config import Config
from database import Database, PurchaseError, TopupError
from utils import (
    cents_to_str,
    decimal_to_cents,
    etb_to_cents,
    extract_channel_chat_id,
    normalize_channel_url,
    parse_positive_amount,
)


@pytest.fixture()
def db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "test_bot.db")
    cfg = Config(
        bot_token="test-token",
        admin_ids={999},
        db_path=tmp_path / "test_bot.db",
        currency_code="USD",
        currency_symbol="$",
        default_etb_rate=125.0,
        telebirr_info="0911000000",
        ebirr_info="0922000000",
        usdt_info="TTestAddress",
        support_contact="@support",
    )
    database.seed_defaults(cfg)
    return database


def test_utils_currency_conversions() -> None:
    assert cents_to_str(1250) == "$12.50"
    assert cents_to_str(-50) == "-$0.50"
    assert parse_positive_amount("1,250.50") == Decimal("1250.50")
    assert parse_positive_amount("-5") is None
    assert parse_positive_amount("abc") is None
    assert decimal_to_cents(Decimal("4.99")) == 499
    assert etb_to_cents(Decimal("1250"), 125.0) == 1000  # $10.00


def test_topup_approval_and_double_approve_guard(db: Database) -> None:
    db.upsert_user(101, "alice", "Alice")
    topup_id = db.create_topup(
        user_id=101,
        method="telebirr",
        paid_amount="1250",
        paid_currency="ETB",
        credit_cents=1000,
        reference_id="TX123456",
    )
    pending = db.list_pending_topups()
    assert len(pending) == 1
    assert pending[0]["id"] == topup_id

    topup, new_bal = db.approve_topup(topup_id, admin_id=999)
    assert topup["user_id"] == 101
    assert new_bal == 1000

    with pytest.raises(TopupError):
        db.approve_topup(topup_id, admin_id=999)

    with pytest.raises(TopupError):
        db.reject_topup(topup_id, admin_id=999)


def test_topup_rejection_does_not_credit(db: Database) -> None:
    db.upsert_user(102, "bob", "Bob")
    topup_id = db.create_topup(
        user_id=102,
        method="ebirr",
        paid_amount="500",
        paid_currency="ETB",
        credit_cents=400,
        reference_id="EB999",
    )
    db.reject_topup(topup_id, admin_id=999)
    user = db.get_user(102)
    assert user is not None
    assert user["balance_cents"] == 0


def test_atomic_purchase_and_stock_delivery(db: Database) -> None:
    db.upsert_user(201, "buyer", "Buyer")
    db.adjust_balance(201, 1500)  # $15.00

    cat_id = db.create_category("Streaming", "Premium accounts")
    prod_id = db.create_product(cat_id, "Netflix UHD", 500, "1 month")
    added = db.add_stock_bulk(
        prod_id,
        ["acc1@mail.com:pass1", "  ", "acc2@mail.com:pass2", "acc3@mail.com:pass3"],
    )
    assert added == 3

    result = db.purchase_product(201, prod_id, quantity=2)
    assert result.quantity == 2
    assert result.total_cents == 1000
    assert result.new_balance_cents == 500
    assert result.credentials == ["acc1@mail.com:pass1", "acc2@mail.com:pass2"]

    prod = db.get_product(prod_id)
    assert prod is not None
    assert prod["stock_count"] == 1

    # Insufficient stock
    with pytest.raises(PurchaseError):
        db.purchase_product(201, prod_id, quantity=2)

    # Buy last one
    last = db.purchase_product(201, prod_id, quantity=1)
    assert last.credentials == ["acc3@mail.com:pass3"]
    assert last.new_balance_cents == 0

    # Order history retrieval
    details = db.get_order_details(result.order_id, user_id=201)
    assert details is not None
    _, creds = details
    assert creds == ["acc1@mail.com:pass1", "acc2@mail.com:pass2"]


def test_banned_user_cannot_purchase(db: Database) -> None:
    db.upsert_user(301, "bad", "Bad User")
    db.adjust_balance(301, 2000)
    cat_id = db.create_category("VPN")
    prod_id = db.create_product(cat_id, "VPN 1M", 500)
    db.add_stock_bulk(prod_id, ["vpn1:secret"])
    db.set_user_ban(301, True)

    with pytest.raises(PurchaseError):
        db.purchase_product(301, prod_id, 1)


def test_channel_url_and_chat_id_helpers() -> None:
    assert normalize_channel_url("@myshop") == "https://t.me/myshop"
    assert normalize_channel_url("t.me/myshop") == "https://t.me/myshop"
    assert normalize_channel_url("https://t.me/+AbCdEf") == "https://t.me/+AbCdEf"
    assert normalize_channel_url("invalid") is None

    assert extract_channel_chat_id("@myshop") == "@myshop"
    assert extract_channel_chat_id("https://t.me/myshop") == "@myshop"
    assert extract_channel_chat_id("-1001234567890") == -1001234567890
    assert extract_channel_chat_id("https://t.me/+AbCdEf") is None


def test_update_product_fields(db: Database) -> None:
    cat_id = db.create_category("Games")
    prod_id = db.create_product(cat_id, "Old Name", 250, "Old desc")
    assert db.update_product_name(prod_id, "New Name") is True
    assert db.update_product_description(prod_id, "New desc") is True
    assert db.update_product_price(prod_id, 500) is True
    prod = db.get_product(prod_id)
    assert prod is not None
    assert prod["name"] == "New Name"
    assert prod["description"] == "New desc"
    assert prod["price_cents"] == 500

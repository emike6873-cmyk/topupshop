"""SQLite persistence layer with atomic stock delivery and top-up approval."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from config import Config
from database_marketplace import MarketplaceMixin


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 200_000).hex()
    return f"pbkdf2_sha256${salt}${digest}"


def verify_password(password: str, stored_hash: str) -> bool:
    if not stored_hash or "$" not in stored_hash:
        return False
    parts = stored_hash.split("$", 2)
    if len(parts) != 3 or parts[0] != "pbkdf2_sha256":
        return False
    _, salt, expected = parts
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 200_000).hex()
    return hmac.compare_digest(digest, expected)


class PurchaseError(Exception):
    """Raised when an atomic purchase cannot be completed."""


class TopupError(Exception):
    """Raised when a top-up action cannot be completed."""


@dataclass
class PurchaseResult:
    order_id: int
    product_name: str
    quantity: int
    total_cents: int
    new_balance_cents: int
    credentials: list[str]
    status: str = "completed"
    delivery_input: str = ""


class Database(MarketplaceMixin):
    """Thread-safe SQLite database wrapper for the TOPUPSHOP marketplace."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(
            self.db_path,
            timeout=30.0,
            isolation_level="IMMEDIATE" if immediate else "DEFERRED",
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    username TEXT,
                    full_name TEXT NOT NULL,
                    password_hash TEXT NOT NULL DEFAULT '',
                    is_admin INTEGER NOT NULL DEFAULT 0,
                    balance_cents INTEGER NOT NULL DEFAULT 0,
                    is_banned INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS categories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    description TEXT NOT NULL DEFAULT '',
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS products (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    price_cents INTEGER NOT NULL,
                    product_type TEXT NOT NULL DEFAULT 'account',
                    input_label TEXT NOT NULL DEFAULT 'Player ID / Account Info',
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(user_id),
                    product_id INTEGER NOT NULL REFERENCES products(id),
                    product_name TEXT NOT NULL,
                    quantity INTEGER NOT NULL,
                    total_cents INTEGER NOT NULL,
                    delivery_input TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'completed',
                    admin_note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS stock_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
                    credential TEXT NOT NULL,
                    is_sold INTEGER NOT NULL DEFAULT 0,
                    sold_to_user_id INTEGER REFERENCES users(user_id),
                    order_id INTEGER REFERENCES orders(id),
                    added_at TEXT NOT NULL,
                    sold_at TEXT
                );

                CREATE TABLE IF NOT EXISTS topups (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(user_id),
                    method TEXT NOT NULL,
                    paid_amount TEXT NOT NULL,
                    paid_currency TEXT NOT NULL,
                    credit_cents INTEGER NOT NULL,
                    reference_id TEXT NOT NULL,
                    screenshot_file_id TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    reviewed_by INTEGER,
                    reviewed_at TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_stock_available
                    ON stock_items (product_id, is_sold, id);
                CREATE INDEX IF NOT EXISTS idx_topups_status
                    ON topups (status, id);
                CREATE INDEX IF NOT EXISTS idx_orders_user
                    ON orders (user_id, id DESC);

                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    actor TEXT NOT NULL,
                    action TEXT NOT NULL,
                    details TEXT NOT NULL DEFAULT '',
                    ip_address TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                """
            )
            self._ensure_column(conn, "users", "password_hash", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "users", "is_admin", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, "products", "product_type", "TEXT NOT NULL DEFAULT 'account'")
            self._ensure_column(conn, "products", "input_label", "TEXT NOT NULL DEFAULT 'Player ID / Account Info'")
            self._ensure_column(conn, "orders", "delivery_input", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "orders", "status", "TEXT NOT NULL DEFAULT 'completed'")
            self._ensure_column(conn, "orders", "admin_note", "TEXT NOT NULL DEFAULT ''")
            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username_unique
                    ON users (LOWER(username))
                    WHERE username IS NOT NULL AND username != ''
                """
            )
            self._init_marketplace_schema(conn)

    @staticmethod
    def _ensure_column(
        conn: sqlite3.Connection, table: str, column: str, definition: str
    ) -> None:
        cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def seed_defaults(self, config: Config) -> None:
        """Populate default settings if they do not exist yet."""
        defaults = {
            "etb_rate": str(config.default_etb_rate),
            "eur_rate": "0.92",
            "gbp_rate": "0.79",
            "telebirr_info": config.telebirr_info,
            "ebirr_info": config.ebirr_info,
            "cbebirr_info": config.cbebirr_info,
            "bank_info": config.bank_info,
            "usdt_info": config.usdt_info,
            "support_contact": config.support_contact,
            "channel_link": config.channel_link,
            "channel_force_join": "1" if config.channel_force_join else "0",
            "store_name": "TOPUPSHOP",
            "store_emoji": "⚡",
            "hero_title": "Instant Game Top-Ups & Digital Goods",
            "hero_subtitle": "Ethiopia & Global digital marketplace — Telebirr, CBE Birr, Bank & International payments with fast delivery.",
            "announcement": "",
            "accent_color": "#ff2e54",
            "footer_text": "TOPUPSHOP Digital Marketplace",
            "telebirr_enabled": "1",
            "ebirr_enabled": "1",
            "cbebirr_enabled": "1",
            "bank_enabled": "1",
            "usdt_enabled": "1",
            "min_topup_usd": "1.00",
            "referral_bonus_percent": "3",
            "loyalty_earn_per_usd": "10",
            "store_maintenance": "0",
            "admin_password_hash": "",
        }
        with self._connect() as conn:
            for key, value in defaults.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    (key, value),
                )

    # --- Settings ---

    def get_setting(self, key: str, default: str = "") -> str:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            ).fetchone()
            return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )

    def get_etb_rate(self) -> float:
        raw = self.get_setting("etb_rate", "125.0")
        try:
            rate = float(raw)
            return rate if rate > 0 else 125.0
        except ValueError:
            return 125.0

    # --- Users ---

    def upsert_user(self, user_id: int, username: str | None, full_name: str) -> sqlite3.Row:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO users (user_id, username, full_name, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    username = excluded.username,
                    full_name = excluded.full_name
                """,
                (user_id, username or "", full_name, _utc_now()),
            )
            return conn.execute(
                "SELECT * FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()

    def get_user(self, user_id: int) -> sqlite3.Row | None:
        with self._connect() as conn:
            return conn.execute(
                "SELECT * FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()

    def get_user_stats(self, user_id: int) -> dict[str, int]:
        with self._connect() as conn:
            orders_row = conn.execute(
                "SELECT COUNT(*) AS cnt, COALESCE(SUM(total_cents), 0) AS spent FROM orders WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            topup_row = conn.execute(
                "SELECT COALESCE(SUM(credit_cents), 0) AS deposited FROM topups WHERE user_id = ? AND status = 'approved'",
                (user_id,),
            ).fetchone()
            return {
                "order_count": int(orders_row["cnt"]),
                "total_spent_cents": int(orders_row["spent"]),
                "total_deposited_cents": int(topup_row["deposited"]),
            }

    def adjust_balance(
        self, user_id: int, delta_cents: int, reason: str = "Admin adjustment"
    ) -> int:
        with self._connect(immediate=True) as conn:
            row = conn.execute(
                "SELECT balance_cents FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()
            if not row:
                raise ValueError(f"User {user_id} not found")
            new_balance = int(row["balance_cents"]) + delta_cents
            if new_balance < 0:
                new_balance = 0
            conn.execute(
                "UPDATE users SET balance_cents = ? WHERE user_id = ?",
                (new_balance, user_id),
            )
            self._record_wallet_tx(
                conn,
                user_id,
                "admin_credit" if delta_cents >= 0 else "admin_debit",
                delta_cents,
                new_balance,
                description=reason,
            )
            return new_balance

    def set_user_ban(self, user_id: int, banned: bool) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE users SET is_banned = ? WHERE user_id = ?",
                (1 if banned else 0, user_id),
            )
            return cur.rowcount > 0

    def register_web_user(
        self,
        username: str,
        full_name: str,
        password: str,
        is_admin: bool = False,
        email: str = "",
        referral_code_used: str = "",
    ) -> sqlite3.Row:
        clean_user = username.strip()
        clean_name = full_name.strip() or clean_user
        if len(clean_user) < 3 or " " in clean_user:
            raise ValueError("Username must be at least 3 characters with no spaces.")
        if len(password) < 6:
            raise ValueError("Password must be at least 6 characters.")
        pwd_hash = hash_password(password)
        own_ref = f"TOP{secrets.token_hex(3).upper()}"
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT user_id FROM users WHERE LOWER(username) = LOWER(?)",
                (clean_user,),
            ).fetchone()
            if existing:
                raise ValueError("Username is already taken.")

            referred_by: int | None = None
            clean_ref = referral_code_used.strip().upper()
            if clean_ref:
                ref_row = conn.execute(
                    "SELECT user_id FROM users WHERE UPPER(referral_code) = ?",
                    (clean_ref,),
                ).fetchone()
                if ref_row:
                    referred_by = int(ref_row["user_id"])

            # Allocate positive low IDs (1, 2, 3...) without colliding with Telegram IDs
            max_low = conn.execute(
                "SELECT COALESCE(MAX(user_id), 0) FROM users WHERE user_id < 100000000"
            ).fetchone()[0]
            new_id = int(max_low) + 1
            conn.execute(
                """
                INSERT INTO users (
                    user_id, username, full_name, email, password_hash,
                    is_admin, admin_role, referral_code, referred_by_user_id, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_id,
                    clean_user,
                    clean_name,
                    email.strip(),
                    pwd_hash,
                    1 if is_admin else 0,
                    "superadmin" if is_admin else "",
                    own_ref,
                    referred_by,
                    _utc_now(),
                ),
            )
            return conn.execute(
                "SELECT * FROM users WHERE user_id = ?", (new_id,)
            ).fetchone()

    def authenticate_web_user(self, username: str, password: str) -> sqlite3.Row | None:
        clean_user = username.strip()
        if not clean_user or not password:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE LOWER(username) = LOWER(?)",
                (clean_user,),
            ).fetchone()
            if not row or not row["password_hash"]:
                return None
            if not verify_password(password, str(row["password_hash"])):
                return None
            return row

    def list_users(self, limit: int = 100) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute(
                "SELECT * FROM users ORDER BY user_id DESC LIMIT ?",
                (limit,),
            ).fetchall()

    def update_user_password(self, user_id: int, new_password: str) -> None:
        if len(new_password) < 6:
            raise ValueError("Password must be at least 6 characters.")
        pwd_hash = hash_password(new_password)
        with self._connect() as conn:
            conn.execute(
                "UPDATE users SET password_hash = ? WHERE user_id = ?",
                (pwd_hash, user_id),
            )

    def verify_admin_credentials(
        self, username: str, password: str, env_username: str, env_password: str
    ) -> bool:
        if not hmac.compare_digest(username.strip(), env_username):
            return False
        stored_hash = self.get_setting("admin_password_hash", "")
        if stored_hash:
            return verify_password(password, stored_hash)
        return hmac.compare_digest(password, env_password)

    def set_admin_password(self, new_password: str, admin_username: str) -> None:
        if len(new_password) < 8:
            raise ValueError("Admin password must be at least 8 characters.")
        pwd_hash = hash_password(new_password)
        self.set_setting("admin_password_hash", pwd_hash)
        with self._connect() as conn:
            conn.execute(
                "UPDATE users SET password_hash = ? WHERE LOWER(username) = LOWER(?) AND is_admin = 1",
                (pwd_hash, admin_username),
            )

    # --- Audit Logs ---

    def log_audit(
        self, actor: str, action: str, details: str = "", ip_address: str = ""
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_logs (actor, action, details, ip_address, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (actor[:80], action[:80], details[:500], ip_address[:64], _utc_now()),
            )

    def list_audit_logs(self, limit: int = 60) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute(
                "SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()

    # --- Catalog & Stock ---

    def create_category(self, name: str, description: str = "") -> int:
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO categories (name, description, created_at) VALUES (?, ?, ?)",
                (name.strip(), description.strip(), _utc_now()),
            )
            return int(cur.lastrowid)

    def list_categories(self, active_only: bool = True) -> list[sqlite3.Row]:
        query = """
            SELECT c.*,
                COUNT(DISTINCT p.id) AS product_count,
                COALESCE(SUM(CASE WHEN s.is_sold = 0 AND p.is_active = 1 THEN 1 ELSE 0 END), 0) AS stock_count
            FROM categories c
            LEFT JOIN products p ON p.category_id = c.id
            LEFT JOIN stock_items s ON s.product_id = p.id
        """
        if active_only:
            query += " WHERE c.is_active = 1 "
        query += " GROUP BY c.id ORDER BY c.id ASC"
        with self._connect() as conn:
            return conn.execute(query).fetchall()

    def get_category(self, category_id: int) -> sqlite3.Row | None:
        with self._connect() as conn:
            return conn.execute(
                "SELECT * FROM categories WHERE id = ?", (category_id,)
            ).fetchone()

    def toggle_category(self, category_id: int) -> bool | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT is_active FROM categories WHERE id = ?", (category_id,)
            ).fetchone()
            if not row:
                return None
            new_state = 0 if row["is_active"] else 1
            conn.execute(
                "UPDATE categories SET is_active = ? WHERE id = ?",
                (new_state, category_id),
            )
            return bool(new_state)

    def create_product(
        self,
        category_id: int,
        name: str,
        price_cents: int,
        description: str = "",
        product_type: str = "account",
        input_label: str = "Player ID / Account Info",
    ) -> int:
        if price_cents <= 0:
            raise ValueError("Price must be greater than zero")
        ptype = product_type if product_type in ("account", "service") else "account"
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO products (
                    category_id, name, description, price_cents,
                    product_type, input_label, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    category_id,
                    name.strip(),
                    description.strip(),
                    price_cents,
                    ptype,
                    input_label.strip() or "Player ID / Account Info",
                    _utc_now(),
                ),
            )
            return int(cur.lastrowid)

    def list_products(
        self,
        category_id: int | None = None,
        active_only: bool = True,
        search: str = "",
    ) -> list[sqlite3.Row]:
        conditions: list[str] = []
        params: list[object] = []
        if category_id is not None:
            conditions.append("p.category_id = ?")
            params.append(category_id)
        if active_only:
            conditions.append("p.is_active = 1 AND c.is_active = 1")
        cleaned_search = search.strip()
        if cleaned_search:
            conditions.append("(LOWER(p.name) LIKE ? OR LOWER(p.description) LIKE ?)")
            like = f"%{cleaned_search.lower()}%"
            params.extend([like, like])
        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        query = f"""
            SELECT p.*,
                c.name AS category_name,
                COALESCE(SUM(CASE WHEN s.is_sold = 0 THEN 1 ELSE 0 END), 0) AS stock_count
            FROM products p
            JOIN categories c ON c.id = p.category_id
            LEFT JOIN stock_items s ON s.product_id = p.id
            {where_clause}
            GROUP BY p.id
            ORDER BY p.id ASC
        """
        with self._connect() as conn:
            return conn.execute(query, params).fetchall()

    def get_product(self, product_id: int) -> sqlite3.Row | None:
        with self._connect() as conn:
            return conn.execute(
                """
                SELECT p.*,
                    c.name AS category_name,
                    COALESCE(SUM(CASE WHEN s.is_sold = 0 THEN 1 ELSE 0 END), 0) AS stock_count
                FROM products p
                JOIN categories c ON c.id = p.category_id
                LEFT JOIN stock_items s ON s.product_id = p.id
                WHERE p.id = ?
                GROUP BY p.id
                """,
                (product_id,),
            ).fetchone()

    def update_product_price(self, product_id: int, price_cents: int) -> bool:
        if price_cents <= 0:
            raise ValueError("Price must be greater than zero")
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE products SET price_cents = ? WHERE id = ?",
                (price_cents, product_id),
            )
            return cur.rowcount > 0

    def update_product_name(self, product_id: int, name: str) -> bool:
        cleaned = name.strip()
        if not cleaned:
            raise ValueError("Name cannot be empty")
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE products SET name = ? WHERE id = ?",
                (cleaned, product_id),
            )
            return cur.rowcount > 0

    def update_product_description(self, product_id: int, description: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE products SET description = ? WHERE id = ?",
                (description.strip(), product_id),
            )
            return cur.rowcount > 0

    def update_product_type(
        self, product_id: int, product_type: str, input_label: str = "Player ID / Account Info"
    ) -> bool:
        ptype = product_type if product_type in ("account", "service") else "account"
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE products SET product_type = ?, input_label = ? WHERE id = ?",
                (ptype, input_label.strip() or "Player ID / Account Info", product_id),
            )
            return cur.rowcount > 0

    def delete_product(self, product_id: int) -> bool:
        with self._connect() as conn:
            has_orders = conn.execute(
                "SELECT 1 FROM orders WHERE product_id = ? LIMIT 1", (product_id,)
            ).fetchone()
            if has_orders:
                conn.execute(
                    "UPDATE products SET is_active = 0 WHERE id = ?", (product_id,)
                )
                return False
            cur = conn.execute("DELETE FROM products WHERE id = ?", (product_id,))
            return cur.rowcount > 0

    def toggle_product(self, product_id: int) -> bool | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT is_active FROM products WHERE id = ?", (product_id,)
            ).fetchone()
            if not row:
                return None
            new_state = 0 if row["is_active"] else 1
            conn.execute(
                "UPDATE products SET is_active = ? WHERE id = ?",
                (new_state, product_id),
            )
            return bool(new_state)

    def add_stock_bulk(self, product_id: int, credentials: list[str]) -> int:
        cleaned = [line.strip() for line in credentials if line.strip()]
        if not cleaned:
            return 0
        now = _utc_now()
        with self._connect() as conn:
            conn.executemany(
                "INSERT INTO stock_items (product_id, credential, added_at) VALUES (?, ?, ?)",
                [(product_id, cred, now) for cred in cleaned],
            )
        return len(cleaned)

    def clear_unsold_stock(self, product_id: int) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM stock_items WHERE product_id = ? AND is_sold = 0",
                (product_id,),
            )
            return cur.rowcount

    # --- Atomic Purchases ---

    def _execute_order_line(
        self,
        conn: sqlite3.Connection,
        user_id: int,
        product: sqlite3.Row,
        quantity: int,
        delivery_input: str,
        package_name: str,
        unit_cents: int,
        discount_cents: int,
        coupon_code: str,
        payment_method: str,
        now: str,
    ) -> tuple[int, str, list[str]]:
        ptype = str(product["product_type"] or "account")
        clean_input = delivery_input.strip()
        if ptype == "service" and not clean_input:
            raise PurchaseError(
                f"Please enter your {product['input_label'] or 'Player ID / Account Info'}."
            )

        stock_rows: list[sqlite3.Row] = []
        if ptype == "account":
            stock_rows = conn.execute(
                """
                SELECT id, credential FROM stock_items
                WHERE product_id = ? AND is_sold = 0
                ORDER BY id ASC
                LIMIT ?
                """,
                (int(product["id"]), quantity),
            ).fetchall()
            if len(stock_rows) < quantity:
                raise PurchaseError(
                    f"Not enough stock for {product['name']} (requested {quantity}, available {len(stock_rows)})."
                )

        subtotal = unit_cents * quantity
        final_total = max(1, subtotal - discount_cents)
        order_status = "completed" if ptype == "account" else "pending"
        tracking_code = f"TS-{secrets.token_hex(3).upper()}"
        display_name = (
            f"{product['name']} ({package_name})" if package_name else str(product["name"])
        )

        order_cur = conn.execute(
            """
            INSERT INTO orders (
                user_id, product_id, product_name, package_name, quantity,
                total_cents, discount_cents, coupon_code, delivery_input,
                status, tracking_code, payment_method, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                int(product["id"]),
                display_name,
                package_name,
                quantity,
                final_total,
                discount_cents,
                coupon_code,
                clean_input,
                order_status,
                tracking_code,
                payment_method,
                now,
                now,
            ),
        )
        order_id = int(order_cur.lastrowid)

        if stock_rows:
            stock_ids = [int(r["id"]) for r in stock_rows]
            placeholders = ",".join("?" for _ in stock_ids)
            conn.execute(
                f"""
                UPDATE stock_items
                SET is_sold = 1, sold_to_user_id = ?, order_id = ?, sold_at = ?
                WHERE id IN ({placeholders})
                """,
                [user_id, order_id, now, *stock_ids],
            )

        return order_id, order_status, [str(r["credential"]) for r in stock_rows]

    def purchase_product(
        self,
        user_id: int,
        product_id: int,
        quantity: int = 1,
        delivery_input: str = "",
        package_name: str = "",
        coupon_code: str = "",
        payment_method: str = "wallet",
    ) -> PurchaseResult:
        if quantity <= 0:
            raise PurchaseError("Quantity must be at least 1.")

        now = _utc_now()
        with self._connect(immediate=True) as conn:
            user = conn.execute(
                "SELECT user_id, balance_cents, loyalty_points, is_banned FROM users WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            if not user:
                raise PurchaseError("User account not found. Please sign in first.")
            if user["is_banned"]:
                raise PurchaseError("Your account has been suspended.")

            product = conn.execute(
                """
                SELECT id, name, price_cents, product_type, input_label,
                    discount_percent, packages_json, is_active
                FROM products WHERE id = ?
                """,
                (product_id,),
            ).fetchone()
            if not product or not product["is_active"]:
                raise PurchaseError("This product is currently unavailable.")

            unit_cents, resolved_pkg = self.resolve_unit_price_cents(product, package_name)
            subtotal_cents = unit_cents * quantity
            disc_cents = 0
            applied_code = ""
            if coupon_code.strip():
                try:
                    disc_cents, applied_code = self.compute_coupon_discount(
                        conn, coupon_code, subtotal_cents
                    )
                except ValueError as exc:
                    raise PurchaseError(str(exc)) from exc

            total_cents = max(1, subtotal_cents - disc_cents)
            if int(user["balance_cents"]) < total_cents:
                raise PurchaseError(
                    f"Insufficient balance. Needed {total_cents}, available {user['balance_cents']}."
                )

            order_id, order_status, creds = self._execute_order_line(
                conn,
                user_id,
                product,
                quantity,
                delivery_input,
                resolved_pkg,
                unit_cents,
                disc_cents,
                applied_code,
                payment_method,
                now,
            )

            if applied_code:
                conn.execute(
                    "UPDATE coupons SET used_count = used_count + 1 WHERE UPPER(code) = ?",
                    (applied_code,),
                )

            new_balance = int(user["balance_cents"]) - total_cents
            earned_pts = max(1, total_cents // 10)  # 10 pts per $1 spent
            conn.execute(
                "UPDATE users SET balance_cents = ?, loyalty_points = loyalty_points + ? WHERE user_id = ?",
                (new_balance, earned_pts, user_id),
            )
            self._record_wallet_tx(
                conn,
                user_id,
                "purchase",
                -total_cents,
                new_balance,
                reference=f"Order #{order_id}",
                description=f"Purchased {product['name']} x{quantity}",
            )
            conn.execute(
                """
                INSERT INTO notifications (user_id, title, message, link, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    f"Order #{order_id} {'Delivered' if order_status == 'completed' else 'Placed'}",
                    f"{product['name']} x{quantity} ({order_status})",
                    f"/orders/{order_id}",
                    now,
                ),
            )

            return PurchaseResult(
                order_id=order_id,
                product_name=str(product["name"]),
                quantity=quantity,
                total_cents=total_cents,
                new_balance_cents=new_balance,
                credentials=creds,
                status=order_status,
                delivery_input=delivery_input.strip(),
            )

    def checkout_cart(
        self, user_id: int, coupon_code: str = "", use_loyalty_points: bool = False
    ) -> list[PurchaseResult]:
        now = _utc_now()
        with self._connect(immediate=True) as conn:
            user = conn.execute(
                "SELECT user_id, balance_cents, loyalty_points, is_banned FROM users WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            if not user:
                raise PurchaseError("User account not found.")
            if user["is_banned"]:
                raise PurchaseError("Your account has been suspended.")

            cart_rows = conn.execute(
                """
                SELECT ci.*, p.id AS pid, p.name, p.price_cents, p.product_type,
                    p.input_label, p.discount_percent, p.packages_json, p.is_active
                FROM cart_items ci
                JOIN products p ON p.id = ci.product_id
                WHERE ci.user_id = ?
                ORDER BY ci.id ASC
                """,
                (user_id,),
            ).fetchall()
            if not cart_rows:
                raise PurchaseError("Your shopping cart is empty.")

            prepared: list[tuple[sqlite3.Row, int, str, int, str]] = []
            subtotal_cents = 0
            for crow in cart_rows:
                if not crow["is_active"]:
                    raise PurchaseError(f"{crow['name']} is no longer available.")
                unit_cents, pkg_name = self.resolve_unit_price_cents(
                    crow, str(crow["package_name"])
                )
                qty = int(crow["quantity"])
                subtotal_cents += unit_cents * qty
                prepared.append((crow, qty, pkg_name, unit_cents, str(crow["delivery_input"])))

            disc_cents = 0
            applied_code = ""
            if coupon_code.strip():
                try:
                    disc_cents, applied_code = self.compute_coupon_discount(
                        conn, coupon_code, subtotal_cents
                    )
                except ValueError as exc:
                    raise PurchaseError(str(exc)) from exc

            after_coupon = max(1, subtotal_cents - disc_cents)
            pts_used = 0
            if use_loyalty_points and int(user["loyalty_points"]) >= 100 and after_coupon > 100:
                pts_used = min(int(user["loyalty_points"]), after_coupon - 1)
                disc_cents += pts_used

            total_cents = max(1, subtotal_cents - disc_cents)
            if int(user["balance_cents"]) < total_cents:
                raise PurchaseError("Insufficient wallet balance to complete cart checkout.")

            results: list[PurchaseResult] = []
            remaining_disc = disc_cents
            cur_balance = int(user["balance_cents"])

            for idx, (prod_row, qty, pkg_name, unit_cents, deliv_input) in enumerate(prepared):
                line_sub = unit_cents * qty
                if idx == len(prepared) - 1:
                    line_disc = min(remaining_disc, max(0, line_sub - 1))
                else:
                    line_disc = min(
                        remaining_disc,
                        (disc_cents * line_sub) // max(1, subtotal_cents),
                        max(0, line_sub - 1),
                    )
                remaining_disc -= line_disc
                line_total = max(1, line_sub - line_disc)

                oid, ostatus, creds = self._execute_order_line(
                    conn,
                    user_id,
                    prod_row,
                    qty,
                    deliv_input,
                    pkg_name,
                    unit_cents,
                    line_disc,
                    applied_code if idx == 0 else "",
                    "wallet",
                    now,
                )
                cur_balance -= line_total
                results.append(
                    PurchaseResult(
                        order_id=oid,
                        product_name=str(prod_row["name"]),
                        quantity=qty,
                        total_cents=line_total,
                        new_balance_cents=cur_balance,
                        credentials=creds,
                        status=ostatus,
                        delivery_input=deliv_input,
                    )
                )

            if applied_code:
                conn.execute(
                    "UPDATE coupons SET used_count = used_count + 1 WHERE UPPER(code) = ?",
                    (applied_code,),
                )

            earned_pts = max(1, total_cents // 10)
            new_pts = int(user["loyalty_points"]) - pts_used + earned_pts
            conn.execute(
                "UPDATE users SET balance_cents = ?, loyalty_points = ? WHERE user_id = ?",
                (cur_balance, max(0, new_pts), user_id),
            )
            self._record_wallet_tx(
                conn,
                user_id,
                "cart_checkout",
                -total_cents,
                cur_balance,
                reference=f"{len(results)} item(s)",
                description="Cart checkout",
            )
            conn.execute("DELETE FROM cart_items WHERE user_id = ?", (user_id,))
            return results

    def list_orders(self, status: str | None = None, limit: int = 60) -> list[sqlite3.Row]:
        with self._connect() as conn:
            if status:
                return conn.execute(
                    """
                    SELECT o.*, u.username, u.full_name
                    FROM orders o
                    JOIN users u ON u.user_id = o.user_id
                    WHERE o.status = ?
                    ORDER BY o.id DESC
                    LIMIT ?
                    """,
                    (status, limit),
                ).fetchall()
            return conn.execute(
                """
                SELECT o.*, u.username, u.full_name
                FROM orders o
                JOIN users u ON u.user_id = o.user_id
                ORDER BY CASE WHEN o.status = 'pending' THEN 0 ELSE 1 END, o.id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

    def update_service_order(
        self, order_id: int, action: str, admin_note: str = ""
    ) -> sqlite3.Row:
        if action not in ("complete", "refund"):
            raise PurchaseError("Invalid order action.")
        with self._connect(immediate=True) as conn:
            order = conn.execute(
                "SELECT * FROM orders WHERE id = ?", (order_id,)
            ).fetchone()
            if not order:
                raise PurchaseError("Order not found.")
            if order["status"] != "pending":
                raise PurchaseError(f"Order #{order_id} is already {order['status']}.")

            new_status = "completed" if action == "complete" else "refunded"
            conn.execute(
                "UPDATE orders SET status = ?, admin_note = ?, updated_at = ? WHERE id = ?",
                (new_status, admin_note.strip(), _utc_now(), order_id),
            )
            if action == "refund":
                conn.execute(
                    "UPDATE users SET balance_cents = balance_cents + ? WHERE user_id = ?",
                    (int(order["total_cents"]), int(order["user_id"])),
                )
                new_bal = conn.execute(
                    "SELECT balance_cents FROM users WHERE user_id = ?",
                    (int(order["user_id"]),),
                ).fetchone()[0]
                self._record_wallet_tx(
                    conn,
                    int(order["user_id"]),
                    "order_refund",
                    int(order["total_cents"]),
                    int(new_bal),
                    reference=f"Order #{order_id}",
                    description=f"Refund for {order['product_name']}",
                )
            conn.execute(
                "INSERT INTO notifications (user_id, title, message, link, created_at) VALUES (?, ?, ?, ?, ?)",
                (
                    int(order["user_id"]),
                    f"Order #{order_id} {new_status.title()}",
                    admin_note.strip() or f"Your order {order['product_name']} is now {new_status}.",
                    f"/orders/{order_id}",
                    _utc_now(),
                ),
            )
            return conn.execute(
                "SELECT * FROM orders WHERE id = ?", (order_id,)
            ).fetchone()

    def list_user_orders(self, user_id: int, limit: int = 10) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute(
                """
                SELECT * FROM orders
                WHERE user_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (user_id, limit),
            ).fetchall()

    def get_order_details(
        self, order_id: int, user_id: int | None = None
    ) -> tuple[sqlite3.Row, list[str]] | None:
        with self._connect() as conn:
            if user_id is not None:
                order = conn.execute(
                    "SELECT * FROM orders WHERE id = ? AND user_id = ?",
                    (order_id, user_id),
                ).fetchone()
            else:
                order = conn.execute(
                    "SELECT * FROM orders WHERE id = ?", (order_id,)
                ).fetchone()
            if not order:
                return None
            items = conn.execute(
                "SELECT credential FROM stock_items WHERE order_id = ? ORDER BY id ASC",
                (order_id,),
            ).fetchall()
            return order, [str(item["credential"]) for item in items]

    # --- Top-Ups ---

    def create_topup(
        self,
        user_id: int,
        method: str,
        paid_amount: str,
        paid_currency: str,
        credit_cents: int,
        reference_id: str,
        screenshot_file_id: str | None = None,
    ) -> int:
        if credit_cents <= 0:
            raise TopupError("Credit amount must be positive.")
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO topups (
                    user_id, method, paid_amount, paid_currency,
                    credit_cents, reference_id, screenshot_file_id,
                    status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (
                    user_id,
                    method,
                    paid_amount,
                    paid_currency,
                    credit_cents,
                    reference_id.strip(),
                    screenshot_file_id,
                    _utc_now(),
                ),
            )
            return int(cur.lastrowid)

    def get_topup(self, topup_id: int) -> sqlite3.Row | None:
        with self._connect() as conn:
            return conn.execute(
                """
                SELECT t.*, u.username, u.full_name
                FROM topups t
                JOIN users u ON u.user_id = t.user_id
                WHERE t.id = ?
                """,
                (topup_id,),
            ).fetchone()

    def list_pending_topups(self, limit: int = 20) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute(
                """
                SELECT t.*, u.username, u.full_name
                FROM topups t
                JOIN users u ON u.user_id = t.user_id
                WHERE t.status = 'pending'
                ORDER BY t.id ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

    def list_all_topups(self, limit: int = 50) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute(
                """
                SELECT t.*, u.username, u.full_name
                FROM topups t
                JOIN users u ON u.user_id = t.user_id
                ORDER BY CASE WHEN t.status = 'pending' THEN 0 ELSE 1 END, t.id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

    def list_user_topups(self, user_id: int, limit: int = 10) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute(
                "SELECT * FROM topups WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()

    def approve_topup(self, topup_id: int, admin_id: int) -> tuple[sqlite3.Row, int]:
        now = _utc_now()
        with self._connect(immediate=True) as conn:
            topup = conn.execute(
                "SELECT * FROM topups WHERE id = ?", (topup_id,)
            ).fetchone()
            if not topup:
                raise TopupError("Top-up request not found.")
            if topup["status"] != "pending":
                raise TopupError(f"Top-up #{topup_id} is already {topup['status']}.")

            conn.execute(
                """
                UPDATE topups
                SET status = 'approved', reviewed_by = ?, reviewed_at = ?
                WHERE id = ?
                """,
                (admin_id, now, topup_id),
            )
            conn.execute(
                "UPDATE users SET balance_cents = balance_cents + ? WHERE user_id = ?",
                (int(topup["credit_cents"]), int(topup["user_id"])),
            )
            user_row = conn.execute(
                "SELECT balance_cents, referred_by_user_id, username FROM users WHERE user_id = ?",
                (int(topup["user_id"]),),
            ).fetchone()
            new_bal = int(user_row["balance_cents"])
            self._record_wallet_tx(
                conn,
                int(topup["user_id"]),
                "topup_approved",
                int(topup["credit_cents"]),
                new_bal,
                reference=f"Top-up #{topup_id} ({topup['method']})",
                description=f"Approved deposit {topup['paid_amount']} {topup['paid_currency']}",
            )
            conn.execute(
                "INSERT INTO notifications (user_id, title, message, link, created_at) VALUES (?, ?, ?, ?, ?)",
                (
                    int(topup["user_id"]),
                    f"Top-Up #{topup_id} Approved",
                    f"Credited {int(topup['credit_cents']) / 100:.2f} to your wallet via {topup['method'].upper()}.",
                    "/account",
                    now,
                ),
            )
            # Credit referral bonus if user was referred
            referrer_id = user_row["referred_by_user_id"]
            if referrer_id:
                pct_row = conn.execute(
                    "SELECT value FROM settings WHERE key = 'referral_bonus_percent'"
                ).fetchone()
                try:
                    pct = max(0, min(25, int(float(pct_row["value"])))) if pct_row else 0
                except Exception:
                    pct = 0
                bonus_cents = (int(topup["credit_cents"]) * pct) // 100
                if bonus_cents > 0:
                    conn.execute(
                        "UPDATE users SET balance_cents = balance_cents + ? WHERE user_id = ?",
                        (bonus_cents, int(referrer_id)),
                    )
                    ref_bal = conn.execute(
                        "SELECT balance_cents FROM users WHERE user_id = ?",
                        (int(referrer_id),),
                    ).fetchone()
                    if ref_bal:
                        self._record_wallet_tx(
                            conn,
                            int(referrer_id),
                            "referral_bonus",
                            bonus_cents,
                            int(ref_bal["balance_cents"]),
                            reference=f"Top-up #{topup_id}",
                            description=f"{pct}% referral reward from {user_row['username'] or 'friend'}",
                        )
            return topup, new_bal

    def reject_topup(self, topup_id: int, admin_id: int) -> sqlite3.Row:
        now = _utc_now()
        with self._connect(immediate=True) as conn:
            topup = conn.execute(
                "SELECT * FROM topups WHERE id = ?", (topup_id,)
            ).fetchone()
            if not topup:
                raise TopupError("Top-up request not found.")
            if topup["status"] != "pending":
                raise TopupError(f"Top-up #{topup_id} is already {topup['status']}.")

            conn.execute(
                """
                UPDATE topups
                SET status = 'rejected', reviewed_by = ?, reviewed_at = ?
                WHERE id = ?
                """,
                (admin_id, now, topup_id),
            )
            return topup

    # --- Admin Analytics ---

    def get_dashboard_stats(self) -> dict[str, int]:
        with self._connect() as conn:
            users_cnt = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            orders_row = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(total_cents), 0) FROM orders WHERE status != 'refunded'"
            ).fetchone()
            pending_orders = conn.execute(
                "SELECT COUNT(*) FROM orders WHERE status = 'pending'"
            ).fetchone()[0]
            pending_cnt = conn.execute(
                "SELECT COUNT(*) FROM topups WHERE status = 'pending'"
            ).fetchone()[0]
            approved_sum = conn.execute(
                "SELECT COALESCE(SUM(credit_cents), 0) FROM topups WHERE status = 'approved'"
            ).fetchone()[0]
            unsold_stock = conn.execute(
                "SELECT COUNT(*) FROM stock_items WHERE is_sold = 0"
            ).fetchone()[0]
            return {
                "users_count": int(users_cnt),
                "orders_count": int(orders_row[0]),
                "pending_orders": int(pending_orders),
                "revenue_cents": int(orders_row[1]),
                "pending_topups": int(pending_cnt),
                "approved_topups_cents": int(approved_sum),
                "unsold_stock": int(unsold_stock),
            }

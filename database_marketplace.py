"""Extended marketplace SQLite operations: cart, coupons, tickets, refunds, API keys, and analytics."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
from datetime import datetime, timezone


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _slugify(text: str) -> str:
    cleaned = "".join(ch.lower() if ch.isalnum() else "-" for ch in text.strip())
    while "--" in cleaned:
        cleaned = cleaned.replace("--", "-")
    return cleaned.strip("-") or "item"


def parse_packages(packages_json: str | None) -> list[dict[str, object]]:
    if not packages_json:
        return []
    try:
        data = json.loads(packages_json)
        if isinstance(data, list):
            out: list[dict[str, object]] = []
            for entry in data:
                if isinstance(entry, dict) and entry.get("name") and int(entry.get("price_cents", 0)) > 0:
                    out.append(
                        {
                            "name": str(entry["name"]).strip(),
                            "price_cents": int(entry["price_cents"]),
                        }
                    )
            return out
    except Exception:
        pass
    return []


def discounted_cents(base_cents: int, discount_percent: int) -> int:
    pct = max(0, min(90, int(discount_percent or 0)))
    if pct == 0:
        return base_cents
    return max(1, (base_cents * (100 - pct) + 50) // 100)


STARTER_CATEGORIES = [
    ("PUBG Mobile UC", "Instant PUBG Mobile Unknown Cash top-ups by Player ID", "🎯", "pubg.svg"),
    ("Free Fire Diamonds", "Fast Free Fire Diamonds & memberships by UID", "💎", "freefire.svg"),
    ("Mobile Legends Diamonds", "MLBB Diamonds & Twilight Pass top-ups", "⚔️", "mlbb.svg"),
    ("Call of Duty Points", "COD Mobile CP top-ups & bundles", "🎖️", "cod.svg"),
    ("Roblox", "Robux gift cards and instant digital codes", "🧱", "roblox.svg"),
    ("Steam Gift Cards", "Global & regional Steam Wallet digital codes", "🎮", "steam.svg"),
    ("PlayStation Gift Cards", "PSN wallet codes & PS Plus vouchers", "🕹️", "psn.svg"),
    ("Xbox Gift Cards", "Xbox Live & Game Pass Ultimate codes", "🟩", "xbox.svg"),
    ("Google Play Gift Cards", "US & Global Google Play redeem codes", "▶️", "gplay.svg"),
    ("Apple Gift Cards", "App Store & iTunes gift card codes", "🍎", "apple.svg"),
    ("Telegram Premium", "Official Telegram Premium 3, 6 & 12-month gifts", "✈️", "telegram.svg"),
    ("Discord Nitro", "Discord Nitro Monthly & Yearly subscriptions", "🎧", "discord.svg"),
    ("Other Digital Products", "Software keys, streaming & verified digital accounts", "🌐", "digital.svg"),
]

STARTER_PRODUCTS = [
    (
        "PUBG Mobile UC",
        "PUBG Mobile UC Top-Up",
        "Fast direct UC delivery to your PUBG Player ID. Works globally excluding CN/JP/KR.",
        99,
        "service",
        "PUBG Player ID",
        "/static/img/products/pubg.svg",
        "Global",
        "Fast UID Top-Up",
        "featured,popular,trending",
        0,
        [
            {"name": "60 UC", "price_cents": 99},
            {"name": "325 UC", "price_cents": 499},
            {"name": "660 UC", "price_cents": 979},
            {"name": "1800 UC", "price_cents": 2449},
            {"name": "3850 UC", "price_cents": 4899},
        ],
    ),
    (
        "Free Fire Diamonds",
        "Free Fire Diamonds Top-Up",
        "Official Free Fire Diamonds delivered directly to your Player UID in minutes.",
        115,
        "service",
        "Free Fire UID",
        "/static/img/products/freefire.svg",
        "Global",
        "Fast UID Top-Up",
        "featured,popular,offer",
        10,
        [
            {"name": "100 + 10 Diamonds", "price_cents": 115},
            {"name": "310 + 31 Diamonds", "price_cents": 340},
            {"name": "520 + 52 Diamonds", "price_cents": 560},
            {"name": "1060 + 106 Diamonds", "price_cents": 1099},
            {"name": "Weekly Membership", "price_cents": 199},
        ],
    ),
    (
        "Mobile Legends Diamonds",
        "Mobile Legends Diamonds",
        "Instant MLBB Diamonds by User ID & Zone ID (format: 12345678 (1234)).",
        149,
        "service",
        "User ID & Zone ID",
        "/static/img/products/mlbb.svg",
        "Global",
        "Fast UID Top-Up",
        "popular,trending",
        0,
        [
            {"name": "86 Diamonds", "price_cents": 149},
            {"name": "172 Diamonds", "price_cents": 295},
            {"name": "257 Diamonds", "price_cents": 439},
            {"name": "706 Diamonds", "price_cents": 1190},
        ],
    ),
    (
        "Call of Duty Points",
        "Call of Duty Mobile CP",
        "Direct COD Mobile CP top-up for Battle Pass & Mythic draws.",
        125,
        "service",
        "CODM OpenID / UID",
        "/static/img/products/cod.svg",
        "Global",
        "Fast UID Top-Up",
        "trending,new",
        0,
        [
            {"name": "80 CP", "price_cents": 125},
            {"name": "420 CP", "price_cents": 499},
            {"name": "880 CP", "price_cents": 999},
            {"name": "2400 CP", "price_cents": 2499},
        ],
    ),
    (
        "Roblox",
        "Roblox Digital Gift Card",
        "Redeemable for Robux or Roblox Premium worldwide.",
        1000,
        "service",
        "Delivery Email",
        "/static/img/products/roblox.svg",
        "Global (USD)",
        "Digital Code Delivery",
        "popular,new",
        0,
        [
            {"name": "$10 Roblox Card (800 Robux)", "price_cents": 1000},
            {"name": "$25 Roblox Card", "price_cents": 2450},
            {"name": "$50 Roblox Card", "price_cents": 4850},
        ],
    ),
    (
        "Steam Gift Cards",
        "Steam Wallet Gift Card",
        "Official Steam Wallet digital gift code delivered straight to your account.",
        500,
        "account",
        "Email / Auto Stock",
        "/static/img/products/steam.svg",
        "Global / USD",
        "Instant Auto-Delivery",
        "featured,popular",
        0,
        [],
    ),
    (
        "PlayStation Gift Cards",
        "PlayStation Store Gift Card (US)",
        "PSN Wallet top-up voucher for PS4 & PS5 games, add-ons, and PS Plus.",
        1000,
        "service",
        "Delivery Email",
        "/static/img/products/psn.svg",
        "United States",
        "Digital Code Delivery",
        "trending",
        0,
        [
            {"name": "$10 PSN Code", "price_cents": 1049},
            {"name": "$25 PSN Code", "price_cents": 2549},
            {"name": "$50 PSN Code", "price_cents": 4999},
        ],
    ),
    (
        "Xbox Gift Cards",
        "Xbox & Game Pass Ultimate",
        "Xbox digital wallet codes and Game Pass Ultimate subscriptions.",
        1000,
        "service",
        "Delivery Email",
        "/static/img/products/xbox.svg",
        "Global",
        "Digital Code Delivery",
        "new",
        0,
        [
            {"name": "$10 Xbox Card", "price_cents": 1029},
            {"name": "1 Month Game Pass Ultimate", "price_cents": 1499},
        ],
    ),
    (
        "Google Play Gift Cards",
        "Google Play Store Card (US)",
        "Redeemable on US Google Play accounts for apps, games, and subscriptions.",
        1000,
        "service",
        "Delivery Email",
        "/static/img/products/gplay.svg",
        "United States",
        "Digital Code Delivery",
        "popular,offer",
        5,
        [
            {"name": "$10 Google Play", "price_cents": 1049},
            {"name": "$25 Google Play", "price_cents": 2599},
            {"name": "$50 Google Play", "price_cents": 5099},
        ],
    ),
    (
        "Apple Gift Cards",
        "Apple App Store & iTunes Card",
        "Official Apple gift card code for App Store, iCloud+, and Apple Music.",
        1000,
        "service",
        "Delivery Email",
        "/static/img/products/apple.svg",
        "United States",
        "Digital Code Delivery",
        "new",
        0,
        [
            {"name": "$10 Apple Card", "price_cents": 1049},
            {"name": "$25 Apple Card", "price_cents": 2579},
        ],
    ),
    (
        "Telegram Premium",
        "Telegram Premium Gift Subscription",
        "No login required — enter your Telegram @username and receive Premium activation.",
        1399,
        "service",
        "Telegram @username",
        "/static/img/products/telegram.svg",
        "Global",
        "Gift Activation",
        "featured,trending,offer",
        10,
        [
            {"name": "3 Months Telegram Premium", "price_cents": 1399},
            {"name": "6 Months Telegram Premium", "price_cents": 2199},
            {"name": "12 Months Telegram Premium", "price_cents": 3799},
        ],
    ),
    (
        "Discord Nitro",
        "Discord Nitro Full Subscription",
        "Unlock HD streaming, 2 server boosts, and custom profiles with Discord Nitro.",
        949,
        "service",
        "Discord Email / Username",
        "/static/img/products/discord.svg",
        "Global",
        "Gift Link / Activation",
        "popular,offer",
        5,
        [
            {"name": "1 Month Nitro Boost", "price_cents": 949},
            {"name": "12 Months Nitro Boost", "price_cents": 8999},
        ],
    ),
    (
        "Other Digital Products",
        "Verified Streaming & Digital Account",
        "Private verified digital account with instant auto-delivery once stock is loaded.",
        499,
        "account",
        "Instant Auto-Delivery",
        "/static/img/products/digital.svg",
        "Global",
        "Instant Auto-Delivery",
        "new",
        0,
        [],
    ),
]


class MarketplaceMixin:
    """Mixin adding cart, wishlist, coupons, referrals, ledger, tickets, refunds, and API tables."""

    def _init_marketplace_schema(self, conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS cart_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
                product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
                package_name TEXT NOT NULL DEFAULT '',
                quantity INTEGER NOT NULL DEFAULT 1,
                delivery_input TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS saved_products (
                user_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
                product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL,
                PRIMARY KEY (user_id, product_id)
            );

            CREATE TABLE IF NOT EXISTS recently_viewed (
                user_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
                product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
                viewed_at TEXT NOT NULL,
                PRIMARY KEY (user_id, product_id)
            );

            CREATE TABLE IF NOT EXISTS coupons (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT NOT NULL UNIQUE,
                discount_type TEXT NOT NULL DEFAULT 'percent',
                discount_value INTEGER NOT NULL,
                min_order_cents INTEGER NOT NULL DEFAULT 0,
                max_uses INTEGER NOT NULL DEFAULT 0,
                used_count INTEGER NOT NULL DEFAULT 0,
                is_active INTEGER NOT NULL DEFAULT 1,
                expires_at TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS wallet_transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(user_id),
                tx_type TEXT NOT NULL,
                amount_cents INTEGER NOT NULL,
                balance_after_cents INTEGER NOT NULL,
                reference TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                message TEXT NOT NULL,
                link TEXT NOT NULL DEFAULT '',
                is_read INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS support_tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(user_id),
                subject TEXT NOT NULL,
                order_id INTEGER,
                status TEXT NOT NULL DEFAULT 'open',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS ticket_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_id INTEGER NOT NULL REFERENCES support_tickets(id) ON DELETE CASCADE,
                sender_role TEXT NOT NULL,
                sender_name TEXT NOT NULL,
                message TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS refund_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id INTEGER NOT NULL REFERENCES orders(id),
                user_id INTEGER NOT NULL REFERENCES users(user_id),
                reason TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                admin_note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                reviewed_at TEXT
            );

            CREATE TABLE IF NOT EXISTS api_keys (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                key_prefix TEXT NOT NULL,
                key_hash TEXT NOT NULL UNIQUE,
                environment TEXT NOT NULL DEFAULT 'live',
                rate_limit_per_min INTEGER NOT NULL DEFAULT 60,
                is_active INTEGER NOT NULL DEFAULT 1,
                last_used_at TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS api_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                api_key_id INTEGER REFERENCES api_keys(id) ON DELETE SET NULL,
                user_id INTEGER,
                method TEXT NOT NULL,
                endpoint TEXT NOT NULL,
                status_code INTEGER NOT NULL,
                environment TEXT NOT NULL DEFAULT 'live',
                ip_address TEXT NOT NULL DEFAULT '',
                latency_ms INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS webhooks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL UNIQUE REFERENCES users(user_id) ON DELETE CASCADE,
                url TEXT NOT NULL,
                signing_secret TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1,
                last_status TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            """
        )

        # Safe additive migrations for existing tables
        self._ensure_column(conn, "users", "email", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column(conn, "users", "referral_code", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column(conn, "users", "referred_by_user_id", "INTEGER")
        self._ensure_column(conn, "users", "loyalty_points", "INTEGER NOT NULL DEFAULT 0")
        self._ensure_column(conn, "users", "preferred_lang", "TEXT NOT NULL DEFAULT 'en'")
        self._ensure_column(conn, "users", "preferred_currency", "TEXT NOT NULL DEFAULT 'USD'")
        self._ensure_column(conn, "users", "admin_role", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column(conn, "users", "api_balance_cents", "INTEGER NOT NULL DEFAULT 0")

        self._ensure_column(conn, "categories", "slug", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column(conn, "categories", "icon", "TEXT NOT NULL DEFAULT '🎮'")
        self._ensure_column(conn, "categories", "image_url", "TEXT NOT NULL DEFAULT '/static/img/products/default.svg'")
        self._ensure_column(conn, "categories", "sort_order", "INTEGER NOT NULL DEFAULT 100")

        self._ensure_column(conn, "products", "slug", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column(conn, "products", "image_url", "TEXT NOT NULL DEFAULT '/static/img/products/default.svg'")
        self._ensure_column(conn, "products", "region", "TEXT NOT NULL DEFAULT 'Global'")
        self._ensure_column(conn, "products", "delivery_method", "TEXT NOT NULL DEFAULT 'Instant Auto-Delivery'")
        self._ensure_column(conn, "products", "badges", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column(conn, "products", "discount_percent", "INTEGER NOT NULL DEFAULT 0")
        self._ensure_column(conn, "products", "packages_json", "TEXT NOT NULL DEFAULT '[]'")

        self._ensure_column(conn, "orders", "package_name", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column(conn, "orders", "discount_cents", "INTEGER NOT NULL DEFAULT 0")
        self._ensure_column(conn, "orders", "coupon_code", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column(conn, "orders", "tracking_code", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column(conn, "orders", "payment_method", "TEXT NOT NULL DEFAULT 'wallet'")
        self._ensure_column(conn, "orders", "updated_at", "TEXT NOT NULL DEFAULT ''")

        # Backfill referral codes for existing users
        missing_refs = conn.execute(
            "SELECT user_id FROM users WHERE referral_code = ''"
        ).fetchall()
        for row in missing_refs:
            code = f"TOP{secrets.token_hex(3).upper()}"
            conn.execute(
                "UPDATE users SET referral_code = ? WHERE user_id = ?",
                (code, int(row["user_id"])),
            )

    def seed_marketplace_catalog(self) -> None:
        """Seed standard TOPUPSHOP categories and starter products idempotently."""
        with self._connect() as conn:
            cat_ids: dict[str, int] = {}
            for idx, (name, desc, icon, img_file) in enumerate(STARTER_CATEGORIES, start=1):
                existing = conn.execute(
                    "SELECT id FROM categories WHERE LOWER(name) = LOWER(?)", (name,)
                ).fetchone()
                if existing:
                    cat_ids[name] = int(existing["id"])
                    conn.execute(
                        "UPDATE categories SET icon = ?, image_url = ?, slug = ? WHERE id = ? AND slug = ''",
                        (icon, f"/static/img/products/{img_file}", _slugify(name), int(existing["id"])),
                    )
                else:
                    cur = conn.execute(
                        """
                        INSERT INTO categories (name, description, slug, icon, image_url, sort_order, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            name,
                            desc,
                            _slugify(name),
                            icon,
                            f"/static/img/products/{img_file}",
                            idx,
                            _utc_now(),
                        ),
                    )
                    cat_ids[name] = int(cur.lastrowid)

            for (
                cat_name,
                prod_name,
                desc,
                price_cents,
                ptype,
                input_label,
                image_url,
                region,
                delivery_method,
                badges,
                discount_pct,
                packages,
            ) in STARTER_PRODUCTS:
                cid = cat_ids.get(cat_name)
                if not cid:
                    continue
                exists = conn.execute(
                    "SELECT id FROM products WHERE category_id = ? AND LOWER(name) = LOWER(?)",
                    (cid, prod_name),
                ).fetchone()
                if not exists:
                    conn.execute(
                        """
                        INSERT INTO products (
                            category_id, name, description, price_cents,
                            product_type, input_label, slug, image_url,
                            region, delivery_method, badges, discount_percent,
                            packages_json, created_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            cid,
                            prod_name,
                            desc,
                            price_cents,
                            ptype,
                            input_label,
                            _slugify(prod_name),
                            image_url,
                            region,
                            delivery_method,
                            badges,
                            discount_pct,
                            json.dumps(packages),
                            _utc_now(),
                        ),
                    )

    # --- Product & Catalog Enhancements ---

    def update_product_meta(
        self,
        product_id: int,
        *,
        image_url: str | None = None,
        region: str | None = None,
        delivery_method: str | None = None,
        badges: str | None = None,
        discount_percent: int | None = None,
        packages_json: str | None = None,
    ) -> None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
            if not row:
                return
            conn.execute(
                """
                UPDATE products
                SET image_url = ?, region = ?, delivery_method = ?,
                    badges = ?, discount_percent = ?, packages_json = ?
                WHERE id = ?
                """,
                (
                    (image_url if image_url is not None else row["image_url"]).strip() or "/static/img/products/default.svg",
                    (region if region is not None else row["region"]).strip() or "Global",
                    (delivery_method if delivery_method is not None else row["delivery_method"]).strip() or "Instant Auto-Delivery",
                    (badges if badges is not None else row["badges"]).strip(),
                    max(0, min(90, int(discount_percent if discount_percent is not None else row["discount_percent"]))),
                    packages_json if packages_json is not None else row["packages_json"],
                    product_id,
                ),
            )

    def resolve_unit_price_cents(
        self, product_row: sqlite3.Row, package_name: str = ""
    ) -> tuple[int, str]:
        """Return (effective_unit_cents, resolved_package_name) applying product discount."""
        packages = parse_packages(product_row["packages_json"])
        base_cents = int(product_row["price_cents"])
        chosen_name = ""
        if packages:
            if package_name:
                match = next((p for p in packages if p["name"] == package_name), None)
                if match:
                    base_cents = int(match["price_cents"])
                    chosen_name = str(match["name"])
            if not chosen_name:
                base_cents = int(packages[0]["price_cents"])
                chosen_name = str(packages[0]["name"])
        eff = discounted_cents(base_cents, int(product_row["discount_percent"] or 0))
        return eff, chosen_name

    # --- Wallet Ledger & Notifications ---

    def _record_wallet_tx(
        self,
        conn: sqlite3.Connection,
        user_id: int,
        tx_type: str,
        amount_cents: int,
        balance_after_cents: int,
        reference: str = "",
        description: str = "",
    ) -> None:
        conn.execute(
            """
            INSERT INTO wallet_transactions (
                user_id, tx_type, amount_cents, balance_after_cents, reference, description, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (user_id, tx_type, amount_cents, balance_after_cents, reference, description, _utc_now()),
        )

    def list_wallet_transactions(self, user_id: int, limit: int = 40) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute(
                "SELECT * FROM wallet_transactions WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()

    def create_notification(
        self, user_id: int, title: str, message: str, link: str = ""
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO notifications (user_id, title, message, link, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (user_id, title[:120], message[:400], link[:200], _utc_now()),
            )

    def list_notifications(self, user_id: int, limit: int = 20) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute(
                "SELECT * FROM notifications WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()

    def unread_notification_count(self, user_id: int) -> int:
        with self._connect() as conn:
            return int(
                conn.execute(
                    "SELECT COUNT(*) FROM notifications WHERE user_id = ? AND is_read = 0",
                    (user_id,),
                ).fetchone()[0]
            )

    def mark_notifications_read(self, user_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE notifications SET is_read = 1 WHERE user_id = ? AND is_read = 0",
                (user_id,),
            )

    # --- Wishlist & Recently Viewed ---

    def toggle_saved_product(self, user_id: int, product_id: int) -> bool:
        with self._connect() as conn:
            exists = conn.execute(
                "SELECT 1 FROM saved_products WHERE user_id = ? AND product_id = ?",
                (user_id, product_id),
            ).fetchone()
            if exists:
                conn.execute(
                    "DELETE FROM saved_products WHERE user_id = ? AND product_id = ?",
                    (user_id, product_id),
                )
                return False
            conn.execute(
                "INSERT OR IGNORE INTO saved_products (user_id, product_id, created_at) VALUES (?, ?, ?)",
                (user_id, product_id, _utc_now()),
            )
            return True

    def get_saved_product_ids(self, user_id: int) -> set[int]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT product_id FROM saved_products WHERE user_id = ?", (user_id,)
            ).fetchall()
            return {int(r["product_id"]) for r in rows}

    def list_saved_products(self, user_id: int) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute(
                """
                SELECT p.*, c.name AS category_name,
                    COALESCE(SUM(CASE WHEN s.is_sold = 0 THEN 1 ELSE 0 END), 0) AS stock_count
                FROM saved_products sp
                JOIN products p ON p.id = sp.product_id
                JOIN categories c ON c.id = p.category_id
                LEFT JOIN stock_items s ON s.product_id = p.id
                WHERE sp.user_id = ? AND p.is_active = 1
                GROUP BY p.id
                ORDER BY sp.created_at DESC
                """,
                (user_id,),
            ).fetchall()

    def record_recently_viewed(self, user_id: int, product_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO recently_viewed (user_id, product_id, viewed_at)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id, product_id) DO UPDATE SET viewed_at = excluded.viewed_at
                """,
                (user_id, product_id, _utc_now()),
            )

    def list_recently_viewed(self, user_id: int, limit: int = 6) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute(
                """
                SELECT p.*, c.name AS category_name,
                    COALESCE(SUM(CASE WHEN s.is_sold = 0 THEN 1 ELSE 0 END), 0) AS stock_count
                FROM recently_viewed rv
                JOIN products p ON p.id = rv.product_id
                JOIN categories c ON c.id = p.category_id
                LEFT JOIN stock_items s ON s.product_id = p.id
                WHERE rv.user_id = ? AND p.is_active = 1
                GROUP BY p.id
                ORDER BY rv.viewed_at DESC
                LIMIT ?
                """,
                (user_id, limit),
            ).fetchall()

    # --- Shopping Cart ---

    def add_to_cart(
        self,
        user_id: int,
        product_id: int,
        package_name: str = "",
        quantity: int = 1,
        delivery_input: str = "",
    ) -> int:
        qty = max(1, min(50, int(quantity)))
        with self._connect() as conn:
            existing = conn.execute(
                """
                SELECT id, quantity FROM cart_items
                WHERE user_id = ? AND product_id = ? AND package_name = ? AND delivery_input = ?
                """,
                (user_id, product_id, package_name.strip(), delivery_input.strip()),
            ).fetchone()
            if existing:
                new_qty = min(50, int(existing["quantity"]) + qty)
                conn.execute(
                    "UPDATE cart_items SET quantity = ? WHERE id = ?",
                    (new_qty, int(existing["id"])),
                )
                return int(existing["id"])
            cur = conn.execute(
                """
                INSERT INTO cart_items (user_id, product_id, package_name, quantity, delivery_input, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (user_id, product_id, package_name.strip(), qty, delivery_input.strip(), _utc_now()),
            )
            return int(cur.lastrowid)

    def list_cart(self, user_id: int) -> list[dict[str, object]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT ci.*, p.name AS product_name, p.price_cents, p.product_type,
                    p.input_label, p.image_url, p.discount_percent, p.packages_json,
                    c.name AS category_name,
                    COALESCE(SUM(CASE WHEN s.is_sold = 0 THEN 1 ELSE 0 END), 0) AS stock_count
                FROM cart_items ci
                JOIN products p ON p.id = ci.product_id
                JOIN categories c ON c.id = p.category_id
                LEFT JOIN stock_items s ON s.product_id = p.id
                WHERE ci.user_id = ?
                GROUP BY ci.id
                ORDER BY ci.id ASC
                """,
                (user_id,),
            ).fetchall()

        items: list[dict[str, object]] = []
        for row in rows:
            unit_cents, pkg_name = self.resolve_unit_price_cents(row, str(row["package_name"]))
            items.append(
                {
                    "id": int(row["id"]),
                    "product_id": int(row["product_id"]),
                    "product_name": str(row["product_name"]),
                    "category_name": str(row["category_name"]),
                    "product_type": str(row["product_type"]),
                    "image_url": str(row["image_url"]),
                    "package_name": pkg_name,
                    "quantity": int(row["quantity"]),
                    "delivery_input": str(row["delivery_input"]),
                    "unit_cents": unit_cents,
                    "line_total_cents": unit_cents * int(row["quantity"]),
                    "stock_count": int(row["stock_count"]),
                }
            )
        return items

    def remove_cart_item(self, user_id: int, cart_item_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM cart_items WHERE id = ? AND user_id = ?",
                (cart_item_id, user_id),
            )

    def clear_cart(self, user_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM cart_items WHERE user_id = ?", (user_id,))

    # --- Coupons ---

    def create_coupon(
        self,
        code: str,
        discount_type: str,
        discount_value: int,
        min_order_cents: int = 0,
        max_uses: int = 0,
    ) -> int:
        clean_code = code.strip().upper()
        if len(clean_code) < 3:
            raise ValueError("Coupon code must be at least 3 characters.")
        if discount_type not in ("percent", "fixed"):
            raise ValueError("Discount type must be percent or fixed.")
        if discount_value <= 0:
            raise ValueError("Discount value must be positive.")
        if discount_type == "percent" and discount_value > 90:
            raise ValueError("Percentage discount cannot exceed 90%.")
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO coupons (code, discount_type, discount_value, min_order_cents, max_uses, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (clean_code, discount_type, discount_value, max(0, min_order_cents), max(0, max_uses), _utc_now()),
            )
            return int(cur.lastrowid)

    def list_coupons(self) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute("SELECT * FROM coupons ORDER BY id DESC").fetchall()

    def toggle_coupon(self, coupon_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE coupons SET is_active = CASE WHEN is_active = 1 THEN 0 ELSE 1 END WHERE id = ?",
                (coupon_id,),
            )

    def compute_coupon_discount(
        self, conn: sqlite3.Connection, code: str, subtotal_cents: int
    ) -> tuple[int, str]:
        clean = code.strip().upper()
        if not clean:
            return 0, ""
        row = conn.execute(
            "SELECT * FROM coupons WHERE UPPER(code) = ? AND is_active = 1", (clean,)
        ).fetchone()
        if not row:
            raise ValueError("Invalid or inactive coupon code.")
        if int(row["max_uses"]) > 0 and int(row["used_count"]) >= int(row["max_uses"]):
            raise ValueError("Coupon usage limit reached.")
        if subtotal_cents < int(row["min_order_cents"]):
            raise ValueError("Order subtotal does not meet the minimum for this coupon.")
        if row["discount_type"] == "percent":
            disc = (subtotal_cents * int(row["discount_value"])) // 100
        else:
            disc = int(row["discount_value"])
        disc = max(0, min(subtotal_cents - 1, disc)) if subtotal_cents > 1 else 0
        return disc, str(row["code"])

    # --- Referrals & Loyalty ---

    def get_referral_summary(self, user_id: int) -> dict[str, int]:
        with self._connect() as conn:
            invited = conn.execute(
                "SELECT COUNT(*) FROM users WHERE referred_by_user_id = ?", (user_id,)
            ).fetchone()[0]
            earned = conn.execute(
                "SELECT COALESCE(SUM(amount_cents), 0) FROM wallet_transactions WHERE user_id = ? AND tx_type = 'referral_bonus'",
                (user_id,),
            ).fetchone()[0]
            return {"invited_count": int(invited), "earned_cents": int(earned)}

    def redeem_loyalty_points(self, user_id: int, points_to_redeem: int) -> int:
        """Convert loyalty points (100 pts = $1.00) atomically into wallet credit."""
        if points_to_redeem < 100:
            raise ValueError("Minimum 100 points required to redeem ($1.00).")
        credit_cents = points_to_redeem  # 100 pts = 100 cents = $1.00
        with self._connect(immediate=True) as conn:
            user = conn.execute(
                "SELECT balance_cents, loyalty_points FROM users WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            if not user or int(user["loyalty_points"]) < points_to_redeem:
                raise ValueError("Not enough loyalty points.")
            new_bal = int(user["balance_cents"]) + credit_cents
            conn.execute(
                "UPDATE users SET balance_cents = ?, loyalty_points = loyalty_points - ? WHERE user_id = ?",
                (new_bal, points_to_redeem, user_id),
            )
            self._record_wallet_tx(
                conn,
                user_id,
                "loyalty_redeem",
                credit_cents,
                new_bal,
                description=f"Redeemed {points_to_redeem} loyalty points",
            )
            return new_bal

    # --- Support Tickets ---

    def create_ticket(
        self, user_id: int, subject: str, message: str, sender_name: str, order_id: int | None = None
    ) -> int:
        clean_sub = subject.strip()
        clean_msg = message.strip()
        if len(clean_sub) < 3 or len(clean_msg) < 3:
            raise ValueError("Subject and message are required.")
        now = _utc_now()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO support_tickets (user_id, subject, order_id, status, created_at, updated_at)
                VALUES (?, ?, ?, 'open', ?, ?)
                """,
                (user_id, clean_sub, order_id, now, now),
            )
            tid = int(cur.lastrowid)
            conn.execute(
                """
                INSERT INTO ticket_messages (ticket_id, sender_role, sender_name, message, created_at)
                VALUES (?, 'user', ?, ?, ?)
                """,
                (tid, sender_name, clean_msg, now),
            )
            return tid

    def list_tickets(self, user_id: int | None = None, limit: int = 50) -> list[sqlite3.Row]:
        with self._connect() as conn:
            if user_id is not None:
                return conn.execute(
                    "SELECT * FROM support_tickets WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                    (user_id, limit),
                ).fetchall()
            return conn.execute(
                """
                SELECT t.*, u.username, u.full_name
                FROM support_tickets t
                JOIN users u ON u.user_id = t.user_id
                ORDER BY CASE WHEN t.status = 'open' THEN 0 ELSE 1 END, t.id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

    def get_ticket_with_messages(
        self, ticket_id: int, user_id: int | None = None
    ) -> tuple[sqlite3.Row, list[sqlite3.Row]] | None:
        with self._connect() as conn:
            if user_id is not None:
                ticket = conn.execute(
                    "SELECT * FROM support_tickets WHERE id = ? AND user_id = ?",
                    (ticket_id, user_id),
                ).fetchone()
            else:
                ticket = conn.execute(
                    """
                    SELECT t.*, u.username, u.full_name
                    FROM support_tickets t
                    JOIN users u ON u.user_id = t.user_id
                    WHERE t.id = ?
                    """,
                    (ticket_id,),
                ).fetchone()
            if not ticket:
                return None
            msgs = conn.execute(
                "SELECT * FROM ticket_messages WHERE ticket_id = ? ORDER BY id ASC",
                (ticket_id,),
            ).fetchall()
            return ticket, msgs

    def add_ticket_message(
        self, ticket_id: int, sender_role: str, sender_name: str, message: str
    ) -> None:
        clean = message.strip()
        if not clean:
            raise ValueError("Message cannot be empty.")
        now = _utc_now()
        new_status = "answered" if sender_role == "admin" else "open"
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO ticket_messages (ticket_id, sender_role, sender_name, message, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (ticket_id, sender_role, sender_name, clean, now),
            )
            conn.execute(
                "UPDATE support_tickets SET status = ?, updated_at = ? WHERE id = ?",
                (new_status, now, ticket_id),
            )

    def close_ticket(self, ticket_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE support_tickets SET status = 'closed', updated_at = ? WHERE id = ?",
                (_utc_now(), ticket_id),
            )

    # --- Refund Requests ---

    def create_refund_request(self, order_id: int, user_id: int, reason: str) -> int:
        clean = reason.strip()
        if len(clean) < 5:
            raise ValueError("Please describe the reason for your refund request.")
        with self._connect() as conn:
            order = conn.execute(
                "SELECT * FROM orders WHERE id = ? AND user_id = ?", (order_id, user_id)
            ).fetchone()
            if not order:
                raise ValueError("Order not found.")
            if order["status"] == "refunded":
                raise ValueError("This order has already been refunded.")
            existing = conn.execute(
                "SELECT id FROM refund_requests WHERE order_id = ? AND status = 'pending'",
                (order_id,),
            ).fetchone()
            if existing:
                raise ValueError("A pending refund request already exists for this order.")
            cur = conn.execute(
                """
                INSERT INTO refund_requests (order_id, user_id, reason, status, created_at)
                VALUES (?, ?, ?, 'pending', ?)
                """,
                (order_id, user_id, clean, _utc_now()),
            )
            return int(cur.lastrowid)

    def list_refund_requests(self, limit: int = 50) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute(
                """
                SELECT r.*, o.product_name, o.total_cents, o.status AS order_status,
                    u.username, u.full_name
                FROM refund_requests r
                JOIN orders o ON o.id = r.order_id
                JOIN users u ON u.user_id = r.user_id
                ORDER BY CASE WHEN r.status = 'pending' THEN 0 ELSE 1 END, r.id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

    def review_refund_request(
        self, refund_id: int, approve: bool, admin_note: str = ""
    ) -> sqlite3.Row:
        now = _utc_now()
        with self._connect(immediate=True) as conn:
            req = conn.execute(
                "SELECT * FROM refund_requests WHERE id = ?", (refund_id,)
            ).fetchone()
            if not req:
                raise ValueError("Refund request not found.")
            if req["status"] != "pending":
                raise ValueError(f"Refund #{refund_id} is already {req['status']}.")

            new_status = "approved" if approve else "rejected"
            conn.execute(
                "UPDATE refund_requests SET status = ?, admin_note = ?, reviewed_at = ? WHERE id = ?",
                (new_status, admin_note.strip(), now, refund_id),
            )
            if approve:
                order = conn.execute(
                    "SELECT * FROM orders WHERE id = ?", (int(req["order_id"]),)
                ).fetchone()
                if order and order["status"] != "refunded":
                    conn.execute(
                        "UPDATE orders SET status = 'refunded', admin_note = ? WHERE id = ?",
                        (admin_note.strip() or "Refund approved", int(order["id"])),
                    )
                    conn.execute(
                        "UPDATE users SET balance_cents = balance_cents + ? WHERE user_id = ?",
                        (int(order["total_cents"]), int(order["user_id"])),
                    )
                    bal = conn.execute(
                        "SELECT balance_cents FROM users WHERE user_id = ?",
                        (int(order["user_id"]),),
                    ).fetchone()[0]
                    self._record_wallet_tx(
                        conn,
                        int(order["user_id"]),
                        "order_refund",
                        int(order["total_cents"]),
                        int(bal),
                        reference=f"Order #{order['id']}",
                        description=f"Refund for {order['product_name']}",
                    )
            return conn.execute(
                "SELECT * FROM refund_requests WHERE id = ?", (refund_id,)
            ).fetchone()

    # --- Developer API Keys, Logs & Webhooks ---

    def create_api_key(
        self,
        user_id: int,
        name: str,
        environment: str = "live",
        rate_limit_per_min: int = 60,
    ) -> tuple[int, str]:
        env = "sandbox" if environment == "sandbox" else "live"
        prefix = "tsk_test_" if env == "sandbox" else "tsk_live_"
        raw_key = f"{prefix}{secrets.token_urlsafe(24)}"
        key_hash = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
        key_preview = f"{raw_key[:14]}..."
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO api_keys (user_id, name, key_prefix, key_hash, environment, rate_limit_per_min, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (user_id, name.strip() or "Default Key", key_preview, key_hash, env, max(10, rate_limit_per_min), _utc_now()),
            )
            return int(cur.lastrowid), raw_key

    def list_api_keys(self, user_id: int | None = None) -> list[sqlite3.Row]:
        with self._connect() as conn:
            if user_id is not None:
                return conn.execute(
                    "SELECT * FROM api_keys WHERE user_id = ? ORDER BY id DESC", (user_id,)
                ).fetchall()
            return conn.execute(
                """
                SELECT ak.*, u.username, u.full_name
                FROM api_keys ak
                JOIN users u ON u.user_id = ak.user_id
                ORDER BY ak.id DESC
                """
            ).fetchall()

    def revoke_api_key(self, key_id: int, user_id: int | None = None) -> None:
        with self._connect() as conn:
            if user_id is not None:
                conn.execute(
                    "UPDATE api_keys SET is_active = 0 WHERE id = ? AND user_id = ?",
                    (key_id, user_id),
                )
            else:
                conn.execute("UPDATE api_keys SET is_active = 0 WHERE id = ?", (key_id,))

    def authenticate_api_key(self, raw_key: str) -> sqlite3.Row | None:
        cleaned = raw_key.strip()
        if not cleaned:
            return None
        key_hash = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT ak.*, u.balance_cents, u.is_banned, u.username
                FROM api_keys ak
                JOIN users u ON u.user_id = ak.user_id
                WHERE ak.key_hash = ? AND ak.is_active = 1
                """,
                (key_hash,),
            ).fetchone()
            if row:
                conn.execute(
                    "UPDATE api_keys SET last_used_at = ? WHERE id = ?",
                    (_utc_now(), int(row["id"])),
                )
            return row

    def log_api_request(
        self,
        api_key_id: int | None,
        user_id: int | None,
        method: str,
        endpoint: str,
        status_code: int,
        environment: str,
        ip_address: str,
        latency_ms: int,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO api_logs (
                    api_key_id, user_id, method, endpoint, status_code,
                    environment, ip_address, latency_ms, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (api_key_id, user_id, method, endpoint, status_code, environment, ip_address, latency_ms, _utc_now()),
            )

    def list_api_logs(self, user_id: int | None = None, limit: int = 50) -> list[sqlite3.Row]:
        with self._connect() as conn:
            if user_id is not None:
                return conn.execute(
                    "SELECT * FROM api_logs WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                    (user_id, limit),
                ).fetchall()
            return conn.execute(
                "SELECT * FROM api_logs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()

    def get_api_usage_stats(self, user_id: int | None = None) -> dict[str, int]:
        with self._connect() as conn:
            where = "WHERE user_id = ?" if user_id is not None else ""
            params = (user_id,) if user_id is not None else ()
            row = conn.execute(
                f"""
                SELECT COUNT(*) AS total,
                    COALESCE(SUM(CASE WHEN status_code < 400 THEN 1 ELSE 0 END), 0) AS ok_cnt,
                    COALESCE(AVG(latency_ms), 0) AS avg_ms
                FROM api_logs {where}
                """,
                params,
            ).fetchone()
            return {
                "total_requests": int(row["total"]),
                "success_requests": int(row["ok_cnt"]),
                "avg_latency_ms": int(row["avg_ms"] or 0),
            }

    def upsert_webhook(self, user_id: int, url: str) -> str:
        clean_url = url.strip()
        if not (clean_url.startswith("https://") or clean_url.startswith("http://")):
            raise ValueError("Webhook URL must start with https:// or http://")
        secret = f"whsec_{secrets.token_hex(16)}"
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT signing_secret FROM webhooks WHERE user_id = ?", (user_id,)
            ).fetchone()
            if existing:
                secret = str(existing["signing_secret"])
            conn.execute(
                """
                INSERT INTO webhooks (user_id, url, signing_secret, is_active, created_at)
                VALUES (?, ?, ?, 1, ?)
                ON CONFLICT(user_id) DO UPDATE SET url = excluded.url, is_active = 1
                """,
                (user_id, clean_url, secret, _utc_now()),
            )
            return secret

    def get_webhook(self, user_id: int) -> sqlite3.Row | None:
        with self._connect() as conn:
            return conn.execute(
                "SELECT * FROM webhooks WHERE user_id = ?", (user_id,)
            ).fetchone()

    def update_admin_role(self, user_id: int, role: str) -> None:
        allowed = {"", "superadmin", "manager", "support"}
        clean = role.strip().lower()
        if clean not in allowed:
            raise ValueError("Invalid role.")
        with self._connect() as conn:
            conn.execute(
                "UPDATE users SET admin_role = ?, is_admin = ? WHERE user_id = ?",
                (clean, 1 if clean else 0, user_id),
            )

    def get_analytics_summary(self) -> dict[str, object]:
        with self._connect() as conn:
            top_products = conn.execute(
                """
                SELECT product_name, COUNT(*) AS orders_cnt, COALESCE(SUM(total_cents), 0) AS rev_cents
                FROM orders WHERE status != 'refunded'
                GROUP BY product_name
                ORDER BY rev_cents DESC
                LIMIT 6
                """
            ).fetchall()
            open_tickets = conn.execute(
                "SELECT COUNT(*) FROM support_tickets WHERE status != 'closed'"
            ).fetchone()[0]
            pending_refunds = conn.execute(
                "SELECT COUNT(*) FROM refund_requests WHERE status = 'pending'"
            ).fetchone()[0]
            return {
                "top_products": top_products,
                "open_tickets": int(open_tickets),
                "pending_refunds": int(pending_refunds),
            }

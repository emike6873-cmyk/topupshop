"""Reply and inline keyboard builders for a clean, modern Telegram Store UX."""

from __future__ import annotations

import sqlite3
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from utils import cents_to_str

BTN_SHOP = "🛍️ Shop"
BTN_TOPUP = "💳 Top Up"
BTN_ACCOUNT = "👤 Account"
BTN_ORDERS = "📦 Orders"
BTN_SUPPORT = "🆘 Support"
BTN_ADMIN = "🛠 Admin"


def main_menu_keyboard(is_admin: bool = False) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(BTN_SHOP), KeyboardButton(BTN_TOPUP)],
        [KeyboardButton(BTN_ACCOUNT), KeyboardButton(BTN_ORDERS)],
        [KeyboardButton(BTN_SUPPORT)],
    ]
    if is_admin:
        rows[-1].append(KeyboardButton(BTN_ADMIN))
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def home_inline_keyboard(
    channel_url: str | None = None, is_admin: bool = False
) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton("🛍️ Browse Shop", callback_data="nav:shop"),
            InlineKeyboardButton("💳 Top Up Wallet", callback_data="nav:topup"),
        ],
        [
            InlineKeyboardButton("📦 My Orders", callback_data="nav:orders"),
            InlineKeyboardButton("👤 My Account", callback_data="nav:account"),
        ],
    ]
    bottom = [InlineKeyboardButton("🆘 Support", callback_data="nav:support")]
    if channel_url:
        bottom.insert(0, InlineKeyboardButton("📢 Our Channel", url=channel_url))
    rows.append(bottom)
    if is_admin:
        rows.append([InlineKeyboardButton("🛠 Open Admin Panel", callback_data="adm:home")])
    return InlineKeyboardMarkup(rows)


def join_channel_keyboard(channel_url: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("📢 Join Channel", url=channel_url)],
            [InlineKeyboardButton("✅ I Joined, Continue", callback_data="nav:verify_ch")],
        ]
    )


def categories_keyboard(categories: list[sqlite3.Row]) -> InlineKeyboardMarkup:
    buttons = []
    for cat in categories:
        stock = int(cat["stock_count"])
        badge = f"🟢 {stock}" if stock > 0 else "⚪ 0"
        label = f"📁 {cat['name']}  •  {badge} left"
        buttons.append([InlineKeyboardButton(label, callback_data=f"shop:cat:{cat['id']}")])
    buttons.append([InlineKeyboardButton("🏠 Home", callback_data="nav:home")])
    return InlineKeyboardMarkup(buttons)


def products_keyboard(
    products: list[sqlite3.Row], currency_symbol: str
) -> InlineKeyboardMarkup:
    buttons = []
    for prod in products:
        price = cents_to_str(int(prod["price_cents"]), currency_symbol)
        stock = int(prod["stock_count"])
        badge = f"🟢 {stock}" if stock > 0 else "🔴 Out"
        label = f"🏷️ {prod['name']} — {price} ({badge})"
        buttons.append([InlineKeyboardButton(label, callback_data=f"shop:prod:{prod['id']}")])
    buttons.append(
        [
            InlineKeyboardButton("⬅️ Categories", callback_data="shop:cats"),
            InlineKeyboardButton("🏠 Home", callback_data="nav:home"),
        ]
    )
    return InlineKeyboardMarkup(buttons)


def product_detail_keyboard(
    product_id: int, category_id: int, stock_count: int
) -> InlineKeyboardMarkup:
    buttons = []
    if stock_count > 0:
        qty_row = [
            InlineKeyboardButton(
                f"⚡ Buy x{q}", callback_data=f"shop:confirm:{product_id}:{q}"
            )
            for q in (1, 2, 5)
            if stock_count >= q
        ]
        if qty_row:
            buttons.append(qty_row)
        buttons.append(
            [InlineKeyboardButton("🔢 Custom Quantity", callback_data=f"shop:qty:{product_id}")]
        )
    else:
        buttons.append(
            [InlineKeyboardButton("🔴 Currently Out of Stock", callback_data="shop:noop")]
        )
    buttons.append(
        [
            InlineKeyboardButton("⬅️ Back", callback_data=f"shop:cat:{category_id}"),
            InlineKeyboardButton("🏠 Home", callback_data="nav:home"),
        ]
    )
    return InlineKeyboardMarkup(buttons)


def purchase_confirm_keyboard(product_id: int, quantity: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "✅ Confirm & Pay", callback_data=f"shop:buy:{product_id}:{quantity}"
                ),
                InlineKeyboardButton("❌ Cancel", callback_data=f"shop:prod:{product_id}"),
            ]
        ]
    )


def low_balance_keyboard(product_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("💳 Top Up Now", callback_data="nav:topup")],
            [InlineKeyboardButton("⬅️ Back to Product", callback_data=f"shop:prod:{product_id}")],
        ]
    )


def orders_keyboard(orders: list[sqlite3.Row], currency_symbol: str) -> InlineKeyboardMarkup:
    buttons = []
    for order in orders:
        total = cents_to_str(int(order["total_cents"]), currency_symbol)
        label = f"🧾 #{order['id']} • {order['product_name']} x{order['quantity']} ({total})"
        buttons.append(
            [InlineKeyboardButton(label, callback_data=f"orders:view:{order['id']}")]
        )
    buttons.append([InlineKeyboardButton("🏠 Home", callback_data="nav:home")])
    return InlineKeyboardMarkup(buttons)


def topup_methods_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📱 Telebirr (ETB)", callback_data="topup:method:telebirr"),
                InlineKeyboardButton("📲 Ebirr (ETB)", callback_data="topup:method:ebirr"),
            ],
            [InlineKeyboardButton("🪙 USDT (Crypto)", callback_data="topup:method:usdt")],
            [
                InlineKeyboardButton("📜 History", callback_data="topup:history"),
                InlineKeyboardButton("🏠 Home", callback_data="nav:home"),
            ],
        ]
    )


def topup_amount_keyboard(pay_curr: str) -> InlineKeyboardMarkup:
    if pay_curr == "ETB":
        presets = [("500 ETB", "500"), ("1,000 ETB", "1000"), ("2,500 ETB", "2500"), ("5,000 ETB", "5000")]
    else:
        presets = [("$5", "5"), ("$10", "10"), ("$25", "25"), ("$50", "50")]
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(presets[0][0], callback_data=f"topup:amt:{presets[0][1]}"),
                InlineKeyboardButton(presets[1][0], callback_data=f"topup:amt:{presets[1][1]}"),
            ],
            [
                InlineKeyboardButton(presets[2][0], callback_data=f"topup:amt:{presets[2][1]}"),
                InlineKeyboardButton(presets[3][0], callback_data=f"topup:amt:{presets[3][1]}"),
            ],
            [InlineKeyboardButton("❌ Cancel Top-Up", callback_data="topup:cancel")],
        ]
    )


def topup_cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("❌ Cancel Top-Up", callback_data="topup:cancel")]]
    )


def topup_skip_photo_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("⏭️ Submit Without Screenshot", callback_data="topup:skip_photo")],
            [InlineKeyboardButton("❌ Cancel Top-Up", callback_data="topup:cancel")],
        ]
    )


def admin_topup_review_keyboard(topup_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ Approve", callback_data=f"adm:topup_ok:{topup_id}"),
                InlineKeyboardButton("❌ Reject", callback_data=f"adm:topup_no:{topup_id}"),
            ]
        ]
    )


def admin_menu_keyboard(pending_count: int) -> InlineKeyboardMarkup:
    pending_label = f"⏳ Pending Top-Ups ({pending_count})"
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton(pending_label, callback_data="adm:topups")],
            [
                InlineKeyboardButton("📁 Categories", callback_data="adm:cats"),
                InlineKeyboardButton("🏷️ Products & Stock", callback_data="adm:prods"),
            ],
            [
                InlineKeyboardButton("💳 Payment Info", callback_data="adm:pay"),
                InlineKeyboardButton("📢 Channel", callback_data="adm:channel"),
            ],
            [
                InlineKeyboardButton("👤 Manage User", callback_data="adm:users"),
                InlineKeyboardButton("🔄 Refresh", callback_data="adm:home"),
            ],
            [InlineKeyboardButton("🏠 Store Home", callback_data="nav:home")],
        ]
    )

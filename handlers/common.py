"""Common user commands, home dashboard, and optional channel gate."""

from __future__ import annotations

import asyncio
import re
import time
from telegram import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatMemberStatus, ParseMode
from telegram.error import TelegramError
from telegram.ext import ContextTypes, ConversationHandler, filters

from config import Config
from database import Database
from keyboards import (
    BTN_ACCOUNT,
    BTN_ADMIN,
    BTN_ORDERS,
    BTN_SHOP,
    BTN_SUPPORT,
    BTN_TOPUP,
    home_inline_keyboard,
    join_channel_keyboard,
    main_menu_keyboard,
    orders_keyboard,
)
from utils import (
    cents_to_str,
    esc,
    extract_channel_chat_id,
    normalize_channel_url,
)

DIVIDER = "━━━━━━━━━━━━━━━━━━━━"
_MENU_PATTERN = "|".join(
    re.escape(b)
    for b in (BTN_SHOP, BTN_TOPUP, BTN_ACCOUNT, BTN_ORDERS, BTN_SUPPORT, BTN_ADMIN)
)
MENU_BTN_FILTER = filters.Regex(f"^({_MENU_PATTERN})$")
TEXT_INPUT_FILTER = filters.TEXT & ~filters.COMMAND & ~MENU_BTN_FILTER

TEMP_USER_DATA_KEYS = (
    "buy_product_id",
    "topup",
    "adm_stock_prod_id",
    "adm_price_prod_id",
    "adm_edit_prod",
    "adm_setting_key",
    "adm_bal_target_id",
    "adm_new_prod",
)


def clear_temp_state(context: ContextTypes.DEFAULT_TYPE) -> None:
    for key in TEMP_USER_DATA_KEYS:
        context.user_data.pop(key, None)


async def exit_to_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Exit any active conversation cleanly and route to the requested menu/command."""
    clear_temp_state(context)
    dispatcher = context.bot_data.get("dispatch_menu")
    if dispatcher:
        await dispatcher(update, context)
    return ConversationHandler.END


def get_deps(context: ContextTypes.DEFAULT_TYPE) -> tuple[Database, Config]:
    return context.bot_data["db"], context.bot_data["config"]


def is_admin_user(user_id: int, config: Config) -> bool:
    return user_id in config.admin_ids


async def _safe_answer(query: CallbackQuery) -> None:
    try:
        await query.answer()
    except TelegramError:
        pass


def answer_fast(query: CallbackQuery) -> None:
    """Acknowledge a callback query without blocking the UI update."""
    asyncio.create_task(_safe_answer(query))


async def ensure_user(update: Update, context: ContextTypes.DEFAULT_TYPE):
    db, _ = get_deps(context)
    tg_user = update.effective_user
    if not tg_user:
        return None
    return db.upsert_user(tg_user.id, tg_user.username, tg_user.full_name)


async def ensure_channel_joined(
    update: Update, context: ContextTypes.DEFAULT_TYPE, force_refresh: bool = False
) -> bool:
    """Return True if user passes channel check (or force-join is disabled)."""
    db, config = get_deps(context)
    tg_user = update.effective_user
    if not tg_user or is_admin_user(tg_user.id, config):
        return True

    if db.get_setting("channel_force_join", "0") != "1":
        return True

    now = time.monotonic()
    verified_at = context.user_data.get("ch_verified_at", 0.0)
    if not force_refresh and (now - verified_at) < 300.0:
        return True

    raw_ch = db.get_setting("channel_link", "")
    chat_id = extract_channel_chat_id(raw_ch)
    channel_url = normalize_channel_url(raw_ch)
    if not chat_id or not channel_url:
        return True

    try:
        member = await context.bot.get_chat_member(chat_id=chat_id, user_id=tg_user.id)
        if member.status in (
            ChatMemberStatus.MEMBER,
            ChatMemberStatus.ADMINISTRATOR,
            ChatMemberStatus.OWNER,
        ):
            context.user_data["ch_verified_at"] = now
            return True
    except Exception:
        # If the bot isn't an admin in the channel yet, don't lock out users.
        return True

    text = (
        "📢 <b>Channel Membership Required</b>\n"
        f"{DIVIDER}\n"
        "Please join our official channel first to unlock the store and wallet top-ups.\n\n"
        "After joining, tap <b>✅ I Joined, Continue</b>."
    )
    markup = join_channel_keyboard(channel_url)
    if update.callback_query:
        await update.callback_query.edit_message_text(
            text, parse_mode=ParseMode.HTML, reply_markup=markup
        )
    elif update.message:
        await update.message.reply_text(
            text, parse_mode=ParseMode.HTML, reply_markup=markup
        )
    return False


async def render_home(update: Update, context: ContextTypes.DEFAULT_TYPE, as_edit: bool = False) -> None:
    db, config = get_deps(context)
    user = await ensure_user(update, context)
    if not user:
        return

    if user["is_banned"]:
        msg = "🚫 Your account has been suspended."
        if as_edit and update.callback_query:
            await update.callback_query.edit_message_text(msg)
        elif update.message:
            await update.message.reply_text(msg)
        return

    balance = cents_to_str(int(user["balance_cents"]), config.currency_symbol)
    rate = db.get_etb_rate()
    channel_url = normalize_channel_url(db.get_setting("channel_link", ""))
    admin_flag = is_admin_user(user["user_id"], config)

    text = (
        f"✨ <b>Welcome, {esc(user['full_name'])}!</b>\n"
        f"{DIVIDER}\n"
        f"💰 <b>Wallet Balance:</b> <code>{balance}</code>\n"
        f"💱 <b>Rate:</b> 1 {config.currency_code} = {rate:g} ETB\n"
        f"⚡ <b>Delivery:</b> Instant 24/7\n"
        f"💳 <b>Top-Up:</b> Telebirr • Ebirr • USDT\n"
        f"{DIVIDER}\n"
        "Choose an option below to get started:"
    )
    inline = home_inline_keyboard(channel_url=channel_url, is_admin=admin_flag)

    if as_edit and update.callback_query:
        await update.callback_query.edit_message_text(
            text, parse_mode=ParseMode.HTML, reply_markup=inline
        )
    elif update.message:
        if not context.user_data.get("menu_sent"):
            context.user_data["menu_sent"] = True
            await update.message.reply_text(
                "👋 Store menu ready.",
                reply_markup=main_menu_keyboard(admin_flag),
            )
        await update.message.reply_text(
            text, parse_mode=ParseMode.HTML, reply_markup=inline
        )


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await ensure_channel_joined(update, context):
        return
    await render_home(update, context, as_edit=False)


async def show_account(update: Update, context: ContextTypes.DEFAULT_TYPE, as_edit: bool = False) -> None:
    db, config = get_deps(context)
    user = await ensure_user(update, context)
    if not user:
        return

    stats = db.get_user_stats(user["user_id"])
    sym = config.currency_symbol
    text = (
        "👤 <b>My Account</b>\n"
        f"{DIVIDER}\n"
        f"🆔 <b>User ID:</b> <code>{user['user_id']}</code>\n"
        f"👤 <b>Name:</b> {esc(user['full_name'])}\n"
        f"💰 <b>Balance:</b> <b>{cents_to_str(int(user['balance_cents']), sym)}</b>\n"
        f"💳 <b>Total Topped Up:</b> {cents_to_str(stats['total_deposited_cents'], sym)}\n"
        f"📦 <b>Orders Placed:</b> {stats['order_count']}\n"
        f"💸 <b>Total Spent:</b> {cents_to_str(stats['total_spent_cents'], sym)}"
    )
    markup = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("💳 Top Up", callback_data="nav:topup"),
                InlineKeyboardButton("🛍️ Shop", callback_data="nav:shop"),
            ],
            [InlineKeyboardButton("🏠 Home", callback_data="nav:home")],
        ]
    )
    if as_edit and update.callback_query:
        await update.callback_query.edit_message_text(
            text, parse_mode=ParseMode.HTML, reply_markup=markup
        )
    elif update.message:
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)


async def show_orders(update: Update, context: ContextTypes.DEFAULT_TYPE, as_edit: bool = False) -> None:
    db, config = get_deps(context)
    user = await ensure_user(update, context)
    if not user:
        return

    orders = db.list_user_orders(user["user_id"], limit=10)
    if not orders:
        text = (
            "📦 <b>My Orders</b>\n"
            f"{DIVIDER}\n"
            "You haven't placed any orders yet.\n"
            "Browse the shop to buy your first account!"
        )
        markup = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("🛍️ Browse Shop", callback_data="nav:shop")],
                [InlineKeyboardButton("🏠 Home", callback_data="nav:home")],
            ]
        )
        if as_edit and update.callback_query:
            await update.callback_query.edit_message_text(
                text, parse_mode=ParseMode.HTML, reply_markup=markup
            )
        elif update.message:
            await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
        return

    text = (
        "📦 <b>Your Recent Orders</b>\n"
        f"{DIVIDER}\n"
        "Tap any order below to copy its delivered credentials:"
    )
    markup = orders_keyboard(orders, config.currency_symbol)
    if as_edit and update.callback_query:
        await update.callback_query.edit_message_text(
            text, parse_mode=ParseMode.HTML, reply_markup=markup
        )
    elif update.message:
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)


async def handle_order_view(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return
    answer_fast(query)

    db, config = get_deps(context)
    order_id = int(query.data.split(":")[2])
    details = db.get_order_details(order_id, user_id=query.from_user.id)
    if not details:
        await query.edit_message_text("❌ Order not found.")
        return

    order, credentials = details
    creds_block = "\n".join(f"<code>{esc(c)}</code>" for c in credentials) or "<i>None recorded</i>"
    text = (
        f"🧾 <b>Order #{order['id']}</b>\n"
        f"{DIVIDER}\n"
        f"🏷️ <b>Product:</b> {esc(order['product_name'])}\n"
        f"🔢 <b>Quantity:</b> {order['quantity']}\n"
        f"💰 <b>Total Paid:</b> {cents_to_str(int(order['total_cents']), config.currency_symbol)}\n"
        f"🕒 <b>Date (UTC):</b> {esc(order['created_at'])}\n\n"
        f"🔐 <b>Delivered Account(s)</b> <i>(tap to copy)</i>:\n{creds_block}"
    )
    markup = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("⬅️ All Orders", callback_data="nav:orders"),
                InlineKeyboardButton("🏠 Home", callback_data="nav:home"),
            ]
        ]
    )
    await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)


async def show_support(update: Update, context: ContextTypes.DEFAULT_TYPE, as_edit: bool = False) -> None:
    db, _ = get_deps(context)
    contact = db.get_setting("support_contact", "Contact administrator.")
    channel_url = normalize_channel_url(db.get_setting("channel_link", ""))
    text = (
        "🆘 <b>Customer Support</b>\n"
        f"{DIVIDER}\n"
        "Need help with a top-up or an order?\n"
        f"💬 <b>Contact:</b> {esc(contact)}"
    )
    rows = []
    if channel_url:
        rows.append([InlineKeyboardButton("📢 Join Our Channel", url=channel_url)])
    rows.append([InlineKeyboardButton("🏠 Home", callback_data="nav:home")])
    markup = InlineKeyboardMarkup(rows)

    if as_edit and update.callback_query:
        await update.callback_query.edit_message_text(
            text, parse_mode=ParseMode.HTML, reply_markup=markup
        )
    elif update.message:
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)

"""Entry point for the Telegram Top-Up & Account Selling Bot."""

from __future__ import annotations

import logging
import sys
from telegram import Update
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)
from telegram.request import HTTPXRequest

from config import load_config
from database import Database
from handlers.admin import build_admin_handlers, show_admin_home
from handlers.common import (
    answer_fast,
    cmd_start,
    ensure_channel_joined,
    handle_order_view,
    render_home,
    show_account,
    show_orders,
    show_support,
)
from handlers.shop import build_shop_handlers, show_shop
from handlers.topup import build_topup_handlers, show_topup_menu
from keyboards import (
    BTN_ACCOUNT,
    BTN_ADMIN,
    BTN_ORDERS,
    BTN_SHOP,
    BTN_SUPPORT,
    BTN_TOPUP,
)

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


async def handle_nav_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return
    answer_fast(query)

    target = query.data.split(":")[1]
    if target == "verify_ch":
        if await ensure_channel_joined(update, context, force_refresh=True):
            await render_home(update, context, as_edit=True)
        return
    if target == "home":
        await render_home(update, context, as_edit=True)
    elif target == "shop":
        await show_shop(update, context, as_edit=True)
    elif target == "topup":
        await show_topup_menu(update, context, as_edit=True)
    elif target == "orders":
        await show_orders(update, context, as_edit=True)
    elif target == "account":
        await show_account(update, context, as_edit=True)
    elif target == "support":
        await show_support(update, context, as_edit=True)


async def dispatch_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Route /start, /admin, nav:* callbacks, or bottom menu buttons after leaving a prompt."""
    if update.callback_query and update.callback_query.data:
        if update.callback_query.data.startswith("nav:"):
            await handle_nav_callback(update, context)
        return
    if not update.message or not update.message.text:
        return
    txt = update.message.text.strip()
    if txt.startswith("/start"):
        await cmd_start(update, context)
    elif txt.startswith("/admin") or txt == BTN_ADMIN:
        await show_admin_home(update, context)
    elif txt == BTN_SHOP:
        await show_shop(update, context)
    elif txt == BTN_TOPUP:
        await show_topup_menu(update, context)
    elif txt == BTN_ACCOUNT:
        await show_account(update, context)
    elif txt == BTN_ORDERS:
        await show_orders(update, context)
    elif txt == BTN_SUPPORT:
        await show_support(update, context)


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.warning("Update handling error: %s", context.error)


def build_application():
    config = load_config()
    if not config.bot_token or config.bot_token == "your_telegram_bot_token_here":
        raise RuntimeError(
            "BOT_TOKEN is not configured. Copy .env.example to .env and set BOT_TOKEN."
        )

    db = Database(config.db_path)
    db.seed_defaults(config)

    proxy = config.proxy_url or None
    request = HTTPXRequest(
        connection_pool_size=16,
        connect_timeout=30.0,
        read_timeout=30.0,
        write_timeout=25.0,
        pool_timeout=20.0,
        proxy=proxy,
    )
    get_updates_request = HTTPXRequest(
        connection_pool_size=4,
        connect_timeout=30.0,
        read_timeout=30.0,
        write_timeout=25.0,
        pool_timeout=20.0,
        proxy=proxy,
    )

    app = (
        ApplicationBuilder()
        .token(config.bot_token)
        .request(request)
        .get_updates_request(get_updates_request)
        .concurrent_updates(True)
        .build()
    )
    app.bot_data["db"] = db
    app.bot_data["config"] = config
    app.bot_data["dispatch_menu"] = dispatch_menu
    app.add_error_handler(on_error)

    app.add_handler(CommandHandler("start", cmd_start))

    for handler in build_admin_handlers():
        app.add_handler(handler)
    for handler in build_topup_handlers():
        app.add_handler(handler)
    for handler in build_shop_handlers():
        app.add_handler(handler)

    app.add_handler(CallbackQueryHandler(handle_nav_callback, pattern=r"^nav:"))
    app.add_handler(MessageHandler(filters.Regex(f"^{BTN_ACCOUNT}$"), show_account))
    app.add_handler(MessageHandler(filters.Regex(f"^{BTN_ORDERS}$"), show_orders))
    app.add_handler(MessageHandler(filters.Regex(f"^{BTN_SUPPORT}$"), show_support))
    app.add_handler(CallbackQueryHandler(handle_order_view, pattern=r"^orders:view:\d+$"))

    return app


def main() -> int:
    try:
        app = build_application()
    except RuntimeError as exc:
        logger.error(str(exc))
        return 1

    logger.info("Starting Top-Up & Account Selling Bot...")
    app.run_polling()
    return 0


if __name__ == "__main__":
    sys.exit(main())

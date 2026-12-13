"""Shop browsing and instant account purchase/delivery handlers."""

from __future__ import annotations

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

from database import PurchaseError
from handlers.common import (
    DIVIDER,
    MENU_BTN_FILTER,
    TEXT_INPUT_FILTER,
    answer_fast,
    ensure_channel_joined,
    ensure_user,
    exit_to_menu,
    get_deps,
)
from keyboards import (
    BTN_SHOP,
    categories_keyboard,
    low_balance_keyboard,
    product_detail_keyboard,
    products_keyboard,
    purchase_confirm_keyboard,
)
from utils import cents_to_str, esc

ASK_CUSTOM_QTY = 1


async def show_shop(
    update: Update, context: ContextTypes.DEFAULT_TYPE, as_edit: bool = False
) -> None:
    db, _ = get_deps(context)
    user = await ensure_user(update, context)
    if not user:
        return
    if user["is_banned"]:
        if update.message:
            await update.message.reply_text("🚫 Your account has been suspended.")
        elif update.callback_query:
            await update.callback_query.edit_message_text("🚫 Your account has been suspended.")
        return
    if not await ensure_channel_joined(update, context):
        return

    categories = db.list_categories(active_only=True)
    if not categories:
        text = (
            "🛍️ <b>Shop</b>\n"
            f"{DIVIDER}\n"
            "No categories are available right now.\n"
            "Please check back soon!"
        )
        markup = InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Home", callback_data="nav:home")]])
        if as_edit and update.callback_query:
            await update.callback_query.edit_message_text(
                text, parse_mode=ParseMode.HTML, reply_markup=markup
            )
        elif update.message:
            await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
        return

    text = (
        "🛍️ <b>Shop Categories</b>\n"
        f"{DIVIDER}\n"
        "Select a category to browse available accounts:"
    )
    markup = categories_keyboard(categories)
    if as_edit and update.callback_query:
        await update.callback_query.edit_message_text(
            text, parse_mode=ParseMode.HTML, reply_markup=markup
        )
    elif update.message:
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)


async def handle_shop_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int | None:
    query = update.callback_query
    if not query or not query.data:
        return ConversationHandler.END
    answer_fast(query)

    db, config = get_deps(context)
    user = db.get_user(query.from_user.id)
    if user and user["is_banned"]:
        await query.edit_message_text("🚫 Your account has been suspended.")
        return ConversationHandler.END
    if not await ensure_channel_joined(update, context):
        return ConversationHandler.END

    parts = query.data.split(":")
    action = parts[1]

    if action == "noop":
        return None

    if action == "cats":
        await show_shop(update, context, as_edit=True)
        return None

    if action == "cat":
        category_id = int(parts[2])
        cat = db.get_category(category_id)
        if not cat or not cat["is_active"]:
            await query.edit_message_text("❌ Category is no longer available.")
            return None
        products = db.list_products(category_id=category_id, active_only=True)
        if not products:
            await query.edit_message_text(
                f"📁 <b>{esc(cat['name'])}</b>\n{DIVIDER}\nNo products in this category yet.",
                parse_mode=ParseMode.HTML,
                reply_markup=products_keyboard([], config.currency_symbol),
            )
            return None
        desc = f"\n<i>{esc(cat['description'])}</i>" if cat["description"] else ""
        await query.edit_message_text(
            f"📁 <b>{esc(cat['name'])}</b>{desc}\n{DIVIDER}\nChoose a product:",
            parse_mode=ParseMode.HTML,
            reply_markup=products_keyboard(products, config.currency_symbol),
        )
        return None

    if action == "prod":
        product_id = int(parts[2])
        prod = db.get_product(product_id)
        if not prod or not prod["is_active"]:
            await query.edit_message_text("❌ Product is no longer available.")
            return None
        sym = config.currency_symbol
        price_str = cents_to_str(int(prod["price_cents"]), sym)
        bal_str = cents_to_str(int(user["balance_cents"]) if user else 0, sym)
        stock_count = int(prod["stock_count"])
        stock_badge = f"🟢 {stock_count} available" if stock_count > 0 else "🔴 Out of stock"
        desc = f"\n📝 <i>{esc(prod['description'])}</i>" if prod["description"] else ""
        text = (
            f"🏷️ <b>{esc(prod['name'])}</b>\n"
            f"📁 {esc(prod['category_name'])}{desc}\n"
            f"{DIVIDER}\n"
            f"💵 <b>Price:</b> <code>{price_str}</code>\n"
            f"📦 <b>Stock:</b> {stock_badge}\n"
            f"💰 <b>Your Balance:</b> <code>{bal_str}</code>\n"
            f"⚡ <b>Delivery:</b> Instant"
        )
        await query.edit_message_text(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=product_detail_keyboard(
                product_id, int(prod["category_id"]), stock_count
            ),
        )
        return None

    if action == "confirm":
        product_id = int(parts[2])
        quantity = int(parts[3])
        await _send_confirm_screen(query, db, config, query.from_user.id, product_id, quantity)
        return None

    if action == "buy":
        product_id = int(parts[2])
        quantity = int(parts[3])
        await _execute_purchase(query, db, config, query.from_user.id, product_id, quantity)
        return None

    if action == "qty":
        product_id = int(parts[2])
        prod = db.get_product(product_id)
        if not prod or not prod["is_active"] or int(prod["stock_count"]) <= 0:
            await query.edit_message_text("❌ Product is unavailable or out of stock.")
            return ConversationHandler.END
        context.user_data["buy_product_id"] = product_id
        await query.edit_message_text(
            f"🔢 <b>Custom Quantity</b>\n{DIVIDER}\n"
            f"Enter how many <b>{esc(prod['name'])}</b> you want (<code>1 - {prod['stock_count']}</code>):",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("❌ Cancel", callback_data=f"shop:prod:{product_id}")]]
            ),
        )
        return ASK_CUSTOM_QTY

    return None


async def receive_custom_quantity(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.message or not update.message.text:
        return ASK_CUSTOM_QTY
    raw = update.message.text.strip()
    if not raw.isdigit() or int(raw) <= 0:
        await update.message.reply_text("Please enter a valid positive whole number, or /cancel.")
        return ASK_CUSTOM_QTY

    quantity = int(raw)
    product_id = context.user_data.get("buy_product_id")
    if not product_id:
        await update.message.reply_text("Session expired. Please open the shop again.")
        return ConversationHandler.END

    db, config = get_deps(context)
    prod = db.get_product(product_id)
    if not prod or not prod["is_active"]:
        await update.message.reply_text("❌ Product is no longer available.")
        return ConversationHandler.END

    if quantity > int(prod["stock_count"]):
        await update.message.reply_text(
            f"❌ Only {prod['stock_count']} left in stock. Enter a smaller number or /cancel."
        )
        return ASK_CUSTOM_QTY

    sym = config.currency_symbol
    total_cents = int(prod["price_cents"]) * quantity
    user = db.get_user(update.effective_user.id)
    bal_cents = int(user["balance_cents"]) if user else 0

    if bal_cents < total_cents:
        await update.message.reply_text(
            f"❌ <b>Insufficient Balance</b>\n{DIVIDER}\n"
            f"💵 Total needed: <b>{cents_to_str(total_cents, sym)}</b>\n"
            f"💰 Your balance: <b>{cents_to_str(bal_cents, sym)}</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=low_balance_keyboard(product_id),
        )
        return ConversationHandler.END

    await update.message.reply_text(
        f"🧾 <b>Confirm Purchase</b>\n{DIVIDER}\n"
        f"🏷️ <b>Product:</b> {esc(prod['name'])}\n"
        f"🔢 <b>Quantity:</b> {quantity}\n"
        f"💵 <b>Total Cost:</b> {cents_to_str(total_cents, sym)}\n"
        f"💰 <b>Balance After:</b> {cents_to_str(bal_cents - total_cents, sym)}",
        parse_mode=ParseMode.HTML,
        reply_markup=purchase_confirm_keyboard(product_id, quantity),
    )
    return ConversationHandler.END


async def cancel_custom_qty(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.pop("buy_product_id", None)
    if update.message:
        await update.message.reply_text("Purchase cancelled.")
    return ConversationHandler.END


async def cancel_and_view_product(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.pop("buy_product_id", None)
    await handle_shop_callback(update, context)
    return ConversationHandler.END


async def _send_confirm_screen(query, db, config, user_id: int, product_id: int, quantity: int) -> None:
    prod = db.get_product(product_id)
    user = db.get_user(user_id)
    if not prod or not prod["is_active"]:
        await query.edit_message_text("❌ Product is no longer available.")
        return
    if int(prod["stock_count"]) < quantity:
        await query.edit_message_text("❌ Not enough stock available.")
        return

    sym = config.currency_symbol
    total_cents = int(prod["price_cents"]) * quantity
    bal_cents = int(user["balance_cents"]) if user else 0
    if bal_cents < total_cents:
        await query.edit_message_text(
            f"❌ <b>Insufficient Balance</b>\n{DIVIDER}\n"
            f"💵 Total cost: <b>{cents_to_str(total_cents, sym)}</b>\n"
            f"💰 Your balance: <b>{cents_to_str(bal_cents, sym)}</b>\n"
            f"📉 Needed: <b>{cents_to_str(total_cents - bal_cents, sym)}</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=low_balance_keyboard(product_id),
        )
        return

    text = (
        f"🧾 <b>Confirm Purchase</b>\n{DIVIDER}\n"
        f"🏷️ <b>Product:</b> {esc(prod['name'])}\n"
        f"🔢 <b>Quantity:</b> {quantity}\n"
        f"💵 <b>Total Cost:</b> {cents_to_str(total_cents, sym)}\n"
        f"💰 <b>Balance After:</b> {cents_to_str(bal_cents - total_cents, sym)}"
    )
    await query.edit_message_text(
        text,
        parse_mode=ParseMode.HTML,
        reply_markup=purchase_confirm_keyboard(product_id, quantity),
    )


async def _execute_purchase(query, db, config, user_id: int, product_id: int, quantity: int) -> None:
    try:
        result = db.purchase_product(user_id, product_id, quantity)
    except PurchaseError as exc:
        await query.edit_message_text(f"❌ Purchase failed: {esc(str(exc))}", parse_mode=ParseMode.HTML)
        return

    sym = config.currency_symbol
    creds_block = "\n".join(f"<code>{esc(c)}</code>" for c in result.credentials)
    text = (
        f"✅ <b>Order #{result.order_id} Delivered!</b>\n"
        f"{DIVIDER}\n"
        f"🏷️ <b>Product:</b> {esc(result.product_name)} × {result.quantity}\n"
        f"💵 <b>Paid:</b> {cents_to_str(result.total_cents, sym)}\n"
        f"💰 <b>Remaining Balance:</b> {cents_to_str(result.new_balance_cents, sym)}\n\n"
        f"🔐 <b>Your Account(s)</b> <i>(tap to copy)</i>:\n{creds_block}"
    )
    markup = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🛍️ Buy More", callback_data="shop:cats"),
                InlineKeyboardButton("📦 My Orders", callback_data="nav:orders"),
            ],
            [InlineKeyboardButton("🏠 Home", callback_data="nav:home")],
        ]
    )
    await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)


def build_shop_handlers() -> list:
    custom_qty_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(handle_shop_callback, pattern=r"^shop:qty:\d+$")],
        states={
            ASK_CUSTOM_QTY: [
                MessageHandler(TEXT_INPUT_FILTER, receive_custom_quantity)
            ],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_custom_qty),
            CommandHandler("start", exit_to_menu),
            CommandHandler("admin", exit_to_menu),
            CallbackQueryHandler(exit_to_menu, pattern=r"^nav:"),
            CallbackQueryHandler(cancel_and_view_product, pattern=r"^shop:prod:\d+$"),
            MessageHandler(MENU_BTN_FILTER, exit_to_menu),
        ],
        per_message=False,
        allow_reentry=True,
    )
    return [
        custom_qty_conv,
        MessageHandler(filters.Regex(f"^{BTN_SHOP}$"), show_shop),
        CallbackQueryHandler(handle_shop_callback, pattern=r"^shop:"),
    ]

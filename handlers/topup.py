"""Top-up flow for Telebirr, Ebirr, and USDT with quick presets & admin review."""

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
    BTN_TOPUP,
    admin_topup_review_keyboard,
    topup_amount_keyboard,
    topup_cancel_keyboard,
    topup_methods_keyboard,
    topup_skip_photo_keyboard,
)
from utils import cents_to_str, decimal_to_cents, esc, etb_to_cents, parse_positive_amount

STATE_AMOUNT = 1
STATE_REF = 2
STATE_PHOTO = 3

METHOD_LABELS = {
    "telebirr": ("Telebirr", "ETB", "telebirr_info"),
    "ebirr": ("Ebirr", "ETB", "ebirr_info"),
    "usdt": ("USDT", "USDT", "usdt_info"),
}


async def show_topup_menu(
    update: Update, context: ContextTypes.DEFAULT_TYPE, as_edit: bool = False
) -> None:
    db, config = get_deps(context)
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

    rate = db.get_etb_rate()
    bal = cents_to_str(int(user["balance_cents"]), config.currency_symbol)
    text = (
        "💳 <b>Top Up Wallet</b>\n"
        f"{DIVIDER}\n"
        f"💰 <b>Current Balance:</b> <code>{bal}</code>\n"
        f"💱 <b>Rate:</b> 1 {config.currency_code} = {rate:g} ETB\n"
        f"{DIVIDER}\n"
        "Select a payment method:"
    )
    markup = topup_methods_keyboard()
    if as_edit and update.callback_query:
        await update.callback_query.edit_message_text(
            text, parse_mode=ParseMode.HTML, reply_markup=markup
        )
    elif update.message:
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)


async def show_topup_history(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    answer_fast(query)

    db, config = get_deps(context)
    rows = db.list_user_topups(query.from_user.id, limit=10)
    markup = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("💳 Top Up", callback_data="nav:topup"),
                InlineKeyboardButton("🏠 Home", callback_data="nav:home"),
            ]
        ]
    )
    if not rows:
        await query.edit_message_text(
            f"📜 <b>Top-Up History</b>\n{DIVIDER}\nNo top-up requests yet.",
            parse_mode=ParseMode.HTML,
            reply_markup=markup,
        )
        return

    status_icon = {"pending": "⏳", "approved": "✅", "rejected": "❌"}
    lines = [f"📜 <b>Your Recent Top-Ups</b>\n{DIVIDER}"]
    for row in rows:
        icon = status_icon.get(row["status"], "•")
        credit = cents_to_str(int(row["credit_cents"]), config.currency_symbol)
        lines.append(
            f"{icon} <b>#{row['id']}</b> {row['method'].upper()} — "
            f"{esc(row['paid_amount'])} {esc(row['paid_currency'])} ({credit}) "
            f"[{row['status']}]"
        )
    await query.edit_message_text("\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=markup)


async def start_topup_method(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query or not query.data:
        return ConversationHandler.END
    answer_fast(query)

    method = query.data.split(":")[2]
    if method not in METHOD_LABELS:
        await query.edit_message_text("❌ Unknown payment method.")
        return ConversationHandler.END

    db, config = get_deps(context)
    user = db.get_user(query.from_user.id)
    if user and user["is_banned"]:
        await query.edit_message_text("🚫 Your account has been suspended.")
        return ConversationHandler.END
    if not await ensure_channel_joined(update, context):
        return ConversationHandler.END

    label, pay_curr, setting_key = METHOD_LABELS[method]
    payment_info = db.get_setting(setting_key, "Not configured.")
    rate = db.get_etb_rate()

    context.user_data["topup"] = {"method": method, "pay_curr": pay_curr}
    rate_note = (
        f"\n💱 <b>Rate:</b> 1 {config.currency_code} = {rate:g} ETB"
        if pay_curr == "ETB"
        else ""
    )
    text = (
        f"💳 <b>{label} Top-Up</b>  <i>(Step 1 of 3)</i>\n"
        f"{DIVIDER}\n"
        f"📌 <b>Send payment to</b> <i>(tap to copy)</i>:\n"
        f"<code>{esc(payment_info)}</code>"
        f"{rate_note}\n"
        f"{DIVIDER}\n"
        f"Tap an amount below or type a custom amount in <b>{pay_curr}</b>:"
    )
    await query.edit_message_text(
        text, parse_mode=ParseMode.HTML, reply_markup=topup_amount_keyboard(pay_curr)
    )
    return STATE_AMOUNT


async def _apply_topup_amount(
    update: Update, context: ContextTypes.DEFAULT_TYPE, raw_amount: str, is_callback: bool
) -> int:
    amount = parse_positive_amount(raw_amount)
    if amount is None:
        msg = "❌ Invalid amount. Please enter a positive number (e.g. 500 or 10.5):"
        if update.message:
            await update.message.reply_text(msg)
        return STATE_AMOUNT

    db, config = get_deps(context)
    data = context.user_data.get("topup", {})
    pay_curr = data.get("pay_curr", "USDT")

    if pay_curr == "ETB":
        credit_cents = etb_to_cents(amount, db.get_etb_rate())
    else:
        credit_cents = decimal_to_cents(amount)

    if credit_cents <= 0:
        if update.message:
            await update.message.reply_text("❌ Amount is too small. Please enter a larger amount.")
        return STATE_AMOUNT

    data["paid_amount"] = (
        f"{amount.normalize():f}" if amount != amount.to_integral() else str(int(amount))
    )
    data["credit_cents"] = credit_cents
    context.user_data["topup"] = data

    credit_str = cents_to_str(credit_cents, config.currency_symbol)
    text = (
        f"🧾 <b>Transaction Reference</b>  <i>(Step 2 of 3)</i>\n"
        f"{DIVIDER}\n"
        f"💵 <b>Sending:</b> {esc(data['paid_amount'])} {pay_curr}\n"
        f"💰 <b>Wallet Credit:</b> <b>{credit_str}</b>\n"
        f"{DIVIDER}\n"
        "Send your <b>Transaction ID / Reference Number</b>:"
    )
    if is_callback and update.callback_query:
        await update.callback_query.edit_message_text(
            text, parse_mode=ParseMode.HTML, reply_markup=topup_cancel_keyboard()
        )
    elif update.message:
        await update.message.reply_text(
            text, parse_mode=ParseMode.HTML, reply_markup=topup_cancel_keyboard()
        )
    return STATE_REF


async def receive_topup_amount_preset(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query or not query.data:
        return STATE_AMOUNT
    answer_fast(query)
    raw_amount = query.data.split(":")[2]
    return await _apply_topup_amount(update, context, raw_amount, is_callback=True)


async def receive_topup_amount_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.message or not update.message.text:
        return STATE_AMOUNT
    return await _apply_topup_amount(update, context, update.message.text, is_callback=False)


async def receive_topup_reference(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.message or not update.message.text:
        return STATE_REF

    ref = update.message.text.strip()
    if len(ref) < 3:
        await update.message.reply_text(
            "❌ Reference ID looks too short. Please send the valid transaction reference:"
        )
        return STATE_REF

    context.user_data["topup"]["reference_id"] = ref
    await update.message.reply_text(
        f"📸 <b>Receipt Screenshot</b>  <i>(Step 3 of 3)</i>\n"
        f"{DIVIDER}\n"
        "Send a <b>photo screenshot</b> of your payment, or tap <b>⏭️ Submit Without Screenshot</b>:",
        parse_mode=ParseMode.HTML,
        reply_markup=topup_skip_photo_keyboard(),
    )
    return STATE_PHOTO


async def receive_topup_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.message or not update.message.photo:
        await update.message.reply_text(
            "Please send a photo screenshot or tap <b>⏭️ Submit Without Screenshot</b>.",
            parse_mode=ParseMode.HTML,
            reply_markup=topup_skip_photo_keyboard(),
        )
        return STATE_PHOTO

    file_id = update.message.photo[-1].file_id
    return await _finalize_topup_submission(update, context, screenshot_file_id=file_id)


async def skip_topup_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if query:
        answer_fast(query)
    return await _finalize_topup_submission(update, context, screenshot_file_id=None)


async def _finalize_topup_submission(
    update: Update, context: ContextTypes.DEFAULT_TYPE, screenshot_file_id: str | None
) -> int:
    db, config = get_deps(context)
    data = context.user_data.pop("topup", None)
    tg_user = update.effective_user
    if not data or not tg_user:
        return ConversationHandler.END

    topup_id = db.create_topup(
        user_id=tg_user.id,
        method=data["method"],
        paid_amount=data["paid_amount"],
        paid_currency=data["pay_curr"],
        credit_cents=int(data["credit_cents"]),
        reference_id=data["reference_id"],
        screenshot_file_id=screenshot_file_id,
    )

    credit_str = cents_to_str(int(data["credit_cents"]), config.currency_symbol)
    user_msg = (
        f"⏳ <b>Top-Up Request #{topup_id} Submitted!</b>\n"
        f"{DIVIDER}\n"
        f"💳 <b>Method:</b> {data['method'].upper()}\n"
        f"💵 <b>Sent:</b> {esc(data['paid_amount'])} {esc(data['pay_curr'])}\n"
        f"💰 <b>Wallet Credit:</b> {credit_str}\n"
        f"🧾 <b>Reference:</b> <code>{esc(data['reference_id'])}</code>\n\n"
        "You will be notified here as soon as an admin approves it!"
    )
    home_markup = InlineKeyboardMarkup(
        [[InlineKeyboardButton("🏠 Home", callback_data="nav:home")]]
    )
    if update.callback_query:
        await update.callback_query.edit_message_text(
            user_msg, parse_mode=ParseMode.HTML, reply_markup=home_markup
        )
    elif update.message:
        await update.message.reply_text(
            user_msg, parse_mode=ParseMode.HTML, reply_markup=home_markup
        )

    uname = f"@{tg_user.username}" if tg_user.username else tg_user.full_name
    admin_caption = (
        f"🔔 <b>New Top-Up Request #{topup_id}</b>\n"
        f"{DIVIDER}\n"
        f"👤 <b>User:</b> {esc(uname)} (<code>{tg_user.id}</code>)\n"
        f"💳 <b>Method:</b> {data['method'].upper()}\n"
        f"💵 <b>Sent:</b> {esc(data['paid_amount'])} {esc(data['pay_curr'])}\n"
        f"💰 <b>Credit:</b> {credit_str}\n"
        f"🧾 <b>Reference:</b> <code>{esc(data['reference_id'])}</code>"
    )
    markup = admin_topup_review_keyboard(topup_id)
    for admin_id in config.admin_ids:
        try:
            if screenshot_file_id:
                await context.bot.send_photo(
                    chat_id=admin_id,
                    photo=screenshot_file_id,
                    caption=admin_caption,
                    parse_mode=ParseMode.HTML,
                    reply_markup=markup,
                )
            else:
                await context.bot.send_message(
                    chat_id=admin_id,
                    text=admin_caption,
                    parse_mode=ParseMode.HTML,
                    reply_markup=markup,
                )
        except Exception:
            pass

    return ConversationHandler.END


async def cancel_topup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.pop("topup", None)
    markup = InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Home", callback_data="nav:home")]])
    if update.callback_query:
        answer_fast(update.callback_query)
        await update.callback_query.edit_message_text("❌ Top-up cancelled.", reply_markup=markup)
    elif update.message:
        await update.message.reply_text("❌ Top-up cancelled.", reply_markup=markup)
    return ConversationHandler.END


def build_topup_handlers() -> list:
    topup_conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                start_topup_method, pattern=r"^topup:method:(telebirr|ebirr|usdt)$"
            )
        ],
        states={
            STATE_AMOUNT: [
                CallbackQueryHandler(receive_topup_amount_preset, pattern=r"^topup:amt:[\d.]+$"),
                MessageHandler(TEXT_INPUT_FILTER, receive_topup_amount_text),
            ],
            STATE_REF: [
                MessageHandler(TEXT_INPUT_FILTER, receive_topup_reference)
            ],
            STATE_PHOTO: [
                MessageHandler(filters.PHOTO, receive_topup_photo),
                CallbackQueryHandler(skip_topup_photo, pattern=r"^topup:skip_photo$"),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(cancel_topup, pattern=r"^topup:cancel$"),
            CallbackQueryHandler(exit_to_menu, pattern=r"^nav:"),
            CommandHandler("cancel", cancel_topup),
            CommandHandler("start", exit_to_menu),
            CommandHandler("admin", exit_to_menu),
            MessageHandler(MENU_BTN_FILTER, exit_to_menu),
        ],
        per_message=False,
        allow_reentry=True,
    )
    return [
        topup_conv,
        MessageHandler(filters.Regex(f"^{BTN_TOPUP}$"), show_topup_menu),
        CallbackQueryHandler(show_topup_history, pattern=r"^topup:history$"),
    ]

"""Admin panel handlers for top-up approvals, simple catalog/stock setup, and channel settings."""

from __future__ import annotations

import sqlite3
from decimal import Decimal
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

from database import TopupError
from handlers.common import (
    DIVIDER,
    MENU_BTN_FILTER,
    TEXT_INPUT_FILTER,
    answer_fast,
    clear_temp_state,
    exit_to_menu,
    get_deps,
    is_admin_user,
)
from keyboards import BTN_ADMIN, admin_menu_keyboard, admin_topup_review_keyboard
from utils import (
    cents_to_str,
    decimal_to_cents,
    esc,
    normalize_channel_url,
    parse_positive_amount,
)

(
    ADM_ADD_CAT,
    ADM_PROD_PICK_CAT,
    ADM_PROD_NAME,
    ADM_PROD_PRICE,
    ADM_PROD_DESC,
    ADM_ADD_STOCK,
    ADM_EDIT_PRICE,
    ADM_EDIT_PROD_NAME,
    ADM_EDIT_PROD_DESC,
    ADM_EDIT_SETTING,
    ADM_USER_LOOKUP,
    ADM_USER_BALANCE,
) = range(12)


def _cancel_markup(back_cb: str = "adm:home") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data=back_cb)]])

SETTING_LABELS = {
    "telebirr_info": "Telebirr Payment Details (e.g. 0911223344 | Name)",
    "ebirr_info": "Ebirr Payment Details (e.g. 0922334455 | Name)",
    "usdt_info": "USDT Wallet Details (e.g. TRC20: TYourAddress)",
    "etb_rate": "ETB per 1 USD Rate (positive number, e.g. 125)",
    "support_contact": "Support Contact (e.g. @YourUsername)",
    "channel_link": "Telegram Channel (@username or https://t.me/... link)",
}


def _dashboard_text(db, config) -> tuple[str, int]:
    stats = db.get_dashboard_stats()
    sym = config.currency_symbol
    ch_set = "✅" if db.get_setting("channel_link", "").strip() else "⚠️"
    tb_set = "✅" if "XXXXXXXX" not in db.get_setting("telebirr_info", "") else "⚠️"
    eb_set = "✅" if "XXXXXXXX" not in db.get_setting("ebirr_info", "") else "⚠️"
    us_set = "✅" if "TYourUSDTAddressHere" not in db.get_setting("usdt_info", "") else "⚠️"
    st_set = "✅" if stats["unsold_stock"] > 0 else "⚠️"

    text = (
        "🛠 <b>Admin Dashboard</b>\n"
        f"{DIVIDER}\n"
        f"👥 <b>Users:</b> {stats['users_count']}  |  📦 <b>Orders:</b> {stats['orders_count']}\n"
        f"💵 <b>Revenue:</b> {cents_to_str(stats['revenue_cents'], sym)}\n"
        f"✅ <b>Top-Ups:</b> {cents_to_str(stats['approved_topups_cents'], sym)}\n"
        f"⏳ <b>Pending:</b> {stats['pending_topups']}  |  🔐 <b>Stock:</b> {stats['unsold_stock']}\n"
        f"{DIVIDER}\n"
        f"<b>Setup Checklist:</b>\n"
        f"{tb_set} Telebirr   {eb_set} Ebirr   {us_set} USDT\n"
        f"{ch_set} Channel    {st_set} Stock Ready"
    )
    return text, stats["pending_topups"]


async def show_admin_home(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db, config = get_deps(context)
    user = update.effective_user
    if not user or not is_admin_user(user.id, config):
        if update.message:
            await update.message.reply_text("⛔ Admin access required.")
        elif update.callback_query:
            await update.callback_query.answer("Admin access required.", show_alert=True)
        return

    text, pending = _dashboard_text(db, config)
    markup = admin_menu_keyboard(pending)
    if update.message:
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
    elif update.callback_query:
        answer_fast(update.callback_query)
        await update.callback_query.edit_message_text(
            text, parse_mode=ParseMode.HTML, reply_markup=markup
        )


async def _edit_or_caption(query, text: str, reply_markup=None) -> None:
    if query.message and query.message.photo:
        await query.edit_message_caption(
            caption=text, parse_mode=ParseMode.HTML, reply_markup=reply_markup
        )
    else:
        await query.edit_message_text(
            text=text, parse_mode=ParseMode.HTML, reply_markup=reply_markup
        )


async def handle_admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return
    db, config = get_deps(context)
    if not is_admin_user(query.from_user.id, config):
        await query.answer("⛔ Admin access required.", show_alert=True)
        return

    parts = query.data.split(":")
    action = parts[1]
    if action != "prod_clear":
        answer_fast(query)

    if action == "home":
        text, pending = _dashboard_text(db, config)
        await query.edit_message_text(
            text, parse_mode=ParseMode.HTML, reply_markup=admin_menu_keyboard(pending)
        )
        return

    if action == "topups":
        await _render_pending_topups(query, db, config)
        return

    if action == "topup_view":
        await _render_single_topup(query, db, config, int(parts[2]))
        return

    if action in ("topup_ok", "topup_no"):
        await _process_topup_decision(
            query, context, db, config, int(parts[2]), approve=(action == "topup_ok")
        )
        return

    if action == "cats":
        await _render_admin_categories(query, db)
        return

    if action == "cat_toggle":
        db.toggle_category(int(parts[2]))
        await _render_admin_categories(query, db)
        return

    if action == "prods":
        await _render_admin_products(query, db, config)
        return

    if action == "prod_view":
        await _render_admin_product_detail(query, db, config, int(parts[2]))
        return

    if action == "prod_toggle":
        prod_id = int(parts[2])
        db.toggle_product(prod_id)
        await _render_admin_product_detail(query, db, config, prod_id)
        return

    if action == "prod_clear":
        prod_id = int(parts[2])
        removed = db.clear_unsold_stock(prod_id)
        await query.answer(f"Cleared {removed} unsold items.", show_alert=True)
        await _render_admin_product_detail(query, db, config, prod_id)
        return

    if action == "pay":
        await _render_payment_settings(query, db, config)
        return

    if action == "channel":
        await _render_channel_settings(query, db)
        return

    if action == "ch_toggle":
        cur = db.get_setting("channel_force_join", "0")
        db.set_setting("channel_force_join", "0" if cur == "1" else "1")
        await _render_channel_settings(query, db)
        return

    if action == "ch_clear":
        db.set_setting("channel_link", "")
        db.set_setting("channel_force_join", "0")
        await _render_channel_settings(query, db)
        return

    if action == "user_ban":
        target_id = int(parts[2])
        target = db.get_user(target_id)
        if target:
            db.set_user_ban(target_id, not bool(target["is_banned"]))
        await _render_user_admin_card(query, db, config, target_id)
        return


async def _render_pending_topups(query, db, config) -> None:
    rows = db.list_pending_topups(limit=20)
    if not rows:
        await query.edit_message_text(
            f"⏳ <b>Pending Top-Ups</b>\n{DIVIDER}\nAll caught up! No pending requests.",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("⬅️ Back", callback_data="adm:home")]]
            ),
        )
        return

    buttons = []
    for row in rows:
        credit = cents_to_str(int(row["credit_cents"]), config.currency_symbol)
        label = (
            f"#{row['id']} • {row['method'].upper()} "
            f"{row['paid_amount']} {row['paid_currency']} ({credit})"
        )
        buttons.append([InlineKeyboardButton(label, callback_data=f"adm:topup_view:{row['id']}")])
    buttons.append([InlineKeyboardButton("⬅️ Back", callback_data="adm:home")])
    await query.edit_message_text(
        f"⏳ <b>Pending Top-Ups ({len(rows)})</b>\n{DIVIDER}\nTap a request to review:",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(buttons),
    )


async def _render_single_topup(query, db, config, topup_id: int) -> None:
    row = db.get_topup(topup_id)
    if not row:
        await query.edit_message_text("❌ Top-up not found.")
        return
    credit = cents_to_str(int(row["credit_cents"]), config.currency_symbol)
    uname = f"@{row['username']}" if row["username"] else row["full_name"]
    text = (
        f"🔔 <b>Top-Up #{row['id']} ({row['status'].upper()})</b>\n"
        f"{DIVIDER}\n"
        f"👤 <b>User:</b> {esc(uname)} (<code>{row['user_id']}</code>)\n"
        f"💳 <b>Method:</b> {row['method'].upper()}\n"
        f"💵 <b>Sent:</b> {esc(row['paid_amount'])} {esc(row['paid_currency'])}\n"
        f"💰 <b>Credit:</b> {credit}\n"
        f"🧾 <b>Reference:</b> <code>{esc(row['reference_id'])}</code>\n"
        f"🕒 <b>Created:</b> {esc(row['created_at'])}"
    )
    rows = []
    if row["status"] == "pending":
        rows.extend(admin_topup_review_keyboard(topup_id).inline_keyboard)
    rows.append([InlineKeyboardButton("⬅️ Pending List", callback_data="adm:topups")])
    await query.edit_message_text(
        text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(rows)
    )


async def _process_topup_decision(
    query, context, db, config, topup_id: int, approve: bool
) -> None:
    admin_id = query.from_user.id
    sym = config.currency_symbol
    try:
        if approve:
            topup, new_balance_cents = db.approve_topup(topup_id, admin_id)
            credit_str = cents_to_str(int(topup["credit_cents"]), sym)
            new_bal_str = cents_to_str(new_balance_cents, sym)
            status_text = (
                f"✅ <b>Top-Up #{topup_id} APPROVED</b>\n"
                f"👤 User: <code>{topup['user_id']}</code>  |  Credited: <b>{credit_str}</b>"
            )
            await _edit_or_caption(query, status_text)
            try:
                await context.bot.send_message(
                    chat_id=int(topup["user_id"]),
                    text=(
                        f"✅ <b>Top-Up #{topup_id} Approved!</b>\n"
                        f"{DIVIDER}\n"
                        f"💳 Method: {topup['method'].upper()}\n"
                        f"💰 Credited: <b>{credit_str}</b>\n"
                        f"🏦 New Balance: <b>{new_bal_str}</b>"
                    ),
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass
        else:
            topup = db.reject_topup(topup_id, admin_id)
            status_text = (
                f"❌ <b>Top-Up #{topup_id} REJECTED</b>\n"
                f"👤 User: <code>{topup['user_id']}</code>"
            )
            await _edit_or_caption(query, status_text)
            try:
                await context.bot.send_message(
                    chat_id=int(topup["user_id"]),
                    text=(
                        f"❌ <b>Top-Up #{topup_id} Rejected</b>\n"
                        f"{DIVIDER}\n"
                        "Your payment could not be verified. Contact support if this is a mistake."
                    ),
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass
    except TopupError as exc:
        await _edit_or_caption(query, f"ℹ️ {esc(str(exc))}")


async def _render_admin_categories(query, db) -> None:
    cats = db.list_categories(active_only=False)
    lines = [f"📁 <b>Manage Categories</b>\n{DIVIDER}"]
    buttons = []
    for c in cats:
        state = "✅ Active" if c["is_active"] else "🚫 Hidden"
        lines.append(f"• <b>{esc(c['name'])}</b> — {c['product_count']} products ({state})")
        buttons.append(
            [
                InlineKeyboardButton(
                    f"{'🚫 Hide' if c['is_active'] else '✅ Show'} {c['name']}",
                    callback_data=f"adm:cat_toggle:{c['id']}",
                )
            ]
        )
    if not cats:
        lines.append("<i>No categories yet. Tap ➕ Add Category below.</i>")
    buttons.append([InlineKeyboardButton("➕ Add Category", callback_data="adm:cat_add")])
    buttons.append([InlineKeyboardButton("⬅️ Back", callback_data="adm:home")])
    await query.edit_message_text(
        "\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(buttons)
    )


async def _render_admin_products(query, db, config) -> None:
    prods = db.list_products(active_only=False)
    buttons = []
    for p in prods:
        price = cents_to_str(int(p["price_cents"]), config.currency_symbol)
        flag = "🟢" if p["is_active"] else "🚫"
        buttons.append(
            [
                InlineKeyboardButton(
                    f"{flag} {p['name']} — {price} ({p['stock_count']} left)",
                    callback_data=f"adm:prod_view:{p['id']}",
                )
            ]
        )
    buttons.append([InlineKeyboardButton("➕ Add Product", callback_data="adm:prod_add")])
    buttons.append([InlineKeyboardButton("⬅️ Back", callback_data="adm:home")])
    text = (
        f"🏷️ <b>Products & Stock</b>\n{DIVIDER}\nSelect a product to add stock or edit:"
        if prods
        else f"🏷️ <b>Products & Stock</b>\n{DIVIDER}\nNo products yet. Tap <b>➕ Add Product</b> below."
    )
    await query.edit_message_text(
        text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(buttons)
    )


async def _render_admin_product_detail(query, db, config, product_id: int) -> None:
    p = db.get_product(product_id)
    if not p:
        await query.edit_message_text("❌ Product not found.")
        return
    price = cents_to_str(int(p["price_cents"]), config.currency_symbol)
    status = "✅ Active" if p["is_active"] else "🚫 Hidden"
    text = (
        f"🏷️ <b>{esc(p['name'])}</b>\n"
        f"{DIVIDER}\n"
        f"📁 <b>Category:</b> {esc(p['category_name'])}\n"
        f"💵 <b>Price:</b> <b>{price}</b>\n"
        f"📦 <b>Available Stock:</b> <b>{p['stock_count']}</b>\n"
        f"👁️ <b>Status:</b> {status}\n"
        f"📝 <b>Description:</b> {esc(p['description']) or '<i>None</i>'}"
    )
    buttons = [
        [InlineKeyboardButton("➕ Add Stock (Lines or .txt)", callback_data=f"adm:stock_add:{product_id}")],
        [
            InlineKeyboardButton("💲 Edit Price", callback_data=f"adm:prod_price:{product_id}"),
            InlineKeyboardButton("✏️ Edit Name", callback_data=f"adm:prod_name:{product_id}"),
        ],
        [
            InlineKeyboardButton("📝 Edit Desc", callback_data=f"adm:prod_desc:{product_id}"),
            InlineKeyboardButton(
                "🚫 Hide" if p["is_active"] else "✅ Activate",
                callback_data=f"adm:prod_toggle:{product_id}",
            ),
        ],
        [InlineKeyboardButton("🗑️ Clear Unsold Stock", callback_data=f"adm:prod_clear:{product_id}")],
        [InlineKeyboardButton("⬅️ All Products", callback_data="adm:prods")],
    ]
    await query.edit_message_text(
        text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(buttons)
    )


async def _render_payment_settings(query, db, config) -> None:
    telebirr = db.get_setting("telebirr_info")
    ebirr = db.get_setting("ebirr_info")
    usdt = db.get_setting("usdt_info")
    rate = db.get_etb_rate()
    support = db.get_setting("support_contact")
    text = (
        f"💳 <b>Payment & Store Settings</b>\n{DIVIDER}\n"
        f"📱 <b>Telebirr:</b> <code>{esc(telebirr)}</code>\n"
        f"📲 <b>Ebirr:</b> <code>{esc(ebirr)}</code>\n"
        f"🪙 <b>USDT:</b> <code>{esc(usdt)}</code>\n"
        f"💱 <b>ETB Rate:</b> 1 {config.currency_code} = {rate:g} ETB\n"
        f"🆘 <b>Support:</b> {esc(support)}"
    )
    buttons = [
        [
            InlineKeyboardButton("✏️ Telebirr", callback_data="adm:set:telebirr_info"),
            InlineKeyboardButton("✏️ Ebirr", callback_data="adm:set:ebirr_info"),
        ],
        [
            InlineKeyboardButton("✏️ USDT", callback_data="adm:set:usdt_info"),
            InlineKeyboardButton("💱 ETB Rate", callback_data="adm:set:etb_rate"),
        ],
        [InlineKeyboardButton("🆘 Support Contact", callback_data="adm:set:support_contact")],
        [InlineKeyboardButton("⬅️ Back", callback_data="adm:home")],
    ]
    await query.edit_message_text(
        text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(buttons)
    )


async def _render_channel_settings(query, db) -> None:
    raw_link = db.get_setting("channel_link", "").strip()
    force = db.get_setting("channel_force_join", "0") == "1"
    url = normalize_channel_url(raw_link)
    link_display = f"<code>{esc(raw_link)}</code>" if raw_link else "<i>Not set</i>"
    force_display = "🔒 ON (Users must join)" if force else "🔓 OFF (Button only)"

    text = (
        f"📢 <b>Telegram Channel Settings</b>\n{DIVIDER}\n"
        f"🔗 <b>Channel:</b> {link_display}\n"
        f"🚪 <b>Force-Join Gate:</b> {force_display}\n\n"
        "<i>Tip: To use Force-Join on a public channel (@username), add this bot as an "
        "<b>Administrator</b> inside your Telegram Channel settings.</i>"
    )
    buttons = [
        [InlineKeyboardButton("✏️ Set Channel Link / @username", callback_data="adm:set:channel_link")],
        [
            InlineKeyboardButton(
                "🔓 Turn Force-Join OFF" if force else "🔒 Turn Force-Join ON",
                callback_data="adm:ch_toggle",
            )
        ],
    ]
    if url:
        buttons.append(
            [
                InlineKeyboardButton("🔗 Open Channel", url=url),
                InlineKeyboardButton("🗑️ Remove Channel", callback_data="adm:ch_clear"),
            ]
        )
    buttons.append([InlineKeyboardButton("⬅️ Back", callback_data="adm:home")])
    await query.edit_message_text(
        text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(buttons)
    )


async def _render_user_admin_card(query_or_msg, db, config, target_id: int, is_msg: bool = False) -> None:
    target = db.get_user(target_id)
    if not target:
        txt = f"❌ User <code>{target_id}</code> not found. They must send /start first."
        if is_msg:
            await query_or_msg.reply_text(txt, parse_mode=ParseMode.HTML)
        else:
            await query_or_msg.edit_message_text(txt, parse_mode=ParseMode.HTML)
        return

    sym = config.currency_symbol
    bal = cents_to_str(int(target["balance_cents"]), sym)
    ban_label = "🚫 BANNED" if target["is_banned"] else "✅ Active"
    uname = f"@{target['username']}" if target["username"] else target["full_name"]
    txt = (
        f"👤 <b>User Management</b>\n{DIVIDER}\n"
        f"🆔 <b>ID:</b> <code>{target['user_id']}</code>\n"
        f"👤 <b>User:</b> {esc(uname)}\n"
        f"💰 <b>Balance:</b> {bal}\n"
        f"📌 <b>Status:</b> {ban_label}"
    )
    markup = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("💰 Add / Deduct Balance", callback_data=f"adm:user_bal:{target_id}")],
            [
                InlineKeyboardButton(
                    "✅ Unban User" if target["is_banned"] else "🚫 Ban User",
                    callback_data=f"adm:user_ban:{target_id}",
                )
            ],
            [InlineKeyboardButton("⬅️ Admin Home", callback_data="adm:home")],
        ]
    )
    if is_msg:
        await query_or_msg.reply_text(txt, parse_mode=ParseMode.HTML, reply_markup=markup)
    else:
        await query_or_msg.edit_message_text(txt, parse_mode=ParseMode.HTML, reply_markup=markup)


# --- Admin Multi-Step Conversation Flows ---

async def start_add_category(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query:
        return ConversationHandler.END
    _, config = get_deps(context)
    if not is_admin_user(query.from_user.id, config):
        return ConversationHandler.END
    answer_fast(query)
    await query.edit_message_text(
        f"📁 <b>New Category</b>\n{DIVIDER}\n"
        "Type the category name (e.g. <code>Gaming Accounts</code>):",
        parse_mode=ParseMode.HTML,
        reply_markup=_cancel_markup("adm:cats"),
    )
    return ADM_ADD_CAT


async def finish_add_category(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.message or not update.message.text:
        return ADM_ADD_CAT
    db, _ = get_deps(context)
    parts = [p.strip() for p in update.message.text.split("|", 1)]
    name = parts[0]
    desc = parts[1] if len(parts) > 1 else ""
    if not name:
        await update.message.reply_text("❌ Category name cannot be empty.")
        return ADM_ADD_CAT
    try:
        cat_id = db.create_category(name, desc)
    except sqlite3.IntegrityError:
        await update.message.reply_text("❌ A category with that name already exists.")
        return ConversationHandler.END

    markup = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("➕ Add a Product Now", callback_data="adm:prod_add")],
            [InlineKeyboardButton("⬅️ Back to Admin", callback_data="adm:home")],
        ]
    )
    await update.message.reply_text(
        f"✅ Category <b>{esc(name)}</b> created (ID #{cat_id})!",
        parse_mode=ParseMode.HTML,
        reply_markup=markup,
    )
    return ConversationHandler.END


async def start_add_product(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query:
        return ConversationHandler.END
    db, config = get_deps(context)
    if not is_admin_user(query.from_user.id, config):
        return ConversationHandler.END
    answer_fast(query)

    cats = db.list_categories(active_only=False)
    if not cats:
        await query.edit_message_text(
            "❌ Create a category first before adding a product.",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("➕ Add Category", callback_data="adm:cat_add")]]
            ),
        )
        return ConversationHandler.END

    buttons = [
        [InlineKeyboardButton(f"📁 {c['name']}", callback_data=f"adm:prod_cat:{c['id']}")]
        for c in cats
    ]
    buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="adm:prods")])
    await query.edit_message_text(
        f"🏷️ <b>Add Product</b>  <i>(Step 1 of 4)</i>\n{DIVIDER}\nTap a category:",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(buttons),
    )
    return ADM_PROD_PICK_CAT


async def pick_product_category(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query or not query.data:
        return ConversationHandler.END
    answer_fast(query)
    cat_id = int(query.data.split(":")[2])
    context.user_data["adm_new_prod"] = {"category_id": cat_id}
    await query.edit_message_text(
        f"🏷️ <b>Add Product</b>  <i>(Step 2 of 4)</i>\n{DIVIDER}\n"
        "Type the <b>Product Name</b> (e.g. <code>Netflix UHD 1 Month</code>):",
        parse_mode=ParseMode.HTML,
        reply_markup=_cancel_markup("adm:prods"),
    )
    return ADM_PROD_NAME


async def receive_product_name(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.message or not update.message.text:
        return ADM_PROD_NAME
    name = update.message.text.strip()
    if not name:
        await update.message.reply_text("❌ Name cannot be empty.", reply_markup=_cancel_markup("adm:prods"))
        return ADM_PROD_NAME
    _, config = get_deps(context)
    context.user_data["adm_new_prod"]["name"] = name
    await update.message.reply_text(
        f"🏷️ <b>Add Product</b>  <i>(Step 3 of 4)</i>\n{DIVIDER}\n"
        f"Type the <b>Price in {config.currency_code}</b> (e.g. <code>4.50</code>):",
        parse_mode=ParseMode.HTML,
        reply_markup=_cancel_markup("adm:prods"),
    )
    return ADM_PROD_PRICE


async def receive_product_price(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.message or not update.message.text:
        return ADM_PROD_PRICE
    price_dec = parse_positive_amount(update.message.text)
    if price_dec is None:
        await update.message.reply_text(
            "❌ Enter a valid positive price (e.g. 5 or 3.50):",
            reply_markup=_cancel_markup("adm:prods"),
        )
        return ADM_PROD_PRICE

    context.user_data["adm_new_prod"]["price_cents"] = decimal_to_cents(price_dec)
    markup = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("⏭️ Skip Description", callback_data="adm:prod_skip_desc")],
            [InlineKeyboardButton("❌ Cancel", callback_data="adm:prods")],
        ]
    )
    await update.message.reply_text(
        f"🏷️ <b>Add Product</b>  <i>(Step 4 of 4)</i>\n{DIVIDER}\n"
        "Type a short <b>Description</b> (e.g. <code>Private profile, 30 days</code>), or tap Skip:",
        parse_mode=ParseMode.HTML,
        reply_markup=markup,
    )
    return ADM_PROD_DESC


async def _save_new_product(update: Update, context: ContextTypes.DEFAULT_TYPE, desc: str) -> int:
    db, config = get_deps(context)
    data = context.user_data.pop("adm_new_prod", None)
    if not data:
        return ConversationHandler.END

    prod_id = db.create_product(
        data["category_id"], data["name"], int(data["price_cents"]), desc
    )
    price_str = cents_to_str(int(data["price_cents"]), config.currency_symbol)
    text = (
        f"✅ <b>Product Created!</b>\n{DIVIDER}\n"
        f"🏷️ <b>Name:</b> {esc(data['name'])}\n"
        f"💵 <b>Price:</b> {price_str}\n\n"
        "Tap below to upload accounts into its stock right now:"
    )
    markup = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("➕ Add Stock Now", callback_data=f"adm:stock_add:{prod_id}")],
            [InlineKeyboardButton("⬅️ Back to Admin", callback_data="adm:home")],
        ]
    )
    if update.callback_query:
        await update.callback_query.edit_message_text(
            text, parse_mode=ParseMode.HTML, reply_markup=markup
        )
    elif update.message:
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
    return ConversationHandler.END


async def receive_product_desc(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    desc = update.message.text.strip() if update.message and update.message.text else ""
    return await _save_new_product(update, context, desc)


async def skip_product_desc(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if query:
        answer_fast(query)
    return await _save_new_product(update, context, "")


async def start_add_stock(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query or not query.data:
        return ConversationHandler.END
    db, config = get_deps(context)
    if not is_admin_user(query.from_user.id, config):
        return ConversationHandler.END
    answer_fast(query)

    prod_id = int(query.data.split(":")[2])
    prod = db.get_product(prod_id)
    if not prod:
        await query.edit_message_text("❌ Product not found.")
        return ConversationHandler.END

    context.user_data["adm_stock_prod_id"] = prod_id
    await query.edit_message_text(
        f"📦 <b>Add Stock — {esc(prod['name'])}</b>\n{DIVIDER}\n"
        "Send accounts <b>one per line</b> (e.g. <code>email@mail.com:pass123</code>), "
        "or upload a <code>.txt</code> file.",
        parse_mode=ParseMode.HTML,
        reply_markup=_cancel_markup(f"adm:prod_view:{prod_id}"),
    )
    return ADM_ADD_STOCK


async def finish_add_stock(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.message:
        return ADM_ADD_STOCK
    db, _ = get_deps(context)
    prod_id = context.user_data.get("adm_stock_prod_id")
    if not prod_id:
        return ConversationHandler.END

    lines: list[str] = []
    if update.message.document:
        doc = update.message.document
        if doc.file_size and doc.file_size > 2 * 1024 * 1024:
            await update.message.reply_text("❌ File too large (max 2 MB).")
            return ADM_ADD_STOCK
        tg_file = await doc.get_file()
        raw_bytes = await tg_file.download_as_bytearray()
        lines = raw_bytes.decode("utf-8", errors="replace").splitlines()
    elif update.message.text:
        lines = update.message.text.splitlines()
    else:
        await update.message.reply_text("Send plain text lines or a .txt file, or /cancel.")
        return ADM_ADD_STOCK

    added = db.add_stock_bulk(prod_id, lines)
    prod = db.get_product(prod_id)
    context.user_data.pop("adm_stock_prod_id", None)
    markup = InlineKeyboardMarkup(
        [[InlineKeyboardButton("⬅️ View Product", callback_data=f"adm:prod_view:{prod_id}")]]
    )
    await update.message.reply_text(
        f"✅ Added <b>{added}</b> account(s) to <b>{esc(prod['name'] if prod else '')}</b>!\n"
        f"📦 Total in stock: <b>{prod['stock_count'] if prod else added}</b>",
        parse_mode=ParseMode.HTML,
        reply_markup=markup,
    )
    return ConversationHandler.END


async def start_edit_price(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query or not query.data:
        return ConversationHandler.END
    _, config = get_deps(context)
    if not is_admin_user(query.from_user.id, config):
        return ConversationHandler.END
    answer_fast(query)

    prod_id = int(query.data.split(":")[2])
    context.user_data["adm_price_prod_id"] = prod_id
    await query.edit_message_text(
        f"💲 Send the new price in <b>{config.currency_code}</b> (e.g. <code>5.99</code>):",
        parse_mode=ParseMode.HTML,
        reply_markup=_cancel_markup(f"adm:prod_view:{prod_id}"),
    )
    return ADM_EDIT_PRICE


async def finish_edit_price(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.message or not update.message.text:
        return ADM_EDIT_PRICE
    db, config = get_deps(context)
    prod_id = context.user_data.get("adm_price_prod_id")
    amount = parse_positive_amount(update.message.text)
    if not prod_id or amount is None:
        await update.message.reply_text("❌ Enter a valid positive price, or tap Cancel.")
        return ADM_EDIT_PRICE

    price_cents = decimal_to_cents(amount)
    db.update_product_price(prod_id, price_cents)
    context.user_data.pop("adm_price_prod_id", None)
    await update.message.reply_text(
        f"✅ Price updated to <b>{cents_to_str(price_cents, config.currency_symbol)}</b>.",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("⬅️ View Product", callback_data=f"adm:prod_view:{prod_id}")]]
        ),
    )
    return ConversationHandler.END


async def start_edit_prod_name(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query or not query.data:
        return ConversationHandler.END
    _, config = get_deps(context)
    if not is_admin_user(query.from_user.id, config):
        return ConversationHandler.END
    answer_fast(query)
    prod_id = int(query.data.split(":")[2])
    context.user_data["adm_edit_prod"] = prod_id
    await query.edit_message_text(
        "✏️ Send the new <b>Product Name</b>:",
        parse_mode=ParseMode.HTML,
        reply_markup=_cancel_markup(f"adm:prod_view:{prod_id}"),
    )
    return ADM_EDIT_PROD_NAME


async def finish_edit_prod_name(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.message or not update.message.text:
        return ADM_EDIT_PROD_NAME
    db, _ = get_deps(context)
    prod_id = context.user_data.get("adm_edit_prod")
    name = update.message.text.strip()
    if not prod_id or not name:
        await update.message.reply_text("❌ Name cannot be empty.")
        return ADM_EDIT_PROD_NAME
    db.update_product_name(prod_id, name)
    context.user_data.pop("adm_edit_prod", None)
    await update.message.reply_text(
        f"✅ Product name updated to <b>{esc(name)}</b>.",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("⬅️ View Product", callback_data=f"adm:prod_view:{prod_id}")]]
        ),
    )
    return ConversationHandler.END


async def start_edit_prod_desc(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query or not query.data:
        return ConversationHandler.END
    _, config = get_deps(context)
    if not is_admin_user(query.from_user.id, config):
        return ConversationHandler.END
    answer_fast(query)
    prod_id = int(query.data.split(":")[2])
    context.user_data["adm_edit_prod"] = prod_id
    await query.edit_message_text(
        "📝 Send the new <b>Product Description</b> (or type <code>clear</code> to remove it):",
        parse_mode=ParseMode.HTML,
        reply_markup=_cancel_markup(f"adm:prod_view:{prod_id}"),
    )
    return ADM_EDIT_PROD_DESC


async def finish_edit_prod_desc(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.message or not update.message.text:
        return ADM_EDIT_PROD_DESC
    db, _ = get_deps(context)
    prod_id = context.user_data.get("adm_edit_prod")
    desc = update.message.text.strip()
    if not prod_id:
        return ConversationHandler.END
    if desc.lower() == "clear":
        desc = ""
    db.update_product_description(prod_id, desc)
    context.user_data.pop("adm_edit_prod", None)
    await update.message.reply_text(
        "✅ Product description updated.",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("⬅️ View Product", callback_data=f"adm:prod_view:{prod_id}")]]
        ),
    )
    return ConversationHandler.END


async def start_edit_setting(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query or not query.data:
        return ConversationHandler.END
    db, config = get_deps(context)
    if not is_admin_user(query.from_user.id, config):
        return ConversationHandler.END
    answer_fast(query)

    key = query.data.split(":")[2]
    if key not in SETTING_LABELS:
        return ConversationHandler.END
    context.user_data["adm_setting_key"] = key
    current = db.get_setting(key, "")
    back_cb = "adm:channel" if key == "channel_link" else "adm:pay"
    current_line = f"📌 <b>Current:</b> <code>{esc(current)}</code>\n\n" if current else ""
    await query.edit_message_text(
        f"✏️ <b>Edit {SETTING_LABELS[key]}</b>\n{DIVIDER}\n"
        f"{current_line}"
        "Type and send the new value as a message below:",
        parse_mode=ParseMode.HTML,
        reply_markup=_cancel_markup(back_cb),
    )
    return ADM_EDIT_SETTING


async def finish_edit_setting(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.message or not update.message.text:
        return ADM_EDIT_SETTING
    db, _ = get_deps(context)
    key = context.user_data.get("adm_setting_key")
    val = update.message.text.strip()
    if not key or not val:
        return ConversationHandler.END

    if key == "etb_rate":
        parsed = parse_positive_amount(val)
        if parsed is None:
            await update.message.reply_text("❌ Rate must be a positive number (e.g. 125).")
            return ADM_EDIT_SETTING
        val = str(float(parsed))

    if key == "channel_link" and not normalize_channel_url(val):
        await update.message.reply_text(
            "❌ Enter a valid <code>@username</code> or <code>https://t.me/...</code> link.",
            parse_mode=ParseMode.HTML,
        )
        return ADM_EDIT_SETTING

    db.set_setting(key, val)
    context.user_data.pop("adm_setting_key", None)
    back_cb = "adm:channel" if key == "channel_link" else "adm:pay"
    await update.message.reply_text(
        f"✅ Updated <b>{SETTING_LABELS[key]}</b>:\n<code>{esc(val)}</code>",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("⬅️ Back to Settings", callback_data=back_cb)]]
        ),
    )
    return ConversationHandler.END


async def start_user_lookup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query:
        return ConversationHandler.END
    _, config = get_deps(context)
    if not is_admin_user(query.from_user.id, config):
        return ConversationHandler.END
    answer_fast(query)
    await query.edit_message_text(
        "👤 Send the Telegram <b>User ID</b> to manage:",
        parse_mode=ParseMode.HTML,
        reply_markup=_cancel_markup("adm:home"),
    )
    return ADM_USER_LOOKUP


async def finish_user_lookup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.message or not update.message.text:
        return ADM_USER_LOOKUP
    raw = update.message.text.strip()
    if not raw.isdigit():
        await update.message.reply_text("❌ Enter a numeric Telegram User ID, or /cancel.")
        return ADM_USER_LOOKUP
    db, config = get_deps(context)
    await _render_user_admin_card(update.message, db, config, int(raw), is_msg=True)
    return ConversationHandler.END


async def start_user_balance(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query or not query.data:
        return ConversationHandler.END
    _, config = get_deps(context)
    if not is_admin_user(query.from_user.id, config):
        return ConversationHandler.END
    answer_fast(query)

    target_id = int(query.data.split(":")[2])
    context.user_data["adm_bal_target_id"] = target_id
    await query.edit_message_text(
        f"💰 Enter amount to add or deduct for <code>{target_id}</code> "
        f"(e.g. <code>10</code> or <code>-5</code>):",
        parse_mode=ParseMode.HTML,
        reply_markup=_cancel_markup("adm:home"),
    )
    return ADM_USER_BALANCE


async def finish_user_balance(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.message or not update.message.text:
        return ADM_USER_BALANCE
    db, config = get_deps(context)
    target_id = context.user_data.get("adm_bal_target_id")
    raw = update.message.text.strip().replace(",", "")
    try:
        dec = Decimal(raw)
    except Exception:
        await update.message.reply_text("❌ Invalid number. Use e.g. 10 or -5, or /cancel.")
        return ADM_USER_BALANCE

    delta_cents = decimal_to_cents(dec)
    if not target_id or delta_cents == 0:
        await update.message.reply_text("❌ Non-zero amount required.")
        return ADM_USER_BALANCE

    try:
        new_bal = db.adjust_balance(target_id, delta_cents)
    except ValueError as exc:
        await update.message.reply_text(f"❌ {esc(str(exc))}")
        return ConversationHandler.END

    context.user_data.pop("adm_bal_target_id", None)
    await update.message.reply_text(
        f"✅ User <code>{target_id}</code> balance is now "
        f"<b>{cents_to_str(new_bal, config.currency_symbol)}</b>.",
        parse_mode=ParseMode.HTML,
    )
    return ConversationHandler.END


async def cancel_admin_conv(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    clear_temp_state(context)
    if update.message:
        await update.message.reply_text("Cancelled.")
    return ConversationHandler.END


async def cancel_and_route_admin_cb(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    clear_temp_state(context)
    await handle_admin_callback(update, context)
    return ConversationHandler.END


def build_admin_handlers() -> list:
    admin_conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(start_add_category, pattern=r"^adm:cat_add$"),
            CallbackQueryHandler(start_add_product, pattern=r"^adm:prod_add$"),
            CallbackQueryHandler(start_add_stock, pattern=r"^adm:stock_add:\d+$"),
            CallbackQueryHandler(start_edit_price, pattern=r"^adm:prod_price:\d+$"),
            CallbackQueryHandler(start_edit_prod_name, pattern=r"^adm:prod_name:\d+$"),
            CallbackQueryHandler(start_edit_prod_desc, pattern=r"^adm:prod_desc:\d+$"),
            CallbackQueryHandler(start_edit_setting, pattern=r"^adm:set:[a-z_]+$"),
            CallbackQueryHandler(start_user_lookup, pattern=r"^adm:users$"),
            CallbackQueryHandler(start_user_balance, pattern=r"^adm:user_bal:\d+$"),
        ],
        states={
            ADM_ADD_CAT: [MessageHandler(TEXT_INPUT_FILTER, finish_add_category)],
            ADM_PROD_PICK_CAT: [
                CallbackQueryHandler(pick_product_category, pattern=r"^adm:prod_cat:\d+$")
            ],
            ADM_PROD_NAME: [MessageHandler(TEXT_INPUT_FILTER, receive_product_name)],
            ADM_PROD_PRICE: [MessageHandler(TEXT_INPUT_FILTER, receive_product_price)],
            ADM_PROD_DESC: [
                MessageHandler(TEXT_INPUT_FILTER, receive_product_desc),
                CallbackQueryHandler(skip_product_desc, pattern=r"^adm:prod_skip_desc$"),
            ],
            ADM_ADD_STOCK: [
                MessageHandler(
                    (TEXT_INPUT_FILTER | filters.Document.ALL) & ~filters.COMMAND,
                    finish_add_stock,
                )
            ],
            ADM_EDIT_PRICE: [MessageHandler(TEXT_INPUT_FILTER, finish_edit_price)],
            ADM_EDIT_PROD_NAME: [MessageHandler(TEXT_INPUT_FILTER, finish_edit_prod_name)],
            ADM_EDIT_PROD_DESC: [MessageHandler(TEXT_INPUT_FILTER, finish_edit_prod_desc)],
            ADM_EDIT_SETTING: [MessageHandler(TEXT_INPUT_FILTER, finish_edit_setting)],
            ADM_USER_LOOKUP: [MessageHandler(TEXT_INPUT_FILTER, finish_user_lookup)],
            ADM_USER_BALANCE: [MessageHandler(TEXT_INPUT_FILTER, finish_user_balance)],
        },
        fallbacks=[
            CallbackQueryHandler(
                cancel_and_route_admin_cb,
                pattern=r"^adm:(home|pay|channel|cats|prods|topups|prod_view:\d+)$",
            ),
            CallbackQueryHandler(exit_to_menu, pattern=r"^nav:"),
            CommandHandler("cancel", cancel_admin_conv),
            CommandHandler("start", exit_to_menu),
            CommandHandler("admin", exit_to_menu),
            MessageHandler(MENU_BTN_FILTER, exit_to_menu),
        ],
        per_message=False,
        allow_reentry=True,
    )
    return [
        admin_conv,
        CommandHandler("admin", show_admin_home),
        MessageHandler(filters.Regex(f"^{BTN_ADMIN}$"), show_admin_home),
        CallbackQueryHandler(handle_admin_callback, pattern=r"^adm:"),
    ]

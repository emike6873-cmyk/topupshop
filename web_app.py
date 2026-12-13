"""Flask Web Marketplace, User Dashboard, Developer Portal & Admin Panel for TOPUPSHOP."""

from __future__ import annotations

import csv
import hmac
import io
import json
import secrets
from datetime import timedelta
from functools import wraps
from pathlib import Path
from typing import Callable

from flask import (
    Flask,
    Response,
    abort,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.utils import secure_filename

from api_bp import api_bp
from catalog_art import ensure_product_artwork
from config import Config, load_config
from database import Database, PurchaseError, TopupError
from database_marketplace import parse_packages
from security import (
    SlidingWindowRateLimiter,
    apply_security_headers,
    is_valid_image_bytes,
    sanitize_hex_color,
)
from services import (
    assistant_reply,
    convert_cents,
    dispatch_webhook_event,
    get_currency_rates,
    get_payment_catalog,
    initiate_chapa_checkout,
    tr,
    verify_chapa_transaction,
)
from utils import (
    cents_to_str,
    decimal_to_cents,
    etb_to_cents,
    normalize_channel_url,
    parse_positive_amount,
)

ALLOWED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


def create_web_app(config: Config | None = None, seed_catalog: bool = True) -> Flask:
    cfg = config or load_config()
    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.secret_key = cfg.web_secret_key
    app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = cfg.https_only
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=7)

    if cfg.trust_proxy:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    ensure_product_artwork(Path(app.static_folder))

    db = Database(cfg.db_path)
    db.seed_defaults(cfg)
    if seed_catalog:
        db.seed_marketplace_catalog()

    receipts_dir = cfg.db_path.parent / "receipts"
    receipts_dir.mkdir(parents=True, exist_ok=True)
    limiter = SlidingWindowRateLimiter()

    app.extensions["db"] = db
    app.extensions["cfg"] = cfg
    app.extensions["receipts_dir"] = receipts_dir
    app.extensions["limiter"] = limiter

    app.register_blueprint(api_bp)

    # --- Helpers & Security Hooks ---

    def _client_ip() -> str:
        return (request.remote_addr or "unknown")[:64]

    def _get_csrf() -> str:
        token = session.get("_csrf_token")
        if not token:
            token = secrets.token_hex(24)
            session["_csrf_token"] = token
        return token

    def _verify_csrf() -> None:
        if request.path.startswith("/api/v1/"):
            return
        if request.method == "POST":
            expected = session.get("_csrf_token", "")
            sent = request.form.get("csrf_token", "") or request.headers.get("X-CSRF-Token", "")
            if not expected or not sent or not hmac.compare_digest(expected, sent):
                abort(403, "Invalid or expired form token. Please refresh and try again.")

    def _store_settings() -> dict[str, str]:
        return {
            "store_name": db.get_setting("store_name", "TOPUPSHOP"),
            "store_emoji": db.get_setting("store_emoji", "⚡"),
            "hero_title": db.get_setting("hero_title", "Instant Game Top-Ups & Digital Goods"),
            "hero_subtitle": db.get_setting(
                "hero_subtitle",
                "Ethiopia & Global digital marketplace — Telebirr, CBE Birr, Bank & International payments with fast delivery.",
            ),
            "announcement": db.get_setting("announcement", ""),
            "accent_color": sanitize_hex_color(db.get_setting("accent_color", "#ff2e54"), "#ff2e54"),
            "footer_text": db.get_setting("footer_text", "TOPUPSHOP Digital Marketplace"),
            "telebirr_enabled": db.get_setting("telebirr_enabled", "1"),
            "cbebirr_enabled": db.get_setting("cbebirr_enabled", "1"),
            "ebirr_enabled": db.get_setting("ebirr_enabled", "1"),
            "bank_enabled": db.get_setting("bank_enabled", "1"),
            "usdt_enabled": db.get_setting("usdt_enabled", "1"),
            "telebirr_info": db.get_setting("telebirr_info", cfg.telebirr_info),
            "cbebirr_info": db.get_setting("cbebirr_info", cfg.cbebirr_info),
            "ebirr_info": db.get_setting("ebirr_info", cfg.ebirr_info),
            "bank_info": db.get_setting("bank_info", cfg.bank_info),
            "usdt_info": db.get_setting("usdt_info", cfg.usdt_info),
            "min_topup_usd": db.get_setting("min_topup_usd", "1.00"),
            "referral_bonus_percent": db.get_setting("referral_bonus_percent", "3"),
            "store_maintenance": db.get_setting("store_maintenance", "0"),
            "support_contact": db.get_setting("support_contact", cfg.support_contact),
            "channel_link": db.get_setting("channel_link", cfg.channel_link),
            "etb_rate": db.get_setting("etb_rate", str(cfg.default_etb_rate)),
            "eur_rate": db.get_setting("eur_rate", "0.92"),
            "gbp_rate": db.get_setting("gbp_rate", "0.79"),
        }

    def _using_default_admin_pwd() -> bool:
        return (
            not db.get_setting("admin_password_hash", "")
            and cfg.admin_password in ("admin123", "change-this-password", "change-this-strong-password")
        )

    @app.before_request
    def _load_current_user() -> None:
        _verify_csrf()
        g.user = None
        g.is_admin = bool(session.get("is_admin", False))
        uid = session.get("user_id")
        if uid is not None:
            user = db.get_user(int(uid))
            if user and not user["is_banned"]:
                g.user = user
                g.is_admin = bool(user["is_admin"]) or g.is_admin
            else:
                session.clear()
                g.is_admin = False

    @app.after_request
    def _attach_security_headers(response: Response) -> Response:
        return apply_security_headers(response, https_only=cfg.https_only)

    @app.context_processor
    def _inject_globals() -> dict[str, object]:
        store = _store_settings()
        rates = get_currency_rates(db)
        lang = session.get("lang") or (g.user["preferred_lang"] if g.user else "en") or "en"
        curr = session.get("currency") or (g.user["preferred_currency"] if g.user else "USD") or "USD"
        if lang not in ("en", "am"):
            lang = "en"
        if curr not in ("USD", "ETB", "EUR", "GBP"):
            curr = "USD"
        channel_url = normalize_channel_url(store["channel_link"])

        cart_count = 0
        unread_notifs = 0
        saved_ids: set[int] = set()
        if g.user:
            cart_count = sum(int(i["quantity"]) for i in db.list_cart(int(g.user["user_id"])))
            unread_notifs = db.unread_notification_count(int(g.user["user_id"]))
            saved_ids = db.get_saved_product_ids(int(g.user["user_id"]))

        return {
            "cfg": cfg,
            "store": store,
            "current_user": g.user,
            "is_admin": g.is_admin,
            "lang": lang,
            "active_currency": curr,
            "rates": rates,
            "etb_rate": rates["ETB"],
            "channel_url": channel_url,
            "support_contact": store["support_contact"],
            "csrf_token": _get_csrf(),
            "cart_count": cart_count,
            "unread_notifs": unread_notifs,
            "saved_ids": saved_ids,
            "default_admin_pwd_warning": _using_default_admin_pwd() if g.is_admin else False,
            "t": lambda key: tr(lang, key),
            "fmt_money": lambda cents: cents_to_str(int(cents), cfg.currency_symbol),
            "fmt_curr": lambda cents: convert_cents(int(cents), curr, rates)[0],
            "fmt_etb": lambda cents: f"{(int(cents) / 100.0) * rates['ETB']:,.0f} ETB",
            "product_price": lambda p: db.resolve_unit_price_cents(p)[0],
            "parse_packages": parse_packages,
        }

    def login_required(fn: Callable) -> Callable:
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if g.user is None:
                flash("Please sign in to continue.", "warning")
                return redirect(url_for("login", next=request.path))
            return fn(*args, **kwargs)

        return wrapper

    def admin_required(fn: Callable) -> Callable:
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not g.is_admin:
                flash("Admin sign-in required.", "warning")
                return redirect(url_for("admin_login"))
            return fn(*args, **kwargs)

        return wrapper

    # --- Health, SEO, Language & Currency ---

    @app.get("/health")
    def health():
        return jsonify({"status": "ok", "service": "topupshop"})

    @app.get("/robots.txt")
    def robots_txt():
        base = request.url_root.rstrip("/")
        body = (
            "User-agent: *\nAllow: /\nDisallow: /admin\nDisallow: /receipts\n"
            f"Sitemap: {base}/sitemap.xml\n"
        )
        return Response(body, mimetype="text/plain")

    @app.get("/sitemap.xml")
    def sitemap_xml():
        base = request.url_root.rstrip("/")
        urls = [f"{base}/", f"{base}/shop", f"{base}/developers", f"{base}/support", f"{base}/login", f"{base}/register"]
        for p in db.list_products(active_only=True):
            urls.append(f"{base}/product/{p['id']}")
        xml_items = "".join(f"<url><loc>{u}</loc></url>" for u in urls)
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f"{xml_items}</urlset>"
        )
        return Response(xml, mimetype="application/xml")

    @app.post("/prefs")
    def update_preferences():
        lang = request.form.get("lang", "").strip()
        curr = request.form.get("currency", "").strip().upper()
        if lang in ("en", "am"):
            session["lang"] = lang
            if g.user:
                with db._connect() as conn:
                    conn.execute("UPDATE users SET preferred_lang = ? WHERE user_id = ?", (lang, int(g.user["user_id"])))
        if curr in ("USD", "ETB", "EUR", "GBP"):
            session["currency"] = curr
            if g.user:
                with db._connect() as conn:
                    conn.execute("UPDATE users SET preferred_currency = ? WHERE user_id = ?", (curr, int(g.user["user_id"])))
        next_url = request.form.get("next") or url_for("index")
        return redirect(next_url if next_url.startswith("/") else url_for("index"))

    # --- Storefront & Marketplace ---

    @app.get("/")
    def index():
        categories = db.list_categories(active_only=True)
        all_products = db.list_products(active_only=True)
        featured = [p for p in all_products if "featured" in str(p["badges"])][:4] or all_products[:4]
        popular = [p for p in all_products if "popular" in str(p["badges"])][:4]
        trending = [p for p in all_products if "trending" in str(p["badges"])][:4]
        offers = [p for p in all_products if int(p["discount_percent"] or 0) > 0 or "offer" in str(p["badges"])][:4]
        new_arrivals = [p for p in all_products if "new" in str(p["badges"])][:4]

        recently_viewed = []
        if g.user:
            recently_viewed = db.list_recently_viewed(int(g.user["user_id"]), limit=4)
        else:
            rv_ids = session.get("recently_viewed", [])
            by_id = {int(p["id"]): p for p in all_products}
            recently_viewed = [by_id[i] for i in rv_ids if i in by_id][:4]

        return render_template(
            "index.html",
            categories=categories,
            featured=featured,
            popular=popular,
            trending=trending,
            offers=offers,
            new_arrivals=new_arrivals,
            recently_viewed=recently_viewed,
            all_products=all_products,
        )

    @app.get("/shop")
    def shop():
        cat_id = request.args.get("cat", type=int)
        query_text = request.args.get("q", "").strip()
        tag = request.args.get("tag", "").strip().lower()
        categories = db.list_categories(active_only=True)
        products = db.list_products(category_id=cat_id, active_only=True, search=query_text)
        if tag:
            if tag == "offer":
                products = [p for p in products if int(p["discount_percent"] or 0) > 0 or "offer" in str(p["badges"])]
            else:
                products = [p for p in products if tag in str(p["badges"])]
        return render_template(
            "shop.html",
            categories=categories,
            products=products,
            active_cat=cat_id,
            search_query=query_text,
            active_tag=tag,
        )

    @app.get("/product/<int:product_id>")
    def product_detail(product_id: int):
        product = db.get_product(product_id)
        if not product or not product["is_active"]:
            abort(404)

        if g.user:
            db.record_recently_viewed(int(g.user["user_id"]), product_id)
        else:
            rv = [i for i in session.get("recently_viewed", []) if i != product_id]
            rv.insert(0, product_id)
            session["recently_viewed"] = rv[:6]

        packages = parse_packages(product["packages_json"])
        eff_cents, _ = db.resolve_unit_price_cents(product)
        related = [
            p
            for p in db.list_products(active_only=True)
            if int(p["id"]) != product_id
        ][:4]
        return render_template(
            "product_detail.html",
            product=product,
            packages=packages,
            eff_cents=eff_cents,
            related=related,
        )

    @app.post("/product/<int:product_id>/save")
    @login_required
    def toggle_save(product_id: int):
        saved = db.toggle_saved_product(int(g.user["user_id"]), product_id)
        flash("Added to Saved Products." if saved else "Removed from Saved Products.", "info")
        next_url = request.form.get("next") or url_for("product_detail", product_id=product_id)
        return redirect(next_url if next_url.startswith("/") else url_for("index"))

    @app.post("/buy/<int:product_id>")
    @login_required
    def buy_product(product_id: int):
        if db.get_setting("store_maintenance", "0") == "1" and not g.is_admin:
            flash("Store is temporarily in maintenance mode.", "warning")
            return redirect(url_for("product_detail", product_id=product_id))

        qty = request.form.get("quantity", type=int, default=1)
        delivery_input = request.form.get("delivery_input", "").strip()
        package_name = request.form.get("package_name", "").strip()
        coupon_code = request.form.get("coupon_code", "").strip()
        try:
            result = db.purchase_product(
                int(g.user["user_id"]),
                product_id,
                qty,
                delivery_input=delivery_input,
                package_name=package_name,
                coupon_code=coupon_code,
            )
        except PurchaseError as exc:
            flash(str(exc), "danger")
            if "Insufficient balance" in str(exc):
                return redirect(url_for("topup"))
            return redirect(url_for("product_detail", product_id=product_id))

        dispatch_webhook_event(
            db,
            int(g.user["user_id"]),
            "order.created",
            {"order_id": result.order_id, "product": result.product_name, "status": result.status},
        )
        flash(
            f"Order #{result.order_id} {'completed' if result.status == 'completed' else 'submitted'}!",
            "success",
        )
        return redirect(url_for("order_detail", order_id=result.order_id))

    # --- Shopping Cart ---

    @app.get("/cart")
    @login_required
    def cart():
        items = db.list_cart(int(g.user["user_id"]))
        subtotal_cents = sum(int(i["line_total_cents"]) for i in items)
        return render_template("cart.html", items=items, subtotal_cents=subtotal_cents)

    @app.post("/cart/add/<int:product_id>")
    @login_required
    def cart_add(product_id: int):
        prod = db.get_product(product_id)
        if not prod or not prod["is_active"]:
            abort(404)
        qty = request.form.get("quantity", type=int, default=1)
        package_name = request.form.get("package_name", "").strip()
        delivery_input = request.form.get("delivery_input", "").strip()
        if prod["product_type"] == "service" and not delivery_input:
            flash(f"Please enter your {prod['input_label'] or 'Player ID'}.", "warning")
            return redirect(url_for("product_detail", product_id=product_id))
        db.add_to_cart(int(g.user["user_id"]), product_id, package_name, qty, delivery_input)
        flash(f"Added {prod['name']} to your cart.", "success")
        return redirect(url_for("cart"))

    @app.post("/cart/remove/<int:item_id>")
    @login_required
    def cart_remove(item_id: int):
        db.remove_cart_item(int(g.user["user_id"]), item_id)
        flash("Item removed from cart.", "info")
        return redirect(url_for("cart"))

    @app.post("/cart/clear")
    @login_required
    def cart_clear():
        db.clear_cart(int(g.user["user_id"]))
        flash("Cart cleared.", "info")
        return redirect(url_for("cart"))

    @app.post("/cart/checkout")
    @login_required
    def cart_checkout():
        if db.get_setting("store_maintenance", "0") == "1" and not g.is_admin:
            flash("Store is temporarily in maintenance mode.", "warning")
            return redirect(url_for("cart"))
        coupon_code = request.form.get("coupon_code", "").strip()
        use_points = request.form.get("use_points") == "1"
        try:
            results = db.checkout_cart(
                int(g.user["user_id"]), coupon_code=coupon_code, use_loyalty_points=use_points
            )
        except PurchaseError as exc:
            flash(str(exc), "danger")
            if "Insufficient" in str(exc):
                return redirect(url_for("topup"))
            return redirect(url_for("cart"))

        flash(f"Checkout complete! Created {len(results)} order(s).", "success")
        return redirect(url_for("order_detail", order_id=results[0].order_id))

    # --- Auth & User Dashboard ---

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if g.user is not None:
            return redirect(url_for("index"))
        ref_prefill = request.args.get("ref", "").strip().upper()
        if request.method == "POST":
            ip = _client_ip()
            if not limiter.allow("register", ip, max_requests=8, window_seconds=300):
                flash("Too many registration attempts. Please wait a few minutes.", "danger")
                return render_template("auth.html", mode="register", ref_code=ref_prefill), 429

            username = request.form.get("username", "").strip()
            full_name = request.form.get("full_name", "").strip()
            email = request.form.get("email", "").strip()
            ref_used = request.form.get("referral_code", "").strip().upper()
            password = request.form.get("password", "")
            confirm = request.form.get("confirm_password", "")
            if password != confirm:
                flash("Passwords do not match.", "danger")
                return render_template("auth.html", mode="register", ref_code=ref_used)
            if username.lower() == cfg.admin_username.lower():
                flash("That username is reserved.", "danger")
                return render_template("auth.html", mode="register", ref_code=ref_used)
            try:
                user = db.register_web_user(
                    username, full_name, password, email=email, referral_code_used=ref_used
                )
            except ValueError as exc:
                flash(str(exc), "danger")
                return render_template("auth.html", mode="register", ref_code=ref_used)

            session.permanent = True
            session["user_id"] = int(user["user_id"])
            session["is_admin"] = bool(user["is_admin"])
            db.log_audit(username, "user_register", f"user_id={user['user_id']}", ip)
            flash(f"Welcome to TOPUPSHOP, {user['full_name']}!", "success")
            return redirect(url_for("index"))
        return render_template("auth.html", mode="register", ref_code=ref_prefill)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if g.user is not None:
            return redirect(url_for("index"))
        if request.method == "POST":
            ip = _client_ip()
            if not limiter.allow("login", ip, max_requests=10, window_seconds=300):
                flash("Too many failed login attempts. Try again in 5 minutes.", "danger")
                return render_template("auth.html", mode="login"), 429

            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            user = db.authenticate_web_user(username, password)
            if user is None:
                db.log_audit(username or "unknown", "login_failed", "bad credentials", ip)
                flash("Invalid username or password.", "danger")
                return render_template("auth.html", mode="login")
            if user["is_banned"]:
                flash("Your account has been suspended.", "danger")
                return render_template("auth.html", mode="login")

            session.permanent = True
            session["user_id"] = int(user["user_id"])
            session["is_admin"] = bool(user["is_admin"])
            flash(f"Signed in as {user['full_name']}.", "success")
            next_url = request.args.get("next")
            if next_url and next_url.startswith("/"):
                return redirect(next_url)
            return redirect(url_for("index"))
        return render_template("auth.html", mode="login")

    @app.post("/logout")
    def logout():
        session.clear()
        flash("You have been signed out.", "info")
        return redirect(url_for("index"))

    @app.route("/account", methods=["GET", "POST"])
    @login_required
    def account():
        uid = int(g.user["user_id"])
        if request.method == "POST":
            cur_pw = request.form.get("current_password", "")
            new_pw = request.form.get("new_password", "")
            confirm = request.form.get("confirm_password", "")
            if not db.authenticate_web_user(str(g.user["username"]), cur_pw):
                flash("Current password is incorrect.", "danger")
                return redirect(url_for("account"))
            if new_pw != confirm:
                flash("New passwords do not match.", "danger")
                return redirect(url_for("account"))
            try:
                db.update_user_password(uid, new_pw)
            except ValueError as exc:
                flash(str(exc), "danger")
                return redirect(url_for("account"))
            db.log_audit(str(g.user["username"]), "user_password_changed", "", _client_ip())
            flash("Your password has been updated.", "success")
            return redirect(url_for("account"))

        return render_template(
            "account.html",
            stats=db.get_user_stats(uid),
            transactions=db.list_wallet_transactions(uid, limit=30),
            orders=db.list_user_orders(uid, limit=15),
            saved_products=db.list_saved_products(uid),
            notifications=db.list_notifications(uid, limit=20),
            tickets=db.list_tickets(user_id=uid, limit=15),
            referral=db.get_referral_summary(uid),
        )

    @app.post("/account/redeem-points")
    @login_required
    def redeem_points():
        pts = request.form.get("points", type=int, default=100)
        try:
            new_bal = db.redeem_loyalty_points(int(g.user["user_id"]), pts)
            flash(
                f"Redeemed {pts} loyalty points! New balance: {cents_to_str(new_bal, cfg.currency_symbol)}.",
                "success",
            )
        except ValueError as exc:
            flash(str(exc), "danger")
        return redirect(url_for("account"))

    @app.post("/account/notifications/read")
    @login_required
    def mark_notifs_read():
        db.mark_notifications_read(int(g.user["user_id"]))
        flash("All notifications marked as read.", "info")
        return redirect(url_for("account"))

    # --- Wallet & Payments ---

    @app.route("/topup", methods=["GET", "POST"])
    @login_required
    def topup():
        store = _store_settings()
        methods = [m for m in get_payment_catalog(db, cfg) if m["enabled"]]
        enabled_ids = {m["id"]: m for m in methods}

        if request.method == "POST":
            ip = _client_ip()
            if not limiter.allow("topup", ip, max_requests=12, window_seconds=600):
                flash("Too many top-up submissions. Please wait a few minutes.", "danger")
                return redirect(url_for("topup"))

            method = request.form.get("method", "").strip().lower()
            raw_amount = request.form.get("amount", "")
            reference_id = request.form.get("reference_id", "").strip()

            if method not in enabled_ids:
                flash("Selected payment method is currently unavailable.", "danger")
                return redirect(url_for("topup"))

            amount = parse_positive_amount(raw_amount)
            if amount is None:
                flash("Please enter a valid positive amount.", "danger")
                return redirect(url_for("topup"))

            pay_curr = str(enabled_ids[method]["currency"])
            credit_cents = (
                etb_to_cents(amount, db.get_etb_rate())
                if pay_curr == "ETB"
                else decimal_to_cents(amount)
            )
            min_dec = parse_positive_amount(store.get("min_topup_usd", "1.00"))
            min_cents = decimal_to_cents(min_dec) if min_dec else 100
            if credit_cents < min_cents:
                flash(
                    f"Minimum top-up is {cents_to_str(min_cents, cfg.currency_symbol)}.",
                    "danger",
                )
                return redirect(url_for("topup"))

            # Real Chapa Gateway Integration (only when CHAPA_SECRET_KEY is configured)
            if method == "chapa":
                tx_ref = f"TS-CHAPA-{secrets.token_hex(6).upper()}"
                try:
                    checkout_url = initiate_chapa_checkout(
                        cfg,
                        tx_ref=tx_ref,
                        amount_etb=float(amount),
                        email=str(g.user["email"] or ""),
                        full_name=str(g.user["full_name"]),
                        callback_url=url_for("chapa_verify", tx_ref=tx_ref, _external=True),
                        return_url=url_for("chapa_verify", tx_ref=tx_ref, _external=True),
                    )
                    db.create_topup(
                        user_id=int(g.user["user_id"]),
                        method="chapa",
                        paid_amount=f"{float(amount):.2f}",
                        paid_currency="ETB",
                        credit_cents=credit_cents,
                        reference_id=tx_ref,
                    )
                    return redirect(checkout_url)
                except Exception as exc:
                    flash(f"Chapa gateway error: {exc}", "danger")
                    return redirect(url_for("topup"))

            if len(reference_id) < 3:
                flash("Please enter a valid Transaction / Reference ID.", "danger")
                return redirect(url_for("topup"))

            screenshot_name: str | None = None
            file = request.files.get("screenshot")
            if file and file.filename:
                ext = Path(secure_filename(file.filename)).suffix.lower()
                header = file.stream.read(32)
                file.stream.seek(0)
                if ext not in ALLOWED_IMAGE_EXTS or not is_valid_image_bytes(header):
                    flash("Receipt must be a valid image file (PNG, JPG, WEBP, GIF).", "danger")
                    return redirect(url_for("topup"))
                screenshot_name = f"receipt_{secrets.token_hex(12)}{ext}"
                file.save(receipts_dir / screenshot_name)

            paid_str = (
                f"{amount.normalize():f}"
                if amount != amount.to_integral()
                else str(int(amount))
            )
            topup_id = db.create_topup(
                user_id=int(g.user["user_id"]),
                method=method,
                paid_amount=paid_str,
                paid_currency=pay_curr,
                credit_cents=credit_cents,
                reference_id=reference_id,
                screenshot_file_id=screenshot_name,
            )
            flash(
                f"Top-up request #{topup_id} submitted for verification. Your wallet will be credited once verified.",
                "success",
            )
            return redirect(url_for("topup"))

        history = db.list_user_topups(int(g.user["user_id"]), limit=20)
        return render_template("topup.html", history=history, payment_methods=methods)

    @app.get("/topup/chapa-verify/<tx_ref>")
    @login_required
    def chapa_verify(tx_ref: str):
        verified = verify_chapa_transaction(cfg, tx_ref)
        if not verified:
            flash("Payment not verified yet by Chapa gateway.", "warning")
            return redirect(url_for("topup"))
        with db._connect() as conn:
            row = conn.execute(
                "SELECT id FROM topups WHERE reference_id = ? AND user_id = ? AND status = 'pending'",
                (tx_ref, int(g.user["user_id"])),
            ).fetchone()
        if row:
            db.approve_topup(int(row["id"]), 0)
            flash("Chapa payment verified and credited to your wallet!", "success")
        return redirect(url_for("topup"))

    # --- Orders, Receipts & Refund Requests ---

    @app.get("/orders")
    @login_required
    def orders():
        user_orders = db.list_user_orders(int(g.user["user_id"]), limit=40)
        stats = db.get_user_stats(int(g.user["user_id"]))
        return render_template("orders.html", orders=user_orders, stats=stats)

    @app.get("/orders/<int:order_id>")
    @login_required
    def order_detail(order_id: int):
        uid = None if g.is_admin else int(g.user["user_id"])
        details = db.get_order_details(order_id, user_id=uid)
        if not details:
            abort(404)
        order, credentials = details
        return render_template("order_detail.html", order=order, credentials=credentials)

    @app.get("/orders/<int:order_id>/receipt")
    @login_required
    def download_receipt(order_id: int):
        uid = None if g.is_admin else int(g.user["user_id"])
        details = db.get_order_details(order_id, user_id=uid)
        if not details:
            abort(404)
        order, credentials = details
        html_receipt = render_template("receipt.html", order=order, credentials=credentials)
        return Response(
            html_receipt,
            mimetype="text/html",
            headers={"Content-Disposition": f'attachment; filename="topupshop-order-{order_id}.html"'},
        )

    @app.post("/orders/<int:order_id>/refund")
    @login_required
    def request_refund(order_id: int):
        reason = request.form.get("reason", "").strip()
        try:
            rid = db.create_refund_request(order_id, int(g.user["user_id"]), reason)
            flash(f"Refund request #{rid} submitted for Order #{order_id}.", "info")
        except ValueError as exc:
            flash(str(exc), "danger")
        return redirect(url_for("order_detail", order_id=order_id))

    @app.get("/receipts/<path:filename>")
    @login_required
    def view_receipt(filename: str):
        safe_name = Path(filename).name
        if not g.is_admin:
            user_topups = db.list_user_topups(int(g.user["user_id"]), limit=50)
            allowed = {t["screenshot_file_id"] for t in user_topups if t["screenshot_file_id"]}
            if safe_name not in allowed:
                abort(403)
        return send_from_directory(receipts_dir, safe_name)

    # --- Support & AI Assistant ---

    @app.route("/support", methods=["GET", "POST"])
    def support():
        if request.method == "POST":
            if g.user is None:
                flash("Please sign in to submit a support ticket.", "warning")
                return redirect(url_for("login", next="/support"))
            subject = request.form.get("subject", "").strip()
            message = request.form.get("message", "").strip()
            order_id = request.form.get("order_id", type=int)
            try:
                tid = db.create_ticket(
                    int(g.user["user_id"]),
                    subject,
                    message,
                    str(g.user["username"] or g.user["full_name"]),
                    order_id=order_id,
                )
                flash(f"Support ticket #{tid} opened.", "success")
                return redirect(url_for("support_ticket", ticket_id=tid))
            except ValueError as exc:
                flash(str(exc), "danger")

        tickets = db.list_tickets(user_id=int(g.user["user_id"])) if g.user else []
        return render_template("support.html", tickets=tickets)

    @app.route("/support/ticket/<int:ticket_id>", methods=["GET", "POST"])
    @login_required
    def support_ticket(ticket_id: int):
        uid = None if g.is_admin else int(g.user["user_id"])
        data = db.get_ticket_with_messages(ticket_id, user_id=uid)
        if not data:
            abort(404)
        ticket, messages = data
        if request.method == "POST":
            msg = request.form.get("message", "").strip()
            try:
                db.add_ticket_message(
                    ticket_id,
                    "user",
                    str(g.user["username"] or g.user["full_name"]),
                    msg,
                )
                flash("Reply sent.", "success")
            except ValueError as exc:
                flash(str(exc), "danger")
            return redirect(url_for("support_ticket", ticket_id=ticket_id))
        return render_template("ticket_detail.html", ticket=ticket, messages=messages)

    @app.post("/assistant/ask")
    def ask_assistant():
        payload = request.get_json(silent=True) or {}
        message = str(payload.get("message", "") or request.form.get("message", ""))
        uid = int(g.user["user_id"]) if g.user else None
        reply = assistant_reply(db, cfg, message, user_id=uid)
        return jsonify({"reply": reply})

    # --- Developer Portal ---

    @app.get("/developers")
    def developers():
        uid = int(g.user["user_id"]) if g.user else None
        keys = db.list_api_keys(uid) if uid else []
        logs = db.list_api_logs(uid, limit=25) if uid else []
        usage = db.get_api_usage_stats(uid) if uid else {"total_requests": 0, "success_requests": 0, "avg_latency_ms": 0}
        webhook = db.get_webhook(uid) if uid else None
        new_key = session.pop("newly_created_api_key", None)
        return render_template(
            "developers.html",
            keys=keys,
            logs=logs,
            usage=usage,
            webhook=webhook,
            new_key=new_key,
        )

    @app.post("/developers/keys/create")
    @login_required
    def dev_create_key():
        name = request.form.get("name", "").strip()
        env = request.form.get("environment", "live").strip()
        _, raw_key = db.create_api_key(int(g.user["user_id"]), name, environment=env)
        session["newly_created_api_key"] = raw_key
        flash("API key generated! Copy it now — it will not be shown in full again.", "success")
        return redirect(url_for("developers"))

    @app.post("/developers/keys/<int:key_id>/revoke")
    @login_required
    def dev_revoke_key(key_id: int):
        db.revoke_api_key(key_id, user_id=int(g.user["user_id"]))
        flash("API key revoked.", "info")
        return redirect(url_for("developers"))

    @app.post("/developers/webhook")
    @login_required
    def dev_save_webhook():
        url = request.form.get("webhook_url", "").strip()
        try:
            secret = db.upsert_webhook(int(g.user["user_id"]), url)
            flash(f"Webhook saved! Signing secret: {secret}", "success")
        except ValueError as exc:
            flash(str(exc), "danger")
        return redirect(url_for("developers"))

    # --- Powerful Admin Dashboard ---

    @app.route("/admin/login", methods=["GET", "POST"])
    def admin_login():
        if g.is_admin:
            return redirect(url_for("admin_dashboard"))
        if request.method == "POST":
            ip = _client_ip()
            if not limiter.allow("admin_login", ip, max_requests=6, window_seconds=300):
                db.log_audit("admin", "admin_lockout", "rate limit exceeded", ip)
                flash("Too many failed admin attempts. Locked for 5 minutes.", "danger")
                return render_template("admin_login.html"), 429

            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")

            if db.verify_admin_credentials(username, password, cfg.admin_username, cfg.admin_password):
                user = db.authenticate_web_user(username, password)
                if user is None:
                    try:
                        user = db.register_web_user(
                            username, "Store Admin", password if len(password) >= 6 else "admin123", is_admin=True
                        )
                    except ValueError:
                        user = None
                if user is not None:
                    session["user_id"] = int(user["user_id"])
                session.permanent = True
                session["is_admin"] = True
                db.log_audit(username, "admin_login", "success", ip)
                flash("Signed in to Admin Dashboard.", "success")
                return redirect(url_for("admin_dashboard"))

            user = db.authenticate_web_user(username, password)
            if user and user["is_admin"]:
                session.permanent = True
                session["user_id"] = int(user["user_id"])
                session["is_admin"] = True
                db.log_audit(username, "admin_login", "success", ip)
                flash("Signed in to Admin Dashboard.", "success")
                return redirect(url_for("admin_dashboard"))

            db.log_audit(username or "unknown", "admin_login_failed", "invalid credentials", ip)
            flash("Invalid admin credentials.", "danger")
        return render_template("admin_login.html")

    @app.get("/admin")
    @admin_required
    def admin_dashboard():
        tab = request.args.get("tab", "topups")
        return render_template(
            "admin.html",
            tab=tab,
            stats=db.get_dashboard_stats(),
            analytics=db.get_analytics_summary(),
            topups=db.list_all_topups(limit=50),
            orders_list=db.list_orders(limit=60),
            refunds=db.list_refund_requests(limit=50),
            categories=db.list_categories(active_only=False),
            products=db.list_products(active_only=False),
            coupons=db.list_coupons(),
            tickets=db.list_tickets(user_id=None, limit=50),
            api_keys=db.list_api_keys(None),
            api_logs=db.list_api_logs(None, limit=40),
            api_usage=db.get_api_usage_stats(None),
            users=db.list_users(limit=100),
            audit_logs=db.list_audit_logs(limit=60),
        )

    @app.post("/admin/topups/<int:topup_id>/<action>")
    @admin_required
    def admin_topup_action(topup_id: int, action: str):
        admin_id = int(g.user["user_id"]) if g.user else 0
        actor = str(g.user["username"]) if g.user else cfg.admin_username
        try:
            if action == "approve":
                _, new_bal = db.approve_topup(topup_id, admin_id)
                db.log_audit(actor, "topup_approved", f"topup_id={topup_id}", _client_ip())
                flash(
                    f"Top-up #{topup_id} approved. User balance is now {cents_to_str(new_bal, cfg.currency_symbol)}.",
                    "success",
                )
            elif action == "reject":
                db.reject_topup(topup_id, admin_id)
                db.log_audit(actor, "topup_rejected", f"topup_id={topup_id}", _client_ip())
                flash(f"Top-up #{topup_id} rejected.", "info")
            else:
                abort(400)
        except TopupError as exc:
            flash(str(exc), "warning")
        return redirect(url_for("admin_dashboard", tab="topups"))

    @app.post("/admin/orders/<int:order_id>/<action>")
    @admin_required
    def admin_order_action(order_id: int, action: str):
        note = request.form.get("admin_note", "").strip()
        actor = str(g.user["username"]) if g.user else cfg.admin_username
        try:
            order = db.update_service_order(order_id, action, admin_note=note)
            db.log_audit(actor, f"order_{action}", f"order_id={order_id}", _client_ip())
            dispatch_webhook_event(
                db,
                int(order["user_id"]),
                f"order.{order['status']}",
                {"order_id": order_id, "status": order["status"], "admin_note": note},
            )
            flash(
                f"Order #{order_id} marked as {'completed' if action == 'complete' else 'refunded'}.",
                "success" if action == "complete" else "info",
            )
        except PurchaseError as exc:
            flash(str(exc), "warning")
        return redirect(url_for("admin_dashboard", tab="orders"))

    @app.post("/admin/refunds/<int:refund_id>/<action>")
    @admin_required
    def admin_refund_action(refund_id: int, action: str):
        note = request.form.get("admin_note", "").strip()
        actor = str(g.user["username"]) if g.user else cfg.admin_username
        try:
            db.review_refund_request(refund_id, approve=(action == "approve"), admin_note=note)
            db.log_audit(actor, f"refund_{action}", f"refund_id={refund_id}", _client_ip())
            flash(f"Refund request #{refund_id} {action}d.", "success" if action == "approve" else "info")
        except ValueError as exc:
            flash(str(exc), "warning")
        return redirect(url_for("admin_dashboard", tab="refunds"))

    @app.get("/admin/reports/orders.csv")
    @admin_required
    def admin_export_orders_csv():
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["Order ID", "User", "Product", "Qty", "Total ($)", "Status", "Tracking", "Created UTC"])
        for o in db.list_orders(limit=500):
            writer.writerow(
                [
                    o["id"],
                    o["username"] or o["full_name"],
                    o["product_name"],
                    o["quantity"],
                    f"{int(o['total_cents']) / 100:.2f}",
                    o["status"],
                    o["tracking_code"],
                    o["created_at"],
                ]
            )
        return Response(
            output.getvalue(),
            mimetype="text/csv",
            headers={"Content-Disposition": 'attachment; filename="topupshop-orders.csv"'},
        )

    @app.post("/admin/categories/create")
    @admin_required
    def admin_create_category():
        name = request.form.get("name", "").strip()
        desc = request.form.get("description", "").strip()
        if not name:
            flash("Category name is required.", "danger")
        else:
            try:
                db.create_category(name, desc)
                flash(f"Category '{name}' created.", "success")
            except Exception:
                flash("A category with that name already exists.", "danger")
        return redirect(url_for("admin_dashboard", tab="catalog"))

    @app.post("/admin/categories/<int:cat_id>/toggle")
    @admin_required
    def admin_toggle_category(cat_id: int):
        db.toggle_category(cat_id)
        flash("Category visibility updated.", "success")
        return redirect(url_for("admin_dashboard", tab="catalog"))

    @app.post("/admin/products/create")
    @admin_required
    def admin_create_product():
        cat_id = request.form.get("category_id", type=int)
        name = request.form.get("name", "").strip()
        desc = request.form.get("description", "").strip()
        ptype = request.form.get("product_type", "account").strip()
        input_label = request.form.get("input_label", "Player ID / Account Info").strip()
        region = request.form.get("region", "Global").strip()
        delivery_method = request.form.get("delivery_method", "Fast Digital Delivery").strip()
        badges = request.form.get("badges", "").strip()
        discount_pct = request.form.get("discount_percent", type=int, default=0)
        image_url = request.form.get("image_url", "/static/img/products/default.svg").strip()
        price_dec = parse_positive_amount(request.form.get("price", ""))
        if not cat_id or not name or price_dec is None:
            flash("Category, product name, and a positive price are required.", "danger")
            return redirect(url_for("admin_dashboard", tab="catalog"))
        pid = db.create_product(
            cat_id,
            name,
            decimal_to_cents(price_dec),
            desc,
            product_type=ptype,
            input_label=input_label,
        )
        db.update_product_meta(
            pid,
            image_url=image_url,
            region=region,
            delivery_method=delivery_method,
            badges=badges,
            discount_percent=discount_pct,
        )
        flash(f"Product '{name}' created!", "success")
        return redirect(url_for("admin_dashboard", tab="catalog"))

    @app.post("/admin/products/<int:prod_id>/edit")
    @admin_required
    def admin_edit_product(prod_id: int):
        name = request.form.get("name", "").strip()
        desc = request.form.get("description", "").strip()
        ptype = request.form.get("product_type", "account").strip()
        input_label = request.form.get("input_label", "Player ID / Account Info").strip()
        discount_pct = request.form.get("discount_percent", type=int, default=0)
        region = request.form.get("region", "Global").strip()
        badges = request.form.get("badges", "").strip()
        price_dec = parse_positive_amount(request.form.get("price", ""))
        if not name or price_dec is None:
            flash("Product name and positive price are required.", "danger")
            return redirect(url_for("admin_dashboard", tab="catalog"))
        db.update_product_name(prod_id, name)
        db.update_product_description(prod_id, desc)
        db.update_product_price(prod_id, decimal_to_cents(price_dec))
        db.update_product_type(prod_id, ptype, input_label)
        db.update_product_meta(
            prod_id,
            region=region,
            badges=badges,
            discount_percent=discount_pct,
        )
        flash(f"Updated '{name}'.", "success")
        return redirect(url_for("admin_dashboard", tab="catalog"))

    @app.post("/admin/products/<int:prod_id>/toggle")
    @admin_required
    def admin_toggle_product(prod_id: int):
        db.toggle_product(prod_id)
        flash("Product status updated.", "success")
        return redirect(url_for("admin_dashboard", tab="catalog"))

    @app.post("/admin/products/<int:prod_id>/delete")
    @admin_required
    def admin_delete_product(prod_id: int):
        hard_deleted = db.delete_product(prod_id)
        flash(
            "Product deleted." if hard_deleted else "Product hidden (has existing orders).",
            "info",
        )
        return redirect(url_for("admin_dashboard", tab="catalog"))

    @app.post("/admin/products/<int:prod_id>/stock")
    @admin_required
    def admin_add_stock(prod_id: int):
        lines: list[str] = []
        raw_text = request.form.get("stock_lines", "")
        if raw_text.strip():
            lines.extend(raw_text.splitlines())
        stock_file = request.files.get("stock_file")
        if stock_file and stock_file.filename:
            lines.extend(stock_file.read().decode("utf-8", errors="replace").splitlines())

        added = db.add_stock_bulk(prod_id, lines)
        flash(f"Added {added} account(s) to stock.", "success" if added > 0 else "warning")
        return redirect(url_for("admin_dashboard", tab="catalog"))

    @app.post("/admin/products/<int:prod_id>/clear-stock")
    @admin_required
    def admin_clear_stock(prod_id: int):
        removed = db.clear_unsold_stock(prod_id)
        flash(f"Cleared {removed} unsold item(s).", "info")
        return redirect(url_for("admin_dashboard", tab="catalog"))

    @app.post("/admin/coupons/create")
    @admin_required
    def admin_create_coupon():
        code = request.form.get("code", "").strip()
        dtype = request.form.get("discount_type", "percent").strip()
        raw_val = parse_positive_amount(request.form.get("discount_value", ""))
        max_uses = request.form.get("max_uses", type=int, default=0)
        if not raw_val:
            flash("Enter a positive coupon discount value.", "danger")
            return redirect(url_for("admin_dashboard", tab="coupons"))
        val = int(raw_val) if dtype == "percent" else decimal_to_cents(raw_val)
        try:
            db.create_coupon(code, dtype, val, max_uses=max_uses)
            flash(f"Coupon '{code.upper()}' created!", "success")
        except Exception as exc:
            flash(f"Could not create coupon: {exc}", "danger")
        return redirect(url_for("admin_dashboard", tab="coupons"))

    @app.post("/admin/coupons/<int:coupon_id>/toggle")
    @admin_required
    def admin_toggle_coupon(coupon_id: int):
        db.toggle_coupon(coupon_id)
        flash("Coupon status updated.", "info")
        return redirect(url_for("admin_dashboard", tab="coupons"))

    @app.post("/admin/tickets/<int:ticket_id>/reply")
    @admin_required
    def admin_reply_ticket(ticket_id: int):
        msg = request.form.get("message", "").strip()
        actor = str(g.user["username"]) if g.user else cfg.admin_username
        try:
            db.add_ticket_message(ticket_id, "admin", f"Support ({actor})", msg)
            flash(f"Replied to Ticket #{ticket_id}.", "success")
        except ValueError as exc:
            flash(str(exc), "danger")
        return redirect(url_for("admin_dashboard", tab="support"))

    @app.post("/admin/tickets/<int:ticket_id>/close")
    @admin_required
    def admin_close_ticket(ticket_id: int):
        db.close_ticket(ticket_id)
        flash(f"Ticket #{ticket_id} closed.", "info")
        return redirect(url_for("admin_dashboard", tab="support"))

    @app.post("/admin/api-keys/<int:key_id>/revoke")
    @admin_required
    def admin_revoke_api_key(key_id: int):
        db.revoke_api_key(key_id, user_id=None)
        flash("API key revoked by admin.", "info")
        return redirect(url_for("admin_dashboard", tab="api"))

    @app.post("/admin/settings")
    @admin_required
    def admin_save_settings():
        text_keys = (
            "store_name",
            "store_emoji",
            "hero_title",
            "hero_subtitle",
            "announcement",
            "footer_text",
            "telebirr_info",
            "cbebirr_info",
            "ebirr_info",
            "bank_info",
            "usdt_info",
            "support_contact",
            "channel_link",
        )
        for key in text_keys:
            if key not in request.form:
                continue
            val = request.form.get(key, "").strip()
            if key == "channel_link" and val and not normalize_channel_url(val):
                flash("Channel link must be @username or https://t.me/...", "danger")
                return redirect(url_for("admin_dashboard", tab="customize"))
            if key == "store_name" and not val:
                val = "TOPUPSHOP"
            db.set_setting(key, val)

        db.set_setting("accent_color", sanitize_hex_color(request.form.get("accent_color"), "#ff2e54"))
        for toggle in (
            "telebirr_enabled",
            "cbebirr_enabled",
            "ebirr_enabled",
            "bank_enabled",
            "usdt_enabled",
            "store_maintenance",
        ):
            db.set_setting(toggle, "1" if request.form.get(toggle) == "1" else "0")

        rate_dec = parse_positive_amount(request.form.get("etb_rate", ""))
        min_dec = parse_positive_amount(request.form.get("min_topup_usd", ""))
        if rate_dec is None or min_dec is None:
            flash("ETB rate and minimum top-up must be positive numbers.", "danger")
            return redirect(url_for("admin_dashboard", tab="customize"))

        db.set_setting("etb_rate", str(float(rate_dec)))
        db.set_setting("min_topup_usd", f"{min_dec:.2f}")

        ref_pct = request.form.get("referral_bonus_percent", type=int)
        if ref_pct is not None:
            db.set_setting("referral_bonus_percent", str(max(0, min(25, ref_pct))))

        actor = str(g.user["username"]) if g.user else cfg.admin_username
        db.log_audit(actor, "settings_updated", "store & payment settings", _client_ip())
        flash("Store appearance, branding, and payment settings saved!", "success")
        return redirect(url_for("admin_dashboard", tab="customize"))

    @app.post("/admin/security/password")
    @admin_required
    def admin_change_password():
        cur_pw = request.form.get("current_password", "")
        new_pw = request.form.get("new_password", "")
        confirm = request.form.get("confirm_password", "")
        ip = _client_ip()
        if not db.verify_admin_credentials(
            cfg.admin_username, cur_pw, cfg.admin_username, cfg.admin_password
        ):
            db.log_audit(cfg.admin_username, "admin_pwd_change_failed", "wrong current password", ip)
            flash("Current admin password is incorrect.", "danger")
            return redirect(url_for("admin_dashboard", tab="security"))
        if new_pw != confirm:
            flash("New passwords do not match.", "danger")
            return redirect(url_for("admin_dashboard", tab="security"))
        try:
            db.set_admin_password(new_pw, cfg.admin_username)
        except ValueError as exc:
            flash(str(exc), "danger")
            return redirect(url_for("admin_dashboard", tab="security"))

        db.log_audit(cfg.admin_username, "admin_pwd_changed", "password rotated", ip)
        flash("Admin password updated! Use your new password next time you sign in.", "success")
        return redirect(url_for("admin_dashboard", tab="security"))

    @app.post("/admin/users/<int:target_id>/balance")
    @admin_required
    def admin_adjust_balance(target_id: int):
        raw = request.form.get("delta", "").strip().replace(",", "")
        try:
            from decimal import Decimal
            dec = Decimal(raw)
        except Exception:
            flash("Enter a valid number like 10 or -5.", "danger")
            return redirect(url_for("admin_dashboard", tab="users"))
        delta_cents = decimal_to_cents(dec)
        if delta_cents == 0:
            flash("Amount cannot be zero.", "warning")
            return redirect(url_for("admin_dashboard", tab="users"))
        try:
            new_bal = db.adjust_balance(target_id, delta_cents)
            actor = str(g.user["username"]) if g.user else cfg.admin_username
            db.log_audit(actor, "balance_adjusted", f"user={target_id} delta={delta_cents}", _client_ip())
            flash(
                f"Updated user #{target_id} balance to {cents_to_str(new_bal, cfg.currency_symbol)}.",
                "success",
            )
        except ValueError as exc:
            flash(str(exc), "danger")
        return redirect(url_for("admin_dashboard", tab="users"))

    @app.post("/admin/users/<int:target_id>/ban")
    @admin_required
    def admin_toggle_ban(target_id: int):
        target = db.get_user(target_id)
        if not target:
            flash("User not found.", "danger")
        else:
            db.set_user_ban(target_id, not bool(target["is_banned"]))
            actor = str(g.user["username"]) if g.user else cfg.admin_username
            db.log_audit(actor, "user_ban_toggled", f"user={target_id}", _client_ip())
            flash(
                f"User #{target_id} {'unbanned' if target['is_banned'] else 'banned'}.",
                "info",
            )
        return redirect(url_for("admin_dashboard", tab="users"))

    @app.post("/admin/users/<int:target_id>/role")
    @admin_required
    def admin_set_role(target_id: int):
        role = request.form.get("role", "").strip()
        try:
            db.update_admin_role(target_id, role)
            actor = str(g.user["username"]) if g.user else cfg.admin_username
            db.log_audit(actor, "role_updated", f"user={target_id} role={role or 'customer'}", _client_ip())
            flash(f"Updated role for user #{target_id}.", "success")
        except ValueError as exc:
            flash(str(exc), "danger")
        return redirect(url_for("admin_dashboard", tab="users"))

    return app


def main() -> None:
    cfg = load_config()
    app = create_web_app(cfg)
    from waitress import serve

    print(f"TOPUPSHOP running at http://{cfg.web_host}:{cfg.web_port}")
    serve(app, host=cfg.web_host, port=cfg.web_port, threads=8)


if __name__ == "__main__":
    main()

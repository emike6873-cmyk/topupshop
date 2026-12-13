"""Versioned REST API v1 Blueprint (/api/v1/*) for external developers."""

from __future__ import annotations

import time
from functools import wraps
from typing import Callable

from flask import Blueprint, current_app, g, jsonify, request

from database import PurchaseError
from database_marketplace import parse_packages
from security import SlidingWindowRateLimiter
from services import dispatch_webhook_event

api_bp = Blueprint("api_v1", __name__, url_prefix="/api/v1")


def _api_auth(fn: Callable) -> Callable:
    @wraps(fn)
    def wrapper(*args, **kwargs):
        t0 = time.perf_counter()
        db = current_app.extensions["db"]
        limiter: SlidingWindowRateLimiter = current_app.extensions["limiter"]

        auth_header = request.headers.get("Authorization", "")
        raw_key = ""
        if auth_header.startswith("Bearer "):
            raw_key = auth_header[7:].strip()
        elif request.headers.get("X-API-Key"):
            raw_key = request.headers.get("X-API-Key", "").strip()

        key_row = db.authenticate_api_key(raw_key)
        ip = (request.remote_addr or "unknown")[:64]

        if not key_row:
            db.log_api_request(None, None, request.method, request.path, 401, "unknown", ip, 0)
            return jsonify({"error": "Invalid or missing API key."}), 401

        if key_row["is_banned"]:
            return jsonify({"error": "Account suspended."}), 403

        limit_per_min = int(key_row["rate_limit_per_min"] or 60)
        if not limiter.allow(f"apikey:{key_row['id']}", ip, limit_per_min, 60):
            db.log_api_request(
                int(key_row["id"]),
                int(key_row["user_id"]),
                request.method,
                request.path,
                429,
                str(key_row["environment"]),
                ip,
                0,
            )
            return jsonify({"error": "Rate limit exceeded."}), 429

        g.api_key = key_row
        resp = fn(*args, **kwargs)
        status = resp[1] if isinstance(resp, tuple) else getattr(resp, "status_code", 200)
        ms = int((time.perf_counter() - t0) * 1000)
        db.log_api_request(
            int(key_row["id"]),
            int(key_row["user_id"]),
            request.method,
            request.path,
            int(status),
            str(key_row["environment"]),
            ip,
            ms,
        )
        return resp

    return wrapper


@api_bp.get("/products")
@_api_auth
def list_products():
    db = current_app.extensions["db"]
    cat_id = request.args.get("category_id", type=int)
    search = request.args.get("q", "").strip()
    rows = db.list_products(category_id=cat_id, active_only=True, search=search)
    items = []
    for p in rows:
        eff_cents, _ = db.resolve_unit_price_cents(p)
        items.append(
            {
                "id": int(p["id"]),
                "name": str(p["name"]),
                "category": str(p["category_name"]),
                "product_type": str(p["product_type"]),
                "region": str(p["region"]),
                "delivery_method": str(p["delivery_method"]),
                "discount_percent": int(p["discount_percent"] or 0),
                "price_cents": eff_cents,
                "stock_count": int(p["stock_count"]),
                "packages": parse_packages(p["packages_json"]),
            }
        )
    return jsonify({"environment": g.api_key["environment"], "products": items})


@api_bp.get("/products/<int:product_id>")
@_api_auth
def get_product(product_id: int):
    db = current_app.extensions["db"]
    p = db.get_product(product_id)
    if not p or not p["is_active"]:
        return jsonify({"error": "Product not found."}), 404
    eff_cents, _ = db.resolve_unit_price_cents(p)
    return jsonify(
        {
            "id": int(p["id"]),
            "name": str(p["name"]),
            "description": str(p["description"]),
            "category": str(p["category_name"]),
            "product_type": str(p["product_type"]),
            "input_label": str(p["input_label"]),
            "region": str(p["region"]),
            "delivery_method": str(p["delivery_method"]),
            "price_cents": eff_cents,
            "stock_count": int(p["stock_count"]),
            "packages": parse_packages(p["packages_json"]),
        }
    )


@api_bp.get("/balance")
@_api_auth
def get_balance():
    cfg = current_app.extensions["cfg"]
    env = str(g.api_key["environment"])
    return jsonify(
        {
            "environment": env,
            "currency": cfg.currency_code,
            "balance_cents": int(g.api_key["balance_cents"]),
            "username": str(g.api_key["username"]),
        }
    )


@api_bp.post("/orders")
@_api_auth
def create_order():
    db = current_app.extensions["db"]
    payload = request.get_json(silent=True) or {}
    product_id = payload.get("product_id")
    quantity = int(payload.get("quantity", 1) or 1)
    package_name = str(payload.get("package_name", "") or "").strip()
    delivery_input = str(payload.get("delivery_input", "") or "").strip()

    if not isinstance(product_id, int):
        return jsonify({"error": "Integer 'product_id' is required."}), 400

    env = str(g.api_key["environment"])
    if env == "sandbox":
        prod = db.get_product(product_id)
        if not prod or not prod["is_active"]:
            return jsonify({"error": "Product not found."}), 404
        unit_cents, resolved_pkg = db.resolve_unit_price_cents(prod, package_name)
        return (
            jsonify(
                {
                    "environment": "sandbox",
                    "dry_run": True,
                    "note": "Sandbox mode validates payloads without charging balances or consuming stock.",
                    "product_id": product_id,
                    "package_name": resolved_pkg,
                    "quantity": quantity,
                    "estimated_total_cents": unit_cents * quantity,
                    "delivery_input": delivery_input,
                }
            ),
            200,
        )

    try:
        res = db.purchase_product(
            user_id=int(g.api_key["user_id"]),
            product_id=product_id,
            quantity=quantity,
            delivery_input=delivery_input,
            package_name=package_name,
            payment_method="api",
        )
    except PurchaseError as exc:
        return jsonify({"error": str(exc)}), 400

    order_payload = {
        "order_id": res.order_id,
        "product_name": res.product_name,
        "quantity": res.quantity,
        "total_cents": res.total_cents,
        "status": res.status,
        "delivery_input": res.delivery_input,
        "credentials": res.credentials,
    }
    dispatch_webhook_event(db, int(g.api_key["user_id"]), "order.created", order_payload)
    return jsonify({"environment": "live", "order": order_payload}), 201


@api_bp.get("/orders/<int:order_id>")
@_api_auth
def get_order(order_id: int):
    db = current_app.extensions["db"]
    details = db.get_order_details(order_id, user_id=int(g.api_key["user_id"]))
    if not details:
        return jsonify({"error": "Order not found."}), 404
    order, creds = details
    return jsonify(
        {
            "order": {
                "id": int(order["id"]),
                "product_name": str(order["product_name"]),
                "quantity": int(order["quantity"]),
                "total_cents": int(order["total_cents"]),
                "status": str(order["status"]),
                "tracking_code": str(order["tracking_code"]),
                "delivery_input": str(order["delivery_input"]),
                "created_at": str(order["created_at"]),
                "credentials": creds,
            }
        }
    )

"""Ainulon Anúncios: venda de espaço patrocinado nos resultados.

- O anunciante cria uma conta (e-mail e senha) e entra. O login é um token no navegador
  (localStorage), enviado no cabeçalho Authorization: o Ainulon continua sem cookies,
  e quem só busca continua anônimo.
- Cada anúncio tem título, endereço, texto e até 10 palavras-chave.
- Assinatura mensal no Stripe: cada vaga paga = 1 anúncio no ar (quantidade na assinatura).
- Na busca, até 2 anúncios cujas palavras-chave aparecem na consulta ficam no topo, com o selo
  "Patrocinado". Conta-se só o número de exibições e de cliques, sem guardar quem buscou.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


class AdsError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


MAX_KEYWORDS = 10
MAX_ADS_SHOWN = 2
TOKEN_DAYS = 30

ADS_SQL = [
    """
    CREATE TABLE IF NOT EXISTS advertisers (
        id BIGSERIAL PRIMARY KEY,
        email TEXT NOT NULL UNIQUE,
        password_hash TEXT NOT NULL,
        name TEXT NOT NULL DEFAULT '',
        stripe_customer_id TEXT,
        stripe_subscription_id TEXT,
        plan_status TEXT NOT NULL DEFAULT 'none',
        slots INTEGER NOT NULL DEFAULT 0,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS ads (
        id BIGSERIAL PRIMARY KEY,
        advertiser_id BIGINT NOT NULL REFERENCES advertisers(id) ON DELETE CASCADE,
        title TEXT NOT NULL,
        url TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        keywords TEXT[] NOT NULL DEFAULT '{}',
        active BOOLEAN NOT NULL DEFAULT TRUE,
        impressions BIGINT NOT NULL DEFAULT 0,
        clicks BIGINT NOT NULL DEFAULT 0,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_ads_keywords ON ads USING GIN (keywords);",
    "CREATE INDEX IF NOT EXISTS idx_ads_advertiser ON ads (advertiser_id);",
    "CREATE INDEX IF NOT EXISTS idx_advertisers_customer ON advertisers (stripe_customer_id);",
]


# ---------------------------------------------------------------- helpers

def fold(text: str) -> str:
    """minúsculas e sem acentos: 'Condomínio' -> 'condominio'"""
    text = unicodedata.normalize("NFD", text or "")
    return "".join(c for c in text if unicodedata.category(c) != "Mn").lower().strip()


def clean_keywords(values: list[str] | str) -> list[str]:
    if isinstance(values, str):
        values = re.split(r"[,;\n]+", values)
    out: list[str] = []
    for value in values:
        k = re.sub(r"\s+", " ", fold(str(value))).strip(" .\"'")
        if 2 <= len(k) <= 60 and k not in out:
            out.append(k)
    if not out:
        raise AdsError("Informe pelo menos uma palavra-chave.")
    if len(out) > MAX_KEYWORDS:
        raise AdsError(f"No máximo {MAX_KEYWORDS} palavras-chave por anúncio.")
    return out


def clean_url(value: str) -> str:
    value = (value or "").strip()
    if not re.match(r"^https?://", value, re.I):
        value = "https://" + value
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme not in ("http", "https") or "." not in (parsed.hostname or ""):
        raise AdsError("Endereço do anúncio inválido.")
    return value[:500]


def clean_email(value: str) -> str:
    value = (value or "").strip().lower()
    if not re.fullmatch(r"[^@\s]{1,64}@[^@\s]+\.[a-z]{2,}", value):
        raise AdsError("E-mail inválido.")
    return value


# ---------------------------------------------------------------- senhas e tokens

def hash_password(password: str) -> str:
    if len(password or "") < 8:
        raise AdsError("A senha precisa ter pelo menos 8 caracteres.")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(digest).decode()


def check_password(password: str, stored: str) -> bool:
    try:
        _, salt_b64, digest_b64 = stored.split("$")
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(digest_b64)
    except ValueError:
        return False
    digest = hashlib.scrypt((password or "").encode(), salt=salt, n=2**14, r=8, p=1)
    return hmac.compare_digest(digest, expected)


def _secret() -> bytes:
    secret = os.getenv("AUTH_SECRET", "")
    if len(secret) < 16:
        raise AdsError("Login ainda não configurado no servidor (AUTH_SECRET).", 503)
    return secret.encode()


def make_token(advertiser_id: int) -> str:
    payload = f"{advertiser_id}.{int(time.time()) + TOKEN_DAYS * 86400}"
    sig = hmac.new(_secret(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def read_token(header: str | None) -> int:
    token = (header or "").removeprefix("Bearer ").strip()
    try:
        adv_id, expires, sig = token.split(".")
    except ValueError:
        raise AdsError("Entre na sua conta.", 401)
    expected = hmac.new(_secret(), f"{adv_id}.{expires}".encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected) or int(expires) < time.time():
        raise AdsError("Sua sessão expirou. Entre de novo.", 401)
    return int(adv_id)


# ---------------------------------------------------------------- contas

def public_account(row: dict[str, Any], ads: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "id": row["id"],
        "email": row["email"],
        "name": row["name"],
        "plan_status": row["plan_status"],
        "active": row["plan_status"] in ("active", "trialing"),
        "slots": row["slots"],
        "price": price_label(),
        "ads": ads if ads is not None else [],
    }


def signup(conn, email: str, password: str, name: str = "") -> dict[str, Any]:
    email = clean_email(email)
    hashed = hash_password(password)
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM advertisers WHERE email = %s", (email,))
        if cur.fetchone():
            raise AdsError("Já existe uma conta com este e-mail. Use Entrar.", 409)
        cur.execute(
            "INSERT INTO advertisers (email, password_hash, name) VALUES (%s, %s, %s) RETURNING *",
            (email, hashed, (name or "").strip()[:120]),
        )
        row = cur.fetchone()
    conn.commit()
    return {"token": make_token(row["id"]), "account": public_account(row)}


def login(conn, email: str, password: str) -> dict[str, Any]:
    email = (email or "").strip().lower()
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM advertisers WHERE email = %s", (email,))
        row = cur.fetchone()
    if not row or not check_password(password, row["password_hash"]):
        raise AdsError("E-mail ou senha incorretos.", 401)
    return {"token": make_token(row["id"]), "account": account(conn, row["id"])}


def account(conn, advertiser_id: int) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM advertisers WHERE id = %s", (advertiser_id,))
        row = cur.fetchone()
        if not row:
            raise AdsError("Conta não encontrada.", 401)
        cur.execute(
            "SELECT id, title, url, description, keywords, active, impressions, clicks "
            "FROM ads WHERE advertiser_id = %s ORDER BY id",
            (advertiser_id,),
        )
        ads = cur.fetchall()
    return public_account(row, ads)


# ---------------------------------------------------------------- anúncios

def save_ad(conn, advertiser_id: int, data: dict[str, Any], ad_id: int | None = None) -> dict[str, Any]:
    title = (data.get("title") or "").strip()
    description = (data.get("description") or "").strip()
    if not 3 <= len(title) <= 70:
        raise AdsError("O título precisa ter de 3 a 70 caracteres.")
    if len(description) > 160:
        raise AdsError("O texto pode ter no máximo 160 caracteres.")
    url = clean_url(data.get("url") or "")
    keywords = clean_keywords(data.get("keywords") or [])
    active = bool(data.get("active", True))
    with conn.cursor() as cur:
        if ad_id is None:
            cur.execute(
                "INSERT INTO ads (advertiser_id, title, url, description, keywords, active) "
                "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
                (advertiser_id, title, url, description, keywords, active),
            )
        else:
            cur.execute(
                "UPDATE ads SET title = %s, url = %s, description = %s, keywords = %s, active = %s, "
                "updated_at = NOW() WHERE id = %s AND advertiser_id = %s RETURNING id",
                (title, url, description, keywords, active, ad_id, advertiser_id),
            )
        if not cur.fetchone():
            raise AdsError("Anúncio não encontrado.", 404)
    conn.commit()
    return account(conn, advertiser_id)


def delete_ad(conn, advertiser_id: int, ad_id: int) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute("DELETE FROM ads WHERE id = %s AND advertiser_id = %s", (ad_id, advertiser_id))
    conn.commit()
    return account(conn, advertiser_id)


def _query_phrases(query: str) -> list[str]:
    """Todas as sequências de 1 a 3 palavras da busca: 'apartamento em recife' casa com 'recife' e 'apartamento'."""
    words = [w for w in re.split(r"[^a-z0-9]+", fold(query)) if len(w) >= 2]
    out: set[str] = set()
    for n in (1, 2, 3):
        for i in range(len(words) - n + 1):
            out.add(" ".join(words[i : i + n]))
    return sorted(out)[:60]


def sponsored_for(conn, query: str) -> list[dict[str, Any]]:
    """Anúncios pagos cujas palavras-chave aparecem na busca (só de assinaturas ativas, dentro das vagas pagas)."""
    phrases = _query_phrases(query)
    if not phrases:
        return []
    with conn.cursor() as cur:
        cur.execute(
            """
            WITH eligible AS (
                SELECT a.*, ROW_NUMBER() OVER (PARTITION BY a.advertiser_id ORDER BY a.id) AS n, adv.slots
                FROM ads a
                JOIN advertisers adv ON adv.id = a.advertiser_id
                WHERE a.active AND adv.plan_status IN ('active', 'trialing')
            )
            SELECT id, title, url, description
            FROM eligible
            WHERE n <= slots AND keywords && %s::text[]
            ORDER BY random()
            LIMIT %s
            """,
            (phrases, MAX_ADS_SHOWN),
        )
        rows = cur.fetchall()
        if rows:
            cur.execute("UPDATE ads SET impressions = impressions + 1 WHERE id = ANY(%s)", ([r["id"] for r in rows],))
    conn.commit()
    return [
        {
            "id": r["id"],
            "title": r["title"],
            "description": r["description"],
            "domain": (urllib.parse.urlparse(r["url"]).hostname or "").removeprefix("www."),
        }
        for r in rows
    ]


def click(conn, ad_id: int) -> str | None:
    with conn.cursor() as cur:
        cur.execute("UPDATE ads SET clicks = clicks + 1 WHERE id = %s RETURNING url", (ad_id,))
        row = cur.fetchone()
    conn.commit()
    return row["url"] if row else None


# ---------------------------------------------------------------- Stripe

def price_cents() -> int:
    return int(os.getenv("ADS_PRICE_CENTS", "4900"))


def price_currency() -> str:
    return os.getenv("ADS_PRICE_CURRENCY", "brl").lower()


def price_label() -> str:
    value = price_cents() / 100
    if price_currency() == "brl":
        return f"R$ {value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") + "/mês por anúncio"
    return f"{value:.2f} {price_currency().upper()}/month per ad"


def _stripe(path: str, data: dict[str, Any] | None = None, method: str = "POST") -> dict[str, Any]:
    key = os.getenv("STRIPE_SECRET_KEY", "")
    if not key:
        raise AdsError("Pagamentos ainda não configurados no servidor (STRIPE_SECRET_KEY).", 503)
    body = urllib.parse.urlencode(data or {}).encode() if method == "POST" else None
    request = urllib.request.Request(
        f"https://api.stripe.com/v1/{path}",
        data=body,
        method=method,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        detail = json.loads(exc.read() or b"{}").get("error", {}).get("message", "")
        raise AdsError(f"Stripe recusou: {detail or exc.code}", 502)


def _site_url() -> str:
    return os.getenv("SITE_URL", "https://ainulon.com").rstrip("/")


def checkout(conn, advertiser_id: int, quantity: int) -> str:
    quantity = max(1, min(int(quantity or 1), 50))
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM advertisers WHERE id = %s", (advertiser_id,))
        adv = cur.fetchone()
    if adv["plan_status"] in ("active", "trialing") and adv["stripe_customer_id"]:
        return portal(conn, advertiser_id)  # já assina: muda as vagas no portal
    data: dict[str, Any] = {
        "mode": "subscription",
        "client_reference_id": str(advertiser_id),
        "success_url": f"{_site_url()}/anunciar?pago=1",
        "cancel_url": f"{_site_url()}/anunciar",
        "line_items[0][quantity]": quantity,
        "line_items[0][adjustable_quantity][enabled]": "true",
        "line_items[0][adjustable_quantity][minimum]": 1,
        "line_items[0][adjustable_quantity][maximum]": 50,
        "line_items[0][price_data][currency]": price_currency(),
        "line_items[0][price_data][unit_amount]": price_cents(),
        "line_items[0][price_data][recurring][interval]": "month",
        "line_items[0][price_data][product_data][name]": "Anúncio patrocinado no Ainulon",
        "allow_promotion_codes": "true",
    }
    if adv["stripe_customer_id"]:
        data["customer"] = adv["stripe_customer_id"]
    else:
        data["customer_email"] = adv["email"]
    return _stripe("checkout/sessions", data)["url"]


def portal(conn, advertiser_id: int) -> str:
    with conn.cursor() as cur:
        cur.execute("SELECT stripe_customer_id FROM advertisers WHERE id = %s", (advertiser_id,))
        row = cur.fetchone()
    if not row or not row["stripe_customer_id"]:
        raise AdsError("Você ainda não tem assinatura.", 400)
    return _stripe(
        "billing_portal/sessions",
        {"customer": row["stripe_customer_id"], "return_url": f"{_site_url()}/anunciar"},
    )["url"]


def verify_webhook(payload: bytes, header: str | None, secret: str, tolerance: int = 600) -> dict[str, Any]:
    """Confere a assinatura Stripe-Signature (t=...,v1=...)."""
    if not secret:
        raise AdsError("Webhook não configurado (STRIPE_WEBHOOK_SECRET).", 503)
    parts = dict(p.split("=", 1) for p in (header or "").split(",") if "=" in p)
    signatures = [p.split("=", 1)[1] for p in (header or "").split(",") if p.startswith("v1=")]
    timestamp = parts.get("t", "")
    expected = hmac.new(secret.encode(), f"{timestamp}.".encode() + payload, hashlib.sha256).hexdigest()
    if not timestamp.isdigit() or abs(time.time() - int(timestamp)) > tolerance:
        raise AdsError("Assinatura do webhook vencida.", 400)
    if not any(hmac.compare_digest(expected, s) for s in signatures):
        raise AdsError("Assinatura do webhook inválida.", 400)
    return json.loads(payload)


def _apply_subscription(conn, sub: dict[str, Any], advertiser_id: int | None = None) -> None:
    items = (sub.get("items") or {}).get("data") or []
    slots = sum(int(i.get("quantity") or 0) for i in items) or 1
    status = sub.get("status") or "none"
    with conn.cursor() as cur:
        if advertiser_id is not None:
            cur.execute(
                "UPDATE advertisers SET stripe_customer_id = %s, stripe_subscription_id = %s, "
                "plan_status = %s, slots = %s WHERE id = %s",
                (sub.get("customer"), sub.get("id"), status, slots, advertiser_id),
            )
        else:
            cur.execute(
                "UPDATE advertisers SET stripe_subscription_id = %s, plan_status = %s, slots = %s "
                "WHERE stripe_customer_id = %s",
                (sub.get("id"), status, slots, sub.get("customer")),
            )
    conn.commit()


def handle_event(conn, event: dict[str, Any]) -> None:
    kind = event.get("type", "")
    obj = (event.get("data") or {}).get("object") or {}
    if kind == "checkout.session.completed" and obj.get("mode") == "subscription":
        ref = obj.get("client_reference_id")
        if ref and str(ref).isdigit() and obj.get("subscription"):
            sub = _stripe(f"subscriptions/{obj['subscription']}", method="GET")
            _apply_subscription(conn, sub, int(ref))
    elif kind in ("customer.subscription.created", "customer.subscription.updated", "customer.subscription.deleted"):
        if kind.endswith("deleted"):
            obj = {**obj, "status": "canceled"}
        _apply_subscription(conn, obj)

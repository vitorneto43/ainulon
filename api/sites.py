"""Ainulon para Sites: só sites com dono verificado entram no índice.

Fluxo:
1. O dono cadastra o domínio (POST /sites) e recebe um código.
2. Coloca o código no site, de um destes jeitos:
   - meta tag na página inicial:
       <meta name="ainulon-site-verification" content="CÓDIGO">
   - arquivo https://dominio/ainulon-verification.txt contendo o código
3. Pede a verificação (POST /sites/verify). A API visita o site e confere.

Domínio verificado cobre também os subdomínios (www, blog...).
"""

from __future__ import annotations

import ipaddress
import re
import secrets
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from query_parser import normalize_host


USER_AGENT = "AinulonBot/0.2 (+https://ainulon.com/sites)"
FETCH_TIMEOUT = 10
MAX_BYTES = 1_000_000
META_NAME = "ainulon-site-verification"
FILE_NAME = "ainulon-verification.txt"


class SiteError(Exception):
    pass


def clean_domain(value: str) -> str:
    host = normalize_host(value or "")
    if host is None:
        raise SiteError("Domínio inválido.")

    try:
        ipaddress.ip_address(host)
        raise SiteError("Use um domínio, não um endereço IP.")
    except ValueError:
        pass

    labels = host.split(".")
    if len(labels) < 2 or not re.fullmatch(r"[a-z]{2,24}|xn--[a-z0-9-]+", labels[-1]):
        raise SiteError("Domínio inválido.")
    if host.endswith((".local", ".localhost", ".internal", ".lan")):
        raise SiteError("Domínio inválido.")
    return host


def clean_sitemap(value: str | None, domain: str) -> str | None:
    if not value:
        return None
    url = value.strip()
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise SiteError("Endereço do sitemap inválido.")
    if not covers(domain, parsed.hostname.lower()):
        raise SiteError("O sitemap precisa estar no mesmo domínio.")
    return url[:500]


def covers(domain: str, host: str) -> bool:
    host = host.lower().rstrip(".")
    return host == domain or host.endswith("." + domain)


def new_token() -> str:
    return secrets.token_hex(16)


def instructions(domain: str, token: str) -> dict[str, str]:
    return {
        "meta_tag": f'<meta name="{META_NAME}" content="{token}">',
        "meta_where": f"Dentro do <head> da página inicial de https://{domain}/",
        "file_url": f"https://{domain}/{FILE_NAME}",
        "file_content": token,
    }


# ---- busca segura do site ---------------------------------------------------


def _is_public_host(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        return False
    if not infos:
        return False
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if (
            address.is_private
            or address.is_loopback
            or address.is_link_local
            or address.is_multicast
            or address.is_reserved
            or address.is_unspecified
        ):
            return False
    return True


class _SameSiteRedirects(urllib.request.HTTPRedirectHandler):
    max_redirections = 4

    def __init__(self, domain: str) -> None:
        self.domain = domain

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlparse(newurl)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in {"http", "https"} or not covers(self.domain, host):
            raise urllib.error.HTTPError(newurl, code, "Redirecionamento para fora do site", headers, fp)
        if not _is_public_host(host):
            raise urllib.error.HTTPError(newurl, code, "Endereço não público", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_text(url: str, domain: str) -> str | None:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    if not covers(domain, host) or not _is_public_host(host):
        return None

    opener = urllib.request.build_opener(_SameSiteRedirects(domain))
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "text/html,text/plain,*/*"},
    )
    try:
        with opener.open(request, timeout=FETCH_TIMEOUT) as response:
            raw = response.read(MAX_BYTES)
            charset = response.headers.get_content_charset() or "utf-8"
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None

    return raw.decode(charset, errors="replace")


META_TAG_RE = re.compile(r"<meta\b[^>]*>", re.IGNORECASE)


def page_has_meta(html: str, token: str) -> bool:
    for tag in META_TAG_RE.findall(html or ""):
        lowered = tag.lower()
        if META_NAME in lowered and token in tag:
            return True
    return False


def check_ownership(domain: str, token: str) -> str | None:
    """Devolve o método que comprovou a posse ("meta" ou "arquivo"), ou None."""

    for base in (f"https://{domain}", f"https://www.{domain}"):
        html = fetch_text(base + "/", domain)
        if html and page_has_meta(html, token):
            return "meta"

        text = fetch_text(f"{base}/{FILE_NAME}", domain)
        if text and token in text.strip()[:200]:
            return "arquivo"

    return None


# ---- banco ------------------------------------------------------------------


def register(conn, domain: str, sitemap_url: str | None) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO sites (domain, sitemap_url, token)
            VALUES (%s, %s, %s)
            ON CONFLICT (domain) DO UPDATE SET
                sitemap_url = COALESCE(EXCLUDED.sitemap_url, sites.sitemap_url),
                updated_at = NOW()
            RETURNING domain, token, status, verified_at, sitemap_url;
            """,
            (domain, sitemap_url, new_token()),
        )
        row = cur.fetchone()
    conn.commit()
    return row


def get_site(conn, domain: str) -> dict[str, Any] | None:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                s.domain,
                s.token,
                s.status,
                s.verified_at,
                s.sitemap_url,
                s.sitemap_fetched_at,
                (
                    SELECT COUNT(*)
                    FROM urls u
                    JOIN pages p ON p.url_id = u.id
                    WHERE u.domain = s.domain OR u.domain LIKE '%%.' || s.domain
                ) AS indexed_pages
            FROM sites s
            WHERE s.domain = %s;
            """,
            (domain,),
        )
        return cur.fetchone()


def mark_checked(conn, domain: str, verified: bool) -> None:
    with conn.cursor() as cur:
        if verified:
            cur.execute(
                """
                UPDATE sites SET
                    status = 'verified',
                    verified_at = COALESCE(verified_at, NOW()),
                    last_checked_at = NOW(),
                    sitemap_fetched_at = NULL,
                    updated_at = NOW()
                WHERE domain = %s;
                """,
                (domain,),
            )
            # Página inicial entra na fila na frente de tudo.
            cur.execute(
                """
                INSERT INTO urls (url, normalized_url, status, domain, depth, priority)
                VALUES (%s, %s, 'pending', %s, 0, 5)
                ON CONFLICT (normalized_url) DO UPDATE SET
                    status = CASE WHEN urls.status = 'crawling' THEN urls.status ELSE 'pending' END,
                    priority = LEAST(urls.priority, 5);
                """,
                (f"https://{domain}/", f"https://{domain}/", domain),
            )
        else:
            cur.execute(
                "UPDATE sites SET last_checked_at = NOW(), updated_at = NOW() WHERE domain = %s;",
                (domain,),
            )
    conn.commit()


def verified_site_for(conn, host: str) -> str | None:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT domain FROM sites
            WHERE status = 'verified'
              AND (%s = domain OR %s LIKE '%%.' || domain)
            ORDER BY LENGTH(domain) DESC
            LIMIT 1;
            """,
            (host, host),
        )
        row = cur.fetchone()
    return row["domain"] if row else None


def public_view(row: dict[str, Any], include_token: bool) -> dict[str, Any]:
    data = {
        "domain": row["domain"],
        "status": row["status"],
        "verified": row["status"] == "verified",
        "verified_at": row["verified_at"].isoformat() if row.get("verified_at") else None,
        "sitemap_url": row.get("sitemap_url"),
    }
    if "indexed_pages" in row:
        data["indexed_pages"] = int(row["indexed_pages"] or 0)
    if include_token and row["status"] != "verified":
        data["token"] = row["token"]
        data["instructions"] = instructions(row["domain"], row["token"])
    return data

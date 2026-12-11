"""Leitura de sitemaps dos sites verificados.

Procura, nesta ordem: o sitemap informado no cadastro, as linhas
"Sitemap:" do robots.txt e https://dominio/sitemap.xml. Segue índices de
sitemap (sitemapindex) e aceita arquivos .gz.
"""

from __future__ import annotations

import gzip
import io
import re

import requests

from robots import USER_AGENT


TIMEOUT = 15
MAX_SITEMAP_BYTES = 10_000_000
MAX_CHILD_SITEMAPS = 50
MAX_URLS = 20000

LOC_RE = re.compile(r"<loc>\s*(?:<!\[CDATA\[)?\s*([^<\]\s]+)\s*(?:\]\]>)?\s*</loc>", re.IGNORECASE)


def fetch_limited(url: str, max_bytes: int) -> bytes | None:
    try:
        with requests.get(
            url,
            headers={"User-Agent": USER_AGENT},
            timeout=TIMEOUT,
            stream=True,
        ) as response:
            if response.status_code >= 400:
                return None
            chunks = []
            size = 0
            for chunk in response.iter_content(64 * 1024):
                size += len(chunk)
                if size > max_bytes:
                    return None
                chunks.append(chunk)
            return b"".join(chunks)
    except requests.RequestException:
        return None


def _decode(raw: bytes, url: str) -> str:
    if url.endswith(".gz") or raw[:2] == b"\x1f\x8b":
        try:
            # Lê no máximo o limite: protege contra arquivos .gz que explodem de tamanho.
            raw = gzip.GzipFile(fileobj=io.BytesIO(raw)).read(MAX_SITEMAP_BYTES)
        except (OSError, EOFError):
            return ""
    return raw.decode("utf-8", errors="replace")


def parse_sitemap(text: str) -> tuple[list[str], list[str]]:
    """Devolve (páginas, sitemaps filhos)."""
    locs = [loc.replace("&amp;", "&") for loc in LOC_RE.findall(text)]
    if "<sitemapindex" in text.lower():
        return [], locs
    return locs, []


def robots_sitemaps(domain: str) -> list[str]:
    raw = fetch_limited(f"https://{domain}/robots.txt", 500_000)
    if not raw:
        return []
    found = []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        if line.lower().startswith("sitemap:"):
            value = line.split(":", 1)[1].strip()
            if value.startswith(("http://", "https://")):
                found.append(value)
    return found


def collect_urls(domain: str, sitemap_url: str | None) -> list[str]:
    queue: list[str] = []
    if sitemap_url:
        queue.append(sitemap_url)
    queue.extend(robots_sitemaps(domain))
    queue.append(f"https://{domain}/sitemap.xml")

    pages: list[str] = []
    seen_maps: set[str] = set()
    children_read = 0

    while queue and len(pages) < MAX_URLS:
        current = queue.pop(0)
        if current in seen_maps:
            continue
        seen_maps.add(current)

        raw = fetch_limited(current, MAX_SITEMAP_BYTES)
        if not raw:
            continue

        found_pages, children = parse_sitemap(_decode(raw, current))
        pages.extend(found_pages)

        for child in children:
            if children_read >= MAX_CHILD_SITEMAPS:
                break
            queue.append(child)
            children_read += 1

        if found_pages:
            # Achou um sitemap válido de páginas: não precisa dos padrões.
            queue = [q for q in queue if q not in (f"https://{domain}/sitemap.xml",)]

    unique: list[str] = []
    seen: set[str] = set()
    for page in pages:
        if page not in seen:
            seen.add(page)
            unique.append(page)
    return unique[:MAX_URLS]

import time
from urllib.parse import parse_qs, unquote, urlparse
from url_utils import normalize_url

import requests
from langdetect import LangDetectException, detect

from db import (
    MAX_DB_GB,
    VERIFIED_ONLY,
    database_size_gb,
    enqueue_links,
    enqueue_site_urls,
    next_site_for_sitemap,
    schedule_revisits,
    find_other_url_id,
    get_hostname,
    get_next_pending_url,
    mark_blocked_robots,
    mark_ignored_url,
    mark_redirect_duplicate,
    save_error,
    save_page,
)
from parser import parse_html
from robots import USER_AGENT, can_crawl
from sitemaps import collect_urls


TIMEOUT = 15
MAX_CONTENT_LENGTH = 5_000_000
MAINTENANCE_SECONDS = 60

IGNORED_QUERY_PARAMS = {
    "search",
    "s",
    "query",
    "q",
}

IGNORED_PATH_MARKERS = {
    "special:search",
    "especial:buscar",
    "spezial:suche",
    "spécial:recherche",
    "speciale:ricerca",
    "特別:検索",
    "특수:검색",
}

CHALLENGE_TITLES = {
    "client challenge",
    "just a moment...",
    "access denied",
    "attention required! | cloudflare",
}

CHALLENGE_TEXT_MARKERS = {
    "verify you are human",
    "checking your browser",
    "enable javascript and cookies to continue",
}


def should_ignore_url(url: str) -> bool:
    parsed = urlparse(url)

    query_params = {
        key.lower()
        for key in parse_qs(
            parsed.query,
            keep_blank_values=True,
        )
    }

    if query_params & IGNORED_QUERY_PARAMS:
        return True

    decoded_path = unquote(parsed.path).lower()

    return any(
        marker in decoded_path
        for marker in IGNORED_PATH_MARKERS
    )


def is_challenge_page(
    title: str | None,
    content: str,
) -> bool:
    normalized_title = (title or "").strip().lower()
    normalized_content = content.lower()

    if normalized_title in CHALLENGE_TITLES:
        return True

    return any(
        marker in normalized_content
        for marker in CHALLENGE_TEXT_MARKERS
    )


def detect_language(
    html_language: str | None,
    content: str,
) -> str:
    if html_language:
        return (
            html_language
            .strip()
            .lower()
            .split("-")[0]
        )

    if len(content.strip()) < 50:
        return "und"

    try:
        return detect(content)
    except LangDetectException:
        return "und"


def crawl(
    url_id: int,
    url: str,
    depth: int,
) -> None:
    try:
        url = normalize_url(url)

        print(
            f"🔎 Ainulon visitando: {url} "
            f"(depth={depth})"
        )

        if should_ignore_url(url):
            mark_ignored_url(
                url_id,
                "Página de busca interna",
            )

            print(
                f"⏭️ URL de busca ignorada: {url}"
            )

            return

        if not can_crawl(url):
            mark_blocked_robots(url_id)

            print(
                "⛔ robots.txt não permite "
                "o rastreamento."
            )

            return

        # stream=True: baixa aos poucos e para no limite, em vez de
        # carregar um arquivo gigante inteiro na memória.
        response = requests.get(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": (
                    "text/html,"
                    "application/xhtml+xml"
                ),
            },
            timeout=TIMEOUT,
            allow_redirects=True,
            stream=True,
        )

        try:
            response.raise_for_status()

            content_type = response.headers.get(
                "Content-Type",
                "",
            )

            if "text/html" not in content_type.lower():
                raise ValueError(
                    f"Conteúdo não HTML: {content_type}"
                )

            declared = response.headers.get("Content-Length")
            if declared and declared.isdigit() and int(declared) > MAX_CONTENT_LENGTH:
                raise ValueError(
                    "Página excede o limite de tamanho."
                )

            chunks = []
            size = 0
            for chunk in response.iter_content(64 * 1024):
                size += len(chunk)
                if size > MAX_CONTENT_LENGTH:
                    raise ValueError(
                        "Página excede o limite de tamanho."
                    )
                chunks.append(chunk)
            body = b"".join(chunks)
        finally:
            response.close()

        final_url = normalize_url(
            response.url
        )

        if should_ignore_url(final_url):
            mark_ignored_url(
                url_id,
                "Redirect para página de busca interna",
            )

            print(
                f"⏭️ Redirect para busca ignorado: "
                f"{url} -> {final_url}"
            )

            return

        existing_final_id = find_other_url_id(
            final_url,
            url_id,
        )

        if (
            existing_final_id is not None
            and existing_final_id != url_id
        ):
            mark_redirect_duplicate(
                url_id,
                final_url,
            )

            print(
                f"↪️ Redirect já conhecido: "
                f"{url} -> {final_url}"
            )

            return

        page = parse_html(
            body,
            final_url,
        )

        if is_challenge_page(
            page.title,
            page.content,
        ):
            mark_ignored_url(
                url_id,
                "Página de challenge/bloqueio",
            )

            print(
                f"⏭️ Página de challenge ignorada: "
                f"{final_url}"
            )

            return

        language = detect_language(
            page.html_language,
            page.content,
        )

        save_page(
            url_id=url_id,
            url=final_url,
            normalized_url=final_url,
            http_status=response.status_code,
            content_type=content_type,
            title=page.title,
            description=page.description,
            content=page.content,
            canonical_url=page.canonical_url,
            language=language,
            published_at=page.published_at,
        )

        source_domain = get_hostname(
            final_url
        )

        enqueue_links(
            source_url_id=url_id,
            source_depth=depth,
            source_domain=source_domain,
            links=page.links,
        )

        print("✅ Página indexada.")
        print(f"ID: {url_id}")
        print(f"Título: {page.title}")
        print(f"Idioma: {language}")
        print(
            f"Links considerados: "
            f"{len(page.links)}"
        )

    except Exception as exc:
        save_error(
            url_id,
            str(exc),
        )

        print(
            f"❌ Erro ao rastrear "
            f"{url}: {exc}"
        )


def disk_full() -> bool:
    """Pausa o crawler quando o banco passa do limite (CRAWL_MAX_DB_GB)."""
    try:
        size = database_size_gb()
    except Exception as exc:  # noqa: BLE001
        print(f"⚠️ Não foi possível medir o banco: {exc}")
        return False
    if size >= MAX_DB_GB:
        print(f"⏸️ Banco com {size:.1f} GB (limite {MAX_DB_GB:.0f} GB): crawler pausado.")
        return True
    return False


def maintenance() -> None:
    """Lê sitemaps de sites verificados e agenda revisitas."""
    try:
        site = next_site_for_sitemap()
        if site is not None:
            domain, sitemap_url, status = site
            urls = collect_urls(domain, sitemap_url)
            # Verificados passam na frente dos curados.
            priority = 10 if status == "verified" else 30
            added = enqueue_site_urls(domain, urls, priority)
            if not added:
                # Sem sitemap: começa pela página inicial e segue os links.
                added = enqueue_site_urls(domain, [f"https://{domain}/"], priority)
            print(f"🗺️ Sitemap de {domain} ({status}): {len(urls)} URLs, {added} novas na fila.")

        revisits = schedule_revisits()
        if revisits:
            print(f"🔁 {revisits} páginas de sites verificados voltaram para a fila.")
    except Exception as exc:  # noqa: BLE001
        print(f"⚠️ Manutenção falhou: {exc}")


def main() -> None:
    mode = "só sites verificados" if VERIFIED_ONLY else "aberto"
    print(f"🤖 Ainulon crawler iniciado ({mode}).")

    last_maintenance = 0.0
    paused = False

    while True:
        if time.monotonic() - last_maintenance >= MAINTENANCE_SECONDS:
            paused = disk_full()
            if not paused:
                maintenance()
            last_maintenance = time.monotonic()

        if paused:
            time.sleep(60)
            continue

        item = get_next_pending_url()

        if item is None:
            time.sleep(5)
            continue

        url_id, url, depth = item

        crawl(
            url_id=url_id,
            url=url,
            depth=depth,
        )

        time.sleep(1)


if __name__ == "__main__":
    main()
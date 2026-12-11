import hashlib
import os
from urllib.parse import urlparse
from url_utils import normalize_url

import psycopg


# Só sites da tabela "sites" (criada pela API) são rastreados:
# 'verified' = dono comprovou; 'curated' = escolhido pelo Ainulon.
VERIFIED_ONLY = os.getenv("CRAWL_VERIFIED_ONLY", "1") == "1"

MAX_DEPTH = int(os.getenv("CRAWL_MAX_DEPTH", "6" if VERIFIED_ONLY else "2"))
MAX_PAGES_PER_DOMAIN = int(os.getenv("CRAWL_MAX_PAGES_PER_SITE", "20000" if VERIFIED_ONLY else "100"))
# Texto guardado por página (o resto não melhora a busca e ocupa disco).
MAX_CONTENT_CHARS = int(os.getenv("CRAWL_MAX_CONTENT_CHARS", "100000"))
# Trava de disco: acima deste tamanho de banco o crawler pausa.
MAX_DB_GB = float(os.getenv("CRAWL_MAX_DB_GB", "20"))
MAX_PENDING_GLOBAL = int(os.getenv("CRAWL_MAX_PENDING", "20000"))
MAX_NEW_DOMAINS_PER_PAGE = 5
REVISIT_DAYS = int(os.getenv("CRAWL_REVISIT_DAYS", "7"))

# Domínio da URL coberto por um site verificado (o domínio ou um subdomínio).
VERIFIED_SQL = """
    EXISTS (
        SELECT 1 FROM sites s
        WHERE s.status IN ('verified', 'curated')
          AND ({col} = s.domain OR {col} LIKE '%%.' || s.domain)
    )
"""


def connect():
    return psycopg.connect(
        host=os.getenv("POSTGRES_HOST", "postgres"),
        port=int(os.getenv("POSTGRES_PORT", "5432")),
        dbname=os.environ["POSTGRES_DB"],
        user=os.environ["POSTGRES_USER"],
        password=os.environ["POSTGRES_PASSWORD"],
    )


_published_at_column: bool | None = None


def has_published_at_column(cur) -> bool:
    """A coluna é criada pela API ao iniciar; o crawler se adapta."""
    global _published_at_column

    if _published_at_column is None:
        cur.execute(
            """
            SELECT 1 FROM information_schema.columns
            WHERE table_name = 'pages' AND column_name = 'published_at';
            """
        )
        found = cur.fetchone() is not None
        if not found:
            return False
        _published_at_column = True

    return _published_at_column


_sites_table: bool | None = None


def sites_table_exists(cur) -> bool:
    global _sites_table

    if not _sites_table:
        cur.execute("SELECT to_regclass('sites') IS NOT NULL;")
        _sites_table = bool(cur.fetchone()[0])

    return bool(_sites_table)


def verified_domains(cur) -> list[str]:
    if not sites_table_exists(cur):
        return []
    cur.execute("SELECT domain FROM sites WHERE status IN ('verified', 'curated');")
    return [row[0] for row in cur.fetchall()]


def is_covered(host: str, domains: list[str]) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def get_hostname(url: str) -> str:
    parsed = urlparse(url)
    return parsed.hostname.lower() if parsed.hostname else ""


def get_next_pending_url() -> tuple[int, str, int] | None:
    with connect() as conn:
        with conn.cursor() as cur:
            if VERIFIED_ONLY:
                if not sites_table_exists(cur):
                    return None
                site_filter = "AND " + VERIFIED_SQL.format(col="u.domain")
            else:
                site_filter = ""

            cur.execute(
                f"""
                WITH candidate AS (
                    SELECT u.id
                    FROM urls u
                    LEFT JOIN domains d
                        ON d.hostname = u.domain
                    WHERE
                        u.status = 'pending'
                        AND u.depth <= %s
                        AND (
                            d.next_allowed_at IS NULL
                            OR d.next_allowed_at <= NOW()
                        )
                        {site_filter}
                    ORDER BY
                        u.priority ASC,
                        u.depth ASC,
                        u.discovered_at ASC
                    LIMIT 1
                    FOR UPDATE OF u SKIP LOCKED
                )
                UPDATE urls u
                SET status = 'crawling'
                FROM candidate c
                WHERE u.id = c.id
                RETURNING
                    u.id,
                    u.url,
                    u.depth;
                """,
                (MAX_DEPTH,),
            )

            row = cur.fetchone()

        conn.commit()

    if row is None:
        return None

    return row[0], row[1], row[2]


def enqueue_links(
    source_url_id: int,
    source_depth: int,
    source_domain: str,
    links: list[tuple[str, str]],
) -> None:
    """Guarda os links (para a autoridade) e põe na fila só o que pode ser
    rastreado: no modo verificado, apenas páginas de sites verificados."""

    next_depth = source_depth + 1

    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM urls WHERE status = 'pending';")
            pending_count = cur.fetchone()[0]

            allowed = verified_domains(cur) if VERIFIED_ONLY else []

            cur.execute(
                """
                SELECT domain, COUNT(*)
                FROM urls
                WHERE domain IS NOT NULL
                GROUP BY domain;
                """
            )
            domain_counts: dict[str, int] = {
                domain: count for domain, count in cur.fetchall()
            }
            known_domains = set(domain_counts)

            new_domains_added = 0
            seen: set[str] = set()

            for target_url, anchor_text in links:
                try:
                    target_url = normalize_url(target_url)
                except ValueError:
                    continue

                if target_url in seen:
                    continue
                seen.add(target_url)

                target_domain = get_hostname(target_url)
                if not target_domain:
                    continue

                # Links para outros domínios alimentam a autoridade; links
                # internos não entram na conta, então não precisam ser guardados.
                if target_domain != source_domain:
                    cur.execute(
                        """
                        INSERT INTO links (source_url_id, target_url, anchor_text)
                        VALUES (%s, %s, %s);
                        """,
                        (source_url_id, target_url, (anchor_text or "")[:500]),
                    )

                if next_depth > MAX_DEPTH or pending_count >= MAX_PENDING_GLOBAL:
                    continue

                is_same_domain = target_domain == source_domain

                if VERIFIED_ONLY:
                    if not is_covered(target_domain, allowed):
                        continue
                else:
                    is_new_domain = target_domain not in known_domains
                    if (
                        is_new_domain
                        and not is_same_domain
                        and new_domains_added >= MAX_NEW_DOMAINS_PER_PAGE
                    ):
                        continue

                current_count = domain_counts.get(target_domain, 0)
                if current_count >= MAX_PAGES_PER_DOMAIN:
                    continue

                priority = 50 if is_same_domain else 300

                cur.execute(
                    """
                    INSERT INTO domains (hostname, crawl_delay_seconds, max_pages)
                    VALUES (%s, 3.0, %s)
                    ON CONFLICT (hostname) DO NOTHING;
                    """,
                    (target_domain, MAX_PAGES_PER_DOMAIN),
                )

                cur.execute(
                    """
                    INSERT INTO urls (
                        url, normalized_url, status, domain,
                        depth, priority, discovered_from_url_id
                    )
                    VALUES (%s, %s, 'pending', %s, %s, %s, %s)
                    ON CONFLICT (normalized_url) DO NOTHING
                    RETURNING id;
                    """,
                    (
                        target_url,
                        target_url,
                        target_domain,
                        next_depth,
                        priority,
                        source_url_id,
                    ),
                )

                if cur.fetchone():
                    pending_count += 1
                    domain_counts[target_domain] = current_count + 1
                    if target_domain not in known_domains:
                        known_domains.add(target_domain)
                        if not is_same_domain:
                            new_domains_added += 1

        conn.commit()


def next_site_for_sitemap() -> tuple[str, str | None, str] | None:
    """Um site verificado cujo sitemap ainda não foi lido (ou foi há mais de 1 dia)."""
    with connect() as conn:
        with conn.cursor() as cur:
            if not sites_table_exists(cur):
                return None
            cur.execute(
                """
                UPDATE sites SET sitemap_fetched_at = NOW()
                WHERE id = (
                    SELECT id FROM sites
                    WHERE status IN ('verified', 'curated')
                      AND (sitemap_fetched_at IS NULL
                           OR sitemap_fetched_at < NOW() - INTERVAL '1 day')
                    ORDER BY sitemap_fetched_at NULLS FIRST,
                             (status = 'verified') DESC
                    LIMIT 1
                    FOR UPDATE SKIP LOCKED
                )
                RETURNING domain, sitemap_url, status;
                """
            )
            row = cur.fetchone()
        conn.commit()
    return (row[0], row[1], row[2]) if row else None


def enqueue_site_urls(domain: str, urls: list[str], priority: int = 10) -> int:
    """Põe na fila as URLs do sitemap de um site verificado ou curado."""
    added = 0
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*) FROM urls
                WHERE domain = %s OR domain LIKE %s;
                """,
                (domain, "%." + domain),
            )
            existing = cur.fetchone()[0]
            room = max(0, MAX_PAGES_PER_DOMAIN - existing)

            for url in urls:
                if added >= room:
                    break
                try:
                    url = normalize_url(url)
                except ValueError:
                    continue
                host = get_hostname(url)
                if not is_covered(host, [domain]):
                    continue
                cur.execute(
                    """
                    INSERT INTO urls (url, normalized_url, status, domain, depth, priority)
                    VALUES (%s, %s, 'pending', %s, 0, %s)
                    ON CONFLICT (normalized_url) DO NOTHING
                    RETURNING id;
                    """,
                    (url, url, host, priority),
                )
                if cur.fetchone():
                    added += 1
        conn.commit()
    return added


def database_size_gb() -> float:
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_database_size(current_database());")
            return cur.fetchone()[0] / 1024**3


def schedule_revisits(limit: int = 200) -> int:
    """Volta para a fila as páginas de sites verificados indexadas há mais de N dias."""
    if REVISIT_DAYS <= 0:
        return 0
    with connect() as conn:
        with conn.cursor() as cur:
            if not sites_table_exists(cur):
                return 0
            cur.execute(
                f"""
                UPDATE urls SET status = 'pending', priority = LEAST(priority, 100)
                WHERE id IN (
                    SELECT u.id FROM urls u
                    WHERE u.status = 'indexed'
                      AND u.last_crawled_at < NOW() - make_interval(days => %s)
                      AND {VERIFIED_SQL.format(col="u.domain")}
                    ORDER BY u.last_crawled_at
                    LIMIT %s
                );
                """,
                (REVISIT_DAYS, limit),
            )
            count = cur.rowcount
        conn.commit()
    return count


def save_page(
    url_id: int,
    url: str,
    normalized_url: str,
    http_status: int,
    content_type: str,
    title: str | None,
    description: str | None,
    content: str,
    canonical_url: str | None,
    language: str,
    published_at=None,
) -> None:
    content = (content or "")[:MAX_CONTENT_CHARS]

    content_hash = hashlib.sha256(
        content.encode("utf-8")
    ).hexdigest()

    domain = get_hostname(url)

    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE urls
                SET
                    url = %s,
                    normalized_url = %s,
                    status = 'indexed',
                    domain = %s,
                    last_crawled_at = NOW(),
                    http_status = %s,
                    content_type = %s,
                    crawl_attempts = crawl_attempts + 1,
                    crawl_error = NULL
                WHERE id = %s;
                """,
                (
                    url,
                    normalized_url,
                    domain,
                    http_status,
                    content_type,
                    url_id,
                ),
            )

            cur.execute(
                """
                INSERT INTO pages (
                    url_id,
                    title,
                    description,
                    content,
                    language,
                    canonical_url,
                    content_hash,
                    indexed_at,
                    updated_at,
                    search_vector
                )
                VALUES (
                    %s,
                    %s,
                    %s,
                    %s,
                    %s,
                    %s,
                    %s,
                    NOW(),
                    NOW(),
                    to_tsvector(
                        'simple',
                        COALESCE(%s, '') || ' ' ||
                        COALESCE(%s, '') || ' ' ||
                        COALESCE(%s, '')
                    )
                )
                ON CONFLICT (url_id)
                DO UPDATE SET
                    title = EXCLUDED.title,
                    description = EXCLUDED.description,
                    content = EXCLUDED.content,
                    language = EXCLUDED.language,
                    canonical_url = EXCLUDED.canonical_url,
                    content_hash = EXCLUDED.content_hash,
                    updated_at = NOW(),
                    search_vector = EXCLUDED.search_vector;
                """,
                (
                    url_id,
                    title,
                    description,
                    content,
                    language,
                    canonical_url,
                    content_hash,
                    title,
                    description,
                    content,
                ),
            )

            if has_published_at_column(cur):
                cur.execute(
                    """
                    UPDATE pages
                    SET published_at = %s
                    WHERE url_id = %s;
                    """,
                    (published_at, url_id),
                )

            cur.execute(
                """
                INSERT INTO domains (
                    hostname,
                    last_crawled_at,
                    next_allowed_at
                )
                VALUES (
                    %s,
                    NOW(),
                    NOW() + INTERVAL '3 seconds'
                )
                ON CONFLICT (hostname)
                DO UPDATE SET
                    last_crawled_at = NOW(),
                    next_allowed_at = NOW() + INTERVAL '3 seconds',
                    updated_at = NOW();
                """,
                (domain,),
            )

        conn.commit()


def mark_blocked_robots(url_id: int) -> None:
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE urls
                SET
                    status = 'blocked_robots',
                    last_crawled_at = NOW()
                WHERE id = %s;
                """,
                (url_id,),
            )

        conn.commit()


def save_error(url_id: int, error: str) -> None:
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE urls
                SET
                    status = 'error',
                    crawl_attempts = crawl_attempts + 1,
                    crawl_error = %s,
                    last_crawled_at = NOW()
                WHERE id = %s;
                """,
                (
                    error[:2000],
                    url_id,
                ),
            )

        conn.commit()

def find_other_url_id(
    url: str,
    current_url_id: int,
) -> int | None:
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id
                FROM urls
                WHERE id <> %s
                  AND (
                      url = %s
                      OR normalized_url = %s
                  )
                LIMIT 1;
                """,
                (
                    current_url_id,
                    url,
                    url,
                ),
            )

            row = cur.fetchone()

    return row[0] if row else None
def mark_redirect_duplicate(
    url_id: int,
    final_url: str,
) -> None:
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE urls
                SET
                    status = 'redirect_duplicate',
                    last_crawled_at = NOW(),
                    crawl_error = %s
                WHERE id = %s;
                """,
                (
                    (
                        "Redirect para URL "
                        f"já conhecida: {final_url}"
                    ),
                    url_id,
                ),
            )

        conn.commit()


def mark_ignored_url(
    url_id: int,
    reason: str,
) -> None:
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE urls
                SET
                    status = 'ignored',
                    last_crawled_at = NOW(),
                    crawl_error = %s
                WHERE id = %s;
                """,
                (
                    reason[:2000],
                    url_id,
                ),
            )

        conn.commit()

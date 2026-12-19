"""Monta e executa a busca do Ainulon.

A busca acontece em três etapas dentro de uma única consulta SQL:

1. ``matched``: até ``CANDIDATE_POOL`` páginas que casam com o texto e os
   filtros, pela relevância textual (título pesa mais que descrição, que
   pesa mais que o conteúdo).
2. ``scored``: soma sinais de qualidade: termos no título, autoridade por
   links recebidos de outros domínios, atualidade e páginas iniciais.
3. ``diversified``: limita quantos resultados cada domínio pode ocupar,
   ordena, pagina e só então gera os trechos (a parte mais cara).
"""

from __future__ import annotations

import re

import psycopg
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any

from query_parser import ParsedQuery, normalize_host
from schema import features


CANDIDATE_POOL = 1000
MAX_PAGE = 50

TIME_RANGES = {
    "d": timedelta(days=1),
    "w": timedelta(weeks=1),
    "m": timedelta(days=31),
    "y": timedelta(days=366),
}

SAFE_SEARCH_PATTERN = (
    r"(^|[^a-z])(porn|porno|pornografia|pornô|xxx|nsfw|hentai|xvideos|xhamster|"
    r"onlyfans|redtube|youporn|camgirl|sexo explicito|sexo explícito)([^a-z]|$)"
)

INLINE_VECTOR = """(
    setweight(to_tsvector('{cfg}', COALESCE(p.title, '')), 'A')
    || setweight(to_tsvector('{cfg}', COALESCE(p.description, '')), 'B')
    || setweight(to_tsvector('{cfg}', LEFT(COALESCE(p.content, ''), 200000)), 'D')
)"""


@dataclass
class SearchOptions:
    query: ParsedQuery
    limit: int = 10
    page: int = 1
    sort: str = "relevance"  # relevance | date
    time_range: str | None = None  # d | w | m | y
    per_domain: int = 2  # 0 = sem limite
    safe: bool = True
    # Só resultados de sites com dono verificado.
    verified_only: bool = False
    # Modo de trecho: "snippet" (página de resultados) ou "context" (IA).
    excerpt: str = "snippet"
    extra_warnings: list[str] = field(default_factory=list)


def _like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _date_expr() -> str:
    if features["published_at"]:
        return "COALESCE(p.published_at, p.updated_at)"
    return "p.updated_at"


def build_search_sql(options: SearchOptions, prefilter: int | None = None) -> tuple[str, dict[str, Any]]:
    q = options.query
    params: dict[str, Any] = {}
    where: list[str] = []

    cfg = "ainulon" if features.get("ts_config") == "ainulon" else "simple"
    vector = "p.ranked_vector" if features["ranked_vector"] else INLINE_VECTOR.format(cfg=cfg)
    date_expr = _date_expr()
    has_text = bool(q.text.strip()) and q.has_text

    if has_text:
        params["tsquery_text"] = q.text
        where.append(f"{vector} @@ websearch_to_tsquery('{cfg}', %(tsquery_text)s)")
        text_score = (
            f"ts_rank_cd({vector}, websearch_to_tsquery('{cfg}', %(tsquery_text)s))"
        )
    else:
        text_score = "0.0"

    for index, host in enumerate(q.sites):
        params[f"site_{index}"] = host
        params[f"site_like_{index}"] = "%." + _like_escape(host)
    if q.sites:
        where.append(
            "("
            + " OR ".join(
                f"(u.domain = %(site_{i})s OR u.domain = 'www.' || %(site_{i})s "
                f"OR u.domain LIKE %(site_like_{i})s)"
                for i in range(len(q.sites))
            )
            + ")"
        )

    for index, host in enumerate(q.exclude_sites):
        params[f"xsite_{index}"] = host
        params[f"xsite_like_{index}"] = "%." + _like_escape(host)
        where.append(
            f"NOT (u.domain = %(xsite_{index})s OR u.domain = 'www.' || %(xsite_{index})s "
            f"OR u.domain LIKE %(xsite_like_{index})s)"
        )

    for index, value in enumerate(q.intitle):
        params[f"intitle_{index}"] = "%" + _like_escape(value) + "%"
        where.append(f"COALESCE(p.title, '') ILIKE %(intitle_{index})s")

    for index, value in enumerate(q.exclude_intitle):
        params[f"xintitle_{index}"] = "%" + _like_escape(value) + "%"
        where.append(f"COALESCE(p.title, '') NOT ILIKE %(xintitle_{index})s")

    for index, value in enumerate(q.inurl):
        params[f"inurl_{index}"] = "%" + _like_escape(value) + "%"
        where.append(f"u.url ILIKE %(inurl_{index})s")

    for index, value in enumerate(q.exclude_inurl):
        params[f"xinurl_{index}"] = "%" + _like_escape(value) + "%"
        where.append(f"u.url NOT ILIKE %(xinurl_{index})s")

    if q.langs:
        params["langs"] = q.langs
        where.append("p.language = ANY(%(langs)s)")

    if q.tlds:
        params["tlds"] = ["%." + _like_escape(t) for t in q.tlds]
        where.append("u.domain LIKE ANY(%(tlds)s)")

    after = q.after
    if options.time_range in TIME_RANGES:
        since = datetime.now(timezone.utc) - TIME_RANGES[options.time_range]
        params["since"] = since
        where.append(f"{date_expr} >= %(since)s")

    if after:
        params["after"] = datetime(after.year, after.month, after.day, tzinfo=timezone.utc)
        where.append(f"{date_expr} >= %(after)s")

    if q.before:
        end = q.before + timedelta(days=1)
        params["before"] = datetime(end.year, end.month, end.day, tzinfo=timezone.utc)
        where.append(f"{date_expr} < %(before)s")

    verified_expr = "FALSE"
    curated_expr = "FALSE"
    if features.get("sites"):
        site_match = "AND (u.domain = s.domain OR u.domain LIKE '%%.' || s.domain))"
        verified_expr = f"EXISTS (SELECT 1 FROM sites s WHERE s.status = 'verified' {site_match}"
        curated_expr = f"EXISTS (SELECT 1 FROM sites s WHERE s.status = 'curated' {site_match}"
        if options.verified_only:
            # Índice exclusivo: sites verificados pelo dono + curados pelo Ainulon.
            where.append(f"({verified_expr} OR {curated_expr})")

    if options.safe:
        params["safe_pattern"] = SAFE_SEARCH_PATTERN
        where.append(
            "NOT (LOWER(COALESCE(p.title, '')) ~ %(safe_pattern)s "
            "OR LOWER(COALESCE(u.domain, '')) ~ %(safe_pattern)s)"
        )

    where_sql = " AND ".join(where) if where else "TRUE"

    # ---- sinais de qualidade -------------------------------------------
    if has_text and q.positive_text:
        params["plain"] = q.positive_text.lower()
        params["plain_prefix"] = _like_escape(q.positive_text.lower()) + "%"
        params["plain_any"] = "%" + _like_escape(q.positive_text.lower()) + "%"
        title_boost = """
            CASE
                WHEN LOWER(COALESCE(m.title, '')) = %(plain)s THEN 2.0
                WHEN LOWER(COALESCE(m.title, '')) LIKE %(plain_prefix)s THEN 0.8
                WHEN LOWER(COALESCE(m.title, '')) LIKE %(plain_any)s THEN 0.4
                ELSE 0.0
            END
            + CASE WHEN LOWER(m.url) LIKE %(plain_any)s THEN 0.1 ELSE 0.0 END
        """
    else:
        title_boost = "0.0"

    # Busca navegacional: "python" deve trazer python.org primeiro.
    compact = re.sub(r"\s+", "", q.positive_text.lower()) if has_text else ""
    if compact and re.fullmatch(r"[a-z0-9-]{2,63}", compact):
        params["nav_domain"] = rf"(^|\.){re.escape(compact)}\.[a-z]{{2,}}(\.[a-z]{{2}})?$"
        title_boost += """
            + CASE
                WHEN m.domain ~ %(nav_domain)s AND m.url ~ '^[a-zA-Z]+://[^/]+/?$' THEN 1.2
                WHEN m.domain ~ %(nav_domain)s THEN 0.3
                ELSE 0.0
            END
        """

    if features["authority"]:
        authority_join = """
            LEFT JOIN url_authority ua ON ua.url_id = m.url_id
            LEFT JOIN domain_authority da ON da.domain = m.domain
        """
        authority_score = """
            + 0.12 * LN(1 + COALESCE(ua.referring_domains, 0))
            + 0.08 * LN(1 + COALESCE(da.referring_domains, 0))
        """
    else:
        authority_join = ""
        authority_score = ""

    freshness = (
        "0.15 * EXP(-GREATEST(EXTRACT(EPOCH FROM (NOW() - m.m_date)), 0) "
        "/ 86400.0 / 180.0)"
    )
    home_page = (
        "CASE WHEN m.url ~ '^[a-zA-Z]+://[^/]+/?$' THEN 0.05 ELSE 0.0 END"
    )

    # Sem texto (só filtros) a ordem natural é por data.
    pool_order = "text_score DESC, m_date DESC" if has_text else "m_date DESC"

    if options.sort == "date":
        final_order = "page_date DESC NULLS LAST, score DESC"
        outer_order = "r.page_date DESC NULLS LAST, r.score DESC"
    else:
        final_order = "score DESC, page_date DESC NULLS LAST"
        outer_order = "r.score DESC, r.page_date DESC NULLS LAST"

    per_domain = max(0, int(options.per_domain))
    params["per_domain"] = per_domain
    params["limit"] = options.limit
    params["offset"] = (options.page - 1) * options.limit
    params["pool"] = CANDIDATE_POOL

    # ---- trechos -------------------------------------------------------
    if options.excerpt == "context":
        headline_opts = (
            "MaxFragments=3, MaxWords=45, MinWords=20, "
            'FragmentDelimiter=" … ", StartSel="", StopSel=""'
        )
        fallback_len = 1200
    else:
        headline_opts = "MaxWords=32, MinWords=12, StartSel=<mark>, StopSel=</mark>"
        fallback_len = 260

    if has_text:
        excerpt_sql = f"""
            ts_headline(
                '{cfg}',
                CONCAT_WS(' ', NULLIF(p.description, ''), LEFT(COALESCE(p.content, ''), 30000)),
                websearch_to_tsquery('{cfg}', %(tsquery_text)s),
                '{headline_opts}'
            )
        """
    else:
        excerpt_sql = f"""
            LEFT(COALESCE(NULLIF(p.description, ''), p.content, ''), {fallback_len})
        """

    published_select = "p.published_at" if features["published_at"] else "NULL::timestamptz"

    # Very common words match hundreds of thousands of pages: ranking all of them takes too long.
    # With a prefilter, only the first N pages found by the index are ranked (much faster).
    if prefilter:
        params["prefilter"] = int(prefilter)
        source_sql = f"""(
                SELECT p.id FROM pages p JOIN urls u ON u.id = p.url_id
                WHERE {where_sql} LIMIT %(prefilter)s
            ) hits
            JOIN pages p ON p.id = hits.id
            JOIN urls u ON u.id = p.url_id"""
    else:
        source_sql = f"""pages p
            JOIN urls u ON u.id = p.url_id
            WHERE {where_sql}"""

    sql = f"""
        WITH matched AS (
            SELECT
                p.id AS page_id,
                u.id AS url_id,
                u.url,
                COALESCE(u.domain, '') AS domain,
                p.title,
                p.description,
                p.language,
                p.updated_at,
                {published_select} AS published_at,
                {date_expr} AS m_date,
                {text_score} AS text_score
            FROM {source_sql}
            ORDER BY {pool_order}
            LIMIT %(pool)s
        ),
        flagged AS (
            SELECT
                m.*,
                {verified_expr.replace("u.domain", "m.domain")} AS verified,
                {curated_expr.replace("u.domain", "m.domain")} AS curated
            FROM matched m
        ),
        scored AS (
            SELECT
                m.*,
                m.m_date AS page_date,
                (
                    m.text_score
                    + {title_boost}
                    {authority_score}
                    + {freshness}
                    + {home_page}
                    + CASE WHEN m.verified THEN 0.3 WHEN m.curated THEN 0.15 ELSE 0.0 END
                ) AS score
            FROM flagged m
            {authority_join}
        ),
        diversified AS (
            SELECT
                s.*,
                ROW_NUMBER() OVER (PARTITION BY s.domain ORDER BY s.score DESC) AS domain_rank
            FROM scored s
        ),
        ranked AS (
            SELECT
                d.*,
                COUNT(*) OVER () AS total
            FROM diversified d
            WHERE %(per_domain)s = 0 OR d.domain_rank <= %(per_domain)s
            ORDER BY {final_order}
            LIMIT %(limit)s
            OFFSET %(offset)s
        )
        SELECT
            r.url,
            r.domain,
            r.title,
            r.description,
            r.language,
            r.updated_at,
            r.published_at,
            r.verified,
            ROUND(r.score::numeric, 4)::float AS score,
            r.total,
            {excerpt_sql} AS snippet
        FROM ranked r
        JOIN pages p ON p.id = r.page_id
        ORDER BY {outer_order};
    """

    return sql, params


def run_search(conn, options: SearchOptions) -> dict[str, Any]:
    q = options.query
    warnings = list(q.warnings) + list(options.extra_warnings)

    if not q.has_text and not q.has_filters:
        return {
            "results": [],
            "total": 0,
            "has_more": False,
            "warnings": warnings or ["Digite um termo de busca."],
        }

    # First the full ranking; if the word is so common that it takes too long,
    # rank a sample of the matching pages instead (smaller each time), so the person always gets results.
    rows = None
    attempts = [(None, "4s"), (20000, "4s"), (3000, "3s")]
    for i, (prefilter, timeout) in enumerate(attempts):
        sql, params = build_search_sql(options, prefilter)
        try:
            with conn.cursor() as cur:
                cur.execute(f"SET LOCAL statement_timeout = '{timeout}'")
                cur.execute(sql, params)
                rows = cur.fetchall()
            break
        except psycopg.errors.QueryCanceled:
            conn.rollback()
            if i == len(attempts) - 1:
                raise
    if prefilter:
        warnings.append("Muitos resultados: mostrando os mais relevantes de uma amostra.")

    total = int(rows[0]["total"]) if rows else 0
    results = []
    for row in rows:
        results.append(
            {
                "url": row["url"],
                "domain": row["domain"],
                "title": row["title"],
                "description": row["description"],
                "snippet": row["snippet"] or "",
                "language": row["language"],
                "published_at": _iso(row["published_at"]),
                "updated_at": _iso(row["updated_at"]),
                "verified": bool(row["verified"]),
                "score": row["score"],
            }
        )

    return {
        "results": results,
        "total": total,
        "total_is_capped": total >= CANDIDATE_POOL,
        "has_more": options.page * options.limit < total and options.page < MAX_PAGE,
        "warnings": warnings,
    }


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value)


def merge_filters(
    query: ParsedQuery,
    *,
    lang: str | None = None,
    site: str | None = None,
    exclude_site: str | None = None,
    tld: str | None = None,
    after: str | None = None,
    before: str | None = None,
) -> ParsedQuery:
    """Junta os parâmetros explícitos da URL aos operadores digitados."""

    from query_parser import LANG_RE, TLD_RE, parse_date

    def split(value: str | None) -> list[str]:
        if not value:
            return []
        return [part.strip() for part in value.split(",") if part.strip()][:10]

    for item in split(lang):
        code = item.lower().split("-")[0]
        if LANG_RE.match(code) and code not in query.langs:
            query.langs.append(code)
        elif not LANG_RE.match(code):
            query.warnings.append(f"idioma inválido: {item}")

    for item in split(site):
        host = normalize_host(item)
        if host and host not in query.sites:
            query.sites.append(host)
        elif not host:
            query.warnings.append(f"site inválido: {item}")

    for item in split(exclude_site):
        host = normalize_host(item)
        if host and host not in query.exclude_sites:
            query.exclude_sites.append(host)
        elif not host:
            query.warnings.append(f"site inválido: {item}")

    for item in split(tld):
        code = item.lower().lstrip(".")
        if TLD_RE.match(code) and code not in query.tlds:
            query.tlds.append(code)
        elif not TLD_RE.match(code):
            query.warnings.append(f"tld inválido: {item}")

    if after:
        parsed = parse_date(after)
        if parsed:
            query.after = parsed
        else:
            query.warnings.append(f"data inválida: {after}")

    if before:
        parsed = parse_date(before, end=True)
        if parsed:
            query.before = parsed
        else:
            query.warnings.append(f"data inválida: {before}")

    return query


def suggest(conn, prefix: str, limit: int = 8) -> list[str]:
    prefix = prefix.strip()
    if len(prefix) < 2:
        return []

    like_start = _like_escape(prefix.lower()) + "%"
    like_word = "% " + _like_escape(prefix.lower()) + "%"

    with conn.cursor() as cur:
        cur.execute("SET LOCAL statement_timeout = '2s'")
        cur.execute(
            """
            SELECT title FROM (
                SELECT DISTINCT ON (LOWER(title))
                    title,
                    CASE WHEN LOWER(title) LIKE %(start)s THEN 0 ELSE 1 END AS kind
                FROM pages
                WHERE title IS NOT NULL
                  AND LENGTH(title) BETWEEN 2 AND 120
                  AND (LOWER(title) LIKE %(start)s OR LOWER(title) LIKE %(word)s)
                ORDER BY LOWER(title)
                LIMIT 200
            ) t
            ORDER BY kind, LENGTH(title)
            LIMIT %(limit)s;
            """,
            {"start": like_start, "word": like_word, "limit": limit},
        )
        return [row["title"] for row in cur.fetchall()]

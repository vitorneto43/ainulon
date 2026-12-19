"""Evolução do banco feita pela própria API ao iniciar.

Os arquivos em ``docker-entrypoint-initdb.d`` só rodam quando o volume do
PostgreSQL é criado. Para um banco que já está no ar, a API aplica aqui as
mudanças de forma idempotente (pode rodar quantas vezes for preciso).

Se alguma etapa falhar, a API continua funcionando com o que existir:
``features`` diz quais recursos estão disponíveis.
"""

from __future__ import annotations

from ads import ADS_SQL
import logging
import os
import secrets
import threading
import time
from pathlib import Path

from db import connect


log = logging.getLogger("ainulon.schema")

# Recursos que dependem de mudanças no banco.
features = {
    "ranked_vector": False,
    "authority": False,
    "published_at": False,
    "sites": False,
    # Configuração de texto: "ainulon" ignora acentos (busca "condominio"
    # acha "condomínio"); "simple" é o padrão do PostgreSQL.
    "ts_config": "simple",
}

TS_CONFIG_SQL = """
CREATE EXTENSION IF NOT EXISTS unaccent;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_ts_config WHERE cfgname = 'ainulon') THEN
        CREATE TEXT SEARCH CONFIGURATION ainulon (COPY = simple);
        ALTER TEXT SEARCH CONFIGURATION ainulon
            ALTER MAPPING FOR hword, hword_part, word
            WITH unaccent, simple;
    END IF;
END $$;
"""


def ranked_vector_sql(config: str) -> str:
    return f"""
ALTER TABLE pages
    ADD COLUMN IF NOT EXISTS ranked_vector TSVECTOR
    GENERATED ALWAYS AS (
        setweight(to_tsvector('{config}'::regconfig, COALESCE(title, '')), 'A')
        || setweight(to_tsvector('{config}'::regconfig, COALESCE(description, '')), 'B')
        || setweight(to_tsvector('{config}'::regconfig, LEFT(COALESCE(content, ''), 200000)), 'D')
    ) STORED;
"""


RANKED_VECTOR_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_pages_ranked_vector ON pages USING GIN (ranked_vector);"
)

SITES_SQL = """
CREATE TABLE IF NOT EXISTS sites (
    id BIGSERIAL PRIMARY KEY,
    domain TEXT NOT NULL UNIQUE,
    sitemap_url TEXT,
    token TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    verified_at TIMESTAMPTZ,
    last_checked_at TIMESTAMPTZ,
    sitemap_fetched_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""

STEPS: list[tuple[str, list[str]]] = [
    ("ts_config", [TS_CONFIG_SQL]),
    (
        "sites",
        [
            SITES_SQL,
            "CREATE INDEX IF NOT EXISTS idx_sites_status ON sites (status);",
        ],
    ),
    (
        "published_at",
        [
            "ALTER TABLE pages ADD COLUMN IF NOT EXISTS published_at TIMESTAMPTZ;",
            "CREATE INDEX IF NOT EXISTS idx_pages_published_at ON pages (published_at);",
        ],
    ),
    ("ads", ADS_SQL),
    # "ranked_vector" é montado em ensure_schema conforme a configuração.
    (
        "authority",
        [
            "CREATE INDEX IF NOT EXISTS idx_links_target_url ON links (target_url);",
            """
            CREATE TABLE IF NOT EXISTS url_authority (
                url_id BIGINT PRIMARY KEY REFERENCES urls(id) ON DELETE CASCADE,
                inbound_links INTEGER NOT NULL DEFAULT 0,
                referring_domains INTEGER NOT NULL DEFAULT 0,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            """,
            """
            CREATE TABLE IF NOT EXISTS domain_authority (
                domain TEXT PRIMARY KEY,
                referring_domains INTEGER NOT NULL DEFAULT 0,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            """,
        ],
    ),
    (
        "_indexes",
        [
            "CREATE INDEX IF NOT EXISTS idx_pages_language ON pages (language);",
            "CREATE INDEX IF NOT EXISTS idx_pages_updated_at ON pages (updated_at);",
            "CREATE INDEX IF NOT EXISTS idx_urls_domain ON urls (domain);",
        ],
    ),
]

# Trava para que duas instâncias da API não migrem ao mesmo tempo.
ADVISORY_LOCK_ID = 774_201_001


def _column_exists(cur, table: str, column: str) -> bool:
    cur.execute(
        """
        SELECT 1 FROM information_schema.columns
        WHERE table_name = %s AND column_name = %s
        """,
        (table, column),
    )
    return cur.fetchone() is not None


def _table_exists(cur, table: str) -> bool:
    cur.execute("SELECT to_regclass(%s) IS NOT NULL AS ok", (table,))
    row = cur.fetchone()
    return bool(row and row["ok"])


def _ts_config_exists(cur) -> bool:
    cur.execute("SELECT 1 FROM pg_ts_config WHERE cfgname = 'ainulon'")
    return cur.fetchone() is not None


def _ranked_vector_config(cur) -> str | None:
    cur.execute(
        """
        SELECT generation_expression AS expr
        FROM information_schema.columns
        WHERE table_name = 'pages' AND column_name = 'ranked_vector'
        """
    )
    row = cur.fetchone()
    if row is None:
        return None
    return "ainulon" if "ainulon" in (row["expr"] or "") else "simple"


def detect_features() -> None:
    with connect() as conn:
        with conn.cursor() as cur:
            features["published_at"] = _column_exists(cur, "pages", "published_at")
            vector_config = _ranked_vector_config(cur)
            features["ranked_vector"] = vector_config is not None
            if vector_config is not None:
                # A busca precisa usar a mesma configuração do índice.
                features["ts_config"] = vector_config
            else:
                features["ts_config"] = "ainulon" if _ts_config_exists(cur) else "simple"
            features["authority"] = _table_exists(cur, "url_authority") and _table_exists(
                cur, "domain_authority"
            )
            features["sites"] = _table_exists(cur, "sites")


def ensure_schema() -> None:
    try:
        with connect() as conn:
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("SELECT pg_try_advisory_lock(%s) AS ok", (ADVISORY_LOCK_ID,))
                if not cur.fetchone()["ok"]:
                    log.info("Outra instância está migrando; pulando.")
                else:
                    try:
                        cur.execute("SET lock_timeout = '15s'")
                        for name, statements in STEPS:
                            try:
                                with conn.transaction():
                                    for statement in statements:
                                        cur.execute(statement)
                            except Exception as exc:  # noqa: BLE001
                                log.warning("Migração '%s' falhou: %s", name, exc)

                        config = "ainulon" if _ts_config_exists(cur) else "simple"
                        try:
                            with conn.transaction():
                                cur.execute(ranked_vector_sql(config))
                                cur.execute(RANKED_VECTOR_INDEX_SQL)
                        except Exception as exc:  # noqa: BLE001
                            log.warning("Migração 'ranked_vector' falhou: %s", exc)
                    finally:
                        cur.execute("SELECT pg_advisory_unlock(%s)", (ADVISORY_LOCK_ID,))
    except Exception as exc:  # noqa: BLE001
        log.warning("Não foi possível migrar o banco: %s", exc)

    try:
        detect_features()
    except Exception as exc:  # noqa: BLE001
        log.warning("Não foi possível detectar recursos do banco: %s", exc)

    log.info("Recursos do banco: %s", features)


REFRESH_AUTHORITY_SQL = [
    # Quantos domínios diferentes apontam para cada URL indexada.
    """
    INSERT INTO url_authority (url_id, inbound_links, referring_domains, updated_at)
    SELECT
        target.id,
        COUNT(*),
        COUNT(DISTINCT source.domain),
        NOW()
    FROM links l
    JOIN urls source ON source.id = l.source_url_id
    JOIN urls target ON target.normalized_url = l.target_url
    WHERE source.domain IS NOT NULL
      AND target.domain IS NOT NULL
      AND source.domain <> target.domain
    GROUP BY target.id
    ON CONFLICT (url_id) DO UPDATE SET
        inbound_links = EXCLUDED.inbound_links,
        referring_domains = EXCLUDED.referring_domains,
        updated_at = NOW();
    """,
    # Quantos domínios diferentes apontam para cada domínio.
    """
    INSERT INTO domain_authority (domain, referring_domains, updated_at)
    SELECT
        LOWER(SUBSTRING(l.target_url FROM '^[a-zA-Z]+://([^/:?#]+)')) AS target_domain,
        COUNT(DISTINCT source.domain),
        NOW()
    FROM links l
    JOIN urls source ON source.id = l.source_url_id
    WHERE source.domain IS NOT NULL
      AND LOWER(SUBSTRING(l.target_url FROM '^[a-zA-Z]+://([^/:?#]+)')) IS NOT NULL
      AND LOWER(SUBSTRING(l.target_url FROM '^[a-zA-Z]+://([^/:?#]+)')) <> source.domain
    GROUP BY target_domain
    ON CONFLICT (domain) DO UPDATE SET
        referring_domains = EXCLUDED.referring_domains,
        updated_at = NOW();
    """,
]


CURATED_FILE = Path(__file__).with_name("curated_sites.txt")


def load_curated_domains() -> list[str]:
    if not CURATED_FILE.exists():
        return []
    domains = []
    for line in CURATED_FILE.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip().lower()
        if line and line not in domains:
            domains.append(line)
    return domains


def sync_curated_sites() -> None:
    """Cadastra os sites curados da lista e tira os que saíram dela.

    Sites verificados pelo dono nunca são alterados aqui."""

    if not features.get("sites") or os.getenv("CURATED_SITES", "1") != "1":
        return

    domains = load_curated_domains()
    try:
        with connect() as conn:
            with conn.cursor() as cur:
                for domain in domains:
                    cur.execute(
                        """
                        INSERT INTO sites (domain, token, status)
                        VALUES (%s, %s, 'curated')
                        ON CONFLICT (domain) DO UPDATE SET
                            status = CASE
                                WHEN sites.status = 'verified' THEN sites.status
                                ELSE 'curated'
                            END,
                            updated_at = NOW();
                        """,
                        (domain, secrets.token_hex(16)),
                    )
                cur.execute(
                    """
                    UPDATE sites SET status = 'pending', updated_at = NOW()
                    WHERE status = 'curated' AND NOT (domain = ANY(%s));
                    """,
                    (domains,),
                )
            conn.commit()
        log.info("Sites curados sincronizados: %d", len(domains))
    except Exception as exc:  # noqa: BLE001
        log.warning("Não foi possível sincronizar sites curados: %s", exc)


def refresh_authority() -> None:
    if not features["authority"]:
        return
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SET statement_timeout = '5min'")
            for statement in REFRESH_AUTHORITY_SQL:
                cur.execute(statement)
        conn.commit()


def start_authority_refresher(interval_minutes: float) -> None:
    """Recalcula a autoridade dos links em segundo plano."""

    if interval_minutes <= 0:
        return

    def loop() -> None:
        while True:
            try:
                started = time.monotonic()
                refresh_authority()
                log.info(
                    "Autoridade de links recalculada em %.1fs",
                    time.monotonic() - started,
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("Falha ao recalcular autoridade: %s", exc)
            time.sleep(interval_minutes * 60)

    threading.Thread(target=loop, name="authority-refresher", daemon=True).start()

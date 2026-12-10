-- Ainulon - Search quality v1 (sem acentos, filtros, ranking e autoridade)
-- A API também aplica isto sozinha ao iniciar (api/schema.py).

-- ts_config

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

-- published_at

ALTER TABLE pages ADD COLUMN IF NOT EXISTS published_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_pages_published_at ON pages (published_at);

-- authority

CREATE INDEX IF NOT EXISTS idx_links_target_url ON links (target_url);

CREATE TABLE IF NOT EXISTS url_authority (
    url_id BIGINT PRIMARY KEY REFERENCES urls(id) ON DELETE CASCADE,
    inbound_links INTEGER NOT NULL DEFAULT 0,
    referring_domains INTEGER NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS domain_authority (
    domain TEXT PRIMARY KEY,
    referring_domains INTEGER NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- _indexes

CREATE INDEX IF NOT EXISTS idx_pages_language ON pages (language);

CREATE INDEX IF NOT EXISTS idx_pages_updated_at ON pages (updated_at);

CREATE INDEX IF NOT EXISTS idx_urls_domain ON urls (domain);

-- ranked_vector

ALTER TABLE pages
    ADD COLUMN IF NOT EXISTS ranked_vector TSVECTOR
    GENERATED ALWAYS AS (
        setweight(to_tsvector('ainulon'::regconfig, COALESCE(title, '')), 'A')
        || setweight(to_tsvector('ainulon'::regconfig, COALESCE(description, '')), 'B')
        || setweight(to_tsvector('ainulon'::regconfig, LEFT(COALESCE(content, ''), 200000)), 'D')
    ) STORED;

CREATE INDEX IF NOT EXISTS idx_pages_ranked_vector ON pages USING GIN (ranked_vector);

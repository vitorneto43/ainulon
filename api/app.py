import logging
import os
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, HttpUrl

import ai
from db import connect
from privacy import PrivacyHeadersMiddleware, answer_limiter, search_limiter
from query_parser import parse_query
from schema import ensure_schema, features, start_authority_refresher
from search_engine import MAX_PAGE, SearchOptions, merge_filters, run_search, suggest


logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(_: FastAPI):
    ensure_schema()
    start_authority_refresher(float(os.getenv("AUTHORITY_REFRESH_MINUTES", "60")))
    yield


app = FastAPI(
    title="Ainulon Search API",
    version="0.2.0",
    description="Busca inteligente. Privacidade por princípio.",
    lifespan=lifespan,
)

allowed_origins = [
    origin.strip()
    for origin in os.getenv("ALLOWED_ORIGINS", "*").split(",")
    if origin.strip()
]

app.add_middleware(PrivacyHeadersMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)


class SearchParams(BaseModel):
    q: str = Field(..., min_length=1, max_length=400, description="Termos e operadores")
    limit: int = Field(10, ge=1, le=50)
    page: int = Field(1, ge=1, le=MAX_PAGE)
    lang: str | None = Field(None, max_length=60, description="Idiomas, ex.: pt,en")
    site: str | None = Field(None, max_length=600, description="Domínios, separados por vírgula")
    exclude_site: str | None = Field(None, max_length=600)
    tld: str | None = Field(None, max_length=120, description="Ex.: br,pt")
    after: str | None = Field(None, max_length=10, description="AAAA, AAAA-MM ou AAAA-MM-DD")
    before: str | None = Field(None, max_length=10)
    time: Literal["d", "w", "m", "y"] | None = Field(None, description="Últimas 24h, semana, mês, ano")
    sort: Literal["relevance", "date"] = "relevance"
    per_domain: int = Field(2, ge=0, le=10, description="Máx. resultados por domínio (0 = livre)")
    safe: bool = Field(True, description="Filtra conteúdo adulto")


class AnswerParams(SearchParams):
    limit: int = Field(6, ge=2, le=8)


class IndexRequest(BaseModel):
    url: HttpUrl


def _options(params: SearchParams, excerpt: str = "snippet") -> SearchOptions:
    query = merge_filters(
        parse_query(params.q),
        lang=params.lang,
        site=params.site,
        exclude_site=params.exclude_site,
        tld=params.tld,
        after=params.after,
        before=params.before,
    )
    return SearchOptions(
        query=query,
        limit=params.limit,
        page=params.page,
        sort=params.sort,
        time_range=params.time,
        per_domain=params.per_domain,
        safe=params.safe,
        excerpt=excerpt,
    )


def _applied_filters(options: SearchOptions) -> dict:
    q = options.query
    return {
        "text": q.text,
        "sites": q.sites,
        "exclude_sites": q.exclude_sites,
        "intitle": q.intitle,
        "exclude_intitle": q.exclude_intitle,
        "inurl": q.inurl,
        "exclude_inurl": q.exclude_inurl,
        "langs": q.langs,
        "tlds": q.tlds,
        "after": q.after.isoformat() if q.after else None,
        "before": q.before.isoformat() if q.before else None,
        "time": options.time_range,
        "sort": options.sort,
        "per_domain": options.per_domain,
        "safe": options.safe,
    }


def _search(params: SearchParams, request: Request) -> dict:
    if not search_limiter.allow(request):
        raise HTTPException(429, "Muitas buscas em pouco tempo. Tente de novo em um minuto.")

    options = _options(params)
    with connect() as conn:
        data = run_search(conn, options)

    return {
        "query": params.q.strip(),
        "count": len(data["results"]),
        "page": params.page,
        "limit": params.limit,
        "filters": _applied_filters(options),
        **data,
    }


@app.get("/health")
def health():
    return {
        "status": "ok",
        "service": "ainulon-search-api",
        "version": app.version,
    }


@app.get("/capabilities")
def capabilities():
    return {
        "ai_answers": ai.is_enabled(),
        "features": features,
        "operators": [
            '"frase exata"',
            "-palavra",
            "a OR b",
            "site:",
            "-site:",
            "intitle:",
            "inurl:",
            "lang:",
            "tld:",
            "after:",
            "before:",
        ],
        "params": list(SearchParams.model_fields.keys()),
        "privacy": {
            "cookies": False,
            "query_logging": False,
            "ip_logging": False,
        },
    }


@app.get("/search")
def search_get(params: Annotated[SearchParams, Query()], request: Request):
    return _search(params, request)


@app.post("/search")
def search_post(params: SearchParams, request: Request):
    """Mesma busca, mas a consulta vai no corpo e não aparece em URLs."""
    return _search(params, request)


@app.get("/suggest")
def suggest_titles(
    request: Request,
    q: Annotated[str, Query(min_length=1, max_length=100)],
):
    if not search_limiter.allow(request):
        raise HTTPException(429, "Muitas requisições.")
    with connect() as conn:
        return {"query": q, "suggestions": suggest(conn, q)}


@app.post("/answer")
def answer(params: AnswerParams, request: Request):
    if not ai.is_enabled():
        raise HTTPException(503, "Respostas com IA não estão ativadas neste servidor.")
    if not answer_limiter.allow(request):
        raise HTTPException(429, "Muitas perguntas em pouco tempo. Tente de novo em um minuto.")

    options = _options(params, excerpt="context")
    options.page = 1
    key = ai.cache_key("answer", _applied_filters(options), options.limit)
    cached = ai.cache.get(key)
    if cached is not None:
        return {**cached, "cached": True}

    with connect() as conn:
        data = run_search(conn, options)

    sources = data["results"]
    try:
        text = ai.generate_answer(params.q, sources)
    except ai.AIUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc

    payload = {
        "query": params.q.strip(),
        "answer": text,
        "sources": [
            {
                "n": number,
                "url": source["url"],
                "title": source["title"],
                "domain": source["domain"],
            }
            for number, source in enumerate(sources, start=1)
        ],
        "model": ai.config()["model"],
    }
    ai.cache.set(key, payload)
    return {**payload, "cached": False}


@app.post("/index")
def add_url(payload: IndexRequest, request: Request):
    if not search_limiter.allow(request):
        raise HTTPException(429, "Muitas requisições.")

    url = str(payload.url)

    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO urls (
                    url,
                    normalized_url,
                    status
                )
                VALUES (%s, %s, 'pending')
                ON CONFLICT (normalized_url)
                DO UPDATE SET
                    status = CASE
                        WHEN urls.status = 'indexed'
                        THEN urls.status
                        ELSE 'pending'
                    END
                RETURNING id, status;
                """,
                (
                    url,
                    url,
                ),
            )

            row = cur.fetchone()

        conn.commit()

    return {
        "url": url,
        "id": row["id"],
        "status": row["status"],
    }

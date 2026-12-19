import logging
import os
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, HttpUrl

import ads
import ai
import sites
from db import connect
from privacy import PrivacyHeadersMiddleware, answer_limiter, search_limiter
from query_parser import parse_query
from schema import (
    ensure_schema,
    features,
    load_curated_domains,
    start_authority_refresher,
    sync_curated_sites,
)
from search_engine import MAX_PAGE, SearchOptions, merge_filters, run_search, suggest


logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(_: FastAPI):
    ensure_schema()
    sync_curated_sites()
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
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Content-Type", "Authorization"],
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
    verified: bool | None = Field(
        None, description="Só sites com dono verificado (padrão do servidor se omitido)"
    )


class AnswerParams(SearchParams):
    limit: int = Field(6, ge=2, le=8)


class IndexRequest(BaseModel):
    url: HttpUrl


class SiteRequest(BaseModel):
    domain: str = Field(..., min_length=3, max_length=253)
    sitemap_url: str | None = Field(None, max_length=500)


class VerifyRequest(BaseModel):
    domain: str = Field(..., min_length=3, max_length=253)


SEARCH_VERIFIED_ONLY = os.getenv("SEARCH_VERIFIED_ONLY", "0") == "1"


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
        verified_only=SEARCH_VERIFIED_ONLY if params.verified is None else params.verified,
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
        "verified_only": options.verified_only,
    }


def _search(params: SearchParams, request: Request) -> dict:
    if not search_limiter.allow(request):
        raise HTTPException(429, "Muitas buscas em pouco tempo. Tente de novo em um minuto.")

    options = _options(params)
    try:
        with connect() as conn:
            data = run_search(conn, options)
    except Exception:
        # A JSON answer with the CORS headers (an unhandled error would reach the browser as "Failed to fetch").
        logging.getLogger("ainulon").exception("busca falhou")
        raise HTTPException(503, "A busca demorou demais. Tente de novo ou use mais palavras.")

    # Anúncios patrocinados para as palavras da busca (só na primeira página). Uma falha aqui nunca derruba a busca.
    sponsored: list = []
    if params.page == 1:
        try:
            with connect() as conn:
                sponsored = ads.sponsored_for(conn, params.q)
        except Exception:
            logging.getLogger("ainulon").exception("anúncios falharam")

    return {
        "query": params.q.strip(),
        "sponsored": sponsored,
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
        "sites": features.get("sites", False),
        "curated_sites": len(load_curated_domains()),
        "search_verified_only": SEARCH_VERIFIED_ONLY,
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


def _require_sites() -> None:
    if not features.get("sites"):
        raise HTTPException(503, "Cadastro de sites indisponível no momento.")


@app.post("/sites")
def register_site(payload: SiteRequest, request: Request):
    """Cadastra um site e devolve o código de verificação."""
    if not search_limiter.allow(request):
        raise HTTPException(429, "Muitas requisições.")
    _require_sites()
    try:
        domain = sites.clean_domain(payload.domain)
        sitemap = sites.clean_sitemap(payload.sitemap_url, domain)
    except sites.SiteError as exc:
        raise HTTPException(422, str(exc)) from exc

    with connect() as conn:
        row = sites.register(conn, domain, sitemap)

    return sites.public_view(row, include_token=True)


@app.post("/sites/verify")
def verify_site(payload: VerifyRequest, request: Request):
    """Visita o site e confere a meta tag ou o arquivo de verificação."""
    if not answer_limiter.allow(request):
        raise HTTPException(429, "Muitas tentativas. Aguarde um minuto.")
    _require_sites()
    try:
        domain = sites.clean_domain(payload.domain)
    except sites.SiteError as exc:
        raise HTTPException(422, str(exc)) from exc

    with connect() as conn:
        row = sites.get_site(conn, domain)
    if row is None:
        raise HTTPException(404, "Site não cadastrado. Cadastre primeiro.")

    if row["status"] == "verified":
        return {**sites.public_view(row, include_token=False), "method": None}

    method = sites.check_ownership(domain, row["token"])
    with connect() as conn:
        sites.mark_checked(conn, domain, verified=method is not None)
        row = sites.get_site(conn, domain)

    if method is None:
        detail = sites.public_view(row, include_token=True)
        detail["message"] = (
            "Não encontramos o código no site. Confira a meta tag na página inicial "
            "ou o arquivo de verificação e tente de novo."
        )
        return detail

    return {**sites.public_view(row, include_token=False), "method": method}


@app.get("/sites/{domain}")
def site_status(domain: str, request: Request):
    """Status público de um site (usado também pelo selo)."""
    if not search_limiter.allow(request):
        raise HTTPException(429, "Muitas requisições.")
    _require_sites()
    try:
        domain = sites.clean_domain(domain)
    except sites.SiteError as exc:
        raise HTTPException(422, str(exc)) from exc

    with connect() as conn:
        row = sites.get_site(conn, domain)
    if row is None:
        raise HTTPException(404, "Site não cadastrado.")
    return sites.public_view(row, include_token=True)


@app.post("/index")
def add_url(payload: IndexRequest, request: Request):
    """Pede a indexação de uma página. Só aceita sites com dono verificado."""
    if not search_limiter.allow(request):
        raise HTTPException(429, "Muitas requisições.")
    _require_sites()

    url = str(payload.url)
    host = (payload.url.host or "").lower()

    with connect() as conn:
        domain = sites.verified_site_for(conn, host)
        if domain is None:
            raise HTTPException(
                403,
                "Só sites verificados podem ser indexados. Cadastre o site em ainulon.com/sites.",
            )

        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO urls (url, normalized_url, status, domain, depth, priority)
                VALUES (%s, %s, 'pending', %s, 0, 20)
                ON CONFLICT (normalized_url)
                DO UPDATE SET
                    status = CASE
                        WHEN urls.status IN ('indexed', 'crawling') THEN urls.status
                        ELSE 'pending'
                    END,
                    priority = LEAST(urls.priority, 20)
                RETURNING id, status;
                """,
                (url, url, host),
            )
            row = cur.fetchone()

        conn.commit()

    return {
        "url": url,
        "id": row["id"],
        "status": row["status"],
        "site": domain,
    }


# ---------------------------------------------------------------- Anúncios (venda de espaço)

class SignupRequest(BaseModel):
    email: str = Field(..., max_length=200)
    password: str = Field(..., min_length=1, max_length=200)
    name: str = Field("", max_length=120)


class LoginRequest(BaseModel):
    email: str = Field(..., max_length=200)
    password: str = Field(..., min_length=1, max_length=200)


class AdRequest(BaseModel):
    title: str = Field(..., max_length=200)
    url: str = Field(..., max_length=600)
    description: str = Field("", max_length=400)
    keywords: list[str] | str = Field(default_factory=list)
    active: bool = True


class CheckoutRequest(BaseModel):
    quantity: int = Field(1, ge=1, le=50)


def _ads_call(fn, *args):
    try:
        with connect() as conn:
            return fn(conn, *args)
    except ads.AdsError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


def _me(authorization: str | None) -> int:
    try:
        return ads.read_token(authorization)
    except ads.AdsError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@app.post("/auth/signup")
def auth_signup(payload: SignupRequest, request: Request):
    if not answer_limiter.allow(request):
        raise HTTPException(429, "Muitas tentativas. Aguarde um minuto.")
    return _ads_call(ads.signup, payload.email, payload.password, payload.name)


@app.post("/auth/login")
def auth_login(payload: LoginRequest, request: Request):
    if not answer_limiter.allow(request):
        raise HTTPException(429, "Muitas tentativas. Aguarde um minuto.")
    return _ads_call(ads.login, payload.email, payload.password)


@app.get("/me")
def me(authorization: Annotated[str | None, Header()] = None):
    return _ads_call(ads.account, _me(authorization))


@app.post("/ads")
def create_ad(payload: AdRequest, authorization: Annotated[str | None, Header()] = None):
    return _ads_call(ads.save_ad, _me(authorization), payload.model_dump())


@app.put("/ads/{ad_id}")
def update_ad(ad_id: int, payload: AdRequest, authorization: Annotated[str | None, Header()] = None):
    return _ads_call(ads.save_ad, _me(authorization), payload.model_dump(), ad_id)


@app.delete("/ads/{ad_id}")
def remove_ad(ad_id: int, authorization: Annotated[str | None, Header()] = None):
    return _ads_call(ads.delete_ad, _me(authorization), ad_id)


@app.get("/go/{ad_id}")
def ad_click(ad_id: int):
    """Clique num anúncio: conta o clique (sem guardar quem clicou) e leva ao site."""
    url = _ads_call(ads.click, ad_id)
    if not url:
        raise HTTPException(404, "Anúncio não encontrado.")
    return RedirectResponse(url, status_code=302, headers={"Referrer-Policy": "no-referrer"})


@app.post("/billing/checkout")
def billing_checkout(payload: CheckoutRequest, authorization: Annotated[str | None, Header()] = None):
    return {"url": _ads_call(ads.checkout, _me(authorization), payload.quantity)}


@app.post("/billing/portal")
def billing_portal(authorization: Annotated[str | None, Header()] = None):
    return {"url": _ads_call(ads.portal, _me(authorization))}


@app.post("/billing/webhook")
async def billing_webhook(request: Request, stripe_signature: Annotated[str | None, Header()] = None):
    payload = await request.body()
    try:
        event = ads.verify_webhook(payload, stripe_signature, os.getenv("STRIPE_WEBHOOK_SECRET", ""))
    except ads.AdsError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    _ads_call(ads.handle_event, event)
    return {"received": True}

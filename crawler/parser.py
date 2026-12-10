import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

MAX_LINKS_PER_PAGE = 100


@dataclass
class ParsedPage:
    title: str | None
    description: str | None
    content: str
    canonical_url: str | None
    html_language: str | None
    links: list[tuple[str, str]]
    published_at: datetime | None = None


DATE_META_KEYS = (
    ("property", "article:published_time"),
    ("property", "og:published_time"),
    ("name", "article:published_time"),
    ("itemprop", "datePublished"),
    ("name", "date"),
    ("name", "pubdate"),
    ("name", "publish-date"),
    ("name", "publish_date"),
    ("name", "dc.date"),
    ("name", "dc.date.issued"),
    ("name", "dcterms.created"),
    ("property", "article:modified_time"),
    ("itemprop", "dateModified"),
)

MIN_DATE = datetime(1995, 1, 1, tzinfo=timezone.utc)


def parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None

    raw = value.strip()
    if not raw:
        return None

    raw = raw.replace("Z", "+00:00")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        raw += "T00:00:00+00:00"

    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        match = re.match(r"(\d{4}-\d{2}-\d{2})", raw)
        if not match:
            return None
        try:
            parsed = datetime.fromisoformat(match.group(1) + "T00:00:00+00:00")
        except ValueError:
            return None

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)

    now = datetime.now(timezone.utc)
    if parsed < MIN_DATE or parsed > now + timedelta(days=1):
        return None

    return parsed


def _json_ld_dates(data, found: list[str]) -> None:
    if isinstance(data, dict):
        for key in ("datePublished", "dateCreated", "uploadDate"):
            value = data.get(key)
            if isinstance(value, str):
                found.append(value)
        for value in data.values():
            if isinstance(value, (dict, list)):
                _json_ld_dates(value, found)
    elif isinstance(data, list):
        for item in data:
            _json_ld_dates(item, found)


def extract_published_at(soup: BeautifulSoup) -> datetime | None:
    for attribute, key in DATE_META_KEYS:
        tag = soup.find("meta", attrs={attribute: key})
        if tag:
            parsed = parse_datetime(tag.get("content"))
            if parsed:
                return parsed

    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            data = json.loads(script.string or "")
        except (ValueError, TypeError):
            continue
        found: list[str] = []
        _json_ld_dates(data, found)
        for value in found:
            parsed = parse_datetime(value)
            if parsed:
                return parsed

    time_tag = soup.find("time", attrs={"datetime": True})
    if time_tag:
        return parse_datetime(time_tag.get("datetime"))

    return None


def _meta_content(soup: BeautifulSoup, attribute: str, key: str) -> str | None:
    tag = soup.find("meta", attrs={attribute: key})
    if tag and tag.get("content"):
        value = " ".join(str(tag["content"]).split())
        return value or None
    return None


def is_http_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme in {"http", "https"}


def parse_html(html: str | bytes, base_url: str) -> ParsedPage:
    soup = BeautifulSoup(html, "html.parser")

    title = None
    if soup.title and soup.title.string:
        title = soup.title.string.strip()

    description = None
    description_tag = soup.find(
        "meta",
        attrs={"name": "description"},
    )

    if description_tag:
        description = description_tag.get("content")

    if not description:
        description = _meta_content(
            soup, "property", "og:description"
        ) or _meta_content(soup, "name", "twitter:description")

    if not title:
        title = _meta_content(
            soup, "property", "og:title"
        ) or _meta_content(soup, "name", "twitter:title")

    if not title:
        heading = soup.find("h1")
        if heading:
            title = " ".join(heading.get_text(" ", strip=True).split())[:300] or None

    published_at = extract_published_at(soup)

    canonical_url = None
    canonical = soup.find(
        "link",
        attrs={"rel": "canonical"},
    )

    if canonical and canonical.get("href"):
        canonical_url = urljoin(
            base_url,
            canonical["href"],
        )

    html_language = None

    if soup.html:
        raw_language = soup.html.get("lang")

        if raw_language:
            html_language = (
                raw_language
                .strip()
                .lower()
                .split("-")[0]
            )

    for tag in soup(
        [
            "script",
            "style",
            "noscript",
            "svg",
            "template",
            "iframe",
        ]
    ):
        tag.decompose()

    content = " ".join(
        soup.get_text(
            separator=" ",
            strip=True,
        ).split()
    )

    links: list[tuple[str, str]] = []
    seen: set[str] = set()

    for anchor in soup.find_all("a", href=True):
        if len(links) >= MAX_LINKS_PER_PAGE:
            break

        target = urljoin(
            base_url,
            anchor["href"],
        )

        if not is_http_url(target):
            continue

        target = target.split("#", 1)[0]

        if target in seen:
            continue

        seen.add(target)

        anchor_text = " ".join(
            anchor.get_text(
                separator=" ",
                strip=True,
            ).split()
        )

        links.append(
            (
                target,
                anchor_text,
            )
        )

    return ParsedPage(
        title=title,
        description=description,
        content=content,
        canonical_url=canonical_url,
        html_language=html_language,
        links=links,
        published_at=published_at,
    )
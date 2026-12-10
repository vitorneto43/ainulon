"""Interpreta a consulta digitada pelo usuário.

Operadores aceitos dentro de ``q`` (combináveis entre si):

    "frase exata"        termos precisam aparecer juntos, nesta ordem
    -palavra             exclui resultados com a palavra
    -"frase"             exclui resultados com a frase
    a OR b               qualquer um dos termos
    site:exemplo.com     só resultados deste domínio (e subdomínios)
    -site:exemplo.com    remove este domínio
    intitle:palavra      a palavra precisa estar no título
    inurl:palavra        a palavra precisa estar no endereço
    lang:pt / idioma:pt  idioma da página
    tld:br               domínio de topo (.br, .pt, .com ...)
    after:2025-01-01     a partir desta data (também depois:)
    before:2025-12-31    antes desta data (também antes:)

Tudo o que não for operador vira texto, que o PostgreSQL interpreta com
``websearch_to_tsquery`` (aspas, ``-`` e ``OR`` continuam funcionando).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date


TOKEN_RE = re.compile(
    r"""
    (?P<neg>-)?
    (?:
        (?P<op>[A-Za-zÀ-ÿ]+):(?P<value>"[^"]*"|\S+)
      | "(?P<phrase>[^"]*)"?
      | (?P<word>\S+)
    )
    """,
    re.VERBOSE,
)

OPERATOR_ALIASES = {
    "site": "site",
    "intitle": "intitle",
    "titulo": "intitle",
    "título": "intitle",
    "inurl": "inurl",
    "url": "inurl",
    "lang": "lang",
    "idioma": "lang",
    "language": "lang",
    "tld": "tld",
    "after": "after",
    "depois": "after",
    "desde": "after",
    "before": "before",
    "antes": "before",
    "ate": "before",
    "até": "before",
}

HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*$")
LANG_RE = re.compile(r"^[a-z]{2,3}$")
TLD_RE = re.compile(r"^[a-z]{2,24}$")

MAX_FILTER_VALUES = 10


@dataclass
class ParsedQuery:
    # Texto para websearch_to_tsquery (mantém aspas, -termos e OR).
    text: str = ""
    # Só os termos positivos, sem operadores: usado para bônus de título.
    positive_text: str = ""
    sites: list[str] = field(default_factory=list)
    exclude_sites: list[str] = field(default_factory=list)
    intitle: list[str] = field(default_factory=list)
    exclude_intitle: list[str] = field(default_factory=list)
    inurl: list[str] = field(default_factory=list)
    exclude_inurl: list[str] = field(default_factory=list)
    langs: list[str] = field(default_factory=list)
    tlds: list[str] = field(default_factory=list)
    after: date | None = None
    before: date | None = None
    # Avisos para o usuário (operador com valor inválido etc.).
    warnings: list[str] = field(default_factory=list)

    @property
    def has_text(self) -> bool:
        return bool(self.positive_text.strip())

    @property
    def has_filters(self) -> bool:
        return any(
            (
                self.sites,
                self.intitle,
                self.inurl,
                self.langs,
                self.tlds,
                self.after,
                self.before,
            )
        )


def normalize_host(value: str) -> str | None:
    host = value.strip().lower()
    host = re.sub(r"^[a-z]+://", "", host)
    host = host.split("/")[0].split("?")[0].split("#")[0]
    host = host.split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    host = host.strip(".")
    if not host or len(host) > 253 or not HOST_RE.match(host):
        return None
    return host


def parse_date(value: str, end: bool = False) -> date | None:
    """Aceita AAAA, AAAA-MM ou AAAA-MM-DD (também com / ou DD/MM/AAAA)."""
    raw = value.strip()

    match = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", raw)
    if match:
        day, month, year = (int(g) for g in match.groups())
        try:
            return date(year, month, day)
        except ValueError:
            return None

    match = re.fullmatch(r"(\d{4})(?:[-/](\d{1,2}))?(?:[-/](\d{1,2}))?", raw)
    if not match:
        return None

    year = int(match.group(1))
    month = int(match.group(2)) if match.group(2) else None
    day = int(match.group(3)) if match.group(3) else None

    try:
        if month is None:
            return date(year, 12, 31) if end else date(year, 1, 1)
        if day is None:
            if end:
                next_month = date(year + (month == 12), month % 12 + 1, 1)
                return date.fromordinal(next_month.toordinal() - 1)
            return date(year, month, 1)
        return date(year, month, day)
    except ValueError:
        return None


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] == '"':
        return value[1:-1]
    return value


def _add_unique(target: list[str], value: str) -> None:
    if value and value not in target and len(target) < MAX_FILTER_VALUES:
        target.append(value)


def parse_query(raw: str) -> ParsedQuery:
    parsed = ParsedQuery()
    text_parts: list[str] = []
    positive_parts: list[str] = []

    for match in TOKEN_RE.finditer(raw or ""):
        negative = bool(match.group("neg"))
        op = match.group("op")

        if op is not None:
            key = OPERATOR_ALIASES.get(op.lower())
            value = _unquote(match.group("value")).strip()

            if key is None or not value:
                # Não é operador conhecido (ex.: "c++:", "10:30"): vira texto.
                token = match.group(0)
                text_parts.append(token)
                if not negative:
                    positive_parts.append(token.replace(":", " "))
                continue

            if key == "site":
                host = normalize_host(value)
                if host is None:
                    parsed.warnings.append(f"site inválido: {value}")
                else:
                    _add_unique(
                        parsed.exclude_sites if negative else parsed.sites,
                        host,
                    )
            elif key == "intitle":
                _add_unique(
                    parsed.exclude_intitle if negative else parsed.intitle,
                    value[:100],
                )
            elif key == "inurl":
                _add_unique(
                    parsed.exclude_inurl if negative else parsed.inurl,
                    value[:100],
                )
            elif key == "lang":
                lang = value.lower().split("-")[0]
                if LANG_RE.match(lang):
                    _add_unique(parsed.langs, lang)
                else:
                    parsed.warnings.append(f"idioma inválido: {value}")
            elif key == "tld":
                tld = value.lower().lstrip(".")
                if TLD_RE.match(tld):
                    _add_unique(parsed.tlds, tld)
                else:
                    parsed.warnings.append(f"tld inválido: {value}")
            elif key in {"after", "before"}:
                parsed_date = parse_date(value, end=(key == "before"))
                if parsed_date is None:
                    parsed.warnings.append(f"data inválida: {value}")
                else:
                    setattr(parsed, key, parsed_date)
            continue

        phrase = match.group("phrase")
        if phrase is not None:
            phrase = phrase.strip()
            if not phrase:
                continue
            text_parts.append(f'{"-" if negative else ""}"{phrase}"')
            if not negative:
                positive_parts.append(phrase)
            continue

        word = match.group("word")
        if word is None:
            continue

        if negative:
            if len(word) > 0:
                text_parts.append(f"-{word}")
            continue

        text_parts.append(word)
        if word.upper() != "OR" and re.search(r"\w", word):
            positive_parts.append(word)

    parsed.text = " ".join(text_parts).strip()
    parsed.positive_text = " ".join(positive_parts).strip()
    return parsed

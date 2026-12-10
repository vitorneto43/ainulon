"""Privacidade por princípio, no código.

- Nenhum cookie é criado.
- Nenhuma consulta nem IP é gravado em banco, arquivo ou log
  (o uvicorn roda com ``--no-access-log``).
- O limite de requisições usa um hash do IP com um sal aleatório que só
  existe na memória e muda a cada hora: não dá para voltar ao IP.
- Respostas saem com cabeçalhos que impedem cache e vazamento de referer.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import threading
import time

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request


PRIVACY_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Permissions-Policy": "interest-cohort=(), browsing-topics=()",
    "X-Robots-Tag": "noindex",
}


class PrivacyHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        for name, value in PRIVACY_HEADERS.items():
            response.headers.setdefault(name, value)
        # Garante que nenhum cookie saia, mesmo que algo tente criar um.
        if "set-cookie" in response.headers:
            del response.headers["set-cookie"]
        return response


class RateLimiter:
    """Janela fixa de 1 minuto por cliente anônimo, só em memória."""

    def __init__(self, per_minute: int) -> None:
        self.per_minute = per_minute
        self._counts: dict[str, tuple[int, int]] = {}
        self._lock = threading.Lock()
        self._salt = secrets.token_bytes(32)
        self._salt_hour = int(time.time() // 3600)

    def _client_key(self, request: Request) -> str:
        raw = (
            request.headers.get("cf-connecting-ip")
            or (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
            or (request.client.host if request.client else "")
        )
        hour = int(time.time() // 3600)
        if hour != self._salt_hour:
            self._salt = secrets.token_bytes(32)
            self._salt_hour = hour
        return hashlib.blake2b(raw.encode(), key=self._salt, digest_size=16).hexdigest()

    def allow(self, request: Request) -> bool:
        if self.per_minute <= 0:
            return True
        minute = int(time.time() // 60)
        key = self._client_key(request)
        with self._lock:
            if len(self._counts) > 50_000:
                self._counts = {
                    k: v for k, v in self._counts.items() if v[0] == minute
                }
            window, count = self._counts.get(key, (minute, 0))
            if window != minute:
                window, count = minute, 0
            count += 1
            self._counts[key] = (window, count)
            return count <= self.per_minute


search_limiter = RateLimiter(int(os.getenv("RATE_LIMIT_SEARCH_PER_MIN", "120")))
answer_limiter = RateLimiter(int(os.getenv("RATE_LIMIT_ANSWER_PER_MIN", "20")))

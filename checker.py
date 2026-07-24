"""Асинхронная проверка доступности HTTP(S)-ресурсов."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import time
from dataclasses import dataclass
from typing import Final
from urllib.parse import urlsplit, urlunsplit

import aiohttp
from yarl import URL

ALLOWED_SCHEMES: Final = frozenset({"http", "https"})
REDIRECT_STATUSES: Final = frozenset({301, 302, 303, 307, 308})
MAX_REDIRECTS: Final = 5
DEFAULT_TIMEOUT: Final = 10.0
USER_AGENT: Final = "SiteCheckerBot/1.0 (+https://example.com)"


# --------------------------------------------------------------------------- #
# Ошибки
# --------------------------------------------------------------------------- #
class CheckError(Exception):
    """Базовая ошибка проверки. У каждой есть человекочитаемое сообщение."""


class InvalidUrlError(CheckError):
    """Строка не похожа на корректный http(s)-адрес."""


class DnsError(CheckError):
    """Домен не резолвится."""


class BlockedAddressError(CheckError):
    """Адрес указывает во внутреннюю сеть — запрос блокируется (защита от SSRF)."""


class ConnectionFailedError(CheckError):
    """TCP-соединение не установлено."""


class TlsError(CheckError):
    """Проблема с TLS-сертификатом или рукопожатием."""


class CheckTimeoutError(CheckError):
    """Сервер не ответил за отведённое время."""


class TooManyRedirectsError(CheckError):
    """Превышен лимит перенаправлений."""


# --------------------------------------------------------------------------- #
# Результат
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class CheckResult:
    """Успешный результат проверки: сервер ответил хоть каким-то статусом."""

    requested_url: str
    final_url: str
    status: int
    reason: str
    elapsed: float
    redirects: int
    method: str

    @property
    def is_ok(self) -> bool:
        return 200 <= self.status < 400


# --------------------------------------------------------------------------- #
# Нормализация и валидация
# --------------------------------------------------------------------------- #
def normalize_url(raw: str) -> str:
    """Приводит пользовательский ввод к каноническому http(s)-URL.

    >>> normalize_url("example.com/path")
    'https://example.com/path'
    """
    candidate = raw.strip()
    if not candidate:
        raise InvalidUrlError("Пустая ссылка.")
    if len(candidate) > 2048:
        raise InvalidUrlError("Ссылка слишком длинная.")
    if "://" not in candidate:
        candidate = f"https://{candidate}"

    parts = urlsplit(candidate)
    if parts.scheme not in ALLOWED_SCHEMES:
        raise InvalidUrlError("Поддерживаются только схемы http и https.")
    if parts.username or parts.password:
        raise InvalidUrlError("Ссылки с логином и паролем не принимаются.")

    try:
        host = parts.hostname
        port = parts.port
    except ValueError as exc:  # некорректный порт
        raise InvalidUrlError("Некорректный порт в ссылке.") from exc
    if not host:
        raise InvalidUrlError("В ссылке нет домена.")

    netloc = host if port is None else f"{host}:{port}"
    return urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))


async def ensure_public_host(host: str, port: int) -> None:
    """Резолвит домен и запрещает запросы во внутреннюю сеть."""

    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise DnsError(f"Домен {host} не найден.") from exc

    for info in infos:
        raw_ip = info[4][0].split("%", 1)[0]  # у IPv6 бывает зона: fe80::1%eth0
        ip = ipaddress.ip_address(raw_ip)
        if not ip.is_global:
            raise BlockedAddressError(
                "Адрес ведёт во внутреннюю сеть — такие проверки запрещены."
            )


# --------------------------------------------------------------------------- #
# Проверка
# --------------------------------------------------------------------------- #
async def _probe(
    session: aiohttp.ClientSession,
    method: str,
    url: str,
    timeout: aiohttp.ClientTimeout,
) -> CheckResult:
    """Делает запрос, вручную проходя по цепочке редиректов."""
    current = URL(url)
    redirects = 0
    started = time.perf_counter()

    while True:
        await ensure_public_host(
            current.host or "", current.port or (443 if current.scheme == "https" else 80)
        )
        async with session.request(
            method,
            current,
            timeout=timeout,
            allow_redirects=False,
        ) as response:
            location = response.headers.get("Location")
            if response.status in REDIRECT_STATUSES and location:
                if redirects >= MAX_REDIRECTS:
                    raise TooManyRedirectsError(
                        f"Больше {MAX_REDIRECTS} перенаправлений подряд."
                    )
                current = current.join(URL(location))
                if current.scheme not in ALLOWED_SCHEMES:
                    raise InvalidUrlError("Редирект ведёт на неподдерживаемую схему.")
                redirects += 1
                continue

            return CheckResult(
                requested_url=url,
                final_url=str(current),
                status=response.status,
                reason=response.reason or "",
                elapsed=time.perf_counter() - started,
                redirects=redirects,
                method=method,
            )


async def check_site(
    session: aiohttp.ClientSession,
    raw_url: str,
    *,
    timeout: float = DEFAULT_TIMEOUT,
) -> CheckResult:
    """Проверяет доступность сайта.

    Сначала пробует HEAD, а если сервер
    его не понимает, повторяет запрос методом GET.

    Raises:
        CheckError: любая из подклассов — с готовым текстом для пользователя.
    """
    url = normalize_url(raw_url)
    client_timeout = aiohttp.ClientTimeout(total=timeout)

    try:
        result = await _probe(session, "HEAD", url, client_timeout)
        if result.status in {400, 403, 405, 501} or result.status >= 500:
            # Часть серверов режет HEAD — перепроверяем через GET.
            result = await _probe(session, "GET", url, client_timeout)
        return result
    except asyncio.TimeoutError as exc:
        raise CheckTimeoutError(f"Сервер не ответил за {timeout:.0f} с.") from exc
    except aiohttp.ClientSSLError as exc:
        raise TlsError(f"Проблема с TLS: {exc.__class__.__name__}.") from exc
    except aiohttp.ClientConnectorError as exc:
        raise ConnectionFailedError(f"Не удалось подключиться: {exc.os_error}.") from exc
    except aiohttp.ClientError as exc:
        raise ConnectionFailedError(f"Ошибка запроса: {exc.__class__.__name__}.") from exc

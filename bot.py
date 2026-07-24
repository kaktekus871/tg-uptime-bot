"""Telegram-бот, который проверяет доступность сайта по присланной ссылке."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Awaitable, Callable
from typing import Any

import aiohttp
from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router, html
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.types import Message, TelegramObject

from checker import (
    USER_AGENT,
    BlockedAddressError,
    CheckError,
    CheckResult,
    CheckTimeoutError,
    ConnectionFailedError,
    DnsError,
    InvalidUrlError,
    TlsError,
    TooManyRedirectsError,
    check_site,
)

logger = logging.getLogger(__name__)
router = Router(name="site-checker")

GREETING = (
    "👋 Привет! Пришли мне ссылку — я проверю, отвечает ли сайт.\n\n"
    "Например: <code>example.com</code> или <code>https://example.com/page</code>"
)


# --------------------------------------------------------------------------- #
# Middleware: антифлуд
# --------------------------------------------------------------------------- #
class ThrottleMiddleware(BaseMiddleware):
    """Не чаще одной проверки в `rate` секунд на пользователя."""

    def __init__(self, rate: float = 2.0) -> None:
        self._rate = rate
        self._last_seen: dict[int, float] = {}

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        if user is not None:
            now = time.monotonic()
            if now - self._last_seen.get(user.id, 0.0) < self._rate:
                logger.debug("throttled user_id=%s", user.id)
                return None
            self._last_seen[user.id] = now
        return await handler(event, data)


# --------------------------------------------------------------------------- #
# Форматирование ответа
# --------------------------------------------------------------------------- #
def format_result(result: CheckResult) -> str:
    emoji = {2: "✅", 3: "↪️", 4: "⚠️", 5: "❌"}.get(result.status // 100, "❔")
    verdict = "сайт доступен" if result.is_ok else "сайт отвечает с ошибкой"

    lines = [
        f"{emoji} <b>{verdict.capitalize()}</b>",
        f"Статус: <code>{result.status} {html.quote(result.reason)}</code>",
        f"Время ответа: <code>{result.elapsed * 1000:.0f} мс</code>",
    ]
    if result.redirects:
        lines.append(f"Перенаправлений: <code>{result.redirects}</code>")
        lines.append(f"Конечный адрес: {html.quote(result.final_url)}")
    return "\n".join(lines)


def format_error(error: CheckError) -> str:
    hint = {
        InvalidUrlError: "Проверь формат ссылки.",
        DnsError: "Похоже, домена не существует или он снят с делегирования.",
        BlockedAddressError: "Я проверяю только публичные адреса.",
        ConnectionFailedError: "Сервер не принимает соединение — возможно, он лежит.",
        TlsError: "Сертификат просрочен, самоподписан или не совпадает с доменом.",
        CheckTimeoutError: "Сайт слишком долго думает.",
        TooManyRedirectsError: "Скорее всего, на сайте циклический редирект.",
    }.get(type(error), "")
    text = f"🚫 {html.quote(str(error))}"
    return f"{text}\n<i>{hint}</i>" if hint else text


# --------------------------------------------------------------------------- #
# Хэндлеры
# --------------------------------------------------------------------------- #
@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    await message.answer(GREETING)


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(
        "Отправь ссылку одним сообщением — в ответ придёт HTTP-статус, "
        "время ответа и число перенаправлений.\n\n"
        "Ограничения: только схемы http/https, только публичные адреса, "
        "таймаут 10 секунд."
    )


@router.message(F.text)
async def handle_url(message: Message, http: aiohttp.ClientSession) -> None:
    raw_url = (message.text or "").split()[0]
    status_message = await message.answer("⏳ Проверяю…")

    try:
        result = await check_site(http, raw_url)
    except CheckError as error:
        logger.info("check failed url=%r error=%s", raw_url, error)
        await status_message.edit_text(format_error(error))
        return
    except Exception:  # noqa: BLE001 — не роняем бота из-за одной проверки
        logger.exception("unexpected error url=%r", raw_url)
        await status_message.edit_text("💥 Что-то пошло не так, попробуй ещё раз.")
        return

    await status_message.edit_text(format_result(result))


@router.message()
async def handle_other(message: Message) -> None:
    await message.answer("Я понимаю только текстовые ссылки. Пришли адрес сайта.")


# --------------------------------------------------------------------------- #
# Точка входа
# --------------------------------------------------------------------------- #
async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
    )

    token = os.environ.get("BOT_TOKEN")
    if not token:
        raise SystemExit("Не задана переменная окружения BOT_TOKEN")

    bot = Bot(token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    connector = aiohttp.TCPConnector(limit=50, ttl_dns_cache=60)

    async with aiohttp.ClientSession(
        connector=connector,
        headers={"User-Agent": USER_AGENT},
    ) as http:
        dispatcher = Dispatcher(http=http)  # попадёт в хэндлеры как аргумент `http`
        dispatcher.message.middleware(ThrottleMiddleware(rate=2.0))
        dispatcher.include_router(router)

        await bot.delete_webhook(drop_pending_updates=True)
        try:
            await dispatcher.start_polling(bot)
        finally:
            await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass

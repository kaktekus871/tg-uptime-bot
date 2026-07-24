# Site Checker Bot / Uptime Bot

Telegram-бот, который проверяет доступность сайта по присланной ссылке.

## Запуск

```bash
uv venv && source .venv/bin/activate     # или python -m venv .venv
uv pip install -r requirements.txt
export BOT_TOKEN="токен от @BotFather"   # Windows: set BOT_TOKEN=...
python bot.py
```

## Что делает

* принимает ссылку (`example.com` тоже подойдёт — схема подставится сама);
* сам проходит цепочку редиректов, проверяя каждый хоп;
* отвечает HTTP-статусом, временем ответа и числом перенаправлений;
* блокирует адреса во внутренней сети (защита от SSRF);
* не чаще одной проверки в 2 секунды на пользователя.

## Файлы

| Файл | Назначение |
|---|---|
| `checker.py` | вся логика проверки, ничего не знает о Telegram |
| `bot.py` | хэндлеры, антифлуд, точка входа |
| `tests/` | юнит-тесты без сети |

## Проверки качества

```bash
pytest -q
ruff check .
mypy .
```
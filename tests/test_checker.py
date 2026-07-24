"""Юнит-тесты без сети: только нормализация и защита от SSRF."""

import pytest

from checker import BlockedAddressError, InvalidUrlError, ensure_public_host, normalize_url


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("example.com", "https://example.com/"),
        ("  EXAMPLE.com/path?a=1 ", "https://example.com/path?a=1"),
        ("http://example.com:8080", "http://example.com:8080/"),
        ("https://example.com/x#frag", "https://example.com/x"),
    ],
)
def test_normalize_url(raw: str, expected: str) -> None:
    assert normalize_url(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", "ftp://example.com", "https://user:pw@example.com", "https://"])
def test_normalize_url_rejects(raw: str) -> None:
    with pytest.raises(InvalidUrlError):
        normalize_url(raw)


@pytest.mark.parametrize("host", ["127.0.0.1", "10.0.0.1", "169.254.169.254", "::1"])
@pytest.mark.asyncio
async def test_private_addresses_blocked(host: str) -> None:
    with pytest.raises(BlockedAddressError):
        await ensure_public_host(host, 80)

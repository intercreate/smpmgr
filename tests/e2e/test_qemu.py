import asyncio
from collections.abc import AsyncIterator

import pytest

from tests.e2e.qemu import APPLICATION_READY, SERIAL_RECOVERY_READY, count_banners


@pytest.mark.parametrize(
    "data",
    (
        pytest.param((b"log " + APPLICATION_READY + b" log",), id="whole"),
        pytest.param(
            (b"log " + APPLICATION_READY[:9], APPLICATION_READY[9:] + b" log"), id="split"
        ),
        pytest.param((b"log " + APPLICATION_READY, b" more log"), id="at the end of a read"),
    ),
)
def test_count_banners_counts_each_line_once(data: tuple[bytes, ...]) -> None:
    assert asyncio.run(banners_counted(*data)) == {APPLICATION_READY: 1, SERIAL_RECOVERY_READY: 0}


async def banners_counted(*data: bytes) -> dict[bytes, int]:
    banners: dict[bytes, asyncio.Queue[None]] = {
        APPLICATION_READY: asyncio.Queue(),
        SERIAL_RECOVERY_READY: asyncio.Queue(),
    }
    await count_banners(reads(*data), banners)
    return {banner: printed.qsize() for banner, printed in banners.items()}


async def reads(*data: bytes) -> AsyncIterator[bytes]:
    for chunk in data:
        yield chunk

import asyncio
from pathlib import Path

import pytest

from tests.e2e import test_upgrade
from tests.e2e.qemu import RAM_LOAD, serve
from tests.e2e.test_upgrade import MCUbootSerialRecovery, answer_with, smpmgr_cli

pytestmark = test_upgrade.pytestmark


@pytest.mark.parametrize("option", ["--image", "--slot"])
def test_out_of_range_image_in_serial_recovery_exits_1_without_a_traceback(
    option: str, tmp_path: Path
) -> None:
    """smpmgr#124: one image, no direct upload; this fixture's MCUboot answers `{"rc": 3}`."""

    async def upload() -> str:
        async with serve(RAM_LOAD, tmp_path) as server:
            await server.application_ready()
            await answer_with(MCUbootSerialRecovery(), server)
            result = await smpmgr_cli(
                server.port, "image", "upload", option, "1", str(RAM_LOAD.signed_image)
            )
            assert result.returncode == 1, result.output
            return result.output

    output = asyncio.run(upload())

    assert "Traceback" not in output
    assert "rc=3" in output
    assert "accept --image 1" in output

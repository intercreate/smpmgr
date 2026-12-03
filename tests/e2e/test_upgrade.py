import asyncio
import logging
import platform
import shutil
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Final, NamedTuple

import pytest
from smp.exceptions import SMPException
from smp.image_management import ImageState
from smp.os_management import BootMode
from smpclient import SMPClient
from smpclient.exceptions import SMPClientException
from smpclient.generics import success
from smpclient.mcuboot import IMAGE_TLV, ImageInfo, ImageVersion
from smpclient.requests.image_management import ImageStatesRead
from smpclient.requests.os_management import EchoWrite, ResetWrite
from smpclient.transport.serial import SMPSerialTransport
from typing_extensions import assert_never

import smpmgr
from tests.e2e.images import with_version
from tests.e2e.qemu import RAM_LOAD, SWAP, Firmware, Server, serve

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(platform.system() != "Linux", reason="the UART bridge needs a Linux PTY"),
    pytest.mark.skipif(shutil.which("qemu-system-arm") is None, reason="needs qemu-system-arm"),
]


class ZephyrApplication(NamedTuple):
    pass


class MCUbootSerialRecovery(NamedTuple):
    pass


SMPServer = ZephyrApplication | MCUbootSerialRecovery


class UploadedImageIsNotActive(AssertionError):
    pass


@pytest.mark.parametrize(
    "firmware, smp_server",
    (
        pytest.param(
            SWAP,
            ZephyrApplication(),
            id="swap-zephyr_application",
            marks=pytest.mark.xfail(
                strict=True,
                raises=UploadedImageIsNotActive,
                reason="upgrade --slot 0 never marks the upload on an application's SMP server: "
                "https://github.com/intercreate/smpmgr/issues/116",
            ),
        ),
        pytest.param(RAM_LOAD, ZephyrApplication(), id="ram_load-zephyr_application"),
        pytest.param(RAM_LOAD, MCUbootSerialRecovery(), id="ram_load-mcuboot_serial_recovery"),
    ),
)
def test_upgrade_boots_the_uploaded_image(
    firmware: Firmware, smp_server: SMPServer, tmp_path: Path
) -> None:
    upgrade = tmp_path / "upgrade.signed.bin"
    upgrade.write_bytes(with_version(firmware.signed_image.read_bytes(), ImageVersion(1, 0, 0, 0)))

    if not runs(
        after := asyncio.run(upgrade_and_reboot(firmware, smp_server, upgrade, tmp_path)),
        ImageInfo.load_file(str(upgrade)).get_tlv(IMAGE_TLV.SHA256).value,
    ):
        raise UploadedImageIsNotActive(after)


async def upgrade_and_reboot(
    firmware: Firmware, smp_server: SMPServer, upgrade: Path, workdir: Path
) -> list[ImageState]:
    async with serve(firmware, workdir) as server:
        await server.application_ready()
        assert not runs(
            before := await image_states(server.port),
            ImageInfo.load_file(str(upgrade)).get_tlv(IMAGE_TLV.SHA256).value,
        ), before

        await answer_with(smp_server, server)
        result = await smpmgr_cli(server.port, "upgrade", str(upgrade))
        assert result.returncode == 0, result.output

        await server.application_ready()
        return await image_states(server.port)


async def answer_with(smp_server: SMPServer, server: Server) -> None:
    match smp_server:
        case ZephyrApplication():
            pass
        case MCUbootSerialRecovery():
            async with answering(server.port) as client:
                response = await client.request(ResetWrite(boot_mode=BootMode.BOOTLOADER))
            assert success(response), response
            await server.serial_recovery_ready()
        case _:
            assert_never(smp_server)


async def image_states(port: str) -> list[ImageState]:
    async with answering(port) as client:
        response = await client.request(ImageStatesRead())
    assert success(response), response
    return response.images


def runs(images: list[ImageState], image_hash: bytes) -> bool:
    return any(image.active and image.hash == image_hash for image in images)


READY_PROBE: Final = "smpmgr-e2e-ready"

logger = logging.getLogger(__name__)


@asynccontextmanager
async def answering(port: str) -> AsyncIterator[SMPClient]:
    client = await echoed(port)
    try:
        yield client
    finally:
        await client.disconnect()


async def echoed(port: str, attempts: int = 30) -> SMPClient:
    for attempt in range(attempts):
        client = SMPClient(SMPSerialTransport(), port)
        try:
            await client.connect()
            if success(response := await client.request(EchoWrite(d=READY_PROBE), timeout_s=1.0)):
                return client
            logger.info(f"{port} answered echo attempt {attempt} with {response}")
        except (TimeoutError, SMPClientException, SMPException) as e:
            logger.info(f"{port} did not answer echo attempt {attempt}: {e!r}")
        await client.disconnect()
        await asyncio.sleep(0.1)
    raise TimeoutError(f"{port} never answered an echo")


class CliResult(NamedTuple):
    returncode: int | None
    output: str


async def smpmgr_cli(port: str, *args: str, timeout_s: float = 600.0) -> CliResult:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "smpmgr",
        "--port",
        port,
        "--timeout",
        "30",
        *args,
        cwd=Path(smpmgr.__file__).parents[1],
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    assert process.stdout is not None
    output = asyncio.ensure_future(process.stdout.read())
    try:
        await asyncio.wait_for(process.wait(), timeout_s)
    except TimeoutError:
        if process.returncode is None:
            process.kill()
        await process.wait()
    return CliResult(process.returncode, (await output).decode(errors="replace"))

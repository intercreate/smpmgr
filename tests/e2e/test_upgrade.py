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
from smp.error import MGMT_ERR
from smp.exceptions import SMPException
from smp.image_management import ImageState
from smp.os_management import BootMode
from smpclient import SMPClient
from smpclient.exceptions import SMPClientException
from smpclient.generics import error_v1, success
from smpclient.mcuboot import IMAGE_TLV, ImageInfo, ImageVersion
from smpclient.requests.image_management import ImageStatesRead
from smpclient.requests.os_management import EchoWrite, ResetWrite
from smpclient.transport.serial import SMPSerialTransport
from typing_extensions import assert_never

import smpmgr
from tests.e2e.images import with_version
from tests.e2e.qemu import (
    DIRECT_XIP_WITH_REVERT,
    RAM_LOAD,
    RAM_LOAD_WITH_REVERT,
    RAM_LOAD_WITH_REVERT_DIRECT_UPLOAD,
    SWAP,
    SWAP_2_IMAGES_WITH_SERIAL_RECOVERY,
    SWAP_WITH_SERIAL_RECOVERY,
    Firmware,
    InstalledThroughRecovery,
    Preloaded,
    Server,
    serve,
)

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


class Upgrade(NamedTuple):
    options: tuple[str, ...] = ()
    image: int = 0


class UploadedImageIsNotActive(AssertionError):
    pass


@pytest.mark.parametrize(
    "firmware, smp_server, upgrade",
    (
        pytest.param(SWAP, ZephyrApplication(), Upgrade(), id="swap-zephyr_application"),
        pytest.param(RAM_LOAD, ZephyrApplication(), Upgrade(), id="ram_load-zephyr_application"),
        pytest.param(
            RAM_LOAD, MCUbootSerialRecovery(), Upgrade(), id="ram_load-mcuboot_serial_recovery"
        ),
        pytest.param(
            RAM_LOAD_WITH_REVERT,
            ZephyrApplication(),
            Upgrade(),
            id="ram_load_with_revert-zephyr_application",
        ),
        pytest.param(
            RAM_LOAD_WITH_REVERT,
            MCUbootSerialRecovery(),
            Upgrade(options=("--slot", "2")),
            id="ram_load_with_revert-mcuboot_serial_recovery-slot_2",
        ),
        pytest.param(
            RAM_LOAD_WITH_REVERT_DIRECT_UPLOAD,
            ZephyrApplication(),
            Upgrade(options=("--slot", "2")),
            id="ram_load_with_revert_direct_upload-zephyr_application-slot_2",
        ),
        pytest.param(
            SWAP_WITH_SERIAL_RECOVERY,
            ZephyrApplication(),
            Upgrade(),
            id="swap_with_serial_recovery-zephyr_application",
        ),
        pytest.param(
            SWAP_WITH_SERIAL_RECOVERY,
            MCUbootSerialRecovery(),
            Upgrade(),
            id="swap_with_serial_recovery-mcuboot_serial_recovery",
        ),
        pytest.param(
            SWAP_WITH_SERIAL_RECOVERY,
            MCUbootSerialRecovery(),
            Upgrade(options=("--slot", "2")),
            id="swap_with_serial_recovery-mcuboot_serial_recovery-slot_2",
        ),
        pytest.param(
            SWAP_WITH_SERIAL_RECOVERY,
            MCUbootSerialRecovery(),
            Upgrade(options=("--slot", "1")),
            id="swap_with_serial_recovery-mcuboot_serial_recovery-slot_1",
        ),
        pytest.param(
            SWAP_2_IMAGES_WITH_SERIAL_RECOVERY,
            ZephyrApplication(),
            Upgrade(options=("--slot", "1"), image=1),
            id="swap_2_images_with_serial_recovery-zephyr_application-slot_1",
        ),
        pytest.param(
            SWAP_2_IMAGES_WITH_SERIAL_RECOVERY,
            MCUbootSerialRecovery(),
            Upgrade(options=("--slot", "4"), image=1),
            id="swap_2_images_with_serial_recovery-mcuboot_serial_recovery-slot_4",
        ),
        pytest.param(
            SWAP_2_IMAGES_WITH_SERIAL_RECOVERY,
            MCUbootSerialRecovery(),
            Upgrade(options=("--slot", "3"), image=1),
            id="swap_2_images_with_serial_recovery-mcuboot_serial_recovery-slot_3",
        ),
        pytest.param(
            DIRECT_XIP_WITH_REVERT,
            ZephyrApplication(),
            Upgrade(),
            id="direct_xip_with_revert-zephyr_application",
        ),
        pytest.param(
            DIRECT_XIP_WITH_REVERT,
            MCUbootSerialRecovery(),
            Upgrade(options=("--slot", "2")),
            id="direct_xip_with_revert-mcuboot_serial_recovery-slot_2",
        ),
    ),
)
def test_upgrade_boots_the_uploaded_image(
    firmware: Firmware, smp_server: SMPServer, upgrade: Upgrade, tmp_path: Path
) -> None:
    signed_upgrade = tmp_path / "upgrade.signed.bin"
    signed_upgrade.write_bytes(
        with_version(firmware.signed_image.read_bytes(), ImageVersion(1, 0, 0, 0))
    )

    if not runs(
        after := asyncio.run(
            upgrade_and_reboot(firmware, smp_server, upgrade, signed_upgrade, tmp_path)
        ),
        ImageInfo.load_file(str(signed_upgrade)).get_tlv(IMAGE_TLV.SHA256).value,
        upgrade.image,
    ):
        raise UploadedImageIsNotActive(after)


async def upgrade_and_reboot(
    firmware: Firmware,
    smp_server: SMPServer,
    upgrade: Upgrade,
    signed_upgrade: Path,
    workdir: Path,
) -> list[ImageState]:
    async with serve(firmware, workdir) as server:
        await install(firmware, server)
        await server.application_ready()
        assert not runs(
            before := await image_states(server.port),
            ImageInfo.load_file(str(signed_upgrade)).get_tlv(IMAGE_TLV.SHA256).value,
            upgrade.image,
        ), before

        await answer_with(smp_server, server)
        result = await smpmgr_cli(server.port, "upgrade", *upgrade.options, str(signed_upgrade))
        assert result.returncode == 0, result.output

        await server.application_ready()
        return await image_states(server.port)


async def install(firmware: Firmware, server: Server) -> None:
    match firmware.installation:
        case Preloaded():
            pass
        case InstalledThroughRecovery(recovery_images):
            await server.serial_recovery_ready()
            async with answering(server.port) as client:
                for recovery_image in recovery_images:
                    async for _ in client.upload(
                        firmware.signed_image.read_bytes(),
                        recovery_image,
                        subsequent_timeout_s=SMP_TIMEOUT_S,
                    ):
                        pass
                response = await client.request(ResetWrite())
            assert success(response) or (
                error_v1(response) and response.rc == MGMT_ERR.EOK
            ), response
        case _:
            assert_never(firmware.installation)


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


def runs(states: list[ImageState], image_hash: bytes, image: int) -> bool:
    return any(
        state.active and state.hash == image_hash and (state.image or 0) == image
        for state in states
    )


READY_PROBE: Final = "smpmgr-e2e-ready"
SMP_TIMEOUT_S: Final = 30.0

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
            if success(
                response := await client.request(EchoWrite(d=READY_PROBE), timeout_s=1.0)
            ) or (error_v1(response) and response.rc == MGMT_ERR.ENOTSUP):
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
        str(SMP_TIMEOUT_S),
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

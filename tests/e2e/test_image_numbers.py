"""Every row of `smpmgr.image_numbers.IMAGE_NUMBERS`, observed on the fixture it describes."""

import asyncio
from pathlib import Path
from typing import Final, NamedTuple

import pytest
from smp.image_management import ImageState
from smpclient.mcuboot import IMAGE_TLV, ImageInfo, ImageVersion
from typing_extensions import assert_never

from smpmgr.image_numbers import (
    A_B,
    IMAGE_NUMBERS,
    ImageNumber,
    NotRunning,
    Overwrites,
    ServerConfiguration,
    Slot,
)
from tests.e2e import test_upgrade
from tests.e2e.images import with_version
from tests.e2e.qemu import (
    RAM_LOAD,
    RAM_LOAD_WITH_REVERT_DIRECT_UPLOAD,
    SWAP,
    SWAP_2_IMAGES_WITH_SERIAL_RECOVERY,
    SWAP_2_IMAGES_WITH_SERIAL_RECOVERY_ZEPHYR_4_5_0,
    SWAP_WITH_SERIAL_RECOVERY,
    SWAP_WITH_SERIAL_RECOVERY_NO_IMAGE_STATE_ZEPHYR_4_5_0,
    SWAP_WITH_SERIAL_RECOVERY_ZEPHYR_4_5_0,
    Firmware,
    serve,
)
from tests.e2e.test_upgrade import (
    MCUbootSerialRecovery,
    SMPServer,
    ZephyrApplication,
    answer_with,
    image_states,
    install,
    runs,
    smpmgr_cli,
)

pytestmark = test_upgrade.pytestmark


class Fixture(NamedTuple):
    id: str
    firmware: Firmware
    smp_server: SMPServer


FIXTURES: Final[dict[ServerConfiguration, tuple[Fixture, ...]]] = {
    ServerConfiguration.ZEPHYR_APPLICATION: (Fixture("swap", SWAP, ZephyrApplication()),),
    ServerConfiguration.ZEPHYR_APPLICATION_DIRECT_UPLOAD: (
        Fixture(
            "ram_load_with_revert_direct_upload",
            RAM_LOAD_WITH_REVERT_DIRECT_UPLOAD,
            ZephyrApplication(),
        ),
    ),
    ServerConfiguration.MCUBOOT_SERIAL_RECOVERY: (
        Fixture("ram_load", RAM_LOAD, MCUbootSerialRecovery()),
    ),
    ServerConfiguration.MCUBOOT_SERIAL_RECOVERY_DIRECT_UPLOAD: (
        Fixture("swap", SWAP_WITH_SERIAL_RECOVERY, MCUbootSerialRecovery()),
        Fixture(
            "swap-zephyr_4.5.0", SWAP_WITH_SERIAL_RECOVERY_ZEPHYR_4_5_0, MCUbootSerialRecovery()
        ),
        Fixture(
            "swap_no_image_state-zephyr_4.5.0",
            SWAP_WITH_SERIAL_RECOVERY_NO_IMAGE_STATE_ZEPHYR_4_5_0,
            MCUbootSerialRecovery(),
        ),
    ),
    ServerConfiguration.MCUBOOT_SERIAL_RECOVERY_DIRECT_UPLOAD_2_IMAGES: (
        Fixture("swap_2_images", SWAP_2_IMAGES_WITH_SERIAL_RECOVERY, MCUbootSerialRecovery()),
        Fixture(
            "swap_2_images-zephyr_4.5.0",
            SWAP_2_IMAGES_WITH_SERIAL_RECOVERY_ZEPHYR_4_5_0,
            MCUbootSerialRecovery(),
        ),
    ),
}


A_B_FIXTURES: Final = tuple(
    fixture
    for fixture in FIXTURES[A_B.configuration]
    if fixture.firmware in (SWAP_WITH_SERIAL_RECOVERY, SWAP_WITH_SERIAL_RECOVERY_ZEPHYR_4_5_0)
)


@pytest.mark.parametrize(
    "fixture", [pytest.param(fixture, id=fixture.id) for fixture in A_B_FIXTURES]
)
def test_a_b_upgrade_test_boots_then_reverts(fixture: Fixture, tmp_path: Path) -> None:
    """Image-state builds only: without it, recovery can't mark (see test_upgrade)."""

    signed_upgrade: Final = tmp_path / "upgrade.signed.bin"
    signed_upgrade.write_bytes(
        with_version(fixture.firmware.signed_image.read_bytes(), ImageVersion(1, 0, 0, 0))
    )
    upload: Final = ImageInfo.load_file(str(signed_upgrade)).get_tlv(IMAGE_TLV.SHA256).value

    async def upgrade_then_reset() -> tuple[list[ImageState], list[ImageState], list[ImageState]]:
        async with serve(fixture.firmware, tmp_path) as server:
            await install(fixture.firmware, server)
            await server.application_ready()
            before = await image_states(server.port)
            await answer_with(fixture.smp_server, server)
            result = await smpmgr_cli(
                server.port,
                "upgrade",
                "--image",
                str(A_B.image_number.number),
                str(signed_upgrade),
            )
            assert result.returncode == 0, result.output
            await server.application_ready()
            test_boot = await image_states(server.port)
            assert (result := await smpmgr_cli(server.port, "os", "reset")).returncode == 0, result
            await server.application_ready()
            return before, test_boot, await image_states(server.port)

    before, test_boot, after = asyncio.run(upgrade_then_reset())

    (previous,) = hashes_at(0, 0, before)
    assert runs(before, previous, 0), before
    assert previous != upload, before
    assert runs(test_boot, upload, 0), test_boot
    assert not any(state.confirmed for state in test_boot if state.hash == upload), test_boot
    assert hashes_at(0, 1, test_boot) == {previous}, test_boot
    assert runs(after, previous, 0), after
    assert not runs(after, upload, 0), after


@pytest.mark.parametrize(
    "configuration, fixture",
    [
        pytest.param(configuration, fixture, id=f"{configuration}-{fixture.id}")
        for configuration, fixtures in FIXTURES.items()
        for fixture in fixtures
    ],
)
def test_image_numbers_land_where_the_help_says(
    configuration: ServerConfiguration, fixture: Fixture, tmp_path: Path
) -> None:
    firmware: Final = fixture.firmware

    async def upload(port: str, number: int, build: int) -> bytes:
        signed_upload = tmp_path / f"image_{number}_{build}.signed.bin"
        signed_upload.write_bytes(
            with_version(firmware.signed_image.read_bytes(), ImageVersion(1, 0, 0, build))
        )
        result = await smpmgr_cli(
            port, "image", "upload", "--image", str(number), str(signed_upload)
        )
        assert result.returncode == 0, result.output
        return ImageInfo.load_file(str(signed_upload)).get_tlv(IMAGE_TLV.SHA256).value

    async def upload_each_image_number() -> None:
        async with serve(firmware, tmp_path) as server:
            await install(firmware, server)
            await server.application_ready()
            running = await image_states(server.port)
            await answer_with(fixture.smp_server, server)
            for build, row in enumerate(IMAGE_NUMBERS[configuration].image_numbers, start=1):
                match row.target:
                    case Overwrites() if not overwrites_the_running_image(configuration, row):
                        await upload(server.port, row.number, 100 + build)
                    case Overwrites() | NotRunning() | Slot():
                        pass
                    case _:
                        assert_never(row.target)
                before = await image_states(server.port)
                assert_landed(
                    row,
                    await upload(server.port, row.number, build),
                    before,
                    await image_states(server.port),
                )
                match row.target:
                    case Overwrites(image) if overwrites_the_running_image(configuration, row):
                        assert hashes_at(image, 0, before) == {
                            state.hash
                            for state in running
                            if (state.image or 0) == image and state.active
                        }, (row, running, before)
                    case Overwrites() | NotRunning() | Slot():
                        pass
                    case _:
                        assert_never(row.target)

    asyncio.run(upload_each_image_number())


def overwrites_the_running_image(configuration: ServerConfiguration, row: ImageNumber) -> bool:
    server = IMAGE_NUMBERS[configuration]
    match row.target:
        case Overwrites() as overwrites:
            return server.swap_mode and row == next(
                candidate for candidate in server.image_numbers if candidate.target == overwrites
            )
        case NotRunning() | Slot():
            return False
        case _:
            assert_never(row.target)


def assert_landed(
    row: ImageNumber, upload: bytes, before: list[ImageState], after: list[ImageState]
) -> None:
    landed = locations(upload, after)
    match row.target:
        case NotRunning(image):
            running = {
                state.slot for state in before if (state.image or 0) == image and state.active
            }
            assert landed == {(image, 1 - slot) for slot in running}, (row, before, after)
        case Slot(image, slot):
            assert landed == {(image, slot)}, (row, before, after)
        case Overwrites(image):
            (overwritten,) = hashes_at(image, 0, before)
            assert landed == {(image, 0)}, (row, before, after)
            assert locations(overwritten, before) - {(image, 0)} == locations(overwritten, after), (
                row,
                before,
                after,
            )
        case _:
            assert_never(row.target)


def hashes_at(image: int, slot: int, states: list[ImageState]) -> set[bytes]:
    return {
        state.hash
        for state in states
        if (state.image or 0, state.slot) == (image, slot) and state.hash is not None
    }


def locations(image_hash: bytes, states: list[ImageState]) -> set[tuple[int, int]]:
    return {(state.image or 0, state.slot) for state in states if state.hash == image_hash}

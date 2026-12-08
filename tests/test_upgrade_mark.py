"""Tests for the decision to mark an uploaded image for a test in `upgrade`.

Regression coverage for https://github.com/intercreate/smpmgr/issues/116: with an application's SMP
server and MCUboot in direct-XIP with revert, `upgrade --slot 0` didn't mark the upload, and MCUboot
erased it as faulty.
"""

from enum import Enum, auto, unique
from typing import Final

import pytest
from smp.image_management import ImageState

from smpmgr.image_management import Fatal, Mark, Tolerated, decide_test_mark, unsupported_mark

RUNNING: Final = bytes([0x11] * 32)
UPLOADED: Final = bytes([0x22] * 32)
OTHER: Final = bytes([0x33] * 32)


def app_server_states(*, running_slot: int, uploaded_slot: int) -> list[ImageState]:
    """The image states an application's SMP server reports after an upload."""

    return [
        ImageState(image=0, slot=running_slot, version="1.0.0", hash=RUNNING, active=True),
        ImageState(image=0, slot=uploaded_slot, version="1.0.1", hash=UPLOADED, active=False),
    ]


@unique
class RecoveryReport(Enum):
    """The image states MCUboot's serial recovery reports, by MCUboot version."""

    ACTIVE_PRIMARY = auto()
    """Before v2.5.0, with BOOT_SERIAL_IMG_GRP_IMAGE_STATE: each primary is flagged active."""
    IMAGE_STATE = auto()
    """From v2.5.0 (mcu-tools/mcuboot@16d84e8b), with BOOT_SERIAL_IMG_GRP_IMAGE_STATE."""
    NO_FLAGS = auto()
    """Without BOOT_SERIAL_IMG_GRP_IMAGE_STATE."""


def serial_recovery_states(
    report: RecoveryReport, *, uploaded_image: int, uploaded_slot: int
) -> list[ImageState]:
    """Two images, each with a primary and a secondary; the upload replaced one of the four."""

    return [
        ImageState(
            image=image,
            slot=slot,
            version="1.0.1" if (image, slot) == (uploaded_image, uploaded_slot) else "1.0.0",
            hash=UPLOADED
            if (image, slot) == (uploaded_image, uploaded_slot)
            else bytes([image, slot] * 16),
            bootable=report is not RecoveryReport.NO_FLAGS or None,
            active=report is RecoveryReport.ACTIVE_PRIMARY and slot == 0 or None,
        )
        for image in (0, 1)
        for slot in (0, 1)
    ]


@pytest.mark.parametrize("slot", [0, 1])
@pytest.mark.parametrize("running_slot, uploaded_slot", [(0, 1), (1, 0)])
def test_app_server_marks_upload_whatever_slot(
    slot: int, running_slot: int, uploaded_slot: int
) -> None:
    images = app_server_states(running_slot=running_slot, uploaded_slot=uploaded_slot)

    assert decide_test_mark(images, UPLOADED, slot) is Mark.APPLICATION


@pytest.mark.parametrize("slot", [0, 1])
@pytest.mark.parametrize("running_slot", [0, 1])
def test_app_server_skips_reupload_of_running_image(slot: int, running_slot: int) -> None:
    """Uploading the running image again puts the same hash in the other slot."""

    images = sorted(
        [
            ImageState(image=0, slot=running_slot, version="1.0.0", hash=RUNNING, active=True),
            ImageState(image=0, slot=1 - running_slot, version="1.0.0", hash=RUNNING),
        ],
        key=lambda image: image.slot,
    )

    assert decide_test_mark(images, RUNNING, slot) is Mark.NO


@pytest.mark.parametrize("slot", range(5))
@pytest.mark.parametrize("uploaded_image", [0, 1])
@pytest.mark.parametrize("report", RecoveryReport)
def test_serial_recovery_never_marks_a_primary_upload(
    slot: int, uploaded_image: int, report: RecoveryReport
) -> None:
    images = serial_recovery_states(report, uploaded_image=uploaded_image, uploaded_slot=0)

    assert decide_test_mark(images, UPLOADED, slot) is Mark.NO


@pytest.mark.parametrize(
    "report, expected",
    [
        (RecoveryReport.ACTIVE_PRIMARY, Mark.APPLICATION),
        (RecoveryReport.IMAGE_STATE, Mark.RECOVERY),
        (RecoveryReport.NO_FLAGS, Mark.RECOVERY_WITHOUT_IMAGE_STATE),
    ],
)
@pytest.mark.parametrize("slot", range(5))
@pytest.mark.parametrize("uploaded_image", [0, 1])
def test_serial_recovery_marks_a_secondary_upload(
    slot: int, uploaded_image: int, report: RecoveryReport, expected: Mark
) -> None:
    images = serial_recovery_states(report, uploaded_image=uploaded_image, uploaded_slot=1)

    assert decide_test_mark(images, UPLOADED, slot) is expected


@pytest.mark.parametrize("slot, expected", [(0, Mark.NO), (1, Mark.BY_SLOT)])
def test_upload_not_found_decides_by_slot(slot: int, expected: Mark) -> None:
    images = app_server_states(running_slot=0, uploaded_slot=1)

    assert decide_test_mark(images, OTHER, slot) is expected


@pytest.mark.parametrize("slot, expected", [(0, Mark.NO), (1, Mark.BY_SLOT)])
def test_no_images_decides_by_slot(slot: int, expected: Mark) -> None:
    assert decide_test_mark([], UPLOADED, slot) is expected


@pytest.mark.parametrize("report", [RecoveryReport.ACTIVE_PRIMARY, RecoveryReport.IMAGE_STATE])
def test_unsupported_mark_with_image_state_is_tolerated_in_either_generation(
    report: RecoveryReport,
) -> None:
    """With IMAGE_STATE, plain RAM_LOAD and DIRECT_XIP recovery answer the mark with ENOTSUP."""

    images = serial_recovery_states(report, uploaded_image=0, uploaded_slot=1)

    assert isinstance(
        unsupported_mark(decide_test_mark(images, UPLOADED, 2), UPLOADED, "ENOTSUP"), Tolerated
    )


def test_unsupported_mark_without_image_state_is_fatal_and_names_the_upload() -> None:
    match unsupported_mark(Mark.RECOVERY_WITHOUT_IMAGE_STATE, UPLOADED, "ENOTSUP"):
        case Fatal(message):
            assert f"smpmgr image state-write {UPLOADED.hex()}" in message
            assert "BOOT_SERIAL_IMG_GRP_IMAGE_STATE" in message
        case unexpected:
            pytest.fail(f"{unexpected}")


@pytest.mark.parametrize("mark", [Mark.BY_SLOT, Mark.CONFIRM])
def test_unsupported_mark_by_slot_or_confirm_is_fatal(mark: Mark) -> None:
    assert unsupported_mark(mark, UPLOADED, "ENOTSUP") == Fatal("ENOTSUP")

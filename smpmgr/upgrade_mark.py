"""How `upgrade` decides whether to mark its upload."""

from collections.abc import Sequence
from enum import Enum, auto
from typing import Final, NamedTuple, assert_never

from smp.image_management import ImageState


class Mark(Enum):
    """Whether `upgrade` marks the upload, and why."""

    NO = auto()
    APPLICATION = auto()
    """An image is active: an application, or MCUboot serial recovery before v2.5.0."""
    RECOVERY = auto()
    """No image is active, the upload is in a secondary, and the report has image-state flags."""
    RECOVERY_WITHOUT_IMAGE_STATE = auto()
    """No image is active, the upload is in a secondary, and the report has no flags."""
    BY_SLOT = auto()
    """The upload isn't listed, so --slot decides."""
    CONFIRM = auto()
    """(dangerous) --confirm."""


def decide_test_mark(images: Sequence[ImageState], image_hash: bytes, slot: int) -> Mark:
    """Decide from where the upload landed; `slot` decides only if the upload isn't listed."""

    uploaded: Final = tuple(image for image in images if image.hash == image_hash)

    match any(image.active for image in images), uploaded:
        case _, ():
            return Mark.BY_SLOT if slot != 0 else Mark.NO
        case True, _:
            return Mark.NO if any(image.active for image in uploaded) else Mark.APPLICATION
        case False, _ if not all(image.slot != 0 for image in uploaded):
            return Mark.NO
        case False, _ if any(map(has_image_state_flags, images)):
            return Mark.RECOVERY
        case False, _:
            return Mark.RECOVERY_WITHOUT_IMAGE_STATE
        case _ as unreachable:
            assert_never(unreachable)


def has_image_state_flags(image: ImageState) -> bool:
    return any(
        flag is not None
        for flag in (image.bootable, image.pending, image.confirmed, image.permanent)
    )


class Tolerated(NamedTuple):
    message: str


class Fatal(NamedTuple):
    message: str


def unsupported_mark(mark: Mark, image_hash: bytes, response: str) -> Tolerated | Fatal:
    """What `upgrade` does when the server answers the mark with ENOTSUP."""

    match mark:
        case Mark.APPLICATION | Mark.RECOVERY:
            return Tolerated(
                "The server doesn't support marking images; MCUboot selects by version."
            )
        case Mark.RECOVERY_WITHOUT_IMAGE_STATE:
            return Fatal(
                "The upload is in a secondary slot, but this serial recovery build can't mark it. "
                "It reports no image-state flags, so it was likely built without "
                "BOOT_SERIAL_IMG_GRP_IMAGE_STATE.\n"
                "Swap modes will ignore it; RAM_LOAD and plain DIRECT_XIP boot it by version "
                "after 'smpmgr os reset'.\n"
                "In swap modes, mark it from the application, with the same connection options: "
                f"'smpmgr image state-write {image_hash.hex()}'."
            )
        case Mark.BY_SLOT | Mark.CONFIRM | Mark.NO:
            return Fatal(response)
        case _ as unreachable:
            assert_never(unreachable)

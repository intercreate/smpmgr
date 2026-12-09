"""What SMP servers do with the upload `image` number, as the e2e tests observe it."""

from collections.abc import Mapping
from enum import StrEnum, unique
from typing import Final, NamedTuple, TypeAlias, assert_never


def image_numbers_help() -> str:
    return "\n\n".join(
        (
            "Where each server configuration writes --image N, as smpmgr's QEMU tests observe:",
            *(
                f"[bold]{configuration}[/bold]: "
                + "; ".join(
                    ", ".join(
                        str(row.number) for row in server.image_numbers if row.target == target
                    )
                    + f" → {describe(target)}"
                    for target in dict.fromkeys(row.target for row in server.image_numbers)
                )
                for configuration, server in IMAGE_NUMBERS.items()
            ),
            "[bold red]CAUTION[/bold red]: an upload that overwrites replaces slot 0 and keeps no "
            "copy of the image that was there. In a swap-mode build, that is the image the "
            "application was running.",
            f"For A/B through [bold]{A_B.configuration}[/bold]: upgrade --image "
            f"{A_B.image_number.number} writes {describe(A_B.image_number.target)}. The image in "
            "slot 0 stays until upgrade's test boot, and in a swap-mode build MCUboot reverts to "
            "it at the next reset unless the new image confirms itself.",
        )
    )


@unique
class ServerConfiguration(StrEnum):
    ZEPHYR_APPLICATION = "Zephyr application, 1 image"
    ZEPHYR_APPLICATION_DIRECT_UPLOAD = (
        "Zephyr application, 1 image, CONFIG_MCUMGR_GRP_IMG_DIRECT_UPLOAD"
    )
    MCUBOOT_SERIAL_RECOVERY = "MCUboot serial recovery, 1 image"
    MCUBOOT_SERIAL_RECOVERY_DIRECT_UPLOAD = (
        "MCUboot serial recovery, 1 image, CONFIG_MCUBOOT_SERIAL_DIRECT_IMAGE_UPLOAD"
    )
    MCUBOOT_SERIAL_RECOVERY_DIRECT_UPLOAD_2_IMAGES = (
        "MCUboot serial recovery, 2 images, CONFIG_MCUBOOT_SERIAL_DIRECT_IMAGE_UPLOAD"
    )


class NotRunning(NamedTuple):
    image: int


class Slot(NamedTuple):
    image: int
    slot: int


class Overwrites(NamedTuple):
    image: int


Target: TypeAlias = NotRunning | Slot | Overwrites


class ImageNumber(NamedTuple):
    number: int
    target: Target


class ServerImageNumbers(NamedTuple):
    swap_mode: bool
    image_numbers: tuple[ImageNumber, ...]


IMAGE_NUMBERS: Final[Mapping[ServerConfiguration, ServerImageNumbers]] = {
    ServerConfiguration.ZEPHYR_APPLICATION: ServerImageNumbers(
        swap_mode=True,
        image_numbers=(ImageNumber(0, NotRunning(0)), ImageNumber(1, NotRunning(0))),
    ),
    ServerConfiguration.ZEPHYR_APPLICATION_DIRECT_UPLOAD: ServerImageNumbers(
        swap_mode=False,
        image_numbers=(ImageNumber(0, NotRunning(0)), ImageNumber(2, Slot(0, 1))),
    ),
    ServerConfiguration.MCUBOOT_SERIAL_RECOVERY: ServerImageNumbers(
        swap_mode=False, image_numbers=(ImageNumber(0, Overwrites(0)),)
    ),
    ServerConfiguration.MCUBOOT_SERIAL_RECOVERY_DIRECT_UPLOAD: ServerImageNumbers(
        swap_mode=True,
        image_numbers=(
            ImageNumber(0, Overwrites(0)),
            ImageNumber(1, Overwrites(0)),
            ImageNumber(2, Slot(0, 1)),
        ),
    ),
    ServerConfiguration.MCUBOOT_SERIAL_RECOVERY_DIRECT_UPLOAD_2_IMAGES: ServerImageNumbers(
        swap_mode=True,
        image_numbers=(
            ImageNumber(0, Overwrites(0)),
            ImageNumber(1, Overwrites(0)),
            ImageNumber(2, Slot(0, 1)),
            ImageNumber(3, Overwrites(1)),
            ImageNumber(4, Slot(1, 1)),
        ),
    ),
}


class AB(NamedTuple):
    configuration: ServerConfiguration
    image_number: ImageNumber


A_B: Final = AB(
    ServerConfiguration.MCUBOOT_SERIAL_RECOVERY_DIRECT_UPLOAD, ImageNumber(2, Slot(0, 1))
)


def describe(target: Target) -> str:
    match target:
        case NotRunning(image):
            return f"image {image}, the slot that isn't running"
        case Slot(image, slot):
            return f"image {image}, slot {slot}"
        case Overwrites(image):
            return f"[bold red]overwrites[/bold red] image {image}, slot 0"
        case _:
            assert_never(target)

"""The image subcommand group."""

import asyncio
import logging
from collections.abc import Sequence
from enum import Enum, StrEnum, auto, unique
from io import BufferedReader
from pathlib import Path
from typing import Annotated, Final, NamedTuple, TypeAlias, assert_never, cast

import typer
from rich import print
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)
from smp.error import Err, ErrorV1, ErrorV2
from smp.exceptions import SMPBadStartDelimiter
from smp.image_management import ImageState
from smpclient import SMPClient
from smpclient.exceptions import SMPUploadError
from smpclient.generics import error, success
from smpclient.mcuboot import IMAGE_TLV, ImageInfo, ImageTLVValue, TLVNotFound
from smpclient.requests.image_management import (
    ImageErase,
    ImageSlotInfoRead,
    ImageStatesRead,
    ImageStatesWrite,
)

from smpmgr.common import Options, connect_with_spinner, get_smpclient, smp_request
from smpmgr.image_numbers import image_numbers_help
from smpmgr.image_option import DeprecatedSlotOption, ImageOption, resolve_image_option

logger = logging.getLogger(__name__)


@unique
class ImageFormat(StrEnum):
    MCUBOOT = "mcuboot"
    ANY = "any"


ImageFormatOption: TypeAlias = Annotated[
    ImageFormat,
    typer.Option(
        "--format",
        help="The expected image format for local inspection. "
        "'mcuboot' (default) inspects the image as an MCUboot image before upload. "
        "'any' skips local MCUboot inspection and does not attempt to interpret the file "
        "as an MCUboot image. "
        "This is useful when uploading images that are not in MCUboot format, such as "
        "custom bootloader formats (e.g., NXP's SB3.1). "
        "[bold red]WARNING[/bold red]: When using --format=any, the responsibility for "
        "validating image integrity is placed entirely on the device's bootloader. "
        "If the bootloader does not verify the image, corrupted firmware could be uploaded. "
        "[bold red]Only use --format=any if your bootloader performs its own image integrity "
        "validation.[/bold red]",
    ),
]


IMAGE_HASH_TLVS: Final = (IMAGE_TLV.SHA256, IMAGE_TLV.SHA384, IMAGE_TLV.SHA512)

IMAGE_HASH_TLV_NAMES: Final = "/".join(tlv.name for tlv in IMAGE_HASH_TLVS)


def _get_tlv_or_none(image_info: ImageInfo, tlv: IMAGE_TLV) -> ImageTLVValue | None:
    try:
        return image_info.get_tlv(tlv)
    except TLVNotFound:
        logger.info(f"{tlv.name} not found in image")
        return None


def get_image_hash_tlv(image_info: ImageInfo) -> ImageTLVValue | None:
    return next(filter(None, (_get_tlv_or_none(image_info, tlv) for tlv in IMAGE_HASH_TLVS)), None)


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
    """The upload isn't listed, so --image decides."""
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


app = typer.Typer(name="image", help="The SMP Image Management Group.")


@app.command()
def state_read(ctx: typer.Context) -> None:
    """Request to read the state of FW images on the SMP Server."""

    options = cast(Options, ctx.obj)
    smpclient = get_smpclient(options)

    async def f() -> None:
        await connect_with_spinner(smpclient)

        r = await smp_request(smpclient, ImageStatesRead(), "Waiting for image states...")

        if error(r):
            print(r)
        elif success(r):
            if len(r.images) == 0:
                print("No images on device!")
            for image in r.images:
                print(image)
            if r.splitStatus is not None:
                print(f"splitStatus: {r.splitStatus}")
        else:
            raise Exception("Unreachable")

    asyncio.run(f())


@app.command()
def slot_info(ctx: typer.Context) -> None:
    """Request the images and slots that the application can see."""

    options = cast(Options, ctx.obj)
    smpclient = get_smpclient(options)

    async def f() -> None:
        await connect_with_spinner(smpclient)

        r = await smp_request(smpclient, ImageSlotInfoRead(), "Waiting for slot info...")

        if error(r):
            print(r)
        elif success(r):
            for image in r.images:
                print(image)
        else:
            raise Exception("Unreachable")

    asyncio.run(f())


@app.command()
def state_write(
    ctx: typer.Context,
    hash: Annotated[
        str | None,
        typer.Argument(
            help="Hash of the image to mark for test on next reboot. "
            "MCUboot will temporarily swap to this image on the next reset. "
            "If the image boots successfully, use --confirm (or some other mechanism) to make it "
            "permanent (otherwise it will revert after another reset)."
        ),
    ] = None,
    confirm: Annotated[
        bool,
        typer.Option(
            "--confirm",
            help="Permanently confirm an image (prevent revert/rollback). "
            "Without HASH: confirms the currently running image (safe). "
            "With HASH: confirms a different image without testing (dangerous). "
            "[red]WARNING[/red]: Confirming an untested image can brick your device "
            "if it fails to boot. "
            "Best practice: always test first by marking for test swap, "
            "rebooting to verify the image works, "
            "then confirm the running image with 'smpmgr image state-write --confirm' "
            "(or some other mechanism).",
        ),
    ] = False,
) -> None:
    """Request to write the state of FW images on the SMP Server."""

    options = cast(Options, ctx.obj)
    smpclient = get_smpclient(options)
    hash_bytes = bytes.fromhex(hash) if hash is not None else None

    async def f() -> None:
        await connect_with_spinner(smpclient)

        r = await smp_request(
            smpclient,
            ImageStatesWrite(hash=hash_bytes, confirm=confirm),
            "Waiting for image state write...",
        )

        if error(r):
            print(r)
        elif success(r):
            pass
        else:
            raise Exception("Unreachable")

    asyncio.run(f())


@app.command()
def erase(
    ctx: typer.Context,
    slot: Annotated[
        int,
        typer.Argument(help="Image slot to erase, as displayed by image state-read (0-indexed)"),
    ],
) -> None:
    """Request to erase an image slot on the SMP Server."""

    options = cast(Options, ctx.obj)
    smpclient = get_smpclient(options)

    async def f() -> None:
        await connect_with_spinner(smpclient)

        r = await smp_request(smpclient, ImageErase(slot=slot), "Waiting for image erase...")

        if error(r):
            print(r)
        elif success(r):
            pass
        else:
            raise Exception("Unreachable")

    asyncio.run(f())


async def upload_with_progress_bar(
    smpclient: SMPClient, file: typer.FileBinaryRead | BufferedReader, image: int = 0
) -> None:
    """Animate a progress bar while uploading the FW image."""

    with Progress(
        TextColumn("[bold blue]{task.fields[filename]}", justify="right"),
        BarColumn(),
        "[progress.percentage]{task.percentage:>3.1f}%",
        "•",
        DownloadColumn(),
        "•",
        TransferSpeedColumn(),
        "•",
        TimeRemainingColumn(),
    ) as progress:
        firmware = file.read()
        file.close()
        task = progress.add_task("Uploading", total=len(firmware), filename=file.name, start=True)
        offset: int | None = None
        try:
            async for offset in smpclient.upload(firmware, image=image):
                progress.update(task, completed=offset)
                logger.info(f"Upload {offset=}")
        except SMPUploadError as e:
            progress.stop()
            logger.error(upload_error_reason(e.args[0] if e.args else e))
            if offset is None and image != 0:
                logger.error(
                    "The server refused the first chunk; one possible cause is that it doesn't "
                    f"accept --image {image}."
                )
            raise typer.Exit(code=1)
        except SMPBadStartDelimiter as e:
            progress.stop()
            logger.info(f"Bad start delimiter: {e}")
            logger.error("Got an unexpected response, is the device an SMP server?")
            raise typer.Exit(code=1)
        except OSError as e:
            logger.error(f"Connection to device lost: {e.__class__.__name__} - {e}")
            raise typer.Exit(code=1)


@app.command(epilog=image_numbers_help())
def upload(
    ctx: typer.Context,
    file: Annotated[Path, typer.Argument(help="Path to FW image")],
    image: ImageOption = None,
    slot: DeprecatedSlotOption = None,
    format: ImageFormatOption = ImageFormat.MCUBOOT,
) -> None:
    """Upload a FW image."""

    image_number: Final = resolve_image_option(image, slot)

    match format:
        case ImageFormat.MCUBOOT:
            try:
                image_info = ImageInfo.load_file(str(file))
                logger.info(str(image_info))
            except Exception:
                logger.exception(
                    "Inspection of FW image failed. "
                    "If this is not an MCUboot image, retry with --format=any."
                )
                raise typer.Exit(code=1)
        case ImageFormat.ANY:
            pass
        case _ as unreachable:
            assert_never(unreachable)

    options = cast(Options, ctx.obj)
    smpclient = get_smpclient(options)

    async def f() -> None:
        await connect_with_spinner(smpclient)
        with open(file, "rb") as f:
            await upload_with_progress_bar(smpclient, f, image_number)

    asyncio.run(f())


def upload_error_reason(reason: object) -> str:
    match reason:
        case ErrorV1(rc=rc, rsn=None):
            return f"The server refused the upload: {rc!r}"
        case ErrorV1(rc=rc, rsn=str() as rsn):
            return f"The server refused the upload: {rc!r}: {rsn}"
        case ErrorV2(err=Err(group=group, rc=rc)):
            return f"The server refused the upload: {rc!r} (group {group!r})"
        case _:
            return str(reason)

"""Entry point for the `smpmgr` application."""

import asyncio
import logging
import sys
from importlib.metadata import version as get_version
from pathlib import Path
from typing import Final, cast

import typer
import typer.rich_utils
from rich import print
from smp import error as smperr
from smp.os_management import OS_MGMT_RET_RC
from smpclient.generics import error, error_v1, error_v2, success
from smpclient.mcuboot import ImageInfo, ImageTLVValue
from smpclient.requests.image_management import ImageStatesRead, ImageStatesWrite
from smpclient.requests.os_management import ResetWrite
from typing_extensions import Annotated, assert_never

from smpmgr import (
    enumeration_management,
    file_management,
    image_management,
    os_management,
    shell_management,
    stat_management,
    terminal,
)
from smpmgr.common import (
    DEFAULT_LINE_BUFFERS,
    DEFAULT_LINE_LENGTH,
    Options,
    TransportDefinition,
    connect_with_spinner,
    get_smpclient,
    replace_unencodable_output,
    smp_request,
)
from smpmgr.image_management import (
    IMAGE_HASH_TLV_NAMES,
    Fatal,
    ImageFormat,
    ImageFormatOption,
    Mark,
    Tolerated,
    decide_test_mark,
    get_image_hash_tlv,
    unsupported_mark,
    upload_with_progress_bar,
)
from smpmgr.image_numbers import image_numbers_help
from smpmgr.image_option import DeprecatedSlotOption, ImageOption, resolve_image_option
from smpmgr.logging import LogLevel, setup_logging
from smpmgr.plugins import get_plugins
from smpmgr.user import intercreate

logger = logging.getLogger(__name__)

# Intercept and modify sys.argv to look for plugins
plugins: Final = get_plugins(sys.argv)

HELP_LINES: Final = (
    f"Simple Management Protocol (SMP) Manager Version {get_version('smpmgr')}\n",
    "\n[dim]Copyright (c) 2023-2025 Intercreate, Inc. and Contributors[/dim]\n",
) + (
    (
        "[bold yellow]"
        "\nNOTE: Plugins have been loaded from the following source(s). Ensure that you "
        "trust the files that have been loaded. The developers and contributors of "
        "this application shall not be held liable for any damages, losses, or other "
        "consequences arising from the use or misuse of this application.\n\n"
        "[/bold yellow]",
        "\n".join(f"  - {plugin.path.resolve()}" for plugin in plugins),
    )
    if plugins
    else ()
)

# Override the dimming of the help text
typer.rich_utils.STYLE_HELPTEXT = ""

app: Final = typer.Typer(help="".join(HELP_LINES), rich_markup_mode="rich")
app.add_typer(os_management.app)
app.add_typer(stat_management.app)
app.add_typer(image_management.app)
app.add_typer(file_management.app)
app.add_typer(enumeration_management.app)
app.add_typer(intercreate.app)
app.command()(shell_management.shell)
app.command()(terminal.terminal)

for plugin in plugins:
    app.add_typer(plugin.app)


@app.callback(invoke_without_command=True)
def options(
    ctx: typer.Context,
    ip: str = typer.Option(None, help="The IP address to connect to for UDP transport"),
    port: str = typer.Option(
        None, help="The serial port to connect to, e.g. COM1, /dev/ttyACM0, etc."
    ),
    ble: str = typer.Option(None, help="The Bluetooth address to connect to"),
    timeout: float = typer.Option(
        2.0, help="Transport timeout in seconds; how long to wait for requests"
    ),
    mtu: int
    | None = typer.Option(
        None,
        help=(
            "For UDP transport, the maximum transmission unit."
            " Deprecated for serial transport; use --line-length and --line-buffers instead."
            " Ignored for BLE transport."
        ),
    ),
    baudrate: int
    | None = typer.Option(
        None,
        help=(
            "The baudrate of the serial port to connect to, e.g. 115200."
            " Will default to smpclient upstream value."
        ),
    ),
    line_length: int
    | None = typer.Option(
        None,
        help=(
            "Serial transport line length in bytes."
            " Must match the SMP server configuration."
            f" Default of None will use {DEFAULT_LINE_LENGTH}."
        ),
    ),
    line_buffers: int
    | None = typer.Option(
        None,
        help=(
            "Serial transport line buffer count."
            " Must match the SMP server configuration."
            f" Default of None will use {DEFAULT_LINE_BUFFERS}."
        ),
    ),
    loglevel: LogLevel = typer.Option(None, help="Debug log level"),
    logfile: Path = typer.Option(None, help="Log file path"),
    version: Annotated[bool, typer.Option("--version", help="Show the version and exit.")] = False,
    plugin_path: Path = typer.Option(
        None, help="Path to plugin directory. May be used more than once."
    ),
) -> None:
    replace_unencodable_output()

    if plugin_path:
        raise ValueError(
            "--plugin-path should have been removed from sys.argv by the get_plugins(sys.argv) "
            f"call. This is a bug! {sys.argv=}"
        )
    if version:
        print(get_version('smpmgr'))
        raise typer.Exit()

    setup_logging(loglevel, logfile)

    ctx.obj = Options(
        timeout=timeout,
        transport=TransportDefinition(port=port, ble=ble, ip=ip),
        mtu=mtu,
        baudrate=baudrate,
        line_length=line_length,
        line_buffers=line_buffers,
    )
    logger.info(ctx.obj)

    if ctx.invoked_subcommand is None:
        if loglevel is not None or logfile is not None:
            raise typer.Exit()
        print("A command is required, see [bold]--help[/bold] for available commands.")
        raise typer.Exit()

    # TODO: type of transport is inferred from the argument given (--port, --ble, --usb, etc), but
    # it must be the case that only one is provided.


@app.command(epilog=image_numbers_help())
def upgrade(
    ctx: typer.Context,
    file: Annotated[Path, typer.Argument(help="Path to FW image")],
    image: ImageOption = None,
    slot: DeprecatedSlotOption = None,
    confirm: Annotated[
        bool,
        typer.Option(
            "--confirm",
            help="Permanently confirm the image (prevent revert/rollback). "
            "Without this flag (default): the image is marked for test swap, and MCUboot will "
            "revert to the previous image if the new image fails to boot or is not confirmed. "
            "With this flag: the image is immediately marked as permanent, bypassing MCUboot's "
            "test/revert safety mechanism. "
            "[red]WARNING[/red]: Using --confirm skips the test boot and can brick your device. "
            "[bold]Only use this flag in development scenarios where recovery is possible[/bold], "
            "such as: MCUboot has serial recovery enabled and you have access to the physical "
            "serial interface; JTAG/SWD debug headers are exposed and not locked; "
            "or you have another reliable recovery mechanism. "
            "[red]DO NOT[/red] use --confirm in production or field deployments where physical "
            "access for recovery is not available. "
            "Best practice: always test first by marking for test swap, "
            "rebooting to verify the image works, "
            "then confirm the running image with 'smpmgr image state-write --confirm' "
            "(or some other mechanism).",
        ),
    ] = False,
    format: ImageFormatOption = ImageFormat.MCUBOOT,
) -> None:
    """Upload a FW image, mark it for next boot, and reset the device."""

    image_number: Final = resolve_image_option(image, slot)
    image_hash_tlv: ImageTLVValue | None = None

    match format:
        case ImageFormat.MCUBOOT:
            try:
                image_info = ImageInfo.load_file(str(file))
                logger.info(str(image_info))
            except Exception as e:
                typer.echo(
                    f"Inspection of FW image failed: {e}\n"
                    "If this is not an MCUboot image, retry with --format=any."
                )
                raise typer.Exit(code=1)

            if (image_hash_tlv := get_image_hash_tlv(image_info)) is None:
                typer.echo(
                    f"Could not find an image hash TLV ({IMAGE_HASH_TLV_NAMES}) in image. "
                    "If this is not an MCUboot image, retry with --format=any."
                )
                raise typer.Exit(code=1)
            logger.info(f"Image hash TLV: {image_hash_tlv}")
        case ImageFormat.ANY:
            pass
        case _ as unreachable:
            assert_never(unreachable)

    options = cast(Options, ctx.obj)
    smpclient = get_smpclient(options)

    by_slot: Final = Mark.BY_SLOT if image_number != 0 else Mark.NO

    async def decide_mark() -> Mark:
        if confirm:
            return Mark.CONFIRM
        match format:
            case ImageFormat.MCUBOOT:
                assert image_hash_tlv is not None
                r = await smp_request(smpclient, ImageStatesRead(), "Waiting for image states...")
                if success(r):
                    return decide_test_mark(r.images, image_hash_tlv.value, image_number)
                elif error(r):
                    logger.info(f"No image states, deciding by --image: {r}")
                    return by_slot
                else:
                    assert_never(r)
            case ImageFormat.ANY:
                return by_slot
            case _ as unreachable:
                assert_never(unreachable)

    async def f() -> None:
        image_hash: bytes | None = None
        await connect_with_spinner(smpclient)

        with open(file, "rb") as f:
            await upload_with_progress_bar(smpclient, f, image_number)

        mark: Final = await decide_mark()

        if mark is not Mark.NO:
            match format:
                case ImageFormat.MCUBOOT:
                    assert image_hash_tlv is not None
                    image_hash = image_hash_tlv.value
                case ImageFormat.ANY:
                    r = await smp_request(
                        smpclient, ImageStatesRead(), "Waiting for image states..."
                    )

                    if error(r):
                        print(r)
                        raise typer.Exit(code=1)
                    elif success(r):
                        if len(r.images) == 0:
                            print("No images on device!")
                            raise typer.Exit(code=1)
                        for state in r.images:
                            if state.slot == image_number:
                                image_hash = state.hash
                                break
                        if image_hash is None:
                            print(f"Image with slot {image_number} not found!")
                            raise typer.Exit(code=1)
                    else:
                        assert_never(r)
                case _ as unreachable:
                    assert_never(unreachable)

            image_states_response = await smp_request(
                smpclient,
                ImageStatesWrite(hash=image_hash, confirm=confirm),
                "Marking uploaded image for permanent upgrade..."
                if confirm
                else "Marking uploaded image for test upgrade...",
            )
            if success(image_states_response):
                pass
            elif (
                error_v1(image_states_response)
                and image_states_response.rc == smperr.MGMT_ERR.ENOTSUP
            ):
                match unsupported_mark(mark, image_hash, str(image_states_response)):
                    case Tolerated(message):
                        print(message)
                    case Fatal(message):
                        print(message)
                        raise typer.Exit(code=1)
                    case _ as unreachable_outcome:
                        assert_never(unreachable_outcome)
            elif error(image_states_response):
                print(image_states_response)
                raise typer.Exit(code=1)
            else:
                assert_never(image_states_response)

        reset_response = await smp_request(smpclient, ResetWrite())
        if success(reset_response):
            pass
        elif error(reset_response):
            if error_v1(reset_response):
                if reset_response.rc != smperr.MGMT_ERR.EOK:
                    print(reset_response)
                    raise typer.Exit(code=1)
            elif error_v2(reset_response):
                if reset_response.err.rc != OS_MGMT_RET_RC.OK:
                    print(reset_response)
                    raise typer.Exit(code=1)
            else:
                assert_never(reset_response)
        else:
            assert_never(reset_response)

        print("Upgrade complete.")

        if mark is not Mark.NO:
            print("The device may take a few minutes to boot the new image.")

    asyncio.run(f())


@app.command()
def interactive() -> None:
    """Open the `smpmgr` interactive shell. Type 'exit' or 'quit' to exit."""

    print("".join(HELP_LINES))
    print("Type 'exit' or 'quit' to exit the shell.\n")

    while True:
        args = typer.prompt("smpmgr", prompt_suffix=' >').split()

        if args[0] in {"exit", "quit"}:
            break
        if args[0] == "interactive":
            print("The 'interactive' command cannot be used from within the shell.")
            continue

        try:
            app(args)
        except SystemExit:
            continue

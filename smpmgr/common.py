"""Common CLI helpers from rich, typer, click, etc."""

import asyncio
import io
import logging
import sys
from dataclasses import dataclass, fields
from typing import Final, NamedTuple, Type, TypedDict, TypeVar, assert_never

import typer
from rich import get_console
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn
from serial import SerialException
from smp.exceptions import SMPBadStartDelimiter
from smpclient import SMPClient
from smpclient.generics import SMPRequest, TEr1, TEr2, TRep
from smpclient.transport.ble import SMPBLETransport
from smpclient.transport.serial import BufferParams, SMPSerialTransport
from smpclient.transport.udp import SMPUDPTransport

logger = logging.getLogger(__name__)

TSMPClient = TypeVar(
    "TSMPClient",
    bound=SMPClient,
)


@dataclass(frozen=True)
class TransportDefinition:
    port: str | None
    ble: str | None
    ip: str | None


@dataclass(frozen=True)
class Options:
    timeout: float
    transport: TransportDefinition
    mtu: int | None
    baudrate: int | None
    line_length: int | None
    line_buffers: int | None


DEFAULT_LINE_LENGTH: Final = 128
DEFAULT_LINE_BUFFERS: Final = 2


class SMPSerialTransportKwargs(TypedDict, total=False):
    baudrate: int


def get_custom_smpclient(options: Options, smp_client_cls: Type[TSMPClient]) -> TSMPClient:
    """Return an `SMPClient` subclass to the chosen transport or raise `typer.Exit`."""
    if options.transport.port is not None:
        logger.info(
            f"Initializing SMPClient with the SMPSerialTransport, {options.transport.port=}"
        )
        return smp_client_cls(serial_transport(options), options.transport.port, options.timeout)
    elif options.transport.ble is not None:
        logger.info(f"Initializing SMPClient with the SMPBLETransport, {options.transport.ble=}")
        return smp_client_cls(
            SMPBLETransport(),
            options.transport.ble,
            options.timeout,
        )
    elif options.transport.ip is not None:
        logger.info(f"Initializing SMPClient with the SMPUDPTransport, {options.transport.ip=}")
        if options.mtu is not None:
            return smp_client_cls(
                SMPUDPTransport(mtu=options.mtu), options.transport.ip, options.timeout
            )
        else:
            return smp_client_cls(SMPUDPTransport(), options.transport.ip, options.timeout)
    else:
        typer.echo(
            f"A transport option is required; "
            f"one of [{', '.join(map(lambda x: '--' + x.name, fields(options.transport)))}]."
        )
        typer.echo("See smpmgr --help.")
        raise typer.Exit(code=1)


def serial_transport(options: Options) -> SMPSerialTransport:
    buffer_options: Final = serial_buffer_options(options)
    kwargs: SMPSerialTransportKwargs = (
        {} if options.baudrate is None else {"baudrate": options.baudrate}
    )
    try:
        return SMPSerialTransport(buffer_options.params, **kwargs)
    except ValueError as e:
        raise typer.BadParameter(
            str(e),
            param_hint=(
                *buffer_options.option_names,
                *(() if options.baudrate is None else ("--baudrate",)),
            )
            or None,
        )


class SerialBufferOptions(NamedTuple):
    params: BufferParams
    option_names: tuple[str, ...]


def serial_buffer_options(options: Options) -> SerialBufferOptions:
    match (options.line_length, options.line_buffers, options.mtu):
        case (int(), int(), None):
            return SerialBufferOptions(
                BufferParams(line_length=options.line_length, line_buffers=options.line_buffers),
                ("--line-length", "--line-buffers"),
            )
        case (int(), None, None):
            return SerialBufferOptions(
                BufferParams(line_length=options.line_length, line_buffers=DEFAULT_LINE_BUFFERS),
                ("--line-length",),
            )
        case (None, int(), None):
            return SerialBufferOptions(
                BufferParams(line_length=DEFAULT_LINE_LENGTH, line_buffers=options.line_buffers),
                ("--line-buffers",),
            )
        case (None, None, int()):
            typer.echo(
                typer.style(
                    "Warning: --mtu is deprecated for serial transport."
                    " Use --line-length and --line-buffers instead."
                    f" --mtu {options.mtu} has been applied as"
                    f" --line-length {options.mtu} --line-buffers 1.",
                    fg=typer.colors.YELLOW,
                )
            )
            return SerialBufferOptions(
                BufferParams(line_length=options.mtu, line_buffers=1), ("--mtu",)
            )
        case (None, None, None):
            return SerialBufferOptions(
                BufferParams(line_length=DEFAULT_LINE_LENGTH, line_buffers=DEFAULT_LINE_BUFFERS),
                (),
            )
        case (_, _, int()):
            typer.echo("--mtu cannot be used with --line-length or --line-buffers.")
            raise typer.Exit(code=1)
        case _:
            assert_never((options.line_length, options.line_buffers, options.mtu))  # type: ignore[arg-type] # noqa: E501


def get_smpclient(options: Options) -> SMPClient:
    """Return an `SMPClient` to the chosen transport or raise `typer.Exit`."""
    return get_custom_smpclient(options, SMPClient)


def replace_unencodable_output() -> None:
    """Write `?` for what stdout and stderr cannot encode, rather than raising."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="replace")


def spinner_progress(console: Console) -> Progress:
    """A spinner and description that the console can draw."""
    return Progress(
        SpinnerColumn("line" if console.legacy_windows or console.options.ascii_only else "dots"),
        TextColumn("[progress.description]{task.description}"),
        console=console,
    )


async def connect_with_spinner(smpclient: SMPClient) -> None:
    """Spin while connecting to the SMP Server; raises `typer.Exit` if connection fails."""
    with spinner_progress(get_console()) as progress:
        connect_task_description = f"Connecting to {smpclient._address}..."
        connect_task = progress.add_task(description=connect_task_description, total=None)
        try:
            await smpclient.connect()
            progress.update(
                connect_task, description=f"{connect_task_description} OK", completed=True
            )
            return
        except asyncio.TimeoutError:
            logger.error("Transport error: connection timeout")
        except SerialException as e:
            logger.error(f"Serial transport error: {e.__class__.__name__} - {e}")

        progress.update(
            connect_task, description=f"{connect_task_description} error", completed=True
        )
        raise typer.Exit(code=1)


async def smp_request(
    smpclient: SMPClient,
    request: SMPRequest[TRep, TEr1, TEr2],
    description: str | None = None,
    timeout_s: float | None = None,
) -> TRep | TEr1 | TEr2:
    with spinner_progress(get_console()) as progress:
        description = description or f"Waiting for response to {request.__class__.__name__}..."
        task = progress.add_task(description=description, total=None)
        try:
            r = await smpclient.request(request, timeout_s)
            progress.update(task, description=f"{description} OK", completed=True)
            return r
        except asyncio.TimeoutError:
            progress.update(task, description=f"{description} timeout", completed=True)
            logger.error("Timeout waiting for response")
            raise typer.Exit(code=1)
        except SMPBadStartDelimiter:
            progress.update(task, description=f"{description} SMP error", completed=True)
            logger.error("Is the device an SMP server?")
            raise typer.Exit(code=1)
        except OSError as e:
            progress.update(task, description=f"{description} OS error", completed=True)
            logger.error(f"Connection to device lost: {e.__class__.__name__} - {e}")
            raise typer.Exit(code=1)

import asyncio
import os
import tempfile
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from contextlib import asynccontextmanager, closing, contextmanager
from pathlib import Path
from typing import Final, NamedTuple

FIXTURES: Final = Path(__file__).parent / "fixtures"
APPLICATION_READY: Final = b"smp_sample: build time"
SERIAL_RECOVERY_READY: Final = b"Enter the serial recovery mode"

_QEMU_CORTEX_M0: Final = FIXTURES / "zephyr_4.4.0_smp_server_0eae053d_qemu_cortex_m0_serial"
_MPS2_AN385: Final = FIXTURES / "zephyr_f33aa2bc4a43_smp_server_27c54835_mps2_an385_serial_recovery"
_MPS2_AN385_44465954: Final = (
    FIXTURES / "zephyr_f33aa2bc4a43_smp_server_44465954_mps2_an385_serial_recovery"
)
_MPS2_AN385_ZEPHYR_4_5_0: Final = (
    FIXTURES / "zephyr_4.5.0_smp_server_dfeedb45_mps2_an385_serial_recovery"
)


class Preloaded(NamedTuple):
    pass


class InstalledThroughRecovery(NamedTuple):
    recovery_images: tuple[int, ...]


Installation = Preloaded | InstalledThroughRecovery


class Firmware(NamedTuple):
    board_args: tuple[str, ...]
    signed_image: Path
    installation: Installation


def _loader(file: str, *options: str) -> str:
    return ",".join((f"loader,file={file.replace(',', ',,')}", *options))


def _mps2_an385(*loaders: str) -> tuple[str, ...]:
    return (
        "-cpu",
        "cortex-m3",
        "-machine",
        "mps2-an385",
        "-serial",
        "stdio",
        *(arg for loader in loaders for arg in ("-device", loader)),
    )


SWAP: Final = Firmware(
    board_args=(
        "-cpu",
        "cortex-m0",
        "-machine",
        "microbit",
        "-device",
        _loader(f"{_QEMU_CORTEX_M0}.merged.hex"),
    ),
    signed_image=Path(f"{_QEMU_CORTEX_M0}.signed.bin"),
    installation=Preloaded(),
)

RAM_LOAD: Final = Firmware(
    board_args=_mps2_an385(
        _loader(f"{_MPS2_AN385}.hex"),
        _loader(f"{_MPS2_AN385}.signed.bin", "addr=0x200d0000"),
    ),
    signed_image=Path(f"{_MPS2_AN385}.signed.bin"),
    installation=Preloaded(),
)

RAM_LOAD_WITH_REVERT: Final = Firmware(
    board_args=_mps2_an385(
        _loader(f"{_MPS2_AN385_44465954}_revert.hex"),
        _loader(f"{_MPS2_AN385_44465954}_revert.signed.confirmed.bin", "addr=0x20050000"),
    ),
    signed_image=Path(f"{_MPS2_AN385_44465954}_revert.signed.bin"),
    installation=Preloaded(),
)

RAM_LOAD_WITH_REVERT_DIRECT_UPLOAD: Final = Firmware(
    board_args=_mps2_an385(
        _loader(f"{_MPS2_AN385_44465954}_revert_direct_upload.hex"),
        _loader(
            f"{_MPS2_AN385_44465954}_revert_direct_upload.signed.confirmed.bin", "addr=0x20050000"
        ),
    ),
    signed_image=Path(f"{_MPS2_AN385_44465954}_revert_direct_upload.signed.bin"),
    installation=Preloaded(),
)

DIRECT_XIP_WITH_REVERT: Final = Firmware(
    board_args=_mps2_an385(
        _loader(f"{_MPS2_AN385_44465954}_direct_xip_revert.hex"),
        _loader(
            f"{_MPS2_AN385_44465954}_direct_xip_revert.signed.confirmed.bin", "addr=0x00510000"
        ),
    ),
    signed_image=Path(f"{_MPS2_AN385_44465954}_direct_xip_revert.slot1.signed.bin"),
    installation=Preloaded(),
)

SWAP_WITH_SERIAL_RECOVERY: Final = Firmware(
    board_args=_mps2_an385(_loader(f"{_MPS2_AN385_44465954}_swap.hex")),
    signed_image=Path(f"{_MPS2_AN385_44465954}_swap.signed.bin"),
    installation=InstalledThroughRecovery(recovery_images=(0,)),
)

SWAP_2_IMAGES_WITH_SERIAL_RECOVERY: Final = Firmware(
    board_args=_mps2_an385(_loader(f"{_MPS2_AN385_44465954}_swap_2_images.hex")),
    signed_image=Path(f"{_MPS2_AN385_44465954}_swap_2_images.signed.bin"),
    installation=InstalledThroughRecovery(recovery_images=(0, 3)),
)


SWAP_WITH_SERIAL_RECOVERY_ZEPHYR_4_5_0: Final = Firmware(
    board_args=_mps2_an385(_loader(f"{_MPS2_AN385_ZEPHYR_4_5_0}_swap.hex")),
    signed_image=Path(f"{_MPS2_AN385_ZEPHYR_4_5_0}_swap.signed.bin"),
    installation=InstalledThroughRecovery(recovery_images=(0,)),
)

SWAP_2_IMAGES_WITH_SERIAL_RECOVERY_ZEPHYR_4_5_0: Final = Firmware(
    board_args=_mps2_an385(_loader(f"{_MPS2_AN385_ZEPHYR_4_5_0}_swap_2_images.hex")),
    signed_image=Path(f"{_MPS2_AN385_ZEPHYR_4_5_0}_swap_2_images.signed.bin"),
    installation=InstalledThroughRecovery(recovery_images=(0, 3)),
)

SWAP_WITH_SERIAL_RECOVERY_NO_IMAGE_STATE_ZEPHYR_4_5_0: Final = Firmware(
    board_args=_mps2_an385(_loader(f"{_MPS2_AN385_ZEPHYR_4_5_0}_swap_no_image_state.hex")),
    signed_image=Path(f"{_MPS2_AN385_ZEPHYR_4_5_0}_swap_no_image_state.signed.bin"),
    installation=InstalledThroughRecovery(recovery_images=(0,)),
)


class Server(NamedTuple):
    port: str
    banners: Mapping[bytes, asyncio.Queue[None]]

    async def application_ready(self, timeout_s: float = 60.0) -> None:
        await asyncio.wait_for(self.banners[APPLICATION_READY].get(), timeout_s)

    async def serial_recovery_ready(self, timeout_s: float = 60.0) -> None:
        await asyncio.wait_for(self.banners[SERIAL_RECOVERY_READY].get(), timeout_s)


@asynccontextmanager
async def serve(firmware: Firmware, workdir: Path) -> AsyncIterator[Server]:
    with tempfile.TemporaryDirectory(prefix="smpmgr-e2e-") as sockets:
        uart = Path(sockets) / "uart"
        qemu = await asyncio.create_subprocess_exec(
            "qemu-system-arm",
            "-nographic",
            "-monitor",
            "none",
            "-chardev",
            f"socket,id=smp,path={uart},server=on,wait=on",
            "-serial",
            "chardev:smp",
            *firmware.board_args,
            cwd=workdir,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            async with _bridged(qemu, uart, workdir) as server:
                yield server
        finally:
            await _terminate(qemu)


@asynccontextmanager
async def _bridged(
    qemu: asyncio.subprocess.Process, uart: Path, workdir: Path
) -> AsyncIterator[Server]:
    assert qemu.stdout is not None
    banners: Mapping[bytes, asyncio.Queue[None]] = {
        banner: asyncio.Queue() for banner in (APPLICATION_READY, SERIAL_RECOVERY_READY)
    }
    uart_reader, uart_writer = await _connect(qemu, uart)
    with (
        closing(uart_writer),
        _pty() as (controller, pty_path),
        open(workdir / "console.log", "wb", buffering=0) as console_log,
        open(workdir / "smp_uart.log", "wb", buffering=0) as smp_uart_log,
    ):
        async with _pipes(controller) as (pty_reader, pty_writer):
            pumps = (
                asyncio.ensure_future(
                    count_banners(chunks(qemu.stdout), banners, console_log.write)
                ),
                asyncio.ensure_future(
                    count_banners(
                        chunks(uart_reader), banners, smp_uart_log.write, pty_writer.write
                    )
                ),
                asyncio.ensure_future(_forward(chunks(pty_reader), uart_writer.write)),
            )
            try:
                yield Server(pty_path, banners)
            finally:
                for pump in pumps:
                    pump.cancel()
                if pump_errors := [
                    result
                    for result in await asyncio.gather(*pumps, return_exceptions=True)
                    if isinstance(result, Exception)
                ]:
                    raise ExceptionGroup("the UART bridge failed", pump_errors)


async def chunks(reader: asyncio.StreamReader) -> AsyncIterator[bytes]:
    while data := await reader.read(4096):
        yield data


async def _forward(source: AsyncIterator[bytes], sink: Callable[[bytes], object]) -> None:
    async for data in source:
        sink(data)


async def count_banners(
    source: AsyncIterator[bytes],
    banners: Mapping[bytes, asyncio.Queue[None]],
    *sinks: Callable[[bytes], object],
) -> None:
    previous = b""
    async for data in source:
        for sink in sinks:
            sink(data)
        for banner, printed in banners.items():
            for _ in range(
                (previous[max(0, len(previous) - len(banner) + 1) :] + data).count(banner)
            ):
                printed.put_nowait(None)
        previous = (previous + data)[1 - max(map(len, banners)) :]


async def _connect(
    qemu: asyncio.subprocess.Process, uart: Path, timeout_s: float = 10.0
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    async with asyncio.timeout(timeout_s):
        while qemu.returncode is None:
            try:
                return await asyncio.open_unix_connection(uart)
            except (FileNotFoundError, ConnectionRefusedError):
                await asyncio.sleep(0.05)
    raise ChildProcessError(
        f"qemu-system-arm exited with {qemu.returncode}:\n"
        + (await qemu.communicate())[0].decode(errors="replace")
    )


@contextmanager
def _pty() -> Iterator[tuple[int, str]]:
    import pty
    import tty

    controller, device = pty.openpty()
    tty.setraw(device)
    try:
        yield controller, os.ttyname(device)
    finally:
        os.close(device)


@asynccontextmanager
async def _pipes(
    controller: int,
) -> AsyncIterator[tuple[asyncio.StreamReader, asyncio.WriteTransport]]:
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader()
    read_transport, _ = await loop.connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(reader), open(controller, "rb", buffering=0)
    )
    write_transport, _ = await loop.connect_write_pipe(
        asyncio.Protocol, open(os.dup(controller), "wb", buffering=0)
    )
    try:
        yield reader, write_transport
    finally:
        write_transport.close()
        read_transport.close()


async def _terminate(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        process.terminate()
    try:
        await asyncio.wait_for(process.wait(), timeout=5.0)
    except TimeoutError:
        process.kill()
        await process.wait()

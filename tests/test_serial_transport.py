import warnings

import pytest
from smpclient.transport.serial import SMPSerialTransport
from typer.testing import CliRunner

from smpmgr.common import Options, TransportDefinition, serial_buffer_options
from smpmgr.main import app


def options(line_length: int | None, line_buffers: int | None, mtu: int | None) -> Options:
    return Options(
        timeout=1.0,
        transport=TransportDefinition(port="/dev/null", ble=None, ip=None),
        mtu=mtu,
        baudrate=None,
        line_length=line_length,
        line_buffers=line_buffers,
    )


@pytest.mark.parametrize(
    "line_length, line_buffers, mtu, legacy_line_length, legacy_line_buffers",
    (
        (64, 4, None, 64, 4),
        (512, None, None, 512, 2),
        (None, 8, None, 128, 8),
        (None, None, 300, 300, 1),
        (None, None, None, 128, 2),
    ),
)
def test_buffer_params_size_messages_as_the_deprecated_kwargs_did(
    line_length: int | None,
    line_buffers: int | None,
    mtu: int | None,
    legacy_line_length: int,
    legacy_line_buffers: int,
) -> None:
    """smpmgr 0.20.3 passed `max_smp_encoded_frame_size = line_length * line_buffers`."""

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        legacy = SMPSerialTransport(  # type: ignore[deprecated]
            max_smp_encoded_frame_size=legacy_line_length * legacy_line_buffers,
            line_length=legacy_line_length,
            line_buffers=legacy_line_buffers,
        )
    current = SMPSerialTransport(
        serial_buffer_options(options(line_length, line_buffers, mtu)).params
    )

    assert (current.mtu, current.max_unencoded_size) == (legacy.mtu, legacy.max_unencoded_size)


@pytest.mark.parametrize(
    "arguments, option_name",
    (
        (("--line-length", "4"), "--line-length"),
        (("--line-buffers", "0"), "--line-buffers"),
        (("--mtu", "4"), "--mtu"),
        (("--baudrate", "-5"), "--baudrate"),
    ),
)
def test_unusable_serial_sizing_is_a_usage_error(
    arguments: tuple[str, ...], option_name: str
) -> None:
    result = CliRunner().invoke(app, ["--port", "/dev/null", *arguments, "os", "echo", "hi"])

    assert result.exit_code == 2, result.output
    assert option_name in result.output

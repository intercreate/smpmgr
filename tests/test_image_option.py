"""Tests for `--image` (smpmgr#3) and for rejected uploads (smpmgr#124)."""

import asyncio
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Final, cast

import cbor2
import pytest
import typer
from smp.error import MGMT_ERR
from smp.header import OP, CommandId, Flag, GroupId, Header, Version
from smp.image_management import (
    IMG_MGMT_ERR,
    ImageManagementErrorV1,
    ImageManagementErrorV2,
    ImageUploadWriteResponse,
)
from smpclient import SMPClient
from smpclient.exceptions import SMPUploadError
from typer.testing import CliRunner

from smpmgr.image_management import upload_error_reason, upload_with_progress_bar
from smpmgr.image_option import resolve_image_option
from smpmgr.main import app

runner: Final = CliRunner()


@pytest.mark.parametrize(
    "image, slot, expected",
    [(None, None, 0), (0, None, 0), (2, None, 2)],
)
def test_image_option(image: int | None, slot: int | None, expected: int) -> None:
    assert resolve_image_option(image, slot) == expected


def test_deprecated_slot_option_warns_and_maps_to_image(capsys: pytest.CaptureFixture[str]) -> None:
    assert resolve_image_option(None, 2) == 2
    assert "--slot is deprecated; use --image 2" in capsys.readouterr().out


@pytest.mark.parametrize("command", [("image", "upload"), ("upgrade",)])
def test_help_shows_image_and_hides_slot(command: tuple[str, ...]) -> None:
    result = runner.invoke(app, [*command, "--help"])

    assert result.exit_code == 0, result.output
    assert "--image" in result.output
    assert "--slot" not in result.output


@pytest.mark.parametrize("command", [("image", "upload"), ("upgrade",)])
@pytest.mark.parametrize("image", ["0", "1"])
def test_image_and_slot_together_are_a_usage_error(command: tuple[str, ...], image: str) -> None:
    """`--image 0` is the default value, but giving it is still giving it."""

    result = runner.invoke(app, [*command, "missing.bin", "--image", image, "--slot", "2"])

    assert result.exit_code == 2, result.output
    assert "--slot" in result.output


def upload_reply_header(version: Version, data: dict[str, object]) -> Header:
    return Header(
        op=OP.WRITE_RSP,
        version=version,
        flags=Flag.UNUSED,
        length=len(cbor2.dumps(data, canonical=True)),
        group_id=GroupId.IMAGE_MANAGEMENT,
        sequence=0,
        command_id=CommandId.ImageManagement.UPLOAD,
    )


def error_v1(data: dict[str, object]) -> ImageManagementErrorV1:
    return ImageManagementErrorV1.load(upload_reply_header(Version.V1, data), data)


def error_v2(data: dict[str, object]) -> ImageManagementErrorV2:
    return ImageManagementErrorV2.load(upload_reply_header(Version.V2, data), data)


@pytest.mark.parametrize(
    "reason, expected",
    [
        (error_v1({"rc": MGMT_ERR.EINVAL}), "MGMT_ERR.EINVAL: 3"),
        (error_v1({"rc": MGMT_ERR.ENOENT, "rsn": "no such image"}), "no such image"),
        (
            error_v2({"err": {"group": GroupId.IMAGE_MANAGEMENT, "rc": IMG_MGMT_ERR.NO_FREE_SLOT}}),
            "NO_FREE_SLOT",
        ),
        (f"No offset received: {ImageUploadWriteResponse(rc=3)=}", "rc=3"),
    ],
)
def test_upload_error_reason_names_the_servers_code(reason: object, expected: str) -> None:
    assert expected in upload_error_reason(reason)


class RejectingClient:
    def __init__(self, accepted_offsets: tuple[int, ...], reason: object) -> None:
        self.accepted_offsets: Final = accepted_offsets
        self.reason: Final = reason

    async def upload(self, firmware: bytes, /, *, image: int) -> AsyncIterator[int]:
        for offset in self.accepted_offsets:
            yield offset
        raise SMPUploadError(self.reason)


def upload(tmp_path: Path, client: RejectingClient, image: int = 3) -> None:
    (tmp_path / "image.bin").write_bytes(bytes(64))
    with open(tmp_path / "image.bin", "rb") as file:
        asyncio.run(upload_with_progress_bar(cast(SMPClient, client), file, image))


def test_rejected_first_chunk_exits_1_with_a_hint(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR), pytest.raises(typer.Exit) as exit:
        upload(tmp_path, RejectingClient((), error_v1({"rc": MGMT_ERR.EINVAL})))

    assert exit.value.exit_code == 1
    assert "MGMT_ERR.EINVAL" in caplog.text
    assert "accept --image 3" in caplog.text


@pytest.mark.parametrize("accepted_offsets", [(0,), (32, 64)])
def test_failure_after_upload_starts_exits_1_without_the_image_hint(
    accepted_offsets: tuple[int, ...], tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A first reply of `off=0` still means the server took the `image` number."""

    with caplog.at_level(logging.ERROR), pytest.raises(typer.Exit) as exit:
        upload(tmp_path, RejectingClient(accepted_offsets, "server reported mismatched SHA256"))

    assert exit.value.exit_code == 1
    assert "mismatched SHA256" in caplog.text
    assert "--image" not in caplog.text


def test_rejected_first_chunk_of_the_default_image_exits_1_without_the_image_hint(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """0 is every server's default target, so a refusal has some other cause, e.g. the MTU."""

    with caplog.at_level(logging.ERROR), pytest.raises(typer.Exit) as exit:
        upload(tmp_path, RejectingClient((), error_v1({"rc": MGMT_ERR.EINVAL})), image=0)

    assert exit.value.exit_code == 1
    assert "MGMT_ERR.EINVAL" in caplog.text
    assert "--image" not in caplog.text

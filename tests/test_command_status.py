"""Exercise the CLI and SMP response decoding without opening a connection."""

import asyncio
from dataclasses import replace
from unittest.mock import patch

import cbor2
import pytest
from smp.error import MGMT_ERR
from smp.header import OP, GroupId, Header
from smp.image_management import IMG_MGMT_ERR
from smp.os_management import OS_MGMT_RET_RC
from smpclient import SMPClient
from smpclient.requests.image_management import ImageSlotInfoRead
from smpclient.transport.udp import SMPUDPTransport
from typer.testing import CliRunner, Result

from smpmgr.common import smp_request
from smpmgr.main import app


def invoke(command: str, *responses: dict[str, object]) -> Result:
    replies = iter(responses)

    async def reply(frame: bytes) -> bytes:
        request = Header.loads(frame[: Header.SIZE])
        op = OP.READ_RSP if request.op == OP.READ else OP.WRITE_RSP
        payload = cbor2.dumps(next(replies))
        return bytes(replace(request, op=op, length=len(payload))) + payload

    with patch.object(SMPClient, "connect"), patch.object(
        SMPUDPTransport, "send_and_receive", side_effect=reply
    ):
        return CliRunner().invoke(app, ["--ip", "127.0.0.1", *command.split()])


@pytest.mark.parametrize(
    "command",
    [
        "image slot-info",
        "image state-read",
        "image state-write --confirm",
        "image erase 1",
        "file get-supported-hash-types",
        "file get-hash /test",
        "file read-size /test",
        "enum get-supported-groups",
        "enum get-group-details 1",
        "os echo hello",
        "os reset",
        "shell version",
        "statistics list",
        "statistics get test",
        "statistics smp_svr_stats",
        "statistics fetch-all",
    ],
)
def test_unsupported_command_fails(command: str) -> None:
    result = invoke(command, {"rc": MGMT_ERR.ENOTSUP})

    assert result.exit_code == 1, result.output
    assert "ENOTSUP" in result.output
    assert "SMP error" in result.output
    assert "No statistics groups available" not in result.output


def test_group_error_fails() -> None:
    result = invoke(
        "image slot-info",
        {"err": {"group": GroupId.IMAGE_MANAGEMENT, "rc": IMG_MGMT_ERR.NO_IMAGE}},
    )

    assert result.exit_code == 1, result.output
    assert "NO_IMAGE" in result.output
    assert "Waiting for slot info... OK" not in result.output


@pytest.mark.parametrize("command", ["statistics fetch-all", "statistics fetch-all --verbose"])
def test_fetch_all_keeps_results_on_both_sides_of_a_group_error(command: str) -> None:
    result = invoke(
        command,
        {"stat_list": ["first", "busy", "last"]},
        {"name": "first", "fields": {"received": 4}},
        {"rc": MGMT_ERR.EBUSY},
        {"name": "last", "fields": {"sent": 3}},
    )

    assert result.exit_code == 1, result.output
    assert "received" in result.output
    assert "busy" in result.output and "EBUSY" in result.output
    assert "sent" in result.output


def test_empty_group_list_is_successful() -> None:
    result = invoke("statistics fetch-all", {"stat_list": []})

    assert result.exit_code == 0, result.output
    assert "No statistics groups available" in result.output


def test_request_returns_error_to_callers_with_their_own_policy() -> None:
    client = SMPClient(SMPUDPTransport(), "127.0.0.1")
    request = ImageSlotInfoRead()
    header = replace(request.header, op=OP.READ_RSP)
    payload = cbor2.dumps({"rc": MGMT_ERR.ENOTSUP})
    frame = bytes(replace(header, length=len(payload))) + payload
    with patch.object(SMPUDPTransport, "send_and_receive", return_value=frame):
        response = asyncio.run(smp_request(client, request))

    assert response == request._ErrorV1.loads(frame)


def test_reset_does_not_accept_a_zero_status_for_another_group() -> None:
    result = invoke("os reset", {"err": {"group": GroupId.IMAGE_MANAGEMENT, "rc": 0}})

    assert result.exit_code == 1, result.output
    assert "SMP error" in result.output


@pytest.mark.parametrize("command", ["image state-write --confirm", "image erase 1"])
def test_writes_accept_explicit_success(command: str) -> None:
    result = invoke(command, {"rc": MGMT_ERR.EOK})

    assert result.exit_code == 0, result.output


def test_status_alone_cannot_supply_required_slot_info() -> None:
    result = invoke("image slot-info", {"rc": MGMT_ERR.EOK})

    assert result.exit_code == 1, result.output
    assert "Waiting for slot info... OK" not in result.output


@pytest.mark.parametrize(
    "response",
    [{}, {"rc": MGMT_ERR.EOK}, {"err": {"group": GroupId.OS_MANAGEMENT, "rc": OS_MGMT_RET_RC.OK}}],
)
def test_reset_accepts_success_status(response: dict[str, object]) -> None:
    result = invoke("os reset", response)

    assert result.exit_code == 0, result.output
    assert "Waiting for response to ResetWrite... OK" in result.output

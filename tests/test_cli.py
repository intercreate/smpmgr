from importlib.metadata import version
from pathlib import Path
from typing import NoReturn

import pytest
from typer.testing import CliRunner

from smpmgr.main import app

runner = CliRunner()


def test_root_help_builds_complete_command_tree() -> None:
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == 0, result.output
    assert "Simple Management Protocol" in result.output
    for command in ("upgrade", "os", "image", "file", "enum"):
        assert command in result.output


def test_nested_help_builds_commands() -> None:
    result = runner.invoke(app, ["os", "--help"])

    assert result.exit_code == 0, result.output
    assert "echo" in result.output
    assert "reset" in result.output


@pytest.mark.parametrize("command", [["upgrade"], ["image", "state-write"]])
def test_confirm_help_forbids_confirming_through_serial_recovery(command: list[str]) -> None:
    result = runner.invoke(app, [*command, "--help"], terminal_width=400)

    assert result.exit_code == 0, result.output
    assert (
        "Never confirm through MCUboot serial recovery: "
        "the new image should confirm itself after it boots."
    ) in " ".join(result.output.replace("│", " ").split())


def test_version_reports_installed_package_version() -> None:
    result = runner.invoke(app, ["--version"])

    assert result.exit_code == 0, result.output
    assert result.output.strip() == version("smpmgr")


def test_root_without_command_requests_command() -> None:
    result = runner.invoke(app, [])

    assert result.exit_code == 0, result.output
    assert "A command is required" in result.output


@pytest.mark.parametrize(
    "transport",
    [("--port", "/dev/ttyACM0"), ("--ip", "127.0.0.1")],
)
def test_global_options_parse_without_running_command(transport: tuple[str, str]) -> None:
    result = runner.invoke(
        app,
        [*transport, "--timeout", "3.5", "--loglevel", "INFO"],
    )

    assert result.exit_code == 0, result.output


def refuse_to_connect(options: object) -> NoReturn:
    raise AssertionError(f"upgrade connected with {options}")


@pytest.mark.parametrize(
    "format_option, exit_code",
    [(["--format", "any"], 2), ([], 1)],
    ids=["format_any_is_a_usage_error", "uninspectable_image"],
)
@pytest.mark.parametrize("slot, slot_option", [(0, ""), (1, " --slot 1")])
def test_upgrade_points_an_image_it_cannot_inspect_at_upload_then_reset(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    format_option: list[str],
    exit_code: int,
    slot: int,
    slot_option: str,
) -> None:
    monkeypatch.setattr("smpmgr.main.get_smpclient", refuse_to_connect)
    (image := tmp_path / "image.sb3").write_bytes(b"not an MCUboot image")

    result = runner.invoke(
        app,
        ["--port", "/dev/ttyACM0", "upgrade", "--slot", str(slot), *format_option, str(image)],
    )

    assert result.exit_code == exit_code, result.output
    assert (
        f"'smpmgr image upload --format any{slot_option} {image}', then 'smpmgr os reset'"
        in " ".join(result.output.replace("│", " ").split())
    ), result.output


def test_cp1252_output_replaces_what_it_cannot_encode() -> None:
    result = CliRunner(charset="cp1252").invoke(app, ["--port", "/dev/☃", "os", "echo", "hi"])

    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 1
    assert "Connecting to /dev/?..." in result.output

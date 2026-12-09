"""Tests for loading plugins with `get_plugins`.

Regression coverage for https://github.com/intercreate/smpmgr/issues/130: a plugin that defines a
generic SMP error such as `smperr.ErrorV2[...]` crashed pydantic with `KeyError: '<module>'`.
"""

import subprocess
import sys
from collections.abc import Iterator
from importlib import import_module
from pathlib import Path
from textwrap import dedent
from types import ModuleType
from typing import Final

import cbor2
import pytest
from smp import header as smpheader

from smpmgr.plugins import Plugin, get_plugins

REPO_PLUGINS: Final = Path(__file__).parent.parent / "plugins"

GENERIC_ERROR_PLUGIN: Final = dedent(
    """
    from enum import IntEnum, unique

    import smp.error as smperr
    import typer

    app = typer.Typer(name="tmp")


    @unique
    class TMP_RET_RC(IntEnum):
        OK = 0
        NOT_OK = 1


    class TmpErrorV2(smperr.ErrorV2[TMP_RET_RC]):
        _GROUP_ID = 90
    """
)

ERROR_PAYLOAD: Final = cbor2.dumps({"err": {"group": 90, "rc": 1}})


@pytest.fixture(autouse=True)
def unload_plugin_modules() -> Iterator[None]:
    yield
    for name in tuple(name for name in sys.modules if name.startswith("smpmgr_plugin_")):
        del sys.modules[name]


def plugin_module(plugin: Plugin) -> ModuleType:
    return next(
        module
        for module in tuple(sys.modules.values())
        if getattr(module, "__file__", None) == str(plugin.path)
    )


def write_generic_error_plugin(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    plugin_file: Final = directory / "tmp_group.py"
    plugin_file.write_text(GENERIC_ERROR_PLUGIN)
    return plugin_file


def test_loads_repo_plugins() -> None:
    plugins: Final = get_plugins(["smpmgr", f"--plugin-path={REPO_PLUGINS}"])

    assert tuple(plugin.app.info.name for plugin in plugins) == ("example",)


def test_loads_repo_plugins_from_two_paths() -> None:
    plugins: Final = get_plugins(
        ["smpmgr", f"--plugin-path={REPO_PLUGINS}", f"--plugin-path={REPO_PLUGINS / 'another'}"]
    )

    assert {plugin.app.info.name for plugin in plugins} == {"another", "example"}


def test_plugin_generic_error_builds_error_model(tmp_path: Path) -> None:
    write_generic_error_plugin(tmp_path)

    (plugin,) = get_plugins(["smpmgr", f"--plugin-path={tmp_path}"])
    module: Final = plugin_module(plugin)
    error: Final = module.TmpErrorV2.loads(
        smpheader.Header(
            op=smpheader.OP.WRITE_RSP,
            version=smpheader.Version.V2,
            flags=smpheader.Flag(0),
            length=len(ERROR_PAYLOAD),
            group_id=90,
            sequence=0,
            command_id=0,
        ).BYTES
        + ERROR_PAYLOAD
    )

    assert error.err.rc is module.TMP_RET_RC.NOT_OK
    assert import_module(module.TmpErrorV2.__module__) is module


def test_repo_plugin_error_module_is_importable() -> None:
    (plugin,) = get_plugins(["smpmgr", f"--plugin-path={REPO_PLUGINS}"])
    module: Final = plugin_module(plugin)

    assert import_module(module.ExampleErrorV2.__module__) is module


def test_plugin_does_not_shadow_top_level_module(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_generic_error_plugin(tmp_path)
    unrelated_module: Final = ModuleType("tmp_group")
    monkeypatch.setitem(sys.modules, "tmp_group", unrelated_module)

    (plugin,) = get_plugins(["smpmgr", f"--plugin-path={tmp_path}"])

    assert sys.modules["tmp_group"] is unrelated_module
    assert plugin_module(plugin).__name__ != "tmp_group"


def test_same_file_name_in_two_paths_loads_both(tmp_path: Path) -> None:
    first: Final = write_generic_error_plugin(tmp_path / "first")
    second: Final = write_generic_error_plugin(tmp_path / "second")

    plugins: Final = get_plugins(
        ["smpmgr", f"--plugin-path={first.parent}", f"--plugin-path={second.parent}"]
    )
    modules: Final = tuple(plugin_module(plugin) for plugin in plugins)

    assert tuple(plugin.path for plugin in plugins) == (first, second)
    assert modules[0] is not modules[1]
    for module in modules:
        assert import_module(module.TmpErrorV2.__module__) is module


def test_cli_help_with_repo_plugins() -> None:
    result: Final = subprocess.run(
        [sys.executable, "-m", "smpmgr", f"--plugin-path={REPO_PLUGINS}", "--help"],
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr

import pytest

TYPER_RENDERING_ENVIRONMENT = {"_TYPER_FORCE_DISABLE_TERMINAL": "1", "TERMINAL_WIDTH": "200"}


def pytest_configure(config: pytest.Config) -> None:
    with pytest.MonkeyPatch.context() as environment:
        for name, value in TYPER_RENDERING_ENVIRONMENT.items():
            environment.setenv(name, value)
        import typer.rich_utils  # noqa: F401

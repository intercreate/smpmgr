import pytest
from typer.testing import CliRunner

from smpmgr.image_numbers import A_B, IMAGE_NUMBERS, ServerConfiguration
from smpmgr.main import app
from tests.e2e.test_image_numbers import A_B_FIXTURES, FIXTURES


def test_every_server_configuration_has_rows_and_an_e2e_fixture() -> None:
    assert set(IMAGE_NUMBERS) == set(ServerConfiguration) == set(FIXTURES)
    assert all(FIXTURES.values()), FIXTURES


def test_the_a_b_path_is_a_swap_mode_row_with_revert_fixtures() -> None:
    assert IMAGE_NUMBERS[A_B.configuration].swap_mode
    assert A_B.image_number in IMAGE_NUMBERS[A_B.configuration].image_numbers
    assert A_B_FIXTURES
    assert set(A_B_FIXTURES) <= set(FIXTURES[A_B.configuration])


@pytest.mark.parametrize("command", [("image", "upload"), ("upgrade",)])
def test_help_lists_every_server_configuration(command: tuple[str, ...]) -> None:
    result = CliRunner().invoke(app, [*command, "--help"])

    assert result.exit_code == 0, result.output
    for configuration in ServerConfiguration:
        assert f"{configuration}:" in result.output

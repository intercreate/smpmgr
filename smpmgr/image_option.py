"""The `--image` option of `image upload` and `upgrade`, and its deprecated alias `--slot`."""

from typing import Annotated, TypeAlias, assert_never

import typer

ImageOption: TypeAlias = Annotated[
    int | None,
    typer.Option(
        "--image",
        help="The SMP upload `image` field, default 0, sent unchanged: the server decides what "
        "it means (see below). smpmgr doesn't check it; a refusal prints the server's error "
        "code and exits 1.",
    ),
]

DeprecatedSlotOption: TypeAlias = Annotated[
    int | None, typer.Option("--slot", hidden=True, help="Deprecated: use --image.")
]


def resolve_image_option(image: int | None, slot: int | None) -> int:
    match (image, slot):
        case (None, None):
            return 0
        case (int() as image_number, None):
            return image_number
        case (None, int() as image_number):
            typer.echo(
                typer.style(
                    f"Warning: --slot is deprecated; use --image {image_number}. "
                    "The number was never a slot.",
                    fg=typer.colors.YELLOW,
                )
            )
            return image_number
        case (int(), int()):
            raise typer.BadParameter(
                "--slot is the deprecated name of --image; give only --image.",
                param_hint=("--image", "--slot"),
            )
        case _:
            assert_never((image, slot))  # type: ignore[arg-type]

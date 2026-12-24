"""Check the dimensions and format of the existing rendered image assets."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_IMG = REPO_ROOT / "web" / "public" / "assets"


@pytest.mark.parametrize(
    ("path", "size"),
    [
        (APP_IMG / "favicon-32.png", 32),
        (APP_IMG / "icon-512.png", 512),
    ],
    ids=["app-favicon-32", "app-icon-512"],
)
def test_rendered_pngs_have_their_declared_size(path: Path, size: int) -> None:
    with Image.open(path) as image:
        assert image.size == (size, size)
        assert image.mode == "RGBA"

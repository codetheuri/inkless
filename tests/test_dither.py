import pytest
from PIL import Image

from inkless.core.dither import MODES, binarize, dither


def gradient(width=64, height=16):
    return Image.linear_gradient("L").rotate(90, expand=True).resize((width, height))


@pytest.mark.parametrize("mode", list(MODES))
def test_output_is_pure_black_and_white(mode):
    out = dither(gradient(), mode)
    assert out.mode == "L"
    assert out.size == (64, 16)
    assert set(out.tobytes()) <= {0, 255}


@pytest.mark.parametrize("mode", list(MODES))
def test_extremes_stay_extreme(mode):
    assert set(dither(Image.new("L", (16, 8), 0), mode).tobytes()) == {0}
    assert set(dither(Image.new("L", (16, 8), 255), mode).tobytes()) == {255}


@pytest.mark.parametrize("mode", ["atkinson", "floyd", "ordered"])
def test_mid_gray_is_roughly_half_dots(mode):
    out = dither(Image.new("L", (64, 64), 128), mode)
    black = sum(1 for v in out.tobytes() if v == 0) / (64 * 64)
    assert 0.3 < black < 0.7


def test_binarize_threshold():
    img = Image.new("L", (2, 1))
    img.putdata([99, 100])
    assert list(binarize(img, 100).tobytes()) == [0, 255]

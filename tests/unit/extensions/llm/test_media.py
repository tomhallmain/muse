"""Tests for extensions/llm/media.py."""

import io

import pytest
from PIL import Image

from extensions.llm.errors import LLMUnavailable
from extensions.llm.media import encode_image, frame_parts, image_part, video_fits, video_part


def _decode(data):
    return Image.open(io.BytesIO(data))


def test_small_png_is_sent_unchanged(tmp_path):
    path = tmp_path / "a.png"
    Image.new("RGB", (10, 10), "red").save(path)
    data, mime = encode_image(str(path), 1536)
    assert data == path.read_bytes()
    assert mime == "image/png"


def test_large_jpeg_is_scaled_down(tmp_path):
    path = tmp_path / "a.jpg"
    Image.new("RGB", (3000, 1000), "blue").save(path)
    data, mime = encode_image(str(path), 1536)
    assert mime == "image/jpeg"
    assert _decode(data).size == (1536, 512)


def test_transparency_is_kept_as_png(tmp_path):
    path = tmp_path / "a.png"
    Image.new("RGBA", (2000, 2000), (0, 0, 0, 0)).save(path)
    data, mime = encode_image(str(path), 1000)
    assert mime == "image/png"
    assert _decode(data).mode == "RGBA"


def test_other_formats_are_converted(tmp_path):
    path = tmp_path / "a.bmp"
    Image.new("RGB", (10, 10)).save(path)
    _data, mime = encode_image(str(path), 1536)
    assert mime == "image/jpeg"


def test_exif_rotation_is_applied(tmp_path):
    path = tmp_path / "rotated.jpg"
    img = Image.new("RGB", (40, 20))
    exif = img.getexif()
    exif[0x0112] = 6  # rotate 90 degrees clockwise for display
    img.save(path, exif=exif.tobytes())
    data, _mime = encode_image(str(path), 1536)
    assert _decode(data).size == (20, 40)


def test_animated_gif_sends_first_frame(tmp_path):
    path = tmp_path / "a.gif"
    frames = [Image.new("RGB", (8, 8), c) for c in ("red", "green")]
    frames[0].save(path, save_all=True, append_images=frames[1:])
    data, _mime = encode_image(str(path), 1536)
    assert _decode(data).size == (8, 8)


def test_unreadable_image_is_unavailable(tmp_path):
    path = tmp_path / "broken.png"
    path.write_bytes(b"not an image")
    with pytest.raises(LLMUnavailable):
        encode_image(str(path), 1536)


def test_as_jpeg_converts_a_small_png(tmp_path):
    path = tmp_path / "a.png"
    Image.new("RGB", (10, 10), "red").save(path)
    data, mime = encode_image(str(path), 1536, as_jpeg=True)
    assert mime == "image/jpeg"
    assert _decode(data).format == "JPEG"


def test_as_jpeg_drops_exif_of_a_small_jpeg(tmp_path):
    path = tmp_path / "a.jpg"
    img = Image.new("RGB", (10, 10), "red")
    exif = img.getexif()
    exif[0x0132] = "2001:02:03 04:05:06"  # DateTime
    img.save(path, exif=exif.tobytes())
    data, mime = encode_image(str(path), 1536, as_jpeg=True)
    assert mime == "image/jpeg"
    assert data != path.read_bytes()
    assert b"2001:02:03" not in data
    assert len(_decode(data).getexif()) == 0


def test_as_jpeg_puts_transparency_on_white(tmp_path):
    path = tmp_path / "a.png"
    Image.new("RGBA", (10, 10), (0, 0, 0, 0)).save(path)
    data, mime = encode_image(str(path), 1536, as_jpeg=True)
    assert mime == "image/jpeg"
    decoded = _decode(data)
    assert decoded.mode == "RGB"
    assert min(decoded.getpixel((5, 5))) > 240


def test_as_jpeg_reaches_every_frame(tmp_path):
    path = tmp_path / "f.png"
    Image.new("RGB", (4, 4)).save(path)
    parts = frame_parts([str(path), str(path)], 1536, as_jpeg=True)
    assert [p.mime_type for p in parts] == ["image/jpeg", "image/jpeg"]
    assert image_part(str(path), 1536, as_jpeg=True).mime_type == "image/jpeg"


def test_image_part_records_source(tmp_path):
    path = tmp_path / "page.png"
    Image.new("RGB", (4, 4)).save(path)
    part = image_part(str(path), 1536, source_path="/docs/a.pdf")
    assert part.kind == "image" and part.source_path == "/docs/a.pdf"
    assert image_part(str(path), 1536).source_path == str(path)
    assert len(frame_parts([str(path), str(path)], 1536)) == 2


def test_video_part_by_path(tmp_path):
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"0" * 10)
    part = video_part(str(path))
    assert part.mime_type == "video/mp4"
    assert part.path == str(path) and part.data is None
    assert video_fits(str(path))


def test_video_over_limit(tmp_path):
    path = tmp_path / "clip.webm"
    path.write_bytes(b"0" * 10)
    assert not video_fits(str(path), max_bytes=5)
    with pytest.raises(LLMUnavailable):
        video_part(str(path), max_bytes=5)


def test_non_video_is_refused(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"x")
    assert not video_fits(str(path))
    with pytest.raises(LLMUnavailable):
        video_part(str(path))

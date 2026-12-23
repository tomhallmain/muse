"""Turning media files into message content parts.

Takes files a model can read: rasters, video files, or frames the caller has
already sampled (animated GIFs included: they go as frames). Rendering other formats (PDF pages, SVG, HTML) to a raster
is the caller's job, as is registering Pillow plugins for AVIF, HEIF or JPEG
XL before passing such files here.
"""

from __future__ import annotations

import io
import mimetypes
import os
from typing import Iterable, List, Optional

from PIL import Image, ImageOps

from extensions.llm.errors import LLMUnavailable
from extensions.llm.types import ContentPart
from utils.translations import _

# Formats every vision server takes as they are.
PASSTHROUGH_FORMATS = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}
JPEG_QUALITY = 90
EXIF_ORIENTATION_TAG = 0x0112

# A video is base64-encoded into the request body, so its size bounds the
# memory a request takes. Larger videos go as sampled frames.
DEFAULT_MAX_VIDEO_BYTES = 100 * 1024 * 1024

VIDEO_MIME_TYPES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".mkv": "video/x-matroska",
    ".webm": "video/webm",
    ".avi": "video/x-msvideo",
}


def _needs_rotation(img: Image.Image) -> bool:
    try:
        return img.getexif().get(EXIF_ORIENTATION_TAG, 1) not in (None, 1)
    except Exception:
        return False


def _has_alpha(img: Image.Image) -> bool:
    return img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info)


def encode_image(
    path: str, max_dim: int, strip_metadata: bool = False, as_jpeg: bool = False,
) -> tuple[bytes, str]:
    """The image at *path* as (bytes, MIME type), no larger than *max_dim*
    on either side and upright. Files already in a passthrough format, small
    enough and without EXIF rotation are sent unchanged, unless
    *strip_metadata* or *as_jpeg*: re-encoding drops EXIF (camera, GPS) and
    text chunks (generation parameters). With *as_jpeg* every image goes as
    JPEG, transparent areas on white."""
    try:
        with Image.open(path) as img:
            fmt = img.format
            if (
                not strip_metadata
                and not as_jpeg
                and fmt in PASSTHROUGH_FORMATS
                and max(img.size) <= max_dim
                and not getattr(img, "is_animated", False)
                and not _needs_rotation(img)
            ):
                with open(path, "rb") as f:
                    return f.read(), PASSTHROUGH_FORMATS[fmt]
            img.seek(0)
            frame = ImageOps.exif_transpose(img)
            frame.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            if _has_alpha(frame):
                if not as_jpeg:
                    frame.convert("RGBA").save(out, format="PNG", optimize=True)
                    return out.getvalue(), "image/png"
                rgba = frame.convert("RGBA")
                frame = Image.new("RGB", rgba.size, "white")
                frame.paste(rgba, mask=rgba.getchannel("A"))
            frame.convert("RGB").save(out, format="JPEG", quality=JPEG_QUALITY)
            return out.getvalue(), "image/jpeg"
    except (OSError, ValueError, Image.DecompressionBombError) as e:
        raise LLMUnavailable(_("Cannot read the image {0}: {1}").format(path, e)) from e


def image_part(
    path: str, max_dim: int, source_path: Optional[str] = None, strip_metadata: bool = False,
    as_jpeg: bool = False,
) -> ContentPart:
    """*path* is the raster to send; *source_path* the media file it shows,
    when that differs (a rendered PDF page, a video frame)."""
    data, mime = encode_image(path, max_dim, strip_metadata, as_jpeg)
    return ContentPart.of_image(data, mime, source_path=source_path or path)


def frame_parts(
    paths: Iterable[str], max_dim: int, source_path: Optional[str] = None, strip_metadata: bool = False,
    as_jpeg: bool = False,
) -> List[ContentPart]:
    return [image_part(p, max_dim, source_path=source_path, strip_metadata=strip_metadata, as_jpeg=as_jpeg)
            for p in paths]


def video_mime_type(path: str) -> Optional[str]:
    ext = os.path.splitext(path)[1].lower()
    if ext in VIDEO_MIME_TYPES:
        return VIDEO_MIME_TYPES[ext]
    guessed, _encoding = mimetypes.guess_type(path)
    return guessed if guessed and guessed.startswith("video/") else None


def video_fits(path: str, max_bytes: int = DEFAULT_MAX_VIDEO_BYTES) -> bool:
    """Whether *path* can be sent whole: a known video type within *max_bytes*."""
    try:
        return video_mime_type(path) is not None and os.path.getsize(path) <= max_bytes
    except OSError:
        return False


def video_part(path: str, max_bytes: int = DEFAULT_MAX_VIDEO_BYTES) -> ContentPart:
    """The video file itself, read when the request is sent. Check
    video_fits() first to fall back to frames."""
    mime = video_mime_type(path)
    if mime is None:
        raise LLMUnavailable(_("{0} is not a video type the LLM can read").format(path))
    try:
        size = os.path.getsize(path)
    except OSError as e:
        raise LLMUnavailable(_("Cannot read the video {0}: {1}").format(path, e)) from e
    if size > max_bytes:
        raise LLMUnavailable(
            _("The video {0} is larger than {1} MB").format(path, max_bytes // (1024 * 1024))
        )
    return ContentPart.of_video(mime, path=path, source_path=path)

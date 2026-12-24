"""
Auto-filing logic for downloaded library extensions.

Given a downloaded file and the metadata available at download time (TrackAttribute,
entity name/object, track title), computes the appropriate subdirectory and moves
the file there.

Directory structure assumed:
    config.directories[0]/
        <Genre>/           ← top-level genre dirs discovered by _discover_genre_dirs()
            <Artist|Composer>/
                <Album>/
                    track.mp3

When the genre cannot be determined the file still lands in a structured location
under config.directories[0] rather than at the root.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any, Optional

from muse.utils.config import config
from muse.utils.globals import TrackAttribute
from lib.logging_setup import get_logger
from lib.translations import I18N

_ = I18N._

if TYPE_CHECKING:
    from muse.integrations.llm_adapter import LLM

logger = get_logger(__name__)


def _discover_genre_dirs(base_dir: str) -> dict:
    """Return {lowercase_name: full_path} for candidate genre directories.

    If the user has configured auto_file_extensions_genres, only those names are
    used as candidates (the directory need not exist yet — it will be created on
    demand).  Otherwise every Title-Case, non-underscore-prefixed direct child of
    base_dir is treated as a genre target.
    """
    configured = [g.strip() for g in config.auto_file_extensions_genres if g.strip()]
    result: dict = {}
    if configured:
        for name in configured:
            result[name.lower()] = os.path.join(base_dir, name)
    else:
        try:
            for entry in os.scandir(base_dir):
                if entry.is_dir() and entry.name[0].isupper() and not entry.name.startswith("_"):
                    result[entry.name.lower()] = entry.path
        except OSError as e:
            logger.warning(_("Could not scan {0} for genre dirs: {1}").format(base_dir, e))
    return result


def _match_genre(candidate: str, genre_dirs: dict) -> Optional[str]:
    """Return the full path of the best-matching genre dir for candidate, or None."""
    if not candidate or not genre_dirs:
        return None
    c = candidate.lower().strip()
    if c in genre_dirs:
        return genre_dirs[c]
    for name, path in genre_dirs.items():
        if name in c or c in name:
            return path
    return None


def _genre_from_filesystem(entity_name: str, genre_dirs: dict) -> Optional[str]:
    """Scan genre dirs for a pre-existing subdirectory whose name matches entity_name.

    This handles the common case where the library already contains tracks filed
    under e.g. Classical/Bach/ — a new Bach download should land there too.
    """
    if not entity_name or not genre_dirs:
        return None
    entity_lower = entity_name.lower()
    for _name, path in genre_dirs.items():
        try:
            for entry in os.scandir(path):
                if entry.is_dir() and entry.name.lower() == entity_lower:
                    return path
        except OSError as e:
            logger.debug("Could not scan genre dir %s: %s", path, e)
    return None


def _infer_genre_dir(
    attr: Optional[TrackAttribute],
    entity_name: Optional[str],
    entity_obj: Any,
    track_title: str,
    genre_dirs: dict,
    llm: Optional["LLM"] = None,
) -> Optional[str]:
    """Determine the target genre directory for a downloaded extension.

    Resolution order:
      1. GENRE attr: match entity name directly against genre dirs
      2. ARTIST/COMPOSER: entity object's .genres field → filesystem scan → Classical fallback (COMPOSER only)
      3. ALBUM: filesystem scan for existing album subdir
      4. LLM fallback: ask the configured LLM to pick from the genre list
    """
    genre_dir = None

    if attr == TrackAttribute.GENRE:
        genre_dir = _match_genre(entity_name, genre_dirs)

    elif attr in (TrackAttribute.ARTIST, TrackAttribute.COMPOSER):
        # 1. Genres embedded in the entity data object
        entity_genres = getattr(entity_obj, "genres", None) if not isinstance(entity_obj, str) else None
        if entity_genres:
            for g in (entity_genres if isinstance(entity_genres, list) else [entity_genres]):
                genre_dir = _match_genre(str(g), genre_dirs)
                if genre_dir:
                    break

        # 2. Pre-existing subdirectory in the filesystem
        if genre_dir is None:
            genre_dir = _genre_from_filesystem(entity_name, genre_dirs)

        # 3. Composer catch-all: Classical
        if genre_dir is None and attr == TrackAttribute.COMPOSER:
            genre_dir = _match_genre("Classical", genre_dirs)

    elif attr == TrackAttribute.ALBUM:
        genre_dir = _genre_from_filesystem(entity_name, genre_dirs)

    # LLM fallback when nothing resolved and genre dirs exist
    if genre_dir is None and genre_dirs and llm is not None:
        try:
            from extensions.llm import LLMResponseException
            if not llm.is_failing():
                genre_list = ", ".join(sorted(genre_dirs.keys()))
                prompt = (
                    f'Classify this track into one of the following genre directories. '
                    f'Track: "{track_title}". '
                    f'Attribute: {attr.get_translation() if attr else "unknown"} = "{entity_name or "unknown"}". '
                    f'Genre directories: {genre_list}. '
                    f'Respond with JSON only: {{"genre": "<chosen_genre>"}}'
                )
                result = llm.generate_json_get_value(prompt, "genre")
                if result and result.response:
                    genre_dir = _match_genre(result.response.strip(), genre_dirs)
        except Exception as e:
            logger.debug("LLM genre inference failed: %s", e)

    return genre_dir


def _remove_empty_parents(path: str, stop_at: str) -> None:
    """Remove empty ancestor directories up to (but not including) stop_at."""
    stop = os.path.normpath(stop_at)
    directory = os.path.dirname(os.path.normpath(path))
    while True:
        norm = os.path.normpath(directory)
        if norm == stop or not norm.startswith(stop + os.sep):
            break
        try:
            if not os.listdir(directory):
                os.rmdir(directory)
                directory = os.path.dirname(directory)
            else:
                break
        except OSError:
            break


SIDECAR_ARTWORK_EXTENSIONS = ('.webp', '.jpg', '.jpeg', '.png')


def find_artwork_sidecar(filepath: str) -> Optional[str]:
    """The thumbnail a downloader saved beside *filepath* under the same stem, if any."""
    stem = os.path.splitext(filepath)[0]
    for ext in SIDECAR_ARTWORK_EXTENSIONS:
        p = stem + ext
        if os.path.exists(p):
            return p
    return None


def read_sidecar_artwork(sidecar: str) -> bytes:
    """The sidecar image's bytes, ready to embed: WebP is converted to JPEG when Pillow is present."""
    with open(sidecar, "rb") as fh:
        data = fh.read()
    if sidecar.lower().endswith(".webp"):
        try:
            import io
            from PIL import Image
            buf = io.BytesIO()
            Image.open(io.BytesIO(data)).convert("RGB").save(buf, format="JPEG")
            data = buf.getvalue()
        except ImportError:
            logger.warning(_("Pillow not available; embedding WebP as-is"))
    return data


def embed_artwork_from_sidecar(filepath: str) -> bool:
    from muse.library_data.media_track import MediaTrack
    sidecar = find_artwork_sidecar(filepath)
    track = MediaTrack(filepath)
    art = track.get_album_artwork()
    try:
        if art and os.path.getsize(art) > 100:
            if sidecar:
                try:
                    os.remove(sidecar)
                except OSError:
                    pass
            return True
    except OSError:
        pass
    if not sidecar:
        return False
    try:
        data = read_sidecar_artwork(sidecar)
        track.update_metadata({"artwork": data})
        return True
    except Exception as e:
        logger.debug("Sidecar embed failed: %s", e)
        return False
    finally:
        try:
            os.remove(sidecar)
        except OSError:
            pass


def delete_extension_file(filepath: str) -> bool:
    """Delete the extension file and remove any empty parent directories.

    Returns True if the file was deleted, False if it was missing or the
    deletion failed.  Empty directories created by auto-filing are pruned
    back up to config.directories[0] so nothing is left stranded.
    """
    if not filepath or not os.path.exists(filepath):
        logger.warning(_("Delete skipped: file not found at {0}").format(filepath))
        return False
    try:
        os.remove(filepath)
        logger.info(_("Deleted extension file: {0}").format(filepath))
        if config.directories:
            _remove_empty_parents(filepath, config.directories[0])
        return True
    except OSError as e:
        logger.error(_("Failed to delete extension file {0}: {1}").format(filepath, e))
        return False


def file_extension(
    f: str,
    attr: Optional[TrackAttribute],
    entity_name: Optional[str],
    entity_obj: Any,
    track_title: str,
    llm: Optional["LLM"] = None,
) -> Optional[str]:
    """Move downloaded file f into the appropriate genre/artist/album subdirectory.

    Returns the new filepath on success, None if auto-filing was skipped or failed.
    Directories are created as needed so the feature works even before the target
    tree exists.
    """
    from muse.library_data.media_track import MediaTrack

    if not f or not os.path.exists(f):
        logger.warning(_("Auto-filing skipped: source file missing at {0}").format(f))
        return None

    if not config.directories:
        logger.warning(_("Auto-filing skipped: no directories configured"))
        return None

    base_dir = config.directories[0]
    if not os.path.isdir(base_dir):
        logger.warning(_("Auto-filing base directory does not exist: {0}").format(base_dir))
    genre_dirs = _discover_genre_dirs(base_dir)
    genre_dir = _infer_genre_dir(attr, entity_name, entity_obj, track_title, genre_dirs, llm)

    root = genre_dir if genre_dir is not None else base_dir

    def san(s: Optional[str]) -> str:
        return MediaTrack.sanitize_filename_stem(str(s)) if s else "Unknown"

    if attr in (TrackAttribute.ARTIST, TrackAttribute.COMPOSER):
        target_dir = os.path.join(root, san(entity_name), "Unknown Album")
    elif attr == TrackAttribute.ALBUM:
        target_dir = os.path.join(root, "Unknown Artist", san(entity_name))
    else:
        target_dir = os.path.join(root, "Unknown Artist", "Unknown Album")

    try:
        os.makedirs(target_dir, exist_ok=True)
        basename = os.path.basename(f)
        stem, ext = os.path.splitext(basename)
        new_path = os.path.join(target_dir, basename)
        counter = 2
        while os.path.exists(new_path):
            new_path = os.path.join(target_dir, f"{stem} {counter}{ext}")
            counter += 1
        os.rename(f, new_path)
        logger.info(_("Auto-filed extension: {0} -> {1}").format(f, new_path))
        return new_path
    except Exception as e:
        logger.error(_("Auto-filing move failed ({0} -> {1}): {2}").format(f, target_dir, e), exc_info=True)
        return None

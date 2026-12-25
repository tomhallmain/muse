"""Media track management for the Muse application."""

from datetime import datetime
import glob
import os
import re
from time import sleep
import threading
import traceback

from pymediainfo import MediaInfo

from muse.library_data.composer import composers_data
from muse.library_data.form import forms_data
from muse.library_data.instrument import instruments_data
from muse.utils.config import config
from lib.ffmpeg_handler import FFmpegHandler
from lib.logging_setup import get_logger
from lib.temp_dir import TempDir
from lib.translations import I18N
from lib.utils import Utils

_ = I18N._

# Get logger for this module
logger = get_logger(__name__)

# Marker words/abbreviations (case-insensitive) that indicate an album is one volume of a
# broader "catalogue" release, e.g. "Beethoven Sonatas Vol. 1" -> catalogue "Beethoven Sonatas".
# Vols?\.? / Volumes? / Volumen cover en/es/fr/it/pt; Bd. is the German "Band" abbreviation
# (bare "Band" is deliberately excluded - it collides with "band" the music group); Том is Russian.
_CATALOGUE_MARKER_RE = re.compile(r'\b(?:Volumes?|Volumen|Vols?\.?|Bd\.|Том)(?!\w)', re.IGNORECASE)
_CATALOGUE_TRAILING_SEP_RE = re.compile(r'[\s:,\-–—]+$')

# Markers after which everything is a secondary credit. Trailing (?!\w) rather than
# \b so a marker ending in punctuation ("feat.") still matches before a space.
_MAIN_ARTIST_FEATURING_RE = re.compile(r'\b(?:featuring|feat\.?|ft\.?|with)(?!\w)', re.IGNORECASE)
# Top-level separators joining several credits into one tag value. "and" is
# deliberately absent: it is far more often part of a single name ("X and His
# Orchestra", "Gold And Black Aces") than a separator between two credits.
_MAIN_ARTIST_SEPARATOR_RE = re.compile(r'\s*[;&/,]\s*')
_MAIN_ARTIST_TRAILING_SEP_RE = re.compile(r'[\s:,;&/\-–—]+$')
# A label/catalogue reference rather than a performer, e.g. "ZZGR: 2960118".
_MAIN_ARTIST_CATALOGUE_REF_RE = re.compile(r':\s*\d')
# albumartist values naming no single artist, so resolution falls through to artist.
_ALBUMARTIST_PLACEHOLDERS = frozenset({"various artists", "various", "va", "unknown", "unknown artist"})
# Matched as a substring, to catch "Various Artists - <label>". Only phrases safe to
# match loosely belong here: "va" as a substring would strike "Ravel".
_ALBUMARTIST_PLACEHOLDER_PHRASES = ("various artists",)

# Optional third party imports
try:
    import music_tag
    MUSIC_TAG_AVAILABLE = True
except ImportError as e:
    MUSIC_TAG_AVAILABLE = False
    logger.warning(_("No music tag support: {0}").format(e))

try:
    from mutagen import File
    from mutagen.mp4 import MP4Cover
    MUTAGEN_AVAILABLE = True
except ImportError as e:
    MUTAGEN_AVAILABLE = False
    logger.warning(_("No mutagen (album artwork) support: {0}").format(e))



def _canonical_composer(value):
    """*value* with the composers it names for certain replaced by their names in the
    composer data ("Bach, Johann Sebastian (1685-1750)" -> "Johann Sebastian Bach")."""
    if not value:
        return value
    try:
        return composers_data.canonical_composer(value)
    except Exception as e:
        logger.debug("Could not resolve composer %r: %s", value, e)
        return value


def has_video_stream(file_path):
    media_info = MediaInfo.parse(file_path)
    for track in media_info.tracks:
        if track.track_type == "Video":
            return True
    return False

"""
See music-tag README: https://github.com/KristoforMaynard/music-tag

iTunes M4A example tag map:
{'#bitrate': TAG_MAP_ENTRY(getter='bitrate', setter=<function setter_not_implemented>, remover=None, type=<class 'int'>, sanitizer=None),
 '#bitspersample': TAG_MAP_ENTRY(getter='bits_per_sample', setter=<function setter_not_implemented>, remover=None, type=<class 'int'>, sanitizer=None),
 '#channels': TAG_MAP_ENTRY(getter='channels', setter=<function setter_not_implemented>, remover=None, type=<class 'int'>, sanitizer=None),
 '#codec': TAG_MAP_ENTRY(getter='codec', setter=<function setter_not_implemented>, remover=None, type=<class 'str'>, sanitizer=None),
 '#length': TAG_MAP_ENTRY(getter='length', setter=<function setter_not_implemented>, remover=None, type=<class 'float'>, sanitizer=None),
 '#samplerate': TAG_MAP_ENTRY(getter='sample_rate', setter=<function setter_not_implemented>, remover=None, type=<class 'int'>, sanitizer=None),
 'album': TAG_MAP_ENTRY(getter='©alb', setter='©alb', remover=None, type=<class 'str'>, sanitizer=None),
 'albumartist': TAG_MAP_ENTRY(getter='aART', setter='aART', remover=None, type=<class 'str'>, sanitizer=None),
 'artist': TAG_MAP_ENTRY(getter='©ART', setter='©ART', remover=None, type=<class 'str'>, sanitizer=None),
 'artwork': TAG_MAP_ENTRY(getter=<function get_artwork>, setter=<function set_artwork>, remover=None, type=<class 'music_tag.file.Artwork'>, sanitizer=None),
 'comment': TAG_MAP_ENTRY(getter='©cmt', setter='©cmt', remover=None, type=<class 'str'>, sanitizer=None),
 'compilation': TAG_MAP_ENTRY(getter='cpil', setter='cpil', remover=None, type=<class 'bool'>, sanitizer=<function sanitize_bool>),
 'composer': TAG_MAP_ENTRY(getter='©wrt', setter='©wrt', remover=None, type=<class 'str'>, sanitizer=None),
 'discnumber': TAG_MAP_ENTRY(getter=<function get_discnum>, setter=<function set_discnum>, remover=None, type=<class 'int'>, sanitizer=None),
 'genre': TAG_MAP_ENTRY(getter='©gen', setter='©gen', remover=None, type=<class 'str'>, sanitizer=None),
 'isrc': TAG_MAP_ENTRY(getter=<function Mp4File.<lambda>>, setter=<function Mp4File.<lambda>>, remover='----:com.apple.iTunes:ISRC', type=<class 'str'>, sanitizer=None),
 'lyrics': TAG_MAP_ENTRY(getter='©lyr', setter='©lyr', remover=None, type=<class 'str'>, sanitizer=None),
 'totaldiscs': TAG_MAP_ENTRY(getter=<function get_totaldiscs>, setter=<function set_totaldiscs>, remover=None, type=<class 'int'>, sanitizer=None),
 'totaltracks': TAG_MAP_ENTRY(getter=<function get_totaltracks>, setter=<function set_totaltracks>, remover=None, type=<class 'int'>, sanitizer=None),
 'tracknumber': TAG_MAP_ENTRY(getter=<function get_tracknum>, setter=<function set_tracknum>, remover=None, type=<class 'int'>, sanitizer=None),
 'tracktitle': TAG_MAP_ENTRY(getter='©nam', setter='©nam', remover=None, type=<class 'str'>, sanitizer=None),
 'year': TAG_MAP_ENTRY(getter='©day', setter='©day', remover=None, type=<class 'int'>, sanitizer=<function sanitize_year>)}

Look at "mfile" info on music_tag.mp4.Mp4File object as well.
dict_keys(['tag_aliases', 'tag_map', 'resolvers', 'singular_keys', 'filename', 'mfile'])
"""

class MediaTrack:
    # artwork is skipped here so a library scan does not pull image bytes for every
    # track. The consequence is that self.artwork stays None until something calls
    # load_embedded_artwork(), so a track that has not been read cannot be treated
    # as having no artwork in its file -- test the file, not the attribute.
    music_tag_ignored_tags = ['comment', 'isrc', 'lyrics', 'artwork']
    # Container formats not supported by music_tag/mutagen; routed directly to pymediainfo.
    _music_tag_unsupported_extensions = frozenset({'.webm', '.mkv'})
    # True only when the file's own tags supplied the album. __init__ otherwise
    # seeds album from the containing directory's name, which is a folder the user
    # happened to group files into rather than an album the files agree on.
    # Class-level so a track restored from a cache written before this existed
    # reads as directory-derived instead of raising.
    album_from_metadata = False
    non_numeric_chars = re.compile(r"[^0-9\.\-]+")
    # Matches bracketed ID tags embedded in filenames, e.g. [FLAC], [2024], [Hi-Res].
    # These are stripped from the display title by clean_track_value() but should be
    # retained in the filesystem path by default so existing filenames are not mangled.
    _ID_PATTERN = re.compile(r'\s*\[([A-Za-z0-9_\-]+)\]')
    ffprobe_available = None

    # Class-level error collection
    _collected_errors = []
    _error_lock = threading.Lock()

    @classmethod
    def collect_error(cls, error_msg, stack_trace=None):
        with cls._error_lock:
            cls._collected_errors.append((error_msg, stack_trace))

    @classmethod
    def clear_errors(cls):
        with cls._error_lock:
            cls._collected_errors.clear()

    @classmethod
    def write_errors_to_file(cls, filename="media_track_errors.log"):
        with cls._error_lock:
            if not cls._collected_errors:
                return
            errors_to_write = cls._collected_errors.copy()
            cls._collected_errors.clear()  # Clear directly instead of calling clear_errors()
            
        try:
            with open(filename, 'w', encoding='utf-8') as f:
                f.write(f"MediaTrack Errors - {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
                f.write("=" * 80 + "\n\n")
                for error_msg, stack_trace in errors_to_write:
                    f.write(f"{error_msg}\n")
                    if stack_trace:
                        f.write(f"{stack_trace}\n")
                    f.write("\n")
            logger.info(f"Wrote {len(errors_to_write)} errors to {filename}")
        except Exception as e:
            logger.error(_("Failed to write errors to file: {0}").format(str(e)))

    def _try_media_info_fallback(self, filepath):
        """Attempt to get basic metadata using MediaInfo as a fallback."""
        try:
            media_info = MediaInfo.parse(filepath)
            for track in media_info.tracks:
                # Check for any track that has audio data
                if hasattr(track, 'duration') and track.duration:
                    if not self.title and hasattr(track, 'title') and track.title:
                        self.title = track.title
                    if not self.artist and hasattr(track, 'performer') and track.performer:
                        self.artist = track.performer
                    if not self.album and hasattr(track, 'album') and track.album:
                        self.album = track.album
                        self.album_from_metadata = True
                    if self.length == -1.0:
                        self.length = float(track.duration) / 1000  # Convert ms to seconds
                    
                    # Additional MediaInfo attributes
                    if hasattr(track, 'composer') and track.composer and not self.composer:
                        self.composer = track.composer
                    if hasattr(track, 'genre') and track.genre and not self.genre:
                        self.genre = track.genre
                    if hasattr(track, 'track_name') and track.track_name and not self.tracktitle:
                        self.tracktitle = track.track_name
                    if hasattr(track, 'track_name_position') and track.track_name_position and self.tracknumber == -1:
                        try:
                            self.tracknumber = int(track.track_name_position)
                        except (ValueError, TypeError):
                            pass
                    if hasattr(track, 'track_name_total') and track.track_name_total and self.totaltracks == -1:
                        try:
                            self.totaltracks = int(track.track_name_total)
                        except (ValueError, TypeError):
                            pass
                    if hasattr(track, 'part') and track.part and self.discnumber == -1:
                        try:
                            self.discnumber = int(track.part)
                        except (ValueError, TypeError):
                            pass
                    if hasattr(track, 'part_total') and track.part_total and self.totaldiscs == -1:
                        try:
                            self.totaldiscs = int(track.part_total)
                        except (ValueError, TypeError):
                            pass
                    if hasattr(track, 'recorded_date') and track.recorded_date and not self.year:
                        try:
                            # Try to extract year from recorded date
                            date_str = str(track.recorded_date)
                            if len(date_str) >= 4:
                                self.year = int(date_str[:4])
                        except (ValueError, TypeError):
                            pass
        except FileNotFoundError:
            error_msg = _("File not found: {0}. This may be due to an outdated cache. Consider refreshing the cache in the UI.").format(filepath)
            logger.error(error_msg)
            self.__class__.collect_error(error_msg)
            raise
        except Exception as e2:
            error_msg = f"Failed to get basic info using MediaInfo for {filepath}: {str(e2)}"
            stack_trace = traceback.format_exc()
            logger.error(_("{0}\nMediaInfo error details:\n{1}").format(error_msg, stack_trace))
            self.__class__.collect_error(error_msg, stack_trace)

    def _get_year_from_media_info(self, filepath):
        try:
            media_info = MediaInfo.parse(filepath)
            for track in media_info.tracks:
                if hasattr(track, 'recorded_date') and track.recorded_date:
                    date_str = str(track.recorded_date)
                    if len(date_str) >= 4:
                        self.year = int(date_str[:4])
                        return
                if hasattr(track, 'original_date') and track.original_date:
                    date_str = str(track.original_date)
                    if len(date_str) >= 4:
                        self.year = int(date_str[:4])
                        return
        except Exception as e:
            logger.error(_("Failed to get year from MediaInfo: {0}").format(str(e)))

    def _try_music_tag_load(self, filepath):
        if os.path.splitext(filepath)[1].lower() in self._music_tag_unsupported_extensions:
            self._try_media_info_fallback(filepath)
            return
        try:
            music_tag_wrapper = music_tag.load_file(filepath)
        except FileNotFoundError:
            error_msg = _("File not found: {0}. This may be due to an outdated cache. Consider refreshing the cache in the UI.").format(filepath)
            logger.warning(error_msg)
            self.__class__.collect_error(error_msg)
            raise
        except NotImplementedError as e:
            stack_trace = None
            if "Mutagen type" in str(e):
                error_msg = _("Unsupported file format for metadata reading: {0}. The file format is not supported by the metadata library.").format(filepath)
            else:
                error_msg = _("Failed to load metadata for {0}: {1}").format(filepath, e)
                stack_trace = traceback.format_exc()
            logger.warning(error_msg)
            self.__class__.collect_error(error_msg, stack_trace)
            self._try_media_info_fallback(filepath)
            return
        except Exception as e:
            error_msg = _("Failed to load metadata for {0}: {1}").format(filepath, e)
            logger.warning(error_msg)
            self.__class__.collect_error(error_msg, traceback.format_exc())
            self._try_media_info_fallback(filepath)
            return

        # Verify tag_map exists and is a dictionary
        if not hasattr(music_tag_wrapper, "tag_map") or not isinstance(music_tag_wrapper.tag_map, dict):
            logger.warning(_("Invalid music_tag wrapper for {0}: missing or invalid tag_map").format(filepath))
            self._try_media_info_fallback(filepath)
            return

        # Track failures in tag processing
        failure_count = 0
        max_failures = 3  # Adjust this threshold as needed

        for k in music_tag_wrapper.tag_map.keys():
            if not k in MediaTrack.music_tag_ignored_tags and not k.startswith("#"):
                try:
                    value = music_tag_wrapper[k].first
                    if value is not None:
                        setattr(self, k, value)
                        if k == "album" and str(value).strip() != "":
                            self.album_from_metadata = True
                except Exception as e:
                    failure_count += 1
                    if k == 'year':
                        self._get_year_from_media_info(filepath)
                    else:
                        logger.warning(_("Failed to load {0} for {1}: {2}").format(k, filepath, str(e)))
                        if failure_count >= max_failures:
                            logger.warning(_("Too many tag failures ({0}) for {1}, falling back to MediaInfo").format(failure_count, filepath))
                            self._try_media_info_fallback(filepath)
                            return

        if self.title is None and self.tracktitle is not None:
            self.title = str(self.tracktitle)
        if self.artist is None and self.albumartist is not None:
            self.artist = str(self.albumartist)
        try:
            length_value = music_tag_wrapper["#length"].first
            if length_value is not None:
                self.length = float(length_value)
        except Exception as e:
            logger.warning(_("Failed to load length for {0}: {1}").format(filepath, str(e)))

    def __init__(self, filepath, parent_filepath=None):
        self.filepath = filepath
        self.parent_filepath = parent_filepath # for split track parts
        self.tracktitle = None
        self.artist = None
        self.album = None
        self.album_from_metadata = False
        self.albumartist = None
        self.composer = None
        self.tracknumber = -1
        self.totaltracks = -1
        self.discnumber = -1
        self.totaldiscs = -1
        self.genre = None
        self.year = None
        self.compilation = False
        self.compilation_name = None  # Will be set when compilation is identified
        self.mean_volume = -9999.0
        self.max_volume = -9999.0
        self.length = -1.0
        self.artwork = None
        self.form = None
        self.instrument = None
        self.catalogue = None
        self.main_artist = None

        # Unused tags:
        # bitrate : 128000
        # codec : mp4a.40.2
        # channels : 2
        # bitspersample : 16
        # samplerate : 44100

        self.searchable_title = None
        self.searchable_album = None
        self.searchable_artist = None
        self.searchable_composer = None
        self.searchable_genre = None
        self._is_extended = False
        self._is_stream = False
        self.is_video = None

        if self.filepath is not None and self.filepath != "":
            self.basename = os.path.basename(filepath)
            dirpath1 = os.path.dirname(os.path.abspath(filepath))
            dirpath2 = os.path.dirname(os.path.abspath(dirpath1))
            self.album = os.path.basename(dirpath1)
            if not config.matches_master_directory(dirpath1) and not config.matches_master_directory(dirpath2):
                self.artist = os.path.basename(dirpath2)
            self.title, self.ext = os.path.splitext(self.basename)
            # NOTE there are cases where a group of artists are combined in a single album or a single artist name, and
            # it may be possible to extract the specific artistic name given properties of the track relative to others
            # in the same album
            self.set_track_index()
            self.clean_track_values()

            self._try_music_tag_load(filepath)

            if self.title is not None:
                self.searchable_title = Utils.ascii_normalize(self.title.lower())
            if self.artist is not None:
                self.searchable_artist = Utils.ascii_normalize(self.artist.lower())
            if self.album is not None:
                self.searchable_album = Utils.ascii_normalize(self.album.lower())
            if self.composer is not None:
                self.composer = _canonical_composer(self.composer)
            else:
                try:
                    composers = composers_data.get_composers(self)
                    if len(composers) > 0:
                        self.composer = ", ".join(composers)
                except Exception:
                    pass
            if self.composer is not None:
                self.searchable_composer = Utils.ascii_normalize(self.composer.lower())
            if self.genre is not None:
                self.searchable_genre = Utils.ascii_normalize(self.genre.lower())
        else:
            self.basename = None
            self.album = None
            self.artist = None
            self.title = None
            self.ext = None

    # ------------------------------------------------------------------
    # DB serialisation
    # ------------------------------------------------------------------

    @classmethod
    def from_db_row(cls, row):
        """Construct a MediaTrack from a DB row without any filesystem I/O."""
        track = cls.__new__(cls)
        track.filepath = row["filepath"]
        track.parent_filepath = row["parent_filepath"]
        track.title = row["title"]
        track.tracktitle = row["tracktitle"]
        track.artist = row["artist"]
        track.albumartist = row["albumartist"]
        track.album = row["album"]
        track.album_from_metadata = bool(row["album_from_metadata"])
        track.composer = _canonical_composer(row["composer"])
        track.tracknumber = row["tracknumber"] if row["tracknumber"] is not None else -1
        track.totaltracks = row["totaltracks"] if row["totaltracks"] is not None else -1
        track.discnumber = row["discnumber"] if row["discnumber"] is not None else -1
        track.totaldiscs = row["totaldiscs"] if row["totaldiscs"] is not None else -1
        track.genre = row["genre"]
        track.year = row["year"]
        track.compilation = bool(row["compilation"])
        track.compilation_name = row["compilation_name"]
        track.mean_volume = row["mean_volume"] if row["mean_volume"] is not None else -9999.0
        track.max_volume = row["max_volume"] if row["max_volume"] is not None else -9999.0
        track.length = row["length"] if row["length"] is not None else -1.0
        track.artwork = None
        track.form = row["form"]
        track.instrument = row["instrument"]
        track.catalogue = None  # not persisted; derived lazily by get_catalogue()
        track.main_artist = None  # not persisted; derived lazily by get_main_artist()
        is_video = row["is_video"]
        track.is_video = bool(is_video) if is_video is not None else None
        track._is_extended = False

        if track.filepath:
            track.basename = os.path.basename(track.filepath)
            track.ext = os.path.splitext(track.basename)[1]
        else:
            track.basename = None
            track.ext = None

        from lib.utils import Utils
        track.searchable_title = Utils.ascii_normalize(track.title.lower()) if track.title else None
        track.searchable_artist = Utils.ascii_normalize(track.artist.lower()) if track.artist else None
        track.searchable_album = Utils.ascii_normalize(track.album.lower()) if track.album else None
        track.searchable_composer = Utils.ascii_normalize(track.composer.lower()) if track.composer else None
        track.searchable_genre = Utils.ascii_normalize(track.genre.lower()) if track.genre else None
        return track

    def to_db_row(self) -> dict:
        """Return a dict of column → value for INSERT OR REPLACE into media_tracks."""
        def _int_or_none(v, sentinel=-1):
            return None if v == sentinel else v

        def _float_or_none(v, sentinel=-9999.0):
            return None if v == sentinel else v

        return {
            "filepath": self.filepath,
            "parent_filepath": self.parent_filepath,
            "title": self.title,
            "tracktitle": self.tracktitle,
            "artist": self.artist,
            "albumartist": self.albumartist,
            "album": self.album,
            "album_from_metadata": 1 if self.album_from_metadata else 0,
            "composer": self.composer,
            "tracknumber": _int_or_none(self.tracknumber),
            "totaltracks": _int_or_none(self.totaltracks),
            "discnumber": _int_or_none(self.discnumber),
            "totaldiscs": _int_or_none(self.totaldiscs),
            "genre": self.genre,
            "year": self.year,
            "compilation": 1 if self.compilation else 0,
            "compilation_name": self.compilation_name,
            "mean_volume": _float_or_none(self.mean_volume),
            "max_volume": _float_or_none(self.max_volume),
            "length": _float_or_none(self.length, -1.0),
            "form": self.form,
            "instrument": self.instrument,
            "is_video": (1 if self.is_video else 0) if self.is_video is not None else None,
        }

    def get_parent_filepath(self):
        return self.filepath if self.parent_filepath is None else self.parent_filepath

    def clean_track_values(self):
        self.title = self.clean_track_value(self.title)
        if self.album is not None:
            self.album = self.clean_track_value(self.album)
        if self.artist is not None:
            self.artist = self.clean_track_value(self.artist)

    def clean_track_value(self, track_value):
        cleaned = re.sub(re.compile(" ?\\[[A-Za-z0-9_\\-]*\\]"), "", track_value)  # remove ID strings
        cleaned = re.sub(re.compile("([^_])_ "), "\\1: ", track_value) # Replacing colons in filepaths where they are not allowed
        return cleaned

    def readable_title(self):
        prepped = MediaTrack._prep_track_text(self.title)
        if prepped.strip() == "":
            return _("Unknown title")
        return prepped

    def readable_album(self):
        prepped = MediaTrack._prep_track_text(self.album)
        if prepped.strip() == "":
            return _("Unknown album")
        return prepped

    def readable_artist(self):
        prepped = MediaTrack._prep_track_text(self.artist)
        if prepped.strip() == "":
            return  _("Unknown artist")
        return prepped

    def is_stream(self) -> bool:
        return False

    def is_invalid(self):
        if self.basename is None:
            return True
        if not os.path.isfile(self.filepath):
            # Maybe this file is located on an external or network drive and the connection is
            # not stable, so try to check a few times just to be sure.
            attempts = 0
            while attempts < 10:
                sleep(0.2)
                if os.path.isfile(self.filepath):
                    return False
                logger.debug("Could not find song file path: " + self.filepath)
                attempts += 1
            raise Exception("Could not find song file path: " + self.filepath)
        return False

    def set_is_extended(self, is_extended=True):
        self._is_extended = is_extended

    def set_track_index(self):
        # NOTE there may be some cases where the track index is actually a number in the title, need a better way to handle these
        if self.title is not None and len(self.title) > 0 and self.title[0].isdigit():
            maybe_album_index, maybe_track_index, maybe_title = MediaTrack.extract_ints_from_start(self.title)
            if maybe_album_index is not None and maybe_album_index > 0 and maybe_album_index < 15:
                self.discnumber = maybe_album_index
            if maybe_track_index is not None and maybe_track_index > 0 and maybe_track_index < 40:
                self.tracknumber = maybe_track_index
                self.title = maybe_title

    def get_volume(self):
        if self.mean_volume < -200:
            try:
                limit = FFmpegHandler.LOUDNESS_ANALYZE_MAX_SECONDS
                max_seconds = limit if self.length > limit else None
                self.mean_volume, self.max_volume = FFmpegHandler.get_volume(
                    self.filepath, max_seconds=max_seconds
                )
            except Exception as e:
                if "emoji characters" in str(e):
                    logger.warning(_("Skipping volume analysis for file with special characters: {0}").format(self.filepath))
                else:
                    raise # FFMPEG should be catching the other errors
        return self.mean_volume, self.max_volume

    def open_track_location(self):
        Utils.open_file_location(self.filepath)

    def detect_silence_times(self, noise_threshold=0.001, duration=2):
        # TODO double check that parts at the end aren't being missed (they probably are)
        return FFmpegHandler.detect_silence_times(self.filepath, noise_threshold, duration)

    def extract_non_silent_track_parts(self, select_random_track_part=True):
        # TODO pass parent track properties to the split track MediaTrack objects
        track_paths = FFmpegHandler.extract_non_silent_track_parts(
            filepath=self.filepath,
            title=self.title,
            ext=self.ext,
            select_random_track_part=select_random_track_part
        )
        
        # Convert paths to MediaTrack objects, preserving parent filepath
        return [MediaTrack(path, parent_filepath=self.filepath) for path in track_paths] if track_paths else None

    def set_track_length(self, length_seconds=None):
        if length_seconds is not None:
            self.length = float(length_seconds)
            return self.length
        duration = FFmpegHandler.get_duration(self.filepath)
        if duration is not None:
            self.length = duration
        return self.length

    def get_track_length(self):
        if self.length == -1.0:
            length = self.set_track_length()
            logger.info(f"Track length set: {length} seconds - {self}")
        return self.length

    def get_track_text_file(self):
        if self.basename is None:
            return None
        track_basename = self.basename.lower()
        # TODO search in specific dir based on the composer, artist, topic etc.
        dirname = os.path.dirname(self.filepath)
        txt_files = glob.glob(os.path.join(dirname, "*.txt"))
        txt_basenames = []
        for f in txt_files:
            basename = os.path.basename(f).lower()
            if track_basename.startswith(basename):
                return f
            txt_basenames.append(basename)
        for basename in txt_basenames:
            if basename[:-4] in track_basename:
                return os.path.join(dirname,  basename)
        string_distance_dict = {}
        song_basename_no_ext = os.path.splitext(track_basename)[0]
        logger.info(f"Track basename no ext: {song_basename_no_ext}")
        min_string_distance = (999999999, None)
        for basename in txt_basenames:
            basename_no_ext = os.path.splitext(basename)[0]
            string_distance = Utils.string_distance(song_basename_no_ext,  basename_no_ext)
            string_distance_dict[basename] = string_distance
            logger.info(f"Txt basename no ext: {basename_no_ext}, string distance: {string_distance}")
            if min_string_distance[0] > string_distance:
                min_string_distance = (string_distance, basename)
        if min_string_distance[1] is not None and min_string_distance[0] < 30:
            return os.path.join(dirname,  min_string_distance[1])
        raise Exception(f"No matching text file found for track: {self.title}")

    def get_track_details(self):
        if self.album is not None and self.album.strip() != "":
            if self.artist is not None and self.artist.strip() != "":
                return f"{self.readable_title()} - {self.readable_album()} - {self.readable_artist()}"
            return f"{self.readable_title()} - {self.readable_album()}"            
        return self.readable_title()

    def get_is_video(self):
        if self.is_video is None:
            self.is_video = has_video_stream(self.filepath)
        return self.is_video

    def load_embedded_artwork(self):
        """Read embedded artwork into self.artwork and return it, writing nothing.

        Separate from get_album_artwork() so artwork can be inspected -- to compare
        one track's against another's -- without leaving a temp file behind per call.

        Read through music_tag first, the library update_metadata writes with, so
        artwork this app embeds can be read back. In the mutagen fallback an ID3
        picture frame is keyed by "APIC:" plus its description, so matching the bare
        key finds only a frame described by the empty string -- not the indexed
        descriptions music_tag writes, nor whatever another tagger chose.
        """
        if self.artwork is not None:
            return self.artwork
        if self.get_is_video():
            return None
        if MUSIC_TAG_AVAILABLE:
            try:
                item = music_tag.load_file(self.filepath)["artwork"]
                data = getattr(item.first, "data", None) if item is not None else None
                if data:
                    self.artwork = bytes(data)
                    return self.artwork
            except Exception as e:
                # A file with no picture raises here, which is ordinary rather than a
                # fault; the mutagen fallback below warns if it fails too.
                logger.debug(f"Album artwork not found via music_tag: {e}")
        # mutagen for special cases
        try:
            _file = File(self.filepath) # mutagen
            for k, v in _file.tags.items():
                if type(v) == list and type(v[0]) == MP4Cover:
                    self.artwork = bytes(v[0])
                    logger.info("found artwork in MP4Cover mutagen tag type.")
                    break
            if self.artwork is None:
                pictures = [v for k, v in _file.tags.items()
                            if str(k).startswith("APIC") and getattr(v, "data", None)]
                if pictures:
                    # Prefer the front cover where a file carries several pictures.
                    front = next((p for p in pictures if getattr(p, "type", None) == 3), None)
                    self.artwork = bytes((front if front is not None else pictures[0]).data)
                    logger.info("found artwork by accessing APIC frame")
        except Exception as e:
            logger.warning(_("Album artwork not found: {0}").format(e))
        return self.artwork

    @staticmethod
    def artwork_extension(data):
        """File extension matching the image bytes, by magic number."""
        if not data:
            return ".jpg"
        if data[:8] == b'\x89PNG\r\n\x1a\n':
            return ".png"
        if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
            return ".webp"
        if data[:3] == b'GIF':
            return ".gif"
        return ".jpg"

    # How much better a candidate image must be before every other track on the
    # album gets rewritten for it. Applied to pixel area, which grows with the
    # square of the edge, so this is roughly a 26% gain per side: enough to admit
    # 600x600 -> 1000x1000 while rejecting 500x500 -> 600x600.
    ARTWORK_IMPROVEMENT_RATIO = 1.6

    @staticmethod
    def artwork_is_improvement(candidate, existing):
        """Whether candidate artwork is enough better than existing to replace it.

        Both arguments are artwork_quality() results. Compares pixel area when both
        images could be measured, otherwise byte length.
        """
        candidate_area, candidate_bytes = candidate
        existing_area, existing_bytes = existing
        if existing_bytes == 0:
            return candidate_bytes > 0
        if candidate_area and existing_area:
            return candidate_area >= existing_area * MediaTrack.ARTWORK_IMPROVEMENT_RATIO
        return candidate_bytes >= existing_bytes * MediaTrack.ARTWORK_IMPROVEMENT_RATIO

    @staticmethod
    def artwork_quality(data):
        """Sort key ranking artwork by pixel area, then byte length.

        Pixel area needs Pillow; without it every image scores 0 there and the
        comparison falls back to byte length, which tracks quality within a single
        format but not across formats.
        """
        if not data:
            return (0, 0)
        try:
            import io
            from PIL import Image
            with Image.open(io.BytesIO(data)) as img:
                return (img.width * img.height, len(data))
        except Exception:
            return (0, len(data))

    def get_album_artwork(self, filename="image"):
        if self.load_embedded_artwork() is None:
            return None
        try:
            # write artwork to new image
            if "." not in filename:
                filename += MediaTrack.artwork_extension(self.artwork)
            return TempDir.get().add_file(filename, file_content=self.artwork, write_flags='wb')
        except Exception as e:
            logger.error(_("Could not write album artwork to temp file: {0}").format(e))
            return None

    def get_genre(self):
        # TODO - get genre from file somehow
        return None

    def get_form(self):
        if self.form is None:
            # For now, just save the first form found
            forms = forms_data.get_forms(self)
            if len(forms) > 0:
                self.form = forms[0]
            else:
                self.form = ""
        return self.form

    def get_instrument(self):
        if self.instrument is None:
            # For now, just save the first instrument found
            instruments = instruments_data.get_instruments(self)
            if len(instruments) > 0:
                self.instrument = instruments[0]
            else:
                self.instrument = ""
        return self.instrument

    @staticmethod
    def _derive_catalogue(album):
        """Strip a Vol./Volume/transliteration marker and anything after it from an album
        name, to identify the broader catalogue release it belongs to. Falls back to the
        original album string if no marker is found, or if stripping would leave nothing
        (e.g. a marker-only album like "Vol. 1"), so unrelated albums never get bucketed
        together."""
        if not album:
            return album
        match = _CATALOGUE_MARKER_RE.search(album)
        if not match:
            return album
        candidate = _CATALOGUE_TRAILING_SEP_RE.sub('', album[:match.start()]).strip()
        return candidate if candidate else album

    def get_catalogue(self):
        if self.catalogue is None:
            self.catalogue = MediaTrack._derive_catalogue(self.album) if self.album else ""
        return self.catalogue

    @staticmethod
    def _is_single_credit(value):
        """Whether a value names one artist, rather than several joined together or
        something that is not an artist at all. albumartist is only worth preferring
        over artist when it is the curated single credit it is supposed to be -- in
        real libraries it is often a combined credit, a compilation placeholder, or a
        label catalogue reference."""
        if not value:
            return False
        lowered = value.lower()
        if lowered in _ALBUMARTIST_PLACEHOLDERS:
            return False
        if any(phrase in lowered for phrase in _ALBUMARTIST_PLACEHOLDER_PHRASES):
            return False
        if _MAIN_ARTIST_CATALOGUE_REF_RE.search(value):
            return False
        if _MAIN_ARTIST_FEATURING_RE.search(value):
            return False
        return len([seg for seg in _MAIN_ARTIST_SEPARATOR_RE.split(value) if seg.strip()]) == 1

    @staticmethod
    def _derive_main_artist(albumartist, artist, prefer_last_segment=False):
        """Resolve one canonical "main" credit for grouping, from the albumartist and
        artist tags. albumartist wins whenever it names a real artist, since taggers
        curate it to a single clean credit; otherwise the artist tag is stripped of
        featured credits and split on combining separators. Which segment of a combined
        value is the main one has no universal answer -- pop convention lists the star
        first, classical convention often lists the ensemble first and the soloist or
        conductor last -- so prefer_last_segment decides rather than guessing. Falls back
        to the artist string unchanged when nothing matches, so unrelated artists never
        get bucketed together."""
        if albumartist:
            candidate = str(albumartist).strip()
            if MediaTrack._is_single_credit(candidate):
                return candidate
        if not artist:
            return artist
        value = str(artist).strip()
        if not value:
            return artist
        match = _MAIN_ARTIST_FEATURING_RE.search(value)
        if match:
            before = _MAIN_ARTIST_TRAILING_SEP_RE.sub('', value[:match.start()]).strip()
            if before:
                value = before
        segments = [seg.strip() for seg in _MAIN_ARTIST_SEPARATOR_RE.split(value) if seg.strip()]
        if len(segments) > 1:
            return segments[-1] if prefer_last_segment else segments[0]
        return value

    def get_main_artist(self):
        if self.main_artist is None:
            self.main_artist = MediaTrack._derive_main_artist(
                self.albumartist, self.artist,
                prefer_last_segment=config.main_artist_prefers_last_segment) or ""
        return self.main_artist

    def is_stream(self):
        return hasattr(self, "_is_stream") and self._is_stream

    @staticmethod
    def _prep_track_text(text):
        # TODO i18n to detect track language context
        text = re.sub(re.compile(" No. ?([0-9])"), _("Number \\1"), text)
        text = re.sub(re.compile("Nr. ?([0-9])"),  _("Number \\1"), text)
        text = re.sub(re.compile("( |^)TTS( |$)"),   _("\\1text to speech\\2"), text)
        text = re.sub(re.compile("( o| ?O)p. ([0-9])"), _(" Opus \\2"), text)
        # TODO replace foreign-language quotes that the TTS model can't handle with normal quotes
        # NOTE if there is a bracket, it's probably a specific kind of title
        return Utils.remove_ids(text, in_brackets=("[" in text))

    @staticmethod
    def extract_ints_from_start(s):
        maybe_track_index = ""
        counter = 0
        has_seen_space = False
        for c in s:
            if c.isdigit() and not has_seen_space:
                maybe_track_index += c
                counter += 1
            elif c.isalpha() and not has_seen_space:
                # i.e. 3rd Symphony, etc
                maybe_track_index = ""
                counter = 0
                break
            elif counter > 0 and (c == " " or c == "\n" or c == "\t" or c == ":" or c == "_"):
                counter += 1
                has_seen_space = True
            else:
                break

        if counter >= len(s) or len(maybe_track_index) == 0:
            return -1, -1, s

        if (s[counter] == "/" or s[counter] == "-") and len(s) > counter + 2 and s[counter+1].isdigit():
            # Track name form: 1-03 Track three from first CD
            maybe_album_index = int(maybe_track_index)
            _, maybe_track_index, maybe_title = MediaTrack.extract_ints_from_start(s[counter+1:])
            if len(maybe_title) > 0:
                return maybe_album_index, maybe_track_index, maybe_title

        return -1, int(maybe_track_index), str(s[counter:])

    def __str__(self) -> str:
        return str(self.title)

    def __eq__(self, value: object) -> bool:
        return isinstance(value, MediaTrack) and self.filepath == value.filepath

    def __hash__(self):
        return hash(self.filepath)

    def reload_from_file(self):
        """Re-read this track from its file, in place.

        Everything holding this object (the track cache, the library list, a
        playlist) sees the new values. Values derived from the file, such as
        volume and compilation name, are cleared and recomputed on next use; the
        session's extension flag is kept.
        """
        if getattr(self, "_is_stream", False) or not self.filepath or not os.path.isfile(self.filepath):
            raise FileNotFoundError(self.filepath)
        fresh = MediaTrack(self.filepath, self.parent_filepath)
        is_extended = getattr(self, "_is_extended", False)
        self.__dict__.clear()
        self.__dict__.update(fresh.__dict__)
        self._is_extended = is_extended

    def update_metadata(self, metadata):
        """
        Update the track's metadata using music_tag library.
        
        Args:
            metadata (dict): Dictionary containing the metadata to update.
                           Keys should match music_tag's field names.
        
        Returns:
            bool: True if update was successful, False otherwise
        """
        if not MUSIC_TAG_AVAILABLE:
            logger.warning(_("Cannot update metadata: music_tag library not available"))
            return False

        if self.get_is_video():
            logger.warning(_("Cannot update metadata: track is a video file"))
            return False

        try:
            # Validate numeric fields
            year = metadata.get('year')
            if year and not isinstance(year, int):
                try:
                    year = int(year)
                    if year < 0 or year > 9999:
                        logger.warning(_("Invalid year value: {0}").format(year))
                        return False
                except ValueError:
                    logger.warning(_("Invalid year format: {0}").format(year))
                    return False

            track_number = metadata.get('tracknumber')
            if track_number and not isinstance(track_number, int):
                try:
                    track_number = int(track_number)
                    if track_number < 0:
                        logger.warning(_("Invalid track number: {0}").format(track_number))
                        return False
                except ValueError:
                    logger.warning(_("Invalid track number format: {0}").format(track_number))
                    return False

            # Load the file with music_tag
            mfile = music_tag.load_file(self.filepath)

            # Handle artwork update if present
            if 'artwork' in metadata:
                try:
                    mfile['artwork'] = metadata['artwork']
                    self.artwork = metadata['artwork']  # Update local cache
                except Exception as e:
                    logger.warning(_("Failed to update artwork: {0}").format(str(e)))
                    return False

            # Map our metadata keys to music_tag keys
            tag_mapping = {
                'title': 'tracktitle',
                'album': 'album',
                'artist': 'artist',
                'albumartist': 'albumartist',
                'composer': 'composer',
                'genre': 'genre',
                'year': 'year',
                'tracknumber': 'tracknumber',
                'totaltracks': 'totaltracks',
                'discnumber': 'discnumber',
                'totaldiscs': 'totaldiscs',
                'lyrics': 'lyrics',
                'comment': 'comment'
            }

            # Update each field if it exists in the metadata
            for our_key, tag_key in tag_mapping.items():
                if our_key in metadata and metadata[our_key] is not None:
                    value = metadata[our_key]
                    if value == "" or value == -1:  # Handle empty strings and default numeric values
                        continue
                    try:
                        mfile[tag_key] = value
                    except Exception as e:
                        logger.warning(_("Failed to update {0}: {1}").format(tag_key, str(e)))

            # Save the changes
            mfile.save()

            # Update our local object with the new values
            for our_key, value in metadata.items():
                if hasattr(self, our_key) and value is not None:
                    if value != "" and value != -1:  # Only update if not empty/default
                        setattr(self, our_key, value)

            logger.info(_("Successfully updated metadata for {0}").format(self.title))
            return True

        except Exception as e:
            logger.error(_("Failed to update track metadata: {0}").format(str(e)))
            return False

    # ------------------------------------------------------------------
    # Filesystem rename helpers
    # ------------------------------------------------------------------

    #: Characters that are illegal in filenames on Windows or Unix.
    _INVALID_STEM_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')

    @staticmethod
    def extract_ids(stem: str) -> tuple:
        """Return ``(clean_stem, [id1, id2, …])`` with ID tags separated out.

        Example: ``"01. Title [FLAC] [2024]"`` → ``("01. Title", ["FLAC", "2024"])``
        """
        ids = [m.group(1) for m in MediaTrack._ID_PATTERN.finditer(stem)]
        clean = MediaTrack._ID_PATTERN.sub("", stem).strip()
        return clean, ids

    @staticmethod
    def reattach_ids(stem: str, ids: list) -> str:
        """Append *ids* back onto *stem* in their original bracket notation."""
        if not ids:
            return stem
        return stem + " " + " ".join(f"[{i}]" for i in ids)

    @staticmethod
    def sanitize_filename_stem(stem: str) -> str:
        """Return *stem* with filesystem-unsafe characters replaced by '_'.

        Strips leading/trailing whitespace and dots, replaces illegal
        characters with underscores, and collapses multiple consecutive
        underscores/spaces into one.
        """
        sanitized = MediaTrack._INVALID_STEM_RE.sub("_", stem)
        sanitized = sanitized.strip(" .")
        # Collapse runs of whitespace or underscores introduced by substitution
        sanitized = re.sub(r"_+", "_", sanitized)
        sanitized = re.sub(r" +", " ", sanitized)
        return sanitized

    def rename_file(self, new_stem: str) -> tuple:
        """Rename this audio file on disk.

        *new_stem* is the desired filename **without** the extension.
        The extension is preserved from the current file.

        Returns ``(True, new_filepath)`` on success,
        ``(False, error_message)`` on failure.
        """
        new_stem = self.sanitize_filename_stem(new_stem.strip())
        if not new_stem:
            return False, "New filename cannot be empty."

        # Strip the extension if the caller accidentally included it
        if new_stem.lower().endswith(self.ext.lower()):
            new_stem = new_stem[: -len(self.ext)]

        new_basename = new_stem + self.ext
        if new_basename == self.basename:
            return False, "New name is the same as the current filename."

        new_path = os.path.join(os.path.dirname(self.filepath), new_basename)
        from lib.path_move import destination_occupied, move_on_disk

        if destination_occupied(self.filepath, new_path):
            return False, f'A file named "{new_basename}" already exists in this directory.'

        try:
            move_on_disk(self.filepath, new_path)
        except OSError as exc:
            return False, f"Rename failed: {exc}"

        old_path = self.filepath
        self.filepath = new_path
        self.basename = new_basename

        # Propagate the path change to every filepath-keyed cache in the app.
        try:
            from muse.utils.filepath_update import propagate_file_rename
            propagate_file_rename(old_path, new_path)
        except Exception as exc:
            logger.warning(_("Cache propagation failed after file rename: {0}").format(exc))

        logger.info(_("Renamed track file: {0} → {1}").format(old_path, new_path))
        return True, new_path

    def rename_album_folder(self, new_folder_name: str) -> tuple:
        """Rename the album directory that contains this track.

        All sibling tracks whose DB paths share the same directory prefix are
        updated in a single SQL statement so the cache stays consistent.

        Returns ``(True, new_directory)`` on success,
        ``(False, error_message)`` on failure.
        """
        new_folder_name = self.sanitize_filename_stem(new_folder_name.strip())
        if not new_folder_name:
            return False, "New folder name cannot be empty."

        old_dir = os.path.dirname(os.path.abspath(self.filepath))
        parent_dir = os.path.dirname(old_dir)
        new_dir = os.path.join(parent_dir, new_folder_name)

        from lib.path_move import destination_occupied, move_on_disk, paths_equivalent

        if paths_equivalent(old_dir, new_dir):
            return False, "New folder name is the same as the current name."
        if destination_occupied(old_dir, new_dir):
            return False, f'A directory named "{new_folder_name}" already exists.'

        try:
            move_on_disk(old_dir, new_dir)
        except OSError as exc:
            return False, f"Rename failed: {exc}"

        # Update this track's own filepath before propagating so any
        # in-memory object comparisons use the new path.
        self.filepath = os.path.join(new_dir, self.basename)

        # Propagate the directory rename to every filepath-keyed cache.
        try:
            from muse.utils.filepath_update import propagate_directory_rename
            propagate_directory_rename(old_dir, new_dir)
        except Exception as exc:
            logger.warning(_("Cache propagation failed after directory rename: {0}").format(exc))

        logger.info(_("Renamed album folder: {0} → {1}").format(old_dir, new_dir))
        return True, new_dir

    def rename_artist_folder(self, new_artist_name: str) -> tuple:
        """Rename the artist directory (two levels above this track file).

        All albums and tracks beneath it are updated in every cache.
        **Warning:** affects every track by this artist in the library.

        Returns ``(True, new_artist_directory)`` or ``(False, error_message)``.
        """
        new_artist_name = self.sanitize_filename_stem(new_artist_name.strip())
        if not new_artist_name:
            return False, "New artist folder name cannot be empty."

        album_dir  = os.path.dirname(os.path.abspath(self.filepath))
        old_dir    = os.path.dirname(album_dir)   # artist dir
        parent_dir = os.path.dirname(old_dir)
        new_dir    = os.path.join(parent_dir, new_artist_name)

        from lib.path_move import destination_occupied, move_on_disk, paths_equivalent

        if paths_equivalent(old_dir, new_dir):
            return False, "New artist folder name is the same as the current name."
        if destination_occupied(old_dir, new_dir):
            return False, f'A directory named "{new_artist_name}" already exists.'

        try:
            move_on_disk(old_dir, new_dir)
        except OSError as exc:
            return False, f"Rename failed: {exc}"

        # Update this track's path before propagating.
        self.filepath = os.path.join(
            new_dir, os.path.basename(album_dir), self.basename
        )

        try:
            from muse.utils.filepath_update import propagate_directory_rename
            propagate_directory_rename(old_dir, new_dir)
        except Exception as exc:
            logger.warning(_("Cache propagation failed after artist folder rename: {0}").format(exc))

        logger.info(_("Renamed artist folder: {0} → {1}").format(old_dir, new_dir))
        return True, new_dir


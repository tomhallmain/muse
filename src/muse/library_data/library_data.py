from datetime import datetime
from typing import Dict, List, NamedTuple, Optional, Tuple
import copy
import glob
import hashlib
import json
import os
import pickle
import re
import threading
import time
import traceback

from muse.core.pickle_compat import load_pickle
from muse.integrations.extension_manager import ExtensionManager
from muse.library_data.artist import artists_data
from muse.library_data.composer import composers_data
from muse.library_data.form import forms_data
from muse.library_data.genre import genre_data
from muse.library_data.instrument import instruments_data
from muse.library_data.library_data_callbacks import LibraryDataCallbacks
from muse.library_data.media_track import MediaTrack
from muse.library_data.track_embedding_store import (
    get_store, reset_store, semantic_fields, semantic_recall_enabled, track_text,
)
from muse.utils.app_info_cache import app_info_cache
from lib.cache_paths import resolve_cache_file
from muse.utils.config import config
from muse.utils.globals import MediaFileType, PlaylistSortType
from lib.logging_setup import get_logger
from lib.utils import Utils
from lib.translations import I18N

_ = I18N._

logger = get_logger(__name__)


# Share of the blended result score that the embedding signal carries. The
# lexical tiers are 0, 1 and 2, so normalised a tier step is worth
# 0.5 * (1 - weight) while the embedding can move a result by at most the weight
# itself. At 1/3 or above a tier-2 hit could overtake a tier-0 one; 0.3 keeps the
# step (0.35) wider than the span (0.30), so the tier hierarchy always holds and
# the embedding only orders results within a tier.
SEARCH_EMBEDDING_WEIGHT = 0.3

# What an "all" free-text query is compared against, since it has no field of
# its own. These four identify a particular recording; genre, instrument and
# form are matched by the search too, but describe a category the track belongs
# to rather than the track, so they are left out of the comparison text.
SEARCH_EMBEDDING_ALL_ATTRS = ("searchable_title", "searchable_artist",
                              "searchable_composer", "searchable_album")


class _EmbeddingRanking(NamedTuple):
    """Similarity per result filepath, with what it was computed from.

    Field and query are kept so a later sort can tell whether the scores still
    belong to what it is sorting; the filepath keys say which results they cover.
    """

    field: str
    query: str
    scores: Dict[str, float]


class LibraryDataSearch:
    def __init__(self, all="", title="", album="", artist="", composer="", genre="", instrument="", form="",
                 catalogue="",
                 selected_track_path=None, stored_results_count=0, max_results=200, id=None, offset=0):
        self.all = all.lower()
        self.title = title.lower()
        self.album = album.lower()
        self.artist = artist.lower()
        self.composer = composer.lower()
        self.genre = genre.lower()
        self.instrument = instrument.lower()
        self.form = form.lower()
        self.catalogue = catalogue.lower()
        # Comma-separated terms per field ("-" prefix = must be absent), split
        # once here rather than per track in test(), which runs per-track.
        self._field_terms: Dict[str, Tuple[List[str], List[str]]] = {
            name: self._parse_terms(getattr(self, name))
            for name in ("all", "title", "album", "artist", "composer", "genre", "instrument", "form", "catalogue")
        }
        self.stored_results_count = stored_results_count
        self.selected_track_path = selected_track_path
        self.max_results = max_results
        self.id = id
        self.offset = offset  # Offset for pagination

        self.results = []
        self.total_matches_count = 0  # Total matches found (including skipped ones)
        self._embedding_ranking: Optional[_EmbeddingRanking] = None

    def is_valid(self):
        all_fields_empty = True
        for name in ["all", "title", "album", "artist", "composer", "genre", "instrument", "form", "catalogue"]:
            field = getattr(self, name)
            if field is not None and field.strip() != "":
                all_fields_empty = False
                break
        if all_fields_empty:
            return False
        return self.selected_track_path is None or os.path.isfile(self.selected_track_path)

    def set_stored_results_count(self):
        self.stored_results_count = len(self.results)
        logger.info(f"Stored count for {self}: {self.get_readable_stored_results_count()}")

    def get_readable_stored_results_count(self) -> str:
        if self.stored_results_count > self.max_results:
            results_str = f"{self.max_results}+"
        else:
            results_str = str(self.stored_results_count)
        return _("({0} results)").format(results_str)

    def set_selected_track_path(self, track):
        assert track is not None
        self.selected_track_path = str(track.filepath)
        logger.info(f"Set selected track path on {self}: {self.selected_track_path}")

    @staticmethod
    def _parse_terms(raw: str) -> Tuple[List[str], List[str]]:
        """Split "a, -b, c" into (["a", "c"], ["b"]). Terms reduced to "" by stripping the "-" are dropped."""
        positive: List[str] = []
        negative: List[str] = []
        for part in raw.split(","):
            part = part.strip()
            if not part:
                continue
            if part[0] == "-":
                part = part[1:].strip()
                if part:
                    negative.append(part)
            else:
                positive.append(part)
        return positive, negative

    @staticmethod
    def _terms_match(track_value: str, positive_terms: List[str], negative_terms: List[str]) -> bool:
        for term in positive_terms:
            if term not in track_value:
                return False
        for term in negative_terms:
            if term in track_value:
                return False
        return True

    @staticmethod
    def _any_field_contains(term: str, fields: List[Optional[str]]) -> bool:
        for field in fields:
            if field is not None and term in field:
                return True
        return False

    def test(self, audio_track):
        # Check if we've collected enough results for this page (max_results + 1 to detect if there are more)
        if len(self.results) > self.max_results:
            return None

        # Track total matches (including skipped ones)
        is_match = False

        # NOTE - don't use _get_searchable_track_attr here because would be slower
        if len(self.all) > 0:
            positive_terms, negative_terms = self._field_terms["all"]
            fields = [audio_track.searchable_title, audio_track.searchable_artist,
                      audio_track.searchable_composer, audio_track.searchable_album,
                      audio_track.searchable_genre, audio_track.get_instrument(), audio_track.get_form()]
            is_match = True
            for term in positive_terms:
                if not self._any_field_contains(term, fields):
                    is_match = False
                    break
            if is_match:
                for term in negative_terms:
                    if self._any_field_contains(term, fields):
                        is_match = False
                        break
        else:
            attrs_to_get = []
            if len(self.title) > 0:
                attrs_to_get.append(("title", "searchable_title"))
            if len(self.album) > 0:
                attrs_to_get.append(("album", "searchable_album"))
            if len(self.artist) > 0:
                attrs_to_get.append(("artist", "searchable_artist"))
            if len(self.composer) > 0:
                attrs_to_get.append(("composer", "searchable_composer"))
            if len(self.genre) > 0:
                attrs_to_get.append(("genre", "searchable_genre"))
            if len(self.instrument) > 0:
                attrs_to_get.append(("instrument", "get_instrument"))
            if len(self.form) > 0:
                attrs_to_get.append(("form", "get_form"))
            if len(self.catalogue) > 0:
                attrs_to_get.append(("catalogue", "get_catalogue"))

            is_match = True
            for search_attr, track_attr in attrs_to_get:
                track_value = getattr(audio_track, track_attr)
                if track_attr.startswith("get_"):
                    track_value = track_value()
                if track_value is None or track_value.strip() == "":
                    is_match = False
                    break
                positive_terms, negative_terms = self._field_terms[search_attr]
                if not self._terms_match(track_value, positive_terms, negative_terms):
                    is_match = False
                    break

        if is_match:
            self.total_matches_count += 1
            
            # Only add to results if we're past the offset and haven't exceeded max_results + 1
            if self.total_matches_count > self.offset:
                self.results.append(audio_track)
                return True
            else:
                # Match found but we're still skipping due to offset
                return True  # Continue searching
        
        return False

    def get_results(self):
        return self.results

    def sort_results_by(self, attr=None):
        if len(self.results) == 0 or (attr is not None and attr.strip() == ""):
            return
        search_field, track_attr = self._resolve_sort_field(attr)
        if search_field is None:
            logger.info("No sortable attribute in search query.")
            return
        embedding_scores = self._usable_embedding_scores(search_field)

        if track_attr is None:
            # The "all" field has no single track value to compare, so similarity
            # is the only ordering it can have. Without it these results keep the
            # order the library was scanned in.
            if embedding_scores is None:
                logger.info("No embedding scores for the all-field search, leaving the scan order.")
                return
            self.results.sort(key=lambda track: (-embedding_scores.get(str(track.filepath), 0.0),
                                                 track.filepath))
            return

        search_value = getattr(self, search_field, "")
        is_callable = callable(getattr(self.results[0], track_attr))

        def _sort_key(track):
            val = getattr(track, track_attr)
            if is_callable:
                val = val()
            val_str = val if val is not None else ""
            relevance = self._match_relevance(val_str, search_value)
            if embedding_scores is not None:
                similarity = embedding_scores.get(str(track.filepath), 0.0)
                relevance = ((relevance / 2.0) * (1.0 - SEARCH_EMBEDDING_WEIGHT)
                             + (1.0 - similarity) * SEARCH_EMBEDDING_WEIGHT)
            return (relevance, val_str, track.filepath)

        self.results.sort(key=_sort_key)

    def _resolve_sort_field(self, attr=None) -> Tuple[Optional[str], Optional[str]]:
        """The (search field, track attribute) a sort should use.

        The track attribute is None for the "all" field, which no single track
        value corresponds to. Named fields resolve first, so "all" is only
        reached when none of them is populated.
        """
        if attr is not None:
            return attr, self._get_searchable_track_attr(attr)
        for _attr in ["title", "album", "artist", "composer", "genre", "instrument", "form", "catalogue"]:
            if len(getattr(self, _attr)) > 0:
                return _attr, self._get_searchable_track_attr(_attr)
        if len(self.all) > 0:
            return "all", None
        return None, None

    def compute_embedding_scores(self, attr=None) -> bool:
        """Score every result by embedding similarity to the query, 0.0 to 1.0.

        The first call loads the embedding model, which pulls in torch, so this
        belongs on the background thread that ran the search and never on the UI
        thread. Never raises: on any failure the scores stay unset and sorting
        falls back to the lexical tiers alone. Nothing is persisted -- the
        vectors are built for this result set and discarded.
        """
        if not getattr(config, "search_enable_embedding_ranking", True):
            return False
        if len(self.results) == 0:
            return False
        try:
            search_field, track_attr = self._resolve_sort_field(attr)
            if search_field is None:
                return False
            query_text = self._embedding_query_text(search_field)
            if not query_text:
                return False
            scores: Dict[str, float] = {}
            texts: List[str] = []
            scored_paths: List[str] = []
            for track in list(self.results):
                filepath = str(track.filepath)
                text = self._embedding_track_text(track, search_field, track_attr)
                if text:
                    texts.append(text)
                    scored_paths.append(filepath)
                else:
                    # Nothing to compare against, but still recorded, so the
                    # scores cover the whole result set they are bound to.
                    scores[filepath] = 0.0
            if not texts:
                return False
            from muse.core.track_affinity import cosine_similarity, embed_texts
            vectors = embed_texts([query_text] + texts)
            if not vectors or len(vectors) != len(texts) + 1:
                return False
            for filepath, vector in zip(scored_paths, vectors[1:]):
                similarity = cosine_similarity(vectors[0], vector)
                if similarity is None:
                    return False
                # Opposed vectors carry no more meaning here than unrelated ones.
                scores[filepath] = max(0.0, min(1.0, similarity))
        except Exception as e:
            logger.warning(_("Embedding ranking of search results failed, keeping the lexical order: {0}").format(e))
            return False
        self._embedding_ranking = _EmbeddingRanking(search_field, query_text, scores)
        return True

    def _usable_embedding_scores(self, search_field: str) -> Optional[Dict[str, float]]:
        """The embedding scores if they still belong to what is being sorted.

        They do when they were computed for this field and this query text and
        cover every current result. A column switch, an edited query or a "Load
        more" page breaks one of those, and applying a score to the wrong result
        is worse than sorting without one.
        """
        ranking = self._embedding_ranking
        if ranking is None or ranking.field != search_field:
            return None
        if ranking.query != self._embedding_query_text(search_field):
            return None
        for track in self.results:
            if str(track.filepath) not in ranking.scores:
                return None
        return ranking.scores

    def semantic_query_text(self, search_field: str) -> str:
        """The query's positive terms as plain text, or "" if it has none.

        Only the positive terms: negative ones state what must be absent, which
        no similarity comparison can express.
        """
        positive, _negative = self._field_terms.get(search_field, ([], []))
        return ", ".join(positive)

    def _embedding_query_text(self, search_field: str) -> str:
        """The query as the text to embed for ranking, or "" if there is none."""
        query = self.semantic_query_text(search_field)
        if not query:
            return ""
        return query if search_field == "all" else f"{search_field}: {query}"

    def _embedding_track_text(self, track, search_field: str, track_attr: Optional[str]) -> str:
        """One result as the text to embed, or "" if it has nothing to compare.

        Named fields are labelled the same way the query is, so "sonata" as a
        form and "sonata" in a title are not read as the same thing.
        """
        if track_attr is None:
            values = []
            for name in SEARCH_EMBEDDING_ALL_ATTRS:
                value = getattr(track, name, None)
                if value and str(value).strip():
                    values.append(str(value).strip())
            return ", ".join(values)
        value = getattr(track, track_attr, None)
        if callable(value):
            value = value()
        value = str(value).strip() if value else ""
        return f"{search_field}: {value}" if value else ""

    @staticmethod
    def _match_relevance(value: str, query: str) -> int:
        """Score how well *query* matches inside *value*.

        Returns 0 (starts with query), 1 (word-boundary match),
        or 2 (substring / no match).
        """
        if not query or not value:
            return 2
        v = value.lower()
        if v.startswith(query):
            return 0
        idx = v.find(query)
        if idx > 0 and not v[idx - 1].isalnum():
            return 1
        return 2

    @staticmethod
    def _get_searchable_track_attr(search_attr) -> str:
        if search_attr == "title":
            return "searchable_title"
        elif search_attr == "album":
            return "searchable_album"
        elif search_attr  == "artist":
            return "searchable_artist"
        elif search_attr == "composer":
            return "searchable_composer"
        elif search_attr == "genre":
            return "searchable_genre"
        elif search_attr == "instrument":
            return "get_instrument"
        elif search_attr  == "form":
            return "get_form"
        elif search_attr == "catalogue":
            return "get_catalogue"
        else:
            raise Exception(f"Invalid search attribute: {search_attr}")

    def get_playlist_sort_type(self) -> PlaylistSortType:
        if len(self.title) > 0:
            return PlaylistSortType.TITLE
        elif len(self.album) > 0:
            return PlaylistSortType.ALBUM_SHUFFLE
        elif len(self.catalogue) > 0:
            return PlaylistSortType.CATALOGUE_SHUFFLE
        elif len(self.artist) > 0:
            return PlaylistSortType.ARTIST_SHUFFLE
        elif len(self.composer) > 0:
            return PlaylistSortType.COMPOSER_SHUFFLE
        elif len(self.genre) > 0:
            return PlaylistSortType.GENRE_SHUFFLE
        elif len(self.instrument) > 0:
            return PlaylistSortType.INSTRUMENT_SHUFFLE
        elif len(self.form) > 0:
            return PlaylistSortType.FORM_SHUFFLE
        else:
            return PlaylistSortType.RANDOM

    def get_first_available_track(self):
        for track in self.results:
            if not track.is_invalid():
                return track
        return None

    def __str__(self) -> str:
        out = ""
        for _attr in ["all", "title", "album", "artist", "composer", "genre", "instrument", "form", "catalogue"]:
            if len(getattr(self, _attr)) > 0:
                out += _attr + ": \"" + getattr(self, _attr) + "\", "
        return out[:-2]

    def get_inferred_sort_type(self) -> PlaylistSortType:
        """Infer the best PlaylistSortType from the populated search fields."""
        return PlaylistSortType.get_largest_scope_from_search_fields(
            composer=self.composer,
            artist=self.artist,
            genre=self.genre,
            instrument=self.instrument,
            form=self.form,
            album=self.album,
            catalogue=self.catalogue,
        )

    def matches_no_selected_track_path(self, value: object) -> bool:
        if not isinstance(value, LibraryDataSearch):
            return False
        for key in self.__dict__.keys():
            if key not in ("results", "stored_results_count", "selected_track_path", "_field_terms",
                           "_embedding_ranking") and getattr(value, key) != getattr(self, key):
                return False
        return True

    # Derived from the other fields, not independent state -- excluded here
    # the same way results/stored_results_count/total_matches_count/offset are.
    _NON_IDENTITY_KEYS = ("results", "stored_results_count", "total_matches_count", "offset", "_field_terms",
                          "_embedding_ranking")

    def __eq__(self, value: object) -> bool:
        if not isinstance(value, LibraryDataSearch):
            return False
        for key in self.__dict__.keys():
            if key not in self._NON_IDENTITY_KEYS and getattr(value, key) != getattr(self, key):
                return False
        return True

    def __hash__(self):
        hash = 0
        for key in self.__dict__.keys():
            if key not in self._NON_IDENTITY_KEYS:
                hash += getattr(self, key).__hash__()
        return hash

    def to_json(self):
        if self.stored_results_count == 0:
            self.set_stored_results_count()
        return {
            "all": self.all,
            "title": self.title,
            "album": self.album,
            "artist": self.artist,
            "composer": self.composer,
            "genre": self.genre,
            "instrument": self.instrument,
            "form": self.form,
            "catalogue": self.catalogue,
            "selected_track_path": self.selected_track_path,
            "stored_results_count": self.stored_results_count,
            "max_results": self.max_results,
            "id": self.id,
        }

    @staticmethod
    def from_json(json):
        return LibraryDataSearch(**json)


class LibraryData:
    extension_thread_started = False
    DIRECTORIES_CACHE = {}
    MEDIA_TRACK_CACHE = {}
    all_tracks = [] # this list should be contained within the values of MEDIA_TRACK_CACHE, but may not be equivalent to the values
    # (album, directory) pairs scanned and found to have no artwork on any track.
    # Without this an album that will never yield artwork is rescanned once for
    # every track played from it. Keyed by directory as well as name because the
    # same album name occurs in unrelated directories, and one artless directory
    # must not suppress a namesake elsewhere. Kept in memory only, so artwork
    # added outside the app is picked up on the next launch rather than needing
    # this to be invalidated.
    albums_without_artwork: set = set()
    # (album, directory) -> membership fingerprint of a finished consistency
    # pass. A match means every albummate already holds the best image the set
    # has; a track added or removed changes it and the pass runs again. In
    # memory only, as for albums_without_artwork.
    albums_checked: dict = {}
    # Digest characters kept per album, rather than the filepaths themselves.
    # 64 bits makes a collision -- a check wrongly skipped -- negligible.
    ALBUM_FINGERPRINT_LENGTH = 16
    # column -> {value: track count}, filled in as values are asked for. Group
    # sizes only change when the library is rescanned, so this lives for the
    # session rather than being re-queried on every sort.
    GROUP_SIZE_CACHE: dict = {}
    # Grouping attributes that are stored rather than derived. The main artist
    # and the catalogue are computed from other tags, so neither can be counted
    # with a GROUP BY and callers fall back to their own totals.
    GROUP_SIZE_COLUMNS = ("album", "artist", "composer", "genre", "form", "instrument")
    get_tracks_lock = threading.Lock()
    CACHE_FILENAME = "app_media_track_cache"
    DIRECTORIES_CACHE_FILENAME = "app_directories_cache"
    DIRECTORIES_CACHE_KEY = "directories_cache"  # Keep for migration/backward compatibility
    LIBRARY_REFRESH_TIME_KEY = "library_refresh_time"
    _directory_cache_loaded = False

    @staticmethod
    def media_track_cache_path() -> str:
        return resolve_cache_file(LibraryData.CACHE_FILENAME)

    @staticmethod
    def directories_cache_path() -> str:
        return resolve_cache_file(LibraryData.DIRECTORIES_CACHE_FILENAME)

    @staticmethod
    def store_caches():
        from muse.utils.db import get_connection
        conn = get_connection()
        now = time.time()

        # Directories
        try:
            rows = [
                (path, json.dumps(files), now)
                for path, files in LibraryData.DIRECTORIES_CACHE.items()
            ]
            conn.executemany(
                "INSERT OR REPLACE INTO directories (path, files, scanned_at) VALUES (?, ?, ?)",
                rows,
            )
            conn.commit()
            logger.debug("Stored %d directory entries to DB", len(rows))
        except Exception as e:
            logger.error(_("Error storing directories cache to DB: {0}").format(e))

        # Media tracks — column list is derived from to_db_row() so schema changes
        # only need to be made in one place (MediaTrack.to_db_row).
        try:
            rows = []
            for filepath, track in LibraryData.MEDIA_TRACK_CACHE.items():
                try:
                    r = track.to_db_row()
                    r["scanned_at"] = now
                    rows.append(r)
                except Exception as e:
                    logger.warning(_("Skipping track {0} for DB store: {1}").format(filepath, e))
            if rows:
                cols = list(rows[0].keys())
                sql = (
                    f"INSERT OR REPLACE INTO media_tracks "
                    f"({', '.join(cols)}) VALUES ({', '.join(['?'] * len(cols))})"
                )
                conn.executemany(sql, [tuple(r[c] for c in cols) for r in rows])
                conn.commit()
                logger.debug("Stored %d tracks to DB", len(rows))
        except Exception as e:
            logger.error(_("Error storing media track cache to DB: {0}").format(e))

    @staticmethod
    def load_directory_cache(force_reload=False):
        # Prevent double loading unless force_reload is True
        if LibraryData._directory_cache_loaded and not force_reload:
            return
        
        # Reset flag if forcing reload
        if force_reload:
            LibraryData._directory_cache_loaded = False
        
        # Try loading from DB first
        try:
            from muse.utils.db import get_connection
            rows = get_connection().execute(
                "SELECT path, files FROM directories"
            ).fetchall()
            if rows:
                LibraryData.DIRECTORIES_CACHE = {r["path"]: json.loads(r["files"]) for r in rows}
                logger.debug("Loaded %d directory entries from DB", len(rows))
                LibraryData._directory_cache_loaded = True
                return
        except Exception as e:
            logger.warning(_("Failed to load directories cache from DB: {0}").format(e))

        # Fallback: try loading from pickle file
        try:
            directories_path = LibraryData.directories_cache_path()
            if os.path.exists(directories_path):
                with open(directories_path, "rb") as f:
                    LibraryData.DIRECTORIES_CACHE = load_pickle(f)
                logger.debug(f"Loaded directories cache from {directories_path}")
                LibraryData._directory_cache_loaded = True
                return
        except Exception as e:
            logger.warning(_("Failed to load directories cache from pickle file: {0}").format(e))
        
        # Fallback: try loading from app_info_cache (for migration from old format)
        try:
            cached_data = app_info_cache.get(LibraryData.DIRECTORIES_CACHE_KEY, default_val={})
            if cached_data:
                # Make a deep copy to avoid reference issues that could cause duplication
                LibraryData.DIRECTORIES_CACHE = copy.deepcopy(cached_data)
                logger.info("Loaded directories cache from app_info_cache (migrating to pickle file)")
                # Migrate to pickle file
                try:
                    with open(LibraryData.directories_cache_path(), "wb") as f:
                        pickle.dump(LibraryData.DIRECTORIES_CACHE, f)
                    # Remove from app_info_cache to free up memory and persist immediately
                    app_info_cache.set(LibraryData.DIRECTORIES_CACHE_KEY, {})
                    try:
                        app_info_cache.store()
                        logger.info("Migrated directories cache to pickle file and removed from app_info_cache")
                    except Exception as e:
                        logger.warning(_("Migrated directories cache but failed to persist removal from app_info_cache: {0}").format(e))
                except Exception as e:
                    logger.warning(_("Failed to migrate directories cache to pickle file: {0}").format(e))
                LibraryData._directory_cache_loaded = True
                return
        except Exception as e:
            logger.debug(f"Failed to load directories cache from app_info_cache: {e}")
        
        # If both fail, start with empty cache
        LibraryData.DIRECTORIES_CACHE = {}
        LibraryData._directory_cache_loaded = True
    
    @staticmethod
    def get_group_sizes(column: str, values) -> dict:
        """How many library tracks carry each of *values* for *column*.

        The library total, not the playlist's: a playlist holding one track of a
        fifteen-track album should not read as having played the album through.

        Returns what it could find; a value absent from the result has no answer
        and the caller decides what that means. Never raises -- this refines a
        decision that is already correct without it.
        """
        if column not in LibraryData.GROUP_SIZE_COLUMNS:
            return {}
        wanted = {v for v in values if v}
        if not wanted:
            return {}
        cached = LibraryData.GROUP_SIZE_CACHE.setdefault(column, {})
        missing = [v for v in wanted if v not in cached]
        if missing:
            try:
                from muse.utils.db import get_connection
                # Chunked: SQLite caps host parameters per statement, and an
                # overlap set can be larger than that cap on a big playlist.
                for start in range(0, len(missing), 500):
                    chunk = missing[start:start + 500]
                    placeholders = ",".join("?" * len(chunk))
                    rows = get_connection().execute(
                        f"SELECT {column} AS value, COUNT(*) AS n FROM media_tracks "
                        f"WHERE {column} IN ({placeholders}) GROUP BY {column}",
                        chunk,
                    ).fetchall()
                    for row in rows:
                        cached[row["value"]] = row["n"]
                    # Values the library does not know are cached as unknown, so a
                    # miss is not re-queried for every sort.
                    for value in chunk:
                        cached.setdefault(value, 0)
            except Exception as e:
                logger.warning(_("Could not read group sizes for {0}: {1}").format(column, e))
        return {v: cached[v] for v in wanted if cached.get(v)}

    @staticmethod
    def load_media_track_cache():
        # Try loading from DB first
        try:
            from muse.utils.db import get_connection
            rows = get_connection().execute("SELECT * FROM media_tracks").fetchall()
            if rows:
                LibraryData.MEDIA_TRACK_CACHE = {
                    r["filepath"]: MediaTrack.from_db_row(r) for r in rows
                }
                logger.debug("Loaded %d tracks from DB", len(rows))
                return
        except Exception as e:
            logger.warning(_("Failed to load media track cache from DB: {0}").format(e))

        # Fallback: try loading from pickle file
        try:
            with open(LibraryData.media_track_cache_path(), "rb") as f:
                LibraryData.MEDIA_TRACK_CACHE = load_pickle(f)
        except FileNotFoundError:
            logger.info(_("No media track cache found, creating new one"))

    @staticmethod
    def get_cache_update_time():
        """Get the last modification time of the media track cache file."""
        # First try to get the actual library refresh time from app_info_cache
        refresh_time_str = app_info_cache.get(LibraryData.LIBRARY_REFRESH_TIME_KEY)
        if refresh_time_str:
            try:
                return datetime.fromisoformat(refresh_time_str)
            except Exception as e:
                logger.warning(_("Error parsing library refresh time: {0}").format(e))
        
        # Fallback to file modification time if no refresh time is recorded
        media_cache_path = LibraryData.media_track_cache_path()
        if os.path.exists(media_cache_path):
            try:
                mtime = os.path.getmtime(media_cache_path)
                return datetime.fromtimestamp(mtime)
            except Exception as e:
                logger.warning(_("Error getting cache file modification time: {0}").format(e))
                return None
        return None

    @staticmethod
    def _record_library_refresh_time():
        """Record the current time as the library refresh time in app_info_cache."""
        try:
            current_time = datetime.now()
            app_info_cache.set(LibraryData.LIBRARY_REFRESH_TIME_KEY, current_time.isoformat())
        except Exception as e:
            logger.warning(_("Error recording library refresh time: {0}").format(e))

    @staticmethod
    def get_directory_files(directory, rescan=False):
        if directory not in LibraryData.DIRECTORIES_CACHE or rescan:
            files = glob.glob(os.path.join(directory, "**/*"), recursive = True)
            LibraryData.DIRECTORIES_CACHE[directory] = files
        else:
            files = LibraryData.DIRECTORIES_CACHE[directory]
            # Even for cached results, verify file existence
            missing_files = [f for f in files if not os.path.exists(f)]
            if missing_files:
                logger.warning(_("Found {0} missing files in cache for {1}. Consider refreshing the cache.").format(len(missing_files), directory))
                files = [f for f in files if os.path.exists(f)]
                LibraryData.DIRECTORIES_CACHE[directory] = files
        return list(files)

    @staticmethod
    def get_all_filepaths(directories, rescan=False):
        l = []
        total_media_files_count = 0
        for directory in directories:
            for f in LibraryData.get_directory_files(directory, rescan=rescan):
                if MediaFileType.is_media_filetype(f):
                    l += [os.path.join(directory, f)]
                    total_media_files_count += 1
                    if total_media_files_count > 100000: # TODO maybe make this limit configurable
                        break
                elif config.debug and os.path.isfile(f):
                    logger.info("Skipping non-media file: " + f)
        return l

    @staticmethod
    def get_all_tracks(rescan=False, app_actions=None, search_status_callback=None):
        """The library's tracks, built once and then reused.

        `rescan` re-lists the library directories to pick up added and removed
        files. Details already cached for a file still present are kept; only
        files new to the cache are read, so a file changed in place keeps its
        cached details until reload_track re-reads it.
        """
        # The app_actions.update_extension_status callback is used to update the status on the main window
        # while the search_status_callback is used to update the status on the search window.
        # If both are provided, both will be called for progress updates.
        any_callback = search_status_callback or (app_actions and app_actions.update_extension_status)
        if rescan:
            LibraryData.DIRECTORIES_CACHE = {}
            # Neither memo looks again on its own at artwork gained outside the app.
            LibraryData.albums_checked = {}
            LibraryData.albums_without_artwork = set()
            reset_store()
            if app_actions is not None:
                app_actions.update_extension_status(_("Updating tracks"))
        with LibraryData.get_tracks_lock:
            if len(LibraryData.all_tracks) == 0 or rescan:
                all_directories = config.get_all_directories()
                all_filepaths = LibraryData.get_all_filepaths(all_directories, rescan=rescan)
                total_files = len(all_filepaths)
                
                if rescan:
                    LibraryData.all_tracks = []
                
                # Process files with progress updates
                for i, filepath in enumerate(all_filepaths):
                    # Call status callback every 1000 files or at the end
                    if any_callback and (i % 1000 == 999 or i == total_files - 1):
                        try:
                            message = _("Refreshing cache... ({0}/{1} files)").format(i + 1, total_files)
                            if search_status_callback:
                                search_status_callback(message)
                            if app_actions:
                                app_actions.update_extension_status(message)
                        except Exception as e:
                            logger.error(_("Error in status callback: {0}").format(e))
                    
                    track = LibraryData.get_track(filepath)
                    if track is not None:
                        LibraryData.all_tracks.append(track)
                
                # Write any collected errors to file after cache refresh
                MediaTrack.write_errors_to_file()
                
                # Record the library refresh time in app_info_cache
                LibraryData._record_library_refresh_time()
            return LibraryData.all_tracks

    @staticmethod
    def reload_track(track):
        """Re-read one track from its file, for a file changed since it was cached."""
        track.reload_from_file()
        cached = LibraryData.MEDIA_TRACK_CACHE.get(track.filepath)
        if cached is not None and cached is not track:
            cached.reload_from_file()
        # Lets the next semantic search re-encode this track's changed text.
        reset_store()

    @staticmethod
    def get_track(filepath):
        if filepath in LibraryData.MEDIA_TRACK_CACHE:
            return LibraryData.MEDIA_TRACK_CACHE[filepath]
        elif filepath is None:
            return None
        else:
            track = MediaTrack(filepath)
            LibraryData.MEDIA_TRACK_CACHE[filepath] = track
            return track


    def __init__(self, app_actions=None):
        LibraryData.load_directory_cache()
        self.artists = artists_data
        self.composers = composers_data
        self.forms = forms_data
        self.genres = genre_data
        self.instruments = instruments_data
        self.app_actions = app_actions
        self.data_callbacks = LibraryDataCallbacks(
            LibraryData.get_all_filepaths,
            LibraryData.get_all_tracks,
            LibraryData.get_track,
            self,
        )
        self.extension_manager = ExtensionManager(self.app_actions, self.data_callbacks)

    def do_search(self, library_data_search, rescan=False, completion_callback=None,
                  search_status_callback=None, semantic_recall=False):
        if not isinstance(library_data_search, LibraryDataSearch):
            raise TypeError('Library data search must be of type LibraryDataSearch')
        if not library_data_search.is_valid():
            logger.warning(_("Invalid search query"))
            return library_data_search

        logger.info(f"Searching for tracks matching query {library_data_search}")

        # Get all tracks first to ensure cache is up to date
        all_tracks = LibraryData.get_all_tracks(rescan=rescan, search_status_callback=search_status_callback)
        total_files = len(all_tracks)

        if search_status_callback:
            search_status_callback("Searching for tracks...")
        
        # Search through tracks
        for i, audio_track in enumerate(all_tracks):
            # Call status callback every 5000 files or at the end
            if search_status_callback and (i % 5000 == 4999 or i == total_files - 1):
                try:
                    search_status_callback(_(
                        "Searching for tracks... ({0} files searched, {1} files may be remaining)").format(i + 1, total_files - i))
                except Exception as e:
                    logger.error(_("Error in status callback: {0}").format(e))

            if library_data_search.test(audio_track) is None:
                break

        if semantic_recall:
            # Index progress goes to the main window's status, not the search's
            # own label: the build outlives the search that started it, and that
            # label is destroyed as soon as the results are drawn.
            build_status_callback = getattr(self.app_actions, "update_extension_status", None) \
                if self.app_actions is not None else None
            self._add_semantic_results(library_data_search, all_tracks, build_status_callback)

        library_data_search.set_stored_results_count()
        
        # Call the completion callback if provided
        if completion_callback:
            try:
                completion_callback(library_data_search)
            except Exception as e:
                logger.error(_("Error in search callback: {0}").format(e))
                
        return library_data_search

    @staticmethod
    def _add_semantic_results(library_data_search, all_tracks, build_status_callback=None):
        """Append tracks the substring filter rejected but whose field value reads
        as close to the query.

        Additive only, and only on the first page: a later page would duplicate
        what the first one added or reshuffle it. Never raises -- a failure here
        leaves the literal results exactly as they were.

        Negative terms are re-applied to what comes back. They state what must be
        absent, which the similarity comparison cannot express, so without this a
        "-requiem" would exclude requiems from the literal pass and let them back
        in through this one.
        """
        if not semantic_recall_enabled() or library_data_search.offset > 0:
            return
        try:
            search_field, track_attr = library_data_search._resolve_sort_field()
            if search_field is None or track_attr is None:
                return
            if search_field not in semantic_fields():
                return
            query_text = library_data_search.semantic_query_text(search_field)
            if not query_text:
                return
            store = get_store()
            store.ensure_built(search_field, all_tracks, track_attr,
                               status_callback=build_status_callback)
            matches = store.query(search_field, query_text)
            if not matches:
                return
            _positive, negative_terms = library_data_search._field_terms.get(search_field, ([], []))
            known = {str(track.filepath) for track in library_data_search.results}
            tracks_by_path = {str(track.filepath): track for track in all_tracks}
            added = 0
            for filepath, _score in matches:
                if filepath in known:
                    continue
                track = tracks_by_path.get(filepath)
                if track is None:
                    continue
                value = track_text(track, track_attr)
                if any(term in value for term in negative_terms):
                    continue
                library_data_search.results.append(track)
                known.add(filepath)
                added += 1
            if added > 0:
                logger.info(f"Added {added} tracks by {search_field} similarity "
                            f"that the literal search did not match")
        except Exception as e:
            logger.warning(_("Semantic recall failed, the search stays literal: {0}").format(e))

    def resolve_track(self, media_track):
        # Find any highly similar tracks in the library to this track.
        # Especially in the case that two master directories contain the same track files,
        # we want to prioritise the track in the master directory that contains the
        # most complete information (album art, lyrics, audio quality, etc).
        pass # TODO

    def start_extensions_thread(self, initial_sleep=True, rescan=False, voice=None):
        if LibraryData.extension_thread_started:
            return
        LibraryData.get_all_tracks(rescan=rescan, app_actions=self.app_actions)
        self.extension_manager.start_extensions_thread(initial_sleep, voice=voice)

    def reset_extension(self, restart_thread=True):
        self.extension_manager.reset_extension(restart_thread=restart_thread)

    def is_in_library(self, title="", album="", artist="", composer="", form="", genre="", instrument=""):
        search = LibraryDataSearch(title=title, album=album, artist=artist, composer=composer, form=form, genre=genre, instrument=instrument)
        self.do_search(search)
        return len(search.results) > 0

    def find_track_by_id(self, track_id, rescan=False):
        """
        Attempt to find a track by its ID in the title.
        Returns the track if found, None otherwise.
        """
        if not track_id:
            return None
            
        logger.info(f"Attempting to find track by ID: {track_id}")
        all_tracks = LibraryData.get_all_tracks(rescan=rescan)
        for track in all_tracks:
            if track_id in track.title:  # Check in original title, not searchable_title
                logger.info(f"Found track by ID: '{track.title}'")
                return track
        logger.info("No track found by ID")
        return None

    def find_track_by_fuzzy_title(self, title, rescan=False, max_results=-1):
        """
        Attempt to find tracks using fuzzy matching on the title.
        Returns a list of matching tracks, up to max_results (or all if max_results is -1).
        
        Args:
            title: The title to search for
            rescan: Whether to re-list the library directories before searching
            max_results: Maximum number of results to return (-1 for all matches)
        """
        if not title or len(title) < 12:
            return []
            
        logger.info(f"No exact match found for '{title}', attempting fuzzy match...")
        # Get all tracks and try fuzzy matching
        all_tracks = LibraryData.get_all_tracks(rescan=rescan)
        
        # Collect distances for debugging and matching
        distances = []
        matches = []
        for track in all_tracks:
            if Utils.is_similar_strings(title, track.searchable_title):
                logger.info(f"Found fuzzy match: '{track.title}' for '{title}'")
                matches.append(track)
                if max_results != -1 and len(matches) >= max_results:
                    break
            else:
                # Collect distance for debugging
                distance = Utils.string_distance(title, track.searchable_title)
                distances.append((distance, track.searchable_title, track.title))
        
        # If no matches found, show closest matches
        if not matches and distances:
            logger.info(f"No fuzzy match found. Showing closest 200 matches for '{title}':")
            # Sort by distance and take top 200 
            distances.sort(key=lambda x: x[0])
            for distance, searchable_title, title in distances[:200]:
                logger.info(f"Distance: {distance}, Searchable: '{searchable_title}', Title: '{title}'")
        
        return matches

    # Cache for compilation names
    _compilation_cache = {}
    _compilation_cache_lock = threading.Lock()

    def _clean_album_title(self, title):
        """Helper to clean album titles by removing parenthetical content at the end."""
        # Remove content in parentheses at the end of the title
        cleaned = re.sub(r'\s*\([^)]*\)\s*$', '', title)
        return cleaned.strip()

    def _get_compilation_cache_key(self, track):
        """Creates a cache key for a track's compilation info based on identifying attributes."""
        # Use attributes that should be common across a compilation
        return (track.album, track.albumartist or track.artist)

    def identify_compilation_name(self, track):
        """
        Identifies if a track is part of a compilation by analyzing album titles.
        Returns the compilation name if found, otherwise returns the original album title.
        Uses caching for efficiency.
        
        Args:
            track (MediaTrack): The track to check for compilation membership
            
        Returns:
            str: The identified compilation name or original album title
        """
        if not track or not track.album:
            return None

        # First check if track already has a compilation name
        if track.compilation_name is not None:
            return track.compilation_name

        # Check cache next
        cache_key = self._get_compilation_cache_key(track)
        with self._compilation_cache_lock:
            if cache_key in self._compilation_cache:
                return self._compilation_cache[cache_key]
                
        # Find all albums that start with similar text
        similar_albums = []
        base_album = track.album  # Use original album title for comparison
        
        # Group albums by their common prefixes
        prefix_groups = {}  # prefix -> list of albums
        
        for other_track in LibraryData.all_tracks:
            if other_track.album and other_track.album != track.album:
                # Find the longest common prefix
                common_prefix = ''
                min_len = min(len(base_album), len(other_track.album))
                for i in range(min_len):
                    if base_album[i].lower() == other_track.album[i].lower():
                        common_prefix += base_album[i]
                    else:
                        break
                        
                # If common prefix is >70% of either album title and at least 5 chars
                # Only use if it's a meaningful name (not just "The" or similar)
                if len(common_prefix) >= 5:
                    prefix_ratio = len(common_prefix) / max(len(base_album), len(other_track.album))
                    if prefix_ratio > 0.7:
                        # Add to prefix group
                        if common_prefix not in prefix_groups:
                            prefix_groups[common_prefix] = []
                        prefix_groups[common_prefix].append(other_track.album)
                        similar_albums.append(other_track.album)
                        
        # If we found similar albums, find the most common meaningful prefix
        compilation_name = None
        if similar_albums:
            # Sort prefixes by length (longest first) and number of albums in group
            sorted_prefixes = sorted(
                prefix_groups.items(), 
                key=lambda x: (-len(x[0]), -len(x[1]))  # Sort by prefix length (desc) then group size (desc)
            )
            
            # Take the longest prefix that has at least 2 albums
            for prefix, albums in sorted_prefixes:
                if len(albums) >= 1:  # We already know this album matches too
                    cleaned_prefix = self._clean_album_title(prefix.strip())
                    if len(cleaned_prefix) >= 5:
                        compilation_name = cleaned_prefix
                        break
                    
        # Check metadata hints if no compilation found
        if not compilation_name:
            if track.totaldiscs and track.totaldiscs > 1:
                compilation_name = self._clean_album_title(base_album)
            elif track.compilation:
                compilation_name = self._clean_album_title(base_album)
            else:
                compilation_name = track.album  # Use original album title
                
        # Cache the result
        with self._compilation_cache_lock:
            self._compilation_cache[cache_key] = compilation_name
            
        # Store on the track object itself for future reference
        track.compilation_name = compilation_name
            
        return compilation_name

    def identify_compilation_tracks(self, tracks):
        """
        Process a list of tracks to identify compilations.
        Updates each track's compilation name based on analysis of all library tracks.
        
        Args:
            tracks (list): List of MediaTrack objects to analyze
            
        Returns:
            dict: Mapping of track filepaths to their compilation names
        """
        compilation_map = {}
        
        # Process each track
        for track in tracks:
            try:
                compilation_name = self.identify_compilation_name(track)
                compilation_map[track.filepath] = compilation_name
            except Exception as e:
                error_msg = _("Error processing compilation for track {0}: {1}").format(track.title, e)
                logger.warning(error_msg)
                MediaTrack.collect_error(error_msg, traceback.format_exc())
                compilation_map[track.filepath] = track.album  # Fallback to original album name
        
        # Write any errors collected during compilation identification
        MediaTrack.write_errors_to_file()
            
        return compilation_map

    # TODO hook up this method to the UI
    def ensure_album_artwork_consistency(self, track):
        """
        Gives every track on the album the best artwork any of them holds.

        An album counts only where the files themselves agree on one: a track whose
        album was seeded from its directory name is left alone, as are directory-named
        albummates of a properly tagged track, since a folder the user assembled by
        hand says nothing about what artwork its files should share. Albummates are
        further confined to the requesting track's own directory -- the same album
        name turns up in unrelated directories, under different artists and on
        different disks, and those are different albums.

        Each albummate's embedded bytes are read rather than trusting its artwork
        attribute, which stays None until a track has been read and so says nothing
        about what the file contains. A track is only written when the best image is
        an improvement on what it already has, so a track carrying a higher-quality
        copy is never downgraded to a more compressed one.

        Args:
            track (MediaTrack): A track on the album to bring into line

        Returns:
            bool: True if any track was updated, False otherwise
        """
        skipped = f"Album artwork consistency skipped for {track.filepath}"
        if not config.auto_fix_album_artwork:
            # Debug alone: a feature switched off should not narrate itself once a track.
            logger.debug(f"{skipped}: the feature is off")
            return False
        if not track.album:
            logger.info(f"{skipped}: the track has no album")
            return False
        if not track.album_from_metadata:
            logger.info(f"{skipped}: the album '{track.album}' came from the directory "
                        f"name rather than the file's own tags")
            return False

        album_dir = os.path.dirname(os.path.abspath(track.filepath))
        memo_key = (track.album, album_dir)
        if memo_key in LibraryData.albums_without_artwork:
            logger.info(f"{skipped}: nothing in '{track.album}' was found to carry "
                        f"artwork earlier this run")
            return False

        # Album name first so the path comparison only runs on the few tracks that
        # share the name.
        album_tracks = [t for t in self.all_tracks
                        if t.album == track.album and t.album_from_metadata
                        and os.path.dirname(os.path.abspath(t.filepath)) == album_dir]
        if len(album_tracks) < 2:
            logger.info(f"{skipped}: nothing else in {album_dir} is tagged with the "
                        f"album '{track.album}'")
            return False

        fingerprint = LibraryData._album_fingerprint(album_tracks)
        if LibraryData.albums_checked.get(memo_key) == fingerprint:
            # Debug alone: nothing left to do should not narrate itself once a track.
            logger.debug(f"{skipped}: '{track.album}' was brought into line over "
                         f"these {len(album_tracks)} tracks earlier this run")
            return False

        finished = f"Album artwork consistency check finished for {track.filepath}"
        logger.info(f"Starting album artwork consistency check for {track.filepath}: "
                    f"{len(album_tracks)} tracks tagged '{track.album}' in {album_dir}")

        scored = [(t, MediaTrack.artwork_quality(t.load_embedded_artwork())) for t in album_tracks]
        best_track, best_quality = max(scored, key=lambda pair: pair[1])

        if best_quality == (0, 0):
            LibraryData.albums_without_artwork.add(memo_key)
            logger.info(f"{finished}: none of the {len(album_tracks)} tracks carries any "
                        f"artwork, so '{track.album}' will not be read again this run")
            return False

        # Copied so no two tracks end up sharing one mutable buffer.
        reference = bytes(best_track.artwork)
        updated, failed = [], []
        for t, quality in scored:
            if t is best_track or not MediaTrack.artwork_is_improvement(best_quality, quality):
                continue
            try:
                if t.update_metadata({'artwork': reference}):
                    updated.append(t.title)
                else:
                    failed.append(t.title)
            except Exception as e:
                logger.warning(_("Failed to update artwork for {0}: {1}").format(t.title, str(e)))
                failed.append(t.title)

        if len(updated) > 0:
            logger.info(f"{finished}: wrote {len(reference)} bytes of artwork from "
                        f"'{best_track.title}' onto {len(updated)} of "
                        f"{len(album_tracks) - 1} albummates: {LibraryData._few(updated)}")
        else:
            logger.info(f"{finished}: nothing was changed, every track already carries "
                        f"artwork as good as '{best_track.title}'")
        if len(failed) > 0:
            logger.warning(_("Album artwork could not be written to {0} track(s): {1}").format(len(failed), LibraryData._few(failed)))
        else:
            # A failed write is left unrecorded so a later track retries it.
            LibraryData.albums_checked[memo_key] = fingerprint
        return len(updated) > 0

    @staticmethod
    def _album_fingerprint(album_tracks) -> str:
        """Digest of an album's membership, with the improvement ratio so a
        change to the rule re-runs the albums it was applied to."""
        parts = sorted(os.path.abspath(t.filepath) for t in album_tracks)
        parts.append(f"ratio={MediaTrack.ARTWORK_IMPROVEMENT_RATIO}")
        digest = hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()
        return digest[:LibraryData.ALBUM_FINGERPRINT_LENGTH]

    @staticmethod
    def _few(titles, limit=5):
        """Track titles for a log line, cut short -- one album can run to hundreds."""
        if len(titles) <= limit:
            return ", ".join(titles)
        return ", ".join(titles[:limit]) + f" and {len(titles) - limit} more"


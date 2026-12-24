import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional, TYPE_CHECKING

from muse.core.sort_config import SortConfig
from muse.utils.globals import PlaylistSortType
from lib.logging_setup import get_logger
from lib.translations import I18N

_ = I18N._

logger = get_logger(__name__)

if TYPE_CHECKING:
    from muse.library_data.library_data import LibraryData, LibraryDataSearch


PLAYLIST_DESCRIPTORS_CACHE_KEY = "playlist_descriptors"


@dataclass
class PlaylistDescriptor:
    """Persistent definition of a user-created playlist.

    A playlist is a set of instructions for producing a track list, not
    necessarily a resolved list of tracks. It supports three source modes:

    - **search_query**: A ``LibraryDataSearch.to_json()`` dict that is
      re-executed against the current library at runtime. Avoids staleness
      and aligns with the saved-searches UX in ``SearchWindow``.
    - **source_directories**: One or more directory paths whose media files
      become the track list.
    - **track_filepaths**: An explicit, ordered list of file paths
      (hand-curated or a snapshot of resolved search results that have been
      manually reordered).

    Exactly one source mode should be populated.
    """

    name: str

    # Track source -- exactly one of these should be populated.
    search_query: Optional[dict] = None
    source_directories: Optional[List[str]] = None
    track_filepaths: Optional[List[str]] = None

    # Sorting
    sort_type: PlaylistSortType = PlaylistSortType.SEQUENCE

    # Playback behaviour
    loop: bool = False
    sort_config: SortConfig = field(default_factory=SortConfig)

    # Metadata
    created_at: Optional[str] = None
    description: Optional[str] = None

    # ------------------------------------------------------------------
    # Source-mode helpers
    # ------------------------------------------------------------------

    def is_search_based(self) -> bool:
        return self.search_query is not None and len(self.search_query) > 0

    def is_directory_based(self) -> bool:
        return self.source_directories is not None and len(self.source_directories) > 0

    def is_track_based(self) -> bool:
        return self.track_filepaths is not None and len(self.track_filepaths) > 0

    def allows_resort(self) -> bool:
        """Whether affinity reordering may touch this playlist.

        A track-based playlist names every track, so its order is a decision the
        listener already made. A search or directory names an intent instead,
        leaving the ordering open.
        """
        return not self.is_track_based()

    def get_source_description(self) -> str:
        """Return a human-readable summary of the track source."""
        if self.is_search_based():
            parts = []
            for key in ("all", "title", "album", "artist", "composer",
                        "genre", "instrument", "form"):
                val = self.search_query.get(key, "")
                if val:
                    parts.append(f'{key}: "{val}"')
            return "Search: " + ", ".join(parts) if parts else "Search: (empty)"
        if self.is_directory_based():
            dirs = [os.path.basename(d) or d for d in self.source_directories]
            return "Directories: " + ", ".join(dirs)
        if self.is_track_based():
            count = len(self.track_filepaths)
            return f"Tracks: {count} track{'s' if count != 1 else ''}"
        return "(no source)"

    def is_reshuffle_redundant(self) -> bool:
        """Whether re-sorting this descriptor's tracks would be a no-op.

        SEQUENCE playlists are always redundant.  Non-SEQUENCE playlists are
        redundant only when *both* memory reshuffling and random-start seeding
        are disabled, because in that case the sort is fully deterministic.
        """
        if self.sort_type == PlaylistSortType.SEQUENCE:
            return True
        return (self.sort_config.skip_memory_shuffle
                and self.sort_config.skip_random_start)

    def can_freeze(self) -> bool:
        """Return True if this playlist can be frozen to an explicit track list."""
        return self.is_search_based() or self.is_directory_based()

    def freeze_to_tracks(self, library_data: 'LibraryData') -> int:
        """Resolve the current source and convert to an explicit track list.

        Clears ``search_query`` and ``source_directories``, replacing them
        with the resolved ``track_filepaths``.  The caller is responsible
        for persisting the updated object via ``PlaylistDescriptorStore.save()``.

        Returns:
            The number of resolved tracks.

        Raises:
            ValueError: If the playlist is already track-based or has no
                resolvable source.
        """
        if self.is_track_based():
            raise ValueError(
                f"Playlist '{self.name}' is already track-based; "
                "nothing to freeze."
            )
        filepaths = self.resolve_tracks(library_data)
        self.search_query = None
        self.source_directories = None
        self.track_filepaths = filepaths
        logger.info(
            f"Froze playlist '{self.name}' to {len(filepaths)} explicit tracks"
        )
        return len(filepaths)

    # ------------------------------------------------------------------
    # Track resolution
    # ------------------------------------------------------------------

    def resolve_tracks(self, library_data: 'LibraryData') -> List[str]:
        """Resolve the playlist instructions into an ordered list of filepaths.

        * **search_query** -- runs the query against the current library via
          ``LibraryData.do_search()``.
        * **source_directories** -- delegates to
          ``LibraryData.get_all_filepaths()``.
        * **track_filepaths** -- returns the stored list with stale (missing)
          entries filtered out and a warning logged for each.

        Args:
            library_data: A ``LibraryData`` instance (needed for search and
                directory resolution).

        Returns:
            An ordered list of absolute file paths.

        Raises:
            ValueError: If no source mode is populated.
        """
        if self.is_search_based():
            return self._resolve_search(library_data)
        if self.is_directory_based():
            return self._resolve_directories(library_data)
        if self.is_track_based():
            return self._resolve_explicit_tracks()
        raise ValueError(
            f"PlaylistDescriptor '{self.name}' has no source mode set "
            "(search_query, source_directories, or track_filepaths)"
        )

    def _resolve_search(self, library_data: 'LibraryData') -> List[str]:
        from muse.library_data.library_data import LibraryDataSearch

        query_dict = dict(self.search_query)
        # Remove UI-specific / non-query fields that shouldn't be passed to
        # the search constructor, or that we want to override.
        query_dict.pop("stored_results_count", None)
        query_dict.pop("selected_track_path", None)
        # Remove the max_results cap so we get all matching tracks.
        query_dict["max_results"] = 100_000
        query_dict["offset"] = 0

        search = LibraryDataSearch(**query_dict)
        library_data.do_search(search, rescan=False)
        filepaths = [track.filepath for track in search.get_results()]
        logger.info(
            f"PlaylistDescriptor '{self.name}': search resolved {len(filepaths)} tracks"
        )
        return filepaths

    def _resolve_directories(self, library_data: 'LibraryData') -> List[str]:
        from muse.library_data.library_data import LibraryData as LD
        from lib.utils import Utils

        # Validate each directory with retry logic before passing to
        # get_all_filepaths.  External / network drives on Windows may be
        # asleep and need a moment to spin up.
        valid_dirs = []
        for d in self.source_directories:
            if Utils.isdir_with_retry(d):
                valid_dirs.append(d)
            else:
                logger.warning(
                    _("PlaylistDescriptor '{0}': directory not found (even after retries): {1}").format(self.name, d)
                )

        if not valid_dirs:
            logger.warning(
                _("PlaylistDescriptor '{0}': no valid directories found").format(self.name)
            )
            return []

        filepaths = LD.get_all_filepaths(valid_dirs)
        logger.info(
            f"PlaylistDescriptor '{self.name}': directory source resolved "
            f"{len(filepaths)} tracks from {len(valid_dirs)} "
            f"director{'y' if len(valid_dirs) == 1 else 'ies'}"
        )
        return filepaths

    def _resolve_explicit_tracks(self) -> List[str]:
        from lib.utils import Utils

        # Use retry-aware file checks so that tracks on external / network
        # drives that may be in a sleep state are not prematurely discarded.
        valid = []
        stale_count = 0
        for fp in self.track_filepaths:
            if Utils.isfile_with_retry(fp):
                valid.append(fp)
            else:
                stale_count += 1
                logger.warning(
                    _("PlaylistDescriptor '{0}': stale track removed: {1}").format(self.name, fp)
                )
        if stale_count > 0:
            logger.warning(
                _("PlaylistDescriptor '{0}': {1} stale track(s) removed, {2} remaining").format(self.name, stale_count, len(valid))
            )
        return valid

    # ------------------------------------------------------------------
    # Serialisation
    # ------------------------------------------------------------------

    def to_dict(self) -> dict:
        """Serialise to a JSON-compatible dict for ``app_info_cache`` storage."""
        data: dict = {"name": self.name}

        if self.search_query is not None:
            data["search_query"] = self.search_query
        if self.source_directories is not None:
            data["source_directories"] = self.source_directories
        if self.track_filepaths is not None:
            data["track_filepaths"] = self.track_filepaths

        data["sort_type"] = self.sort_type.value
        data["loop"] = self.loop
        data["sort_config"] = self.sort_config.to_dict()

        if self.created_at is not None:
            data["created_at"] = self.created_at
        if self.description is not None:
            data["description"] = self.description

        return data

    @staticmethod
    def from_dict(data: dict) -> 'PlaylistDescriptor':
        """Deserialise from a ``app_info_cache`` dict."""
        sort_type_raw = data.get("sort_type", PlaylistSortType.SEQUENCE.value)
        if isinstance(sort_type_raw, PlaylistSortType):
            sort_type = sort_type_raw
        else:
            sort_type = PlaylistSortType.get(str(sort_type_raw))

        # Backward compat: migrate legacy "skip_memory_shuffle" bool
        if "sort_config" in data:
            sort_config = SortConfig.from_dict(data["sort_config"])
        elif "skip_memory_shuffle" in data:
            sort_config = SortConfig(skip_memory_shuffle=bool(data["skip_memory_shuffle"]))
        else:
            sort_config = SortConfig()

        return PlaylistDescriptor(
            name=data["name"],
            search_query=data.get("search_query"),
            source_directories=data.get("source_directories"),
            track_filepaths=data.get("track_filepaths"),
            sort_type=sort_type,
            loop=data.get("loop", False),
            sort_config=sort_config,
            created_at=data.get("created_at"),
            description=data.get("description"),
        )

    # ------------------------------------------------------------------
    # Dunder helpers
    # ------------------------------------------------------------------

    def __str__(self) -> str:
        return f"{self.name} ({self.get_source_description()}, {self.sort_type.value})"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, PlaylistDescriptor):
            return False
        return self.name == other.name

    def __hash__(self) -> int:
        return hash(self.name)


# ======================================================================
# Store
# ======================================================================

class PlaylistDescriptorStore:
    """CRUD operations for :class:`PlaylistDescriptor` objects.

    Thin, stateless wrapper around ``app_info_cache``. Every method accepts
    an optional *cache* parameter so callers can pass a specific
    ``app_info_cache`` instance. When *cache* is ``None``, the module-level
    singleton from ``muse.utils.app_info_cache`` is used by default.
    """

    @staticmethod
    def _get_cache(cache=None):
        if cache is not None:
            return cache
        from muse.utils.app_info_cache import app_info_cache
        return app_info_cache

    @staticmethod
    def _get_all_raw(cache=None) -> dict:
        return PlaylistDescriptorStore._get_cache(cache).get(
            PLAYLIST_DESCRIPTORS_CACHE_KEY, {}
        )

    @staticmethod
    def _put_all_raw(data: dict, cache=None) -> None:
        PlaylistDescriptorStore._get_cache(cache).set(
            PLAYLIST_DESCRIPTORS_CACHE_KEY, data
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @staticmethod
    def load_all(cache=None) -> Dict[str, PlaylistDescriptor]:
        """Return all playlist descriptors keyed by name."""
        raw = PlaylistDescriptorStore._get_all_raw(cache)
        playlists: Dict[str, PlaylistDescriptor] = {}
        for name, data in raw.items():
            try:
                playlists[name] = PlaylistDescriptor.from_dict(data)
            except Exception:
                logger.exception(_("Failed to load playlist descriptor '{0}'").format(name))
        return playlists

    @staticmethod
    def save(playlist: PlaylistDescriptor, cache=None) -> None:
        """Save (insert or update) a playlist descriptor."""
        raw = PlaylistDescriptorStore._get_all_raw(cache)
        raw[playlist.name] = playlist.to_dict()
        PlaylistDescriptorStore._put_all_raw(raw, cache)

    @staticmethod
    def delete(name: str, cache=None) -> bool:
        """Delete a playlist descriptor by name.  Returns True if it existed."""
        raw = PlaylistDescriptorStore._get_all_raw(cache)
        if name in raw:
            del raw[name]
            PlaylistDescriptorStore._put_all_raw(raw, cache)
            return True
        return False

    @staticmethod
    def get(name: str, cache=None) -> Optional[PlaylistDescriptor]:
        """Retrieve a single playlist descriptor, or None if not found."""
        raw = PlaylistDescriptorStore._get_all_raw(cache)
        data = raw.get(name)
        if data is None:
            return None
        try:
            return PlaylistDescriptor.from_dict(data)
        except Exception:
            logger.exception(_("Failed to load playlist descriptor '{0}'").format(name))
            return None

    @staticmethod
    def rename(old_name: str, new_name: str, cache=None) -> bool:
        """Rename a playlist descriptor.  Returns True on success."""
        raw = PlaylistDescriptorStore._get_all_raw(cache)
        if old_name not in raw:
            logger.warning(_("Cannot rename: playlist descriptor '{0}' not found").format(old_name))
            return False
        if new_name in raw:
            logger.warning(
                _("Cannot rename: playlist descriptor '{0}' already exists").format(new_name)
            )
            return False
        data = raw.pop(old_name)
        data["name"] = new_name
        raw[new_name] = data
        PlaylistDescriptorStore._put_all_raw(raw, cache)
        return True

    @staticmethod
    def exists(name: str, cache=None) -> bool:
        """Check whether a playlist descriptor with the given name exists."""
        return name in PlaylistDescriptorStore._get_all_raw(cache)

import random
import re
from typing import Dict, List, Optional, TYPE_CHECKING

from muse.library_data.media_track import MediaTrack
from muse.core.sort_config import SortConfig
from muse.core.track_affinity import (
    DEFAULT_AFFINITY_WINDOW,
    AffinityReference,
    SATURATION_WEIGHT,
    affinity,
    affinity_enabled,
    blend_affinity,
    embedding_group_scores,
    llm_group_scores,
    plays_recorded,
    record_listening,
    saturation_reference,
    tracks_to_spend,
)
from muse.utils.app_info_cache import app_info_cache
from muse.utils.config import config
from muse.utils.globals import PlaylistSortType, HistoryType, TrackAttribute, TrackResult
from lib.logging_setup import get_logger
from lib.translations import I18N

_ = I18N._

logger = get_logger(__name__)

TRACK_EXCLUSIONS_KEY = "playlist_track_exclusions"
DEFAULT_TRACK_EXCLUSIONS = ["TTS"]

GROUP_MAX_TRACKS_KEY = "playlist_group_max_tracks"
GROUP_MAX_MINUTES_KEY = "playlist_group_max_minutes"
GROUP_REDUNDANCY_SCORE_KEY = "playlist_group_redundancy_score"

_TRACK_FAVORITE_IMPLIED_FACTOR = 0.5

# Maps track_attr getter name → TrackAttribute for direct-tier favorite lookup.
_TRACK_ATTR_TO_ENUM = {
    "album":     TrackAttribute.ALBUM,
    "artist":    TrackAttribute.ARTIST,
    "composer":  TrackAttribute.COMPOSER,
    "get_genre": TrackAttribute.GENRE,
    # The resolved main artist is still an artist, so an artist favorite boosts
    # this grouping exactly as it boosts ARTIST_SHUFFLE.
    "get_main_artist": TrackAttribute.ARTIST,
}

# Grouping getter name -> (listening-log attribute, media_tracks column).
# A grouping absent from this map has no comparable record to check completion
# against and keeps today's behaviour: the resolved main artist and the catalogue
# are derived from other tags, so neither is what the listening log stores nor
# something a GROUP BY can count.
_COMPLETION_ATTRS = {
    "album":          ("album", "album"),
    "artist":         ("artist", "artist"),
    "composer":       ("composer", "composer"),
    "get_genre":      ("genre", "genre"),
    "get_form":       ("form", "form"),
    "get_instrument": ("instrument", "instrument"),
}

# Maps track_attr getter name → field name on a track-title Favorite.
# get_genre is absent: Favorite does not store genre on track-title entries.
_TRACK_ATTR_TO_FAV_FIELD = {
    "album":    "album",
    "artist":   "artist",
    "composer": "composer",
    "get_main_artist": "artist",
}


def _build_inclusion_chance(track_attr: str, redundancy_score: float) -> dict:
    """Return {lowercased_group_value: resistance_probability} built from favorites.

    Scanned once before the sort loop; the inner per-track check is then a
    single O(1) dict lookup.

    Direct tier  — the group attribute itself is favorited → full redundancy_score.
    Implied tier — a track-title favorite stores matching metadata for this
                   attribute → redundancy_score * _TRACK_FAVORITE_IMPLIED_FACTOR.
    """
    if redundancy_score <= 0.0:
        return {}
    raw_favorites = app_info_cache.get("favorites", [])
    if not raw_favorites:
        return {}
    from muse.library_data.favorite import Favorite
    ta_enum = _TRACK_ATTR_TO_ENUM.get(track_attr)
    fav_field = _TRACK_ATTR_TO_FAV_FIELD.get(track_attr)
    implied_score = redundancy_score * _TRACK_FAVORITE_IMPLIED_FACTOR
    chance: dict = {}
    for raw_fav in raw_favorites:
        if not isinstance(raw_fav, dict):
            continue
        try:
            fav = Favorite.from_dict(raw_fav)
        except Exception:
            continue
        if ta_enum is not None and fav.attribute == ta_enum:
            # Direct tier: always wins over any earlier implied entry.
            chance[fav.value_lower] = redundancy_score
        elif fav_field is not None and fav.attribute == TrackAttribute.TITLE:
            # Implied tier: only written if a direct entry doesn't already exist.
            field_val = getattr(fav, fav_field, "").lower()
            if field_val and field_val not in chance:
                chance[field_val] = implied_score
            # TODO: Extend the scope of the implied tier to other attrs
    return chance


def _matches_exclusion(filepath: str, exclusion: str) -> bool:
    """Return True if *exclusion* appears in *filepath* as a standalone token.

    Matching is case-sensitive (the exclusion string is used as-is) and the
    token must not be immediately surrounded by ASCII letters, so a filter of
    "TTS" will match "/tts_output/TTS_voice.mp3" but not "Rottsolk" or
    "Quartettsatz" where the letters happen to spell 'tts' inside a word.
    """
    pattern = r'(?<![a-zA-Z])' + re.escape(exclusion) + r'(?![a-zA-Z])'
    return bool(re.search(pattern, filepath))


def get_exclusion_match(filepath: str) -> Optional[str]:
    """Return the configured exclusion token that *filepath* matches (see
    ``_matches_exclusion``), or None if it's clear of all of them.

    Public wrapper so callers outside this module (e.g. SearchWindow, to warn
    before a pick that the playlist builder would otherwise silently drop) can
    check a track without reaching into the exclusion-matching internals.
    """
    exclusions = app_info_cache.get(TRACK_EXCLUSIONS_KEY, DEFAULT_TRACK_EXCLUSIONS)
    for exclusion in exclusions or []:
        if _matches_exclusion(filepath, exclusion):
            return exclusion
    return None

if TYPE_CHECKING:
    from muse.library_data.library_data_callbacks import LibraryDataCallbacks


class Playlist:
    recently_played_filepaths: List[str] = []
    recently_played_albums: List[str] = []
    recently_played_artists: List[str] = []
    recently_played_composers: List[str] = []
    recently_played_genres: List[str] = []
    recently_played_forms: List[str] = []
    recently_played_instruments: List[str] = []
    recently_played_catalogues: List[str] = []
    recently_played_main_artists: List[str] = []

    @staticmethod
    def load_recently_played_lists() -> None:
        for history_type in HistoryType:
            setattr(Playlist, history_type.value, app_info_cache.get(history_type.value, []))

    @staticmethod
    def store_recently_played_lists() -> None:
        for history_type in HistoryType:
            app_info_cache.set(history_type.value, getattr(Playlist, history_type.value))

    @staticmethod
    def update_list(_list: List[str], item: str = "", sort_type: PlaylistSortType = PlaylistSortType.RANDOM) -> None:
        if item is None or item.strip() == "":
            return
        if item in _list:
            _list.remove(item)
        _list.insert(0, item)
        check_count = Playlist.get_recently_played_check_count(sort_type)
        if len(_list) > check_count:
            _list[:] = _list[:check_count]

    @staticmethod
    def get_recently_played_check_count(sort_type: PlaylistSortType) -> int:
        recently_played_check_count = abs(int(config.playlist_recently_played_check_count))
        # Note that some groupings will infer an overriden count because they are such broad groupings.
        if sort_type == PlaylistSortType.GENRE_SHUFFLE:
            recently_played_check_count = int(max(recently_played_check_count / 1000, 1))
        elif sort_type == PlaylistSortType.FORM_SHUFFLE:
            recently_played_check_count = int(max(recently_played_check_count / 150, 1))
        elif sort_type == PlaylistSortType.INSTRUMENT_SHUFFLE:
            recently_played_check_count = int(max(recently_played_check_count / 60, 1))
        elif sort_type == PlaylistSortType.COMPOSER_SHUFFLE:
            recently_played_check_count = int(max(recently_played_check_count / 4, 1))
        elif sort_type == PlaylistSortType.ARTIST_SHUFFLE:
            recently_played_check_count = int(max(recently_played_check_count / 4, 1))
        elif sort_type == PlaylistSortType.MAIN_ARTIST_SHUFFLE:
            recently_played_check_count = int(max(recently_played_check_count / 4, 1))
        elif sort_type == PlaylistSortType.ALBUM_SHUFFLE:
            recently_played_check_count = int(max(recently_played_check_count / 2, 1))
        elif sort_type == PlaylistSortType.CATALOGUE_SHUFFLE:
            recently_played_check_count = int(max(recently_played_check_count / 3, 1))
        return recently_played_check_count

    @staticmethod
    def update_recently_played_lists(track: MediaTrack, sort_type: Optional[PlaylistSortType] = None) -> None:
        Playlist.update_list(Playlist.recently_played_filepaths, track.filepath)
        Playlist.update_list(Playlist.recently_played_albums, track.album, sort_type=PlaylistSortType.ALBUM_SHUFFLE)
        Playlist.update_list(Playlist.recently_played_artists, track.artist, sort_type=PlaylistSortType.ARTIST_SHUFFLE)
        Playlist.update_list(Playlist.recently_played_composers, track.composer, sort_type=PlaylistSortType.COMPOSER_SHUFFLE)
        Playlist.update_list(Playlist.recently_played_genres, track.get_genre(), sort_type=PlaylistSortType.GENRE_SHUFFLE)
        Playlist.update_list(Playlist.recently_played_forms, track.get_form(), sort_type=PlaylistSortType.FORM_SHUFFLE)
        Playlist.update_list(Playlist.recently_played_instruments, track.get_instrument(), sort_type=PlaylistSortType.INSTRUMENT_SHUFFLE)
        Playlist.update_list(Playlist.recently_played_catalogues, track.get_catalogue(), sort_type=PlaylistSortType.CATALOGUE_SHUFFLE)
        # Only derived when this grouping is the one in use, so a track is never
        # resolved for a shuffle the listener is not running.
        if sort_type == PlaylistSortType.MAIN_ARTIST_SHUFFLE:
            Playlist.update_list(Playlist.recently_played_main_artists, track.get_main_artist(), sort_type=PlaylistSortType.MAIN_ARTIST_SHUFFLE)
        # Separate from the lists above, which record only that something was
        # heard. Saturation needs how long, so a single long track counts for as
        # much as the several short ones it displaced.
        record_listening(track)

    @staticmethod
    def note_track_played(track: MediaTrack) -> None:
        """Record only that this filepath played, leaving the attribute histories alone.

        For material whose tags cannot be trusted to steer them. A freshly
        downloaded extension carries whatever the source tagged it with and
        whatever auto-filing made of that, so feeding its album, artist or
        composer into the memory shuffles would steer them by values that may
        be wrong. The filepath is exact either way.
        """
        Playlist.update_list(Playlist.recently_played_filepaths, track.filepath)

    def __init__(self, tracks: List[str] = [], _type: PlaylistSortType = PlaylistSortType.SEQUENCE,
                 data_callbacks: Optional['LibraryDataCallbacks'] = None, start_track: Optional[MediaTrack] = None,
                 loop: bool = False,
                 sort_config: Optional[SortConfig] = None,
                 deterministic_group_order: bool = False,
                 direct_tracks: Optional[List[MediaTrack]] = None,
                 affinity_reference: Optional['AffinityReference'] = None,
                 saturation_enabled: bool = False) -> None:
        exclusions = app_info_cache.get(TRACK_EXCLUSIONS_KEY, DEFAULT_TRACK_EXCLUSIONS)
        if exclusions:
            excluded = [t for t in tracks if any(_matches_exclusion(t, e) for e in exclusions)]
            if excluded:
                logger.info(f"Excluded {len(excluded)} track(s) from playlist (filters: {exclusions})")
                # for t in excluded:
                    # logger.debug(f"  Excluded: {t}")
                tracks = [t for t in tracks if t not in set(excluded)]
            self.excluded_count = len(excluded)
        else:
            self.excluded_count = 0
        self.in_sequence: List[str] = list(tracks)
        self.sort_type: PlaylistSortType = _type
        self.pending_tracks: List[str] = list(tracks)
        self.played_tracks: List[str] = []
        self.extensions: List[MediaTrack] = []
        self.current_track_index: int = -1
        self.start_track: Optional[MediaTrack] = start_track
        self.data_callbacks: Optional['LibraryDataCallbacks'] = data_callbacks
        self.loop: bool = loop
        self.sort_config: SortConfig = sort_config or SortConfig()
        self.deterministic_group_order: bool = deterministic_group_order
        # What upcoming tracks are scored against. None means the caller decided
        # this playlist should not be reordered -- a track-based playlist, for
        # instance, whose order the listener chose explicitly.
        self.affinity_reference: Optional['AffinityReference'] = affinity_reference
        # Group value -> model relatedness score. Accumulated across resorts and
        # keyed by value, so a score stays usable once the window has moved past
        # the group it was asked about.
        self.llm_affinity_scores: Dict[str, float] = {}
        # Same shape, from embedding similarity rather than the chat model.
        self.embedding_affinity_scores: Dict[str, float] = {}
        # Whether over-heard material is pushed back. Off for a search, whose
        # results are what the listener asked for; on where nothing was asked
        # for beyond a sort type.
        self.saturation_enabled: bool = saturation_enabled
        assert self.data_callbacks is not None and \
                self.data_callbacks.get_track is not None and \
                self.data_callbacks.get_all_tracks is not None
        self.sorted_tracks: List[MediaTrack] = []
        if direct_tracks is not None:
            for track in direct_tracks:
                self.sorted_tracks.append(track)
                self.in_sequence.append(track.filepath)
                self.pending_tracks.append(track.filepath)
        else:
            for track_filepath in list(tracks):
                track = self.data_callbacks.get_track(track_filepath)
                self.sorted_tracks.append(track)
        logger.info(f"Playlist length: {self.size()}")
        if self.size() > 0:
            self.sort()

    def size(self) -> int:
        return len(self.in_sequence)

    def remaining_count(self) -> int:
        return len(self.pending_tracks)

    def is_valid(self) -> bool:
        return len(self.in_sequence) > 0

    def reset(self) -> None:
        """Public reset for external callers (e.g. PlaybackConfigMaster loop handling)."""
        self._reset_for_loop()

    def _reset_for_loop(self) -> None:
        """Reset playlist state for looping. Re-shuffles if not SEQUENCE."""
        self.current_track_index = -1
        self.pending_tracks = list(self.in_sequence)
        self.played_tracks.clear()
        if self.sort_type != PlaylistSortType.SEQUENCE:
            self.sort()

    def insert_upcoming_tracks(self, tracks: List[MediaTrack], idx: Optional[int] = None, 
                             offset: int = 1, overwrite_existing_at_index: bool = True) -> None:
        if idx is None:
            idx = self.current_track_index
        idx += offset
        if overwrite_existing_at_index:
            del self.sorted_tracks[idx]
        for track in sorted(tracks, reverse=True):
            self.pending_tracks.insert(0, track.filepath) # this list is unordered
            self.sorted_tracks.insert(idx, track)
            self.in_sequence.append(track.filepath)

    def insert_extension(self, track: MediaTrack) -> None:
        self.insert_upcoming_tracks([track], overwrite_existing_at_index=False)
        self.extensions.append(track)

    def print_upcoming(self, caller=""):
        if True: # keep this function for debug purposes
            return
        print(f"UPCOMING TRACKS (caller {caller})")
        count = 0
        for i in range(self.current_track_index - 1, self.current_track_index + 5, 1):
            track = self.sorted_tracks[i]
            is_excerpt = "" if track.parent_filepath is None else " (excerpt)"
            current_track_index_append = " (current track index)" if i == self.current_track_index else ""
            print(f"{i}{current_track_index_append}: {track}{is_excerpt}")
            count += 1
            if count > 5:
                break
        return count

    def get_upcoming_tracks(self, count: int = 1) -> List[MediaTrack]:
        # NOTE: This returns the state of upcoming tracks assuming that no grouping will be skipped.
        return self.sorted_tracks[self.current_track_index + 1:self.current_track_index + 1 + count]

    def next_track(self, skip_grouping: bool = False, places_from_current: int = 0) -> TrackResult:
        """Returns the next track, old grouping, and new grouping.
        NOTE - Modifies self.current_track_index and pending / played tracks properties.

        Args:
            skip_grouping: If True, skip the grouping check
            places_from_current: The number of places from the current track to get the next track
        """
        if len(self.sorted_tracks) == 0 or (self.current_track_index + 1 + places_from_current) >= len(self.sorted_tracks):
            if self.loop and len(self.sorted_tracks) > 0:
                self._reset_for_loop()
                return self.next_track(skip_grouping, places_from_current)
            return TrackResult()
        self.print_upcoming("next_track before")
        old_grouping = None
        new_grouping = None
        original_index = int(self.current_track_index)
        for i in range(1 + places_from_current):
            self.current_track_index += 1
            next_track = self.sorted_tracks[self.current_track_index]
            filepath = next_track.get_parent_filepath()
            try:
                self.pending_tracks.remove(filepath)
            except ValueError:
                pass
            self.played_tracks.append(filepath)
        if skip_grouping or self.sort_type.is_grouping_type():
            previous_track = None if self.current_track_index == 0 else self.sorted_tracks[original_index]
            attr_getter_name = self.sort_type.getter_name_mapping()
            next_track_attr = getattr(next_track, attr_getter_name)
            previous_track_attr = getattr(previous_track, attr_getter_name) if previous_track is not None else None
            if callable(next_track_attr):
                next_track_attr = next_track_attr()
                previous_track_attr = previous_track_attr() if previous_track_attr is not None else None
            if previous_track_attr is not None and previous_track_attr == next_track_attr:
                if skip_grouping:
                    old_grouping = previous_track_attr
                    skip_counter = 0
                    while previous_track_attr == next_track_attr and self.current_track_index < len(self.sorted_tracks) - 1:
                        self.current_track_index += 1
                        next_track = self.sorted_tracks[self.current_track_index]
                        filepath = next_track.get_parent_filepath()
                        try:
                            self.pending_tracks.remove(filepath)
                        except ValueError:
                            pass
                        self.played_tracks.append(filepath)
                        next_track_attr = getattr(next_track, attr_getter_name)
                        if callable(next_track_attr):
                            next_track_attr = next_track_attr()
                        new_grouping = next_track_attr
                        skip_counter += 1
                    logger.info(f"Skipped {skip_counter} tracks due to same grouping ({old_grouping} -> {new_grouping})")
            else:
                old_grouping = previous_track_attr
                new_grouping = next_track_attr
                logger.info("")
        Playlist.update_recently_played_lists(next_track, sort_type=self.sort_type)
        self.print_upcoming("next_track after")
        group_position = None
        group_total = None
        current_grouping = None
        if self.sort_type.is_grouping_type() and next_track is not None:
            _attr = self.sort_type.getter_name_mapping()
            def _get_group(t, _a=_attr):
                v = getattr(t, _a)
                return v() if callable(v) else v
            current_grouping = _get_group(next_track)
            if current_grouping is not None:
                group_position = sum(
                    1 for i in range(self.current_track_index + 1)
                    if _get_group(self.sorted_tracks[i]) == current_grouping
                )
                group_total = sum(1 for t in self.sorted_tracks if _get_group(t) == current_grouping)
        return TrackResult(
            next_track, old_grouping, new_grouping,
            group_position=group_position, group_total=group_total, current_grouping=current_grouping,
        )

    def upcoming_track(self, places_from_current: int = 1) -> TrackResult:
        """Returns the upcoming track, old grouping, and new grouping.
        NOTE - Does not modify playlist properties.
        
        Args:
            places_from_current: The number of places from the current track to get the upcoming track
        """
        upcoming_track_index = self.current_track_index + places_from_current
        if len(self.sorted_tracks) == 0 or (upcoming_track_index) >= len(self.sorted_tracks):
            return TrackResult()
        self.print_upcoming("upcoming_track before")
        old_grouping = None
        new_grouping = None
        if upcoming_track_index < len(self.sorted_tracks):
            upcoming_track = self.sorted_tracks[upcoming_track_index]
        else:
            upcoming_track = None
        if self.sort_type.is_grouping_type():
            if self.current_track_index > -1 and self.current_track_index < len(self.sorted_tracks):
                current_track = self.sorted_tracks[self.current_track_index]
            else:
                current_track = None
            if current_track is not None and upcoming_track is not None:
                attr_getter_name = self.sort_type.getter_name_mapping()
                upcoming_track_attr = getattr(upcoming_track, attr_getter_name)
                current_track_attr = getattr(current_track, attr_getter_name)
                if callable(upcoming_track_attr):
                    upcoming_track_attr = upcoming_track_attr()
                    current_track_attr = current_track_attr()
                if upcoming_track_attr != current_track_attr:
                    old_grouping = current_track_attr
                    new_grouping = upcoming_track_attr
        self.print_upcoming("upcoming_track after")
        return TrackResult(upcoming_track, old_grouping, new_grouping)

    def current_track(self) -> Optional[MediaTrack]:
        try:
            return self.sorted_tracks[self.current_track_index]
        except IndexError:
            return None

    def get_next_grouping(self):
        """Get the next grouping that will be encountered in the playlist.
        
        This method finds the first upcoming track that belongs to a different group
        than the current track's group. If no grouping change is found (all remaining
        tracks are in the same group), returns None.
        
        Returns:
            str or None: The name of the next grouping, or None if no grouping change found
        """
        if not self.sort_type.is_grouping_type():
            return None
        
        if len(self.sorted_tracks) == 0 or self.current_track_index < 0:
            return None
        
        # Get current track's grouping
        current_track = self.current_track()
        if current_track is None:
            return None
        
        attr_getter_name = self.sort_type.getter_name_mapping()
        current_track_attr = getattr(current_track, attr_getter_name)
        if callable(current_track_attr):
            current_track_attr = current_track_attr()
        
        # Iterate through upcoming tracks to find the first different grouping
        for i in range(self.current_track_index + 1, len(self.sorted_tracks)):
            upcoming_track = self.sorted_tracks[i]
            upcoming_track_attr = getattr(upcoming_track, attr_getter_name)
            if callable(upcoming_track_attr):
                upcoming_track_attr = upcoming_track_attr()
            
            if upcoming_track_attr != current_track_attr:
                return upcoming_track_attr
        
        # No grouping change found - all remaining tracks are in the same group
        return None

    def sort(self):
        """Sorts the playlist according to the specified sort type with optional memory-based shuffling.
        
        The method handles several sort types:
        - SEQUENCE: Maintains original track order
        - RANDOM: Completely randomizes tracks with no grouping consideration
        - Other types (ALBUM_SHUFFLE, ARTIST_SHUFFLE, etc.): Groups tracks by attribute and applies
          memory-based shuffling to avoid recently played groups
        
        For non-RANDOM sorts, the method first seeds a random start track (unless user-specified)
        to add variety to the initial grouping, then applies memory-based shuffling to avoid
        recently played groups in the early portion of the playlist.

        Behaviour is controlled by ``self.sort_config``.

        .. note::
            Grouping uses the raw track attribute (e.g. ``composer``) rather
            than the normalised ``searchable_*`` variant used by
            ``LibraryDataSearch.sort_results_by``.  This can produce minor
            ordering differences for values with mixed casing or diacritics.
            A future pass should unify both paths on the same attribute.
        """
        grouping_attr_getter_name = None
        do_set_start_track = self.start_track is not None
        grouping_attr_getter_name = self.sort_type.getter_name_mapping()
        if self.sort_type == PlaylistSortType.RANDOM:
            random.shuffle(self.sorted_tracks)
        elif not do_set_start_track and not self.sort_config.skip_random_start:
            self.start_track = random.choice(self.sorted_tracks)
            self.set_start_track(grouping_attr_getter_name, do_print=False)
        if self.sort_type != PlaylistSortType.SEQUENCE:
            attr_set = set()
            if self.sort_type != PlaylistSortType.RANDOM:
                is_callable_attr = grouping_attr_getter_name.startswith("get_")
                for track in self.sorted_tracks:
                    attr = getattr(track, grouping_attr_getter_name)
                    if is_callable_attr:
                        attr = attr()
                    attr_set.add(attr)
                if self.deterministic_group_order or self.sort_config.skip_random_start:
                    all_attrs_list = sorted(attr_set, key=lambda v: (v or ""))
                else:
                    # ALL_MUSIC should retain shuffle behavior similar to the
                    # pre-refactor path where grouping order was non-deterministic.
                    all_attrs_list = list(attr_set)
                    random.shuffle(all_attrs_list)
                if self.sort_config.randomize_within_group:
                    # One value per track, assigned up front: drawing inside the key
                    # function would not give a stable ordering.
                    within_group_order = {t.filepath: random.random() for t in self.sorted_tracks}

                    def tie_break(t):
                        return within_group_order[t.filepath]
                else:
                    def tie_break(t):
                        return t.filepath
                if is_callable_attr:
                    self.sorted_tracks.sort(key=lambda t: (all_attrs_list.index(getattr(t, grouping_attr_getter_name)()), tie_break(t)))
                else:
                    self.sorted_tracks.sort(key=lambda t: (all_attrs_list.index(getattr(t, grouping_attr_getter_name)), tie_break(t)))

                # Before the memory shuffle, so that reducing repetition still has
                # the last word over pulling related material forward.
                self.apply_affinity_ordering(self._group_of_getter())
            if not self.sort_config.skip_memory_shuffle:
                history_type = self.sort_type.grouping_list_name_mapping()
                self.shuffle_with_memory_for_attr(
                    grouping_attr_getter_name, history_type,
                    playlist_attr_set=attr_set,
                )
        if do_set_start_track:
            # The user specified a start track, it's not random
            self.set_start_track(grouping_attr_getter_name)

    def _group_of_getter(self):
        """A callable giving a track's grouping value, or None if there is no grouping.

        SEQUENCE and RANDOM have no grouping attribute, so nothing that works in
        terms of groups applies to them.
        """
        if self.sort_type in (PlaylistSortType.SEQUENCE, PlaylistSortType.RANDOM):
            return None
        name = self.sort_type.getter_name_mapping()
        if not name:
            return None
        is_callable_attr = name.startswith("get_")

        def group_of(track, _name=name, _callable=is_callable_attr):
            value = getattr(track, _name)
            return value() if _callable else value

        return group_of

    def _affinity_window_end(self, group_of, start: int = 0) -> int:
        """Where the reorderable window ends, moved out to a group boundary.

        Cutting a group in half would split material the grouping sort just put
        together, so the window extends to take in the whole group it lands
        inside. The exception is a group larger than the window itself: there is
        no coherent run to preserve at that size, so the cut is made as-is.
        """
        total = len(self.sorted_tracks)
        size = DEFAULT_AFFINITY_WINDOW
        window = start + size
        if size <= 0 or window >= total:
            return total
        boundary_value = group_of(self.sorted_tracks[window - 1])
        end = window
        while end < total and group_of(self.sorted_tracks[end]) == boundary_value:
            end += 1
        return window if end - window > size else end

    def _current_group_end(self, group_of, start: int) -> int:
        """Where the group holding the playing track ends, as a resort start.

        The playing track sits at *start* - 1. Reordering from *start* leaves
        the rest of its group as an ordinary unit in the sort, free to be moved
        behind another group -- so playback leaves the group part-way through,
        having split what the grouping sort just put together.

        Saturation makes that the expected outcome rather than an edge case: the
        playing group is the one whose listening time was just recorded, so it
        is the first to cross the over-heard threshold, and it is then the one
        unit in the window carrying the full repulsion penalty.

        The window end is moved to a group boundary for the same reason; this is
        the same rule applied to the other edge.
        """
        total = len(self.sorted_tracks)
        if start <= 0 or start >= total:
            return start
        current_value = group_of(self.sorted_tracks[start - 1])
        end = start
        while end < total and group_of(self.sorted_tracks[end]) == current_value:
            end += 1
        return end

    def apply_affinity_ordering(self, group_of, start: int = 0) -> bool:
        """Order a window of tracks by how well each group matches the reference.

        *start* is where the window begins: 0 during the initial sort, and the
        first not-yet-played track when resorting mid-playback, so that what has
        already been heard is never moved.

        Groups move as whole units. The grouping sort has already made each one
        contiguous, and pulling individual tracks out of them would defeat the
        sort type the listener chose.

        Returns whether anything was reordered. This is an enhancement to an
        order that is already valid, so any failure leaves that order untouched
        rather than failing the sort. Nothing is mutated until the scoring has
        fully succeeded, so there is no partial state to unwind.
        """
        reference = self.affinity_reference
        if group_of is None or not affinity_enabled():
            return False
        saturation = saturation_reference() if self.saturation_enabled else None
        # Either side can order on its own. Pressing play with no favorites gives
        # nothing to be drawn towards, and that is precisely the listener who
        # most needs over-heard material pushed back.
        if (reference is None or reference.is_empty()) and saturation is None:
            return False
        start = max(0, start)
        if len(self.sorted_tracks) - start < 2:
            return False

        try:
            end = self._affinity_window_end(group_of, start=start)
            runs: List[list] = []
            for track in self.sorted_tracks[start:end]:
                value = group_of(track)
                if runs and runs[-1][0] == value:
                    runs[-1][1].append(track)
                else:
                    runs.append([value, [track]])
            if len(runs) < 2:
                return False

            scored = []
            for position, (value, tracks) in enumerate(runs):
                best = max(affinity(t, reference) for t in tracks)
                best = blend_affinity(best,
                                      self.llm_affinity_scores.get(value),
                                      self.embedding_affinity_scores.get(value))
                if saturation is not None:
                    # Any track in the group resembling over-heard material is
                    # enough: the group moves as a unit either way.
                    best -= SATURATION_WEIGHT * max(
                        affinity(t, saturation) for t in tracks)
                scored.append((best, position, tracks))
            # Original position breaks ties, so groups that match equally well keep
            # the order the grouping sort already gave them.
            scored.sort(key=lambda s: (-s[0], s[1]))

            reordered = []
            for _score, _position, tracks in scored:
                reordered.extend(tracks)
        except Exception as e:
            logger.warning(_("Affinity ordering failed, keeping the existing order: {0}").format(e))
            return False

        self.sorted_tracks[start:end] = reordered
        logger.info(f"Affinity ordering reordered {len(runs)} groups across tracks {start}-{end}")
        return True

    def resort_upcoming(self) -> bool:
        """Re-order the not-yet-played window against the reference.

        Called on a grouping change during playback, which is both the moment
        the ordering can usefully change and a natural rate limit -- it happens
        every few tracks rather than continuously.

        The reference stays whatever the playlist was built with rather than
        being re-seeded from the playing track. Re-seeding would compound:
        each change would pull more of what just played forward until the
        playlist narrowed to one group. What makes repeating this worthwhile is
        that the window has moved on to tracks the initial sort never reached.

        Returns whether anything moved, so a caller can refresh a view of the
        playlist only when there is something new to show.

        The group currently playing is left out of the window entirely. It is
        already the listener's present context, and moving its remainder is what
        would make playback jump out of it mid-group.
        """
        group_of = self._group_of_getter()
        if group_of is None:
            return False
        start = max(0, self.current_track_index + 1)
        try:
            start = self._current_group_end(group_of, start)
        except Exception as e:
            logger.warning(_("Could not find the end of the playing group, keeping the existing order: {0}").format(e))
            return False
        return self.apply_affinity_ordering(group_of, start=start)

    def upcoming_group_values(self) -> List[str]:
        """The distinct group values in the not-yet-played window, in playing order."""
        group_of = self._group_of_getter()
        if group_of is None:
            return []
        start = max(0, self.current_track_index + 1)
        if start >= len(self.sorted_tracks):
            return []
        try:
            end = self._affinity_window_end(group_of, start=start)
            values = []
            for track in self.sorted_tracks[start:end]:
                value = group_of(track)
                if value and value not in values:
                    values.append(value)
            return values
        except Exception as e:
            logger.warning(_("Could not read the upcoming group values: {0}").format(e))
            return []

    def group_attribute_name(self) -> str:
        """The attribute this playlist groups by, as a plain word for a prompt.

        The main-artist grouping is still an artist grouping as far as anything
        judging relatedness is concerned.
        """
        name = self.sort_type.getter_name_mapping() or ""
        if name.startswith("get_"):
            name = name[4:]
        return "artist" if name == "main_artist" else name

    def _refresh_group_scores(self, known: Dict[str, float], score_fn, label: str) -> bool:
        """Score whichever upcoming groups *known* has no entry for yet.

        Only unscored groups are asked about, so a long playback session does not
        re-pay for judgements it already has. Returns whether anything new was
        learned; a decline leaves the existing ordering in place.

        A window holding only one group -- because that group overshoots it --
        has nothing to rank against, and apply_affinity_ordering already bails
        on it (len(runs) < 2), so scoring it would be a wasted model call.
        """
        if self.affinity_reference is None or not affinity_enabled():
            return False
        values = self.upcoming_group_values()
        if len(values) < 2:
            return False
        unscored = [v for v in values if v not in known]
        if not unscored:
            return False
        scores = score_fn(unscored)
        if not scores:
            return False
        known.update(scores)
        logger.info(f"Learned {label} affinity scores for {len(scores)} group(s)")
        return True

    def refresh_llm_group_scores(self) -> bool:
        """Ask the chat model to judge how related the upcoming groups are."""
        return self._refresh_group_scores(
            self.llm_affinity_scores,
            lambda values: llm_group_scores(self.affinity_reference, values),
            "chat model")

    def refresh_embedding_group_scores(self) -> bool:
        """Measure the upcoming groups against the reference by embedding similarity."""
        return self._refresh_group_scores(
            self.embedding_affinity_scores,
            lambda values: embedding_group_scores(self.affinity_reference, values,
                                                  attribute=self.group_attribute_name()),
            "embedding")

    def shuffle_with_memory_for_attr(self, track_attr: str, history_type: HistoryType,
                                     playlist_attr_set: Optional[set] = None):
        """Reduce recently-played groupings in the early portion of the playlist.

        Uses an *adaptive* check count that scales relative to the overlap
        between the playlist's own grouping values and the recently-played
        history, rather than a fixed global constant.  For playlists of 500
        tracks or fewer the thorough ``scour_playlist`` approach is used by
        default; larger playlists use the faster ``reshuffle_tracks`` unless
        ``sort_config.check_entire_playlist`` is ``True``.

        Args:
            track_attr: Attribute name on each ``MediaTrack`` (e.g. ``'album'``).
            history_type: Which recently-played list to consult.
            playlist_attr_set: Set of unique grouping values already computed
                by ``sort()``.  Avoids a redundant second pass when available.
        """
        recently_played_attr_list = list(getattr(Playlist, history_type.value))
        if not recently_played_attr_list:
            return 0

        # Truncate the history to the global cap so it stays bounded.
        global_check_count = Playlist.get_recently_played_check_count(self.sort_type)
        if len(recently_played_attr_list) > global_check_count:
            recently_played_attr_list = recently_played_attr_list[:global_check_count]

        # --- Homogeneity guard ---
        unique_count = len(playlist_attr_set) if playlist_attr_set else 0
        if unique_count <= 1:
            logger.info(
                f"Skipping memory shuffle for {history_type.value}: "
                f"playlist has {unique_count} unique value(s)"
            )
            return 0

        # --- Overlap-based adaptive check count ---
        recently_played_set = set(recently_played_attr_list)
        overlap = recently_played_set & playlist_attr_set if playlist_attr_set else set()
        overlap_count = len(overlap)
        if overlap_count == 0:
            logger.info(
                f"No overlap between recently-played {history_type.value} "
                f"and playlist ({unique_count} unique values) -- skipping"
            )
            return 0

        playlist_size = self.size()

        if self.sort_config.check_count_override is not None:
            check_count = max(1, min(self.sort_config.check_count_override, playlist_size // 2))
            logger.info(
                f"Using check_count_override={self.sort_config.check_count_override} "
                f"(clamped to {check_count}) for {history_type.value}"
            )
        else:
            check_count = min(overlap_count * 2, playlist_size // 3)
            check_count = max(check_count, 1)
            check_count = min(check_count, playlist_size // 2)
            if playlist_size > 500:
                check_count = max(check_count, global_check_count)

        logger.info(
            f"Adaptive memory shuffle for {history_type.value}: "
            f"playlist_size={playlist_size}, unique={unique_count}, "
            f"overlap={overlap_count}, check_count={check_count}"
        )

        redundancy_score = float(app_info_cache.get(GROUP_REDUNDANCY_SCORE_KEY, 0.0))
        inclusion_chance = _build_inclusion_chance(track_attr, redundancy_score)
        self._add_completion_exemptions(inclusion_chance, track_attr, overlap)

        use_scour = self.sort_config.check_entire_playlist or playlist_size <= 500
        if use_scour:
            return self.scour_playlist(track_attr, recently_played_attr_list, check_count, inclusion_chance)
        else:
            return self.reshuffle_tracks(track_attr, recently_played_attr_list, check_count, inclusion_chance)

    def _group_sizes(self, track_attr: str, column: str, values) -> Dict[str, int]:
        """Track count per value, from the library where it can be counted.

        Falls back to this playlist's own totals for anything the library has no
        answer for, which keeps a grouping the DB cannot count working rather
        than silently exempting everything.
        """
        sizes: Dict[str, int] = {}
        instance = getattr(self.data_callbacks, "instance", None)
        if instance is not None and hasattr(instance, "get_group_sizes"):
            try:
                sizes = dict(instance.get_group_sizes(column, values))
            except Exception as e:
                logger.warning(_("Could not read library group sizes for {0}: {1}").format(column, e))
        missing = {v for v in values if not sizes.get(v)}
        if missing:
            is_callable_attr = track_attr.startswith("get_")
            for track in self.sorted_tracks:
                raw = getattr(track, track_attr)
                if is_callable_attr:
                    raw = raw()
                if raw in missing:
                    sizes[raw] = sizes.get(raw, 0) + 1
        return sizes

    def _add_completion_exemptions(self, inclusion_chance: dict, track_attr: str, values) -> None:
        """Exempt groups the listener has barely started from being demoted.

        One track played marks its album, composer, genre and everything else as
        recently played, whatever grouping was actually in force. That is right
        for a single but wrong for a fifteen-track album, and the damage lands in
        whichever sort is run next. A group stays eligible until enough of it has
        actually been heard.

        Merged into the favorites resistance map at certainty rather than as a
        separate check, so the stronger of the two reasons to stay put wins.
        """
        attrs = _COMPLETION_ATTRS.get(track_attr)
        if not attrs or not values:
            return
        log_attribute, column = attrs
        try:
            sizes = self._group_sizes(track_attr, column, values)
            exempt = 0
            for value in values:
                size = sizes.get(value)
                if not size:
                    continue
                # The count decays from the moment a track starts, so a group
                # played exactly enough is always below its requirement. Half a
                # play of tolerance keeps a single track spent for one half-life.
                if plays_recorded(log_attribute, value) + 0.5 < tracks_to_spend(size):
                    key = (value or "").lower()
                    inclusion_chance[key] = max(inclusion_chance.get(key, 0.0), 1.0)
                    exempt += 1
            if exempt:
                logger.info(
                    f"{exempt} of {len(values)} recently-played {log_attribute}s are "
                    f"barely started and stay eligible"
                )
        except Exception as e:
            logger.warning(_("Could not apply completion exemptions for {0}: {1}").format(track_attr, e))

    def scour_playlist(self, track_attr, recently_played_attr_list, recently_played_check_count,
                       inclusion_chance=None):
        """Scours the playlist to ensure the first N tracks don't contain recently played attributes.

        Args:
            track_attr (str): The attribute name to check on each track (e.g., 'album', 'artist')
            recently_played_attr_list (list): List of attribute values that have been recently played
            recently_played_check_count (int): Number of tracks from the start to check and maintain
            inclusion_chance (dict): Optional {lowercased_value: probability} map built from
                favorites.  A track whose group value is present in this dict is left in place
                with the given probability instead of being moved.

        Returns:
            int: Number of tracks checked during the process. Returns 0 if no reshuffling was needed.
        """
        if inclusion_chance is None:
            inclusion_chance = {}
        recently_played_set = frozenset(recently_played_attr_list)
        is_callable_attr = track_attr.startswith("get_")
        tracks_checked = 0
        max_tracks_to_check = min(100000, self.size())  # Reasonable limit for most playlists
        total_moved = 0
        total_resisted = 0
        # Tracks that won their resistance roll are exempt for the rest of this sort run.
        # Uses id() so this works regardless of whether the track type defines __hash__.
        resistant_ids: set = set()
        logger.info(f"Scouring playlist for tracks not in {len(recently_played_attr_list)} recently played {track_attr}s with {recently_played_check_count} tracks to check")

        while tracks_checked < max_tracks_to_check:
            tracks_to_be_reshuffled = []
            earliest_tracks = list(self.sorted_tracks[:recently_played_check_count])

            for track in earliest_tracks:
                if id(track) in resistant_ids:
                    continue
                raw = getattr(track, track_attr)
                if is_callable_attr:
                    raw = raw()
                if raw not in recently_played_set:
                    continue
                if inclusion_chance:
                    chance = inclusion_chance.get((raw or "").lower(), 0.0)
                    if chance > 0.0 and random.random() < chance:
                        resistant_ids.add(id(track))
                        total_resisted += 1
                        continue
                tracks_to_be_reshuffled.append(track)

            if not tracks_to_be_reshuffled:
                if total_moved > 0:
                    logger.info(
                        f"Scour complete: moved {total_moved} tracks, "
                        f"{total_resisted} resisted (favorited) for {track_attr} "
                        f"out of first {recently_played_check_count} positions"
                    )
                else:
                    logger.info(f"No tracks needed reshuffling for {track_attr}")
                return tracks_checked

            logger.info(f"Found {len(tracks_to_be_reshuffled)} tracks with recently played {track_attr} in first {recently_played_check_count} positions")

            # Remove tracks that need reshuffling and add them to the end
            for track in tracks_to_be_reshuffled:
                self.sorted_tracks.remove(track)
                self.sorted_tracks.append(track)
                total_moved += 1

            tracks_checked += len(earliest_tracks)

        logger.info(f"Hit max tracks limit ({max_tracks_to_check}) while trying to move tracks with recently played {track_attr}")
        return tracks_checked

    def reshuffle_tracks(self, track_attr, recently_played_attr_list, recently_played_check_count,
                         inclusion_chance=None):
        """A less thorough alternative to scour_playlist for reducing recently played tracks.

        This method attempts to reduce the number of recently played tracks in the earliest portion
        of the playlist by moving them to the end. Unlike scour_playlist, it:
        - Makes multiple passes through the early part of the playlist to gradually improve distribution
        - May not completely eliminate recently played tracks from the earliest portion
        - Stops after reaching a stable minimum or hitting max attempts

        This method provides fewer guarantees about the final playlist distribution, but it may end up
        producing playlists more to the users taste by including some recently played tracks sooner and
        preserving some of the earlier randomization.

        Args:
            track_attr (str): The attribute name to check on each track (e.g., 'album', 'artist')
            recently_played_attr_list (list): List of attribute values that have been recently played
            recently_played_check_count (int): Number of tracks from the start to check and maintain
            inclusion_chance (dict): Optional {lowercased_value: probability} map built from
                favorites.  A track whose group value is present in this dict is left in place
                with the given probability instead of being moved.

        Returns:
            int: Number of reshuffling attempts made before reaching a stable state or max attempts
        """
        if inclusion_chance is None:
            inclusion_chance = {}
        recently_played_set = frozenset(recently_played_attr_list)
        is_callable_attr = track_attr.startswith("get_")
        # Tracks that won their resistance roll are exempt for the rest of this sort run.
        # Uses id() so this works regardless of whether the track type defines __hash__.
        resistant_ids: set = set()

        def _collect(earliest):
            """Collect candidates to reshuffle from the given track slice.

            Returns (tracks_to_be_reshuffled, tracks_to_check) where tracks_to_check
            is the subset that falls within the first recently_played_check_count
            positions and therefore counts toward the stable-minimum heuristic.
            Resistant tracks (those that already won a resistance roll) are skipped
            permanently so they are never re-evaluated on subsequent passes.
            """
            to_reshuffle = []
            to_check = []
            count = 0
            for track in earliest:
                if id(track) in resistant_ids:
                    count += 1
                    continue
                raw = getattr(track, track_attr)
                if is_callable_attr:
                    raw = raw()
                if raw in recently_played_set:
                    if inclusion_chance:
                        chance = inclusion_chance.get((raw or "").lower(), 0.0)
                        if chance > 0.0 and random.random() < chance:
                            resistant_ids.add(id(track))
                            count += 1
                            continue
                    to_reshuffle.append(track)
                    if count < recently_played_check_count:
                        to_check.append(track)
                    elif not to_check:
                        break
                count += 1
            return to_reshuffle, to_check

        # Reshuffle twice as many tracks as checked to reduce reshuffling iterations
        doubled_check_count = recently_played_check_count * 2
        earliest_tracks = list(self.sorted_tracks[:doubled_check_count])
        tracks_to_be_reshuffled, tracks_to_check = _collect(earliest_tracks)
        attempts = 0
        max_attempts = 30
        stable_attempts = 0
        min_stable_attempts = 5  # Number of attempts with same count before considering it stable
        last_track_count = None
        while len(tracks_to_check) > 0:
            current_check_count = len(tracks_to_check)
            logger.info(f"Reshuffling playlist recently played track count: {current_check_count} (attempt {attempts})")

            # Check if we've hit a stable minimum
            if last_track_count is not None and current_check_count == last_track_count:
                stable_attempts += 1
                if stable_attempts >= min_stable_attempts:
                    logger.info(f"Found stable minimum of {current_check_count} tracks after {attempts} attempts")
                    break
            else:
                stable_attempts = 0
            last_track_count = current_check_count

            # Remove tracks that need reshuffling and add them to the end
            for track in tracks_to_be_reshuffled:
                self.sorted_tracks.remove(track)
                self.sorted_tracks.append(track)
            earliest_tracks = list(self.sorted_tracks[:doubled_check_count])
            tracks_to_be_reshuffled, tracks_to_check = _collect(earliest_tracks)
            attempts += 1
            if attempts == max_attempts:
                logger.info(f"Hit max attempts limit, too many recently played tracks found in playlist")
                return attempts
        return attempts

    def set_start_track(self, grouping_attr_getter_name, do_print=True):
        if self.start_track is None:
            return
        if self.start_track not in self.sorted_tracks:
            raise Exception("Playlist start track not in playlist!")
        if self.sort_type == PlaylistSortType.RANDOM:
            logger.info(f"Setting playlist start track to {self.start_track}")
            self.sorted_tracks.remove(self.start_track)
            self.sorted_tracks.insert(0, self.start_track)
        elif self.sort_type == PlaylistSortType.SEQUENCE:
            logger.info(f"Setting playlist start track to {self.start_track}")
            index = self.sorted_tracks.index(self.start_track)
            self.sorted_tracks = self.sorted_tracks[index:] + self.sorted_tracks[:index]
        else:
            if grouping_attr_getter_name is None:
                raise Exception(f"Playlist start track attribute {grouping_attr_getter_name} not set!")
            track_attr_to_extract = getattr(self.start_track, grouping_attr_getter_name)
            is_callable = False
            if callable(track_attr_to_extract):
                is_callable = True
                track_attr_to_extract = track_attr_to_extract()
            if do_print:
                logger.info(f"Setting playlist start track attribute {grouping_attr_getter_name} to {track_attr_to_extract}")
            if is_callable:
                extracted = [track for track in self.sorted_tracks if getattr(track, grouping_attr_getter_name)() == track_attr_to_extract]
            else:
                extracted = [track for track in self.sorted_tracks if getattr(track, grouping_attr_getter_name) == track_attr_to_extract]
            if do_print:
                logger.info(f"Found {len(extracted)} tracks with attribute {grouping_attr_getter_name} equal to {track_attr_to_extract}")
            for track in extracted:
                self.sorted_tracks.remove(track)
            index = extracted.index(self.start_track)
            extracted = extracted[index:] + extracted[:index]
            self.sorted_tracks = extracted + self.sorted_tracks

    def get_group_count(self, group_text: str) -> int:
        if self.sort_type == PlaylistSortType.SEQUENCE or self.sort_type == PlaylistSortType.RANDOM:
            return 1
        attr_getter_name = self.sort_type.getter_name_mapping()
        is_callable_attr = attr_getter_name.startswith("get_")
        def is_matching_group(track: MediaTrack) -> bool:
            nonlocal group_text
            nonlocal is_callable_attr
            nonlocal attr_getter_name
            if is_callable_attr:
                return getattr(track, attr_getter_name)() == group_text
            else:
                return getattr(track, attr_getter_name) == group_text
        count = len([t for t in self.sorted_tracks if is_matching_group(t)])
        logger.info(f"Group {group_text} has {count} tracks")
        return count





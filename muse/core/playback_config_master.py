from copy import deepcopy
import datetime
import time
from typing import Dict, List, Optional, Any

from muse.library_data.media_track import MediaTrack
from muse.core.playback_config import PlaybackConfig
from muse.core.playlist import GROUP_MAX_MINUTES_KEY, GROUP_MAX_TRACKS_KEY, Playlist
from muse.core.sort_config import SortConfig
from muse.utils.app_info_cache import app_info_cache
from muse.utils.globals import TrackResult
from lib.logging_setup import get_logger
from lib.translations import I18N

_ = I18N._

logger = get_logger(__name__)


class PlaybackConfigMaster:
    """Manages multiple PlaybackConfig instances with interleaving or stacking.

    Provides the same interface as PlaybackConfig so that Playback can use
    either one transparently. When constructed with a single config and
    default weights, it behaves identically to a bare PlaybackConfig (the
    ALL_MUSIC code-path).

    Two modes are supported:

    **Interleaved** (``stacked=False``, default) -- weighted round-robin::

        Given:  configs = [A, B, C]
                weights = [2, 1, 3]

        Cycle:  A, A, B, C, C, C, A, A, B, C, C, C, ...

        When A is exhausted:
                B, C, C, C, B, C, C, C, ...

    **Stacked** (``stacked=True``) -- sequential playback::

        Play all of A, then all of B, then all of C.
        Weights are ignored.

    When all configs are exhausted, playback stops
    (``next_track`` returns ``TrackResult()``).
    """

    last_extension_played: datetime.datetime = datetime.datetime.now()
    ready_for_extension: bool = True
    open_configs: List['PlaybackConfigMaster'] = []

    # ------------------------------------------------------------------
    # Extension handling
    # ------------------------------------------------------------------

    @staticmethod
    def get_playing_config() -> Optional['PlaybackConfigMaster']:
        """Return the currently playing master config, or None."""
        for _config in PlaybackConfigMaster.open_configs:
            if _config.playing:
                return _config
        return None

    @staticmethod
    def get_playing_track() -> Optional[MediaTrack]:
        """Return the current track from the playing master config, or None."""
        playing = PlaybackConfigMaster.get_playing_config()
        if not playing:
            return None
        return playing.current_track()

    _WAIT_LOG_INTERVAL_SECONDS = 600  # log recurrence at 10-minute intervals, not every poll

    @staticmethod
    def assign_extension(new_file: str) -> None:
        waited = 0.0
        while not PlaybackConfigMaster.ready_for_extension:
            if waited % PlaybackConfigMaster._WAIT_LOG_INTERVAL_SECONDS == 0:
                logger.info("Waiting for config to accept extension...")
            time.sleep(5)
            waited += 5
        logger.info("Assigning extension to playback")
        PlaybackConfigMaster.ready_for_extension = False
        for open_config in PlaybackConfigMaster.open_configs:
            open_config.set_next_track_override(new_file)

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------

    def __init__(self, playback_configs: Optional[List[PlaybackConfig]] = None,
                 weights: Optional[List[int]] = None,
                 stacked: bool = False,
                 override_sort_config: Optional[SortConfig] = None) -> None:
        self.playback_configs: List[PlaybackConfig] = playback_configs or []
        self.weights: List[int] = weights or [1] * len(self.playback_configs)
        self.stacked: bool = stacked
        self.override_sort_config: Optional[SortConfig] = override_sort_config

        if len(self.weights) != len(self.playback_configs):
            raise ValueError(
                f"weights length ({len(self.weights)}) != "
                f"playback_configs length ({len(self.playback_configs)})"
            )

        if self.override_sort_config is not None:
            for pc in self.playback_configs:
                pc.sort_config = pc.sort_config.merge(self.override_sort_config)

        # Cursor / interleaving state
        self._config_cursor: int = 0
        self._prev_config_cursor: int = 0
        self._weight_counter: int = 0
        self._active_mask: List[bool] = [True] * len(self.playback_configs)

        # Playback state
        self.playing: bool = False
        self.played_tracks: List[MediaTrack] = []
        self.next_track_override: Optional[str] = None

        # Group limit tracking
        self._current_group: Optional[str] = None
        self._current_group_time: float = 0.0

        PlaybackConfigMaster.open_configs.append(self)

    # ------------------------------------------------------------------
    # Cursor helpers
    # ------------------------------------------------------------------

    def _advance_cursor_interleaved(self) -> bool:
        """Move to the next active config in the round-robin.

        Returns True if an active config was found, False if all are exhausted.
        """
        if not any(self._active_mask):
            return False
        start = self._config_cursor
        while True:
            self._config_cursor = (self._config_cursor + 1) % len(self.playback_configs)
            self._weight_counter = 0
            if self._active_mask[self._config_cursor]:
                return True
            if self._config_cursor == start:
                return False

    def _advance_cursor_stacked(self) -> bool:
        """Move linearly to the next active config (no wrap-around).

        Returns True if a subsequent active config was found, False if
        all remaining configs are exhausted.
        """
        for i in range(self._config_cursor + 1, len(self.playback_configs)):
            if self._active_mask[i]:
                self._config_cursor = i
                self._weight_counter = 0
                return True
        return False

    def _advance_cursor(self) -> bool:
        if self.stacked:
            return self._advance_cursor_stacked()
        return self._advance_cursor_interleaved()

    def _peek_next_config_interleaved(self) -> Optional[PlaybackConfig]:
        """Return the config that *would* provide the next track without
        mutating any interleaving state (round-robin)."""
        if not any(self._active_mask):
            return None

        cursor = self._config_cursor
        counter = self._weight_counter

        # If we've already drawn enough from this slot, peek at the next.
        if counter >= self.weights[cursor] or not self._active_mask[cursor]:
            start = cursor
            while True:
                cursor = (cursor + 1) % len(self.playback_configs)
                if self._active_mask[cursor]:
                    return self.playback_configs[cursor]
                if cursor == start:
                    return None
        return self.playback_configs[cursor]

    def _peek_next_config_stacked(self) -> Optional[PlaybackConfig]:
        """Return the current stacked config, or the next active one."""
        if self._active_mask[self._config_cursor]:
            return self.playback_configs[self._config_cursor]
        for i in range(self._config_cursor + 1, len(self.playback_configs)):
            if self._active_mask[i]:
                return self.playback_configs[i]
        return None

    def _peek_next_config(self) -> Optional[PlaybackConfig]:
        if self.stacked:
            return self._peek_next_config_stacked()
        return self._peek_next_config_interleaved()

    # ------------------------------------------------------------------
    # Core playback interface
    # ------------------------------------------------------------------

    def _stamp_result(self, result: TrackResult) -> TrackResult:
        """Attach config-level metadata to a child config's TrackResult."""
        return result._replace(
            config_index=self._config_cursor,
            config_changed=(self._config_cursor != self._prev_config_cursor),
        )

    def _handle_exhaustion(self, config: PlaybackConfig,
                           skip_grouping: bool,
                           places_from_current: int,
                           result: TrackResult) -> TrackResult:
        """Shared exhaustion logic for both stacked and interleaved modes."""
        if config.loop:
            config.get_list().reset()
            result = config.next_track(
                skip_grouping=skip_grouping,
                places_from_current=places_from_current,
            )

        if result.track is None:
            self._active_mask[self._config_cursor] = False
            if self._advance_cursor():
                return self.next_track(skip_grouping, places_from_current)
            return TrackResult()

        return result

    def next_track(self, skip_grouping: bool = False,
                   places_from_current: int = 0) -> TrackResult:
        """Get the next track (stacked or interleaved depending on mode)."""
        self.playing = True

        # Handle override (e.g. from library extender)
        if self.next_track_override is not None:
            track = MediaTrack(self.next_track_override)
            track.set_is_extended()
            self.next_track_override = None
            PlaybackConfigMaster.ready_for_extension = True
            # An override does not come from any playlist, so nothing below
            # records it as played. Only the filepath is noted -- see
            # note_track_played for why the attribute histories are not.
            Playlist.note_track_played(track)
            return TrackResult(track)

        if not any(self._active_mask):
            return TrackResult()

        self._prev_config_cursor = self._config_cursor

        config = self.playback_configs[self._config_cursor]
        result = config.next_track(
            skip_grouping=skip_grouping,
            places_from_current=places_from_current,
        )

        if result.track is None:
            result = self._handle_exhaustion(
                config, skip_grouping, places_from_current, result
            )
            if result.track is None:
                return result

        self._weight_counter += 1
        self.played_tracks.append(result.track)

        if not self.stacked and self._weight_counter >= self.weights[self._config_cursor]:
            self._advance_cursor()

        return self._stamp_result(result)

    def seek_to_track(self, target_filepath: str) -> bool:
        """Reposition the playlist so the next ``next_track()`` call returns
        the track identified by *target_filepath*.

        Works for both forward and backward seeking.  Only the index
        pointer of the playlist containing the target track is moved;
        other playlists and the played/pending bookkeeping of skipped-over
        tracks are left intact so the user can still seek back to them.

        Returns ``True`` if the track was found and the position was set.
        """
        for ci, pc in enumerate(self.playback_configs):
            playlist = pc.get_list()
            for ti, track in enumerate(playlist.sorted_tracks):
                fp = track.get_parent_filepath()
                if fp == target_filepath or track.filepath == target_filepath:
                    old_idx = playlist.current_track_index
                    playlist.current_track_index = ti - 1
                    direction = "forward" if ti - 1 > old_idx else "backward"
                    logger.info(
                        f"seek_to_track: config={ci}, {direction} "
                        f"index {old_idx}->{ti - 1}, "
                        f"pending={len(playlist.pending_tracks)}, "
                        f"played={len(playlist.played_tracks)}, "
                        f"total={len(playlist.sorted_tracks)}"
                    )

                    self._config_cursor = ci
                    self._weight_counter = 0
                    self._active_mask[ci] = True
                    return True
        logger.warning(_("seek_to_track: target not found: {0}").format(target_filepath))
        return False

    def upcoming_track(self, places_from_current: int = 1) -> TrackResult:
        """Peek at the next track without advancing state."""
        if self.next_track_override is not None:
            track = MediaTrack(self.next_track_override)
            track.set_is_extended()
            return TrackResult(track)

        cfg = self._peek_next_config()
        if cfg is None:
            return TrackResult()
        result = cfg.upcoming_track(places_from_current=places_from_current)
        # Determine if the peeked config differs from the current one.
        peek_index = self.playback_configs.index(cfg)
        return result._replace(
            config_index=peek_index,
            config_changed=(peek_index != self._config_cursor),
        )

    def current_track(self) -> Optional[MediaTrack]:
        cfg = self.current_playback_config
        return cfg.current_track() if cfg else None

    def set_next_track_override(self, new_file: str) -> None:
        self.next_track_override = new_file

    # ------------------------------------------------------------------
    # Property proxies (Playback compatibility)
    # ------------------------------------------------------------------

    @property
    def current_playback_config(self) -> Optional[PlaybackConfig]:
        if 0 <= self._config_cursor < len(self.playback_configs):
            return self.playback_configs[self._config_cursor]
        return None

    @property
    def enable_long_track_splitting(self) -> bool:
        cfg = self.current_playback_config
        return cfg.enable_long_track_splitting if cfg else False

    @property
    def long_track_splitting_time_cutoff_minutes(self) -> int:
        cfg = self.current_playback_config
        return cfg.long_track_splitting_time_cutoff_minutes if cfg else 20

    @property
    def total(self) -> int:
        """Master playlists run until all configs are exhausted."""
        return -1

    @property
    def data_callbacks(self) -> Optional[Any]:
        cfg = self.current_playback_config
        return cfg.data_callbacks if cfg else None

    def get_list(self) -> Optional[Playlist]:
        cfg = self.current_playback_config
        return cfg.get_list() if cfg else None

    def upcoming_grouping(self) -> Optional[str]:
        cfg = self.current_playback_config
        return cfg.upcoming_grouping() if cfg else None

    def split_track(self, track: MediaTrack, do_split_override: bool = True,
                    offset: int = 1) -> MediaTrack:
        cfg = self.current_playback_config
        if cfg:
            return cfg.split_track(track, do_split_override, offset)
        raise Exception("No current configuration available")

    def maximum_plays(self) -> int:
        return 1

    def length(self) -> int:
        return sum(c.length() for c in self.playback_configs)

    def remaining_count(self) -> int:
        return sum(c.remaining_count() for c in self.playback_configs)

    def set_playing(self, playing: bool = True) -> None:
        self.playing = playing

    # ------------------------------------------------------------------
    # Group limit helpers
    # ------------------------------------------------------------------

    def update_group_time(self, group_name: Optional[str], duration_seconds: float) -> None:
        """Record that a track from *group_name* just finished playing.

        Resets the accumulated time whenever the group changes so each new
        group starts its clock from zero.
        """
        if group_name != self._current_group:
            self._current_group = group_name
            self._current_group_time = 0.0
        self._current_group_time += duration_seconds

    def has_exceeded_group_limits(self, track_result: TrackResult) -> bool:
        """Return True if either group limit has been reached after the last track.

        Only evaluated when a grouping sort type is active (i.e. current_grouping
        is set on the TrackResult).  A limit of 0 means unlimited.
        """
        if not track_result.current_grouping:
            return False

        max_tracks = app_info_cache.get(GROUP_MAX_TRACKS_KEY, 0)
        if max_tracks and track_result.group_position is not None:
            if track_result.group_position >= max_tracks:
                logger.info(
                    f"Group track limit reached: {track_result.group_position}/{max_tracks} "
                    f"tracks in group '{track_result.current_grouping}'"
                )
                return True

        max_minutes = app_info_cache.get(GROUP_MAX_MINUTES_KEY, 0)
        if max_minutes and self._current_group_time >= max_minutes * 60:
            logger.info(
                f"Group time limit reached: {self._current_group_time / 60:.1f}/{max_minutes} min "
                f"in group '{track_result.current_grouping}'"
            )
            return True

        return False

    # ------------------------------------------------------------------
    # Dunder helpers
    # ------------------------------------------------------------------

    def __str__(self) -> str:
        config_strs = [str(c) for c in self.playback_configs]
        weight_strs = [str(w) for w in self.weights]
        active = sum(self._active_mask)
        mode = "stacked" if self.stacked else "interleaved"
        return (
            f"PlaybackConfigMaster(configs=[{', '.join(config_strs)}], "
            f"weights=[{', '.join(weight_strs)}], mode={mode}, "
            f"active={active}/{len(self.playback_configs)})"
        )

    def __eq__(self, other: Any) -> bool:
        if not isinstance(other, PlaybackConfigMaster):
            return False
        return (self.playback_configs == other.playback_configs
                and self.weights == other.weights)

    def __hash__(self) -> int:
        return hash((tuple(self.playback_configs), tuple(self.weights)))

    def __deepcopy__(self, memo: Dict[int, Any]) -> 'PlaybackConfigMaster':
        cls = self.__class__
        result = cls.__new__(cls)
        memo[id(self)] = result
        for k, v in self.__dict__.items():
            if k != "playback_configs":
                setattr(result, k, deepcopy(v, memo))
        return result

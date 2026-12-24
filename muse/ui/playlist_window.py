"""
Playlist management window (PySide6).
Port of ui/playlist_window.py; uses PlaylistDescriptor / PlaylistDescriptorStore for
persistence and PlaybackConfigMaster for interleaved playback.
"""

import os
from datetime import datetime
from typing import Optional

from PySide6.QtWidgets import (
    QVBoxLayout,
    QHBoxLayout,
    QGridLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QComboBox,
    QListWidget,
    QWidget,
    QFrame,
    QCheckBox,
    QSpinBox,
    QRadioButton,
    QButtonGroup,
    QMessageBox,
    QInputDialog,
    QMenu,
)
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor

from lib.multi_display_qt import SmartWindow
from muse.library_data.library_data import LibraryDataSearch
from muse.core.playback_config import PlaybackConfig
from muse.core.playback_config_master import PlaybackConfigMaster
from muse.core.playlist_descriptor import PlaylistDescriptor, PlaylistDescriptorStore
from muse.core.playback_state import PlaybackStateManager
from muse.core.sort_config import SortConfig
from muse.ui.app_style import AppStyle
from muse.ui.sort_config_window import SortConfigWindow
from muse.utils.app_info_cache import app_info_cache
from muse.utils.config import config
from muse.utils.globals import PlaylistSortType, PlaybackMasterStrategy
from lib.logging_setup import get_logger
from lib.translations import I18N

_ = I18N._
logger = get_logger(__name__)


class MasterPlaylistWindow(SmartWindow):
    """Window for assembling a master playlist from playlist descriptors.

    Left panel shows available PlaylistDescriptors (from PlaylistDescriptorStore).
    Right panel shows the current master playlist with per-entry weight /
    loop controls and reordering.
    Bottom shows an interspersed preview.
    """

    top_level = None

    def __init__(self, master, app_actions, library_data=None, dimensions="860x780"):
        super().__init__(
            persistent_parent=master,
            position_parent=master,
            title=_("Playlists"),
            geometry=dimensions,
            offset_x=50,
            offset_y=50,
        )
        MasterPlaylistWindow.top_level = self
        self.master = master
        self.app_actions = app_actions
        self.library_data = library_data

        self._playlist_descriptors = {}
        self._master_entries = []  # list of dicts: {name, playlist_descriptor, playback_config, weight, loop}
        self._preview_track_keys = []  # parallel to preview list: "title - artist" for matching
        self._preview_track_objects = []  # parallel to preview list: MediaTrack or None
        self._current_highlight_row = -1
        self._queue_start_row = 0  # first row that belongs to the queue (after history)

        self.setStyleSheet(AppStyle.get_stylesheet())
        self._build_ui()
        self._load_available()
        self._load_existing_master()
        self._refresh_master_list()
        self.show()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 10)

        panels = QHBoxLayout()

        # --- Left panel: available playlists ---
        left = QVBoxLayout()
        left.addWidget(QLabel(_("Available Playlists"), self))
        self._avail_list = QListWidget(self)
        self._avail_list.setMinimumWidth(250)
        self._avail_list.setMaximumHeight(180)
        self._avail_list.doubleClicked.connect(lambda __unused: self._add_to_master())
        left.addWidget(self._avail_list, 0)

        avail_btns = QHBoxLayout()
        new_pl_btn = QPushButton(_("New Playlist"), self)
        new_pl_btn.clicked.connect(self._open_new_playlist)
        avail_btns.addWidget(new_pl_btn)
        edit_pl_btn = QPushButton(_("Edit"), self)
        edit_pl_btn.clicked.connect(self._edit_playlist)
        avail_btns.addWidget(edit_pl_btn)
        freeze_btn = QPushButton(_("Freeze to Tracks"), self)
        freeze_btn.clicked.connect(self._freeze_to_tracks)
        avail_btns.addWidget(freeze_btn)
        del_btn = QPushButton(_("Delete"), self)
        del_btn.clicked.connect(self._delete_available)
        avail_btns.addWidget(del_btn)
        avail_btns.addStretch()
        left.addLayout(avail_btns)
        left.addStretch()
        panels.addLayout(left, 1)

        # --- Centre: add/remove arrows ---
        centre = QVBoxLayout()
        centre.addSpacing(30)
        add_btn = QPushButton(">>>", self)
        add_btn.clicked.connect(self._add_to_master)
        centre.addWidget(add_btn)
        rem_btn = QPushButton("<<<", self)
        rem_btn.clicked.connect(self._remove_from_master)
        centre.addWidget(rem_btn)
        centre.addStretch()
        panels.addLayout(centre)

        # --- Right panel: master playlist ---
        right = QVBoxLayout()
        right.addWidget(QLabel(_("Master Playlist"), self))
        self._master_list = QListWidget(self)
        self._master_list.setMinimumWidth(280)
        self._master_list.setMaximumHeight(180)
        self._master_list.doubleClicked.connect(self._remove_from_master)
        self._master_list.currentRowChanged.connect(self._on_master_select)
        right.addWidget(self._master_list, 0)

        # Per-entry controls
        ctrl = QHBoxLayout()
        self._weight_label = QLabel(_("Weight:"), self)
        ctrl.addWidget(self._weight_label)
        self._weight_spin = QSpinBox(self)
        self._weight_spin.setRange(1, 99)
        self._weight_spin.setValue(1)
        self._weight_spin.valueChanged.connect(self._on_weight_change)
        ctrl.addWidget(self._weight_spin)
        self._loop_check = QCheckBox(_("Loop"), self)
        self._loop_check.stateChanged.connect(self._on_loop_change)
        ctrl.addWidget(self._loop_check)
        up_btn = QPushButton(_("Up"), self)
        up_btn.clicked.connect(self._move_up)
        ctrl.addWidget(up_btn)
        down_btn = QPushButton(_("Down"), self)
        down_btn.clicked.connect(self._move_down)
        ctrl.addWidget(down_btn)
        shuffle_btn = QPushButton(_("Shuffle"), self)
        shuffle_btn.clicked.connect(self._shuffle_playlist)
        ctrl.addWidget(shuffle_btn)
        ctrl.addStretch()
        right.addLayout(ctrl)

        # Stacked mode toggle
        self._stacked_check = QCheckBox(_("Stack (play sequentially)"), self)
        self._stacked_check.stateChanged.connect(self._on_stacked_change)
        right.addWidget(self._stacked_check)

        # Master-level sort config override (reads/writes PlaybackStateManager)
        self._override_sort_config: Optional[SortConfig] = PlaybackStateManager.get_override_sort_config()
        sort_cfg_row = QHBoxLayout()
        sort_cfg_btn = QPushButton(_("Sort Config Override..."), self)
        sort_cfg_btn.clicked.connect(self._open_override_sort_config)
        sort_cfg_row.addWidget(sort_cfg_btn)
        self._sort_cfg_label = QLabel(
            _("(custom)") if self._override_sort_config else _("(defaults)"), self
        )
        sort_cfg_row.addWidget(self._sort_cfg_label)
        sort_cfg_row.addStretch()
        right.addLayout(sort_cfg_row)

        panels.addLayout(right, 1)

        outer.addLayout(panels, 0)

        # --- Bottom: preview ---
        preview_frame = QFrame(self)
        preview_layout = QVBoxLayout(preview_frame)
        preview_layout.setContentsMargins(0, 5, 0, 0)
        self._preview_label = QLabel(_("Interspersed Preview"), self)
        preview_layout.addWidget(self._preview_label)
        self._preview_list = QListWidget(self)
        self._preview_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._preview_list.customContextMenuRequested.connect(self._on_preview_context_menu)
        self._preview_list.itemDoubleClicked.connect(self._on_preview_double_click)
        preview_layout.addWidget(self._preview_list, 1)
        outer.addWidget(preview_frame, 1)

    # ------------------------------------------------------------------
    # Data loading
    # ------------------------------------------------------------------

    def _load_available(self):
        self._playlist_descriptors = PlaylistDescriptorStore.load_all(cache=app_info_cache)
        self._refresh_available_list()

    def _load_existing_master(self):
        """Populate master entries from existing PlaybackStateManager config.

        Falls back to the active (currently playing) config so that the
        user can see the current playlist even in ALL_MUSIC mode.
        """
        master = PlaybackStateManager.get_master_config()
        if not master or not master.playback_configs:
            master = PlaybackStateManager.get_active_config()
        if master and hasattr(master, 'playback_configs') and master.playback_configs:
            for i, pc in enumerate(master.playback_configs):
                weight = master.weights[i] if i < len(master.weights) else 1
                pd = pc.get_playlist_descriptor()
                self._master_entries.append({
                    "name": pd.name if pd else str(pc),
                    "playlist_descriptor": pd,
                    "playback_config": pc,
                    "weight": weight,
                    "loop": getattr(pc, 'loop', False),
                })
            if getattr(master, 'stacked', False):
                self._stacked_check.setChecked(True)
            override_sc = getattr(master, 'override_sort_config', None)
            if override_sc is not None:
                self._override_sort_config = override_sc
                PlaybackStateManager.set_override_sort_config(override_sc)
                self._sort_cfg_label.setText(_("(custom)"))


    # ------------------------------------------------------------------
    # List refresh helpers
    # ------------------------------------------------------------------

    def _refresh_available_list(self):
        self._avail_list.clear()
        for name, pd in self._playlist_descriptors.items():
            sort_label = pd.sort_type.get_translation()
            self._avail_list.addItem(
                f"{name}  ({pd.get_source_description()})  [{sort_label}]"
            )

    def _refresh_master_list(self):
        self._master_list.blockSignals(True)
        self._master_list.clear()
        for entry in self._master_entries:
            loop_label = _("yes") if entry["loop"] else _("no")
            pc = entry.get("playback_config")
            sort_label = ""
            count_label = ""
            if pc:
                sort_label = pc.type.get_translation()
                try:
                    count_label = str(pc.get_list().size())
                except Exception:
                    count_label = "?"
            meta = f"{sort_label}, {count_label} tracks" if sort_label else ""
            self._master_list.addItem(
                f"{entry['name']}  [w:{entry['weight']}  loop:{loop_label}]"
                + (f"  ({meta})" if meta else "")
            )
        self._master_list.blockSignals(False)
        self._update_preview()

    # ------------------------------------------------------------------
    # Available panel actions
    # ------------------------------------------------------------------

    def _open_new_playlist(self):
        PlaylistModifyWindow(self, self.app_actions, self.library_data,
                             on_save=self._on_playlist_saved)

    def _edit_playlist(self):
        row = self._avail_list.currentRow()
        if row < 0:
            return
        name = list(self._playlist_descriptors.keys())[row]
        pd = self._playlist_descriptors[name]
        PlaylistModifyWindow(self, self.app_actions, self.library_data,
                             on_save=self._on_playlist_saved, editing=pd)

    def _on_playlist_saved(self):
        """Callback from PlaylistModifyWindow after a playlist is saved."""
        self._load_available()

    def _freeze_to_tracks(self):
        """Convert a search/directory playlist to an explicit track list."""
        row = self._avail_list.currentRow()
        if row < 0:
            return
        name = list(self._playlist_descriptors.keys())[row]
        pd = self._playlist_descriptors[name]
        if not pd.can_freeze():
            QMessageBox.information(
                self, _("Freeze to Tracks"),
                _("This playlist is already track-based.")
            )
            return
        if self.library_data is None:
            QMessageBox.critical(self, _("Error"), _("Library data not available."))
            return
        reply = QMessageBox.question(
            self, _("Freeze to Tracks"),
            _("Convert \"{0}\" to an explicit track list?\n\n"
              "This will resolve the current {1} source and replace it "
              "with a fixed list of tracks. This cannot be undone.").format(
                name, "search" if pd.is_search_based() else "directory"
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            count = pd.freeze_to_tracks(self.library_data)
            PlaylistDescriptorStore.save(pd, cache=app_info_cache)
            self._load_available()
            QMessageBox.information(
                self, _("Freeze to Tracks"),
                _("Playlist \"{0}\" frozen to {1} tracks.").format(name, count)
            )
        except Exception as e:
            logger.error(_("Failed to freeze playlist '{0}': {1}").format(name, e))
            QMessageBox.critical(self, _("Error"), str(e))

    def _delete_available(self):
        row = self._avail_list.currentRow()
        if row < 0:
            return
        name = list(self._playlist_descriptors.keys())[row]
        reply = QMessageBox.question(
            self, _("Delete"),
            _("Delete playlist \"{0}\"?").format(name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            PlaylistDescriptorStore.delete(name, cache=app_info_cache)
            self._load_available()

    # ------------------------------------------------------------------
    # Master panel actions
    # ------------------------------------------------------------------

    def _add_to_master(self):
        row = self._avail_list.currentRow()
        if row < 0:
            return
        name = list(self._playlist_descriptors.keys())[row]
        pd = self._playlist_descriptors[name]

        try:
            pc = PlaybackConfig.from_playlist_descriptor(
                pd,
                data_callbacks=self.library_data.data_callbacks if self.library_data else None,
                library_data=self.library_data,
            )
        except Exception as e:
            logger.error(_("Failed to create PlaybackConfig from '{0}': {1}").format(name, e))
            QMessageBox.critical(self, _("Error"), str(e))
            return

        self._master_entries.append({
            "name": name,
            "playlist_descriptor": pd,
            "playback_config": pc,
            "weight": 1,
            "loop": pc.loop,
        })
        self._apply_master_change()

    def _remove_from_master(self):
        row = self._master_list.currentRow()
        if row < 0:
            return
        del self._master_entries[row]
        self._apply_master_change()

    def _on_master_select(self, row):
        if row < 0 or row >= len(self._master_entries):
            return
        entry = self._master_entries[row]
        self._weight_spin.blockSignals(True)
        self._weight_spin.setValue(entry["weight"])
        self._weight_spin.blockSignals(False)
        self._loop_check.blockSignals(True)
        self._loop_check.setChecked(entry["loop"])
        self._loop_check.blockSignals(False)

    def _on_weight_change(self, value):
        row = self._master_list.currentRow()
        if row < 0 or row >= len(self._master_entries):
            return
        self._master_entries[row]["weight"] = max(1, value)
        self._apply_master_change()

    def _on_loop_change(self, _state):
        row = self._master_list.currentRow()
        if row < 0 or row >= len(self._master_entries):
            return
        loop_val = self._loop_check.isChecked()
        self._master_entries[row]["loop"] = loop_val
        pc = self._master_entries[row].get("playback_config")
        if pc:
            pc.loop = loop_val
        self._apply_master_change()

    def _on_stacked_change(self, _state):
        stacked = self._stacked_check.isChecked()
        self._weight_label.setEnabled(not stacked)
        self._weight_spin.setEnabled(not stacked)
        self._preview_label.setText(
            _("Sequential Preview") if stacked else _("Interspersed Preview")
        )
        self._apply_master_change()

    def _open_override_sort_config(self):
        dlg = SortConfigWindow(
            self,
            sort_config=self._override_sort_config,
            is_override=True,
        )
        if dlg.exec() == SortConfigWindow.DialogCode.Accepted:
            result = dlg.get_result()
            if result is not None and result.is_default():
                result = None
            self._override_sort_config = result
            PlaybackStateManager.set_override_sort_config(result)
            self._sort_cfg_label.setText(
                _("(custom)") if result else _("(defaults)")
            )
            self._apply_master_change()

    def _move_up(self):
        row = self._master_list.currentRow()
        if row <= 0:
            return
        self._master_entries[row], self._master_entries[row - 1] = \
            self._master_entries[row - 1], self._master_entries[row]
        self._apply_master_change()
        self._master_list.setCurrentRow(row - 1)

    def _move_down(self):
        row = self._master_list.currentRow()
        if row < 0 or row >= len(self._master_entries) - 1:
            return
        self._master_entries[row], self._master_entries[row + 1] = \
            self._master_entries[row + 1], self._master_entries[row]
        self._apply_master_change()
        self._master_list.setCurrentRow(row + 1)

    def _shuffle_playlist(self):
        """Re-sort all master playlists where shuffling is non-redundant."""
        shuffled = 0
        for entry in self._master_entries:
            pc = entry.get("playback_config")
            if pc is None:
                continue
            pd = entry.get("playlist_descriptor")
            if pd and pd.is_reshuffle_redundant():
                continue
            try:
                pc.get_list().sort()
                shuffled += 1
            except Exception as e:
                logger.error(_("Failed to shuffle playlist '{0}': {1}").format(entry['name'], e))

        if shuffled:
            self._refresh_master_list()

    # ------------------------------------------------------------------
    # Master config rebuild + strategy activation
    # ------------------------------------------------------------------

    def _apply_master_change(self):
        """Rebuild PlaybackConfigMaster from entries, update state, refresh UI."""
        self._refresh_master_list()

        if self._master_entries:
            configs = [e["playback_config"] for e in self._master_entries]
            weights = [e["weight"] for e in self._master_entries]
            master = PlaybackConfigMaster(
                configs, weights,
                stacked=self._stacked_check.isChecked(),
                override_sort_config=self._override_sort_config,
            )
            PlaybackStateManager.set_master_config(master)
            try:
                self.app_actions.set_playback_master_strategy(
                    PlaybackMasterStrategy.PLAYLIST_CONFIG
                )
            except (AttributeError, TypeError):
                pass
        else:
            PlaybackStateManager.clear_master_config()
            try:
                self.app_actions.set_playback_master_strategy(
                    PlaybackMasterStrategy.ALL_MUSIC
                )
            except (AttributeError, TypeError):
                pass

    # ------------------------------------------------------------------
    # Preview
    #
    # TODO: When ALL_MUSIC is the active strategy but a PLAYLIST_CONFIG
    # master_config also exists (e.g. after search_and_play), the user
    # should be able to view either the live ALL_MUSIC queue or their
    # stored playlist configuration preview.  Consider a toggle or tab
    # so both views are accessible without switching the playback
    # strategy.
    # ------------------------------------------------------------------

    @staticmethod
    def _format_track(t) -> str:
        """Format a MediaTrack (or similar) into a display string."""
        title = getattr(t, 'title', None)
        artist = getattr(t, 'artist', None)
        if not title:
            fp = getattr(t, 'filepath', '')
            title = os.path.basename(fp) if fp else '?'
        return f"{title} - {artist}" if artist else title

    def _get_entry_tracks(self, entry):
        """Return a list of (display_str, MediaTrack) from a master entry's playlist."""
        pc = entry.get("playback_config")
        if pc is None:
            return []
        try:
            playlist = pc.get_list()
        except Exception:
            return []
        tracks = getattr(playlist, 'sorted_tracks', None)
        if not tracks:
            return []
        return [(self._format_track(t), t) for t in tracks]

    def _update_preview(self, max_tracks: int = 30):
        """Show a track preview (stacked or interleaved).

        When playback is active, delegates to ``_update_live_preview`` which
        reads the real ``PlaybackConfigMaster`` state.  Otherwise, simulates
        the ordering from the UI-configured entries.
        """
        active = PlaybackStateManager.get_active_config()
        if active and hasattr(active, 'played_tracks') and active.played_tracks:
            self._update_live_preview(active, max_tracks=max_tracks)
            return

        self._preview_label.setText(_("Interspersed Preview"))
        self._preview_list.clear()
        self._preview_track_keys = []
        self._preview_track_objects = []
        self._current_highlight_row = -1
        self._queue_start_row = 0
        if not self._master_entries:
            return

        names = [e["name"] for e in self._master_entries]
        weights = [e["weight"] for e in self._master_entries]
        entry_tracks = [self._get_entry_tracks(e) for e in self._master_entries]
        has_tracks = any(len(t) > 0 for t in entry_tracks)
        stacked = self._stacked_check.isChecked()

        preview_items = []
        track_keys = []
        track_objects = []

        if stacked:
            for i, name in enumerate(names):
                pairs = entry_tracks[i] if has_tracks else []
                if pairs:
                    for display, track in pairs:
                        if len(preview_items) >= max_tracks:
                            break
                        prefix = f"[{name}] " if len(names) > 1 else ""
                        preview_items.append(f"{prefix}{display}")
                        track_keys.append(display)
                        track_objects.append(track)
                else:
                    if len(preview_items) < max_tracks:
                        preview_items.append(name)
                        track_keys.append("")
                        track_objects.append(None)
                if len(preview_items) >= max_tracks:
                    break
        else:
            track_cursors = [0] * len(names)
            rr_cursor = 0
            rr_counter = 0

            for _t in range(max_tracks):
                for _attempt in range(len(names)):
                    if rr_counter >= weights[rr_cursor]:
                        rr_cursor = (rr_cursor + 1) % len(names)
                        rr_counter = 0
                    break

                if has_tracks:
                    pairs = entry_tracks[rr_cursor]
                    idx = track_cursors[rr_cursor]
                    if pairs and idx < len(pairs):
                        display, track = pairs[idx]
                        label = names[rr_cursor] if len(names) > 1 else ""
                        prefix = f"[{label}] " if label else ""
                        preview_items.append(f"{prefix}{display}")
                        track_keys.append(display)
                        track_objects.append(track)
                        track_cursors[rr_cursor] += 1
                    else:
                        preview_items.append(f"[{names[rr_cursor]}] —")
                        track_keys.append("")
                        track_objects.append(None)
                else:
                    preview_items.append(names[rr_cursor])
                    track_keys.append("")
                    track_objects.append(None)

                rr_counter += 1
                if rr_counter >= weights[rr_cursor]:
                    rr_cursor = (rr_cursor + 1) % len(names)
                    rr_counter = 0

        self._preview_track_keys = track_keys
        self._preview_track_objects = track_objects
        for i, item in enumerate(preview_items):
            self._preview_list.addItem(f"  {i + 1}. {item}")

    # ------------------------------------------------------------------
    # Live preview (synchronised with PlaybackConfigMaster)
    # ------------------------------------------------------------------

    def _update_live_preview(self, master, max_tracks: int = 30,
                             history_count: int = 3):
        """Rebuild the preview from the live PlaybackConfigMaster state.

        Layout:
          - A few recently-played tracks (history, dimmed).
          - All remaining tracks in their original sorted order, including
            any that were skipped over by a forward seek.  The currently
            playing track is highlighted at its natural sorted position.
        """
        played_count = len(master.played_tracks) if master.played_tracks else 0
        self._preview_label.setText(
            _("Interspersed Preview") + f"  ({played_count} " + _("played") + ")"
        )
        self._preview_list.clear()
        self._preview_track_keys = []
        self._preview_track_objects = []
        self._current_highlight_row = -1
        multi = len(master.playback_configs) > 1

        def _name_for(cfg_idx):
            pc = master.playback_configs[cfg_idx]
            pd = getattr(pc, 'playlist_descriptor', None)
            return pd.name if pd else str(pc)

        # --- Recently played (from master.played_tracks, excluding current) ---
        played = master.played_tracks or []
        # The last entry in played is the currently playing track; show
        # only the ones before it as history.
        history_played = played[:-1] if played else []
        history_start = max(0, len(history_played) - history_count)
        history_slice = history_played[history_start:]

        highlight_row = -1
        row = 0

        for t in history_slice:
            key = self._format_track(t)
            prefix = ""
            if multi:
                for ci, pc in enumerate(master.playback_configs):
                    pl = getattr(pc, 'list', None)
                    if pl and hasattr(pl, 'played_tracks'):
                        fp = getattr(t, 'filepath', None) or getattr(t, 'get_parent_filepath', lambda: None)()
                        if fp and fp in pl.played_tracks:
                            prefix = f"[{_name_for(ci)}] "
                            break
            self._preview_list.addItem(f"  {row + 1}. {prefix}{key}")
            self._preview_track_keys.append(key)
            self._preview_track_objects.append(t)
            row += 1

        self._queue_start_row = row

        # --- Queue: current track + all pending, in original sorted order ---
        # Build a unified list of (config_index, track, is_current) tuples
        # that preserves each playlist's sorted order and includes tracks
        # that were skipped over by a forward seek.
        remaining_tracks = []
        current_track = played[-1] if played else None
        current_fp = (
            getattr(current_track, 'filepath', None)
            or getattr(current_track, 'get_parent_filepath', lambda: None)()
        ) if current_track else None

        for ci, pc in enumerate(master.playback_configs):
            try:
                playlist = pc.get_list()
            except Exception:
                remaining_tracks.append([])
                continue
            sorted_t = getattr(playlist, 'sorted_tracks', [])
            cur_idx = getattr(playlist, 'current_track_index', -1)
            pending_set = set(getattr(playlist, 'pending_tracks', []))
            remaining = []
            for ti, t in enumerate(sorted_t):
                fp = t.get_parent_filepath()
                if ti == cur_idx and current_fp and (fp == current_fp or t.filepath == current_fp):
                    remaining.append((ci, t, True))
                elif fp in pending_set:
                    remaining.append((ci, t, False))
            remaining_tracks.append(remaining)

        upcoming_limit = max_tracks - row
        if upcoming_limit <= 0:
            self._current_highlight_row = highlight_row
            if highlight_row >= 0:
                self._preview_list.scrollToItem(self._preview_list.item(highlight_row))
            return

        def _add_queue_item(ci_idx, t, is_current):
            nonlocal row, highlight_row
            key = self._format_track(t)
            prefix = f"[{_name_for(ci_idx)}] " if multi else ""
            marker = "\u25b6 " if is_current else "  "
            self._preview_list.addItem(f"{marker}{row + 1}. {prefix}{key}")
            self._preview_track_keys.append(key)
            self._preview_track_objects.append(t)
            if is_current:
                highlight_row = row
                item = self._preview_list.item(row)
                if item:
                    item.setBackground(QColor(AppStyle.PROGRESS_CHUNK))
            row += 1

        if master.stacked:
            for ci in range(len(master.playback_configs)):
                if not master._active_mask[ci]:
                    continue
                for _ci, t, is_cur in remaining_tracks[ci]:
                    if upcoming_limit <= 0:
                        break
                    _add_queue_item(_ci, t, is_cur)
                    upcoming_limit -= 1
        else:
            cursors = [0] * len(master.playback_configs)
            rr_cursor = master._config_cursor
            rr_counter = master._weight_counter
            weights = master.weights

            for _t in range(upcoming_limit):
                if not any(master._active_mask):
                    break
                attempts = 0
                while attempts < len(master.playback_configs):
                    if master._active_mask[rr_cursor] and cursors[rr_cursor] < len(remaining_tracks[rr_cursor]):
                        break
                    rr_cursor = (rr_cursor + 1) % len(master.playback_configs)
                    rr_counter = 0
                    attempts += 1
                else:
                    break

                ci_idx, t, is_cur = remaining_tracks[rr_cursor][cursors[rr_cursor]]
                cursors[rr_cursor] += 1
                _add_queue_item(ci_idx, t, is_cur)

                rr_counter += 1
                if rr_counter >= weights[rr_cursor]:
                    rr_cursor = (rr_cursor + 1) % len(master.playback_configs)
                    rr_counter = 0

        self._current_highlight_row = highlight_row
        if highlight_row >= 0:
            self._preview_list.scrollToItem(self._preview_list.item(highlight_row))

    # ------------------------------------------------------------------
    # Live track change notification
    # ------------------------------------------------------------------

    def on_track_change(self, audio_track):
        """Rebuild the live preview and highlight the current track."""
        active = PlaybackStateManager.get_active_config()
        if active and hasattr(active, 'played_tracks') and active.played_tracks:
            self._update_live_preview(active)
            return

        if not self._preview_track_keys:
            return
        title = getattr(audio_track, 'title', None) if not isinstance(audio_track, str) else audio_track
        artist = getattr(audio_track, 'artist', None) if not isinstance(audio_track, str) else None
        if not title:
            return
        key = f"{title} - {artist}" if artist else title

        if self._current_highlight_row >= 0:
            item = self._preview_list.item(self._current_highlight_row)
            if item:
                item.setBackground(QColor(0, 0, 0, 0))

        for i, tk in enumerate(self._preview_track_keys):
            if tk == key:
                item = self._preview_list.item(i)
                if item:
                    item.setBackground(QColor(AppStyle.PROGRESS_CHUNK))
                    self._preview_list.scrollToItem(item)
                    self._current_highlight_row = i
                return

    # ------------------------------------------------------------------
    # Preview interaction
    # ------------------------------------------------------------------

    def _is_skippable_row(self, row: int) -> bool:
        """True when *row* is a valid skip target (queue rows only, not the current track)."""
        return (
            self._current_highlight_row >= 0
            and row != self._current_highlight_row
            and row >= self._queue_start_row
            and row < len(self._preview_track_objects)
            and self._preview_track_objects[row] is not None
        )

    def _skip_to_row(self, row: int) -> None:
        """Seek playback so the track at *row* becomes the next to play."""
        if not self._is_skippable_row(row):
            return
        track = self._preview_track_objects[row]
        filepath = getattr(track, "filepath", None) or getattr(
            track, "get_parent_filepath", lambda: None
        )()
        if not filepath:
            return
        try:
            self.app_actions.skip_to_track(filepath)
        except (AttributeError, TypeError) as e:
            logger.error(_("skip_to_track failed: {0}").format(e))

    def _on_preview_double_click(self, item):
        """Double-click on a track (other than the current one) skips to it."""
        self._skip_to_row(self._preview_list.row(item))

    def _on_preview_context_menu(self, pos):
        """Right-click context menu with Track Details and Skip To."""
        item = self._preview_list.itemAt(pos)
        if item is None:
            return
        row = self._preview_list.row(item)
        if row < 0 or row >= len(self._preview_track_objects):
            return
        track = self._preview_track_objects[row]

        menu = QMenu(self)

        if track is not None:
            details_action = menu.addAction(_("Track Details"))
            details_action.triggered.connect(
                lambda: self.app_actions.open_track_details(track)
            )

        if self._is_skippable_row(row):
            offset = row - self._current_highlight_row
            sign = "+" if offset > 0 else ""
            skip_action = menu.addAction(
                _("Skip To") + f"  ({sign}{offset})"
            )
            skip_action.triggered.connect(lambda: self._skip_to_row(row))

        if not menu.isEmpty():
            menu.exec(self._preview_list.mapToGlobal(pos))

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def closeEvent(self, event):
        if MasterPlaylistWindow.top_level is self:
            MasterPlaylistWindow.top_level = None
        event.accept()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(event)


class PlaylistModifyWindow(SmartWindow):
    """Window for creating or editing a PlaylistDescriptor.

    Supports three source modes:
    - Search Query: enter search fields (re-resolved at play time).
    - Directory: pick from configured library directories.
    - Explicit Tracks: add individual tracks via search, reorder manually.

    Pass *editing* (a ``PlaylistDescriptor`` instance) to open in edit mode,
    pre-populating all fields from the existing playlist.
    """

    def __init__(self, parent, app_actions, library_data=None, on_save=None,
                 dimensions="600x560", editing=None):
        self._editing = editing
        title = _("Edit Playlist") if editing else _("New Playlist")
        super().__init__(
            persistent_parent=parent,
            position_parent=parent,
            title=title,
            geometry=dimensions,
            offset_x=50,
            offset_y=50,
        )
        self.app_actions = app_actions
        self.library_data = library_data
        self._on_save = on_save

        self._track_filepaths = list(editing.track_filepaths) if editing and editing.track_filepaths else []
        self._search_entries = {}
        self._dir_combo = None
        self._dir_map = {}

        self.setStyleSheet(AppStyle.get_stylesheet())
        self._build_ui()
        if editing:
            self._populate_from(editing)
        self.show()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 10)

        form = QGridLayout()
        row = 0

        # Name
        form.addWidget(QLabel(_("Playlist Name"), self), row, 0)
        self._name_edit = QLineEdit(self)
        self._name_edit.setMinimumWidth(280)
        form.addWidget(self._name_edit, row, 1)
        row += 1

        # Source mode
        form.addWidget(QLabel(_("Source Mode"), self), row, 0)
        row += 1
        mode_frame = QWidget(self)
        mode_layout = QHBoxLayout(mode_frame)
        mode_layout.setContentsMargins(0, 0, 0, 0)
        self._mode_group = QButtonGroup(self)
        self._rb_search = QRadioButton(_("Search Query"), self)
        self._rb_directory = QRadioButton(_("Directory"), self)
        self._rb_tracks = QRadioButton(_("Explicit Tracks"), self)
        self._rb_search.setChecked(True)
        self._mode_group.addButton(self._rb_search, 0)
        self._mode_group.addButton(self._rb_directory, 1)
        self._mode_group.addButton(self._rb_tracks, 2)
        mode_layout.addWidget(self._rb_search)
        mode_layout.addWidget(self._rb_directory)
        mode_layout.addWidget(self._rb_tracks)
        mode_layout.addStretch()
        form.addWidget(mode_frame, row, 0, 1, 2)
        row += 1

        # Source-specific frame (swapped based on mode)
        self._source_frame = QFrame(self)
        self._source_layout = QVBoxLayout(self._source_frame)
        self._source_layout.setContentsMargins(0, 0, 0, 0)
        form.addWidget(self._source_frame, row, 0, 1, 2)
        form.setRowStretch(row, 1)
        row += 1

        # Sort type
        form.addWidget(QLabel(_("Sort Type"), self), row, 0)
        self._sort_combo = QComboBox(self)
        self._sort_combo.addItems(PlaylistSortType.get_translated_names())
        self._sort_combo.setCurrentText(PlaylistSortType.SEQUENCE.get_translation())
        form.addWidget(self._sort_combo, row, 1)
        row += 1

        # Loop
        self._loop_check = QCheckBox(_("Loop"), self)
        form.addWidget(self._loop_check, row, 0)
        row += 1

        # Sort config
        self._sort_config: SortConfig = SortConfig()
        sc_row = QHBoxLayout()
        sort_opts_btn = QPushButton(_("Sort Options..."), self)
        sort_opts_btn.clicked.connect(self._open_sort_config)
        sc_row.addWidget(sort_opts_btn)
        self._sort_cfg_summary = QLabel(_("(defaults)"), self)
        sc_row.addWidget(self._sort_cfg_summary)
        sc_row.addStretch()
        form.addLayout(sc_row, row, 0, 1, 2)
        row += 1

        # Description
        form.addWidget(QLabel(_("Description (optional)"), self), row, 0)
        self._desc_edit = QLineEdit(self)
        form.addWidget(self._desc_edit, row, 1)
        row += 1

        # Save button
        save_btn = QPushButton(_("Save"), self)
        save_btn.clicked.connect(self._save)
        form.addWidget(save_btn, row, 0)
        row += 1

        outer.addLayout(form)

        self._mode_group.idClicked.connect(self._on_mode_change)
        self._on_mode_change(0)

    def _populate_from(self, pd: 'PlaylistDescriptor'):
        """Pre-populate all fields from an existing PlaylistDescriptor for editing."""
        self._name_edit.setText(pd.name)
        self._sort_combo.setCurrentText(pd.sort_type.get_translation())
        self._loop_check.setChecked(pd.loop)
        self._sort_config = SortConfig(
            skip_memory_shuffle=pd.sort_config.skip_memory_shuffle,
            skip_random_start=pd.sort_config.skip_random_start,
            check_count_override=pd.sort_config.check_count_override,
        )
        self._sort_cfg_summary.setText(
            _("(custom)") if not self._sort_config.is_default() else _("(defaults)")
        )
        self._desc_edit.setText(pd.description or "")

        if pd.is_search_based():
            self._rb_search.setChecked(True)
            self._on_mode_change(0)
            for field, entry in self._search_entries.items():
                val = pd.search_query.get(field, "")
                entry.setText(val if val else "")
        elif pd.is_directory_based():
            self._rb_directory.setChecked(True)
            self._on_mode_change(1)
            if self._dir_combo and pd.source_directories:
                for label, path in self._dir_map.items():
                    if path == pd.source_directories[0]:
                        self._dir_combo.setCurrentText(label)
                        break
        elif pd.is_track_based():
            self._rb_tracks.setChecked(True)
            self._on_mode_change(2)
            self._refresh_tracks_list()

    # ------------------------------------------------------------------
    # Source-mode panels
    # ------------------------------------------------------------------

    def _clear_source_frame(self):
        while self._source_layout.count():
            item = self._source_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.setParent(None)
                widget.deleteLater()
            elif item.layout():
                # Recursively clear sub-layouts
                sub = item.layout()
                while sub.count():
                    sub_item = sub.takeAt(0)
                    sub_w = sub_item.widget()
                    if sub_w:
                        sub_w.setParent(None)
                        sub_w.deleteLater()

    def _on_mode_change(self, mode_id):
        self._clear_source_frame()
        if mode_id == 0:
            self._build_search_panel()
        elif mode_id == 1:
            self._build_directory_panel()
        elif mode_id == 2:
            self._build_tracks_panel()

    def _build_directory_panel(self):
        container = QWidget(self)
        layout = QGridLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(QLabel(_("Directory"), self), 0, 0)
        self._dir_combo = QComboBox(self)
        all_dirs = config.get_subdirectories()
        self._dir_map = {v: k for k, v in all_dirs.items()}
        options = list(all_dirs.values()) if all_dirs else [_("(no directories)")]
        self._dir_combo.addItems(options)
        layout.addWidget(self._dir_combo, 1, 0)
        self._source_layout.addWidget(container)
        self._source_layout.addStretch()

    def _build_search_panel(self):
        container = QWidget(self)
        layout = QGridLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        row = 0

        # Stored searches dropdown
        layout.addWidget(QLabel(_("Load Stored Search"), self), row, 0)
        self._stored_search_combo = QComboBox(self)
        self._stored_search_combo.addItem("")
        self._stored_searches = self._get_stored_searches()
        for label, _search in self._stored_searches:
            self._stored_search_combo.addItem(label)
        self._stored_search_combo.currentIndexChanged.connect(
            self._on_stored_search_selected
        )
        layout.addWidget(self._stored_search_combo, row, 1)
        row += 1

        self._search_entries = {}
        fields = ["all", "title", "album", "artist", "composer",
                  "genre", "instrument", "form"]
        for field in fields:
            layout.addWidget(QLabel(_(field.capitalize()), self), row, 0)
            entry = QLineEdit(self)
            entry.setMinimumWidth(200)
            layout.addWidget(entry, row, 1)
            self._search_entries[field] = entry
            row += 1
        self._source_layout.addWidget(container)
        self._source_layout.addStretch()

    def _get_stored_searches(self) -> list[tuple[str, LibraryDataSearch]]:
        """Return list of (display_label, LibraryDataSearch) from recent searches."""
        from muse.ui.search_window import SearchWindow
        results = []
        for search in SearchWindow.recent_searches:
            label = str(search)
            count = search.get_readable_stored_results_count()
            if count:
                label = f"{label}  ({count})"
            results.append((label, search))
        return results

    def _on_stored_search_selected(self, index):
        """Populate search fields and sort type from a selected stored search."""
        if index <= 0:
            return
        _label, search = self._stored_searches[index - 1]
        assert isinstance(search, LibraryDataSearch)
        for field, entry in self._search_entries.items():
            val = getattr(search, field, "")
            entry.setText(val if val else "")
        self._sort_combo.setCurrentText(
            search.get_inferred_sort_type().get_translation()
        )

    def _build_tracks_panel(self):
        self._tracks_list = QListWidget(self)
        self._tracks_list.setMinimumHeight(120)
        self._refresh_tracks_list()
        self._source_layout.addWidget(self._tracks_list, 1)

        btns = QHBoxLayout()
        add_btn = QPushButton(_("Add Track via Search"), self)
        add_btn.clicked.connect(self._add_track)
        btns.addWidget(add_btn)
        rem_btn = QPushButton(_("Remove"), self)
        rem_btn.clicked.connect(self._remove_track)
        btns.addWidget(rem_btn)
        up_btn = QPushButton(_("Up"), self)
        up_btn.clicked.connect(self._track_up)
        btns.addWidget(up_btn)
        down_btn = QPushButton(_("Down"), self)
        down_btn.clicked.connect(self._track_down)
        btns.addWidget(down_btn)
        btns.addStretch()
        self._source_layout.addLayout(btns)

    def _refresh_tracks_list(self):
        if not hasattr(self, "_tracks_list"):
            return
        self._tracks_list.clear()
        for fp in self._track_filepaths:
            self._tracks_list.addItem(os.path.basename(fp))

    def _add_track(self):
        if self.library_data is None:
            QMessageBox.critical(self, _("Error"), _("Library data not available"))
            return
        from muse.ui.search_window import SearchWindow
        from muse.library_data.library_data import LibraryDataSearch
        search = LibraryDataSearch()
        track = SearchWindow.find_track(self.library_data, search, save_to_recent=False)
        if track and hasattr(track, "filepath"):
            self._track_filepaths.append(track.filepath)
            self._refresh_tracks_list()

    def _remove_track(self):
        row = self._tracks_list.currentRow()
        if row < 0:
            return
        del self._track_filepaths[row]
        self._refresh_tracks_list()

    def _track_up(self):
        row = self._tracks_list.currentRow()
        if row <= 0:
            return
        self._track_filepaths[row], self._track_filepaths[row - 1] = \
            self._track_filepaths[row - 1], self._track_filepaths[row]
        self._refresh_tracks_list()
        self._tracks_list.setCurrentRow(row - 1)

    def _track_down(self):
        row = self._tracks_list.currentRow()
        if row < 0 or row >= len(self._track_filepaths) - 1:
            return
        self._track_filepaths[row], self._track_filepaths[row + 1] = \
            self._track_filepaths[row + 1], self._track_filepaths[row]
        self._refresh_tracks_list()
        self._tracks_list.setCurrentRow(row + 1)

    # ------------------------------------------------------------------
    # Save
    # ------------------------------------------------------------------

    def _save(self):
        name = self._name_edit.text().strip()
        if not name:
            QMessageBox.critical(self, _("Error"), _("Please enter a playlist name."))
            return

        editing_same_name = self._editing and self._editing.name == name
        if not editing_same_name and PlaylistDescriptorStore.exists(name, cache=app_info_cache):
            reply = QMessageBox.question(
                self, _("Overwrite"),
                _("A playlist named \"{0}\" already exists. Overwrite?").format(name),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        mode_id = self._mode_group.checkedId()
        search_query = None
        source_directories = None
        track_filepaths = None

        if mode_id == 0:  # search
            query = {}
            for field, entry in self._search_entries.items():
                val = entry.text().strip()
                if val:
                    query[field] = val
            if not query:
                QMessageBox.critical(
                    self, _("Error"),
                    _("Please fill in at least one search field.")
                )
                return
            search_query = query
        elif mode_id == 1:  # directory
            if self._dir_combo is None:
                return
            label = self._dir_combo.currentText()
            full_path = self._dir_map.get(label)
            if not full_path:
                QMessageBox.critical(self, _("Error"), _("Please select a directory."))
                return
            source_directories = [full_path]
        elif mode_id == 2:  # explicit tracks
            if not self._track_filepaths:
                QMessageBox.critical(
                    self, _("Error"),
                    _("Please add at least one track.")
                )
                return
            track_filepaths = list(self._track_filepaths)

        sort_type_str = self._sort_combo.currentText()
        sort_type = PlaylistSortType.get(sort_type_str)

        created_at = self._editing.created_at if self._editing else datetime.now().isoformat()

        if self._editing and self._editing.name != name:
            PlaylistDescriptorStore.delete(self._editing.name, cache=app_info_cache)

        pd = PlaylistDescriptor(
            name=name,
            search_query=search_query,
            source_directories=source_directories,
            track_filepaths=track_filepaths,
            sort_type=sort_type,
            loop=self._loop_check.isChecked(),
            sort_config=self._sort_config,
            created_at=created_at,
            description=self._desc_edit.text().strip() or None,
        )
        PlaylistDescriptorStore.save(pd, cache=app_info_cache)
        logger.info(_("Saved playlist descriptor: {0}").format(pd))

        if self._on_save:
            self._on_save()

        toast_msg = _("Playlist updated successfully") if self._editing else _("Playlist created successfully")
        self.app_actions.toast(toast_msg)
        self.close()

    # ------------------------------------------------------------------
    # Sort config
    # ------------------------------------------------------------------

    def _open_sort_config(self):
        dlg = SortConfigWindow(self, sort_config=self._sort_config)
        if dlg.exec() == SortConfigWindow.DialogCode.Accepted:
            result = dlg.get_result()
            if result is not None:
                self._sort_config = result
                self._sort_cfg_summary.setText(
                    _("(custom)") if not result.is_default() else _("(defaults)")
                )

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def closeEvent(self, event):
        event.accept()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(event)

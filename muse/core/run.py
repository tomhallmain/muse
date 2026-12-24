from copy import deepcopy
import time
import traceback
from typing import TYPE_CHECKING, Optional, Any

from muse.utils.globals import PlaybackMasterStrategy

from muse.library_data.library_data import LibraryData
from muse.core.muse import Muse
from muse.core.playback import Playback
from muse.core.playback_config import PlaybackConfig
from muse.core.playback_config_master import PlaybackConfigMaster
from muse.core.playback_state import PlaybackStateManager
from muse.core.run_config import RunConfig
from muse.core.run_context import RunContext, UserAction
from muse.core.schedules_manager import ScheduledShutdownException
from muse.utils.config import config
from lib.ffmpeg_handler import FFmpegHandler
from lib.logging_setup import get_logger
from lib.temp_dir import TempDir
from lib.translations import I18N
from lib.utils import Utils

if TYPE_CHECKING:
    from muse.ui.app_actions import AppActions

_ = I18N._
logger = get_logger(__name__)


class Run:
    def __init__(self, args: RunConfig, app_actions: Optional['AppActions'] = None) -> None:
        self.id: str = str(time.time())
        self.is_started: bool = False
        self.is_complete: bool = False
        self.args: RunConfig = args
        self.last_config: Optional[PlaybackConfigMaster] = None
        self.app_actions: Optional['AppActions'] = app_actions
        self.library_data: Optional[LibraryData] = None if args.placeholder else LibraryData(app_actions)
        self._run_context: RunContext = RunContext()
        self.muse: Muse = Muse(self.args, self.library_data, self._run_context, ui_callbacks=app_actions)
        self._playback: Optional[Playback] = None

    def is_infinite(self) -> bool:
        return self.args.total == -1

    def is_placeholder(self) -> bool:
        return self.args.placeholder

    def has_previous_track(self) -> bool:
        """Return True if a previous track exists in this run (i.e. at least two tracks have played)."""
        return self.is_started and self._playback is not None and bool(self._playback.previous_track)

    def get_previous_track(self):
        """Return the MediaTrack that played before the current one, or None."""
        if not self.has_previous_track():
            return None
        return self._playback.previous_track

    def next(self) -> None:
        """Skip to the next track."""
        self._run_context.update_action(UserAction.SKIP_TRACK)
        self.get_playback().stop()

    def skip_to_track(self, filepath: str) -> None:
        """Seek to a specific track by filepath.

        The playback config is repositioned so the target track becomes
        the next to play, then the current track is stopped.  Works for
        both forward and backward seeking.
        """
        self._run_context.seek_target_filepath = filepath
        self._run_context.update_action(UserAction.SKIP_TRACK)
        self.get_playback().stop()

    def next_grouping(self) -> None:
        """Skip to the next grouping."""
        self._run_context.update_action(UserAction.SKIP_GROUPING)
        self.get_playback().stop()

    def seek_in_track(self, time_ms: int) -> None:
        """Seek to a position within the currently playing track."""
        self.get_playback().seek_to_time(time_ms)

    def pause(self) -> None:
        """Pause playback."""
        self._run_context.update_action(UserAction.PAUSE)
        self.get_playback().pause()
    
    def get_playback(self) -> Playback:
        if self._playback is None:
            raise RuntimeError("Playback not initialized")
        return self._playback

    def get_library_data(self) -> LibraryData:
        if self.library_data is None:
            self.library_data = LibraryData(self.app_actions)
        return self.library_data

    def switch_extension(self) -> None:
        if self.args.extend:
            self.get_library_data().reset_extension()

    def run(self, playback_config: PlaybackConfigMaster) -> None:
        # Handle extension thread based on extension setting
        if config.enable_library_extender:
            if self.args.extend:
                self.muse.start_extensions_thread(initial_sleep=True, rescan=self.args.rescan)
            else:
                # Close and don't restart extension thread if it's running and extension is disabled
                self.get_library_data().reset_extension(restart_thread=False)
        
        logger.info(playback_config)
        if self.last_config and playback_config == self.last_config:
            logger.info(_("\n\nConfig matches last config. Please modify it or quit."))
            return

        try:
            self.is_started = True
            # Set the current config in the state manager
            PlaybackStateManager.set_active_config(playback_config)
            try:
                self.get_playback().run()
            finally:
                self.get_playback().release_sleep_hold()
                self.get_playback().release_speech_gate()
                # Ahead of the handlers below, as shutdown_callback can end the process.
                FFmpegHandler.cleanup_cache()
                TempDir.cleanup()
        except ScheduledShutdownException as e:
            if self.app_actions is not None:
                logger.warning(_("\n{0}\nSCHEDULED SHUTDOWN: {1}\n{2}\n").format('='*50, str(e), '='*50))
                print("Shutting down main thread! Good-bye.")
                self.app_actions.shutdown_callback()
        except Exception as e:
            self.get_library_data().reset_extension()
            raise e
        finally:
            # Clear the current config when done
            PlaybackStateManager.clear_active_config()

        self.last_config = deepcopy(self.get_playback()._playback_config)

    def do_workflow(self) -> None:
        master_config = None
        if self.args.playback_master_strategy == PlaybackMasterStrategy.PLAYLIST_CONFIG:
            master_config = PlaybackStateManager.get_master_config()
            if not master_config or not master_config.playback_configs:
                logger.warning(
                    _("PLAYLIST_CONFIG strategy selected but no master config set; using All Music")
                )
                master_config = None
        if master_config is not None:
            playback_config = master_config
        else:
            playback_config = PlaybackConfigMaster(
                playback_configs=[PlaybackConfig(
                    args=self.args,
                    data_callbacks=self.get_library_data().data_callbacks,
                )],
                override_sort_config=PlaybackStateManager.get_override_sort_config(),
            )

        self._playback = Playback(playback_config, self.app_actions, self)
        self.last_config = None

        try:
            self.run(playback_config)
        except KeyboardInterrupt:
            pass

    def load_and_run(self) -> None:
        try:
            self.do_workflow()
        except Exception as e:
            logger.info(e)
            traceback.print_exc()
            if self.app_actions is not None:
                self.app_actions.toast(_("Playback stopped: {0}").format(e))

    def execute(self) -> None:
        self.is_complete = False
        self._run_context.reset()  # Reset context at start of execution
        self.load_and_run()
        self.is_complete = True

    def cancel(self) -> None:
        """Cancel all operations."""
        logger.info("Canceling...")
        self._run_context.update_action(UserAction.CANCEL)
        if self._playback is not None:
            self._playback.stop()

    def open_text(self) -> None:
        song_text_filepath = self.get_playback().get_track_text_file()
        Utils.open_file(song_text_filepath)

    def get_current_track(self) -> Optional[Any]:
        return self.get_playback().track

    def get_current_track_artwork(self) -> Optional[str]:
        return self.get_playback().get_current_track_artwork()

    def get_run_context(self) -> RunContext:
        """Get the current run context."""
        return self._run_context

    def reset_run_context(self) -> None:
        """Reset the run context to its default state."""
        self._run_context.reset()

    def is_cancelled(self) -> bool:
        """Check if the run has been cancelled.
        
        Returns:
            bool: True if a CANCEL action exists in the run context, False otherwise
        """
        return self._run_context.was_cancelled()

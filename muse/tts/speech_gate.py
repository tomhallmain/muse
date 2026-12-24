from dataclasses import dataclass
from datetime import datetime
import os
import shutil
import threading
import traceback
from typing import Callable, List, Optional

from lib.app_paths import RESOURCE_ROOT, tts_output_dir
from muse.utils.config import config
from lib.logging_setup import get_logger
from lib.translations import I18N

_ = I18N._

logger = get_logger(__name__)

# What happens to DJ speech the gate refuses (config: muse_dropped_speech_handling).
# A refusal means some code path tried to speak during a track, so the last two
# exist for investigating that: keep_copy saves the audio for inspection, defer
# also plays it at the end of the next break between tracks.
DROPPED_SPEECH_DROP = "drop"
DROPPED_SPEECH_KEEP_COPY = "keep_copy"
DROPPED_SPEECH_DEFER = "defer"
DROPPED_SPEECH_HANDLING_OPTIONS = (DROPPED_SPEECH_DROP, DROPPED_SPEECH_KEEP_COPY, DROPPED_SPEECH_DEFER)

DROPPED_SPEECH_DIRNAME = "dropped_speech"

_PROJECT_ROOT = RESOURCE_ROOT
# Frames from these are the speech machinery itself, not who asked to speak.
_MACHINERY_DIRS = (
    os.path.join(os.path.dirname(os.path.abspath(__file__)), ""),
    os.path.join(_PROJECT_ROOT, "lib", ""),
)
_CALL_SITE_FRAMES = 4
_TOAST_TEXT_CHARS = 80


def dropped_speech_handling() -> str:
    value = getattr(config, "muse_dropped_speech_handling", DROPPED_SPEECH_DROP)
    if value not in DROPPED_SPEECH_HANDLING_OPTIONS:
        logger.warning(_("Unknown muse_dropped_speech_handling '{0}', dropping speech.").format(value))
        return DROPPED_SPEECH_DROP
    return value


@dataclass(frozen=True)
class SpeechOrigin:
    """Who asked for a piece of speech, for reporting it if the gate refuses it."""
    text: str
    thread_name: str
    call_site: str

    @staticmethod
    def capture(text: str) -> "SpeechOrigin":
        return SpeechOrigin(text, threading.current_thread().name, SpeechOrigin._call_site())

    @staticmethod
    def _call_site() -> str:
        """The innermost project frames outside the speech machinery, outermost first."""
        frames = []
        for frame in traceback.extract_stack()[:-2]:
            path = os.path.abspath(frame.filename)
            if not path.startswith(_PROJECT_ROOT) or "site-packages" in path:
                continue
            if path.startswith(_MACHINERY_DIRS):
                continue
            relative = os.path.relpath(path, _PROJECT_ROOT)
            frames.append(f"{relative}:{frame.lineno} {frame.name}")
        return " > ".join(frames[-_CALL_SITE_FRAMES:]) or "?"


class SpeechGate:
    """Process-wide rule that DJ speech plays only while no music track is playing.

    Playback closes the gate before it starts a track and opens it once that
    track has stopped, pauses included. Gated speech asks to start through
    try_begin_speech at the moment its audio would play, so speech generated
    on any thread, however late it finishes, is refused while a track plays.
    Closing waits for speech already playing to end, so a track never starts
    over it. Refusals go to report_dropped.
    """

    _condition = threading.Condition()
    _track_playing = False
    _active_speech = 0
    _deferred: List[str] = []
    _drop_listeners: List[Callable[[SpeechOrigin], None]] = []

    @classmethod
    def close_for_track(cls) -> None:
        """Wait for any speech playing to end, then refuse speech until open_after_track."""
        with cls._condition:
            if cls._active_speech > 0:
                logger.warning(_("Waiting for DJ speech to finish before starting the track."))
            while cls._active_speech > 0:
                cls._condition.wait(timeout=0.5)
            cls._track_playing = True

    @classmethod
    def open_after_track(cls) -> None:
        with cls._condition:
            cls._track_playing = False

    @classmethod
    def is_track_playing(cls) -> bool:
        with cls._condition:
            return cls._track_playing

    @classmethod
    def try_begin_speech(cls) -> bool:
        """Claim the gate for one speech file. False while a track is playing.

        Every True must be followed by exactly one end_speech.
        """
        with cls._condition:
            if cls._track_playing:
                return False
            cls._active_speech += 1
            return True

    @classmethod
    def end_speech(cls) -> None:
        with cls._condition:
            cls._active_speech = max(0, cls._active_speech - 1)
            cls._condition.notify_all()

    # ── Reporting refused speech ─────────────────────────────────────────────

    @classmethod
    def add_drop_listener(cls, listener: Callable[[SpeechOrigin], None]) -> None:
        with cls._condition:
            if listener not in cls._drop_listeners:
                cls._drop_listeners.append(listener)

    @classmethod
    def remove_drop_listener(cls, listener: Callable[[SpeechOrigin], None]) -> None:
        with cls._condition:
            if listener in cls._drop_listeners:
                cls._drop_listeners.remove(listener)

    @classmethod
    def report_dropped(cls, origin: SpeechOrigin, filepath: Optional[str] = None) -> None:
        """Log refused speech with who asked for it, keep or defer its audio as
        configured, and tell the listeners. Never raises.

        *filepath* is None when the speech was refused before any audio existed.
        """
        try:
            logger.warning(
                _("A track is playing, so DJ speech was dropped. Thread: {0}. Called from: {1}. Text: {2}")
                .format(origin.thread_name, origin.call_site, origin.text))
            handling = dropped_speech_handling()
            if filepath is not None and handling in (DROPPED_SPEECH_KEEP_COPY, DROPPED_SPEECH_DEFER):
                # The original can be deleted once its speak() call returns.
                copy_path = cls._keep_copy(filepath)
                if copy_path is not None and handling == DROPPED_SPEECH_DEFER:
                    with cls._condition:
                        cls._deferred.append(copy_path)
            with cls._condition:
                listeners = list(cls._drop_listeners)
            for listener in listeners:
                try:
                    listener(origin)
                except Exception as e:
                    logger.warning(_("Could not report dropped DJ speech: {0}").format(e))
        except Exception as e:
            logger.warning(_("Could not report dropped DJ speech: {0}").format(e))

    @classmethod
    def take_deferred(cls) -> List[str]:
        """The copies of refused speech waiting to play, oldest first. Empties the list."""
        with cls._condition:
            deferred, cls._deferred = cls._deferred, []
        return deferred

    @staticmethod
    def dropped_speech_directory() -> str:
        return os.path.join(tts_output_dir(), DROPPED_SPEECH_DIRNAME)

    @staticmethod
    def _keep_copy(filepath: str) -> Optional[str]:
        try:
            directory = SpeechGate.dropped_speech_directory()
            os.makedirs(directory, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            copy_path = os.path.join(directory, f"{stamp}_{os.path.basename(filepath)}")
            shutil.copy2(filepath, copy_path)
            logger.info(_("Kept a copy of the dropped DJ speech: {0}").format(copy_path))
            return copy_path
        except Exception as e:
            logger.warning(_("Could not keep a copy of dropped DJ speech {0}: {1}").format(filepath, e))
            return None

    @staticmethod
    def toast_text(origin: SpeechOrigin) -> str:
        text = " ".join(origin.text.split())
        if len(text) > _TOAST_TEXT_CHARS:
            text = text[:_TOAST_TEXT_CHARS - 1] + "…"
        return _("DJ speech was dropped because a track is playing: {0}").format(text)

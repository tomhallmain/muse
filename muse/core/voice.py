import datetime
import traceback

from lib.app_paths import IS_BUILD
from muse.utils.config import config as app_config
from lib.logging_setup import get_logger
from lib.translations import I18N

_ = I18N._

logger = get_logger(__name__)

tts_runner_imported = False

try:
    logger.info("Importing tts_runner...")
    from muse.tts.tts_runner import TextToSpeechRunner, TTSConfig
    from muse.tts.speech_gate import DROPPED_SPEECH_DEFER, SpeechGate, SpeechOrigin, dropped_speech_handling
    from muse.tts.providers import TTSProviderType
    tts_runner_imported = True
except Exception as e:
    logger.error(e)
    logger.warning(_("Failed to import tts_runner."))


def _resolve_provider() -> "TTSProviderType":
    """Read the active TTS provider from config, defaulting to Coqui."""
    # A compiled build contains Coqui only.
    provider_str = "coqui" if IS_BUILD else (getattr(app_config, "tts_provider", "coqui") or "coqui")
    try:
        return TTSProviderType(provider_str.lower())
    except (ValueError, NameError):
        logger.warning(_("Unknown tts_provider '{0}', falling back to coqui.").format(provider_str))
        return TTSProviderType.COQUI


class Voice:
    # Coqui model name kept as a class constant for backward compatibility.
    MULTI_MODEL = "tts_models/multilingual/multi-dataset/xtts_v2"

    def __init__(
        self,
        voice_name: str = "Royston Min",
        language: str = "en",
        run_context=None,
        track_gated: bool = True,
    ) -> None:
        """*track_gated* False is for speech the user asked for directly, which may
        play over a track; DJ speech never does."""
        self._voice_name = voice_name
        self._language = language
        self.run_context = run_context
        self._track_gated = track_gated
        self._tts = None
        self.can_speak = False

        if tts_runner_imported:
            try:
                self._provider = _resolve_provider()
                tts_config = self._make_config(
                    delete_interim_files=False,
                    auto_play=False,
                )
                self._tts = TextToSpeechRunner(tts_config)
                self.can_speak = True
            except Exception as e:
                logger.error(_("Failed to initialise TTS runner: {0}").format(e))
                logger.warning(_("Voice synthesis disabled."))
        else:
            self._provider = None

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _make_config(self, overwrite: bool = False, **extra) -> "TTSConfig":
        """Build a TTSConfig for the active provider and this persona's voice."""
        coqui_model = None
        if self._provider == TTSProviderType.COQUI:
            coqui_tuple = getattr(app_config, "coqui_tts_model", None)
            model_name = coqui_tuple[0] if coqui_tuple else Voice.MULTI_MODEL
            lang = self._language or (coqui_tuple[2] if coqui_tuple else "en")
            coqui_model = (model_name, self._voice_name, lang)

        return TTSConfig(
            model=coqui_model,
            provider=self._provider,
            voice=self._voice_name,
            language=self._language,
            filepath="muse_voice",
            overwrite=overwrite,
            run_context=self.run_context,
            track_gated=self._track_gated,
            **extra,
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def say(self, text: str = "", topic: str = "", save_mp3: bool = False, locale=None,
            raise_errors: bool = False):
        """Synthesise *text* immediately and play it.

        Errors are logged; with *raise_errors* they are also re-raised so the caller can
        show them.
        """
        if not self.can_speak or self._tts is None:
            logger.warning(_("Cannot speak."))
            return
        if self._track_gated and SpeechGate.is_track_playing():
            SpeechGate.report_dropped(SpeechOrigin.capture(text))
            if dropped_speech_handling() == DROPPED_SPEECH_DEFER:
                # Queued for the next break between tracks, never played now.
                return self.prepare_to_say(text, topic=topic, save_mp3=save_mp3, locale=locale)
            return
        logger.info("Saying: %s", text)
        temp_tts = TextToSpeechRunner(self._make_config(overwrite=True))
        current_time_str = str(datetime.datetime.now().timestamp()).split(".")[0]
        temp_tts.set_output_path(topic + "_" + current_time_str + "_")
        try:
            return temp_tts.speak(text, save_mp3=save_mp3, locale=locale)
        except Exception as e:
            logger.error(e)
            traceback.print_exc()
            if raise_errors:
                raise

    def prepare_to_say(
        self,
        text: str = "",
        topic: str = "",
        save_mp3: bool = False,
        save_for_last: bool = False,
        locale=None,
    ):
        """Pre-generate speech for *text* without blocking playback."""
        if not self.can_speak or self._tts is None:
            logger.warning(_("Cannot speak."))
            return
        logger.info("Preparing to say: %s", text)
        if save_for_last:
            self._tts.await_pending_speech_jobs(run_jobs=False)
        current_time_str = str(datetime.datetime.now().timestamp()).split(".")[0]
        self._tts.set_output_path(topic + "_" + current_time_str + "_")
        try:
            return self._tts.speak(text, save_mp3=save_mp3, locale=locale)
        except Exception as e:
            logger.error(e)
            traceback.print_exc()

    def speak_file(
        self,
        filepath: str,
        topic: str = "",
        save_mp3: bool = False,
        split_on_each_line: bool = False,
        locale=None,
    ):
        """Synthesise the contents of *filepath* and play them. Errors are logged and re-raised."""
        if not self.can_speak or self._tts is None:
            logger.warning(_("Cannot speak."))
            return
        logger.info("Speaking file: %s", filepath)
        temp_tts = TextToSpeechRunner(self._make_config(overwrite=True))
        current_time_str = str(datetime.datetime.now().timestamp()).split(".")[0]
        temp_tts.set_output_path(topic + "_" + current_time_str + "_")
        try:
            return temp_tts.speak_file(
                filepath,
                save_mp3=save_mp3,
                split_on_each_line=split_on_each_line,
                locale=locale,
            )
        except Exception as e:
            logger.error(e)
            traceback.print_exc()
            raise

    def finish_speaking(self):
        """Block until all pending speech jobs complete."""
        if not self.can_speak or self._tts is None:
            logger.warning(_("Cannot speak."))
            return
        self._tts.await_pending_speech_jobs()

    def clear_queue(self):
        """Cancel all pending speech jobs so priority speech plays immediately."""
        if not self.can_speak or self._tts is None:
            return
        self._tts.speech_queue.cancel()

    def play_deferred_speech(self) -> None:
        """Play the speech kept by the "defer" handling of refused speech. Only
        between tracks: playback is gated like any other DJ speech."""
        if not self.can_speak or self._tts is None:
            return
        for filepath in SpeechGate.take_deferred():
            self._tts.add_speech_file_to_queue(filepath)
        if self._tts.speech_queue.has_pending():
            logger.info(_("Playing DJ speech that was deferred while a track played."))
            self._tts.await_pending_speech_jobs()

    def add_speech_file_to_queue(self, filepath: str):
        if not self.can_speak or self._tts is None:
            logger.warning(_("Cannot speak."))
            return
        self._tts.add_speech_file_to_queue(filepath)

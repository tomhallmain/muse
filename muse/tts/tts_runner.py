from dataclasses import dataclass, field, replace
from datetime import datetime
import os
import shutil
import subprocess
import sys
import threading
import time
from typing import Optional, Callable
import uuid

import music_tag

from muse.tts.output_cleanup import cleanup_default_output_directory, is_orphaned_output_wav
from muse.tts.providers import BaseTTSProvider, TTSProviderType, get_provider
from muse.tts.chunker import Chunker, ChunkingOptions
from muse.tts.speech_gate import SpeechGate, SpeechOrigin
from muse.utils.config import config
from lib.job_queue import JobQueue
from lib.app_paths import resource_path, tts_output_dir
from lib.logging_setup import get_logger
from lib.utils import Utils
from lib.vlc_plugin_cache import ensure_vlc_plugin_cache_if_stale
from lib.translations import I18N

_ = I18N._

ensure_vlc_plugin_cache_if_stale(config.auto_fix_vlc_plugin_cache)
import vlc

logger = get_logger(__name__)

@dataclass
class TTSConfig:
    """Configuration for TextToSpeechRunner and related classes."""
    model: object  # provider-specific: Coqui uses (model_name, speaker, language) tuple
    provider: TTSProviderType = TTSProviderType.COQUI
    voice: Optional[str] = None     # per-invocation voice override (speaker name, voice ID, or file path)
    language: str = "en"            # BCP-47 language code; used by Piper auto-download and passed to providers
    filepath: str = "test"
    overwrite: bool = False
    delete_interim_files: bool = True
    auto_play: bool = True
    run_context: Optional[object] = None
    # DJ speech: refused by SpeechGate while a music track is playing.
    track_gated: bool = False
    skip_cjk: bool = True
    skip_redundant: bool = True
    chunking: ChunkingOptions = field(default_factory=ChunkingOptions)
    text_profiles: list[str] = field(default_factory=list)  # names from config.text_cleaner_profiles
    extra_text_rules: list[dict] = field(default_factory=list)  # inline rules, same schema as ruleset entries


@dataclass
class ChunkPreview:
    """What a TTS invocation would send to the provider, without generating audio."""
    chunks: list[str]                     # exactly what would be sent to the provider
    dropped_lines: list[tuple[int, str]]  # (line_no, text) dropped by the bracket-line policy
    split_chunks: list[int]               # indexes of paragraph chunks that were split for length
    skipped_redundant: int                # chunks removed by skip_redundant

class TTSSpeakInvocation:
    _tracking = {}  # Maps invocation_id to TTSSpeakInvocation

    @classmethod
    def create(cls, speak_callback, config):
        """Create a new invocation with a unique ID."""
        return cls(str(uuid.uuid4()), speak_callback, config)

    def __init__(self, invocation_id: str, speak_callback: Callable, config: TTSConfig):
        self.invocation_id = invocation_id
        self.error_count = 0
        self.total_chunks = 0
        self.chunker = Chunker(
            skip_cjk=config.skip_cjk,
            skip_redundant=config.skip_redundant,
            options=config.chunking,
            extra_rules=Chunker.cleaner.resolve_rules(config.text_profiles, config.extra_text_rules),
        )
        self.speak_callback = speak_callback
        self.config = config  # Store config to access run_context
        self._tracking[invocation_id] = self

    def increment_error(self):
        self.error_count += 1

    def increment_chunks(self):
        self.total_chunks += 1

    def all_chunks_failed(self) -> bool:
        return self.error_count > 0 and self.error_count == self.total_chunks

    def _process_chunks(self, chunks):
        """
        Process chunks through the chunker and generate speech for each chunk.
        
        Args:
            chunks: Iterable of text chunks to process
            
        Returns:
            str: The full processed text
        """
        full_text = ""
        for chunk in chunks:
            # Check for skip before processing each chunk
            if self.config.run_context and self.config.run_context.should_skip():
                logger.info("Skipping remaining TTS chunks due to skip request")
                break
                
            logger.info("-------------------\n" + chunk)
            if full_text:
                full_text += "\n\n"
            full_text += chunk
            self.increment_chunks()
            self.speak_callback(chunk, self)
            
        if self.all_chunks_failed():
            raise Exception(f"All {self.total_chunks} chunks failed to generate speech")
            
        return full_text

    def process_text(self, text, locale=None):
        """
        Process text through the chunker and generate speech for each chunk.
        
        Args:
            text: The text to process
            locale: Optional locale for text processing
            
        Returns:
            str: The full processed text
        """
        if not text or not text.strip():
            raise Exception("Empty text provided to process")
            
        return self._process_chunks(
            self.chunker.get_str_chunks(text, locale=self._resolve_locale(locale))
        )

    def process_file(self, filepath, split_on_each_line=False, locale=None):
        """
        Process a file through the chunker and generate speech for each chunk.
        
        Args:
            filepath: Path to the file to process
            split_on_each_line: Whether to split on each line
            locale: Optional locale for text processing
            
        Returns:
            str: The full processed text
        """
        if not os.path.exists(filepath) or os.path.getsize(filepath) == 0:
            raise Exception("Empty or non-existent file provided to process")
            
        return self._process_chunks(
            self.chunker.get_chunks(filepath, split_on_each_line, locale=self._resolve_locale(locale))
        )

    def _resolve_locale(self, locale):
        # Text cleaning follows the language the text is spoken in, not the UI locale.
        return locale or self.config.language

    def cleanup(self):
        if self.invocation_id in self._tracking:
            del self._tracking[self.invocation_id]

class TextToSpeechRunner:
    QUEUES = [] # TODO multiple named queues
    VLC_MEDIA_PLAYER = vlc.MediaPlayer()
    # VLC's play() is asynchronous (opening -> buffering -> playing), so a chunk is only
    # finished once it has started and then ended. One that hasn't started within this
    # many seconds is stopped and skipped.
    PLAYBACK_START_TIMEOUT_SECONDS = 5.0
    output_directory = tts_output_dir()
    lib_sounds = resource_path("lib", "sounds")

    def __init__(self, config: TTSConfig):
        self.config = config
        self._provider: BaseTTSProvider = get_provider(config)
        if not self._provider.is_available():
            raise Exception(
                f"TTS provider '{config.provider}' is not available on this system. "
                "Check that the required package is installed and configured correctly."
            )
        # Each runner has its own speech queue, but VLC_MEDIA_PLAYER is shared by all
        # runners, and a skip request on the shared run context cancels every runner's
        # pending speech.
        self.speech_queue = JobQueue("Speech Queue")
        self._generation_condition = threading.Condition()
        self._active_generations = 0
        self.output_path = os.path.splitext(os.path.basename(config.filepath))[0]
        self.output_path_normalized = Utils.ascii_normalize(self.output_path)
        self.overwrite = config.overwrite
        self.counter = 0
        self.audio_paths = []
        self.used_audio_paths = []
        # Gated speech only: output path -> who asked for it, to report a refusal.
        self._speech_origins: dict[str, SpeechOrigin] = {}
        self.delete_interim_files = config.delete_interim_files if config.auto_play else False
        self.auto_play = config.auto_play
        self.run_context = config.run_context

    is_orphaned_output_wav = staticmethod(is_orphaned_output_wav)

    @staticmethod
    def _preview(config: TTSConfig, process) -> ChunkPreview:
        """Run *process(invocation)* with a collecting callback; no provider is created."""
        chunks = []
        # A pending skip request on the run context would cut the preview short.
        invocation = TTSSpeakInvocation.create(
            lambda chunk, _invocation: chunks.append(chunk), replace(config, run_context=None)
        )
        try:
            process(invocation)
        finally:
            invocation.cleanup()
        chunker = invocation.chunker
        return ChunkPreview(
            chunks=chunks,
            dropped_lines=list(chunker.dropped_lines),
            split_chunks=list(chunker.split_chunks),
            skipped_redundant=chunker.skipped_redundant,
        )

    @staticmethod
    def preview_file(config: TTSConfig, filepath, split_on_each_line=False, locale=None) -> ChunkPreview:
        """Return the chunks speak_file() would synthesise for *filepath*, without generating audio."""
        return TextToSpeechRunner._preview(
            config, lambda invocation: invocation.process_file(filepath, split_on_each_line, locale)
        )

    @staticmethod
    def preview_text(config: TTSConfig, text, locale=None) -> ChunkPreview:
        """Return the chunks speak() would synthesise for *text*, without generating audio."""
        return TextToSpeechRunner._preview(
            config, lambda invocation: invocation.process_text(text, locale)
        )

    @staticmethod
    def cleanup_orphaned_output_files(directory: Optional[str] = None) -> int:
        """Remove unnamed interim WAV files left in tts_output."""
        return cleanup_default_output_directory(directory)

    def clean(self):
        if len(self.used_audio_paths) > 0:
            def _clean(files_to_delete=[]):
                logger.info(f"Cleaning used TTS audio files")
                fail_count = 0
                while len(files_to_delete) > 0:
                    if fail_count > 6:
                        logger.error(_("Failed to delete audio files: {0}").format(len(files_to_delete)))
                        break
                    try:
                        os.remove(files_to_delete[0])
                        files_to_delete = files_to_delete[1:]
                    except Exception as e:
                        logger.error(e)
                        fail_count += 1
                        time.sleep(0.5)

            Utils.start_thread(_clean, use_asyncio=False, args=[self.used_audio_paths[:]])
            self.used_audio_paths = []

    def set_output_path(self, filepath):
        self.output_path = os.path.splitext(os.path.basename(filepath))[0]
        self.output_path_normalized = Utils.ascii_normalize(self.output_path)

    def generate_output_path(self):
        output_path = os.path.join(TextToSpeechRunner.output_directory, self.output_path_normalized + str(self.counter) + ".wav")
        if self.overwrite:
            while os.path.exists(output_path):
                self.counter += 1
                output_path = os.path.join(TextToSpeechRunner.output_directory, self.output_path_normalized + str(self.counter) + ".wav")
        else:
            self.counter += 1
        return output_path

    def generate_speech_file(self, text, output_path):
        if os.path.exists(output_path) and not self.overwrite:
            logger.info("Using existing generation file: " + output_path)
            return
        logger.info(f"Generating speech file [{self.config.provider.value}]: {output_path}")
        self._provider.generate_speech_file(text, output_path)

    def play_async(self, filepath):
        handed_off = False
        self.speech_queue.job_running = True
        try:
            if self.run_context and self.run_context.should_skip():
                return
            origin = self._speech_origins.pop(filepath, None)
            if self.config.track_gated and not SpeechGate.try_begin_speech():
                # Whatever queued this, speaking now would be over a track.
                SpeechGate.report_dropped(
                    origin or SpeechOrigin.capture(os.path.basename(filepath)), filepath)
                return
            try:
                player = TextToSpeechRunner._play(filepath)
                finished = self._wait_for_playback(player, filepath)
            finally:
                if self.config.track_gated:
                    SpeechGate.end_speech()
            if not finished:
                return
            next_job_output_path = self.speech_queue.take()
            if next_job_output_path is not None and os.path.exists(next_job_output_path):
                time.sleep(2)
                Utils.start_thread(self.play_async, use_asyncio=False, args=[next_job_output_path])
                handed_off = True
        finally:
            # Once handed off, the next play_async() owns the flag. Otherwise playback has
            # ended, been skipped or been stopped, and waiters (speak(), maybe_dj()) go on.
            if not handed_off:
                self.speech_queue.job_running = False

    def _wait_for_playback(self, player, filepath):
        """Wait until *player* has played to the end. False if skipped or stopped first."""
        deadline = time.time() + TextToSpeechRunner.PLAYBACK_START_TIMEOUT_SECONDS
        started = False
        while True:
            if TextToSpeechRunner.VLC_MEDIA_PLAYER is None:
                return False  # stop_pending_jobs() ended playback
            if self.run_context and self.run_context.should_skip():
                player.stop()
                return False
            if player.is_playing():
                started = True
            elif player.get_state() in (vlc.State.Ended, vlc.State.Stopped, vlc.State.Error):
                return True
            elif not started and time.time() > deadline:
                # Stopped so it can't start late and play over what comes next.
                player.stop()
                logger.warning(_("Speech audio did not start within {0} seconds, skipping it: {1}").format(
                    TextToSpeechRunner.PLAYBACK_START_TIMEOUT_SECONDS, filepath))
                return True
            time.sleep(.1)

    def await_pending_speech_jobs(self, run_jobs=True):
        if self.run_context and self.run_context.should_skip():
            return
        if run_jobs:
            while self.speech_queue.has_pending():
                next_job_output_path = self.speech_queue.take()
                if next_job_output_path is not None:
                    if os.path.exists(next_job_output_path):
                        self.play_async(next_job_output_path)
                    else:
                        logger.error(_("Cannot find speech output path: {0}").format(next_job_output_path))
                    while self.speech_queue.job_running:
                        time.sleep(.5)
            self.clean()
        else:
            # Wait for any in-progress speak() call to finish generating all its
            # chunks before checking the queue.  Without this, save_for_last=True
            # callers (e.g. extension announcements) could see an empty queue,
            # proceed immediately, and land before the chunks that are about to
            # be added by a concurrently running speak().
            with self._generation_condition:
                while self._active_generations > 0:
                    self._generation_condition.wait()
            while self.speech_queue.has_pending():
                time.sleep(.5)
            while self.speech_queue.job_running:
                time.sleep(.5)

    def stop_pending_jobs(self):
        player = TextToSpeechRunner.VLC_MEDIA_PLAYER
        if player is not None:
            # Also while still opening, or it would start playing after the stop.
            player.stop()
            TextToSpeechRunner.VLC_MEDIA_PLAYER = None

    def stop(self):
        self.stop_pending_jobs()

    @staticmethod
    def _play(filepath):
        player = vlc.MediaPlayer(filepath)
        TextToSpeechRunner.VLC_MEDIA_PLAYER = player
        player.play()
        return player

    def _speak(self, text, invocation: TTSSpeakInvocation):
        output_path = self.generate_output_path()
        try:
            self.generate_speech_file(text, output_path)
            self.audio_paths.append(output_path)
            if self.config.track_gated:
                # Captured here, on the thread that asked for the speech; playback
                # runs on a thread of its own.
                self._speech_origins[output_path] = SpeechOrigin.capture(text)
            self.add_speech_file_to_queue(output_path)
        except Exception as e:
            invocation.increment_error()
            logger.error(_("TTS generation error: {0}").format(str(e)))
            # Clean up the output file if it was created
            if os.path.exists(output_path):
                try:
                    os.remove(output_path)
                except OSError:
                    pass

    def _existing_final_mp3(self):
        """Path of this output's final "<name> - TTS.mp3" if it exists and may be reused, else None."""
        if self.overwrite:
            return None
        output_path, _output_path_no_unicode = self.get_output_path_no_unicode()
        final_path = output_path[:-4] + " - TTS.mp3"
        if os.path.exists(final_path):
            logger.info("Using existing generation file: " + final_path)
            return final_path
        return None

    def speak(self, text, save_mp3=False, locale=None):
        if self.run_context and self.run_context.should_skip():
            # Clear the speech queue when skipping
            return self.speech_queue.cancel()
        existing = self._existing_final_mp3()
        if existing:
            return existing

        with self._generation_condition:
            self._active_generations += 1

        invocation = TTSSpeakInvocation.create(self._speak, self.config)

        try:
            full_text = invocation.process_text(text, locale)

            while self.speech_queue.job_running:
                if self.run_context and self.run_context.should_skip():
                    # Clear the speech queue when skipping
                    return self.speech_queue.cancel()
                time.sleep(0.5)
            return self.combine_audio_files(save_mp3, text_content=full_text)
        finally:
            invocation.cleanup()
            with self._generation_condition:
                self._active_generations -= 1
                self._generation_condition.notify_all()

    def speak_file(self, filepath, save_mp3=True, split_on_each_line=False, locale=None):
        if self.run_context and self.run_context.should_skip():
            return self.speech_queue.cancel()
        existing = self._existing_final_mp3()
        if existing:
            return existing
        # A file can take a long time to generate, so fail before generating if the result
        # can't be written. speak() skips this check: DJ speech plays chunk by chunk, so it
        # still works without sox.
        TextToSpeechRunner._check_audio_tools(save_mp3)

        with self._generation_condition:
            self._active_generations += 1

        invocation = TTSSpeakInvocation.create(self._speak, self.config)

        try:
            full_text = invocation.process_file(filepath, split_on_each_line, locale)

            while self.speech_queue.job_running:
                if self.run_context and self.run_context.should_skip():
                    return self.speech_queue.cancel()
                time.sleep(0.5)
            return self.combine_audio_files(save_mp3, text_content=full_text)
        finally:
            invocation.cleanup()
            with self._generation_condition:
                self._active_generations -= 1
                self._generation_condition.notify_all()

    def convert_to_mp3(self, file_path, text_content=None):
        if not os.path.exists(file_path):
            raise Exception(_("File not found: {0}").format(file_path))
        output_path = os.path.abspath(os.path.join(os.path.dirname(file_path), os.path.splitext(os.path.basename(file_path))[0] + '.mp3'))
        if file_path.endswith(".mp3"):
            raise Exception(_("File already exists as mp3: {0}").format(file_path))
        # The intermediate <name>.mp3 is overwritten (-y); the final "- TTS.mp3" is protected in combine_audio_files.
        args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", os.path.abspath(file_path), output_path]
        # logger.info(args)
        TextToSpeechRunner._run_audio_tool(args)
        self.add_metadata(output_path, text_content)
        return output_path

    @staticmethod
    def _missing_tool_message(tool):
        if tool == "sox":
            return _("sox was not found. Install sox and make sure it is on the PATH; "
                     "it is needed to combine the speech chunks into one file.")
        return _("ffmpeg was not found. Install ffmpeg and make sure it is on the PATH; "
                 "it is needed to convert speech output to MP3.")

    @staticmethod
    def _check_audio_tools(save_mp3):
        """Raise before any generation if a program needed to write the output file is missing."""
        for tool in ("sox", "ffmpeg") if save_mp3 else ("sox",):
            if shutil.which(tool) is None:
                raise Exception(TextToSpeechRunner._missing_tool_message(tool))

    @staticmethod
    def _run_audio_tool(args):
        """Run sox or ffmpeg (args[0]); on failure raise an error that names the program."""
        tool = args[0]
        try:
            completed_process = subprocess.run(args, capture_output=True, text=True, errors="replace",
                                               creationflags=Utils.NO_CONSOLE_WINDOW)
        except FileNotFoundError as e:
            raise Exception(TextToSpeechRunner._missing_tool_message(tool)) from e
        except OSError as e:
            # The program exists but could not be started, e.g. blocked by Windows.
            raise Exception(_("Could not start {0}: {1}").format(tool, e)) from e
        if completed_process.returncode != 0:
            raise Exception(_("{0} exited with code {1}: {2}").format(
                tool, completed_process.returncode, completed_process.stderr.strip()))

    def add_metadata(self, output_path, text_content):
        try:
            f = music_tag.load_file(output_path)

            if text_content and text_content.strip():
                f['lyrics'] = text_content
                f['tracktitle'] = text_content.split('\n')[0][:50]
            else:
                f['tracktitle'] = "Unknown"

            meta = self._provider.metadata_info()
            f['artist']      = meta.get("artist", "Unknown Speaker")
            f['album']       = "Muse app output"
            f['albumartist'] = meta.get("albumartist", "TTS")
            f['genre']       = "Text-to-Speech"
            f['comment']     = meta.get("comment", "")
            f['year']        = datetime.now().year
            f.save()
            logger.info("Added metadata to %s", output_path)
        except Exception as e:
            logger.warning(_("Could not add metadata: {0}").format(e))

    def get_output_path_no_unicode(self):
        output_path = os.path.join(TextToSpeechRunner.output_directory, self.output_path + '.wav')
        output_path_no_unicode = Utils.ascii_normalize(output_path)
        return output_path, output_path_no_unicode

    def get_output_path_mp3(self, file_path):
        return os.path.abspath(os.path.join(os.path.dirname(file_path), os.path.splitext(os.path.basename(file_path))[0] + '.mp3'))

    @staticmethod
    def get_silence_file(seconds=2):
        if type(seconds) != int or seconds < 1 or seconds > 5:
            raise Exception("Invalid number of seconds for silence: " + str(seconds))
        return os.path.join(TextToSpeechRunner.lib_sounds, "silence_" + str(seconds) + "_sec.wav")

    def combine_audio_files(self, save_mp3=False, text_content=None):
        output_path, output_path_no_unicode = self.get_output_path_no_unicode()
        silence_file = TextToSpeechRunner.get_silence_file(seconds=2)
        args = ["sox"]
        for i in range(len(self.audio_paths)):
            f = self.audio_paths[i]
            args.append(f.replace("\\", "/"))
            logger.info(f"File {f} was found: {os.path.exists(f)}")
            if i < len(self.audio_paths) - 1:
                args.append(silence_file.replace("\\", "/"))
        args.append(output_path_no_unicode.replace("\\", "/"))
        # logger.info(args)
        try:
            TextToSpeechRunner._run_audio_tool(args)
            logger.info("Combined audio files: " + output_path)
            if save_mp3:
                mp3_path = self.convert_to_mp3(output_path_no_unicode, text_content=text_content)
            os.remove(output_path_no_unicode)
            if self.delete_interim_files:
                for f in self.audio_paths:
                    os.remove(f)
            else:
                self.used_audio_paths.extend(self.audio_paths)
            if save_mp3:
                return Utils.move_file(mp3_path, output_path[:-4] + " - TTS.mp3", overwrite_existing=self.overwrite)
            return output_path
        except Exception as e:
            raise Exception(_("Could not create the speech audio file: {0}").format(e)) from e
        finally:
            # A failed run must not leave its chunks to be prepended to the next speak().
            self.audio_paths = []

    def add_speech_file_to_queue(self, filepath):
        if self.config.track_gated and filepath not in self._speech_origins:
            self._speech_origins[filepath] = SpeechOrigin.capture(os.path.basename(filepath))
        if not self.auto_play or self.speech_queue.has_pending() or self.speech_queue.job_running:
            self.speech_queue.add(filepath)
        else:
            self.speech_queue.job_running = True
            Utils.start_thread(self.play_async, use_asyncio=False, args=[filepath])

def main(model, text):
    config = TTSConfig(model=model)
    runner = TextToSpeechRunner(config)
    if text.strip():
        try:
            runner.speak(text)
        except KeyboardInterrupt:
            sys.exit()
    while True:
        try:
            line = input()
            if line.strip():
                runner.speak(line)
        except (KeyboardInterrupt, EOFError):
            break

if __name__ == "__main__":
    from muse.tts.speakers import speakers
    speaker = list(filter(lambda x: x if x.startswith(sys.argv[2]) else None, speakers))[0] if len(sys.argv)>2 else "Royston Min"
    de_model = ("tts_models/de/thorsten/tacotron2-DDC", None, None)
    multi_model = ("tts_models/multilingual/multi-dataset/xtts_v2", speaker, "en")
    model = multi_model
    text = ""

    main(model, text)

    # for chunk in Chunker.get_str_chunks(""""""):
    #     logger.info(chunk)

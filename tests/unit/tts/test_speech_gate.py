import os
import sys
import threading
import time
import traceback
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

project_root = Path(__file__).parent.parent.parent.parent
sys.path.insert(0, str(project_root))

from lib.app_paths import resource_path
from muse.tts.providers import TTSProviderType
from muse.tts import speech_gate as speech_gate_module, tts_runner
from muse.tts.speech_gate import (
    DROPPED_SPEECH_DEFER,
    DROPPED_SPEECH_DROP,
    DROPPED_SPEECH_KEEP_COPY,
    SpeechGate,
    SpeechOrigin,
)
from muse.tts.tts_runner import TTSConfig, TextToSpeechRunner


def _reset_gate():
    SpeechGate.open_after_track()
    SpeechGate._active_speech = 0
    SpeechGate._deferred = []
    SpeechGate._drop_listeners = []


@pytest.fixture(autouse=True)
def open_gate():
    _reset_gate()
    yield
    _reset_gate()


def _handling(monkeypatch, value, tmp_path=None):
    monkeypatch.setattr(speech_gate_module.config, "muse_dropped_speech_handling", value, raising=False)
    if tmp_path is not None:
        monkeypatch.setattr(speech_gate_module, "tts_output_dir", lambda: str(tmp_path))


class TestSpeechGate:
    def test_speech_is_refused_while_a_track_plays(self):
        SpeechGate.close_for_track()
        assert SpeechGate.is_track_playing()
        assert not SpeechGate.try_begin_speech()

    def test_speech_is_allowed_between_tracks(self):
        SpeechGate.close_for_track()
        SpeechGate.open_after_track()
        assert SpeechGate.try_begin_speech()
        SpeechGate.end_speech()

    def test_closing_waits_for_speech_already_playing(self):
        assert SpeechGate.try_begin_speech()
        closed = threading.Event()

        def close():
            SpeechGate.close_for_track()
            closed.set()

        thread = threading.Thread(target=close, daemon=True)
        thread.start()
        time.sleep(0.2)
        assert not closed.is_set()
        SpeechGate.end_speech()
        thread.join(timeout=2)
        assert closed.is_set()
        assert SpeechGate.is_track_playing()


def _runner(monkeypatch, track_gated):
    provider = MagicMock()
    provider.is_available.return_value = True
    monkeypatch.setattr("muse.tts.tts_runner.get_provider", lambda config: provider)
    runner = TextToSpeechRunner(TTSConfig(
        model=None, provider=TTSProviderType.COQUI, auto_play=False, track_gated=track_gated))
    played = []
    monkeypatch.setattr(TextToSpeechRunner, "_play",
                        staticmethod(lambda filepath: played.append(filepath) or MagicMock()))
    monkeypatch.setattr(runner, "_wait_for_playback", lambda player, filepath: True)
    return runner, played


class TestPlayAsyncGating:
    def test_gated_speech_is_dropped_while_a_track_plays(self, monkeypatch):
        runner, played = _runner(monkeypatch, track_gated=True)
        reported = []
        SpeechGate.add_drop_listener(reported.append)
        SpeechGate.close_for_track()
        runner.play_async("speech.wav")
        assert played == []
        assert not runner.speech_queue.job_running
        assert len(reported) == 1

    def test_a_dropped_chunk_reports_the_text_and_thread_that_asked_for_it(self, monkeypatch):
        runner, played = _runner(monkeypatch, track_gated=True)
        reported = []
        SpeechGate.add_drop_listener(reported.append)
        runner._speech_origins["speech.wav"] = SpeechOrigin("Next up: a track", "Thread-7 (prepare)", "here")
        SpeechGate.close_for_track()
        runner.play_async("speech.wav")
        assert reported == [SpeechOrigin("Next up: a track", "Thread-7 (prepare)", "here")]
        assert "speech.wav" not in runner._speech_origins

    def test_gated_speech_plays_between_tracks_and_releases_the_gate(self, monkeypatch):
        runner, played = _runner(monkeypatch, track_gated=True)
        runner.play_async("speech.wav")
        assert played == ["speech.wav"]
        assert SpeechGate._active_speech == 0

    def test_ungated_speech_plays_over_a_track(self, monkeypatch):
        runner, played = _runner(monkeypatch, track_gated=False)
        SpeechGate.close_for_track()
        runner.play_async("speech.wav")
        assert played == ["speech.wav"]


class TestSpeechOrigin:
    def test_capture_names_the_current_thread_and_a_call_site(self):
        origin = SpeechOrigin.capture("hello")
        assert origin.text == "hello"
        assert origin.thread_name == threading.current_thread().name
        assert "test_speech_gate.py" in origin.call_site

    def test_the_call_site_skips_the_speech_machinery(self, monkeypatch):
        def frame(*parts):
            return traceback.FrameSummary(resource_path(*parts), 1, "f")

        # The last two frames are capture() and _call_site() themselves.
        stack = [
            frame("main.py"),
            frame("src", "muse", "core", "muse.py"),
            frame("lib", "utils.py"),
            traceback.FrameSummary(tts_runner.__file__, 1, "f"),
        ] + [frame("main.py")] * 2
        monkeypatch.setattr(
            speech_gate_module, "traceback", SimpleNamespace(extract_stack=lambda: stack)
        )

        origin = SpeechOrigin.capture("hello")

        assert origin.call_site == f"main.py:1 f > {os.path.join('src', 'muse', 'core', 'muse.py')}:1 f"


class TestReportDropped:
    def test_drop_keeps_no_copy(self, monkeypatch, tmp_path):
        _handling(monkeypatch, DROPPED_SPEECH_DROP, tmp_path)
        audio = tmp_path / "speech.wav"
        audio.write_bytes(b"x")
        SpeechGate.report_dropped(SpeechOrigin("t", "n", "c"), str(audio))
        assert not (tmp_path / speech_gate_module.DROPPED_SPEECH_DIRNAME).exists()
        assert SpeechGate.take_deferred() == []

    def test_keep_copy_saves_the_audio_without_deferring_it(self, monkeypatch, tmp_path):
        _handling(monkeypatch, DROPPED_SPEECH_KEEP_COPY, tmp_path)
        audio = tmp_path / "speech.wav"
        audio.write_bytes(b"x")
        SpeechGate.report_dropped(SpeechOrigin("t", "n", "c"), str(audio))
        copies = list((tmp_path / speech_gate_module.DROPPED_SPEECH_DIRNAME).iterdir())
        assert len(copies) == 1 and copies[0].name.endswith("_speech.wav")
        assert SpeechGate.take_deferred() == []

    def test_defer_saves_the_audio_and_holds_it_once(self, monkeypatch, tmp_path):
        _handling(monkeypatch, DROPPED_SPEECH_DEFER, tmp_path)
        audio = tmp_path / "speech.wav"
        audio.write_bytes(b"x")
        SpeechGate.report_dropped(SpeechOrigin("t", "n", "c"), str(audio))
        deferred = SpeechGate.take_deferred()
        assert len(deferred) == 1 and Path(deferred[0]).exists()
        assert SpeechGate.take_deferred() == []

    def test_an_unknown_handling_value_drops(self, monkeypatch, tmp_path):
        _handling(monkeypatch, "bogus", tmp_path)
        assert speech_gate_module.dropped_speech_handling() == DROPPED_SPEECH_DROP

    def test_a_failing_listener_does_not_stop_the_others(self):
        reported = []

        def failing(origin):
            raise RuntimeError("boom")

        SpeechGate.add_drop_listener(failing)
        SpeechGate.add_drop_listener(reported.append)
        SpeechGate.report_dropped(SpeechOrigin("t", "n", "c"))
        assert len(reported) == 1

    def test_toast_text_is_shortened(self):
        text = SpeechGate.toast_text(SpeechOrigin("word " * 100, "n", "c"))
        assert text.endswith("…")
        assert len(text) < 200

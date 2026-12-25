"""Reads pickles written when Muse's modules were at other import paths.

A pickle stores the import path of each class in it, so moving a module makes the
files already on disk unreadable without a translation.
"""

import pickle

_MOVES = (
    # (old package, new package, modules)
    ("muse", "muse.core", (
        "content_sources", "dj_persona", "intro_type", "muse", "muse_memory",
        "muse_spot_profile", "playback", "playback_config", "playback_config_master",
        "playback_session", "playback_state", "playlist", "playlist_descriptor", "prompter",
        "radio_novelty", "radio_watchlist", "run", "run_config", "run_context", "schedule",
        "schedules_manager", "sort_config", "timer", "track_affinity", "voice",
    )),
    ("utils", "muse.utils", (
        "admin_utils", "app_info_cache", "audio_device_manager", "config", "crash_log", "db",
        "filepath_update", "globals", "llm_config", "llm_secrets", "media_file_tools",
        "name_ops", "persistent_data_manager", "runner_app_config", "smoke_test",
        "spinning_record", "track_path_preview", "unpack_cleanup", "version",
    )),
    ("library_data", "muse.library_data", (
        "artist", "blacklist", "composer", "data_fixes", "favorite", "form", "genre",
        "instrument", "library_data", "library_data_callbacks", "life_dates", "media_track",
        "network_media_track", "play_counts", "track_embedding_store", "work", "works_data",
    )),
    ("tts", "muse.tts", (
        "chunker", "output_cleanup", "providers", "speakers", "speech_gate",
        "text_cleaner_ruleset", "tts_runner",
    )),
)
_MOVED_MODULES = {
    f"{old}.{name}": f"{new}.{name}" for old, new, names in _MOVES for name in names
}


class _Unpickler(pickle.Unpickler):
    def find_class(self, module, name):
        return super().find_class(_MOVED_MODULES.get(module, module), name)


def load_pickle(file):
    """Like ``pickle.load``, but also finds classes stored under an old path."""
    return _Unpickler(file).load()

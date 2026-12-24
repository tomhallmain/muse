"""Reads pickles written when Muse's modules were at other import paths.

A pickle stores the import path of each class in it, so moving a module makes the
files already on disk unreadable without a translation.
"""

import pickle

_MOVED_MODULES = {
    f"muse.{name}": f"muse.core.{name}"
    for name in (
        "content_sources",
        "dj_persona",
        "intro_type",
        "muse",
        "muse_memory",
        "muse_spot_profile",
        "playback",
        "playback_config",
        "playback_config_master",
        "playback_session",
        "playback_state",
        "playlist",
        "playlist_descriptor",
        "prompter",
        "radio_novelty",
        "radio_watchlist",
        "run",
        "run_config",
        "run_context",
        "schedule",
        "schedules_manager",
        "sort_config",
        "timer",
        "track_affinity",
        "voice",
    )
}


class _Unpickler(pickle.Unpickler):
    def find_class(self, module, name):
        return super().find_class(_MOVED_MODULES.get(module, module), name)


def load_pickle(file):
    """Like ``pickle.load``, but also finds classes stored under an old path."""
    return _Unpickler(file).load()

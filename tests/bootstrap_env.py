"""
Test environment bootstrap (cache/config paths, offscreen Qt, keyring).

Called at import time from ``tests/conftest.py`` and ``tests/unit/conftest.py``
so env vars exist before ``muse`` singletons load. Safe to call
multiple times; only the first call creates temp dirs.

Also substitutes the OS credential store, which has to happen at import for the
reason given on ``_install_fake_keyring``.
"""

from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

_USER_DATA_VARS = ("MUSE_APP_DATA_DIR", "MUSE_CACHE_DIR", "MUSE_CONFIGS_DIR")

_applied = False
_cleanup_tmp: str | None = None
_fake_keyring: "_FakeKeyring | None" = None


class _FakeKeyring:
    """In-memory stand-in for the OS credential store."""

    def __init__(self) -> None:
        self._store: dict = {}

    def get_password(self, service_name, key):
        return self._store.get((service_name, key))

    def set_password(self, service_name, key, value):
        self._store[(service_name, key)] = value

    def delete_password(self, service_name, key):
        # The real backends raise when the entry is absent, and the encryptor's
        # quiet-delete helpers rely on that.
        if (service_name, key) not in self._store:
            raise Exception(f"No such password: {service_name}:{key}")
        del self._store[(service_name, key)]

    def clear(self) -> None:
        self._store.clear()


def _install_fake_keyring() -> None:
    """Substitute the OS credential store before anything can reach it.

    Everything that encrypts or decrypts goes through ``lib.encryptor``, which
    talks to the real Credential Manager / Keychain / Secret Service. The cache
    itself is already redirected to a temp directory, but the *keys* for it were
    not: ``AppInfoCache`` decrypts in its constructor, which runs at import, so
    this has to be in place before the first project import rather than in a
    fixture.

    Substituted at module level for the same reason -- a fixture leaves a window
    in which a test can reach the real store.
    """
    global _fake_keyring
    if _fake_keyring is not None:
        return
    root = project_root()
    for path in (root, os.path.join(root, "src")):
        if path not in sys.path:
            sys.path.insert(0, path)
    try:
        import lib.encryptor as encryptor_module
    except ModuleNotFoundError as e:
        # Without keyring or cryptography the encryptor cannot run at all, so
        # there is no real store for a test to reach. Any other missing module
        # means the import above is wrong, and the tests would use the real store.
        if (e.name or "").split(".")[0] not in ("keyring", "cryptography"):
            raise
        return
    _fake_keyring = _FakeKeyring()
    encryptor_module.keyring = _fake_keyring


def fake_keyring_installed() -> bool:
    """False only where the encryptor's third-party dependencies are missing."""
    return _fake_keyring is not None


def clear_fake_keyring() -> None:
    """Empty the substitute store between tests."""
    if _fake_keyring is not None:
        _fake_keyring.clear()


def _pin_key_backup_dir() -> None:
    """Keep automatic key-material backups inside the throwaway directory.

    With no destination set the encryptor picks the first writable external
    drive it finds, which on a developer machine is a real USB stick. Assigned
    rather than defaulted: a developer with this set in their own environment
    has it pointing somewhere real, which is the case that most needs
    overriding.
    """
    cache_dir = os.environ.get("MUSE_CACHE_DIR")
    if cache_dir:
        os.environ["MUSE_KEY_BACKUP_DIR"] = os.path.join(cache_dir, "key_backup")


def _pin_sleep_prevention_dir() -> None:
    """Keep lib.sleep_prevention's state file inside the throwaway directory.

    The real one is shared with other running applications, and the module
    rewrites it from an exit handler, after every fixture has been undone.
    """
    cache_dir = os.environ.get("MUSE_CACHE_DIR")
    if cache_dir:
        os.environ["SLEEP_PREVENTION_STATE_DIR"] = os.path.join(cache_dir, "sleep_prevention")


def apply() -> None:
    global _applied
    # The temp dirs come before the first project import, which the keyring
    # substitution makes: modules that resolve their paths as they load would
    # move legacy repo files into the real app data dir.
    if not _applied:
        _redirect_user_data()
        for var in _USER_DATA_VARS:
            _require_temporary(var, os.environ[var])
    _install_fake_keyring()
    _pin_key_backup_dir()
    _pin_sleep_prevention_dir()
    _load_singletons()
    _applied = True


def _require_temporary(what: str, path: str) -> None:
    """Stop the run unless *path* is below the system's temp folder."""
    def resolved(p):
        return os.path.normcase(os.path.realpath(p))

    if not resolved(path).startswith(os.path.join(resolved(tempfile.gettempdir()), "")):
        raise RuntimeError(
            f"{what} is {path!r}, outside the temp folder: the tests could change real user data."
        )


def _load_singletons() -> None:
    """Create the cache and the config while the locations are known to be right.

    Left to the first test module that needs them, their log messages would
    depend on the collection order and could bypass pytest's capture.
    """
    from muse.utils.app_info_cache import app_info_cache
    from muse.utils.config import Config

    _require_temporary("The app info cache", app_info_cache._cache_loc)
    _require_temporary("The configs folder", Config.CONFIGS_DIR_LOC)


def _redirect_user_data() -> None:
    """Point every per-user location at one temp dir; a value the caller set wins."""
    global _cleanup_tmp
    if all(os.environ.get(v) for v in _USER_DATA_VARS):
        return
    _cleanup_tmp = tempfile.mkdtemp(prefix="muse_tests_")
    atexit.register(shutil.rmtree, _cleanup_tmp, True)
    # The app data root covers what has no override of its own (logs, tts_output).
    os.environ.setdefault("MUSE_APP_DATA_DIR", _cleanup_tmp)
    os.environ.setdefault("MUSE_CACHE_DIR", os.path.join(_cleanup_tmp, "cache"))
    os.environ.setdefault("MUSE_CONFIGS_DIR", os.path.join(_cleanup_tmp, "configs"))
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.makedirs(os.environ["MUSE_CACHE_DIR"], exist_ok=True)
    os.makedirs(os.environ["MUSE_CONFIGS_DIR"], exist_ok=True)
    config_path = os.path.join(os.environ["MUSE_CONFIGS_DIR"], "config.json")
    config_example = Path(project_root()) / "src" / "muse" / "data" / "config_example.json"
    if not os.path.exists(config_path):
        shutil.copy(config_example, config_path)


def project_root() -> str:
    return str(Path(__file__).resolve().parent.parent)

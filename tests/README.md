# Muse test suite

## Layout

See [tests/docs/TEST_STRUCTURE.md](docs/TEST_STRUCTURE.md) for the directory map and markers.

| Layer | Path | Notes |
|-------|------|--------|
| Unit | `tests/unit/{muse,library_data,tts,utils,fixtures}/` | Domain-aligned; see per-dir `README.md` |
| Integration | `tests/integration/{muse,library_data}/` | Real MP3s where needed |
| UI | `tests/ui/{windows,auth}/` | Per-window tests — [UI plan](docs/UI_TEST_PLAN.md), [cache isolation](docs/DATA_CACHE_ISOLATION.md) |
| Manual | `tests/scripts/` | Not collected by pytest |

```bash
pytest tests/unit -m unit
pytest tests/integration -m integration
pytest -m "not ui"    # skip UI when implemented
```

## Isolation (pytest)

**Import paths:** `pytest.ini` sets `--import-mode=importlib` and `pythonpath = .` so folders like `tests/unit/muse/` do not shadow the real `muse` package (see [TEST_STRUCTURE.md](docs/TEST_STRUCTURE.md)).

**Env vars:** `tests/bootstrap_env.py` is applied from `tests/conftest.py` before any app import. `tests/unit/conftest.py` calls the same helper only if `MUSE_CACHE_DIR` is not set yet (edge case). `tests/integration/conftest.py` and `tests/ui/conftest.py` do **not** duplicate env setup — they rely on the root conftest.

**Passwords:** Root autouse `bypass_password` (see `tests/utils/auth_test_bypass.py`) matches the Weidr pattern: no dialogs, no `keyring` / Credential Manager access during pytest.

The root `tests/conftest.py` follows the same pattern as the Weidr project:

1. **Module load** — Sets `MUSE_CACHE_DIR` and `MUSE_CONFIGS_DIR` to a temp directory *before* any app singleton import, so `app_info_cache`, `config`, and `muse_memory` never read production files during collection.
2. **Per test** — `isolated_singletons` rebuilds those singletons under `tmp_path` and patches module-level imports so stale singleton references stay in sync.

**Note:** `utils/__init__.py` re-exports singletons with the same names as submodules (`app_info_cache`, `config`). That shadows the real modules on the `utils` package, so `import utils.app_info_cache as x` is the **instance**, not the module — and `x.AppInfoCache()` fails. The fixture uses `from utils.app_info_cache import AppInfoCache` and `importlib.import_module("utils.config")` instead.
3. **Reset** — `reset_app_globals` clears playlist history, library pickle caches in memory, and playback config registries.

Cache file overrides use `MUSE_CACHE_DIR` via `lib/cache_paths.py`. Config overrides use `MUSE_CONFIGS_DIR` via `Config.resolve_config_path()` in `utils/config.py` (same pattern as Weidr's `WEIDR_CONFIGS_DIR`).

### What pytest touches

| Area | Isolated? | Notes |
|------|-----------|--------|
| `app_info_cache` | Yes | Per-test temp dir |
| `config.json` | Yes | Copied from `library_data/data/config_example.json` |
| `muse_memory` | Yes | Fresh instance per test |
| `app_media_track_cache` / `app_directories_cache` | Yes | Paths under `MUSE_CACHE_DIR`; in-memory reset |
| Playlist recently-played lists | Yes | Reset via `HistoryType` |
| `tests/unit/**` | Yes | Pure or mocked; see `tests/unit/conftest.py` |
| `tests/integration/muse/test_playback_integration.py` | Yes | Uses `mock_data_callbacks` + fixtures only |
| `tests/ui/**` | Yes | Same isolation + `qapp` session fixture |

### Intro type tests

- **Pytest:** `tests/unit/test_determine_intro_type.py` — calls `muse.core.intro_type.determine_intro_type` only (no `Muse`, no `muse_memory`).
- **Manual script:** `tests/scripts/test_determine_intro_type.py` — heatmaps and printed cases; not collected (`pytest.ini` → `norecursedirs = scripts`).

The former `tests/integration/test_intro_type.py` was removed; it depended on the global `muse_memory` singleton and full `Muse` construction without isolation.

## Manual scripts (`tests/scripts/`)

Not run by `pytest`. These intentionally use **your** library caches and config unless you set `MUSE_CACHE_DIR` / `MUSE_CONFIGS_DIR` yourself:

- `test_sort_compare.py` / `test_sort_compare_all_music.py` — real `LibraryData` caches
- `test_seek_to_track.py` / `test_seek_preview_qt.py` — search + playback against your library
- `test_determine_intro_type.py` — intro timing exploration (logic only; no longer needs `muse_memory`)

Use `tests/utils/project_setup.py` for the shared “load all caches” bootstrap in scripts.

For sort/playlist scripts against the **fixture library** (no production pickles):

```python
from tests.utils.project_setup import load_fixture_library_callbacks

callbacks = load_fixture_library_callbacks()
```

## Audio fixtures (`tests/fixtures/`)

Playlist and integration tests need real MP3 files with varied metadata and durations. The suite keeps a **manifest** (`manifest.json`) and generates binaries on demand.

| Item | Role |
|------|------|
| `audio_fixtures.py` | Catalog, ffmpeg generation, mutagen tagging, manifest I/O |
| `generate_audio_library.py` | CLI to (re)build the library |
| `audio_library/` | 120 tagged MP3s (12 composers × 3 albums × 3 tracks + extras) |
| `manifest.json` | Expected metadata per track (written by generator) |
| `sample_100KB.mp3`, etc. | Legacy size-named samples for spot/length tests |

**Requirements:** `ffmpeg` on PATH; `mutagen` from `requirements.txt`.

Generated MP3 binaries are gitignored (~few MB after generation); `manifest.json` is committed so CI/dev can verify catalog shape without storing audio blobs.

```bash
python tests/fixtures/generate_audio_library.py
python tests/fixtures/generate_audio_library.py --force
```

Pytest fixtures (session-scoped, generated once per run if missing):

- `audio_library_dir` — path to `audio_library/`
- `audio_library_manifest` — parsed manifest
- `audio_library_media_tracks` — list of `MediaTrack` from real files
- `audio_library_callbacks` — callbacks over the full fixture library

Tests that need the library should request `audio_library_callbacks` or `audio_library_media_tracks`. Without `ffmpeg`, those tests are skipped.

## Running tests

```bash
pytest tests/unit/muse/test_determine_intro_type.py
pytest tests/unit -m unit
pytest tests/integration -m integration
pytest tests
```

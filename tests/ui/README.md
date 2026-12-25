# `tests/ui/`

PySide6 UI tests. See [UI test plan](../docs/UI_TEST_PLAN.md) for phasing.

## Layout

| Path | Maps to | Status |
|------|---------|--------|
| `windows/` | `src/muse/ui/*_window.py`, `media_frame.py` | Baseline tests in place |
| `auth/` | `src/muse/ui/auth/*` | Session and decorator tests in place |
| (root) | `src/muse/ui/main_window.py`, `app_actions.py` | `test_app_shell.py` |

## Running

```bash
pytest tests/ui -m ui
pytest -m "not ui"
```

## Conventions

- The `ui` marker is applied automatically to everything under `tests/ui/` by
  `pytest_collection_modifyitems` in the root `tests/conftest.py`. Marking a
  module explicitly is optional; a marker in a conftest would have no effect,
  since pytest reads `pytestmark` only at module and class scope.
- Inject `audio_library_callbacks`; do not depend on production pickles.
- Volume to 0 before any playback; use `qt_test_helpers.process_events_for`.
- Prefer constructing a single window with mocked `LibraryData` callbacks before full `MainWindow` boot.

**Passwords:** Handled by root `tests/conftest.py` → `bypass_password` (not duplicated here). Same approach as Weidr’s `bypass_password` fixture.

**Window placement:** `bypass_multi_display_positioning` avoids `QWidget.screen()` during `SmartWindow` construction (see `tests/utils/qt_display_test_bypass.py`).

**Note:** Test imports use the application package `muse.ui` (e.g. `from muse.ui.search_window import SearchWindow`).

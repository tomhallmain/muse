"""Run-once corrections to reference data on existing installs.

Seeding only inserts rows a database lacks, so a correction made to a
*_example.json file never reaches an install seeded before it. Each entry in
data/data_fixes.json is applied once per database, when the table it targets is
first loaded, and its outcome is recorded in data_fixes_applied: the file's
history says what was corrected and why, the table what each install did.
Each fix runs once, so one that was applied and later undone by hand stays undone.
"""

import datetime
import json
import sqlite3
from typing import Callable, List, Tuple

from muse.utils.db import get_connection
from lib.app_paths import resource_path
from lib.logging_setup import get_logger
from lib.translations import I18N

_ = I18N._

logger = get_logger(__name__)

FIXES_PATH = resource_path("library_data", "data", "data_fixes.json")

APPLIED = "applied"
ALREADY_PRESENT = "already_present"
ALREADY_ABSENT = "already_absent"
TARGET_MISSING = "target_missing"
TARGET_CHANGED = "target_changed"

_fixes = None


def load_fixes() -> List[dict]:
    """The parsed fix list, read once per process."""
    global _fixes
    if _fixes is None:
        try:
            with open(FIXES_PATH, "r", encoding="utf-8") as f:
                loaded = json.load(f)
        except FileNotFoundError:
            loaded = []
        except (OSError, ValueError) as e:
            logger.error(_("Could not read data fixes from {0}: {1}").format(FIXES_PATH, e))
            loaded = []
        if not isinstance(loaded, list):
            logger.error(_("Data fixes file is not a list: {0}").format(FIXES_PATH))
            loaded = []
        _fixes = [fix for fix in loaded if isinstance(fix, dict) and fix.get("id")]
    return _fixes


def apply_pending(table: str, apply_fix: Callable[[dict], Tuple[str, str]]) -> None:
    """Run each unrecorded fix for `table` through `apply_fix` and record its outcome.

    `apply_fix` returns (outcome, detail), or raises when the fix could not be
    applied; such a fix is left unrecorded and retried on the next load.
    """
    fixes = [fix for fix in load_fixes() if fix.get("table") == table]
    if not fixes:
        return
    try:
        conn = get_connection()
        recorded = {row[0] for row in conn.execute("SELECT id FROM data_fixes_applied").fetchall()}
    except sqlite3.Error as e:
        logger.error(_("Could not read applied data fixes: {0}").format(e))
        return
    for fix in fixes:
        fix_id = fix["id"]
        if fix_id in recorded:
            continue
        try:
            outcome, detail = apply_fix(fix)
            conn.execute(
                "INSERT OR IGNORE INTO data_fixes_applied (id, applied_at, outcome, detail) VALUES (?, ?, ?, ?)",
                (fix_id, datetime.datetime.now().isoformat(), outcome, detail),
            )
            conn.commit()
        except Exception as e:
            logger.error(_("Data fix {0} failed, will retry on next load: {1}").format(fix_id, e))
            continue
        logger.info(_("Data fix {0}: {1} ({2})").format(fix_id, outcome, detail))

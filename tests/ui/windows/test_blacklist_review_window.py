"""Tests for src/muse/ui/blacklist_review_window.py."""

import pytest

from muse.library_data.blacklist import Blacklist, BlacklistItem
from muse.library_data.blacklist_review_store import (
    ReviewedExclusion,
    BlacklistReviewStore,
    ReviewStatus,
)


@pytest.mark.ui
class TestBlacklistReviewWindow:
    @pytest.fixture
    def win(self, qapp, qt_master, mock_app_actions):
        from muse.ui.blacklist_review_window import BlacklistReviewWindow
        BlacklistReviewStore.record([ReviewedExclusion("dick", "de", r"\bdickste\b", example="dickste Jacke")])
        w = BlacklistReviewWindow(qt_master, mock_app_actions)
        yield w
        w.close()
        qapp.processEvents()

    def test_lists_the_suggestion(self, win):
        assert win.table.rowCount() == 1
        assert win.table.item(0, 3).text() == r"\bdickste\b"

    def test_shows_the_exception_of_the_item(self, win):
        Blacklist.set_blacklist([BlacklistItem("dick", exception_pattern="dickens")])
        win.refresh()
        assert win.table.item(0, 5).text() == "dickens"

    @pytest.mark.parametrize("button, status", [
        ("approve_btn", ReviewStatus.APPROVED),
        ("reject_btn", ReviewStatus.REJECTED),
    ])
    def test_status_buttons(self, win, button, status):
        win.table.selectRow(0)
        getattr(win, button).click()
        assert [e.status for e in BlacklistReviewStore.get_all()] == [status]

    def test_remove(self, win):
        win.table.selectRow(0)
        win.remove_btn.click()
        assert BlacklistReviewStore.get_all() == []
        assert win.table.rowCount() == 0

    def test_buttons_without_a_selection_change_nothing(self, win):
        win.approve_btn.click()
        assert [e.status for e in BlacklistReviewStore.get_all()] == [ReviewStatus.SUGGESTED]

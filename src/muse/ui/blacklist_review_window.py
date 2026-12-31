"""Window for the user's part of the blacklist review (PySide6)."""

import re

from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from lib.multi_display_qt import SmartWindow
from lib.translations import I18N
from muse.library_data.blacklist import Blacklist
from muse.library_data.blacklist_review_store import BlacklistReviewStore, ReviewStatus
from muse.ui.app_style import AppStyle

_ = I18N._

_STATUS_ORDER = [ReviewStatus.SUGGESTED, ReviewStatus.APPROVED, ReviewStatus.REJECTED]


class BlacklistReviewWindow(SmartWindow):
    """Lists the exclusions, suggestions first, and changes their status."""

    top_level = None

    def __init__(self, master, app_actions, dimensions: str = "1000x480"):
        if BlacklistReviewWindow.top_level is not None:
            try:
                BlacklistReviewWindow.top_level.close()
                BlacklistReviewWindow.top_level.deleteLater()
            except Exception:
                pass
            BlacklistReviewWindow.top_level = None

        super().__init__(
            persistent_parent=master,
            position_parent=master,
            title=_("Blacklist Review"),
            geometry=dimensions,
            offset_x=50,
            offset_y=50,
        )
        BlacklistReviewWindow.top_level = self
        self.master = master
        self.app_actions = app_actions
        self.exclusions = []
        self.setStyleSheet(AppStyle.get_stylesheet())

        layout = QVBoxLayout(self)
        info = QLabel(
            _("Wording the LLM considers harmless although the blacklist matches it. "
              "An approved pattern applies to all texts in its language. "
              "Wording under a rejected pattern stays blocked."),
            self,
        )
        info.setWordWrap(True)
        layout.addWidget(info)

        self.table = QTableWidget(self)
        self.table.setColumnCount(7)
        self.table.setHorizontalHeaderLabels([
            _("Status"), _("Language"), _("Blacklist String"),
            _("Exclusion Pattern"), _("Count"), _("Item Exception"), _("Example"),
        ])
        self.table.horizontalHeaderItem(5).setToolTip(
            _("The blacklist item's own exception pattern, which applies in every language."))
        self.table.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        layout.addWidget(self.table, 1)

        buttons = QHBoxLayout()
        self.approve_btn = QPushButton(_("Approve"), self)
        self.approve_btn.clicked.connect(lambda: self._set_status(ReviewStatus.APPROVED))
        self.reject_btn = QPushButton(_("Reject"), self)
        self.reject_btn.clicked.connect(lambda: self._set_status(ReviewStatus.REJECTED))
        self.edit_btn = QPushButton(_("Edit Pattern"), self)
        self.edit_btn.clicked.connect(self._edit_pattern)
        self.remove_btn = QPushButton(_("Remove"), self)
        self.remove_btn.clicked.connect(self._remove)
        self.refresh_btn = QPushButton(_("Refresh"), self)
        self.refresh_btn.clicked.connect(self.refresh)
        for button in (self.approve_btn, self.reject_btn, self.edit_btn, self.remove_btn, self.refresh_btn):
            buttons.addWidget(button)
        layout.addLayout(buttons)

        self.refresh()
        self.show()

    def refresh(self, _checked=False):
        self.exclusions = sorted(
            BlacklistReviewStore.get_all(),
            key=lambda e: (_STATUS_ORDER.index(e.status), e.language, e.blacklist_string, e.pattern),
        )
        item_exceptions = {item.string: item.exception_pattern or "" for item in Blacklist.get_items()}
        self.table.clearSelection()
        self.table.setRowCount(len(self.exclusions))
        for row, exclusion in enumerate(self.exclusions):
            values = (
                exclusion.status.display(), exclusion.language, exclusion.blacklist_string,
                exclusion.pattern, str(exclusion.count),
                item_exceptions.get(exclusion.blacklist_string, ""), exclusion.example,
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.table.setItem(row, column, item)

    def _selected(self):
        rows = sorted({index.row() for index in self.table.selectionModel().selectedRows()})
        if not rows:
            self.app_actions.toast(_("Select an item first"))
        return [self.exclusions[row] for row in rows]

    def _set_status(self, status: ReviewStatus):
        for exclusion in self._selected():
            BlacklistReviewStore.update(exclusion.key, status=status)
        self.refresh()

    def _remove(self, _checked=False):
        for exclusion in self._selected():
            BlacklistReviewStore.remove(exclusion.key)
        self.refresh()

    def _edit_pattern(self, _checked=False):
        selected = self._selected()
        if not selected:
            return
        exclusion = selected[0]
        pattern, ok = QInputDialog.getText(
            self, _("Edit Pattern"), _("Exclusion Pattern"),
            QLineEdit.EchoMode.Normal, exclusion.pattern,
        )
        pattern = pattern.strip()
        if not ok or not pattern or pattern == exclusion.pattern:
            return
        try:
            BlacklistReviewStore.update(exclusion.key, pattern=pattern)
        except re.error as e:
            self.app_actions.alert(
                _("Error"), _("Invalid pattern: {0}").format(e), kind="error", master=self)
            return
        self.refresh()

    def closeEvent(self, event):
        if BlacklistReviewWindow.top_level is self:
            BlacklistReviewWindow.top_level = None
        event.accept()

# SPDX-FileCopyrightText: 2026 Dan Sandner
# SPDX-License-Identifier: GPL-3.0-or-later

"""Open Documents Manager - a Krita docker for handling many open files.

Features
- List of every open document with thumbnail, unsaved marker and filter box
- Switches to columns automatically when the docker is wide
- Color marks for the documents you are actually working on, with a
  "marked only" filter and "close all unmarked"
- Mouse back/forward buttons step through the marked documents
- Sorting (manual, marked first, name, recently used, recently opened)
  and drag-and-drop reordering
- Sessions: save the set of open files and reopen it later
- Click to switch to a document, Ctrl/Shift-click to multi-select
- Large preview popup on hover
- Save selected, Close selected (one Save/Discard/Cancel question for all),
  Discard & close (no question at all)

Works with Krita 5 (PyQt5) and Krita 6 (PyQt6).
"""

import json
import os
import time

try:
    from PyQt6.QtCore import Qt, QTimer, QSize, QPoint, QEvent, pyqtSignal
    from PyQt6.QtGui import (
        QPixmap, QIcon, QCursor, QPainter, QColor, QBrush)
    from PyQt6.QtWidgets import (
        QWidget, QVBoxLayout, QHBoxLayout, QListWidget, QListWidgetItem,
        QListView, QLineEdit, QLabel, QToolButton, QMenu, QMessageBox,
        QFrame, QApplication, QAbstractItemView, QInputDialog,
    )
except ImportError:  # Krita 5
    from PyQt5.QtCore import Qt, QTimer, QSize, QPoint, QEvent, pyqtSignal
    from PyQt5.QtGui import (
        QPixmap, QIcon, QCursor, QPainter, QColor, QBrush)
    from PyQt5.QtWidgets import (
        QWidget, QVBoxLayout, QHBoxLayout, QListWidget, QListWidgetItem,
        QListView, QLineEdit, QLabel, QToolButton, QMenu, QMessageBox,
        QFrame, QApplication, QAbstractItemView, QInputDialog,
    )

from krita import Krita, DockWidget, DockWidgetFactory, DockWidgetFactoryBase

DOCKER_ID = "open_documents_manager"
DOCKER_TITLE = "Open Documents"

THUMB_SIZE = 48          # list thumbnail, px
STRIPE_W = 6             # width of the color-mark stripe, px
ICON_W = STRIPE_W + 2 + THUMB_SIZE
COLUMN_W = 230           # width of one column in column layout, px
ROW_H = THUMB_SIZE + 6
PREVIEW_SIZE = 420       # hover preview, px (longest side)
HOVER_DELAY_MS = 350
POLL_MS = 2000           # how often the unsaved markers are re-checked
MAX_SAVED_MARKS = 500    # remembered file marks kept in Krita's settings

MARK_COLORS = [
    ("Red", "#e5484d"),
    ("Orange", "#f08c2e"),
    ("Yellow", "#e6c229"),
    ("Green", "#46a758"),
    ("Blue", "#3e8ede"),
    ("Purple", "#9d5bd2"),
]
MARK_HEX = dict(MARK_COLORS)
MARK_RANK = dict((name, i) for i, (name, _hex) in enumerate(MARK_COLORS))

SORT_MODES = [
    ("manual", "Manual (drag to reorder)"),
    ("marked", "Marked first"),
    ("name", "Name"),
    ("used", "Recently used"),
    ("opened", "Recently opened"),
]
SORT_IDS = [mode_id for mode_id, _label in SORT_MODES]

KEY_ROLE = Qt.ItemDataRole.UserRole
MARK_ROLE = Qt.ItemDataRole.UserRole + 1


def doc_key(doc):
    """Stable identifier for a document for as long as it stays open."""
    try:
        return doc.rootNode().uniqueId().toString()
    except Exception:
        return "{}|{}".format(doc.fileName(), doc.name())


def doc_title(doc):
    path = doc.fileName()
    if path:
        return os.path.basename(path)
    return doc.name() or "Untitled"


def read_setting(name, default):
    try:
        value = Krita.instance().readSetting(DOCKER_ID, name, default)
        return default if value is None else value
    except Exception:
        return default


def write_setting(name, value):
    try:
        Krita.instance().writeSetting(DOCKER_ID, name, value)
    except Exception:
        pass


class DocList(QListWidget):
    """List widget that reports when the user reordered rows by dragging."""

    reordered = pyqtSignal()

    def dropEvent(self, event):
        super().dropEvent(event)
        self.reordered.emit()


class PreviewPopup(QFrame):
    """Borderless tooltip-like window showing a large thumbnail."""

    def __init__(self):
        super().__init__(None, Qt.WindowType.ToolTip)
        self.setFrameShape(QFrame.Shape.Box)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        self.image = QLabel()
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.info = QLabel()
        self.info.setWordWrap(True)
        layout.addWidget(self.image)
        layout.addWidget(self.info)

    def show_for(self, doc, anchor_widget):
        try:
            w, h = max(1, doc.width()), max(1, doc.height())
            scale = float(PREVIEW_SIZE) / max(w, h)
            tw, th = max(1, int(w * scale)), max(1, int(h * scale))
            self.image.setPixmap(QPixmap.fromImage(doc.thumbnail(tw, th)))
            path = doc.fileName() or "(not saved to a file yet)"
            state = "  -  UNSAVED CHANGES" if doc.modified() else ""
            self.info.setText("{}\n{} x {} px{}".format(path, w, h, state))
            self.info.setMaximumWidth(max(tw, 260))
        except Exception:
            return
        self.adjustSize()

        # Place beside the list: on the left if there is room, else right.
        top_left = anchor_widget.mapToGlobal(QPoint(0, 0))
        x = top_left.x() - self.width() - 8
        y = QCursor.pos().y() - self.height() // 2
        try:
            area = anchor_widget.screen().availableGeometry()
            if x < area.left():
                x = top_left.x() + anchor_widget.width() + 8
            x = min(x, area.right() - self.width())
            y = max(area.top(), min(y, area.bottom() - self.height()))
        except Exception:
            pass
        self.move(x, y)
        self.show()


class OpenDocumentsDocker(DockWidget):

    # Krita creates one docker per main window; only one of them should
    # react to the mouse back/forward buttons.
    _nav_owner = None

    def __init__(self):
        super().__init__()
        self.setWindowTitle(DOCKER_TITLE)

        self._thumbs = {}        # key -> QPixmap (plain thumbnail)
        self._marks = {}         # key -> color name ("" = explicitly none)
        self._path_marks = self._load_path_marks()   # file path -> color
        self._columns = None     # current layout mode, set on first resize
        self._hover_key = None
        self._preview = PreviewPopup()

        self._order = []         # manual order of keys
        self._seq = 0
        self._opened_seq = {}    # key -> counter when first seen
        self._used_seq = {}      # key -> counter when last active
        self._last_active = None
        self._last_step = 0.0

        mode = read_setting("sort", "manual")
        self._sort_mode = mode if mode in SORT_IDS else "manual"
        self._nav_enabled = read_setting("mouse_nav", "1") != "0"

        root = QWidget(self)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(4)
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter by name...")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(self._apply_filter)
        top.addWidget(self.filter_edit, 1)

        self.btn_marked = QToolButton()
        self.btn_marked.setText("★")
        self.btn_marked.setCheckable(True)
        self.btn_marked.setToolTip("Show only color-marked documents")
        self.btn_marked.toggled.connect(self._apply_filter)
        top.addWidget(self.btn_marked)

        self.btn_menu = QToolButton()
        self.btn_menu.setText("☰")
        self.btn_menu.setToolTip("Sorting, sessions and options")
        self.btn_menu.setPopupMode(
            QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu = QMenu(self)
        self.menu.aboutToShow.connect(self._build_menu)
        self.btn_menu.setMenu(self.menu)
        top.addWidget(self.btn_menu)
        layout.addLayout(top)

        self.list = DocList()
        self.list.setIconSize(QSize(ICON_W, THUMB_SIZE))
        self.list.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list.setResizeMode(QListView.ResizeMode.Adjust)
        self.list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.list.setDragDropMode(
            QAbstractItemView.DragDropMode.InternalMove)
        self.list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.list.setMouseTracking(True)
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._context_menu)
        self.list.itemClicked.connect(self._item_clicked)
        self.list.itemEntered.connect(self._item_entered)
        self.list.reordered.connect(self._rows_dragged)
        self.list.viewport().installEventFilter(self)
        self.list.installEventFilter(self)
        layout.addWidget(self.list, 1)

        self.status = QLabel()
        layout.addWidget(self.status)

        buttons = QHBoxLayout()
        buttons.setSpacing(4)
        self.btn_save = self._button(
            "Save", "Save the selected documents", self.save_selected)
        self.btn_close = self._button(
            "Close", "Close the selected documents (asks once if any "
            "have unsaved changes)", self.close_selected)
        self.btn_discard = self._button(
            "Discard && close", "Close the selected documents WITHOUT "
            "saving and without asking", self.discard_selected)
        for b in (self.btn_save, self.btn_close, self.btn_discard):
            buttons.addWidget(b)
        buttons.addStretch(1)
        layout.addLayout(buttons)

        self.setWidget(root)

        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.setInterval(HOVER_DELAY_MS)
        self._hover_timer.timeout.connect(self._show_preview)

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(80)
        self._refresh_timer.timeout.connect(self.refresh)

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(POLL_MS)
        self._poll_timer.timeout.connect(self._poll)
        self._poll_timer.start()

        try:
            notifier = Krita.instance().notifier()
            notifier.setActive(True)
            for name in ("imageCreated", "imageClosed", "imageSaved",
                         "viewCreated", "viewClosed"):
                signal = getattr(notifier, name, None)
                if signal is not None:
                    signal.connect(self._schedule_refresh)
        except Exception:
            pass

        if OpenDocumentsDocker._nav_owner is None:
            OpenDocumentsDocker._nav_owner = self
            self._set_nav_filter(self._nav_enabled)

        # Floating-window guard: Qt sometimes throws a floating docker to
        # the screen center (and leaves it unresponsive) after the main
        # window was minimized. Remember the good position and put it back.
        self._float_geom = None
        self._main = None
        self._guard_until = 0.0

        self._update_layout()
        self._schedule_refresh()

    # ----------------------------------------------------------- helpers

    def _button(self, text, tip, slot):
        b = QToolButton()
        b.setText(text)
        b.setToolTip(tip)
        b.clicked.connect(lambda checked=False: slot())
        return b

    def _documents(self):
        try:
            return list(Krita.instance().documents())
        except Exception:
            return []

    def _doc_for_key(self, key):
        for doc in self._documents():
            if doc_key(doc) == key:
                return doc
        return None

    def _selected_docs(self):
        keys = set(i.data(KEY_ROLE) for i in self.list.selectedItems())
        return [d for d in self._documents() if doc_key(d) in keys]

    def _row_keys(self):
        return [self.list.item(r).data(KEY_ROLE)
                for r in range(self.list.count())]

    def _make_thumb(self, doc):
        try:
            pm = QPixmap.fromImage(doc.thumbnail(THUMB_SIZE, THUMB_SIZE))
            if pm.width() > THUMB_SIZE or pm.height() > THUMB_SIZE:
                pm = pm.scaled(
                    THUMB_SIZE, THUMB_SIZE,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation)
            return pm
        except Exception:
            return QPixmap()

    def _compose_icon(self, thumb, mark):
        """Thumbnail with the color-mark stripe on its left edge."""
        pm = QPixmap(ICON_W, THUMB_SIZE)
        pm.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pm)
        if mark in MARK_HEX:
            painter.fillRect(0, 0, STRIPE_W, THUMB_SIZE,
                             QColor(MARK_HEX[mark]))
        if thumb is not None and not thumb.isNull():
            x = STRIPE_W + 2 + (THUMB_SIZE - thumb.width()) // 2
            y = (THUMB_SIZE - thumb.height()) // 2
            painter.drawPixmap(x, y, thumb)
        painter.end()
        return QIcon(pm)

    def _schedule_refresh(self, *args):
        self._refresh_timer.start()

    # ------------------------------------------------------- color marks

    def _load_path_marks(self):
        try:
            data = json.loads(read_setting("marks", "{}") or "{}")
            if isinstance(data, dict):
                return dict((str(k), str(v)) for k, v in data.items()
                            if v in MARK_HEX)
        except Exception:
            pass
        return {}

    def _save_path_marks(self):
        items = list(self._path_marks.items())[-MAX_SAVED_MARKS:]
        self._path_marks = dict(items)
        write_setting("marks", json.dumps(self._path_marks))

    def _mark_of(self, doc, key):
        if key in self._marks:
            return self._marks[key] or None
        try:
            path = doc.fileName()
        except Exception:
            path = ""
        return self._path_marks.get(path) if path else None

    def _set_mark(self, docs, mark):
        """mark is a color name, or None to remove the mark."""
        for doc in docs:
            self._marks[doc_key(doc)] = mark or ""
            path = doc.fileName()
            if path:
                self._path_marks.pop(path, None)
                if mark:
                    self._path_marks[path] = mark
        self._save_path_marks()
        self.refresh()

    # ------------------------------------------------------------ layout

    def _update_layout(self):
        """One column normally; several columns when the docker is wide."""
        w, h = self.list.width(), self.list.height()
        columns = w >= 2 * COLUMN_W and w > h
        if columns == self._columns:
            return
        self._columns = columns
        policy = Qt.ScrollBarPolicy
        if columns:
            self.list.setWrapping(True)
            self.list.setGridSize(QSize(COLUMN_W, ROW_H))
            self.list.setHorizontalScrollBarPolicy(policy.ScrollBarAsNeeded)
        else:
            self.list.setWrapping(False)
            self.list.setGridSize(QSize())
            self.list.setHorizontalScrollBarPolicy(policy.ScrollBarAlwaysOff)

    # ----------------------------------------------------------- sorting

    def _set_sort(self, mode_id):
        self._sort_mode = mode_id
        write_setting("sort", mode_id)
        self.refresh()

    def _rows_dragged(self):
        """The user dragged rows: adopt that order as the manual order."""
        self._order = self._row_keys()
        if self._sort_mode != "manual":
            self._sort_mode = "manual"
            write_setting("sort", "manual")
        self._schedule_refresh()

    def _sorted_keys(self, by_key, mark_by_key):
        manual = dict((k, i) for i, k in enumerate(self._order))
        keys = sorted(by_key.keys(), key=lambda k: manual.get(k, 1 << 30))
        mode = self._sort_mode
        if mode == "marked":
            keys.sort(key=lambda k: MARK_RANK.get(mark_by_key.get(k), 99))
        elif mode == "name":
            keys.sort(key=lambda k: doc_title(by_key[k]).lower())
        elif mode == "used":
            keys.sort(key=lambda k: -self._used_seq.get(k, 0))
        elif mode == "opened":
            keys.sort(key=lambda k: -self._opened_seq.get(k, 0))
        return keys

    def _apply_order(self, desired):
        if self._row_keys() == desired:
            return
        selected = set(i.data(KEY_ROLE) for i in self.list.selectedItems())
        items = {}
        while self.list.count():
            item = self.list.takeItem(0)
            items[item.data(KEY_ROLE)] = item
        for key in desired:
            item = items.pop(key, None)
            if item is not None:
                self.list.addItem(item)
                if key in selected:
                    item.setSelected(True)

    # ----------------------------------------------------------- refresh

    def canvasChanged(self, canvas):
        # Called by Krita whenever the active view changes.
        self._hook_main()
        self._schedule_refresh()

    def _poll(self):
        if self.isVisible():
            self.refresh(update_active_thumb=True)

    def refresh(self, update_active_thumb=False):
        docs = self._documents()
        active = Krita.instance().activeDocument()
        active_key = doc_key(active) if active else None
        by_key = {}
        for d in docs:
            by_key[doc_key(d)] = d

        # Bookkeeping for the sort orders.
        for key in by_key:
            if key not in self._opened_seq:
                self._seq += 1
                self._opened_seq[key] = self._seq
                self._order.append(key)
        self._order = [k for k in self._order if k in by_key]
        for gone in [k for k in self._opened_seq if k not in by_key]:
            self._opened_seq.pop(gone, None)
            self._used_seq.pop(gone, None)
        if active_key and active_key != self._last_active:
            self._seq += 1
            self._used_seq[active_key] = self._seq
        self._last_active = active_key

        # Drop rows of documents that are gone.
        for row in range(self.list.count() - 1, -1, -1):
            key = self.list.item(row).data(KEY_ROLE)
            if key not in by_key:
                self.list.takeItem(row)
                self._thumbs.pop(key, None)
                self._marks.pop(key, None)

        existing = {}
        for row in range(self.list.count()):
            item = self.list.item(row)
            existing[item.data(KEY_ROLE)] = item

        unsaved = 0
        mark_by_key = {}
        for key, doc in by_key.items():
            item = existing.get(key)
            if item is None:
                item = QListWidgetItem()
                item.setData(KEY_ROLE, key)
                self.list.addItem(item)
            modified = False
            try:
                modified = doc.modified()
            except Exception:
                pass
            if modified:
                unsaved += 1

            text = ("● " if modified else "") + doc_title(doc)
            if item.text() != text:
                item.setText(text)

            font = item.font()
            if font.bold() != (key == active_key):
                font.setBold(key == active_key)
                item.setFont(font)

            mark = self._mark_of(doc, key) or ""
            if mark:
                mark_by_key[key] = mark
            new_thumb = key not in self._thumbs or (
                update_active_thumb and key == active_key and modified)
            if new_thumb:
                self._thumbs[key] = self._make_thumb(doc)
            if new_thumb or item.data(MARK_ROLE) != mark:
                item.setData(MARK_ROLE, mark)
                item.setIcon(self._compose_icon(self._thumbs[key], mark))
                if mark:
                    tint = QColor(MARK_HEX[mark])
                    tint.setAlpha(55)
                    item.setBackground(QBrush(tint))
                else:
                    item.setBackground(QBrush())

        self._apply_order(self._sorted_keys(by_key, mark_by_key))

        self.status.setText(
            "{} open  ·  {} unsaved  ·  {} marked".format(
                len(by_key), unsaved, len(mark_by_key)))
        self._apply_filter()

    def _apply_filter(self, *args):
        needle = self.filter_edit.text().strip().lower()
        marked_only = self.btn_marked.isChecked()
        for row in range(self.list.count()):
            item = self.list.item(row)
            hidden = bool(needle) and needle not in item.text().lower()
            if marked_only and not item.data(MARK_ROLE):
                hidden = True
            item.setHidden(hidden)

    # --------------------------------------------------------- switching

    def activate(self, doc):
        app = Krita.instance()
        try:
            for window in app.windows():
                for view in window.views():
                    vdoc = view.document()
                    if vdoc is not None and vdoc == doc:
                        try:
                            window.activateView(view)
                        except Exception:
                            window.showView(view)
                        window.activate()
                        return
            # Document has no view yet (e.g. opened by a script).
            window = app.activeWindow()
            if window is not None:
                window.addView(doc)
        except Exception:
            pass

    def _item_clicked(self, item):
        self._hide_preview()
        mods = QApplication.keyboardModifiers()
        if mods != Qt.KeyboardModifier.NoModifier:
            return  # Ctrl/Shift-click only changes the selection
        doc = self._doc_for_key(item.data(KEY_ROLE))
        if doc is not None:
            self.activate(doc)

    def step(self, delta):
        """Switch to the next (+1) / previous (-1) document. Steps through
        the color-marked documents if there are any, otherwise all."""
        now = time.monotonic()
        if now - self._last_step < 0.15:
            return
        self._last_step = now

        marked = set()
        for row in range(self.list.count()):
            item = self.list.item(row)
            if item.data(MARK_ROLE):
                marked.add(item.data(KEY_ROLE))
        # "Recently used" re-sorts on every switch, so stepping through the
        # displayed order would bounce between two files; use manual order.
        if self._sort_mode == "used":
            keys = list(self._order)
        else:
            keys = self._row_keys()
        pool = [k for k in keys if k in marked] or keys
        if not pool:
            return
        active = Krita.instance().activeDocument()
        active_key = doc_key(active) if active else None
        if active_key in pool:
            index = (pool.index(active_key) + delta) % len(pool)
        else:
            index = 0 if delta > 0 else len(pool) - 1
        doc = self._doc_for_key(pool[index])
        if doc is not None:
            self.activate(doc)

    def _set_nav_filter(self, enabled):
        app = QApplication.instance()
        if app is None or OpenDocumentsDocker._nav_owner is not self:
            return
        app.removeEventFilter(self)
        if enabled:
            app.installEventFilter(self)

    def _set_nav_enabled(self, enabled):
        write_setting("mouse_nav", "1" if enabled else "0")
        owner = OpenDocumentsDocker._nav_owner
        for docker in set([self, owner]):
            if docker is not None:
                docker._nav_enabled = enabled
        if owner is not None:
            owner._set_nav_filter(enabled)

    # ----------------------------------------------------- hover preview

    def _item_entered(self, item):
        self._hover_key = item.data(KEY_ROLE)
        self._preview.hide()
        self._hover_timer.start()

    def _show_preview(self):
        if not self._hover_key or not self.list.underMouse():
            return
        if QApplication.mouseButtons() != Qt.MouseButton.NoButton:
            return  # dragging
        doc = self._doc_for_key(self._hover_key)
        if doc is not None:
            self._preview.show_for(doc, self.list)

    def _hide_preview(self):
        self._hover_timer.stop()
        self._hover_key = None
        self._preview.hide()

    # ------------------------------------------------- floating-window guard

    def _hook_main(self):
        """Watch Krita's main window for minimize/restore."""
        if self._main is not None:
            return
        parent = self.parentWidget()
        main = parent.window() if parent is not None else None
        if main is None or main is self:
            return
        self._main = main
        main.installEventFilter(self)

    def _main_minimized(self):
        try:
            return self._main is not None and self._main.isMinimized()
        except Exception:
            return False

    def _remember_geometry(self):
        if (self.isFloating() and self.isVisible()
                and not self._main_minimized()
                and time.monotonic() > self._guard_until):
            self._float_geom = self.geometry()

    def _restore_geometry(self, repair=False):
        """Put the floating window back where it was. With repair=True it
        is also re-shown, which resets a window that stopped responding."""
        if not self.isFloating():
            return
        if not repair and not self.isVisible():
            return  # hidden on purpose (e.g. canvas-only mode)
        geom = self._float_geom
        if not repair and (geom is None or self.geometry() == geom):
            return
        self._guard_until = time.monotonic() + 1.0
        self._hide_preview()
        self.hide()
        if geom is not None:
            self.setGeometry(geom)
        self.show()
        self.raise_()

    def _main_restored(self):
        self._guard_until = time.monotonic() + 2.0
        QTimer.singleShot(400, self._restore_geometry)
        QTimer.singleShot(1500, self._restore_geometry)

    def moveEvent(self, event):
        super().moveEvent(event)
        self._remember_geometry()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._remember_geometry()

    def showEvent(self, event):
        super().showEvent(event)
        self._hook_main()

    def eventFilter(self, obj, event):
        try:
            et = event.type()
            if (obj is self._main and obj is not None
                    and et == QEvent.Type.WindowStateChange):
                if not self._main_minimized():
                    self._main_restored()
                return False
            if (et == QEvent.Type.MouseButtonPress
                    or et == QEvent.Type.MouseButtonRelease):
                if (self._nav_enabled
                        and OpenDocumentsDocker._nav_owner is self):
                    button = event.button()
                    back = button == Qt.MouseButton.BackButton
                    if back or button == Qt.MouseButton.ForwardButton:
                        # Leave dialogs and open menus alone (file dialogs
                        # use these buttons themselves).
                        if (QApplication.activeModalWidget() is None and
                                QApplication.activePopupWidget() is None):
                            if et == QEvent.Type.MouseButtonPress:
                                self.step(-1 if back else 1)
                            return True
                if (obj is self.list.viewport()
                        and et == QEvent.Type.MouseButtonPress):
                    self._hide_preview()
            elif obj is self.list:
                if et == QEvent.Type.Resize:
                    QTimer.singleShot(0, self._update_layout)
            elif obj is self.list.viewport():
                if et == QEvent.Type.Leave:
                    self._hide_preview()
                elif et == QEvent.Type.MouseMove:
                    if self.list.itemAt(event.pos()) is None:
                        self._hide_preview()
        except Exception:
            pass
        return False

    def hideEvent(self, event):
        self._hide_preview()
        super().hideEvent(event)

    # ---------------------------------------------------------- sessions

    def _load_sessions(self):
        try:
            data = json.loads(read_setting("sessions", "{}") or "{}")
            if isinstance(data, dict):
                return dict((str(k), [str(p) for p in v])
                            for k, v in data.items() if isinstance(v, list))
        except Exception:
            pass
        return {}

    def _store_sessions(self, sessions):
        write_setting("sessions", json.dumps(sessions))

    def _current_paths(self):
        """Paths of the open documents in list order, and how many open
        documents have no file yet."""
        by_key = dict((doc_key(d), d) for d in self._documents())
        paths, untitled = [], 0
        for key in self._row_keys():
            doc = by_key.get(key)
            if doc is None:
                continue
            path = doc.fileName()
            if path:
                paths.append(path)
            else:
                untitled += 1
        return paths, untitled

    def _session_save(self, name=None):
        paths, untitled = self._current_paths()
        if not paths:
            QMessageBox.information(
                self, DOCKER_TITLE,
                "None of the open documents is saved to a file yet, so "
                "there is nothing to put into a session.")
            return
        if name is None:
            name, ok = QInputDialog.getText(
                self, DOCKER_TITLE, "Session name:")
            name = (name or "").strip()
            if not ok or not name:
                return
        sessions = self._load_sessions()
        sessions[name] = paths
        self._store_sessions(sessions)
        if untitled:
            QMessageBox.information(
                self, DOCKER_TITLE,
                "Session \"{}\" saved with {} files.\n\n{} document(s) "
                "without a file were left out.".format(
                    name, len(paths), untitled))

    def _session_open(self, name):
        paths = self._load_sessions().get(name, [])
        app = Krita.instance()
        window = app.activeWindow()
        already = set(os.path.normcase(d.fileName())
                      for d in self._documents() if d.fileName())
        failed = []
        for path in paths:
            if os.path.normcase(path) in already:
                continue
            if not os.path.isfile(path):
                failed.append(path)
                continue
            try:
                doc = app.openDocument(path)
                if doc is None:
                    failed.append(path)
                elif window is not None:
                    window.addView(doc)
            except Exception:
                failed.append(path)
        self._schedule_refresh()
        if failed:
            QMessageBox.information(
                self, DOCKER_TITLE,
                "Could not open (moved, renamed or deleted?):\n\n" +
                "\n".join(failed))

    def _session_delete(self, name):
        sessions = self._load_sessions()
        if sessions.pop(name, None) is not None:
            self._store_sessions(sessions)

    # -------------------------------------------------------- main menu

    def _build_menu(self):
        menu = self.menu
        menu.clear()

        sort_menu = menu.addMenu("Sort by")
        for mode_id, label in SORT_MODES:
            action = sort_menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(mode_id == self._sort_mode)
            action.triggered.connect(
                lambda checked=False, m=mode_id: self._set_sort(m))

        sessions = self._load_sessions()
        session_menu = menu.addMenu("Sessions")
        action = session_menu.addAction("Save open files as session...")
        action.triggered.connect(lambda checked=False: self._session_save())
        if sessions:
            session_menu.addSeparator()
        for name in sorted(sessions, key=lambda s: s.lower()):
            sub = session_menu.addMenu(
                "{}  ({} files)".format(name, len(sessions[name])))
            sub.addAction("Open").triggered.connect(
                lambda checked=False, n=name: self._session_open(n))
            sub.addAction("Update with open files").triggered.connect(
                lambda checked=False, n=name: self._session_save(n))
            sub.addAction("Delete session").triggered.connect(
                lambda checked=False, n=name: self._session_delete(n))

        menu.addSeparator()
        action = menu.addAction("Fix floating window (restore position)")
        action.setToolTip("Use when the floating window jumped to the "
                          "center or stopped responding")
        action.setEnabled(self.isFloating())
        action.triggered.connect(
            lambda checked=False: self._restore_geometry(repair=True))
        action = menu.addAction(
            "Mouse back/forward buttons switch documents")
        action.setCheckable(True)
        action.setChecked(self._nav_enabled)
        action.triggered.connect(
            lambda checked=False: self._set_nav_enabled(bool(checked)))

    # ------------------------------------------------------ save / close

    def _save_docs(self, docs):
        """Save docs that have a file. Returns the ones that could not be
        saved (never saved to a file, or the save failed)."""
        failed = []
        for doc in docs:
            try:
                if not doc.modified():
                    continue
                if not doc.fileName() or not doc.save():
                    failed.append(doc)
            except Exception:
                failed.append(doc)
        return failed

    def _close_docs(self, docs):
        self._hide_preview()
        for doc in docs:
            try:
                doc.setModified(False)
                doc.close()
            except Exception:
                pass
        self._schedule_refresh()

    def save_selected(self):
        docs = self._selected_docs()
        failed = self._save_docs(docs)
        if failed:
            QMessageBox.information(
                self, DOCKER_TITLE,
                "Not saved (no file yet, or saving failed) - use "
                "File > Save As for:\n\n" +
                "\n".join(doc_title(d) for d in failed))
        self._schedule_refresh()

    def close_selected(self, docs=None):
        if docs is None:
            docs = self._selected_docs()
        if not docs:
            return
        dirty = [d for d in docs if d.modified()]
        keep_open = []
        if dirty:
            SB = QMessageBox.StandardButton
            answer = QMessageBox.question(
                self, DOCKER_TITLE,
                "{} of {} documents have unsaved changes:\n\n{}".format(
                    len(dirty), len(docs),
                    "\n".join(doc_title(d) for d in dirty)),
                SB.Save | SB.Discard | SB.Cancel, SB.Save)
            if answer == SB.Cancel:
                return
            if answer == SB.Save:
                keep_open = self._save_docs(dirty)
        keep_keys = set(doc_key(d) for d in keep_open)
        self._close_docs([d for d in docs if doc_key(d) not in keep_keys])
        if keep_open:
            QMessageBox.information(
                self, DOCKER_TITLE,
                "Left open because they could not be saved (no file yet, "
                "or saving failed):\n\n" +
                "\n".join(doc_title(d) for d in keep_open))

    def discard_selected(self):
        self._close_docs(self._selected_docs())

    # ------------------------------------------------------ context menu

    def _context_menu(self, pos):
        self._hide_preview()
        item = self.list.itemAt(pos)
        if item is None:
            return
        if not item.isSelected():
            self.list.clearSelection()
            item.setSelected(True)
        key = item.data(KEY_ROLE)

        menu = QMenu(self)
        a_switch = menu.addAction("Switch to")
        menu.addSeparator()

        mark_menu = menu.addMenu("Color mark")
        mark_actions = {}
        for name, hex_color in MARK_COLORS:
            swatch = QPixmap(14, 14)
            swatch.fill(QColor(hex_color))
            mark_actions[mark_menu.addAction(QIcon(swatch), name)] = name
        mark_menu.addSeparator()
        mark_actions[mark_menu.addAction("Remove mark")] = None

        menu.addSeparator()
        a_save = menu.addAction("Save selected")
        a_close = menu.addAction("Close selected")
        a_discard = menu.addAction("Close selected without saving")
        menu.addSeparator()
        a_others = menu.addAction("Close all others...")
        a_unmarked = menu.addAction("Close all unmarked...")
        a_copy = menu.addAction("Copy file path")

        chosen = menu.exec(self.list.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        doc = self._doc_for_key(key)
        if chosen in mark_actions:
            self._set_mark(self._selected_docs(), mark_actions[chosen])
        elif chosen == a_switch and doc is not None:
            self.activate(doc)
        elif chosen == a_save:
            self.save_selected()
        elif chosen == a_close:
            self.close_selected()
        elif chosen == a_discard:
            self.discard_selected()
        elif chosen == a_others:
            selected = set(doc_key(d) for d in self._selected_docs())
            self.close_selected(
                [d for d in self._documents()
                 if doc_key(d) not in selected])
        elif chosen == a_unmarked:
            self.close_selected(
                [d for d in self._documents()
                 if not self._mark_of(d, doc_key(d))])
        elif chosen == a_copy and doc is not None:
            QApplication.clipboard().setText(doc.fileName())


def register():
    position = getattr(DockWidgetFactoryBase, "DockRight", None)
    if position is None:  # scoped enum (PyQt6 builds)
        position = DockWidgetFactoryBase.DockPosition.DockRight
    Krita.instance().addDockWidgetFactory(
        DockWidgetFactory(DOCKER_ID, position, OpenDocumentsDocker))

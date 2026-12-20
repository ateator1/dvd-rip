#!/usr/bin/env python3
"""Qt5 frontend for the Disc Studio JSON command-line backend."""
import argparse
import json
from pathlib import Path
import sys
import tempfile

from PyQt5.QtCore import QProcess, QSettings, QTimer, Qt, QUrl
from PyQt5.QtGui import QDesktopServices, QFont, QIcon
from PyQt5.QtWidgets import (
    QApplication, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout,
    QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow,
    QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
    QSplitter, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / "dvd_backend.py"

STYLE = """
QMainWindow, QWidget { background: #f5f4ef; color: #172d34; font-family: 'DejaVu Sans'; font-size: 13px; }
QLabel#brand { font-size: 25px; font-weight: 700; }
QLabel#eyebrow { color: #087d77; font-size: 11px; font-weight: 700; }
QLabel#heading { font-size: 21px; font-weight: 700; }
QLabel#muted { color: #52686e; }
QLabel#summaryTitle { font-size: 17px; font-weight: 600; }
QFrame#card { background: #ffffff; border: 1px solid #dce4e0; border-radius: 12px; }
QFrame#card QLabel { background: transparent; }
QLineEdit, QComboBox, QDoubleSpinBox { background: white; border: 1px solid #b9ccc8; border-radius: 6px; padding: 8px; min-height: 19px; selection-background-color: #087d77; }
QComboBox::drop-down { border: 0px; width: 23px; }
QComboBox QAbstractItemView { background: white; color: #172d34; selection-background-color: #d5eee8; selection-color: #172d34; }
QPushButton { background: white; border: 1px solid #b9ccc8; border-radius: 7px; padding: 9px 14px; font-weight: 600; }
QPushButton:hover { background: #e8f2ee; border-color: #087d77; }
QPushButton:pressed { background: #d5eee8; }
QPushButton#primary { background: #087d77; border-color: #087d77; color: white; }
QPushButton#primary:hover { background: #056761; }
QPushButton:disabled, QPushButton#primary:disabled { color: #73898a; background: #e9ede9; border-color: #d7dfda; }
QPushButton:focus, QLineEdit:focus, QComboBox:focus, QDoubleSpinBox:focus { border: 2px solid #087d77; }
QTabWidget::pane { background: white; border: 1px solid #dce4e0; border-radius: 8px; }
QTabBar::tab { background: #e9eeea; padding: 11px 21px; margin-right: 5px; border-top-left-radius: 7px; border-top-right-radius: 7px; }
QTabBar::tab:selected { color: #087d77; background: white; }
QTableWidget { background: white; alternate-background-color: #f2f7f4; border: 1px solid #dce4e0; border-radius: 5px; gridline-color: #e6ece7; selection-background-color: #d8eee7; selection-color: #172d34; }
QHeaderView::section { background: #edf3ee; color: #52686e; border: 0px; border-bottom: 1px solid #dce4e0; padding: 9px; font-weight: 600; }
QTableWidget::item { padding: 6px; }
QProgressBar { background: #e7eeea; border: 0px; border-radius: 6px; min-height: 12px; text-align: center; }
QProgressBar::chunk { background: #087d77; border-radius: 6px; }
QPlainTextEdit { background: #edf2ee; color: #334c51; border: 1px solid #dce4e0; border-radius: 6px; padding: 6px; font-family: monospace; font-size: 11px; }
QToolTip { background: #172d34; color: white; border: 0; padding: 8px; }
"""


def duration_text(seconds):
    seconds = max(0, int(seconds or 0))
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours:d}:{minutes:02d}:{seconds:02d}"


def label(text, name=None, wrap=False):
    widget = QLabel(text)
    if name:
        widget.setObjectName(name)
    widget.setWordWrap(wrap)
    return widget


def options(combo, entries, preferred=None):
    """Use only the advertised backend values, never a guessed encoder option."""
    combo.clear()
    for entry in entries or []:
        if isinstance(entry, dict):
            combo.addItem(str(entry.get("label", entry.get("id", ""))), entry.get("id"))
    if preferred is not None:
        index = combo.findData(preferred)
        if index >= 0:
            combo.setCurrentIndex(index)


class MainWindow(QMainWindow):
    def __init__(self, autoload=True, settings=None):
        super().__init__()
        self.settings = settings or QSettings("DiscStudio", "DiscStudio")
        self.capabilities = {}
        self.scan_data = {}
        self._title = None
        self._job_kind = None
        self._job_error = False
        self._complete = None
        self._cancel_requested = False
        self._buffer = ""
        self._stderr = ""
        self._received_result = False
        self._config_path = None
        self._startup_queue = []
        self._last_output = None
        self._close_after_job = False
        self._populating = False
        self._active_profile_id = None
        self.process = QProcess(self)
        self.process.readyReadStandardOutput.connect(self._read_stdout)
        self.process.readyReadStandardError.connect(self._read_stderr)
        self.process.finished.connect(self._finished)
        self.process.errorOccurred.connect(self._process_error)
        self.setWindowTitle("Disc Studio · DVD to one movie")
        self.setWindowIcon(QIcon(str(ROOT / "assets" / "disc-studio.png")))
        self.resize(1220, 900)
        self.setMinimumSize(1000, 760)
        self.setStyleSheet(STYLE)
        self._build()
        if autoload:
            self._startup_queue = [("capabilities", ["capabilities", "--json"]), ("devices", ["devices", "--json"])]
            QTimer.singleShot(0, self._next_startup)

    def _build(self):
        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(26, 22, 26, 20)
        outer.setSpacing(18)
        brand_row = QHBoxLayout()
        brand_row.addWidget(label("◉  Disc Studio", "brand"))
        brand_row.addStretch()
        brand_row.addWidget(label("ONE MOVIE. THE RIGHT LANGUAGE.", "eyebrow"))
        outer.addLayout(brand_row)
        split = QSplitter(Qt.Horizontal)
        split.setHandleWidth(18)
        split.setChildrenCollapsible(False)
        outer.addWidget(split, 1)
        sidebar = QWidget()
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(0, 0, 0, 0)
        side.setSpacing(12)
        side.addWidget(label("01  SOURCE", "eyebrow"))
        side.addWidget(label("Find your movie", "heading"))
        side.addWidget(label("Use a DVD, a ripped DVD folder, or an existing video.", "muted", True))
        self.device_combo = QComboBox()
        self.device_combo.setAccessibleName("Detected optical drives")
        self.device_combo.addItem("No optical drives detected", None)
        self.device_combo.activated.connect(self._device_selected)
        side.addWidget(self.device_combo)
        self.source_edit = QLineEdit(str(self.settings.value("source", ROOT / "dvd-rip")))
        self.source_edit.setAccessibleName("Movie source path")
        self.source_edit.setPlaceholderText("DVD device, folder, or movie file")
        self.source_edit.textEdited.connect(self._source_edited)
        side.addWidget(self.source_edit)
        browse_row = QHBoxLayout()
        self.folder_button = QPushButton("Folder…")
        self.file_button = QPushButton("Video…")
        self.folder_button.clicked.connect(self._browse_folder)
        self.file_button.clicked.connect(self._browse_file)
        browse_row.addWidget(self.folder_button)
        browse_row.addWidget(self.file_button)
        side.addLayout(browse_row)
        self.scan_button = QPushButton("Scan source")
        self.scan_button.setObjectName("primary")
        self.scan_button.clicked.connect(self.scan_source)
        side.addWidget(self.scan_button)
        self.refresh_button = QPushButton("Refresh drives")
        self.refresh_button.clicked.connect(lambda: self._start("devices", ["devices", "--json"]))
        side.addWidget(self.refresh_button)
        side.addSpacing(8)
        summary = QFrame()
        summary.setObjectName("card")
        summary_layout = QVBoxLayout(summary)
        summary_layout.setContentsMargins(17, 17, 17, 17)
        summary_layout.addWidget(label("SOURCE DETAILS", "eyebrow"))
        self.disc_label = label("Ready to scan", "summaryTitle", True)
        self.summary_label = label("Scan to identify the movie, chapters, and track languages.", "muted", True)
        summary_layout.addWidget(self.disc_label)
        summary_layout.addWidget(self.summary_label)
        side.addWidget(summary)
        self.warning_label = label("Language labels come from the source metadata. Preview any unidentified track before exporting.", "muted", True)
        side.addWidget(self.warning_label)
        side.addStretch()
        self.open_folder_button = QPushButton("Open output folder")
        self.open_folder_button.setEnabled(False)
        self.open_folder_button.clicked.connect(self._open_output_folder)
        side.addWidget(self.open_folder_button)
        split.addWidget(sidebar)
        workspace = QWidget()
        work = QVBoxLayout(workspace)
        work.setContentsMargins(0, 0, 0, 0)
        work.setSpacing(12)
        work.addWidget(label("02  CHOOSE & EXPORT", "eyebrow"))
        work.addWidget(label("Make it yours", "heading"))
        title_row = QHBoxLayout()
        title_row.addWidget(label("Movie / title"))
        self.title_combo = QComboBox()
        self.title_combo.setAccessibleName("Available DVD titles")
        self.title_combo.currentIndexChanged.connect(self._title_changed)
        title_row.addWidget(self.title_combo, 1)
        work.addLayout(title_row)
        self.tabs = QTabWidget()
        work.addWidget(self.tabs, 1)
        tracks = QWidget()
        track_layout = QVBoxLayout(tracks)
        track_layout.setContentsMargins(18, 18, 18, 18)
        track_layout.setSpacing(12)
        track_layout.addWidget(label("Choose the audio you want to hear", "summaryTitle"))
        track_layout.addWidget(label("Keep one or more tracks. The default plays first on your TV.", "muted", True))
        self.audio_table = self._table(["Keep", "Language", "Format & identification", "Stream"])
        self.audio_table.itemChanged.connect(self._audio_changed)
        self.audio_table.itemSelectionChanged.connect(self._refresh_actions)
        self.audio_table.setMinimumHeight(140)
        track_layout.addWidget(self.audio_table, 2)
        default_row = QHBoxLayout()
        default_row.addWidget(label("Play by default"))
        self.default_audio_combo = QComboBox()
        self.default_audio_combo.setAccessibleName("Default playback audio track")
        default_row.addWidget(self.default_audio_combo, 1)
        track_layout.addLayout(default_row)
        preview_row = QHBoxLayout()
        self.preview_button = QPushButton("▶  Preview highlighted audio")
        self.preview_button.clicked.connect(self.preview_audio)
        self.preview_start = QDoubleSpinBox()
        self.preview_start.setRange(0, 0)
        self.preview_start.setDecimals(0)
        self.preview_start.setSuffix(" sec")
        self.preview_start.setAccessibleName("Preview position in seconds")
        preview_row.addWidget(self.preview_button)
        preview_row.addStretch()
        preview_row.addWidget(label("Start at"))
        preview_row.addWidget(self.preview_start)
        track_layout.addLayout(preview_row)
        track_layout.addWidget(label("Subtitle tracks", "summaryTitle"))
        self.subtitle_note = label("Scan a source to see its subtitles.", "muted", True)
        track_layout.addWidget(self.subtitle_note)
        self.subtitle_table = self._table(["Keep", "Language", "Description", "Stream"])
        self.subtitle_table.setMinimumHeight(100)
        track_layout.addWidget(self.subtitle_table, 1)
        self.tabs.addTab(tracks, "Audio / subtitles")
        export = QWidget()
        export_layout = QVBoxLayout(export)
        export_layout.setContentsMargins(22, 22, 22, 22)
        export_layout.setSpacing(14)
        export_layout.addWidget(label("One file, ready to play", "summaryTitle"))
        self.profile_description = label("Available export formats are detected from your installed tools.", "muted", True)
        export_layout.addWidget(self.profile_description)
        form = QFormLayout()
        form.setSpacing(13)
        self.profile_combo = QComboBox()
        self.profile_combo.currentIndexChanged.connect(self._profile_changed)
        self.resolution_combo = QComboBox()
        self.quality_combo = QComboBox()
        self.preset_combo = QComboBox()
        self.audio_codec_combo = QComboBox()
        self.audio_codec_combo.currentIndexChanged.connect(self._audio_codec_changed)
        self.channels_combo = QComboBox()
        for name, widget in [("Format", self.profile_combo), ("Picture size", self.resolution_combo), ("Quality", self.quality_combo), ("Encoding speed", self.preset_combo), ("Audio format", self.audio_codec_combo), ("Audio channels", self.channels_combo)]:
            widget.setAccessibleName(name)
            form.addRow(name, widget)
        chapter_row = QHBoxLayout()
        self.chapter_start_combo = QComboBox()
        self.chapter_end_combo = QComboBox()
        self.chapter_start_combo.setAccessibleName("First chapter")
        self.chapter_end_combo.setAccessibleName("Last chapter")
        self.chapter_start_combo.currentIndexChanged.connect(self._chapter_start_changed)
        chapter_row.addWidget(self.chapter_start_combo)
        chapter_row.addWidget(label("through"))
        chapter_row.addWidget(self.chapter_end_combo)
        form.addRow("Chapters", chapter_row)
        self.output_edit = QLineEdit(str(self.settings.value("output", ROOT / "movie.mkv")))
        self.output_edit.setAccessibleName("Output movie file")
        self.output_edit.textChanged.connect(self._refresh_actions)
        self.output_browse_button = QPushButton("Save as…")
        self.output_browse_button.clicked.connect(self._browse_output)
        output_row = QHBoxLayout()
        output_row.addWidget(self.output_edit, 1)
        output_row.addWidget(self.output_browse_button)
        form.addRow("Save movie to", output_row)
        export_layout.addLayout(form)
        export_layout.addWidget(label("Existing files are never overwritten. Original quality keeps the source picture; H.264 creates a smaller, widely compatible movie.", "muted", True))
        export_layout.addStretch()
        self.tabs.addTab(export, "Movie file")
        split.addWidget(workspace)
        split.setSizes([290, 870])
        status_card = QFrame()
        status_card.setObjectName("card")
        status_layout = QVBoxLayout(status_card)
        status_layout.setContentsMargins(17, 13, 17, 13)
        status_line = QHBoxLayout()
        self.status_label = label("Ready · scan a source to begin", "summaryTitle")
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel_job)
        self.export_button = QPushButton("Create movie")
        self.export_button.setObjectName("primary")
        self.export_button.setEnabled(False)
        self.export_button.clicked.connect(self.export_movie)
        status_line.addWidget(self.status_label, 1)
        status_line.addWidget(self.cancel_button)
        status_line.addWidget(self.export_button)
        status_layout.addLayout(status_line)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        status_layout.addWidget(self.progress)
        self.log_toggle = QPushButton("Show activity log")
        self.log_toggle.setFlat(True)
        self.log_toggle.clicked.connect(self._toggle_log)
        status_layout.addWidget(self.log_toggle, 0, Qt.AlignLeft)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(3000)
        self.log.setMaximumHeight(130)
        self.log.hide()
        status_layout.addWidget(self.log)
        outer.addWidget(status_card)
        self._refresh_actions()

    @staticmethod
    def _table(headers):
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.verticalHeader().hide()
        table.setAlternatingRowColors(True)
        table.setSelectionBehavior(QTableWidget.SelectRows)
        table.setSelectionMode(QTableWidget.SingleSelection)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        return table

    def _toggle_log(self):
        self.log.setVisible(not self.log.isVisible())
        self.log_toggle.setText("Hide activity log" if self.log.isVisible() else "Show activity log")

    def _source_edited(self):
        self.scan_data = {}
        self._title = None
        self.title_combo.clear()
        self.audio_table.setRowCount(0)
        self.subtitle_table.setRowCount(0)
        self.default_audio_combo.clear()
        self.status_label.setText("Source changed · scan to load its options")
        self._refresh_actions()

    def _device_selected(self, index):
        source = self.device_combo.itemData(index)
        if source:
            self.source_edit.setText(source)
            self._source_edited()

    def _browse_folder(self):
        source = QFileDialog.getExistingDirectory(self, "Choose DVD folder", str(ROOT))
        if source:
            self.source_edit.setText(source)
            self._source_edited()

    def _browse_file(self):
        source, _ = QFileDialog.getOpenFileName(self, "Choose movie file", str(ROOT), "Video files (*.mkv *.mp4 *.vob *.mpg *.mpeg *.avi *.mov *.ts);;All files (*)")
        if source:
            self.source_edit.setText(source)
            self._source_edited()

    def _browse_output(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save movie", self.output_edit.text(), "Movie files (*.mkv *.mp4)")
        if path:
            self.output_edit.setText(path)

    def _next_startup(self):
        if self._startup_queue and not self._job_kind:
            kind, args = self._startup_queue.pop(0)
            self._start(kind, args)

    def _start(self, kind, args):
        if self._job_kind:
            return False
        self._job_kind = kind
        self._job_error = False
        self._complete = None
        self._cancel_requested = False
        self._buffer = ""
        self._stderr = ""
        self._received_result = False
        self.progress.setRange(0, 0)
        self.status_label.setText({"scan": "Scanning source…", "run": "Creating movie…", "preview": "Preparing audio preview…", "devices": "Detecting DVD drives…", "capabilities": "Checking available export formats…"}.get(kind, "Working…"))
        self._refresh_actions()
        self.process.setProgram(sys.executable)
        self.process.setArguments([str(BACKEND), *args])
        self.process.start()
        return True

    def scan_source(self):
        source = self.source_edit.text().strip()
        if not source:
            self.status_label.setText("Choose a DVD, folder, or video file first")
            return
        self.settings.setValue("source", source)
        self.scan_data = {}
        self._title = None
        self.title_combo.clear()
        self.audio_table.setRowCount(0)
        self.subtitle_table.setRowCount(0)
        self.default_audio_combo.clear()
        self._start("scan", ["scan", source, "--json"])

    def apply_capabilities(self, data):
        self.capabilities = data
        self.profile_combo.blockSignals(True)
        options(self.profile_combo, data.get("profiles", []), data.get("default_profile", "original-mkv"))
        self.profile_combo.blockSignals(False)
        self._profile_changed()
        self._refresh_actions()

    def apply_devices(self, data):
        self.device_combo.clear()
        devices = data.get("devices", [])
        for device in devices:
            path = device.get("path", "")
            description = device.get("label") or path
            if not device.get("readable", True):
                description += " · not accessible"
            self.device_combo.addItem(f"{description} ({path})", device.get("scan_path") or path)
        if not devices:
            self.device_combo.addItem("No optical drives detected", None)

    def apply_scan(self, data):
        self.scan_data = data
        self._populating = True
        self.title_combo.clear()
        titles = data.get("titles", [])
        for title in titles:
            suffix = " · unavailable" if not title.get("supported", True) else ""
            self.title_combo.addItem(f"{title.get('name', 'Title')} · {duration_text(title.get('duration'))}{suffix}", title.get("id"))
        self._populating = False
        self.disc_label.setText(str(data.get("label") or Path(data.get("source", "Movie")).name))
        warnings = data.get("warnings", [])
        self.warning_label.setText("\n\n".join(warnings) if warnings else "Language labels come from the source metadata. Preview an unidentified track before exporting.")
        # Longest actual title is the useful default, without guessing its audio.
        if titles:
            candidates = [n for n, title in enumerate(titles) if title.get("supported", True)] or list(range(len(titles)))
            index = next((n for n in candidates if titles[n].get("id") == data.get("main_title")), max(candidates, key=lambda n: titles[n].get("duration", 0)))
            self.title_combo.setCurrentIndex(index)
            self._title_changed()
        else:
            self._title = None
            self.summary_label.setText("No playable titles found.")
        self._refresh_actions()

    def _title_changed(self, _index=None):
        if self._populating:
            return
        title_id = self.title_combo.currentData()
        self._title = next((t for t in self.scan_data.get("titles", []) if t.get("id") == title_id), None)
        self._populating = True
        self.audio_table.setRowCount(0)
        self.subtitle_table.setRowCount(0)
        self.chapter_start_combo.clear()
        self.chapter_end_combo.clear()
        self.resolution_combo.clear()
        if self._title:
            title = self._title
            warnings = list(self.scan_data.get("warnings", [])) + list(title.get("warnings", []))
            self.warning_label.setText("\n\n".join(warnings) if warnings else "Language labels come from the source metadata. Preview an unidentified track before exporting.")
            self.summary_label.setText(f"{duration_text(title.get('duration'))}  ·  {title.get('width', '?')} × {title.get('height', '?')}\n{len(title.get('chapters', []))} chapters\n{len(title.get('audio', []))} audio tracks · {len(title.get('subtitles', []))} subtitles")
            self._fill_tracks(self.audio_table, title.get("audio", []), audio=True)
            self._fill_tracks(self.subtitle_table, title.get("subtitles", []), audio=False)
            for chapter in title.get("chapters", []):
                number = chapter.get("number")
                text = f"{number} · {duration_text(chapter.get('start'))}"
                self.chapter_start_combo.addItem(text, number)
                self.chapter_end_combo.addItem(text, number)
            self.chapter_end_combo.setCurrentIndex(self.chapter_end_combo.count() - 1)
            options(self.resolution_combo, title.get("resolutions", []), "original")
            self.preview_start.setMaximum(max(0, float(title.get("duration", 0)) - 1))
            self.preview_start.setValue(min(60, self.preview_start.maximum()))
        self._populating = False
        self._audio_changed()
        self._profile_changed()
        if self.audio_table.rowCount():
            checked = next((r for r in range(self.audio_table.rowCount()) if self.audio_table.item(r, 0).checkState() == Qt.Checked), 0)
            self.audio_table.selectRow(checked)
        self._refresh_actions()

    def _fill_tracks(self, table, tracks, audio):
        table.setRowCount(len(tracks))
        for row, track in enumerate(tracks):
            keep = QTableWidgetItem()
            keep.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
            if not audio and not track.get("exportable", True):
                keep.setFlags(Qt.ItemIsSelectable)
                keep.setToolTip(track.get("unavailable_reason", "This subtitle track cannot be exported."))
            keep.setData(Qt.UserRole, track.get("id"))
            keep.setCheckState(Qt.Checked if audio and track.get("default") and track.get("identified", False) else Qt.Unchecked)
            table.setItem(row, 0, keep)
            language = track.get("language") or "Unidentified — preview to confirm"
            table.setItem(row, 1, QTableWidgetItem(str(language)))
            codec = str(track.get("codec", "")).upper()
            channels = track.get("channels")
            channel_text = f"{channels} channels" if channels else ""
            details = [str(v) for v in [track.get("language_code"), codec, channel_text, track.get("language_source"), track.get("description")] if v]
            item = QTableWidgetItem(" · ".join(details))
            item.setToolTip((track.get("unavailable_reason", "") + "\n" + json.dumps(track, ensure_ascii=False, indent=2)).strip())
            table.setItem(row, 2, item)
            table.setItem(row, 3, QTableWidgetItem(str(track.get("id", ""))))
            table.setRowHeight(row, 44)

    def selected_audio(self):
        return [self.audio_table.item(row, 0).data(Qt.UserRole) for row in range(self.audio_table.rowCount()) if self.audio_table.item(row, 0).checkState() == Qt.Checked]

    def _audio_changed(self, _item=None):
        if self._populating:
            return
        previous = self.default_audio_combo.currentData()
        selected = self.selected_audio()
        self.default_audio_combo.clear()
        for track in (self._title or {}).get("audio", []):
            if track.get("id") in selected:
                self.default_audio_combo.addItem(f"{track.get('language') or 'Unidentified'} · {track.get('id')}", track.get("id"))
        index = self.default_audio_combo.findData(previous)
        if index >= 0:
            self.default_audio_combo.setCurrentIndex(index)
        self._update_audio_formats()
        self._audio_codec_changed()
        self._refresh_actions()

    def _update_audio_formats(self):
        previous = self.audio_codec_combo.currentData()
        selected = self.selected_audio()
        entries = self._profile().get("audio_codecs", [])
        if any(track.get("codec", "unknown") in ("pcm_dvd", "sdds", "unknown", "") for track in (self._title or {}).get("audio", []) if track.get("id") in selected):
            entries = [entry for entry in entries if entry.get("id") != "copy"]
        options(self.audio_codec_combo, entries, previous)

    def _audio_codec_changed(self, _index=None):
        selected = self.selected_audio()
        previous = self.channels_combo.currentData()
        allow_stereo = self.audio_codec_combo.currentData() != "copy" and any(t.get("channels", 0) > 2 for t in (self._title or {}).get("audio", []) if t.get("id") in selected)
        entries = [entry for entry in self.capabilities.get("channel_options", []) if entry.get("id") == "original" or (entry.get("id") == "stereo" and allow_stereo)]
        options(self.channels_combo, entries if selected else [], previous or self._profile().get("default_channels", "original"))

    def _profile(self):
        return next((p for p in self.capabilities.get("profiles", []) if p.get("id") == self.profile_combo.currentData()), {})

    def _profile_changed(self, _index=None):
        profile = self._profile()
        profile_changed = profile.get("id") != self._active_profile_id
        self._active_profile_id = profile.get("id")
        self.profile_description.setText(profile.get("description", "No export profile available. Check the activity log for missing tools."))
        options(self.quality_combo, profile.get("quality_values", []), profile.get("default_quality", 20))
        options(self.preset_combo, profile.get("presets", []), profile.get("default_preset", "medium"))
        self._update_audio_formats()
        self.quality_combo.setPlaceholderText("Not used with original quality")
        self.preset_combo.setPlaceholderText("Not used with original quality")
        self._audio_codec_changed()
        if profile_changed:
            channel_index = self.channels_combo.findData(profile.get("default_channels", "original"))
            if channel_index >= 0:
                self.channels_combo.setCurrentIndex(channel_index)
        resolution = self.resolution_combo.currentData()
        resolutions = (self._title or {}).get("resolutions", [])
        if profile.get("video_codec") == "copy" or profile.get("id") == "original-mkv":
            resolutions = [entry for entry in resolutions if entry.get("id") == "original"]
        options(self.resolution_combo, resolutions, resolution or "original")
        has_subtitles = bool((self._title or {}).get("subtitles"))
        can_subtitles = bool(profile.get("subtitle_copy"))
        self.subtitle_table.setEnabled(can_subtitles and not self._job_kind)
        if not can_subtitles:
            for row in range(self.subtitle_table.rowCount()):
                self.subtitle_table.item(row, 0).setCheckState(Qt.Unchecked)
        exportable_subtitles = any(track.get("exportable", True) for track in (self._title or {}).get("subtitles", []))
        subtitle_warning = (self._title or {}).get("subtitle_warning", "")
        if can_subtitles and has_subtitles and not exportable_subtitles:
            self.subtitle_note.setText("DVD subtitles are listed for identification. Their export is not supported yet.")
        elif can_subtitles and has_subtitles:
            self.subtitle_note.setText("Select subtitle tracks to keep in the MKV." + (" " + subtitle_warning if subtitle_warning else ""))
        elif can_subtitles:
            self.subtitle_note.setText("No subtitle tracks are present in this title.")
        else:
            self.subtitle_note.setText("This MP4 profile does not include subtitles.")
        extension = profile.get("extension")
        if extension and self.output_edit.text():
            self.output_edit.setText(str(Path(self.output_edit.text()).with_suffix("." + extension.lstrip("."))))
        self._refresh_actions()

    def _chapter_start_changed(self, _index=None):
        start = self.chapter_start_combo.currentData()
        end = self.chapter_end_combo.currentData()
        if start is not None and end is not None and end < start:
            self.chapter_end_combo.setCurrentIndex(self.chapter_end_combo.findData(start))

    def _refresh_actions(self):
        busy = bool(self._job_kind)
        for widget in [self.device_combo, self.source_edit, self.folder_button, self.file_button, self.scan_button, self.refresh_button, self.title_combo, self.tabs]:
            widget.setEnabled(not busy)
        self.cancel_button.setEnabled(busy and self._job_kind in ("scan", "run", "preview") and not self._cancel_requested)
        self.export_button.setEnabled(not busy and bool(self._title) and self._title.get("supported", True) and bool(self.selected_audio()) and bool(self._profile()) and bool(self.audio_codec_combo.currentData()) and bool(self.output_edit.text().strip()))
        self.preview_button.setEnabled(not busy and bool(self._title) and self._title.get("supported", True) and self.audio_table.currentRow() >= 0 and bool(self.capabilities.get("preview_available")))
        self.quality_combo.setEnabled(bool(self.quality_combo.count()))
        self.preset_combo.setEnabled(bool(self.preset_combo.count()))
        if not busy:
            self.subtitle_table.setEnabled(bool(self._profile().get("subtitle_copy")))

    def build_config(self, preview=False):
        if not self._title:
            raise ValueError("Scan and choose a movie title first.")
        if not self._title.get("supported", True):
            raise ValueError("This title uses unsupported DVD navigation. Choose another available title.")
        selected = self.selected_audio()
        if not preview and not selected:
            raise ValueError("Select at least one audio track to keep.")
        row = self.audio_table.currentRow()
        preview_id = self.audio_table.item(row, 0).data(Qt.UserRole) if row >= 0 else None
        if preview and preview_id is None:
            raise ValueError("Highlight an audio track to preview.")
        subs = [self.subtitle_table.item(r, 0).data(Qt.UserRole) for r in range(self.subtitle_table.rowCount()) if self.subtitle_table.item(r, 0).checkState() == Qt.Checked and bool(self.subtitle_table.item(r, 0).flags() & Qt.ItemIsEnabled)] if self._profile().get("subtitle_copy") else []
        start = self.chapter_start_combo.currentData() or 1
        end = self.chapter_end_combo.currentData() or start
        if end < start:
            raise ValueError("The last chapter must come after the first chapter.")
        return {"source": self.scan_data.get("source", self.source_edit.text().strip()), "source_fingerprint": self.scan_data.get("fingerprint"), "title": self._title["id"], "audio": selected, "default_audio": self.default_audio_combo.currentData(), "subtitles": subs, "profile": self.profile_combo.currentData(), "output": self.output_edit.text().strip(), "chapter_start": start, "chapter_end": end, "quality": self.quality_combo.currentData(), "preset": self.preset_combo.currentData(), "audio_codec": self.audio_codec_combo.currentData(), "channels": self.channels_combo.currentData() or "original", "resolution": self.resolution_combo.currentData() or "original", "preview_audio": preview_id, "preview_start": self.preview_start.value()}

    def _configured_job(self, preview=False):
        if self._job_kind:
            return
        try:
            config = self.build_config(preview)
            if not preview and not config["output"]:
                raise ValueError("Choose where to save the movie.")
            if not preview and Path(config["output"]).exists():
                raise ValueError("That output file already exists. Choose a new filename; existing movies are never overwritten.")
            with tempfile.NamedTemporaryFile(mode="w", suffix=".json", prefix="disc-studio-", delete=False, encoding="utf-8") as handle:
                json.dump(config, handle)
                self._config_path = handle.name
            self.settings.setValue("output", self.output_edit.text())
            kind = "preview" if preview else "run"
            self._start(kind, [kind, "--config", self._config_path, "--json"])
        except (ValueError, OSError) as exc:
            self.status_label.setText(str(exc))
            self.log.appendPlainText(str(exc))

    def export_movie(self):
        self._configured_job(False)

    def preview_audio(self):
        self._configured_job(True)

    def cancel_job(self):
        if not self._job_kind:
            return
        self._cancel_requested = True
        self.status_label.setText("Cancelling… waiting for safe cleanup")
        self.cancel_button.setEnabled(False)
        self.process.terminate()
        # Backend handles SIGTERM and terminates its own media subprocess.
        QTimer.singleShot(10000, self._kill_if_cancelled)

    def _kill_if_cancelled(self):
        if self._cancel_requested and self.process.state() != QProcess.NotRunning:
            self.process.kill()

    def _read_stdout(self):
        self._buffer += bytes(self.process.readAllStandardOutput()).decode("utf-8", "replace")
        if self._job_kind in ("scan", "capabilities", "devices"):
            return  # One-shot commands may return pretty-printed JSON.
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            self._consume_line(line)

    def _consume_line(self, line):
        if not line.strip():
            return
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            self.log.appendPlainText(line)
            return
        if not isinstance(data, dict):
            self.log.appendPlainText(line)
            return
        event = data.get("event")
        if event:
            self._handle_event(data)
        elif self._job_kind == "scan" and isinstance(data.get("titles"), list):
            self._received_result = True
            self.apply_scan(data)
        elif self._job_kind == "capabilities" and isinstance(data.get("profiles"), list):
            self._received_result = True
            self.apply_capabilities(data)
        elif self._job_kind == "devices" and isinstance(data.get("devices"), list):
            self._received_result = True
            self.apply_devices(data)

    def _read_stderr(self):
        text = bytes(self.process.readAllStandardError()).decode("utf-8", "replace")
        self._stderr += text
        if text.strip():
            self.log.appendPlainText(text.strip())

    def _handle_event(self, event):
        kind = event.get("event")
        message = str(event.get("message", ""))
        if kind == "progress":
            percent = event.get("percent")
            if isinstance(percent, (int, float)):
                self.progress.setRange(0, 100)
                self.progress.setValue(max(0, min(100, int(percent))))
            self.status_label.setText(message or str(event.get("phase", "Working…")))
        elif kind == "error":
            self._job_error = True
            self.status_label.setText(message or "The operation failed")
            self.log.appendPlainText("ERROR: " + message)
        elif kind == "cancelled":
            self._cancel_requested = True
            self.status_label.setText(message or "Cancelled")
        elif kind == "complete":
            # Completion is provisional until the backend exits successfully.
            self._complete = event
        elif message:
            self.log.appendPlainText(message)

    def _process_error(self, error):
        if error == QProcess.FailedToStart:
            self._job_error = True
            self._stderr += self.process.errorString()
            self._finished(-1, QProcess.CrashExit)

    def _finished(self, exit_code, exit_status):
        kind = self._job_kind
        if not kind:
            return
        self._read_stdout()
        self._read_stderr()
        if self._buffer.strip():
            self._consume_line(self._buffer)
            self._buffer = ""
        cancelled = self._cancel_requested
        success = exit_code == 0 and exit_status == QProcess.NormalExit and not self._job_error and not cancelled
        if kind in ("run", "preview") and not self._complete:
            success = False
        if success and kind in ("scan", "capabilities", "devices") and not self._received_result:
            success = False
            self._stderr += "Backend returned no valid result. Open the activity log for details."
        self.progress.setRange(0, 100)
        if cancelled:
            self.status_label.setText("Cancelled · no completed movie was reported")
            self.progress.setValue(0)
        elif success:
            if kind in ("run", "preview"):
                output = self._complete.get("output")
                if not output or not Path(output).is_file():
                    success = False
                    self.status_label.setText("Failed · backend did not produce an output file")
                elif kind == "preview":
                    self.status_label.setText("Preview ready · opening your video player")
                    QDesktopServices.openUrl(QUrl.fromLocalFile(output))
                else:
                    self._last_output = output
                    self.open_folder_button.setEnabled(True)
                    self.status_label.setText("Movie ready · " + Path(output).name)
                    self.progress.setValue(100)
            elif kind == "scan":
                self.status_label.setText("Source scanned · choose audio and export settings" if self._title else "No playable titles found")
                self.progress.setValue(0)
            else:
                self.status_label.setText("Ready · scan a source to begin")
                self.progress.setValue(0)
        else:
            if not self._job_error:
                detail = self._stderr.strip().splitlines()
                self.status_label.setText("Failed · " + (detail[-1] if detail else f"backend exited with code {exit_code}"))
            self.log.show()
            self.log_toggle.setText("Hide activity log")
            self.progress.setValue(0)
        self._job_kind = None
        self._complete = None
        self._cleanup_config()
        self._refresh_actions()
        if self._close_after_job:
            QTimer.singleShot(0, self.close)
        elif self._startup_queue:
            QTimer.singleShot(0, self._next_startup)

    def _cleanup_config(self):
        if self._config_path:
            try:
                Path(self._config_path).unlink(missing_ok=True)
            except OSError as exc:
                self.log.appendPlainText(f"Could not remove temporary configuration: {exc}")
            self._config_path = None

    def _open_output_folder(self):
        if self._last_output:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(self._last_output).parent)))

    def closeEvent(self, event):
        if self._job_kind:
            answer = QMessageBox.question(self, "Cancel current operation?", "A scan or export is still running. Cancel it and close Disc Studio?", QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer == QMessageBox.Yes:
                self._close_after_job = True
                self._startup_queue.clear()
                self.cancel_job()
            event.ignore()
            return
        self.settings.setValue("source", self.source_edit.text())
        self.settings.setValue("output", self.output_edit.text())
        self._cleanup_config()
        event.accept()


def main():
    parser = argparse.ArgumentParser(description="Disc Studio Qt5 DVD frontend")
    parser.add_argument("--screenshot", metavar="PATH", help="Capture the initial window, then exit (for UI verification)")
    args = parser.parse_args()
    app = QApplication(sys.argv[:1])
    app.setApplicationName("disc-studio")
    app.setApplicationDisplayName("Disc Studio")
    app.setOrganizationName("DiscStudio")
    app.setDesktopFileName("disc-studio")
    app.setWindowIcon(QIcon(str(ROOT / "assets" / "disc-studio.png")))
    app.setFont(QFont("DejaVu Sans", 10))
    window = MainWindow(autoload=not bool(args.screenshot))
    window.show()
    if args.screenshot:
        def capture():
            window.grab().save(args.screenshot)
            app.quit()
        QTimer.singleShot(200, capture)
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())

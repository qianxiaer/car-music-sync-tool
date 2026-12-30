#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import os
import re
import sys
import json
import time
import uuid
import queue
import random
import threading
import traceback
import subprocess
from datetime import datetime

# 修复 PyInstaller --onefile 打包后 Qt6Multimedia 的 ffmpeg 插件找不到 PyQt6/Qt6/bin 下 avcodec/avformat 等 DLL 导致无声的问题
if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
    import ctypes
    _qt_bin = os.path.join(sys._MEIPASS, "PyQt6", "Qt6", "bin")
    if os.path.isdir(_qt_bin):
        os.environ["PATH"] = _qt_bin + os.pathsep + os.environ.get("PATH", "")
        if hasattr(os, "add_dll_directory"):
            try:
                os.add_dll_directory(_qt_bin)
            except Exception:
                pass
        try:
            _bin_files = sorted(os.listdir(_qt_bin))
        except Exception:
            _bin_files = []
        for _prefix in ("avutil-", "swresample-", "swscale-", "avcodec-", "avformat-"):
            for _dll_name in _bin_files:
                if _dll_name.lower().startswith(_prefix) and _dll_name.lower().endswith(".dll"):
                    _dll_path = os.path.join(_qt_bin, _dll_name)
                    try:
                        ctypes.WinDLL(_dll_path)
                    except Exception:
                        pass
    _qt_plugins = os.path.join(sys._MEIPASS, "PyQt6", "Qt6", "plugins")
    if os.path.isdir(_qt_plugins):
        os.environ["QT_PLUGIN_PATH"] = _qt_plugins
os.environ.setdefault("QT_MEDIA_BACKEND", "ffmpeg")

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QTableWidget, QTableWidgetItem,
    QStackedWidget, QHeaderView, QProgressBar, QTextEdit, QPlainTextEdit,
    QComboBox, QMessageBox, QFrame, QAbstractItemView, QFileDialog,
    QCheckBox, QSystemTrayIcon, QMenu, QGridLayout, QDialog, QSplitter
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QTimer, QSize, QEvent, QUrl
from PyQt6.QtGui import QFont, QColor, QIcon, QPixmap, QPainter, QKeySequence, QShortcut, QAction, QDesktopServices
from PyQt6.QtNetwork import QLocalServer, QLocalSocket

import app_paths
import app_updater
import music_api
import usb_manager
import id3_helper
import server_sync
import daily_recommend
from hotkey_manager import GlobalHotkeyManager
from ui_theme import make_icon, build_app_stylesheet
from player_bar import MusicPlayerBar, LyricDrawerPanel
from taskbar_widget import TaskbarMiniPlayer

APP_VERSION = app_updater.APP_VERSION
SINGLE_INSTANCE_KEY = "CarMusicManager_SingleInstance_v2"

PAGE_LIBRARY = 0
PAGE_FAVORITES = 1
PAGE_DAILY = 2
PAGE_SEARCH = 3
PAGE_SERVER = 4
PAGE_USB = 5


def get_config_dir():
    return app_paths.get_data_dir()


def get_config_path():
    return os.path.join(get_config_dir(), "config.json")


def get_pending_cloud_path():
    return os.path.join(get_config_dir(), "pending_cloud_tasks.json")


def load_config():
    cfg_path = get_config_path()
    defaults = {
        "library_dir": app_paths.get_default_library_dir(),
        "preview_cache_dir": "",
        "usb_use_subfolder": True,
        "usb_subfolder_name": app_paths.DEFAULT_USB_SUBFOLDER,
        "player_volume": 70,
        "player_mode": "shuffle",
        "fast_delete": False,
        "skip_favorites_in_library": True,
        "show_lyric_drawer": True,
        "show_taskbar_player": True,
        "auto_check_update": True,
        "last_song_id": None,
        "last_song_file": "",
        "window_geometry": None,
        "window_maximized": False,
        "server": {
            "host": "",
            "port": 22,
            "user": "root",
            "password": "",
            "remote_dir": app_paths.DEFAULT_REMOTE_DIR,
            "auto_upload": True,
            "auto_delete": True,
        },
        "sources": {
            "enabled": ["qq", "kuwo", "163"],
            "qq_cookie": "",
            "quality": "320",
            "ffmpeg_path": "",
        },
    }
    if os.path.exists(cfg_path):
        try:
            with open(cfg_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    srv = defaults["server"].copy()
                    if isinstance(data.get("server"), dict):
                        srv.update(data["server"])
                    srcs = defaults["sources"].copy()
                    if isinstance(data.get("sources"), dict):
                        srcs.update(data["sources"])
                    defaults.update(data)
                    defaults["server"] = srv
                    defaults["sources"] = srcs
        except Exception:
            pass
    return defaults


def save_config(cfg):
    try:
        music_api.atomic_write_json(get_config_path(), cfg)
    except Exception:
        pass


def create_app_icon():
    """优先加载内置高清黑胶霓虹图标资源，缺失时兜底绘制矢量风格图标"""
    search_roots = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        search_roots.append(sys._MEIPASS)
    search_roots.append(os.path.dirname(os.path.abspath(__file__)))

    for root in search_roots:
        for fname in ("app_icon.ico", "app_icon.png"):
            p = os.path.join(root, fname)
            if os.path.exists(p):
                icon = QIcon(p)
                if not icon.isNull():
                    return icon

    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor("#0284c7"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawRoundedRect(2, 2, 60, 60, 14, 14)
    painter.setPen(QColor("#ffffff"))
    painter.setFont(QFont("Segoe UI Symbol", 30, QFont.Weight.Bold))
    painter.drawText(pix.rect(), Qt.AlignmentFlag.AlignCenter, "♫")
    painter.end()
    return QIcon(pix)


def format_duration_sec(sec):
    try:
        s = max(0, int(sec or 0))
    except Exception:
        s = 0
    return f"{s // 60:02d}:{s % 60:02d}"


# ----------------- QThread Workers ----------------- #


class SearchWorker(QThread):
    finished = pyqtSignal(list)
    error = pyqtSignal(str)

    def __init__(self, keyword, sources=None):
        super().__init__()
        self.keyword = keyword
        self.sources = list(sources) if sources else None

    def run(self):
        try:
            results = music_api.search_songs(self.keyword, limit=30, sources=self.sources)
            self.finished.emit(results)
        except Exception as e:
            self.error.emit(str(e))


class DownloadWorker(QThread):
    log_signal = pyqtSignal(str)
    progress_signal = pyqtSignal(int, int)
    song_downloaded = pyqtSignal(dict)
    finished = pyqtSignal(int, int, int, bool)

    def __init__(self, songs_to_download, library_dir):
        super().__init__()
        self.songs = songs_to_download
        self.library_dir = library_dir
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        success = 0
        skipped = 0
        failed = 0
        total = len(self.songs)

        try:
            for idx, s in enumerate(self.songs, 1):
                if self._cancelled:
                    break
                self.progress_signal.emit(idx, total)
                title = s.get("title", "")
                artist = s.get("artist", "")
                self.log_signal.emit(f"[{idx}/{total}] 正在处理: {artist} - {title}...")
                try:
                    ok, msg, record = music_api.download_song(
                        s, self.library_dir, progress_cb=self.log_signal.emit, skip_duplicate=True, return_record=True
                    )
                except Exception as e:
                    ok, msg, record = False, f"下载异常: {e}", None

                if ok:
                    success += 1
                    self.log_signal.emit(f"  ✓ 成功下载并内嵌 ID3 封面歌词: {msg}")
                    if record:
                        self.song_downloaded.emit(record)
                elif "已存在" in msg:
                    skipped += 1
                    self.log_signal.emit(f"  ○ 已跳过: {msg}")
                else:
                    failed += 1
                    self.log_signal.emit(f"  ✗ 未下载: {msg}")
                time.sleep(0.55)
        except Exception as e:
            failed += max(0, total - success - skipped - failed)
            self.log_signal.emit(f"  ✗ 下载线程异常中断: {e}")

        self.finished.emit(success, skipped, failed, self._cancelled)


class BatchEmbedWorker(QThread):
    progress_signal = pyqtSignal(str, int)
    finished = pyqtSignal(dict)

    def __init__(self, library_dir, force=False):
        super().__init__()
        self.library_dir = library_dir
        self.force = force
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        try:
            res = id3_helper.batch_embed_library(
                self.library_dir,
                progress_cb=self.progress_signal.emit,
                cancel_check=lambda: self._cancelled,
                force=self.force,
            )
        except Exception:
            res = {"total": 0, "updated": 0, "skipped": 0, "failed": 0, "cancelled": self._cancelled}
        self.finished.emit(res)


class UsbSyncWorker(QThread):
    progress_signal = pyqtSignal(str, int)
    finished = pyqtSignal(bool, str)

    def __init__(self, src_dir, dst_dir, diff_info):
        super().__init__()
        self.src_dir = src_dir
        self.dst_dir = dst_dir
        self.diff_info = diff_info
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        try:
            ok, msg = usb_manager.sync_to_usb(
                self.src_dir,
                self.dst_dir,
                self.diff_info,
                progress_cb=self.progress_signal.emit,
                cancel_check=lambda: self._cancelled,
            )
        except Exception as e:
            ok, msg = False, f"U 盘同步异常: {e}"
        self.finished.emit(ok, msg)


class ServerTestWorker(QThread):
    finished = pyqtSignal(bool, str)

    def __init__(self, server_cfg):
        super().__init__()
        self.server_cfg = dict(server_cfg)

    def run(self):
        try:
            ok, msg = server_sync.test_connection(self.server_cfg)
        except Exception as e:
            ok, msg = False, f"连接测试异常: {e}"
        self.finished.emit(ok, msg)


class ServerMirrorWorker(QThread):
    progress_signal = pyqtSignal(str, int)
    finished = pyqtSignal(bool, str, dict)

    def __init__(self, server_cfg, library_dir, delete_remote_extra=True):
        super().__init__()
        self.server_cfg = dict(server_cfg)
        self.library_dir = library_dir
        self.delete_remote_extra = delete_remote_extra
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        try:
            ok, msg, stats = server_sync.mirror_sync_to_server(
                self.server_cfg,
                self.library_dir,
                delete_remote_extra=self.delete_remote_extra,
                progress_cb=self.progress_signal.emit,
                cancel_check=lambda: self._cancelled,
            )
        except Exception as e:
            ok, msg, stats = False, f"服务器镜像同步异常: {e}", {}
        self.finished.emit(ok, msg, stats)


class PreviewWorker(QThread):
    """在线搜歌/每日推荐音频异步解析与本地缓存线程"""

    finished = pyqtSignal(bool, dict, str, str)  # ok, song_item, url_or_path, label_or_reason

    def __init__(self, song_item, cache_local=True, force_refresh=False):
        super().__init__()
        self.song_item = dict(song_item)
        self.cache_local = bool(cache_local)
        self.force_refresh = bool(force_refresh)

    def run(self):
        try:
            ok, url, info = music_api.resolve_preview_url(
                self.song_item,
                cache_local=self.cache_local,
                force_refresh=self.force_refresh,
            )
            self.finished.emit(ok, self.song_item, url, info)
        except Exception as e:
            self.finished.emit(False, self.song_item, "", str(e))


class DailyRecommendWorker(QThread):
    """每日推荐后台生成与可播校验线程"""

    progress_signal = pyqtSignal(str)
    finished = pyqtSignal(dict)
    error = pyqtSignal(str)

    def __init__(self, library_dir, target_count=25):
        super().__init__()
        self.library_dir = library_dir
        self.target_count = target_count

    def run(self):
        try:
            payload = daily_recommend.generate_daily_recommendations(
                self.library_dir,
                target_count=self.target_count,
                progress_cb=self.progress_signal.emit,
            )
            self.finished.emit(payload)
        except Exception as e:
            self.error.emit(str(e))


class OnlineMetaWorker(QThread):
    """异步拉取在线歌曲的高清封面与 LRC 歌词，用于流式试听与每日推荐"""

    finished = pyqtSignal(str, str, str)  # song_id, cover_path, lrc_text

    def __init__(self, song_item):
        super().__init__()
        self.song_item = dict(song_item)

    def run(self):
        sid = str(self.song_item.get("id", ""))
        title = self.song_item.get("title", "")
        artist = self.song_item.get("artist", "")
        cov_path = ""
        try:
            cov_bytes = music_api.fetch_online_cover_bytes(self.song_item)
            if cov_bytes and len(cov_bytes) > 500:
                tmp_cov = os.path.join(get_config_dir(), "preview_cover.jpg")
                with open(tmp_cov, "wb") as f:
                    f.write(cov_bytes)
                cov_path = tmp_cov
        except Exception:
            cov_path = ""

        lrc_text = ""
        try:
            lrc_text = music_api.fetch_lrc(title, artist, song_item=self.song_item)
        except Exception:
            lrc_text = ""

        self.finished.emit(sid, cov_path, lrc_text)


class LyricSearchWorker(QThread):
    """后台并发检索 QQ 音乐与网易云候选歌词"""

    finished = pyqtSignal(list)
    error = pyqtSignal(str)

    def __init__(self, keyword, target_duration=0, limit=16):
        super().__init__()
        self.keyword = keyword
        self.target_duration = int(target_duration or 0)
        self.limit = int(limit or 16)

    def run(self):
        try:
            cands = music_api.search_lyric_candidates(
                self.keyword, target_duration=self.target_duration, limit=self.limit
            )
            self.finished.emit(cands)
        except Exception as e:
            self.error.emit(str(e))


class LyricPreviewWorker(QThread):
    """后台拉取单条候选歌词文本用于预览"""

    finished = pyqtSignal(str, str)  # cand_key, lrc_text

    def __init__(self, cand_key, candidate):
        super().__init__()
        self.cand_key = cand_key
        self.candidate = dict(candidate or {})

    def run(self):
        lrc = ""
        try:
            lrc = music_api.fetch_lrc_by_candidate(self.candidate)
        except Exception:
            lrc = ""
        self.finished.emit(self.cand_key, lrc)


class LyricReplaceDialog(QDialog):
    """歌词搜索替换、本地导入与时间轴微调弹窗"""

    def __init__(self, title, artist, target_duration=0, current_lrc="", is_local=True, parent=None):
        super().__init__(parent)
        self._title = str(title or "")
        self._artist = str(artist or "")
        self._target_duration = int(target_duration or 0)
        self._current_lrc = str(current_lrc or "")
        self._is_local = bool(is_local)
        self._candidates = []
        self._search_worker = None
        self._preview_worker = None
        self._active_cand_key = ""
        self._result_lrc = ""

        self.setWindowTitle(f"替换歌词 - {self._title}")
        self.resize(840, 560)
        self.setMinimumSize(720, 460)
        self.setStyleSheet(
            """
            QDialog { background-color: #0f1117; color: #f1f5f9; }
            QLabel { color: #cbd5e1; background: transparent; }
            QLineEdit, QPlainTextEdit {
                background-color: #161b26; color: #f8fafc;
                border: 1px solid #2d3748; border-radius: 6px; padding: 6px 8px;
            }
            QLineEdit:focus, QPlainTextEdit:focus { border-color: #38bdf8; }
            """
        )
        self._build_ui()
        QTimer.singleShot(80, self._start_search)

    @staticmethod
    def _fmt_dur(sec):
        s = int(sec or 0)
        if s <= 0:
            return "--:--"
        return f"{s // 60:02d}:{s % 60:02d}"

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        dur_hint = (
            f"当前音频时长 {self._fmt_dur(self._target_duration)}（列表已按时长贴合度优先排序）"
            if self._target_duration > 0
            else "可自定义关键词搜索 QQ 音乐 / 网易云歌词，或导入本地 .lrc"
        )
        lbl_head = QLabel(f"{self._title}  ·  {self._artist}")
        lbl_head.setStyleSheet("color: #f8fafc; font-size: 15px; font-weight: 700;")
        lbl_sub = QLabel(dur_hint)
        lbl_sub.setStyleSheet("color: #94a3b8; font-size: 12px;")
        root.addWidget(lbl_head)
        root.addWidget(lbl_sub)

        # 顶部搜索行
        srow = QHBoxLayout()
        srow.setSpacing(8)
        default_kw = f"{self._title} {self._artist}".strip()
        self.kw_input = QLineEdit(default_kw)
        self.kw_input.setPlaceholderText("输入歌名、歌手或版本关键词回车搜索...")
        self.kw_input.returnPressed.connect(self._start_search)
        self.btn_search = QPushButton("搜索候选歌词")
        self.btn_search.setProperty("variant", "primary")
        self.btn_search.clicked.connect(self._start_search)
        srow.addWidget(self.kw_input, 1)
        srow.addWidget(self.btn_search)
        root.addLayout(srow)

        # 中部左右分栏
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(8)

        left_box = QWidget()
        left_lay = QVBoxLayout(left_box)
        left_lay.setContentsMargins(0, 0, 0, 0)
        left_lay.setSpacing(6)
        left_title = QLabel("候选版本列表（单击右侧加载预览）")
        left_title.setStyleSheet("color: #94a3b8; font-size: 12px; font-weight: 600;")
        left_lay.addWidget(left_title)

        self.cand_table = QTableWidget(0, 4)
        self.cand_table.setHorizontalHeaderLabels(["歌名 / 歌手", "专辑", "时长", "来源"])
        self.cand_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.cand_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.cand_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.cand_table.verticalHeader().setVisible(False)
        self.cand_table.setAlternatingRowColors(True)
        hdr = self.cand_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.cand_table.setColumnWidth(1, 110)
        self.cand_table.itemSelectionChanged.connect(self._on_candidate_selected)
        left_lay.addWidget(self.cand_table, 1)
        splitter.addWidget(left_box)

        right_box = QWidget()
        right_lay = QVBoxLayout(right_box)
        right_lay.setContentsMargins(0, 0, 0, 0)
        right_lay.setSpacing(6)

        tools = QHBoxLayout()
        tools.setSpacing(5)
        self.btn_import_lrc = QPushButton("导入本地 .lrc")
        self.btn_import_lrc.clicked.connect(self._import_local_lrc)
        tools.addWidget(self.btn_import_lrc)

        for lbl, delta in (("-1.0s", -1000), ("-0.5s", -500), ("+0.5s", 500), ("+1.0s", 1000)):
            b = QPushButton(lbl)
            b.setToolTip(f"将下方编辑框时间戳整体平移 {lbl}")
            b.setStyleSheet("padding: 4px 8px; font-size: 11px;")
            b.clicked.connect(lambda _=False, d=delta: self._shift_editor_lrc(d))
            tools.addWidget(b)

        tools.addStretch()
        self.lbl_line_count = QLabel("有效行 0 句")
        self.lbl_line_count.setStyleSheet("color: #64748b; font-size: 11px;")
        tools.addWidget(self.lbl_line_count)
        right_lay.addLayout(tools)

        self.lrc_editor = QPlainTextEdit()
        self.lrc_editor.setStyleSheet(
            "QPlainTextEdit { background-color: #0b0e15; color: #e2e8f0; border: 1px solid #262e40; "
            "border-radius: 8px; padding: 8px; font-family: 'Consolas', 'Microsoft YaHei UI'; font-size: 12px; }"
        )
        self.lrc_editor.setPlainText(self._current_lrc)
        self.lrc_editor.textChanged.connect(self._refresh_line_count)
        right_lay.addWidget(self.lrc_editor, 1)
        splitter.addWidget(right_box)
        splitter.setSizes([410, 410])
        root.addWidget(splitter, 1)

        self._refresh_line_count()

        # 底部操作栏
        brow = QHBoxLayout()
        brow.setSpacing(8)
        self.lbl_status = QLabel("准备搜索候选歌词...")
        self.lbl_status.setStyleSheet("color: #94a3b8; font-size: 12px;")
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        btn_apply = QPushButton("应用并保存" if self._is_local else "立即应用（入库自动沿用）")
        btn_apply.setProperty("variant", "success")
        btn_apply.clicked.connect(self._on_apply_clicked)
        brow.addWidget(self.lbl_status, 1)
        brow.addWidget(btn_cancel)
        brow.addWidget(btn_apply)
        root.addLayout(brow)

    def _refresh_line_count(self):
        from player_bar import parse_lrc_text
        cnt = len(parse_lrc_text(self.lrc_editor.toPlainText()))
        self.lbl_line_count.setText(f"有效时间行 {cnt} 句")
        self.lbl_line_count.setStyleSheet(
            f"color: {'#34d399' if cnt > 0 else '#f59e0b'}; font-size: 11px;"
        )

    def _start_search(self):
        kw = self.kw_input.text().strip()
        if not kw:
            self.lbl_status.setText("请输入搜索关键词")
            return
        self._stop_worker("_search_worker")
        self.btn_search.setEnabled(False)
        self.lbl_status.setStyleSheet("color: #38bdf8; font-size: 12px;")
        self.lbl_status.setText(f"正在检索「{kw}」的候选歌词...")
        self._search_worker = LyricSearchWorker(kw, target_duration=self._target_duration, limit=16)
        self._search_worker.finished.connect(self._on_search_finished)
        self._search_worker.error.connect(self._on_search_error)
        self._search_worker.start()

    def _on_search_finished(self, cands):
        self.btn_search.setEnabled(True)
        self._candidates = list(cands or [])
        self.cand_table.blockSignals(True)
        self.cand_table.setRowCount(len(self._candidates))
        for r, c in enumerate(self._candidates):
            title_txt = f"{c.get('title', '')} - {c.get('artist', '')}".strip(" -")
            it_name = QTableWidgetItem(title_txt)
            it_alb = QTableWidgetItem(c.get("album", ""))
            dur_str = self._fmt_dur(c.get("duration", 0))
            diff = c.get("duration_diff")
            if diff is not None:
                if abs(diff) <= 1:
                    dur_disp = f"{dur_str} (一致)"
                else:
                    sign = "+" if diff > 0 else ""
                    dur_disp = f"{dur_str} ({sign}{diff}s)"
            else:
                dur_disp = dur_str
            it_dur = QTableWidgetItem(dur_disp)
            if diff is not None and abs(diff) <= 1:
                it_dur.setForeground(QColor("#34d399"))
            it_src = QTableWidgetItem(c.get("source_label", ""))
            it_src.setForeground(QColor("#38bdf8" if c.get("source") == "qq" else "#fb7185"))
            self.cand_table.setItem(r, 0, it_name)
            self.cand_table.setItem(r, 1, it_alb)
            self.cand_table.setItem(r, 2, it_dur)
            self.cand_table.setItem(r, 3, it_src)
        self.cand_table.blockSignals(False)

        if self._candidates:
            self.lbl_status.setStyleSheet("color: #10b981; font-size: 12px;")
            self.lbl_status.setText(f"找到 {len(self._candidates)} 条候选版本，点击左侧列表即可预览")
        else:
            self.lbl_status.setStyleSheet("color: #f59e0b; font-size: 12px;")
            self.lbl_status.setText("未搜索到候选歌词，可精简关键词或点击「导入本地 .lrc」")

    def _on_search_error(self, err):
        self.btn_search.setEnabled(True)
        self.lbl_status.setStyleSheet("color: #f87171; font-size: 12px;")
        self.lbl_status.setText(f"检索失败: {err}")

    def _on_candidate_selected(self):
        rows = sorted({idx.row() for idx in self.cand_table.selectionModel().selectedRows()})
        if not rows:
            return
        r = rows[0]
        if r < 0 or r >= len(self._candidates):
            return
        cand = self._candidates[r]
        cand_key = f"{cand.get('source')}:{cand.get('id')}"
        self._active_cand_key = cand_key
        self._stop_worker("_preview_worker")
        self.lbl_status.setStyleSheet("color: #38bdf8; font-size: 12px;")
        self.lbl_status.setText(f"正在加载 [{cand.get('source_label')}] 《{cand.get('title')}》歌词...")
        self._preview_worker = LyricPreviewWorker(cand_key, cand)
        self._preview_worker.finished.connect(self._on_preview_loaded)
        self._preview_worker.start()

    def _on_preview_loaded(self, cand_key, lrc_text):
        if cand_key != self._active_cand_key:
            return
        if lrc_text and lrc_text.strip():
            self.lrc_editor.setPlainText(lrc_text)
            self.lbl_status.setStyleSheet("color: #10b981; font-size: 12px;")
            self.lbl_status.setText("已载入候选歌词，可直接使用或微调时间轴后应用")
        else:
            self.lbl_status.setStyleSheet("color: #f59e0b; font-size: 12px;")
            self.lbl_status.setText("该候选版本暂无可用歌词，请换下一条试试")

    def _shift_editor_lrc(self, delta_ms):
        cur = self.lrc_editor.toPlainText()
        if not cur.strip():
            return
        shifted = music_api.shift_lrc_timestamps(cur, delta_ms)
        self.lrc_editor.setPlainText(shifted)
        sec = delta_ms / 1000.0
        sign = "+" if sec > 0 else ""
        self.lbl_status.setStyleSheet("color: #38bdf8; font-size: 12px;")
        self.lbl_status.setText(f"已将编辑器内所有时间戳平移 {sign}{sec:.1f}s")

    def _import_local_lrc(self):
        fpath, _ = QFileDialog.getOpenFileName(
            self, "选择本地 LRC 歌词文件", "", "LRC 歌词文件 (*.lrc *.txt);;所有文件 (*.*)"
        )
        if not fpath:
            return
        raw_bytes = b""
        try:
            with open(fpath, "rb") as f:
                raw_bytes = f.read()
        except Exception as e:
            QMessageBox.warning(self, "读取失败", f"无法读取歌词文件:\n{e}")
            return

        text = ""
        for enc in ("utf-8-sig", "utf-8", "gb18030"):
            try:
                text = raw_bytes.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if not text and raw_bytes:
            text = raw_bytes.decode("utf-8", errors="ignore")

        if not text.strip():
            QMessageBox.warning(self, "文件内容为空", "所选文件没有任何文本内容。")
            return
        self.lrc_editor.setPlainText(text)
        self.lbl_status.setStyleSheet("color: #10b981; font-size: 12px;")
        self.lbl_status.setText(f"已导入本地歌词: {os.path.basename(fpath)}")

    def _on_apply_clicked(self):
        from player_bar import parse_lrc_text
        text = self.lrc_editor.toPlainText().strip()
        if not text:
            QMessageBox.warning(self, "歌词为空", "请先选择候选歌词、导入本地 .lrc 或输入歌词内容。")
            return
        if not parse_lrc_text(text):
            ans = QMessageBox.question(
                self,
                "未检测到时间戳",
                "当前文本中没有标准的 [mm:ss.xx] 时间戳，歌词将无法自动滚动高亮。\n是否仍要按此内容保存？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
        self._result_lrc = self.lrc_editor.toPlainText()
        self.accept()

    def get_result_lrc(self):
        return self._result_lrc

    def _stop_worker(self, attr_name):
        w = getattr(self, attr_name, None)
        if w is not None:
            try:
                if w.isRunning():
                    w.quit()
                    w.wait(1200)
            except Exception:
                pass
            setattr(self, attr_name, None)

    def reject(self):
        self._stop_worker("_search_worker")
        self._stop_worker("_preview_worker")
        super().reject()

    def closeEvent(self, event):
        self._stop_worker("_search_worker")
        self._stop_worker("_preview_worker")
        super().closeEvent(event)


class QQCookieCheckWorker(QThread):
    """后台异步检测 QQ 音乐会员 Cookie 有效性"""

    finished = pyqtSignal(bool, str, dict)

    def __init__(self, cookie_str):
        super().__init__()
        self.cookie_str = cookie_str

    def run(self):
        ok, msg, detail = music_api.check_qq_cookie_status(self.cookie_str)
        self.finished.emit(ok, msg, detail)


class QQQrLoginWorker(QThread):
    """QQ 音乐三合一扫码登录与轮询后台线程（QQ音乐 App / 微信 / 手机 QQ）"""

    qr_ready = pyqtSignal(bytes)
    status_changed = pyqtSignal(str, str)  # kind, text
    login_succeeded = pyqtSignal(str, str)  # cookie_str, nickname
    login_failed = pyqtSignal(str)

    def __init__(self, mode="app"):
        super().__init__()
        self._stop = False
        self.mode = mode if mode in ("app", "wx", "qq") else "app"
        if self.mode == "app":
            self._session = music_api.QQMusicAppQrLoginSession()
        elif self.mode == "wx":
            self._session = music_api.WeChatQrLoginSession()
        else:
            self._session = music_api.QQQrLoginSession()

    def stop(self):
        self._stop = True
        close_fn = getattr(self._session, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                pass

    def _sleep_interruptible(self, seconds=1.5):
        steps = max(1, int(seconds / 0.15))
        for _ in range(steps):
            if self._stop:
                return False
            time.sleep(0.15)
        return not self._stop

    def run(self):
        name_map = {"app": "QQ 音乐 App", "wx": "微信", "qq": "手机 QQ"}
        app_name = name_map.get(self.mode, "QQ 音乐 App")
        try:
            self.status_changed.emit("loading", f"正在获取{app_name}登录二维码...")
            img_bytes = self._session.fetch_qr()
            if self._stop:
                return
            self.qr_ready.emit(img_bytes)
            tip = (
                "请打开手机 QQ 音乐「我的 → 右上角 → 扫一扫」"
                if self.mode == "app"
                else f"请打开{app_name}扫一扫下方二维码"
            )
            self.status_changed.emit("waiting", tip)
        except Exception as e:
            if not self._stop:
                self.login_failed.emit(f"获取二维码失败：{e}")
            return

        poll_interval = 0.0 if self.mode == "app" else (0.3 if self.mode == "wx" else 1.5)
        while not self._stop:
            try:
                kind, msg, extra = self._session.poll()
            except Exception as e:
                if not self._stop:
                    self.login_failed.emit(f"轮询扫码状态失败：{e}")
                return

            if self._stop:
                return

            if kind in ("waiting", "scanned"):
                if msg:
                    self.status_changed.emit(kind, msg)
                if poll_interval > 0 and not self._sleep_interruptible(poll_interval):
                    return
                continue

            if kind == "expired":
                self.status_changed.emit("expired", msg)
                return

            if kind == "confirmed":
                self.status_changed.emit("confirmed", msg)
                if self.mode == "app":
                    cookie_str = extra.get("cookie_str", "")
                    if cookie_str:
                        self.login_succeeded.emit(cookie_str, extra.get("nickname", ""))
                    else:
                        self.login_failed.emit("未获取到有效登录 Cookie，请重试")
                    return

                if self.mode == "wx":
                    ok, res_or_err, detail = self._session.exchange_cookie(extra.get("wx_code", ""))
                else:
                    ok, res_or_err, detail = self._session.exchange_cookie(
                        extra.get("sig_url", ""), extra.get("nickname", "")
                    )
                if self._stop:
                    return
                if ok:
                    self.login_succeeded.emit(res_or_err, detail.get("nickname", ""))
                else:
                    self.login_failed.emit(res_or_err)
                return

            self.login_failed.emit(msg)
            return


class QQQrLoginDialog(QDialog):
    """QQ 音乐三合一扫码一键登录弹窗（默认 QQ 音乐 App 扫码）"""

    def __init__(self, parent=None, default_mode="app"):
        super().__init__(parent)
        self.result_cookie = ""
        self.result_nickname = ""
        self._mode = default_mode if default_mode in ("app", "wx", "qq") else "app"
        self._worker = None
        self.setWindowTitle("QQ 音乐扫码一键登录")
        self.setFixedWidth(410)
        self.setStyleSheet(
            """
            QDialog { background-color: #0f1117; color: #f1f5f9; }
            QLabel { color: #cbd5e1; background: transparent; }
            """
        )
        self._build_ui()
        self._switch_mode(self._mode)

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(12)

        self.lbl_title = QLabel("扫码登录 QQ 音乐")
        self.lbl_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_title.setStyleSheet("color: #f8fafc; font-size: 15px; font-weight: 700;")
        layout.addWidget(self.lbl_title)

        # 三通道切换栏
        mode_row = QHBoxLayout()
        mode_row.setSpacing(6)
        self.btn_mode_app = QPushButton("QQ音乐 App")
        self.btn_mode_wx = QPushButton("微信扫码")
        self.btn_mode_qq = QPushButton("手机 QQ")
        for btn in (self.btn_mode_app, self.btn_mode_wx, self.btn_mode_qq):
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setCheckable(True)
        self.btn_mode_app.clicked.connect(lambda: self._switch_mode("app"))
        self.btn_mode_wx.clicked.connect(lambda: self._switch_mode("wx"))
        self.btn_mode_qq.clicked.connect(lambda: self._switch_mode("qq"))
        mode_row.addWidget(self.btn_mode_app, 1)
        mode_row.addWidget(self.btn_mode_wx, 1)
        mode_row.addWidget(self.btn_mode_qq, 1)
        layout.addLayout(mode_row)

        qr_box = QFrame()
        qr_box.setFixedSize(224, 224)
        qr_box.setStyleSheet("QFrame { background-color: #ffffff; border-radius: 12px; }")
        qr_inner = QVBoxLayout(qr_box)
        qr_inner.setContentsMargins(12, 12, 12, 12)
        self.lbl_qr = QLabel("加载中...")
        self.lbl_qr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_qr.setStyleSheet("color: #64748b; font-size: 12px; background: #ffffff;")
        qr_inner.addWidget(self.lbl_qr)

        qr_row = QHBoxLayout()
        qr_row.addStretch()
        qr_row.addWidget(qr_box)
        qr_row.addStretch()
        layout.addLayout(qr_row)

        self.lbl_status = QLabel("正在连接登录服务...")
        self.lbl_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet("color: #38bdf8; font-size: 12px; font-weight: 600;")
        layout.addWidget(self.lbl_status)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        self.btn_refresh = QPushButton(" 刷新二维码")
        self.btn_refresh.setIcon(make_icon("refresh", "#cbd5e1", 14))
        self.btn_refresh.setIconSize(QSize(14, 14))
        self.btn_refresh.clicked.connect(self._start_qr_session)

        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)

        btn_row.addStretch()
        btn_row.addWidget(self.btn_refresh)
        btn_row.addWidget(btn_cancel)
        btn_row.addStretch()
        layout.addLayout(btn_row)

    def _apply_mode_styles(self):
        active_css = (
            "QPushButton { background-color: #0ea5e9; color: #ffffff; border: 1px solid #38bdf8; "
            "border-radius: 6px; padding: 6px 8px; font-size: 12px; font-weight: 600; }"
        )
        idle_css = (
            "QPushButton { background-color: #161b26; color: #94a3b8; border: 1px solid #2d3748; "
            "border-radius: 6px; padding: 6px 8px; font-size: 12px; }"
            "QPushButton:hover { color: #f1f5f9; border-color: #475569; }"
        )
        for key, btn in (("app", self.btn_mode_app), ("wx", self.btn_mode_wx), ("qq", self.btn_mode_qq)):
            btn.setChecked(self._mode == key)
            btn.setStyleSheet(active_css if self._mode == key else idle_css)

    def _switch_mode(self, mode):
        self._mode = mode if mode in ("app", "wx", "qq") else "app"
        self._apply_mode_styles()
        self._start_qr_session()

    def _stop_worker(self):
        if self._worker is not None:
            self._worker.stop()
            if self._worker.isRunning():
                self._worker.wait(4500)
            self._worker = None

    def _start_qr_session(self):
        self._stop_worker()
        self.lbl_qr.setPixmap(QPixmap())
        self.lbl_qr.setText("正在获取二维码...")
        name_map = {"app": "QQ 音乐 App", "wx": "微信", "qq": "手机 QQ"}
        app_name = name_map.get(self._mode, "QQ 音乐 App")
        self.lbl_status.setStyleSheet("color: #38bdf8; font-size: 12px; font-weight: 600;")
        self.lbl_status.setText(f"正在获取{app_name}登录二维码...")
        self._worker = QQQrLoginWorker(mode=self._mode)
        self._worker.qr_ready.connect(self._on_qr_ready)
        self._worker.status_changed.connect(self._on_status_changed)
        self._worker.login_succeeded.connect(self._on_login_succeeded)
        self._worker.login_failed.connect(self._on_login_failed)
        self._worker.start()

    def _on_qr_ready(self, img_bytes):
        pix = QPixmap()
        if pix.loadFromData(img_bytes):
            scaled = pix.scaled(
                200,
                200,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.FastTransformation,
            )
            self.lbl_qr.setText("")
            self.lbl_qr.setPixmap(scaled)
        else:
            self.lbl_qr.setText("二维码渲染失败")

    def _on_status_changed(self, kind, text):
        color_map = {
            "loading": "#38bdf8",
            "waiting": "#94a3b8",
            "scanned": "#fbbf24",
            "confirmed": "#34d399",
            "expired": "#f87171",
        }
        self.lbl_status.setStyleSheet(f"color: {color_map.get(kind, '#cbd5e1')}; font-size: 12px; font-weight: 600;")
        self.lbl_status.setText(text)

    def _on_login_succeeded(self, cookie_str, nickname):
        self.result_cookie = cookie_str
        self.result_nickname = nickname
        self.accept()

    def _on_login_failed(self, err_msg):
        self.lbl_status.setStyleSheet("color: #f87171; font-size: 12px; font-weight: 600;")
        self.lbl_status.setText(err_msg)

    def reject(self):
        self._stop_worker()
        super().reject()

    def closeEvent(self, event):
        self._stop_worker()
        super().closeEvent(event)


class SourceConfigDialog(QDialog):
    """音源与 QQ 音乐会员配置弹窗"""

    QUALITY_ITEMS = [
        ("320", "高品质 320kbps MP3（推荐，直接落盘无需转码）"),
        ("flac", "优先无损 FLAC 自动转 320k MP3（需 FFmpeg）"),
        ("128", "标准 128kbps MP3"),
    ]

    def __init__(self, source_cfg, parent=None):
        super().__init__(parent)
        self._cfg = dict(source_cfg or {})
        self._check_worker = None
        self.setWindowTitle("音源与 QQ 音乐会员配置")
        self.setMinimumWidth(620)
        self.setStyleSheet(
            """
            QDialog { background-color: #0f1117; color: #f1f5f9; }
            QLabel { color: #cbd5e1; background: transparent; }
            QTextEdit, QLineEdit, QComboBox {
                background-color: #161b26; color: #f8fafc;
                border: 1px solid #2d3748; border-radius: 6px; padding: 6px 8px;
            }
            QTextEdit:focus, QLineEdit:focus, QComboBox:focus { border-color: #38bdf8; }
            """
        )
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        title = QLabel("QQ 音乐绿钻 / 超级会员 Cookie 配置")
        title.setStyleSheet("color: #f8fafc; font-size: 15px; font-weight: 700;")
        layout.addWidget(title)

        guide = QLabel(
            "说明：支持使用手机「QQ 音乐 App / 微信 / QQ」扫码一键获取会员凭据（仅存本机，不上传第三方）。\n"
            "备用手动方式：登录 y.qq.com → 按 F12 打开 Network 筛选 musicu.fcg → 复制 Cookie 粘贴下方。"
        )
        guide.setWordWrap(True)
        guide.setStyleSheet("color: #94a3b8; font-size: 12px; line-height: 1.45;")
        layout.addWidget(guide)

        self.cookie_edit = QTextEdit()
        self.cookie_edit.setFixedHeight(98)
        self.cookie_edit.setPlaceholderText("点击下方「扫码一键登录」自动填入，或手动粘贴 QQ 音乐 Cookie...")
        self.cookie_edit.setPlainText(self._cfg.get("qq_cookie", ""))
        layout.addWidget(self.cookie_edit)

        ck_btn_row = QHBoxLayout()
        ck_btn_row.setSpacing(8)
        self.btn_qr_login = QPushButton(" 扫码一键登录（QQ音乐 / 微信 / QQ）")
        self.btn_qr_login.setProperty("variant", "primary")
        self.btn_qr_login.setIcon(make_icon("spark", "#ffffff", 14))
        self.btn_qr_login.setIconSize(QSize(14, 14))
        self.btn_qr_login.clicked.connect(self._on_qr_login)

        self.btn_check_qq = QPushButton(" 检测 QQ 会员状态")
        self.btn_check_qq.setIcon(make_icon("plug", "#38bdf8", 14))
        self.btn_check_qq.setIconSize(QSize(14, 14))
        self.btn_check_qq.clicked.connect(self._on_check_cookie)

        self.btn_clear_qq = QPushButton("清空")
        self.btn_clear_qq.clicked.connect(lambda: self.cookie_edit.clear())

        ck_btn_row.addWidget(self.btn_qr_login)
        ck_btn_row.addWidget(self.btn_check_qq)
        ck_btn_row.addWidget(self.btn_clear_qq)
        ck_btn_row.addStretch()
        layout.addLayout(ck_btn_row)

        self.lbl_check_status = QLabel("提示：扫码登录后将自动校验会员权益是否生效。")
        self.lbl_check_status.setWordWrap(True)
        self.lbl_check_status.setStyleSheet("color: #94a3b8; font-size: 12px;")
        layout.addWidget(self.lbl_check_status)

        # 分隔卡片：音质与 FFmpeg
        opt_card = QFrame()
        opt_card.setProperty("card", True)
        opt_layout = QGridLayout(opt_card)
        opt_layout.setContentsMargins(14, 12, 14, 12)
        opt_layout.setHorizontalSpacing(10)
        opt_layout.setVerticalSpacing(10)

        lbl_q = QLabel("优先音质")
        lbl_q.setStyleSheet("color: #94a3b8; font-size: 12px;")
        self.cmb_quality = QComboBox()
        for val, text in self.QUALITY_ITEMS:
            self.cmb_quality.addItem(text, val)
        cur_q = self._cfg.get("quality", "320")
        idx = self.cmb_quality.findData(cur_q)
        self.cmb_quality.setCurrentIndex(idx if idx >= 0 else 0)

        lbl_ff = QLabel("FFmpeg 路径")
        lbl_ff.setStyleSheet("color: #94a3b8; font-size: 12px;")
        self.edt_ffmpeg = QLineEdit(self._cfg.get("ffmpeg_path", ""))
        detected_ff = music_api.find_ffmpeg(self._cfg.get("ffmpeg_path", ""))
        self.edt_ffmpeg.setPlaceholderText(
            f"留空自动探测（当前已检测到：{detected_ff}）" if detected_ff else "未检测到 ffmpeg.exe，可手动浏览指定"
        )
        btn_browse_ff = QPushButton("浏览...")
        btn_browse_ff.clicked.connect(self._browse_ffmpeg)

        opt_layout.addWidget(lbl_q, 0, 0)
        opt_layout.addWidget(self.cmb_quality, 0, 1, 1, 2)
        opt_layout.addWidget(lbl_ff, 1, 0)
        opt_layout.addWidget(self.edt_ffmpeg, 1, 1)
        opt_layout.addWidget(btn_browse_ff, 1, 2)
        layout.addWidget(opt_card)

        bottom = QHBoxLayout()
        bottom.addStretch()
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        btn_save = QPushButton(" 保存并生效")
        btn_save.setProperty("variant", "success")
        btn_save.setIcon(make_icon("save", "#ffffff", 14))
        btn_save.setIconSize(QSize(14, 14))
        btn_save.clicked.connect(self.accept)
        bottom.addWidget(btn_cancel)
        bottom.addWidget(btn_save)
        layout.addLayout(bottom)

    def _browse_ffmpeg(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 ffmpeg.exe", "", "FFmpeg 可执行文件 (ffmpeg.exe);;所有文件 (*.*)"
        )
        if path:
            self.edt_ffmpeg.setText(path)

    def _on_qr_login(self):
        dlg = QQQrLoginDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.result_cookie:
            self.cookie_edit.setPlainText(dlg.result_cookie)
            nick = f"（{dlg.result_nickname}）" if dlg.result_nickname else ""
            self.lbl_check_status.setStyleSheet("color: #38bdf8; font-size: 12px;")
            self.lbl_check_status.setText(f"扫码成功{nick}，正在自动校验会员权益...")
            self._on_check_cookie()

    def _on_check_cookie(self):
        ck = self.cookie_edit.toPlainText().strip()
        self.btn_check_qq.setEnabled(False)
        self.lbl_check_status.setStyleSheet("color: #38bdf8; font-size: 12px;")
        self.lbl_check_status.setText("正在联网校验 QQ 音乐登录与会员权限...")
        self._check_worker = QQCookieCheckWorker(ck)
        self._check_worker.finished.connect(self._on_check_done)
        self._check_worker.start()

    def _on_check_done(self, ok, msg, _detail):
        self.btn_check_qq.setEnabled(True)
        self.lbl_check_status.setStyleSheet(f"color: {'#10b981' if ok else '#f87171'}; font-size: 12px;")
        self.lbl_check_status.setText(msg)

    def get_updated_config(self):
        out = dict(self._cfg)
        out["qq_cookie"] = self.cookie_edit.toPlainText().strip()
        out["quality"] = self.cmb_quality.currentData() or "320"
        out["ffmpeg_path"] = self.edt_ffmpeg.text().strip()
        return out


class CloudQueueWorker(QThread):
    """
    串行云端后台同步队列（支持断网任务持久化续传）：
    - 所有未完成或失败的上传/删除任务自动持久化到 pending_cloud_tasks.json（不存密码）
    - 下次启动或手动点击重试时自动接着同步
    """

    status_signal = pyqtSignal(str, str)
    log_signal = pyqtSignal(str)

    def __init__(self, cfg_provider):
        super().__init__()
        self._cfg_provider = cfg_provider
        self._queue = queue.Queue()
        self._stop_flag = False
        self._active = False
        self._failed_tasks = []
        self._persist_lock = music_api.threading.RLock()
        self._pending_store = []

    def _save_pending_store(self):
        try:
            music_api.atomic_write_json(get_pending_cloud_path(), self._pending_store)
        except Exception:
            pass

    def load_persisted_tasks(self):
        """启动时加载上次未完成或断网失败的云端同步任务"""
        path = get_pending_cloud_path()
        if not os.path.exists(path):
            return 0
        try:
            with open(path, "r", encoding="utf-8") as f:
                items = json.load(f)
            if not isinstance(items, list) or not items:
                return 0
        except Exception:
            return 0

        with self._persist_lock:
            self._pending_store = list(items)
        for item in items:
            self._queue.put(item)
        if items:
            self.status_signal.emit(f"恢复云端任务 ({len(items)})", "#38bdf8")
        return len(items)

    def enqueue(self, task_type, _server_cfg, library_dir, payload):
        item = {
            "task_id": uuid.uuid4().hex[:10],
            "task_type": task_type,
            "library_dir": library_dir,
            "payload": payload,
            "created_at": time.time(),
        }
        with self._persist_lock:
            self._pending_store.append(item)
            self._save_pending_store()
        self._queue.put(item)
        pending = self._queue.qsize() + (1 if self._active else 0)
        self.status_signal.emit(f"云端同步中 ({pending})", "#38bdf8")

    def retry_failed_tasks(self):
        """重试本次会话或历史遗留的失败云端任务"""
        with self._persist_lock:
            if not self._failed_tasks:
                return 0
            retry_list = list(self._failed_tasks)
            self._failed_tasks.clear()
        for item in retry_list:
            self._queue.put(item)
        self.status_signal.emit(f"云端重试中 ({len(retry_list)})", "#38bdf8")
        return len(retry_list)

    def has_pending(self):
        return self._active or not self._queue.empty()

    def failed_count(self):
        with self._persist_lock:
            return len(self._failed_tasks)

    def stop_worker(self):
        self._stop_flag = True
        self._queue.put(None)

    def _remove_from_store(self, task_id):
        with self._persist_lock:
            self._pending_store = [t for t in self._pending_store if t.get("task_id") != task_id]
            self._save_pending_store()

    def run(self):
        while not self._stop_flag:
            try:
                task = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue

            if task is None:
                break

            task_id = task.get("task_id", "")
            task_type = task.get("task_type", "")
            lib_dir = task.get("library_dir", "")
            payload = task.get("payload")
            srv_cfg = self._cfg_provider()
            self._active = True
            ts = datetime.now().strftime("%H:%M:%S")

            try:
                if not (srv_cfg.get("host") and srv_cfg.get("user") and srv_cfg.get("password")):
                    ok, msg = False, "服务器未配置完整，任务已保留等待下次续传"
                elif task_type == "upload":
                    ok, msg = server_sync.upload_song_to_server(
                        srv_cfg, lib_dir, payload, progress_cb=lambda m: self.log_signal.emit(f"[{ts}] {m}")
                    )
                elif task_type == "delete":
                    ok, msg = server_sync.delete_songs_from_server(
                        srv_cfg, lib_dir, payload, progress_cb=lambda m: self.log_signal.emit(f"[{ts}] {m}")
                    )
                else:
                    ok, msg = True, ""

                if ok:
                    self._remove_from_store(task_id)
                    self.log_signal.emit(f"[{ts}] ✓ {msg}")
                else:
                    with self._persist_lock:
                        self._failed_tasks.append(task)
                    self.log_signal.emit(f"[{ts}] ✗ {msg}（已留存离线队列，可点击重试）")
            except Exception as e:
                with self._persist_lock:
                    self._failed_tasks.append(task)
                self.log_signal.emit(f"[{ts}] ✗ 云端同步异常: {e}（已留存离线队列）")
            finally:
                self._active = False
                self._queue.task_done()

            remaining = self._queue.qsize()
            fcnt = self.failed_count()
            if remaining > 0:
                self.status_signal.emit(f"云端同步中 ({remaining})", "#38bdf8")
            elif fcnt > 0:
                self.status_signal.emit(f"云端 {fcnt} 项待重试", "#f59e0b")
            else:
                self.status_signal.emit("已与服务器同步", "#10b981")

    def reset_error_count(self):
        with self._persist_lock:
            self._failed_tasks.clear()
            self._pending_store.clear()
            self._save_pending_store()


# ----------------- 自动检查更新与一键重启更新 ----------------- #


class UpdateCheckWorker(QThread):
    """后台异步查询 GitHub Releases 最新版本"""
    finished_signal = pyqtSignal(object, str)

    def run(self):
        try:
            info = app_updater.fetch_latest_release(timeout=15)
            self.finished_signal.emit(info, "")
        except Exception as exc:
            self.finished_signal.emit(None, app_updater.format_error_chain(exc))


class UpdateDownloadWorker(QThread):
    """后台流式下载更新包并执行 SHA256 + PE 版本校验"""
    progress_signal = pyqtSignal(int, int, float)
    status_signal = pyqtSignal(str)
    finished_signal = pyqtSignal(str, str, str)  # (downloaded_path, effective_mode, error_msg)

    def __init__(self, asset, target_version, effective_mode):
        super().__init__()
        self.asset = asset
        self.target_version = target_version
        self.effective_mode = effective_mode
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def is_cancelled(self):
        return self._cancelled

    def run(self):
        try:
            self.status_signal.emit(f"正在下载 {self.asset.name} ...")
            path = app_updater.download_release_asset(
                self.asset,
                target_version=self.target_version,
                progress_cb=lambda d, t, s: self.progress_signal.emit(int(d), int(t), float(s)),
                is_cancelled=self.is_cancelled,
                timeout=30,
            )
            if self._cancelled:
                self.finished_signal.emit("", self.effective_mode, "CANCELLED")
                return
            self.status_signal.emit("校验完整性完成，准备更新...")
            self.finished_signal.emit(path, self.effective_mode, "")
        except app_updater.UpdateCancelledError:
            self.finished_signal.emit("", self.effective_mode, "CANCELLED")
        except Exception as exc:
            self.finished_signal.emit("", self.effective_mode, app_updater.format_error_chain(exc))


class UpdateDialog(QDialog):
    """检查更新与一键下载替换重启对话框"""

    def __init__(self, main_window, initial_info=None):
        super().__init__(main_window)
        self._main = main_window
        self._release_info = initial_info
        self._check_worker = None
        self._dl_worker = None
        self._cancel_guard = False
        self._cached_path = ""
        self._cached_mode = ""
        self._cached_version = ""

        self.setWindowTitle("软件检查更新")
        self.setMinimumWidth(560)
        self.setModal(True)
        self.setStyleSheet(
            """
            QDialog { background-color: #0f1117; color: #f1f5f9; }
            QLabel { color: #cbd5e1; background: transparent; }
            QPlainTextEdit {
                background-color: #151923; color: #e2e8f0;
                border: 1px solid #262d3d; border-radius: 8px; padding: 10px;
                font-family: 'Microsoft YaHei UI', sans-serif; font-size: 12px;
            }
            """
        )
        self._build_ui()
        if self._release_info is not None:
            self._apply_release_info(self._release_info)
        else:
            self.start_check()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        icon_lbl = QLabel()
        icon_lbl.setFixedSize(28, 28)
        icon_lbl.setPixmap(make_icon("update", "#38bdf8", 24).pixmap(24, 24))
        hdr.addWidget(icon_lbl)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self.lbl_heading = QLabel("车载音乐管家 · 版本更新")
        self.lbl_heading.setStyleSheet("color: #f8fafc; font-size: 15px; font-weight: 700;")
        mode = app_updater.get_install_mode()
        mode_map = {
            "portable": "绿色便携版（支持原地无缝更新重启）",
            "installer": "标准安装版（支持静默覆盖升级并重启）",
            "source": "源码开发态（仅支持检查与浏览发布页）",
        }
        self.lbl_sub = QLabel(f"当前版本：{APP_VERSION}  |  运行形态：{mode_map.get(mode, mode)}")
        self.lbl_sub.setStyleSheet("color: #94a3b8; font-size: 12px;")
        title_col.addWidget(self.lbl_heading)
        title_col.addWidget(self.lbl_sub)
        hdr.addLayout(title_col, 1)
        layout.addLayout(hdr)

        info_card = QFrame()
        info_card.setProperty("card", True)
        ic = QVBoxLayout(info_card)
        ic.setContentsMargins(14, 12, 14, 12)
        ic.setSpacing(6)

        self.lbl_status = QLabel("正在连接 GitHub Releases 检查最新版本...")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet("color: #38bdf8; font-size: 13px; font-weight: 600;")
        ic.addWidget(self.lbl_status)

        self.lbl_meta = QLabel("")
        self.lbl_meta.setWordWrap(True)
        self.lbl_meta.setStyleSheet("color: #94a3b8; font-size: 12px;")
        self.lbl_meta.setVisible(False)
        ic.addWidget(self.lbl_meta)
        layout.addWidget(info_card)

        notes_lbl = QLabel("更新说明")
        notes_lbl.setStyleSheet("color: #94a3b8; font-size: 12px; font-weight: 600;")
        layout.addWidget(notes_lbl)

        self.notes_edit = QPlainTextEdit()
        self.notes_edit.setReadOnly(True)
        self.notes_edit.setFixedHeight(170)
        self.notes_edit.setPlaceholderText("检查完成后将在此展示发布日志...")
        layout.addWidget(self.notes_edit)

        self.progress_bar = QProgressBar()
        self.progress_bar.setFixedHeight(10)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        layout.addWidget(self.progress_bar)

        self.lbl_progress = QLabel("")
        self.lbl_progress.setStyleSheet("color: #94a3b8; font-size: 12px;")
        self.lbl_progress.setVisible(False)
        layout.addWidget(self.lbl_progress)

        self.chk_auto_check = QCheckBox("启动时后台静默检查新版本")
        self.chk_auto_check.setChecked(bool(self._main.config.get("auto_check_update", True)))
        self.chk_auto_check.toggled.connect(self._on_auto_check_toggled)
        layout.addWidget(self.chk_auto_check)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        self.btn_recheck = QPushButton("重新检查")
        self.btn_recheck.clicked.connect(self.start_check)

        self.btn_open_release = QPushButton("打开发布页")
        self.btn_open_release.clicked.connect(self._open_release_page)

        self.btn_primary = QPushButton("一键更新并重启")
        self.btn_primary.setProperty("variant", "primary")
        self.btn_primary.setEnabled(False)
        self.btn_primary.clicked.connect(self._on_primary_clicked)

        self.btn_close = QPushButton("关闭")
        self.btn_close.clicked.connect(self.close)

        btn_row.addWidget(self.btn_recheck)
        btn_row.addWidget(self.btn_open_release)
        btn_row.addStretch()
        btn_row.addWidget(self.btn_primary)
        btn_row.addWidget(self.btn_close)
        layout.addLayout(btn_row)

    def _on_auto_check_toggled(self, checked):
        self._main.config["auto_check_update"] = bool(checked)
        save_config(self._main.config)

    def _open_release_page(self):
        url = self._release_info.html_url if self._release_info else app_updater.RELEASES_PAGE_URL
        QDesktopServices.openUrl(QUrl(url))

    def start_check(self):
        if self._dl_worker and self._dl_worker.isRunning():
            return
        if self._check_worker and self._check_worker.isRunning():
            return
        self.btn_recheck.setEnabled(False)
        self.btn_primary.setEnabled(False)
        self.lbl_status.setStyleSheet("color: #38bdf8; font-size: 13px; font-weight: 600;")
        self.lbl_status.setText("正在连接 GitHub Releases 检查最新版本...")
        self.lbl_meta.setVisible(False)
        self.progress_bar.setVisible(False)
        self.lbl_progress.setVisible(False)

        self._check_worker = UpdateCheckWorker()
        self._check_worker.finished_signal.connect(self._on_check_finished)
        self._check_worker.start()

    def _on_check_finished(self, info, err):
        self.btn_recheck.setEnabled(True)
        if err or info is None:
            self.lbl_status.setStyleSheet("color: #f87171; font-size: 13px; font-weight: 600;")
            self.lbl_status.setText("检查更新失败，请确认网络或系统代理后重试。")
            self.lbl_meta.setVisible(True)
            self.lbl_meta.setText(f"原因：{err or '未获取到有效发布信息'}")
            return
        self._release_info = info
        self._main._apply_release_badge(info)
        self._apply_release_info(info)

    def _apply_release_info(self, info):
        has_new = app_updater.is_newer_version(info.tag_name, APP_VERSION)
        mode = app_updater.get_install_mode()
        asset, eff_mode = app_updater.select_asset_for_mode(info, mode)

        pub_txt = info.published_at[:10] if info.published_at else "未知日期"
        size_mb = (asset.size / (1024 * 1024)) if (asset and asset.size > 0) else 0.0
        size_txt = f"{size_mb:.1f} MB" if size_mb > 0 else "未知大小"
        pkg_txt = f"{asset.name}（{size_txt}）" if asset else "未找到匹配安装包"

        self.notes_edit.setPlainText(info.notes or "该版本未附带更新说明。")
        self.lbl_meta.setVisible(True)
        self.lbl_meta.setText(
            f"最新版本：{info.tag_name}  |  发布日期：{pub_txt}  |  更新包：{pkg_txt}  |  来源：{info.source}"
        )

        if not has_new:
            self.lbl_status.setStyleSheet("color: #34d399; font-size: 13px; font-weight: 600;")
            self.lbl_status.setText(f"当前已是最新版本（{APP_VERSION}），无需更新。")
            self.btn_primary.setText("已是最新版本")
            self.btn_primary.setEnabled(False)
            return

        if mode == "source":
            self.lbl_status.setStyleSheet("color: #fbbf24; font-size: 13px; font-weight: 600;")
            self.lbl_status.setText(f"发现新版本 {info.tag_name}（当前为源码运行模式，请点击「打开发布页」下载或 git pull 更新）。")
            self.btn_primary.setText("源码模式不支持覆写")
            self.btn_primary.setEnabled(False)
            return

        if asset is None:
            self.lbl_status.setStyleSheet("color: #fbbf24; font-size: 13px; font-weight: 600;")
            self.lbl_status.setText(f"发现新版本 {info.tag_name}，但当前 Release 尚未附带 Windows 更新包，可先打开发布页查看。")
            self.btn_primary.setText("暂无可用更新包")
            self.btn_primary.setEnabled(False)
            return

        self.lbl_status.setStyleSheet("color: #38bdf8; font-size: 13px; font-weight: 600;")
        self.lbl_status.setText(f"发现新版本 {info.tag_name}，可一键下载校验并重启升级。")
        if self._cached_path and os.path.isfile(self._cached_path) and self._cached_version == info.tag_name:
            self.btn_primary.setText("重试重启（免重下）")
        else:
            self.btn_primary.setText("一键更新并重启")
        self.btn_primary.setEnabled(True)

    def _on_primary_clicked(self):
        # 若正在下载，则作为「取消下载」按钮（带防误重启守卫）
        if self._dl_worker and self._dl_worker.isRunning():
            self._cancel_guard = True
            self._dl_worker.cancel()
            self.btn_primary.setEnabled(False)
            self.btn_primary.setText("正在取消...")
            self.lbl_progress.setText("正在取消下载，已清理临时文件...")
            return

        if self._release_info is None:
            return

        mode = app_updater.get_install_mode()
        if mode == "source":
            return

        # 重试重启免重下分支
        if (
            self._cached_path
            and os.path.isfile(self._cached_path)
            and self._cached_version == self._release_info.tag_name
        ):
            self._attempt_apply_and_restart(self._cached_path, self._cached_mode)
            return

        asset, eff_mode = app_updater.select_asset_for_mode(self._release_info, mode)
        if asset is None:
            return

        self._cancel_guard = False
        self.btn_recheck.setEnabled(False)
        self.btn_primary.setText("取消下载")
        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.lbl_progress.setVisible(True)
        self.lbl_progress.setText("正在连接下载服务器...")

        self._dl_worker = UpdateDownloadWorker(asset, self._release_info.tag_name, eff_mode)
        self._dl_worker.progress_signal.connect(self._on_download_progress)
        self._dl_worker.status_signal.connect(lambda msg: self.lbl_progress.setText(msg))
        self._dl_worker.finished_signal.connect(self._on_download_finished)
        self._dl_worker.start()

    def _on_download_progress(self, downloaded, total, speed_bps):
        if total > 0:
            pct = max(0, min(100, int(downloaded * 100 / total)))
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(pct)
            dl_mb = downloaded / (1024 * 1024)
            tot_mb = total / (1024 * 1024)
            spd_str = f"{speed_bps / (1024 * 1024):.2f} MB/s" if speed_bps >= 1024 * 1024 else f"{speed_bps / 1024:.0f} KB/s"
            self.lbl_progress.setText(f"已下载 {dl_mb:.1f} / {tot_mb:.1f} MB ({pct}%) · {spd_str}")
        else:
            self.progress_bar.setRange(0, 0)
            dl_mb = downloaded / (1024 * 1024)
            self.lbl_progress.setText(f"已下载 {dl_mb:.1f} MB...")

    def _on_download_finished(self, path, effective_mode, err):
        self.btn_recheck.setEnabled(True)
        if self._cancel_guard or err == "CANCELLED":
            self._cancel_guard = False
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(0)
            self.lbl_progress.setText("已取消更新，未对当前程序做任何修改。")
            self.btn_primary.setText("一键更新并重启")
            self.btn_primary.setEnabled(True)
            return

        if err or not path:
            self.progress_bar.setRange(0, 100)
            self.lbl_status.setStyleSheet("color: #f87171; font-size: 13px; font-weight: 600;")
            self.lbl_status.setText("下载或校验失败，当前版本未受影响。")
            self.lbl_progress.setText(f"错误详情：{err or '未知错误'}")
            self.btn_primary.setText("重新下载并更新")
            self.btn_primary.setEnabled(True)
            return

        self._cached_path = path
        self._cached_mode = effective_mode
        self._cached_version = self._release_info.tag_name if self._release_info else ""
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(100)
        self.lbl_progress.setText("校验通过（SHA256 / 可执行文件签名已验证），准备重启更新...")
        self._attempt_apply_and_restart(path, effective_mode)

    def _attempt_apply_and_restart(self, package_path, effective_mode):
        if self._cancel_guard:
            return
        if not self._main.confirm_update_restart(self):
            self.lbl_status.setStyleSheet("color: #fbbf24; font-size: 13px; font-weight: 600;")
            self.lbl_status.setText("已暂缓重启，已校验的更新包已缓存，后台任务完成后可直接点击「重试重启（免重下）」。")
            self.btn_primary.setText("重试重启（免重下）")
            self.btn_primary.setEnabled(True)
            return

        self.btn_primary.setEnabled(False)
        self.btn_recheck.setEnabled(False)
        self.lbl_progress.setText("正在切换新版本并拉起新进程...")

        if effective_mode == "installer":
            ok, err = app_updater.apply_installer_update_and_launch(package_path, current_pid=os.getpid())
        else:
            ok, err = app_updater.apply_portable_update_and_launch(package_path, current_pid=os.getpid())

        if not ok:
            self.btn_recheck.setEnabled(True)
            self.btn_primary.setText("重试重启（免重下）")
            self.btn_primary.setEnabled(True)
            self.lbl_status.setStyleSheet("color: #f87171; font-size: 13px; font-weight: 600;")
            self.lbl_status.setText("启动新版本失败（已保护当前版本未损坏），可直接点「重试重启（免重下）」。")
            self.lbl_progress.setText(err)
            return

        self.accept()
        self._main.execute_update_restart()

    def closeEvent(self, event):
        if self._dl_worker and self._dl_worker.isRunning():
            self._cancel_guard = True
            self._dl_worker.cancel()
            self._dl_worker.wait(2000)
        if self._check_worker and self._check_worker.isRunning():
            self._check_worker.wait(1000)
        super().closeEvent(event)


# ----------------- 无边框一体暗黑顶栏 ----------------- #


class CustomTitleBar(QFrame):
    """32px 极简一体化暗黑顶栏：支持原生拖拽/贴边分屏、双击最大化与极简矢量窗口控制"""

    def __init__(self, parent_window, app_icon):
        super().__init__(parent_window)
        self._win = parent_window
        self.setObjectName("CustomTitleBar")
        self.setFixedHeight(32)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 0, 0, 0)
        layout.setSpacing(8)

        icon_lbl = QLabel()
        icon_lbl.setFixedSize(16, 16)
        icon_lbl.setPixmap(app_icon.pixmap(16, 16))
        icon_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        self.title_lbl = QLabel(f"车载音乐管家 {APP_VERSION}")
        self.title_lbl.setStyleSheet("color: #64748b; font-size: 12px; font-weight: 500; background: transparent;")
        self.title_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        layout.addWidget(icon_lbl)
        layout.addWidget(self.title_lbl)
        layout.addStretch()

        self.btn_min = QPushButton()
        self.btn_min.setProperty("winbtn", True)
        self.btn_min.setFixedSize(44, 32)
        self.btn_min.setIcon(make_icon("win_min", "#94a3b8", 13))
        self.btn_min.setIconSize(QSize(13, 13))
        self.btn_min.setToolTip("最小化")
        self.btn_min.clicked.connect(self._win.showMinimized)

        self.btn_max = QPushButton()
        self.btn_max.setProperty("winbtn", True)
        self.btn_max.setFixedSize(44, 32)
        self.btn_max.setIcon(make_icon("win_max", "#94a3b8", 12))
        self.btn_max.setIconSize(QSize(12, 12))
        self.btn_max.setToolTip("最大化")
        self.btn_max.clicked.connect(self._toggle_maximize)

        self.btn_close = QPushButton()
        self.btn_close.setProperty("winbtn", "close")
        self.btn_close.setFixedSize(46, 32)
        self.btn_close.setIcon(make_icon("win_close", "#94a3b8", 13))
        self.btn_close.setIconSize(QSize(13, 13))
        self.btn_close.setToolTip("隐藏到后台继续播放（托盘右键可彻底退出）")
        self.btn_close.clicked.connect(self._win.close)

        layout.addWidget(self.btn_min)
        layout.addWidget(self.btn_max)
        layout.addWidget(self.btn_close)

    def set_title(self, text):
        self.title_lbl.setText(text)

    def sync_max_icon(self, is_maximized):
        icon_name = "win_restore" if is_maximized else "win_max"
        self.btn_max.setIcon(make_icon(icon_name, "#94a3b8", 12))
        self.btn_max.setToolTip("向下还原" if is_maximized else "最大化")

    def _toggle_maximize(self):
        if self._win.isMaximized():
            self._win.showNormal()
        else:
            self._win.showMaximized()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            # 若靠近顶部 5px 边缘交给窗口缩放处理
            if not self._win.isMaximized() and event.position().y() <= 5:
                super().mousePressEvent(event)
                return
            wh = self._win.windowHandle()
            if wh is not None:
                wh.startSystemMove()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._toggle_maximize()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


# ----------------- Main GUI Window (Plan B Modern Music Player) ----------------- #


class MainWindow(QMainWindow):
    RESIZE_MARGIN = 6

    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Window
            | Qt.WindowType.WindowMinMaxButtonsHint
        )
        self._dwm_applied = False
        self._resize_cursor_active = False
        self._force_quit = False
        self._updating_restart = False
        self._ipc_server = None
        self._latest_release_info = None
        self._update_check_worker = None
        self._update_dialog = None
        self._close_hint_shown = False

        self.config = load_config()
        app_paths.set_preview_cache_dir(self.config.get("preview_cache_dir", ""))
        music_api.configure_sources(self.config.get("sources", {}))
        self.library_dir, self._lib_fallback_changed, self._lib_fallback_msg = app_paths.resolve_library_dir(
            self.config.get("library_dir", "")
        )
        if self._lib_fallback_changed:
            self.config["library_dir"] = self.library_dir
            save_config(self.config)

        self.app_icon = create_app_icon()
        self.setWindowIcon(self.app_icon)

        self.search_results = []
        self.daily_songs = []
        self.daily_taste_artists = []
        self.daily_date = ""
        self.current_daily_index = -1
        self.all_local_songs = []
        self.displayed_local_songs = []
        self.favorite_songs = []
        self.displayed_favorite_songs = []
        self.active_playlist_source = "library"
        self.pending_favorite_keys = set()
        self.existing_pair_keys = set()
        self.existing_file_keys = set()
        self.cover_files_set = set()
        self.lyric_files_set = set()
        self.orphan_info = None
        self.diff_info = None
        self.current_playing_id = None
        self.nav_buttons = []
        self.only_show_duplicates = False
        self.only_show_unfavorited = False
        self.skip_favorites_in_library = bool(self.config.get("skip_favorites_in_library", True))
        self.dup_song_ids = set()
        self._last_lib_gb_val = 0.0
        self._last_lib_meta_txt = ""
        self.sort_col = -1
        self.sort_asc = True
        self.pending_undo = None  # {"batch_info", "deleted_records", "will_sync_del", "srv_cfg", "seconds_left", "label"}

        self.search_worker = None
        self.preview_worker = None
        self.stall_recover_worker = None
        self.online_meta_worker = None
        self.custom_online_lrc_cache = {}  # {(norm_title, norm_artist): lrc_text}
        self._daily_consec_errors = 0
        self._daily_play_req_id = 0
        self._stall_recover_token = 0
        self._next_daily_index = -1
        self._prefetching_daily_keys = set()
        self._bg_workers = []
        self._startup_cookie_worker = None
        self._qq_cookie_live_state = None
        self._qq_cookie_live_msg = ""
        self.daily_worker = None
        self.daily_dl_worker = None
        self.dl_worker = None
        self.fav_dl_worker = None
        self.embed_worker = None
        self.sync_worker = None
        self.srv_test_worker = None
        self.srv_mirror_worker = None

        self.cloud_worker = CloudQueueWorker(lambda: self.config.get("server", {}))
        self.cloud_worker.status_signal.connect(self.on_cloud_status_changed)
        self.cloud_worker.log_signal.connect(self.append_cloud_log)
        self.cloud_worker.start()

        # 5 秒删歌撤回倒计时
        self.undo_timer = QTimer(self)
        self.undo_timer.setInterval(1000)
        self.undo_timer.timeout.connect(self._on_undo_tick)

        self.filter_timer = QTimer(self)
        self.filter_timer.setSingleShot(True)
        self.filter_timer.setInterval(150)
        self.filter_timer.timeout.connect(self.apply_local_filter)

        self.fav_filter_timer = QTimer(self)
        self.fav_filter_timer.setSingleShot(True)
        self.fav_filter_timer.setInterval(150)
        self.fav_filter_timer.timeout.connect(self.apply_favorites_filter)

        self.resize(1260, 820)
        self.setMinimumSize(1020, 680)
        self._restore_window_geometry()

        self.setStyleSheet(build_app_stylesheet())
        self.init_ui()
        self.setWindowTitle(f"车载音乐管家 {APP_VERSION}")
        self.init_tray_icon()
        self.init_taskbar_player()
        self.init_shortcuts()
        self.load_local_library()
        self.restore_last_played_song()
        self.taskbar_player.apply_snapshot(self.player_bar.get_display_snapshot())
        self.refresh_usb_drives()
        self.refresh_cloud_badge_idle()
        self.load_daily_from_cache_or_ready()

        app_inst = QApplication.instance()
        if app_inst is not None:
            app_inst.installEventFilter(self)

        # 注册系统级全局快捷键（缩进托盘也能盲操切歌/暂停/删歌）
        self.hotkey_mgr = GlobalHotkeyManager(app_inst, self)
        self.hotkey_mgr.play_pause_triggered.connect(self.player_bar.toggle_play_pause)
        self.hotkey_mgr.next_triggered.connect(self.player_bar.play_next)
        self.hotkey_mgr.prev_triggered.connect(self.player_bar.play_previous)
        self.hotkey_mgr.delete_triggered.connect(self._on_global_hotkey_delete)
        self.hotkey_mgr.favorite_triggered.connect(self._on_global_hotkey_favorite)
        self.hotkey_mgr.register_all()

        # 启动后异步清理过期回收站、续传断网留存的云端任务，并后台核验 QQ 会员 Cookie
        if self._lib_fallback_changed and self._lib_fallback_msg:
            QTimer.singleShot(
                700,
                lambda: self.player_bar.lyric_label.setText(self._lib_fallback_msg)
                if not self.player_bar.lrc_times
                else None,
            )
        QTimer.singleShot(900, self._resume_persisted_cloud_tasks)
        QTimer.singleShot(1200, self._check_qq_cookie_on_startup)
        QTimer.singleShot(1800, lambda: music_api.cleanup_old_trash(self.library_dir, max_age_days=3))
        QTimer.singleShot(2000, lambda: app_updater.cleanup_old_update_artifacts_async(keep_version=APP_VERSION))
        QTimer.singleShot(3500, self._check_update_on_startup)

    def _track_bg_worker(self, worker):
        if worker not in self._bg_workers:
            self._bg_workers.append(worker)
        worker.finished.connect(lambda *_args, w=worker: self._release_bg_worker(w))
        return worker

    def _release_bg_worker(self, worker):
        if worker.isRunning():
            QTimer.singleShot(50, lambda w=worker: self._release_bg_worker(w))
            return
        if worker in self._bg_workers:
            self._bg_workers.remove(worker)
        worker.deleteLater()

    def _restore_window_geometry(self):
        geom = self.config.get("window_geometry")
        if isinstance(geom, list) and len(geom) == 4:
            x, y, w, h = [int(v) for v in geom]
            w = max(self.minimumWidth(), min(w, 3840))
            h = max(self.minimumHeight(), min(h, 2160))
            # 确保至少有一块屏幕包含窗口左上角附近，避免更换显示器后窗口跑到屏幕外
            valid_pos = False
            for scr in QApplication.screens():
                avail = scr.availableGeometry()
                if avail.left() - 100 <= x <= avail.right() - 120 and avail.top() - 20 <= y <= avail.bottom() - 120:
                    valid_pos = True
                    break
            self.resize(w, h)
            if valid_pos:
                self.move(x, y)

    def _resume_persisted_cloud_tasks(self):
        cnt = self.cloud_worker.load_persisted_tasks()
        if cnt > 0:
            self.append_cloud_log(
                f"[{datetime.now().strftime('%H:%M:%S')}] 已自动恢复上次离线留存的 {cnt} 项云端同步任务并开始续传..."
            )

    def _on_global_hotkey_delete(self):
        """系统级全局热键删歌（Ctrl+Alt+Backspace），支持后台托盘盲删 + 5秒撤回保护"""
        song = self.player_bar.current_song
        if not song:
            return
        from_tray = not self.isVisible() or not self.isActiveWindow()
        self.on_delete_current_playing(song, bypass_confirm=from_tray)
        if from_tray:
            self.tray_icon.showMessage(
                "已移除当前歌曲并切下一首",
                f"《{song.get('artist', '')} - {song.get('title', '')}》已移入回收站，5 秒内打开窗口可点「撤销恢复」。",
                QSystemTrayIcon.MessageIcon.Information,
                3000,
            )

    def _on_global_hotkey_favorite(self):
        """系统级全局热键收藏/取消收藏（Ctrl+Alt+L），支持后台托盘盲收"""
        from_tray = not self.isVisible() or not self.isActiveWindow()
        result_msg = self.toggle_current_playing_favorite()
        if from_tray and result_msg:
            self.tray_icon.showMessage(
                "我喜欢列表",
                result_msg,
                QSystemTrayIcon.MessageIcon.Information,
                2200,
            )

    def setWindowTitle(self, title):
        super().setWindowTitle(title)
        if hasattr(self, "title_bar") and self.title_bar is not None:
            self.title_bar.set_title(title)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._dwm_applied and sys.platform.startswith("win"):
            self._dwm_applied = True
            self._apply_win11_dwm_frame()

    def _apply_win11_dwm_frame(self):
        """启用 Windows 11 原生圆角窗口与暗黑细边框，无边框模式下依然保持精致阴影轮廓"""
        try:
            import ctypes
            hwnd = int(self.winId())
            dwm = ctypes.windll.dwmapi
            pref = ctypes.c_int(2)  # DWMWCP_ROUND
            dwm.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref))
            border_color = ctypes.c_uint(0x00362722)  # BGR for #222736
            dwm.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(border_color), ctypes.sizeof(border_color))
        except Exception:
            pass

    def changeEvent(self, event):
        if event.type() == QEvent.Type.WindowStateChange and hasattr(self, "title_bar"):
            self.title_bar.sync_max_icon(self.isMaximized())
        super().changeEvent(event)

    def _detect_resize_edges(self, local_pos):
        if self.isMaximized():
            return Qt.Edge(0)
        x, y = int(local_pos.x()), int(local_pos.y())
        w, h = self.width(), self.height()
        m = self.RESIZE_MARGIN
        edges = Qt.Edge(0)
        if x <= m:
            edges |= Qt.Edge.LeftEdge
        elif x >= w - m:
            edges |= Qt.Edge.RightEdge
        if y <= m:
            edges |= Qt.Edge.TopEdge
        elif y >= h - m:
            edges |= Qt.Edge.BottomEdge
        return edges

    def _cursor_for_edges(self, edges):
        left = bool(edges & Qt.Edge.LeftEdge)
        right = bool(edges & Qt.Edge.RightEdge)
        top = bool(edges & Qt.Edge.TopEdge)
        bottom = bool(edges & Qt.Edge.BottomEdge)
        if (left and top) or (right and bottom):
            return Qt.CursorShape.SizeFDiagCursor
        if (right and top) or (left and bottom):
            return Qt.CursorShape.SizeBDiagCursor
        if left or right:
            return Qt.CursorShape.SizeHorCursor
        if top or bottom:
            return Qt.CursorShape.SizeVerCursor
        return None

    def eventFilter(self, obj, event):
        etype = event.type()
        # 空格键播放/暂停（焦点不在输入框或按钮上时生效）
        if etype == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Space and self.isActiveWindow():
            focus_w = QApplication.focusWidget()
            if not isinstance(focus_w, (QLineEdit, QTextEdit, QPushButton, QComboBox, QCheckBox)):
                self.player_bar.toggle_play_pause()
                return True

        if etype in (QEvent.Type.MouseMove, QEvent.Type.MouseButtonPress) and self.isVisible() and not self.isMaximized():
            if isinstance(obj, QWidget) and obj.window() is self:
                gpos = event.globalPosition().toPoint()
                lpos = self.mapFromGlobal(gpos)
                if self.rect().contains(lpos):
                    edges = self._detect_resize_edges(lpos)
                    if etype == QEvent.Type.MouseMove:
                        cur_shape = self._cursor_for_edges(edges)
                        if cur_shape is not None:
                            self.setCursor(cur_shape)
                            self._resize_cursor_active = True
                        elif self._resize_cursor_active:
                            self.unsetCursor()
                            self._resize_cursor_active = False
                    elif etype == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton and edges:
                        wh = self.windowHandle()
                        if wh is not None:
                            wh.startSystemResize(edges)
                            return True
        return super().eventFilter(obj, event)

    def init_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        outer_layout = QVBoxLayout(central)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        # ---- 顶部无边框一体暗黑标题栏 (32px) ----
        self.title_bar = CustomTitleBar(self, self.app_icon)
        outer_layout.addWidget(self.title_bar)

        # ---- 中上部主体：左侧导航 + 中间页面栈 + 右侧沉浸歌词抽屉 ----
        body_row = QHBoxLayout()
        body_row.setContentsMargins(0, 0, 0, 0)
        body_row.setSpacing(0)

        # 1. 左侧精简导航栏 (210px)
        self.sidebar = self._build_sidebar()
        body_row.addWidget(self.sidebar)

        # 2. 中间内容页面栈
        self.pages = QStackedWidget()
        self.pages.setStyleSheet("QStackedWidget { background-color: #0f1117; }")

        self.page_library = QWidget()
        self.page_favorites = QWidget()
        self.page_daily = QWidget()
        self.page_search = QWidget()
        self.page_server = QWidget()
        self.page_usb = QWidget()

        self.init_library_page()
        self.init_favorites_page()
        self.init_daily_page()
        self.init_search_page()
        self.init_server_page()
        self.init_usb_page()

        self.pages.addWidget(self.page_library)
        self.pages.addWidget(self.page_favorites)
        self.pages.addWidget(self.page_daily)
        self.pages.addWidget(self.page_search)
        self.pages.addWidget(self.page_server)
        self.pages.addWidget(self.page_usb)
        body_row.addWidget(self.pages, 1)

        # 3. 右侧可展开沉浸歌词抽屉 (310px)
        self.lyric_drawer = LyricDrawerPanel()
        show_drawer = bool(self.config.get("show_lyric_drawer", True))
        self.lyric_drawer.setVisible(show_drawer)
        self.lyric_drawer.close_requested.connect(self.toggle_lyric_drawer)
        body_row.addWidget(self.lyric_drawer)

        outer_layout.addLayout(body_row, 1)

        # ---- 删歌 5 秒可撤销轻提示条（平时隐藏，贴合在播放栏正上方） ----
        self.undo_bar = QFrame()
        self.undo_bar.setFixedHeight(38)
        self.undo_bar.setStyleSheet(
            "QFrame { background-color: #241c12; border-top: 1px solid #78350f; }"
        )
        self.undo_bar.setVisible(False)
        ub_layout = QHBoxLayout(self.undo_bar)
        ub_layout.setContentsMargins(18, 4, 18, 4)
        ub_layout.setSpacing(12)

        self.undo_msg_label = QLabel("")
        self.undo_msg_label.setStyleSheet("color: #fde68a; font-size: 12px; font-weight: 600; background: transparent;")

        self.btn_undo_restore = QPushButton(" 撤销恢复")
        self.btn_undo_restore.setProperty("variant", "primary")
        self.btn_undo_restore.setIcon(make_icon("refresh", "#ffffff", 13))
        self.btn_undo_restore.setIconSize(QSize(13, 13))
        self.btn_undo_restore.setStyleSheet("padding: 4px 12px; font-size: 12px;")
        self.btn_undo_restore.clicked.connect(self.undo_last_delete)

        self.btn_undo_commit_now = QPushButton("立即提交")
        self.btn_undo_commit_now.setProperty("variant", "ghost")
        self.btn_undo_commit_now.setStyleSheet("color: #94a3b8; font-size: 12px; padding: 4px 8px;")
        self.btn_undo_commit_now.clicked.connect(self._commit_pending_delete)

        ub_layout.addWidget(self.undo_msg_label, 1)
        ub_layout.addWidget(self.btn_undo_restore)
        ub_layout.addWidget(self.btn_undo_commit_now)
        outer_layout.addWidget(self.undo_bar)

        # ---- 底部常驻播放栏 ----
        self.player_bar = MusicPlayerBar(
            self.library_dir,
            initial_volume=self.config.get("player_volume", 70),
            initial_mode=self.config.get("player_mode", "shuffle"),
            fast_delete=self.config.get("fast_delete", False),
        )
        self.player_bar.set_lyrics_active(show_drawer)
        self.player_bar.song_changed.connect(self.on_player_song_changed)
        self.player_bar.playback_state_changed.connect(self.on_player_state_changed)
        self.player_bar.delete_current_requested.connect(self.on_delete_current_playing)
        self.player_bar.settings_changed.connect(self.save_player_settings)
        self.player_bar.lyrics_loaded.connect(self._on_player_lyrics_loaded)
        self.player_bar.lyric_index_changed.connect(self.lyric_drawer.highlight_line)
        self.player_bar.lyric_drawer_toggled.connect(self.toggle_lyric_drawer)
        self.player_bar.locate_current_requested.connect(self.locate_current_playing_song)
        self.player_bar.online_next_requested.connect(self.on_daily_online_next)
        self.player_bar.online_prev_requested.connect(self.on_daily_online_prev)
        self.player_bar.online_stall_detected.connect(self.on_online_stream_stalled)
        self.player_bar.favorite_toggled.connect(self.toggle_current_playing_favorite)
        self.lyric_drawer.seek_requested.connect(self.player_bar.seek_to)
        self.lyric_drawer.replace_lyric_requested.connect(self.open_replace_lyric_for_current)
        self.lyric_drawer.lyric_offset_step_requested.connect(self.on_drawer_lyric_offset_step)
        self.lyric_drawer.lyric_offset_reset_requested.connect(self.on_drawer_lyric_offset_reset)
        self.lyric_drawer.lyric_offset_save_requested.connect(self.on_drawer_lyric_offset_save)
        outer_layout.addWidget(self.player_bar)

        self.switch_page(PAGE_LIBRARY)

    def _build_sidebar(self):
        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(212)
        sb = QVBoxLayout(sidebar)
        sb.setContentsMargins(14, 18, 14, 14)
        sb.setSpacing(6)

        # Brand 头部
        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)
        logo_lbl = QLabel()
        logo_lbl.setFixedSize(36, 36)
        logo_lbl.setPixmap(self.app_icon.pixmap(36, 36))

        brand_text = QVBoxLayout()
        brand_text.setSpacing(1)
        b_title = QLabel("车载音乐管家")
        b_title.setStyleSheet("color: #f8fafc; font-size: 14px; font-weight: 700;")
        b_ver = QLabel(f"Desktop Player {APP_VERSION}")
        b_ver.setStyleSheet("color: #64748b; font-size: 11px;")
        brand_text.addWidget(b_title)
        brand_text.addWidget(b_ver)

        brand_row.addWidget(logo_lbl)
        brand_row.addLayout(brand_text)
        brand_row.addStretch()
        sb.addLayout(brand_row)

        sb.addSpacing(14)

        sec_lbl = QLabel("音乐空间")
        sec_lbl.setStyleSheet("color: #475569; font-size: 11px; font-weight: 700; padding-left: 10px; letter-spacing: 1px;")
        sb.addWidget(sec_lbl)

        nav_defs = [
            ("music", " 我的音乐库", PAGE_LIBRARY),
            ("heart", " 我喜欢", PAGE_FAVORITES),
            ("spark", " 每日推荐", PAGE_DAILY),
            ("search", " 在线搜歌下载", PAGE_SEARCH),
            ("cloud", " 云端服务器", PAGE_SERVER),
            ("usb", " 车载 U 盘", PAGE_USB),
        ]
        self.nav_buttons = []
        self.nav_fav_btn = None
        for icon_name, label, page_idx in nav_defs:
            btn = QPushButton(label)
            btn.setProperty("nav", True)
            btn.setProperty("icon_name", icon_name)
            btn.setIcon(make_icon(icon_name, "#94a3b8", 17))
            btn.setIconSize(QSize(17, 17))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _chk=False, i=page_idx: self.switch_page(i))
            sb.addWidget(btn)
            self.nav_buttons.append(btn)
            if page_idx == PAGE_FAVORITES:
                self.nav_fav_btn = btn

        sb.addStretch()

        # 底部状态卡片（曲库摘要 + 云端指示灯 + 快捷操作）
        status_card = QFrame()
        status_card.setProperty("card", True)
        sc = QVBoxLayout(status_card)
        sc.setContentsMargins(12, 12, 12, 12)
        sc.setSpacing(8)

        self.sb_lib_summary = QLabel("0 首 · 0.00 GB")
        self.sb_lib_summary.setStyleSheet("color: #e2e8f0; font-size: 12px; font-weight: 600;")
        sc.addWidget(self.sb_lib_summary)

        # 云端状态点击跳转
        cloud_row = QHBoxLayout()
        cloud_row.setSpacing(6)
        self.cloud_dot = QLabel("●")
        self.cloud_dot.setStyleSheet("color: #64748b; font-size: 10px;")
        self.cloud_status_btn = QPushButton("云端未配置")
        self.cloud_status_btn.setProperty("variant", "ghost")
        self.cloud_status_btn.setStyleSheet("text-align: left; padding: 2px 4px; font-size: 12px; color: #94a3b8;")
        self.cloud_status_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cloud_status_btn.clicked.connect(lambda: self.switch_page(PAGE_SERVER))
        cloud_row.addWidget(self.cloud_dot)
        cloud_row.addWidget(self.cloud_status_btn, 1)
        sc.addLayout(cloud_row)

        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet("background-color: #222736;")
        sc.addWidget(sep)

        self.lib_btn = QPushButton(" 切换曲库目录")
        self.lib_btn.setProperty("variant", "ghost")
        self.lib_btn.setIcon(make_icon("folder", "#94a3b8", 15))
        self.lib_btn.setIconSize(QSize(15, 15))
        self.lib_btn.setStyleSheet("text-align: left; padding: 5px 6px; font-size: 12px;")
        self.lib_btn.setToolTip(self.library_dir)
        self.lib_btn.clicked.connect(self.choose_library_dir)
        sc.addWidget(self.lib_btn)

        self.sb_lib_path = QLabel(self._format_library_path_label(self.library_dir))
        self.sb_lib_path.setStyleSheet("color: #64748b; font-size: 11px; padding: 0 6px 2px 6px;")
        self.sb_lib_path.setToolTip(self.library_dir)
        sc.addWidget(self.sb_lib_path)

        self.btn_to_tray = QPushButton(" 最小化后台听歌")
        self.btn_to_tray.setProperty("variant", "ghost")
        self.btn_to_tray.setIcon(make_icon("tray", "#94a3b8", 15))
        self.btn_to_tray.setIconSize(QSize(15, 15))
        self.btn_to_tray.setStyleSheet("text-align: left; padding: 5px 6px; font-size: 12px;")
        self.btn_to_tray.setToolTip("隐藏到右下角系统托盘，右键托盘可随时切歌或删歌")
        self.btn_to_tray.clicked.connect(self.minimize_to_tray)
        sc.addWidget(self.btn_to_tray)

        self.btn_check_update = QPushButton(f" 检查更新 ({APP_VERSION})")
        self.btn_check_update.setProperty("variant", "ghost")
        self.btn_check_update.setIcon(make_icon("update", "#94a3b8", 15))
        self.btn_check_update.setIconSize(QSize(15, 15))
        self.btn_check_update.setStyleSheet("text-align: left; padding: 5px 6px; font-size: 12px; color: #94a3b8;")
        self.btn_check_update.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_check_update.setToolTip("检查 GitHub Releases 新版本并支持一键下载重启升级")
        self.btn_check_update.clicked.connect(self.open_update_dialog)
        sc.addWidget(self.btn_check_update)

        sb.addWidget(status_card)
        return sidebar

    def switch_page(self, index):
        self.pages.setCurrentIndex(index)
        for i, btn in enumerate(self.nav_buttons):
            active = (i == index)
            btn.setProperty("active", active)
            icon_name = btn.property("icon_name")
            btn.setIcon(make_icon(icon_name, "#38bdf8" if active else "#94a3b8", 17))
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        # 首次切换到「每日推荐」且当日尚无列表时，自动开始生成
        if index == PAGE_DAILY and not self.daily_songs:
            if not (self.daily_worker and self.daily_worker.isRunning()):
                self.refresh_daily_recommendations(force=False)

    def toggle_lyric_drawer(self):
        new_vis = not self.lyric_drawer.isVisible()
        self.lyric_drawer.setVisible(new_vis)
        self.player_bar.set_lyrics_active(new_vis)
        self.config["show_lyric_drawer"] = new_vis
        save_config(self.config)

    # ----------------- 快捷键与托盘 ----------------- #

    def init_shortcuts(self):
        sc_del = QShortcut(QKeySequence("Ctrl+Delete"), self)
        sc_del.activated.connect(
            lambda: self.on_delete_current_playing(self.player_bar.current_song) if self.player_bar.current_song else None
        )
        sc_next = QShortcut(QKeySequence("Ctrl+Right"), self)
        sc_next.activated.connect(self.player_bar.play_next)
        sc_prev = QShortcut(QKeySequence("Ctrl+Left"), self)
        sc_prev.activated.connect(self.player_bar.play_previous)
        sc_fav = QShortcut(QKeySequence("Ctrl+L"), self)
        sc_fav.activated.connect(self.toggle_current_playing_favorite)

    def init_tray_icon(self):
        self.tray_icon = QSystemTrayIcon(self.app_icon, self)
        self.tray_icon.setToolTip(f"车载音乐管家 {APP_VERSION}")

        menu = QMenu()
        self.tray_now_action = QAction("未在播放", self)
        self.tray_now_action.setEnabled(False)
        menu.addAction(self.tray_now_action)
        menu.addSeparator()

        self.tray_play_action = QAction("播放 / 暂停", self)
        self.tray_play_action.triggered.connect(self.player_bar.toggle_play_pause)
        menu.addAction(self.tray_play_action)

        tray_next = QAction("下一首", self)
        tray_next.triggered.connect(self.player_bar.play_next)
        menu.addAction(tray_next)

        self.tray_fav_action = QAction("收藏当前歌曲", self)
        self.tray_fav_action.triggered.connect(self.toggle_current_playing_favorite)
        menu.addAction(self.tray_fav_action)

        tray_del = QAction("删除当前歌曲并切下一首", self)
        tray_del.triggered.connect(
            lambda: self.on_delete_current_playing(self.player_bar.current_song) if self.player_bar.current_song else None
        )
        menu.addAction(tray_del)
        menu.addSeparator()

        self.tray_taskbar_action = QAction("显示任务栏播放条", self)
        self.tray_taskbar_action.setCheckable(True)
        self.tray_taskbar_action.setChecked(bool(self.config.get("show_taskbar_player", True)))
        self.tray_taskbar_action.triggered.connect(self.set_taskbar_player_enabled)
        menu.addAction(self.tray_taskbar_action)

        self.tray_update_action = QAction("检查更新...", self)
        self.tray_update_action.triggered.connect(self.open_update_dialog)
        menu.addAction(self.tray_update_action)

        tray_show = QAction("打开主界面", self)
        tray_show.triggered.connect(self.restore_from_tray)
        menu.addAction(tray_show)

        tray_quit = QAction("彻底退出", self)
        tray_quit.triggered.connect(self.quit_application)
        menu.addAction(tray_quit)

        self.tray_icon.setContextMenu(menu)
        self.tray_icon.activated.connect(
            lambda reason: self.restore_from_tray()
            if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick)
            else None
        )
        self.tray_icon.show()

    def minimize_to_tray(self):
        self.hide()
        self.tray_icon.showMessage(
            "车载音乐管家后台听歌中",
            "已最小化到系统托盘，右键托盘图标可随时切歌或删除不好听的歌。",
            QSystemTrayIcon.MessageIcon.Information,
            2500,
        )

    def restore_from_tray(self):
        if self.isMinimized():
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        if self.isMaximized():
            self.showMaximized()
        else:
            self.showNormal()
        self.raise_()
        self.activateWindow()
        if sys.platform.startswith("win"):
            try:
                import ctypes
                ctypes.windll.user32.SetForegroundWindow(int(self.winId()))
            except Exception:
                pass

    def init_taskbar_player(self):
        self.taskbar_player = TaskbarMiniPlayer()
        self.taskbar_player.restore_window_requested.connect(self.restore_from_tray)
        self.taskbar_player.favorite_clicked.connect(self.toggle_current_playing_favorite)
        self.taskbar_player.prev_clicked.connect(self.player_bar.play_previous)
        self.taskbar_player.play_pause_clicked.connect(self.player_bar.toggle_play_pause)
        self.taskbar_player.next_clicked.connect(self.player_bar.play_next)
        self.taskbar_player.mode_clicked.connect(self.player_bar.cycle_play_mode)
        self.taskbar_player.hide_requested.connect(lambda: self.set_taskbar_player_enabled(False))
        self.taskbar_player.quit_requested.connect(self.quit_application)

        self.player_bar.display_info_changed.connect(self.taskbar_player.update_song_info)
        self.player_bar.lyric_text_changed.connect(self.taskbar_player.update_lyric)
        self.player_bar.playback_state_changed.connect(self.taskbar_player.update_playback_state)
        self.player_bar.favorite_state_changed.connect(self.taskbar_player.update_favorite_state)
        self.player_bar.play_mode_changed.connect(self.taskbar_player.update_play_mode)

        self.taskbar_player.apply_snapshot(self.player_bar.get_display_snapshot())
        self.taskbar_player.set_user_enabled(bool(self.config.get("show_taskbar_player", True)))

    def set_taskbar_player_enabled(self, enabled):
        enabled = bool(enabled)
        self.config["show_taskbar_player"] = enabled
        save_config(self.config)
        if hasattr(self, "tray_taskbar_action"):
            self.tray_taskbar_action.blockSignals(True)
            self.tray_taskbar_action.setChecked(enabled)
            self.tray_taskbar_action.blockSignals(False)
        if hasattr(self, "taskbar_player") and self.taskbar_player is not None:
            self.taskbar_player.set_user_enabled(enabled)

    def quit_application(self):
        self._force_quit = True
        self.close()

    def _check_update_on_startup(self):
        if not self.config.get("auto_check_update", True):
            return
        if self._update_check_worker and self._update_check_worker.isRunning():
            return
        self._update_check_worker = UpdateCheckWorker()
        self._update_check_worker.finished_signal.connect(self._on_startup_update_checked)
        self._update_check_worker.start()

    def _on_startup_update_checked(self, info, err):
        if err or info is None:
            return
        self._apply_release_badge(info, notify_tray=True)

    def _apply_release_badge(self, info, notify_tray=False):
        self._latest_release_info = info
        if info is None or not app_updater.is_newer_version(info.tag_name, APP_VERSION):
            if hasattr(self, "btn_check_update"):
                self.btn_check_update.setText(f" 检查更新 ({APP_VERSION})")
                self.btn_check_update.setIcon(make_icon("update", "#94a3b8", 15))
                self.btn_check_update.setStyleSheet("text-align: left; padding: 5px 6px; font-size: 12px; color: #94a3b8;")
            if hasattr(self, "tray_update_action"):
                self.tray_update_action.setText("检查更新...")
            return

        if hasattr(self, "btn_check_update"):
            self.btn_check_update.setText(f" 发现新版 {info.tag_name}")
            self.btn_check_update.setIcon(make_icon("update", "#38bdf8", 15))
            self.btn_check_update.setStyleSheet("text-align: left; padding: 5px 6px; font-size: 12px; color: #38bdf8; font-weight: 700;")
        if hasattr(self, "tray_update_action"):
            self.tray_update_action.setText(f"更新至 {info.tag_name}...")
        if notify_tray and hasattr(self, "tray_icon"):
            self.tray_icon.showMessage(
                f"发现新版本 {info.tag_name}",
                "点击左侧栏「发现新版」或托盘菜单即可一键更新并重启。",
                QSystemTrayIcon.MessageIcon.Information,
                4000,
            )

    def open_update_dialog(self):
        self.restore_from_tray()
        if self._update_dialog is not None and self._update_dialog.isVisible():
            self._update_dialog.raise_()
            self._update_dialog.activateWindow()
            return
        dlg = UpdateDialog(self, initial_info=self._latest_release_info)
        self._update_dialog = dlg
        dlg.exec()
        self._update_dialog = None

    def _collect_running_workers(self):
        running_workers = []
        if self.dl_worker and self.dl_worker.isRunning():
            running_workers.append(("下载队列", self.dl_worker))
        if self.daily_dl_worker and self.daily_dl_worker.isRunning():
            running_workers.append(("每日推荐入库队列", self.daily_dl_worker))
        if self.fav_dl_worker and self.fav_dl_worker.isRunning():
            running_workers.append(("收藏下载队列", self.fav_dl_worker))
        if self.sync_worker and self.sync_worker.isRunning():
            running_workers.append(("U 盘同步", self.sync_worker))
        if self.embed_worker and self.embed_worker.isRunning():
            running_workers.append(("ID3 标签写入", self.embed_worker))
        if self.srv_mirror_worker and self.srv_mirror_worker.isRunning():
            running_workers.append(("服务器镜像同步", self.srv_mirror_worker))
        if self.cloud_worker.has_pending():
            running_workers.append(("云端自动上传/删除队列", self.cloud_worker))
        return running_workers

    def confirm_update_restart(self, parent_widget=None):
        running_workers = self._collect_running_workers()
        if not running_workers:
            return True
        names = "、".join(n for n, _ in running_workers)
        ans = QMessageBox.question(
            parent_widget or self,
            "任务仍在运行",
            f"当前正在执行【{names}】，立即更新重启会中断当前任务（未完成的云端任务已持久化，新版本启动后将自动续传）。\n确定立即更新并重启吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return ans == QMessageBox.StandardButton.Yes

    def execute_update_restart(self):
        self._updating_restart = True
        self._force_quit = True
        self.close()

    # ----------------- 播放器事件联动 ----------------- #

    def save_player_settings(self):
        self.config["player_volume"] = self.player_bar.get_volume()
        self.config["player_mode"] = self.player_bar.play_mode
        self.config["fast_delete"] = self.player_bar.is_fast_delete_enabled()
        save_config(self.config)

    def on_player_song_changed(self, song):
        sid = song.get("id")
        sfile = song.get("file", "")
        self.current_playing_id = sid
        self.current_daily_index = -1
        self._highlight_daily_row()
        title = song.get("title", "")
        artist = song.get("artist", "")
        self.setWindowTitle(f"▶ {artist} - {title} | 车载音乐管家")
        self.tray_now_action.setText(f"正在播放: {artist} - {title}")
        self.tray_icon.setToolTip(f"正在播放: {artist} - {title}")
        self._highlight_playing_row()
        self.refresh_player_favorite_state()

        if self.config.get("last_song_id") != sid or self.config.get("last_song_file") != sfile:
            self.config["last_song_id"] = sid
            self.config["last_song_file"] = sfile
            save_config(self.config)

    def on_player_state_changed(self, playing):
        self.tray_play_action.setText("暂停" if playing else "播放")

    def _highlight_table_playing_row(self, table, songs):
        bold_font = QFont("Microsoft YaHei UI", 10, QFont.Weight.Bold)
        normal_font = QFont("Microsoft YaHei UI", 10)
        for row, s in enumerate(songs):
            item = table.item(row, 1)
            if not item:
                continue
            title = s.get("title", "")
            if self.current_playing_id is not None and s.get("id") == self.current_playing_id:
                item.setText(f"▶  {title}")
                item.setForeground(QColor("#38bdf8"))
                item.setFont(bold_font)
            else:
                item.setText(title)
                item.setForeground(QColor("#f1f5f9"))
                item.setFont(normal_font)

    def _highlight_playing_row(self):
        self._highlight_table_playing_row(self.lib_table, self.displayed_local_songs)
        if hasattr(self, "fav_table"):
            self._highlight_table_playing_row(self.fav_table, self.displayed_favorite_songs)

    def _locate_song_in_specific_table(self, table, songs, song_id):
        if song_id is None:
            return False
        for row, s in enumerate(songs):
            if s.get("id") == song_id:
                item = table.item(row, 1)
                if item:
                    table.clearSelection()
                    table.selectRow(row)
                    table.setCurrentCell(row, 1)
                    table.scrollToItem(item, QAbstractItemView.ScrollHint.PositionAtCenter)
                    return True
        return False

    def locate_song_in_table(self, song_id):
        return self._locate_song_in_specific_table(self.lib_table, self.displayed_local_songs, song_id)

    def locate_song_in_fav_table(self, song_id):
        return self._locate_song_in_specific_table(self.fav_table, self.displayed_favorite_songs, song_id)

    def locate_current_playing_song(self):
        if self.current_playing_id is None:
            if self.player_bar.is_preview_mode and self.player_bar.online_list_active:
                self.switch_page(PAGE_DAILY)
            return
        if self.active_playlist_source == "favorites" and any(
            s.get("id") == self.current_playing_id for s in self.favorite_songs
        ):
            self.switch_page(PAGE_FAVORITES)
            if not self.locate_song_in_fav_table(self.current_playing_id):
                if self.fav_filter_input.text().strip():
                    self.fav_filter_input.clear()
                    self.apply_favorites_filter()
                    self.locate_song_in_fav_table(self.current_playing_id)
            return
        self.switch_page(PAGE_LIBRARY)
        if not self.locate_song_in_table(self.current_playing_id):
            need_refilter = False
            if self.only_show_unfavorited:
                self.btn_filter_unfav.blockSignals(True)
                self.btn_filter_unfav.setChecked(False)
                self.btn_filter_unfav.blockSignals(False)
                self.only_show_unfavorited = False
                need_refilter = True
            # 若过滤框筛掉了当前歌，清空过滤后再定位
            if self.filter_input.text().strip():
                self.filter_input.clear()
                need_refilter = True
            if need_refilter:
                self.apply_local_filter()
            self.locate_song_in_table(self.current_playing_id)

    def restore_last_played_song(self):
        last_id = self.config.get("last_song_id")
        last_file = (self.config.get("last_song_file") or "").lower()
        if last_id is None and not last_file:
            return

        target_song = None
        for s in self.all_local_songs:
            if last_id is not None and s.get("id") == last_id:
                target_song = s
                break
        if target_song is None and last_file:
            for s in self.all_local_songs:
                if (s.get("file") or "").lower() == last_file:
                    target_song = s
                    break

        if not target_song:
            return

        self.player_bar.play_song(target_song, record_history=False, auto_play=False)
        target_id = target_song.get("id")
        QTimer.singleShot(80, lambda: self.locate_song_in_table(target_id))

    def _schedule_undo_delete(self, batch_info, deleted_records, will_sync_del, srv_cfg, label_text):
        """启动 5 秒可撤销倒计时；若前一条还在倒计时则先提交前一条到云端"""
        if self.pending_undo is not None:
            self._commit_pending_delete()

        self.pending_undo = {
            "batch_info": batch_info,
            "deleted_records": deleted_records,
            "will_sync_del": will_sync_del,
            "srv_cfg": srv_cfg,
            "seconds_left": 5,
            "label": label_text,
        }
        self._update_undo_bar_text()
        self.undo_bar.setVisible(True)
        self.undo_timer.start()

    def _update_undo_bar_text(self):
        if not self.pending_undo:
            return
        sec = self.pending_undo["seconds_left"]
        lbl = self.pending_undo["label"]
        if self.pending_undo["will_sync_del"]:
            self.undo_msg_label.setText(f"已移入本地回收站：{lbl}  ·  {sec} 秒后自动同步删除服务器")
        else:
            self.undo_msg_label.setText(f"已移入本地回收站：{lbl}  ·  {sec} 秒内可点击右侧撤销恢复")

    def _on_undo_tick(self):
        if not self.pending_undo:
            self.undo_timer.stop()
            self.undo_bar.setVisible(False)
            return
        self.pending_undo["seconds_left"] -= 1
        if self.pending_undo["seconds_left"] <= 0:
            self._commit_pending_delete()
        else:
            self._update_undo_bar_text()

    def _commit_pending_delete(self):
        """倒计时结束或退出前提交待删记录到云端队列，并写入每日推荐避雷黑名单"""
        self.undo_timer.stop()
        self.undo_bar.setVisible(False)
        pending = self.pending_undo
        self.pending_undo = None
        if not pending:
            return
        if pending["deleted_records"]:
            try:
                daily_recommend.add_to_blacklist(pending["deleted_records"])
            except Exception:
                pass
        if pending["will_sync_del"] and pending["deleted_records"]:
            self.cloud_worker.enqueue("delete", pending["srv_cfg"], self.library_dir, pending["deleted_records"])
            self.append_cloud_log(
                f"[{datetime.now().strftime('%H:%M:%S')}] 已提交云端删除队列: {pending['label']}"
            )

    def undo_last_delete(self):
        """5 秒内撤销最近一次删歌：本地完整恢复文件与清单，且完全不触碰服务器"""
        self.undo_timer.stop()
        self.undo_bar.setVisible(False)
        pending = self.pending_undo
        self.pending_undo = None
        if not pending:
            return

        if pending.get("deleted_records"):
            try:
                daily_recommend.remove_from_blacklist(pending["deleted_records"])
            except Exception:
                pass

        restored_cnt, first_song = music_api.restore_soft_deleted_batch(self.library_dir, pending["batch_info"])
        self.load_local_library()
        self.analyze_diff()
        if first_song:
            self.player_bar.play_song(first_song, record_history=False, auto_play=True)
            self.locate_song_in_table(first_song.get("id"))
        self.append_cloud_log(
            f"[{datetime.now().strftime('%H:%M:%S')}] 已撤销删除，原样恢复 {restored_cnt} 首歌曲（未删除服务器）"
        )

    def on_delete_current_playing(self, song, bypass_confirm=False):
        if not song:
            return

        title = song.get("title", "")
        artist = song.get("artist", "")
        srv_cfg = self._get_server_cfg()
        will_sync_del = self._is_server_ready(srv_cfg) and srv_cfg.get("auto_delete", True)

        if not bypass_confirm and not self.player_bar.is_fast_delete_enabled():
            sync_note = "（5 秒后同步删除服务器；期间可随时点撤销）" if will_sync_del else "（仅移除本地；5 秒内可撤销）"
            ans = QMessageBox.question(
                self,
                "删除当前歌曲并切下一首",
                f"确定移除这首歌曲吗？{sync_note}\n\n• {artist} - {title}\n\n提示：勾选右下角「极速免确认」后下次可一键秒删。",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return

        cur, nxt = self.player_bar.prepare_delete_current()
        if not cur:
            return

        batch_info, deleted_records, errors = music_api.soft_delete_songs(self.library_dir, [cur.get("id")])

        self.load_local_library()
        self.analyze_diff()

        if not deleted_records or not batch_info:
            QMessageBox.warning(
                self,
                "删除失败",
                "音频文件暂时被占用，未能移除（已保留清单且未删服务器文件）：\n" + "\n".join(errors[:3]),
            )
            self.player_bar.play_song(cur, record_history=False)
            return

        if nxt:
            self.player_bar.play_song(nxt, record_history=False)
        else:
            self.current_playing_id = None
            self.setWindowTitle(f"车载音乐管家 {APP_VERSION}")

        self._schedule_undo_delete(batch_info, deleted_records, will_sync_del, srv_cfg, f"《{artist} - {title}》")

    # ----------------- Page 0: 我的音乐库 ----------------- #

    def init_library_page(self):
        layout = QVBoxLayout(self.page_library)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(14)

        # 顶栏标题 + 曲库摘要 + 维护按钮
        header_row = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(3)

        page_title = QLabel("我的音乐库")
        page_title.setStyleSheet("color: #f8fafc; font-size: 20px; font-weight: 700;")
        self.lib_meta_label = QLabel("正在加载本地曲库...")
        self.lib_meta_label.setStyleSheet("color: #64748b; font-size: 12px;")
        title_col.addWidget(page_title)
        title_col.addWidget(self.lib_meta_label)

        header_row.addLayout(title_col)
        header_row.addStretch()

        self.btn_clean_orphans = QPushButton(" 清理冗余")
        self.btn_clean_orphans.setProperty("variant", "warning")
        self.btn_clean_orphans.setIcon(make_icon("clean", "#fbbf24", 14))
        self.btn_clean_orphans.setIconSize(QSize(14, 14))
        self.btn_clean_orphans.setVisible(False)
        self.btn_clean_orphans.clicked.connect(self.clean_orphan_files_action)

        self.btn_batch_embed = QPushButton(" 批量写 ID3")
        self.btn_batch_embed.setIcon(make_icon("tag", "#cbd5e1", 15))
        self.btn_batch_embed.setIconSize(QSize(15, 15))
        self.btn_batch_embed.setToolTip("将封面和歌词写入存量 MP3 的 ID3v2.3 标签，适配所有原车车机")
        self.btn_batch_embed.clicked.connect(self.start_batch_embed)

        self.btn_clean_unfav = QPushButton(" 清理未收藏")
        self.btn_clean_unfav.setProperty("variant", "danger")
        self.btn_clean_unfav.setIcon(make_icon("trash", "#fca5a5", 14))
        self.btn_clean_unfav.setIconSize(QSize(14, 14))
        self.btn_clean_unfav.setToolTip("统一清理所有未加入「我喜欢」的歌曲，完整保留「我喜欢」列表（支持 5 秒撤销）")
        self.btn_clean_unfav.clicked.connect(self.cleanup_unfavorited_songs)

        self.btn_refresh_lib = QPushButton(" 刷新")
        self.btn_refresh_lib.setIcon(make_icon("refresh", "#cbd5e1", 15))
        self.btn_refresh_lib.setIconSize(QSize(15, 15))
        self.btn_refresh_lib.clicked.connect(self.load_local_library)

        header_row.addWidget(self.btn_clean_orphans)
        header_row.addWidget(self.btn_batch_embed)
        header_row.addWidget(self.btn_clean_unfav)
        header_row.addWidget(self.btn_refresh_lib)
        layout.addLayout(header_row)

        # 搜索过滤 + 曲目操作条
        action_bar = QHBoxLayout()
        action_bar.setSpacing(8)
        self.filter_input = QLineEdit()
        self.filter_input.setPlaceholderText("搜索本地曲库（歌名、歌手或专辑），双击任意歌曲立即播放...")
        self.filter_input.textChanged.connect(lambda: self.filter_timer.start())

        self.btn_filter_unfav = QPushButton(" 仅看未收藏 (0)")
        self.btn_filter_unfav.setCheckable(True)
        self.btn_filter_unfav.setProperty("variant", "ghost")
        self.btn_filter_unfav.setIcon(make_icon("heart", "#94a3b8", 14))
        self.btn_filter_unfav.setIconSize(QSize(14, 14))
        self.btn_filter_unfav.setStyleSheet(
            "QPushButton { border: 1px solid #2c3345; padding: 7px 10px; font-size: 12px; }"
            "QPushButton:checked { background-color: #162436; color: #38bdf8; border-color: #0284c7; }"
        )
        self.btn_filter_unfav.setToolTip("仅显示尚未加入「我喜欢」的待筛选歌曲，方便逐首试听或集中清理")
        self.btn_filter_unfav.toggled.connect(self.on_toggle_unfavorited_filter)

        self.chk_skip_fav_play = QCheckBox("跳过已喜欢")
        self.chk_skip_fav_play.setChecked(self.skip_favorites_in_library)
        self.chk_skip_fav_play.setStyleSheet("color: #94a3b8; font-size: 12px; padding: 0 4px;")
        self.chk_skip_fav_play.setToolTip("开启后，在音乐库随机/顺序播歌时自动跳过已加入「我喜欢」的歌曲，方便持续筛歌")
        self.chk_skip_fav_play.toggled.connect(self.on_toggle_skip_favorites_in_library)

        self.btn_filter_dups = QPushButton(" 筛重复")
        self.btn_filter_dups.setCheckable(True)
        self.btn_filter_dups.setProperty("variant", "ghost")
        self.btn_filter_dups.setIcon(make_icon("search", "#94a3b8", 14))
        self.btn_filter_dups.setIconSize(QSize(14, 14))
        self.btn_filter_dups.setStyleSheet(
            "QPushButton { border: 1px solid #2c3345; padding: 7px 10px; font-size: 12px; }"
            "QPushButton:checked { background-color: #2b2112; color: #fbbf24; border-color: #b45309; }"
        )
        self.btn_filter_dups.setToolTip("一键筛出同歌名同歌手的重复版本（如原版与 Live 版），方便对比删重")
        self.btn_filter_dups.setVisible(False)
        self.btn_filter_dups.toggled.connect(self.on_toggle_duplicates_filter)

        self.btn_locate_cur = QPushButton(" 定位当前")
        self.btn_locate_cur.setIcon(make_icon("locate", "#94a3b8", 15))
        self.btn_locate_cur.setIconSize(QSize(15, 15))
        self.btn_locate_cur.setToolTip("快速滚动定位到正在播放的歌曲")
        self.btn_locate_cur.clicked.connect(self.locate_current_playing_song)

        self.btn_play_local = QPushButton(" 播放")
        self.btn_play_local.setProperty("variant", "primary")
        self.btn_play_local.setIcon(make_icon("play", "#ffffff", 14))
        self.btn_play_local.setIconSize(QSize(14, 14))
        self.btn_play_local.clicked.connect(self.play_selected_local)

        self.btn_delete_local = QPushButton(" 删除所选")
        self.btn_delete_local.setProperty("variant", "danger")
        self.btn_delete_local.setIcon(make_icon("trash", "#fca5a5", 15))
        self.btn_delete_local.setIconSize(QSize(15, 15))
        self.btn_delete_local.setToolTip("支持 Ctrl / Shift 多选删除，移入回收站并在 5 秒后同步删服务器")
        self.btn_delete_local.clicked.connect(self.delete_selected_local)

        action_bar.addWidget(self.filter_input, 1)
        action_bar.addWidget(self.btn_filter_unfav)
        action_bar.addWidget(self.chk_skip_fav_play)
        action_bar.addWidget(self.btn_filter_dups)
        action_bar.addWidget(self.btn_locate_cur)
        action_bar.addWidget(self.btn_play_local)
        action_bar.addWidget(self.btn_delete_local)
        layout.addLayout(action_bar)

        # 批量 ID3 写入内联进度条（平时隐藏）
        self.embed_panel = QFrame()
        self.embed_panel.setProperty("card", True)
        self.embed_panel.setVisible(False)
        embed_layout = QHBoxLayout(self.embed_panel)
        embed_layout.setContentsMargins(12, 8, 12, 8)

        self.embed_status_label = QLabel("准备写入 ID3 标签...")
        self.embed_status_label.setStyleSheet("color: #38bdf8; font-size: 12px;")
        self.embed_progress = QProgressBar()
        self.embed_progress.setFixedWidth(220)
        self.embed_progress.setFixedHeight(10)
        self.embed_progress.setTextVisible(False)
        self.btn_cancel_embed = QPushButton("停止")
        self.btn_cancel_embed.setProperty("variant", "danger")
        self.btn_cancel_embed.setStyleSheet("padding: 4px 10px; font-size: 12px;")
        self.btn_cancel_embed.clicked.connect(self.cancel_batch_embed)

        embed_layout.addWidget(self.embed_status_label, 1)
        embed_layout.addWidget(self.embed_progress)
        embed_layout.addWidget(self.btn_cancel_embed)
        layout.addWidget(self.embed_panel)

        # 现代极简曲库表（隐藏左侧冗余行号，无硬网格线，38px 舒适行高）
        self.lib_table = QTableWidget(0, 6)
        self.lib_table.setHorizontalHeaderLabels(["#", "歌曲名", "歌手", "专辑", "时长", "喜欢"])
        self.lib_table.verticalHeader().setVisible(False)
        self.lib_table.setShowGrid(False)
        self.lib_table.setIconSize(QSize(16, 16))
        header = self.lib_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.lib_table.setColumnWidth(0, 54)
        self.lib_table.setColumnWidth(2, 165)
        self.lib_table.setColumnWidth(3, 175)
        self.lib_table.setColumnWidth(4, 68)
        self.lib_table.setColumnWidth(5, 52)
        self.lib_table.verticalHeader().setDefaultSectionSize(38)
        self.lib_table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.lib_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.lib_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.lib_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.lib_table.setAlternatingRowColors(True)
        self.lib_table.cellClicked.connect(self.on_lib_cell_clicked)
        self.lib_table.itemDoubleClicked.connect(lambda item: self.play_selected_local() if item.column() != 5 else None)
        # 点击表头排序 + 右键菜单
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.sectionClicked.connect(self.on_lib_header_clicked)
        self.lib_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.lib_table.customContextMenuRequested.connect(self.show_lib_context_menu)
        layout.addWidget(self.lib_table, 1)

    def load_local_library(self):
        playlist_data = music_api.load_playlist(self.library_dir)
        songs = playlist_data.get("songs", [])

        self.all_local_songs = songs
        self.existing_pair_keys, self.existing_file_keys = music_api.build_existing_index(songs)
        self.player_bar.set_library_dir(self.library_dir)

        # 用最新清单中的对象同步当前播放引用，确保 favorite 状态一致
        if self.player_bar.current_song:
            cur_id = self.player_bar.current_song.get("id")
            cur_latest = next((s for s in songs if s.get("id") == cur_id), None)
            if cur_latest is not None:
                self.player_bar.current_song = cur_latest
            else:
                self.current_playing_id = None

        self.refresh_favorites_data()
        if self.active_playlist_source == "favorites" and self.favorite_songs:
            self.player_bar.set_playlist(self.favorite_songs, keep_current=bool(self.player_bar.current_song))
        else:
            if self.active_playlist_source == "favorites":
                self.active_playlist_source = "library"
            pool = self._get_library_playback_pool()
            cur_still_exists = self.player_bar.current_song is not None and any(
                s.get("id") == self.player_bar.current_song.get("id") for s in songs
            )
            self.player_bar.set_playlist(pool, keep_current=cur_still_exists)

        covers_dir = os.path.join(self.library_dir, "covers")
        lyrics_dir = os.path.join(self.library_dir, "lyrics")
        self.cover_files_set = set(os.listdir(covers_dir)) if os.path.exists(covers_dir) else set()
        self.lyric_files_set = set(os.listdir(lyrics_dir)) if os.path.exists(lyrics_dir) else set()

        total_bytes = 0
        if os.path.exists(self.library_dir):
            for entry in os.scandir(self.library_dir):
                if entry.is_file() and entry.name.lower().endswith(".mp3"):
                    try:
                        total_bytes += entry.stat().st_size
                    except Exception:
                        pass

        self.orphan_info = music_api.scan_orphan_files(self.library_dir)
        tot = self.orphan_info["total_songs"]
        val_cov = self.orphan_info["valid_cover_count"]
        val_lrc = self.orphan_info["valid_lyric_count"]
        orphan_cov_cnt = len(self.orphan_info["orphan_covers"])
        orphan_lrc_cnt = len(self.orphan_info["orphan_lyrics"])
        orphan_total = orphan_cov_cnt + orphan_lrc_cnt

        gb_val = total_bytes / (1024 ** 3)
        self.sb_lib_summary.setText(f"{tot} 首歌曲 · {gb_val:.2f} GB")
        meta_ok = (val_cov == tot and val_lrc == tot)
        meta_txt = "封面与歌词 100% 完整" if meta_ok else f"封面 {val_cov}/{tot} · 歌词 {val_lrc}/{tot}"
        self._last_lib_gb_val = gb_val
        self._last_lib_meta_txt = meta_txt
        self._update_library_screening_meta()

        if orphan_total > 0:
            self.btn_clean_orphans.setText(f" 清理冗余 ({orphan_cov_cnt}封面/{orphan_lrc_cnt}歌词)")
            self.btn_clean_orphans.setVisible(True)
        else:
            self.btn_clean_orphans.setVisible(False)

        # 检测重复歌曲组（同歌名+同歌手）
        self.dup_song_ids, dup_groups = music_api.find_duplicate_song_ids(songs)
        if dup_groups > 0:
            self.btn_filter_dups.setText(f" 筛重复 ({dup_groups}组)")
            self.btn_filter_dups.setVisible(True)
        else:
            self.btn_filter_dups.setVisible(False)
            if self.only_show_duplicates:
                self.only_show_duplicates = False
                self.btn_filter_dups.setChecked(False)

        self.apply_local_filter()
        self.refresh_player_favorite_state()

    def _get_library_playback_pool(self):
        if self.skip_favorites_in_library:
            unfav = [s for s in self.all_local_songs if not s.get("favorite")]
            if unfav:
                return unfav
        return list(self.all_local_songs)

    def _update_library_screening_meta(self):
        tot = len(self.all_local_songs)
        fav_cnt = len(self.favorite_songs)
        unfav_cnt = max(0, tot - fav_cnt)
        if hasattr(self, "btn_filter_unfav"):
            self.btn_filter_unfav.setText(f" 仅看未收藏 ({unfav_cnt})")
        if hasattr(self, "btn_clean_unfav"):
            self.btn_clean_unfav.setEnabled(unfav_cnt > 0)
        self.lib_meta_label.setText(
            f"共 {tot} 首（待筛选 {unfav_cnt} · 已喜欢 {fav_cnt}）· 占用 {self._last_lib_gb_val:.2f} GB · {self._last_lib_meta_txt}"
        )

    def on_toggle_skip_favorites_in_library(self, checked):
        self.skip_favorites_in_library = bool(checked)
        self.config["skip_favorites_in_library"] = self.skip_favorites_in_library
        save_config(self.config)
        if self.active_playlist_source == "library":
            self.player_bar.set_playlist(self._get_library_playback_pool(), keep_current=True)
        if not self.player_bar.lrc_times:
            self.player_bar.lyric_label.setText(
                "已开启筛歌模式：音乐库播歌自动跳过已喜欢" if self.skip_favorites_in_library else "已关闭跳过已喜欢：音乐库全库随机/顺序播放"
            )

    def on_toggle_unfavorited_filter(self, checked):
        self.only_show_unfavorited = bool(checked)
        self.apply_local_filter()

    def on_toggle_duplicates_filter(self, checked):
        self.only_show_duplicates = bool(checked)
        self.apply_local_filter()

    def on_lib_header_clicked(self, col):
        if col == 0:
            self.sort_col = -1
            self.sort_asc = True
            self.lib_table.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        else:
            if self.sort_col == col:
                self.sort_asc = not self.sort_asc
            else:
                self.sort_col = col
                self.sort_asc = True
            order = Qt.SortOrder.AscendingOrder if self.sort_asc else Qt.SortOrder.DescendingOrder
            self.lib_table.horizontalHeader().setSortIndicator(col, order)
        self.apply_local_filter()

    def apply_local_filter(self):
        base = self.all_local_songs
        if self.only_show_duplicates:
            base = [s for s in base if s.get("id") in self.dup_song_ids]
        if self.only_show_unfavorited:
            base = [s for s in base if not s.get("favorite")]

        query = self.filter_input.text().strip().lower()
        if not query:
            filtered = list(base)
        else:
            filtered = [
                s
                for s in base
                if query in s.get("title", "").lower()
                or query in s.get("artist", "").lower()
                or query in s.get("album", "").lower()
            ]

        if self.sort_col == 1:
            filtered.sort(key=lambda s: s.get("title", "").lower(), reverse=not self.sort_asc)
        elif self.sort_col == 2:
            filtered.sort(key=lambda s: s.get("artist", "").lower(), reverse=not self.sort_asc)
        elif self.sort_col == 3:
            filtered.sort(key=lambda s: s.get("album", "").lower(), reverse=not self.sort_asc)
        elif self.sort_col == 4:
            filtered.sort(key=lambda s: int(s.get("duration", 0) or 0), reverse=not self.sort_asc)
        elif self.sort_col == 5:
            filtered.sort(
                key=lambda s: (1 if s.get("favorite") else 0, int(s.get("favorited_at", 0) or 0)),
                reverse=self.sort_asc,
            )
        elif self.only_show_duplicates:
            # 筛重复时自动按 (歌名, 歌手) 相邻归组，方便一眼对比原版与 Live 版
            filtered.sort(
                key=lambda s: (
                    music_api.normalize_key(s.get("title")),
                    music_api.normalize_key(s.get("artist")),
                    s.get("file", ""),
                )
            )

        self.render_local_songs(filtered)

    def show_lib_context_menu(self, pos):
        item = self.lib_table.itemAt(pos)
        if item is None:
            return
        row = item.row()
        if not self.lib_table.selectionModel().isRowSelected(row, self.lib_table.rootIndex()):
            self.lib_table.selectRow(row)

        selected = self._get_selected_local_songs()
        if not selected:
            return

        first_song = selected[0]
        menu = QMenu(self)

        act_play = QAction("立即播放", self)
        act_play.triggered.connect(lambda: self._play_from_library(first_song))
        menu.addAction(act_play)

        act_next = QAction("下一首播放", self)
        act_next.triggered.connect(lambda: self._enqueue_next_song(first_song))
        menu.addAction(act_next)

        sel_ids = [s.get("id") for s in selected if s.get("id") is not None]
        any_unfav = any(not s.get("favorite") for s in selected)
        if len(selected) > 1:
            fav_label = f"收藏所选到我喜欢 ({len(selected)} 首)" if any_unfav else f"取消收藏所选 ({len(selected)} 首)"
        else:
            fav_label = "收藏到我喜欢" if any_unfav else "取消收藏"
        act_fav = QAction(fav_label, self)
        act_fav.triggered.connect(lambda: self._set_local_songs_favorite(sel_ids, any_unfav))
        menu.addAction(act_fav)
        menu.addSeparator()

        act_reveal = QAction("在文件夹中显示", self)
        act_reveal.triggered.connect(lambda: self._reveal_song_in_explorer(first_song))
        menu.addAction(act_reveal)

        act_lrc = QAction("搜索 / 替换歌词...", self)
        act_lrc.triggered.connect(lambda: self.open_replace_lyric_for_local_song(first_song))
        menu.addAction(act_lrc)

        act_copy = QAction("复制歌名与歌手", self)
        act_copy.triggered.connect(
            lambda: QApplication.clipboard().setText(f"{first_song.get('artist', '')} - {first_song.get('title', '')}")
        )
        menu.addAction(act_copy)
        menu.addSeparator()

        del_label = f"删除所选 ({len(selected)} 首，同步云端)" if len(selected) > 1 else "删除此歌曲（同步云端）"
        act_del = QAction(del_label, self)
        act_del.triggered.connect(self.delete_selected_local)
        menu.addAction(act_del)

        menu.exec(self.lib_table.viewport().mapToGlobal(pos))

    def _enqueue_next_song(self, song):
        self.player_bar.enqueue_play_next(song)
        self.player_bar.lyric_label.setText(f"已将《{song.get('title', '')}》加入下一首播放")

    def _reveal_song_in_explorer(self, song):
        mp3_path = os.path.join(self.library_dir, song.get("file", ""))
        if os.path.exists(mp3_path):
            try:
                subprocess.Popen(["explorer", "/select,", os.path.normpath(mp3_path)])
            except Exception:
                pass

    def _populate_song_table(self, table, songs):
        table.setUpdatesEnabled(False)
        table.blockSignals(True)
        table.setRowCount(0)
        table.setRowCount(len(songs))

        muted = QColor("#64748b")
        artist_color = QColor("#cbd5e1")
        album_color = QColor("#94a3b8")
        cyan = QColor("#38bdf8")
        bold_font = QFont("Microsoft YaHei UI", 10, QFont.Weight.Bold)
        mono_font = QFont("Consolas", 9)
        fav_icon_on = make_icon("heart_filled", "#f43f5e", 16)
        fav_icon_off = make_icon("heart", "#475569", 16)

        for row, s in enumerate(songs):
            sid = s.get("id", row + 1)
            idx_item = QTableWidgetItem(str(row + 1))
            idx_item.setForeground(muted)
            idx_item.setFont(mono_font)
            idx_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            table.setItem(row, 0, idx_item)

            title = s.get("title", "")
            is_playing = self.current_playing_id is not None and sid == self.current_playing_id
            title_item = QTableWidgetItem(f"▶  {title}" if is_playing else title)
            if is_playing:
                title_item.setForeground(cyan)
                title_item.setFont(bold_font)
            table.setItem(row, 1, title_item)

            art_item = QTableWidgetItem(s.get("artist", ""))
            art_item.setForeground(artist_color)
            table.setItem(row, 2, art_item)

            alb_item = QTableWidgetItem(s.get("album", ""))
            alb_item.setForeground(album_color)
            table.setItem(row, 3, alb_item)

            dur_item = QTableWidgetItem(format_duration_sec(s.get("duration", 0)))
            dur_item.setForeground(muted)
            dur_item.setFont(mono_font)
            dur_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            table.setItem(row, 4, dur_item)

            is_fav = bool(s.get("favorite"))
            fav_item = QTableWidgetItem()
            fav_item.setIcon(fav_icon_on if is_fav else fav_icon_off)
            fav_item.setToolTip("点击取消收藏" if is_fav else "点击收藏到我喜欢")
            fav_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            table.setItem(row, 5, fav_item)

        table.blockSignals(False)
        table.setUpdatesEnabled(True)

    def render_local_songs(self, songs):
        self.displayed_local_songs = songs
        self._populate_song_table(self.lib_table, songs)

    def on_lib_cell_clicked(self, row, col):
        if col != 5:
            return
        if 0 <= row < len(self.displayed_local_songs):
            song = self.displayed_local_songs[row]
            sid = song.get("id")
            if sid is not None:
                self._set_local_songs_favorite([sid], not bool(song.get("favorite")))

    def _play_from_library(self, song):
        self.active_playlist_source = "library"
        self.player_bar.set_playlist(self._get_library_playback_pool(), keep_current=True)
        self.player_bar.play_song(song, record_history=True)

    def _get_selected_local_songs(self):
        rows = sorted({idx.row() for idx in self.lib_table.selectionModel().selectedRows()})
        return [self.displayed_local_songs[r] for r in rows if 0 <= r < len(self.displayed_local_songs)]

    def play_selected_local(self):
        selected = self._get_selected_local_songs()
        if not selected:
            QMessageBox.information(self, "提示", "请先在列表中选择一首歌曲！")
            return
        self._play_from_library(selected[0])

    def delete_selected_local(self):
        selected = self._get_selected_local_songs()
        if not selected:
            QMessageBox.information(self, "提示", "请先选择要删除的歌曲（支持 Ctrl / Shift 多选）！")
            return
        self._delete_local_songs_with_confirm(selected)

    def _delete_local_songs_with_confirm(self, selected):
        srv_cfg = self._get_server_cfg()
        will_sync_del = self._is_server_ready(srv_cfg) and srv_cfg.get("auto_delete", True)
        sync_tip = "\n\n已开启云端联动：将同步删除服务器上的对应歌曲！" if will_sync_del else "\n\n（未开启云端自动删除，仅删除本地文件）"

        preview = "\n".join(f"• {s.get('artist', '')} - {s.get('title', '')}" for s in selected[:5])
        if len(selected) > 5:
            preview += f"\n... 共 {len(selected)} 首歌曲"

        ans = QMessageBox.question(
            self,
            "确认删除歌曲",
            f"确定永久删除以下歌曲及其对应的封面与歌词吗？\n\n{preview}{sync_tip}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self._execute_local_songs_delete(selected)

    def _execute_local_songs_delete(self, selected):
        srv_cfg = self._get_server_cfg()
        will_sync_del = self._is_server_ready(srv_cfg) and srv_cfg.get("auto_delete", True)

        ids = [s.get("id") for s in selected if s.get("id") is not None]
        resume_next = None
        if self.current_playing_id in set(ids):
            _, resume_next = self.player_bar.prepare_delete_current()
            if resume_next and resume_next.get("id") in set(ids):
                resume_next = None

        batch_info, deleted_records, errors = music_api.soft_delete_songs(self.library_dir, ids)
        self.load_local_library()
        self.analyze_diff()

        if resume_next:
            self.player_bar.play_song(resume_next, record_history=False)
        elif self.player_bar.current_song is None and not self.player_bar.is_preview_mode:
            self.current_playing_id = None
            self.setWindowTitle(f"车载音乐管家 {APP_VERSION}")
            self.tray_now_action.setText("未在播放")
            self.tray_icon.setToolTip(f"车载音乐管家 {APP_VERSION}")

        if deleted_records and batch_info:
            if len(deleted_records) == 1:
                r0 = deleted_records[0]
                lbl = f"《{r0.get('artist', '')} - {r0.get('title', '')}》"
            else:
                lbl = f"共 {len(deleted_records)} 首歌曲"
            self._schedule_undo_delete(batch_info, deleted_records, will_sync_del, srv_cfg, lbl)

        if errors:
            QMessageBox.warning(
                self, "部分清理异常", f"已移入回收站 {len(deleted_records)} 首，存在以下异常：\n" + "\n".join(errors[:5])
            )

    def cleanup_unfavorited_songs(self):
        unfav_songs = [s for s in self.all_local_songs if not s.get("favorite")]
        fav_cnt = len(self.favorite_songs)
        if not unfav_songs:
            QMessageBox.information(self, "无需清理", "当前没有未收藏歌曲，曲库中所有歌曲都已加入「我喜欢」啦！")
            return
        if fav_cnt == 0:
            QMessageBox.warning(
                self,
                "安全保护拦截",
                "你目前还没有将任何一首歌加入「我喜欢」列表！\n\n为防止误删整个音乐库，请先听歌并收藏喜欢的歌曲后再执行统一清理。",
            )
            return

        srv_cfg = self._get_server_cfg()
        will_sync_del = self._is_server_ready(srv_cfg) and srv_cfg.get("auto_delete", True)
        sync_tip = "（5 秒后同步删除服务器对应文件；期间可一键撤销）" if will_sync_del else "（仅删除本地文件；5 秒内可一键撤销恢复）"

        ans = QMessageBox.question(
            self,
            "统一清理未收藏歌曲",
            f"即将清理所有未收藏歌曲，只保留你筛选出的「我喜欢」曲目：\n\n"
            f"• 将移除未收藏：{len(unfav_songs)} 首\n"
            f"• 将完整保留「我喜欢」：{fav_cnt} 首\n\n"
            f"{sync_tip}\n确定执行统一清理吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self._execute_local_songs_delete(unfav_songs)

    def clean_orphan_files_action(self):
        if not self.orphan_info:
            return
        c_cnt = len(self.orphan_info["orphan_covers"])
        l_cnt = len(self.orphan_info["orphan_lyrics"])
        ans = QMessageBox.question(
            self,
            "一键清理冗余缓存文件",
            f"检测到未被引用的孤立历史文件：\n• 多余封面: {c_cnt} 张\n• 多余歌词: {l_cnt} 份\n\n"
            "清理仅移除未被有效歌曲引用的残留文件，不影响任何已有歌曲。\n确定立即清理吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return

        rm_c, rm_l = music_api.cleanup_orphan_files(self.library_dir)
        self.load_local_library()
        self.analyze_diff()
        QMessageBox.information(
            self,
            "清理完成",
            f"已精准清理 {rm_c} 张冗余封面和 {rm_l} 份冗余歌词！\n当前曲库数量已完全对齐。",
        )

    def start_batch_embed(self):
        if self.embed_worker and self.embed_worker.isRunning():
            return
        ans = QMessageBox.question(
            self,
            "批量内嵌 ID3v2.3 封面与歌词",
            "此操作会将 covers/ 与 lyrics/ 中的高清封面和时间戳歌词直接写入本地 MP3 音频标签内：\n\n"
            "• 已有标签的歌曲会自动跳过（速度快）\n"
            "• 写入后，U 盘插到任意原车自带车机均可原生显示封面与歌词\n\n"
            "确定开始批量处理吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return

        self.btn_batch_embed.setEnabled(False)
        self.btn_delete_local.setEnabled(False)
        self.embed_panel.setVisible(True)
        self.embed_progress.setValue(0)
        self.embed_status_label.setText("正在扫描并批量内嵌 ID3 封面与歌词...")
        self.btn_cancel_embed.setEnabled(True)

        self.embed_worker = BatchEmbedWorker(self.library_dir, force=False)
        self.embed_worker.progress_signal.connect(self.on_embed_progress)
        self.embed_worker.finished.connect(self.on_embed_finished)
        self.embed_worker.start()

    def on_embed_progress(self, msg, pct):
        self.embed_status_label.setText(msg)
        self.embed_progress.setValue(pct)

    def cancel_batch_embed(self):
        if self.embed_worker and self.embed_worker.isRunning():
            self.embed_worker.cancel()
            self.btn_cancel_embed.setEnabled(False)
            self.embed_status_label.setText("正在安全停止...")

    def on_embed_finished(self, res):
        self.btn_batch_embed.setEnabled(True)
        self.btn_delete_local.setEnabled(True)
        self.embed_panel.setVisible(False)
        self.analyze_diff()

        title = "批量写入已停止" if res.get("cancelled") else "批量 ID3 写入完成"
        QMessageBox.information(
            self,
            title,
            f"曲库总计: {res.get('total', 0)} 首\n"
            f"新写入 ID3 标签: {res.get('updated', 0)} 首\n"
            f"已有标签跳过: {res.get('skipped', 0)} 首\n"
            f"失败/缺失音频: {res.get('failed', 0)} 首",
        )

    # ----------------- Page 1: 我喜欢 ----------------- #

    def init_favorites_page(self):
        layout = QVBoxLayout(self.page_favorites)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(14)

        header_row = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(3)

        page_title = QLabel("我喜欢")
        page_title.setStyleSheet("color: #f8fafc; font-size: 20px; font-weight: 700;")
        self.fav_meta_label = QLabel("暂无收藏歌曲，听歌时点击底部红心即可收藏")
        self.fav_meta_label.setStyleSheet("color: #64748b; font-size: 12px;")
        title_col.addWidget(page_title)
        title_col.addWidget(self.fav_meta_label)

        header_row.addLayout(title_col)
        header_row.addStretch()

        self.btn_fav_play_all = QPushButton(" 播放全部")
        self.btn_fav_play_all.setProperty("variant", "primary")
        self.btn_fav_play_all.setIcon(make_icon("play", "#ffffff", 14))
        self.btn_fav_play_all.setIconSize(QSize(14, 14))
        self.btn_fav_play_all.clicked.connect(self.play_favorite_all)

        header_row.addWidget(self.btn_fav_play_all)
        layout.addLayout(header_row)

        action_bar = QHBoxLayout()
        action_bar.setSpacing(8)
        self.fav_filter_input = QLineEdit()
        self.fav_filter_input.setPlaceholderText("搜索我喜欢的歌曲（歌名、歌手或专辑），双击立即播放...")
        self.fav_filter_input.textChanged.connect(lambda: self.fav_filter_timer.start())

        self.btn_fav_locate = QPushButton(" 定位当前")
        self.btn_fav_locate.setIcon(make_icon("locate", "#94a3b8", 15))
        self.btn_fav_locate.setIconSize(QSize(15, 15))
        self.btn_fav_locate.setToolTip("快速定位当前正在播放的喜欢歌曲")
        self.btn_fav_locate.clicked.connect(self.locate_current_playing_song)

        self.btn_fav_play = QPushButton(" 播放")
        self.btn_fav_play.setProperty("variant", "primary")
        self.btn_fav_play.setIcon(make_icon("play", "#ffffff", 14))
        self.btn_fav_play.setIconSize(QSize(14, 14))
        self.btn_fav_play.clicked.connect(self.play_selected_favorite)

        self.btn_fav_remove = QPushButton(" 取消收藏")
        self.btn_fav_remove.setProperty("variant", "danger")
        self.btn_fav_remove.setIcon(make_icon("heart", "#fca5a5", 14))
        self.btn_fav_remove.setIconSize(QSize(14, 14))
        self.btn_fav_remove.setToolTip("将选中的歌曲从我喜欢列表移除（不删除本地歌曲文件）")
        self.btn_fav_remove.clicked.connect(self.unfavorite_selected)

        action_bar.addWidget(self.fav_filter_input, 1)
        action_bar.addWidget(self.btn_fav_locate)
        action_bar.addWidget(self.btn_fav_play)
        action_bar.addWidget(self.btn_fav_remove)
        layout.addLayout(action_bar)

        self.fav_table = QTableWidget(0, 6)
        self.fav_table.setHorizontalHeaderLabels(["#", "歌曲名", "歌手", "专辑", "时长", "喜欢"])
        self.fav_table.verticalHeader().setVisible(False)
        self.fav_table.setShowGrid(False)
        self.fav_table.setIconSize(QSize(16, 16))
        fh = self.fav_table.horizontalHeader()
        fh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        fh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        fh.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        fh.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        fh.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        fh.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.fav_table.setColumnWidth(0, 54)
        self.fav_table.setColumnWidth(2, 165)
        self.fav_table.setColumnWidth(3, 175)
        self.fav_table.setColumnWidth(4, 68)
        self.fav_table.setColumnWidth(5, 52)
        self.fav_table.verticalHeader().setDefaultSectionSize(38)
        self.fav_table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.fav_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.fav_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.fav_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.fav_table.setAlternatingRowColors(True)
        self.fav_table.cellClicked.connect(self.on_fav_cell_clicked)
        self.fav_table.itemDoubleClicked.connect(lambda item: self.play_selected_favorite() if item.column() != 5 else None)
        self.fav_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.fav_table.customContextMenuRequested.connect(self.show_fav_context_menu)
        layout.addWidget(self.fav_table, 1)

    def refresh_favorites_data(self):
        favs = [s for s in self.all_local_songs if s.get("favorite")]
        favs.sort(key=lambda s: (int(s.get("favorited_at", 0) or 0), int(s.get("id", 0) or 0)), reverse=True)
        self.favorite_songs = favs

        cnt = len(favs)
        if self.nav_fav_btn is not None:
            self.nav_fav_btn.setText(f" 我喜欢 ({cnt})" if cnt > 0 else " 我喜欢")

        if cnt == 0:
            self.fav_meta_label.setText("暂无收藏歌曲 · 听歌时点击底部红心，或在曲库右键/点击爱心即可收藏")
        else:
            total_sec = sum(int(s.get("duration", 0) or 0) for s in favs)
            total_mins = total_sec // 60
            total_bytes = 0
            for s in favs:
                fn = s.get("file", "")
                if fn:
                    p = os.path.join(self.library_dir, fn)
                    if os.path.exists(p):
                        try:
                            total_bytes += os.path.getsize(p)
                        except Exception:
                            pass
            mb_val = total_bytes / (1024 * 1024)
            self.fav_meta_label.setText(f"共 {cnt} 首收藏 · 约 {total_mins} 分钟 · 占用 {mb_val:.1f} MB")

        self.btn_fav_play_all.setEnabled(cnt > 0)
        self.apply_favorites_filter()

    def apply_favorites_filter(self):
        query = self.fav_filter_input.text().strip().lower()
        if not query:
            filtered = list(self.favorite_songs)
        else:
            filtered = [
                s
                for s in self.favorite_songs
                if query in s.get("title", "").lower()
                or query in s.get("artist", "").lower()
                or query in s.get("album", "").lower()
            ]
        self.render_favorite_songs(filtered)

    def render_favorite_songs(self, songs):
        self.displayed_favorite_songs = songs
        self._populate_song_table(self.fav_table, songs)

    def on_fav_cell_clicked(self, row, col):
        if col != 5:
            return
        if 0 <= row < len(self.displayed_favorite_songs):
            song = self.displayed_favorite_songs[row]
            sid = song.get("id")
            if sid is not None:
                self._set_local_songs_favorite([sid], False)

    def _get_selected_favorite_songs(self):
        rows = sorted({idx.row() for idx in self.fav_table.selectionModel().selectedRows()})
        return [self.displayed_favorite_songs[r] for r in rows if 0 <= r < len(self.displayed_favorite_songs)]

    def _play_from_favorites(self, song):
        self.active_playlist_source = "favorites"
        self.player_bar.set_playlist(self.favorite_songs or self.all_local_songs, keep_current=True)
        self.player_bar.play_song(song, record_history=True)

    def play_favorite_all(self):
        pool = self.displayed_favorite_songs or self.favorite_songs
        if not pool:
            QMessageBox.information(self, "提示", "我喜欢列表还是空的，先去听歌点红心收藏吧！")
            return
        self._play_from_favorites(pool[0])

    def play_selected_favorite(self):
        selected = self._get_selected_favorite_songs()
        if not selected:
            QMessageBox.information(self, "提示", "请先在列表中选择一首歌曲！")
            return
        self._play_from_favorites(selected[0])

    def unfavorite_selected(self):
        selected = self._get_selected_favorite_songs()
        if not selected:
            QMessageBox.information(self, "提示", "请先选择要取消收藏的歌曲（支持 Ctrl / Shift 多选）！")
            return
        ids = [s.get("id") for s in selected if s.get("id") is not None]
        self._set_local_songs_favorite(ids, False)

    def delete_selected_favorites(self):
        selected = self._get_selected_favorite_songs()
        if not selected:
            return
        self._delete_local_songs_with_confirm(selected)

    def show_fav_context_menu(self, pos):
        item = self.fav_table.itemAt(pos)
        if item is None:
            return
        row = item.row()
        if not self.fav_table.selectionModel().isRowSelected(row, self.fav_table.rootIndex()):
            self.fav_table.selectRow(row)

        selected = self._get_selected_favorite_songs()
        if not selected:
            return

        first_song = selected[0]
        sel_ids = [s.get("id") for s in selected if s.get("id") is not None]
        menu = QMenu(self)

        act_play = QAction("立即播放", self)
        act_play.triggered.connect(lambda: self._play_from_favorites(first_song))
        menu.addAction(act_play)

        act_next = QAction("下一首播放", self)
        act_next.triggered.connect(lambda: self._enqueue_next_song(first_song))
        menu.addAction(act_next)

        unfav_lbl = f"取消收藏 ({len(selected)} 首)" if len(selected) > 1 else "取消收藏"
        act_unfav = QAction(unfav_lbl, self)
        act_unfav.triggered.connect(lambda: self._set_local_songs_favorite(sel_ids, False))
        menu.addAction(act_unfav)
        menu.addSeparator()

        act_reveal = QAction("在文件夹中显示", self)
        act_reveal.triggered.connect(lambda: self._reveal_song_in_explorer(first_song))
        menu.addAction(act_reveal)

        act_lrc = QAction("搜索 / 替换歌词...", self)
        act_lrc.triggered.connect(lambda: self.open_replace_lyric_for_local_song(first_song))
        menu.addAction(act_lrc)

        act_copy = QAction("复制歌名与歌手", self)
        act_copy.triggered.connect(
            lambda: QApplication.clipboard().setText(f"{first_song.get('artist', '')} - {first_song.get('title', '')}")
        )
        menu.addAction(act_copy)
        menu.addSeparator()

        del_label = f"彻底删除所选 ({len(selected)} 首，同步云端)" if len(selected) > 1 else "彻底删除此歌曲（同步云端）"
        act_del = QAction(del_label, self)
        act_del.triggered.connect(self.delete_selected_favorites)
        menu.addAction(act_del)

        menu.exec(self.fav_table.viewport().mapToGlobal(pos))

    def _format_library_path_label(self, path):
        p = str(path or "").strip()
        if len(p) <= 26:
            return p
        parts = os.path.normpath(p).split(os.sep)
        if len(parts) >= 3:
            return f"{parts[0]}{os.sep}...{os.sep}{os.sep.join(parts[-2:])}"
        return "..." + p[-23:]

    def _ensure_library_writable_or_prompt(self, action_desc="写入曲库"):
        ok, err = app_paths.ensure_writable_dir(self.library_dir)
        if ok:
            return True
        ans = QMessageBox.question(
            self,
            "曲库目录不可写",
            f"当前曲库目录无法{action_desc}：\n{self.library_dir}\n原因：{err}\n\n是否立即选择一个新的可写目录？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.choose_library_dir()
            ok2, _ = app_paths.ensure_writable_dir(self.library_dir)
            return ok2
        return False

    def _set_local_songs_favorite(self, song_ids, is_favorite, show_hint=True):
        if not song_ids:
            return []
        if not self._ensure_library_writable_or_prompt("保存喜欢状态"):
            return []
        try:
            changed_songs, _ = music_api.set_songs_favorite(self.library_dir, song_ids, is_favorite=is_favorite)
        except Exception as e:
            QMessageBox.warning(
                self,
                "收藏写入失败",
                f"无法更新曲库清单（{self.library_dir}）：\n{e}",
            )
            return []
        if not changed_songs:
            return []

        changed_map = {c.get("id"): c for c in changed_songs}
        for s in self.all_local_songs:
            c = changed_map.get(s.get("id"))
            if c is not None:
                s["favorite"] = bool(c.get("favorite"))
                if "favorited_at" in c:
                    s["favorited_at"] = c["favorited_at"]
                else:
                    s.pop("favorited_at", None)

        if self.player_bar.current_song:
            cur_c = changed_map.get(self.player_bar.current_song.get("id"))
            if cur_c is not None:
                self.player_bar.current_song["favorite"] = bool(cur_c.get("favorite"))
                if "favorited_at" in cur_c:
                    self.player_bar.current_song["favorited_at"] = cur_c["favorited_at"]
                else:
                    self.player_bar.current_song.pop("favorited_at", None)

        self.refresh_favorites_data()
        self._update_library_screening_meta()
        if self.sort_col == 5 or self.only_show_unfavorited:
            self.apply_local_filter()
        else:
            fav_icon_on = make_icon("heart_filled", "#f43f5e", 16)
            fav_icon_off = make_icon("heart", "#475569", 16)
            for row, s in enumerate(self.displayed_local_songs):
                if s.get("id") in changed_map:
                    cell = self.lib_table.item(row, 5)
                    if cell:
                        is_f = bool(s.get("favorite"))
                        cell.setIcon(fav_icon_on if is_f else fav_icon_off)
                        cell.setToolTip("点击取消收藏" if is_f else "点击收藏到我喜欢")

        if self.active_playlist_source == "favorites":
            if self.favorite_songs:
                self.player_bar.set_playlist(self.favorite_songs, keep_current=True)
            else:
                self.active_playlist_source = "library"
                self.player_bar.set_playlist(self._get_library_playback_pool(), keep_current=True)
        else:
            self.player_bar.set_playlist(self._get_library_playback_pool(), keep_current=True)

        self.refresh_player_favorite_state()
        if show_hint and not self.player_bar.lrc_times:
            first_title = changed_songs[0].get("title", "")
            action_txt = "已收藏" if is_favorite else "已取消收藏"
            if len(changed_songs) > 1:
                self.player_bar.lyric_label.setText(f"{action_txt} {len(changed_songs)} 首歌曲")
            elif is_favorite and self.skip_favorites_in_library:
                unfav_left = sum(1 for s in self.all_local_songs if not s.get("favorite"))
                if unfav_left == 0 and self.all_local_songs:
                    self.player_bar.lyric_label.setText(f"已收藏《{first_title}》（曲库已全部筛选完成）")
                else:
                    self.player_bar.lyric_label.setText(f"已收藏《{first_title}》，后续播歌将自动跳过")
            else:
                self.player_bar.lyric_label.setText(f"{action_txt}《{first_title}》")
        return changed_songs

    def refresh_player_favorite_state(self):
        if self.player_bar.current_song:
            is_fav = bool(self.player_bar.current_song.get("favorite"))
            self.player_bar.set_favorite_state(is_fav, enabled=True)
            if hasattr(self, "tray_fav_action"):
                self.tray_fav_action.setEnabled(True)
                self.tray_fav_action.setText("取消收藏当前歌曲" if is_fav else "收藏当前歌曲")
            return

        if self.player_bar.is_preview_mode and self.player_bar.online_song:
            song_item = self.player_bar.online_song
            matched = music_api.find_local_song_match(
                self.all_local_songs, song_item.get("title", ""), song_item.get("artist", "")
            )
            if matched:
                is_fav = bool(matched.get("favorite"))
                tip = "已入库并收藏（点击取消收藏）" if is_fav else "收藏到我喜欢 (Ctrl+L)"
                self.player_bar.set_favorite_state(is_fav, enabled=True, tooltip=tip)
                if hasattr(self, "tray_fav_action"):
                    self.tray_fav_action.setEnabled(True)
                    self.tray_fav_action.setText("取消收藏当前歌曲" if is_fav else "收藏当前歌曲")
            else:
                self.player_bar.set_favorite_state(False, enabled=True, tooltip="下载入库并收藏到我喜欢 (Ctrl+L)")
                if hasattr(self, "tray_fav_action"):
                    self.tray_fav_action.setEnabled(True)
                    self.tray_fav_action.setText("下载并收藏当前歌曲")
            return

        self.player_bar.set_favorite_state(False, enabled=False)
        if hasattr(self, "tray_fav_action"):
            self.tray_fav_action.setEnabled(False)
            self.tray_fav_action.setText("收藏当前歌曲")

    def toggle_current_playing_favorite(self):
        if self.player_bar.current_song:
            song = self.player_bar.current_song
            sid = song.get("id")
            if sid is None:
                return ""
            new_fav = not bool(song.get("favorite"))
            self._set_local_songs_favorite([sid], new_fav)
            label = f"《{song.get('artist', '')} - {song.get('title', '')}》"
            return f"已将 {label} 收藏到我喜欢" if new_fav else f"已将 {label} 从我喜欢移除"

        if self.player_bar.is_preview_mode and self.player_bar.online_song:
            song_item = self.player_bar.online_song
            matched = music_api.find_local_song_match(
                self.all_local_songs, song_item.get("title", ""), song_item.get("artist", "")
            )
            if matched:
                new_fav = not bool(matched.get("favorite"))
                self._set_local_songs_favorite([matched.get("id")], new_fav)
                label = f"《{matched.get('artist', '')} - {matched.get('title', '')}》"
                return f"已将 {label} 收藏到我喜欢" if new_fav else f"已将 {label} 从我喜欢移除"
            return self._download_and_favorite_online_songs([song_item])
        return ""

    def _download_and_favorite_online_songs(self, song_items):
        if not song_items:
            return ""
        if self.fav_dl_worker and self.fav_dl_worker.isRunning():
            self.player_bar.lyric_label.setText("已有在线歌曲正在下载收藏，请稍候...")
            return "已有在线歌曲正在下载收藏，请稍候..."

        to_download = []
        already_ids = []
        for item in song_items:
            self._inject_cached_custom_lrc(item)
            title = item.get("title", "")
            artist = item.get("artist", "")
            matched = music_api.find_local_song_match(self.all_local_songs, title, artist)
            if matched:
                if not matched.get("favorite") and matched.get("id") is not None:
                    already_ids.append(matched.get("id"))
                continue
            key = (music_api.normalize_key(title), music_api.normalize_key(artist))
            if key in self.pending_favorite_keys:
                continue
            self.pending_favorite_keys.add(key)
            to_download.append(item)

        if already_ids:
            self._set_local_songs_favorite(already_ids, True)

        if not to_download:
            return "已加入我喜欢列表"

        if not self._ensure_library_writable_or_prompt("下载并收藏歌曲"):
            for item in to_download:
                key = (music_api.normalize_key(item.get("title", "")), music_api.normalize_key(item.get("artist", "")))
                self.pending_favorite_keys.discard(key)
            return "曲库目录不可写，已取消收藏下载"

        first_title = to_download[0].get("title", "")
        self.player_bar.lyric_label.setText(f"正在下载并收藏《{first_title}》到我喜欢...")
        self.fav_dl_worker = DownloadWorker(to_download, self.library_dir)
        self.fav_dl_worker.log_signal.connect(
            lambda m: self.daily_status_label.setText(m.strip()) if self.pages.currentIndex() == PAGE_DAILY else None
        )
        self.fav_dl_worker.song_downloaded.connect(self.on_single_song_downloaded)
        self.fav_dl_worker.finished.connect(self.on_favorite_download_finished)
        self.fav_dl_worker.start()
        return f"正在后台下载并收藏《{first_title}》..."

    def on_favorite_download_finished(self, success, skipped, failed, _cancelled):
        # 若因本地已存在被跳过，兜底补标一次 favorite
        for pk in list(self.pending_favorite_keys):
            matched = music_api.find_local_song_match(self.all_local_songs, pk[0], pk[1])
            if matched and matched.get("id") is not None and not matched.get("favorite"):
                try:
                    music_api.set_songs_favorite(self.library_dir, [matched.get("id")], True)
                except Exception:
                    pass
            self.pending_favorite_keys.discard(pk)

        self.load_local_library()
        if self.daily_songs:
            self.render_daily_songs()
        if self.search_results:
            self.on_search_finished(self.search_results)
        self.analyze_diff()
        self.refresh_player_favorite_state()

        if success > 0:
            if not self.player_bar.lrc_times:
                self.player_bar.lyric_label.setText("已下载入库并收藏到「我喜欢」")
        elif failed > 0:
            self.player_bar.lyric_label.setText("该歌曲受 VIP 限制或下载失败，未能收藏")
            QMessageBox.information(self, "未能收藏", "该在线歌曲受平台 VIP 限制或音源不可用，下载入库失败，未能加入我喜欢列表。")

    # ----------------- Page 2: 每日推荐 ----------------- #

    def init_daily_page(self):
        layout = QVBoxLayout(self.page_daily)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(14)

        # 顶栏标题 + 推荐依据 + 操作按钮
        header_row = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(3)

        page_title = QLabel("每日推荐")
        page_title.setStyleSheet("color: #f8fafc; font-size: 20px; font-weight: 700;")
        self.daily_subtitle = QLabel("结合曲库常听口味与新歌榜精选（已过滤曲库已有及 VIP 受限歌曲）")
        self.daily_subtitle.setStyleSheet("color: #64748b; font-size: 12px;")
        self.daily_subtitle.setWordWrap(True)
        title_col.addWidget(page_title)
        title_col.addWidget(self.daily_subtitle)

        header_row.addLayout(title_col, 1)

        self.btn_daily_play_all = QPushButton(" 全部连播")
        self.btn_daily_play_all.setProperty("variant", "primary")
        self.btn_daily_play_all.setIcon(make_icon("play", "#ffffff", 14))
        self.btn_daily_play_all.setIconSize(QSize(14, 14))
        self.btn_daily_play_all.clicked.connect(self.play_daily_all)

        self.btn_daily_refresh = QPushButton(" 换一批")
        self.btn_daily_refresh.setIcon(make_icon("refresh", "#cbd5e1", 15))
        self.btn_daily_refresh.setIconSize(QSize(15, 15))
        self.btn_daily_refresh.clicked.connect(lambda: self.refresh_daily_recommendations(force=True))

        header_row.addWidget(self.btn_daily_play_all)
        header_row.addWidget(self.btn_daily_refresh)
        layout.addLayout(header_row)

        # 快捷操作栏
        op_bar = QHBoxLayout()
        op_bar.setSpacing(8)

        self.btn_daily_toggle_all = QPushButton("全选 / 取消")
        self.btn_daily_toggle_all.clicked.connect(self.toggle_select_all_daily)

        self.btn_daily_import_selected = QPushButton(" 入库选中（自动上云）")
        self.btn_daily_import_selected.setProperty("variant", "success")
        self.btn_daily_import_selected.setIcon(make_icon("heart", "#ffffff", 14))
        self.btn_daily_import_selected.setIconSize(QSize(14, 14))
        self.btn_daily_import_selected.clicked.connect(self.download_selected_daily)

        self.btn_daily_dislike = QPushButton(" 不喜欢（不再推荐）")
        self.btn_daily_dislike.setProperty("variant", "danger")
        self.btn_daily_dislike.setIcon(make_icon("dislike", "#fca5a5", 14))
        self.btn_daily_dislike.setIconSize(QSize(14, 14))
        self.btn_daily_dislike.clicked.connect(self.dislike_selected_daily)

        self.daily_status_label = QLabel("双击歌曲流式播，支持自动连播与歌词")
        self.daily_status_label.setStyleSheet("color: #64748b; font-size: 12px;")

        op_bar.addWidget(self.btn_daily_toggle_all)
        op_bar.addWidget(self.btn_daily_import_selected)
        op_bar.addWidget(self.btn_daily_dislike)
        op_bar.addSpacing(8)
        op_bar.addWidget(self.daily_status_label, 1)
        layout.addLayout(op_bar)

        # 下载进度条（平时隐藏）
        self.daily_dl_progress = QProgressBar()
        self.daily_dl_progress.setValue(0)
        self.daily_dl_progress.setFixedHeight(8)
        self.daily_dl_progress.setTextVisible(False)
        self.daily_dl_progress.setVisible(False)
        layout.addWidget(self.daily_dl_progress)

        # 推荐列表表格（6列：选择 / 歌曲名 / 歌手 / 推荐来源 / 时长 / 状态）
        self.daily_table = QTableWidget(0, 6)
        self.daily_table.setHorizontalHeaderLabels(["选择", "歌曲名（双击流式播）", "歌手", "推荐依据", "时长", "状态"])
        self.daily_table.verticalHeader().setVisible(False)
        self.daily_table.setShowGrid(False)
        dh = self.daily_table.horizontalHeader()
        dh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        dh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        dh.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        dh.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        dh.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        dh.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.daily_table.setColumnWidth(0, 48)
        self.daily_table.setColumnWidth(2, 160)
        self.daily_table.setColumnWidth(3, 155)
        self.daily_table.setColumnWidth(4, 66)
        self.daily_table.setColumnWidth(5, 86)
        self.daily_table.verticalHeader().setDefaultSectionSize(38)
        self.daily_table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.daily_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.daily_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.daily_table.setAlternatingRowColors(True)
        self.daily_table.cellDoubleClicked.connect(self.on_daily_row_double_clicked)
        self.daily_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.daily_table.customContextMenuRequested.connect(self.show_daily_context_menu)
        layout.addWidget(self.daily_table, 1)

    def load_daily_from_cache_or_ready(self):
        cache = daily_recommend.load_daily_cache(allow_stale=False)
        if cache and cache.get("songs"):
            self._apply_daily_payload(cache)

    def refresh_daily_recommendations(self, force=False):
        if not force:
            cache = daily_recommend.load_daily_cache(allow_stale=False)
            if cache and cache.get("songs"):
                self._apply_daily_payload(cache)
                return

        if self.daily_worker and self.daily_worker.isRunning():
            return

        self.btn_daily_refresh.setEnabled(False)
        self.btn_daily_play_all.setEnabled(False)
        self.daily_status_label.setStyleSheet("color: #38bdf8; font-size: 12px;")
        self.daily_status_label.setText("正在结合你的曲库口味生成今日推荐...")

        self.daily_worker = DailyRecommendWorker(self.library_dir, target_count=25)
        self.daily_worker.progress_signal.connect(lambda m: self.daily_status_label.setText(m))
        self.daily_worker.finished.connect(self.on_daily_generated)
        self.daily_worker.error.connect(self.on_daily_error)
        self.daily_worker.start()

    def on_daily_error(self, err_msg):
        self.btn_daily_refresh.setEnabled(True)
        self.btn_daily_play_all.setEnabled(True)
        self.daily_status_label.setStyleSheet("color: #ef4444; font-size: 12px;")
        self.daily_status_label.setText(f"推荐获取失败: {err_msg}")
        # 若有旧日期缓存也先兜底显示
        stale = daily_recommend.load_daily_cache(allow_stale=True)
        if stale and stale.get("songs") and not self.daily_songs:
            self._apply_daily_payload(stale)
            self.daily_status_label.setText("当前离线，已加载最近一次推荐缓存")

    def on_daily_generated(self, payload):
        self.btn_daily_refresh.setEnabled(True)
        self.btn_daily_play_all.setEnabled(True)
        songs = payload.get("songs", [])
        if not songs:
            self.daily_status_label.setStyleSheet("color: #f59e0b; font-size: 12px;")
            self.daily_status_label.setText("暂未拉取到新的可播推荐，请检查网络后点击「换一批」重试")
            return
        self._apply_daily_payload(payload)

    def _apply_daily_payload(self, payload):
        self.daily_date = payload.get("date", datetime.now().strftime("%Y-%m-%d"))
        self.daily_taste_artists = payload.get("taste_artists", [])
        self.daily_songs = payload.get("songs", [])
        self.current_daily_index = -1
        self._next_daily_index = -1
        self._daily_play_req_id += 1

        hint = "、".join(self.daily_taste_artists[:4]) if self.daily_taste_artists else "华语流行"
        self.daily_subtitle.setText(
            f"{self.daily_date} · 基于常听歌手 {hint} 等与新歌榜精选"
        )
        self.daily_status_label.setStyleSheet("color: #10b981; font-size: 12px;")
        self.daily_status_label.setText(f"已精选 {len(self.daily_songs)} 首可播歌曲")
        self.render_daily_songs()

    def render_daily_songs(self):
        self.daily_table.setUpdatesEnabled(False)
        self.daily_table.blockSignals(True)
        self.daily_table.setRowCount(0)
        self.daily_table.setRowCount(len(self.daily_songs))

        muted = QColor("#64748b")
        artist_color = QColor("#cbd5e1")
        reason_color = QColor("#94a3b8")
        cyan = QColor("#38bdf8")
        green = QColor("#10b981")
        bold_font = QFont("Microsoft YaHei UI", 10, QFont.Weight.Bold)
        mono_font = QFont("Consolas", 9)

        for row, s in enumerate(self.daily_songs):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable)
            chk.setCheckState(Qt.CheckState.Unchecked)
            self.daily_table.setItem(row, 0, chk)

            is_playing = (row == self.current_daily_index and self.player_bar.is_preview_mode and self.player_bar.online_list_active)
            title = s.get("title", "")
            t_item = QTableWidgetItem(f"▶  {title}" if is_playing else title)
            if is_playing:
                t_item.setForeground(cyan)
                t_item.setFont(bold_font)
            self.daily_table.setItem(row, 1, t_item)

            a_item = QTableWidgetItem(s.get("artist", ""))
            a_item.setForeground(artist_color)
            self.daily_table.setItem(row, 2, a_item)

            r_item = QTableWidgetItem(s.get("reason", "精选推荐"))
            r_item.setForeground(reason_color)
            self.daily_table.setItem(row, 3, r_item)

            dur_item = QTableWidgetItem(format_duration_sec(s.get("duration", 0)))
            dur_item.setForeground(muted)
            dur_item.setFont(mono_font)
            dur_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.daily_table.setItem(row, 4, dur_item)

            already = music_api.is_song_in_index(
                s.get("title", ""), s.get("artist", ""), self.existing_pair_keys, self.existing_file_keys
            )
            st_item = QTableWidgetItem("✓ 已入库" if already else "可试听")
            st_item.setForeground(green if already else muted)
            self.daily_table.setItem(row, 5, st_item)

        self.daily_table.blockSignals(False)
        self.daily_table.setUpdatesEnabled(True)

    def _highlight_daily_row(self):
        bold_font = QFont("Microsoft YaHei UI", 10, QFont.Weight.Bold)
        normal_font = QFont("Microsoft YaHei UI", 10)
        active = self.player_bar.is_preview_mode and self.player_bar.online_list_active
        for row, s in enumerate(self.daily_songs):
            item = self.daily_table.item(row, 1)
            if not item:
                continue
            title = s.get("title", "")
            if active and row == self.current_daily_index:
                item.setText(f"▶  {title}")
                item.setForeground(QColor("#38bdf8"))
                item.setFont(bold_font)
            else:
                item.setText(title)
                item.setForeground(QColor("#f1f5f9"))
                item.setFont(normal_font)

    @staticmethod
    def _online_lrc_cache_key(song_item):
        return (
            music_api.normalize_key((song_item or {}).get("title")),
            music_api.normalize_key((song_item or {}).get("artist")),
        )

    def _inject_cached_custom_lrc(self, song_item):
        if not song_item:
            return song_item
        if not song_item.get("custom_lrc"):
            cached = self.custom_online_lrc_cache.get(self._online_lrc_cache_key(song_item))
            if cached:
                song_item["custom_lrc"] = cached
        return song_item

    def _on_player_lyrics_loaded(self, song, cover_path, entries):
        self.lyric_drawer.update_song(song, cover_path, entries)
        self.lyric_drawer.set_offset_display(
            self.player_bar.get_current_lyric_offset_ms(),
            has_lyrics=bool(entries),
        )

    def _read_local_song_lrc(self, song):
        if not song:
            return ""
        sid = song.get("id")
        lrc_rel = song.get("lyric") or f"lyrics/{sid}.lrc"
        lrc_path = os.path.join(self.library_dir, lrc_rel.replace("/", os.sep))
        if lrc_path and os.path.exists(lrc_path):
            try:
                with open(lrc_path, "r", encoding="utf-8", errors="ignore") as f:
                    return f.read()
            except Exception:
                pass
        return ""

    def open_replace_lyric_for_current(self):
        if self.player_bar.current_song:
            song = self.player_bar.current_song
            dur = self.player_bar.get_current_duration_sec() or int(song.get("duration") or 0)
            cur_lrc = self.player_bar.get_current_lrc_raw(with_offset=True)
            dlg = LyricReplaceDialog(
                song.get("title", ""),
                song.get("artist", ""),
                target_duration=dur,
                current_lrc=cur_lrc,
                is_local=True,
                parent=self,
            )
            if dlg.exec() == QDialog.DialogCode.Accepted:
                self._apply_replaced_lyric_for_local(song, dlg.get_result_lrc())
            return

        if self.player_bar.is_preview_mode and self.player_bar.online_song:
            song = self.player_bar.online_song
            dur = self.player_bar.get_current_duration_sec() or int(song.get("duration") or 0)
            cur_lrc = self.player_bar.get_current_lrc_raw(with_offset=True)
            dlg = LyricReplaceDialog(
                song.get("title", ""),
                song.get("artist", ""),
                target_duration=dur,
                current_lrc=cur_lrc,
                is_local=False,
                parent=self,
            )
            if dlg.exec() == QDialog.DialogCode.Accepted:
                self._apply_replaced_lyric_for_online(song, dlg.get_result_lrc())

    def open_replace_lyric_for_local_song(self, song):
        if not song:
            return
        cur = self.player_bar.current_song
        is_current = bool(cur and cur.get("id") == song.get("id"))
        if is_current:
            self.open_replace_lyric_for_current()
            return
        cur_lrc = self._read_local_song_lrc(song)
        dur = int(song.get("duration") or 0)
        dlg = LyricReplaceDialog(
            song.get("title", ""),
            song.get("artist", ""),
            target_duration=dur,
            current_lrc=cur_lrc,
            is_local=True,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._apply_replaced_lyric_for_local(song, dlg.get_result_lrc())

    def _apply_replaced_lyric_for_local(self, song, lrc_text):
        if not song or not lrc_text:
            return
        cur = self.player_bar.current_song
        is_current = bool(cur and cur.get("id") == song.get("id"))
        mp3_rel = song.get("file", "")
        mp3_path = os.path.join(self.library_dir, mp3_rel.replace("/", os.sep)) if mp3_rel else ""

        lrc_ok, mp3_ok, err_msg = music_api.save_local_song_lyric(
            self.library_dir, song, lrc_text, embed_mp3=not is_current
        )
        if not lrc_ok:
            QMessageBox.warning(self, "保存失败", err_msg or "无法写入歌词文件")
            return

        if is_current:
            pos_ms = max(0, int(self.player_bar.player.position() or 0))
            was_playing = self.player_bar.is_playing()
            if mp3_path and os.path.exists(mp3_path):
                self.player_bar.release_media()
                for _ in range(3):
                    QApplication.processEvents()
                    mp3_ok = bool(
                        id3_helper.embed_metadata(
                            mp3_path,
                            song.get("title", ""),
                            song.get("artist", ""),
                            song.get("album", ""),
                            cover_bytes=None,
                            lyric_text=str(lrc_text),
                        )
                    )
                    if mp3_ok:
                        break
                    time.sleep(0.12)
                self.player_bar.reopen_current_local_at(mp3_path, pos_ms, was_playing)
            self.player_bar.apply_live_lyrics(lrc_text, reset_offset=True)
            self.lyric_drawer.set_offset_display(0, has_lyrics=bool(self.player_bar.lrc_times))

        srv_cfg = self._get_server_cfg()
        cloud_pushed = False
        if self._is_server_ready(srv_cfg) and srv_cfg.get("auto_upload", True):
            self.cloud_worker.enqueue("upload", srv_cfg, self.library_dir, song)
            cloud_pushed = True

        title = song.get("title", "")
        if mp3_ok:
            hint = f"已更新《{title}》LRC 与 MP3 内嵌歌词"
        else:
            hint = f"已更新《{title}》.lrc 歌词（MP3 占用跳过内嵌）"
        if cloud_pushed:
            hint += "，已同步云端"
        if is_current and not self.player_bar.lrc_times:
            self.player_bar.lyric_label.setText(hint)
        elif self.pages.currentIndex() == PAGE_SEARCH:
            self.search_log.append(f"  ✓ {hint}")
        elif self.pages.currentIndex() == PAGE_DAILY:
            self.daily_status_label.setText(hint)
        else:
            self.player_bar.lyric_label.setToolTip(hint)
            if not is_current:
                if mp3_ok:
                    QMessageBox.information(self, "歌词已替换", hint)
                else:
                    QMessageBox.warning(self, "部分完成", hint)

    def _apply_replaced_lyric_for_online(self, song_item, lrc_text):
        if not song_item or not lrc_text:
            return
        key = self._online_lrc_cache_key(song_item)
        if key[0]:
            self.custom_online_lrc_cache[key] = str(lrc_text)
        song_item["custom_lrc"] = str(lrc_text)

        sid = str(song_item.get("id", ""))
        for pool in (self.daily_songs, self.search_results):
            for s in pool or []:
                if str(s.get("id", "")) == sid or self._online_lrc_cache_key(s) == key:
                    s["custom_lrc"] = str(lrc_text)

        if self.player_bar.online_song:
            self.player_bar.online_song["custom_lrc"] = str(lrc_text)

        self.player_bar.apply_live_lyrics(lrc_text, reset_offset=True)
        self.lyric_drawer.set_offset_display(0, has_lyrics=bool(self.player_bar.lrc_times))
        if self.pages.currentIndex() == PAGE_DAILY:
            self.daily_status_label.setText(f"已替换《{song_item.get('title', '')}》在线歌词（点击入库时自动写入）")

    def on_drawer_lyric_offset_step(self, delta_ms):
        off_ms = self.player_bar.nudge_lyric_offset(delta_ms)
        self.lyric_drawer.set_offset_display(off_ms, has_lyrics=bool(self.player_bar.lrc_times))

    def on_drawer_lyric_offset_reset(self):
        self.player_bar.reset_lyric_offset()
        self.lyric_drawer.set_offset_display(0, has_lyrics=bool(self.player_bar.lrc_times))

    def on_drawer_lyric_offset_save(self):
        off_ms = self.player_bar.get_current_lyric_offset_ms()
        if off_ms == 0:
            return
        shifted_lrc = self.player_bar.get_current_lrc_raw(with_offset=True)
        if not shifted_lrc.strip():
            return
        if self.player_bar.current_song:
            self._apply_replaced_lyric_for_local(self.player_bar.current_song, shifted_lrc)
        elif self.player_bar.is_preview_mode and self.player_bar.online_song:
            self._apply_replaced_lyric_for_online(self.player_bar.online_song, shifted_lrc)

    def _fetch_online_meta_async(self, song_item):
        self._inject_cached_custom_lrc(song_item)
        self.online_meta_worker = OnlineMetaWorker(song_item)
        self.online_meta_worker.finished.connect(self.player_bar.apply_online_metadata)
        self.online_meta_worker.start()

    @staticmethod
    def _is_valid_cached_audio(path, expected_duration=0):
        p = str(path or "").strip()
        if not p or p.startswith(("http://", "https://", "file://")) or not os.path.isfile(p):
            return False
        try:
            min_bytes = 250 * 1024 if int(expected_duration or 0) >= 60 else 80 * 1024
            return os.path.getsize(p) >= min_bytes
        except Exception:
            return False

    def _pick_next_daily_index(self, current_row):
        total = len(self.daily_songs)
        if total <= 0:
            return -1
        if self.player_bar.play_mode == "shuffle" and total > 1:
            choices = [i for i in range(total) if i != current_row]
            return random.choice(choices)
        return (current_row + 1) % total

    def _prefetch_next_daily_song(self, current_row):
        if len(self.daily_songs) <= 1:
            return
        nxt_idx = self._pick_next_daily_index(current_row)
        if nxt_idx < 0 or nxt_idx >= len(self.daily_songs):
            return
        self._next_daily_index = nxt_idx
        nxt_item = self.daily_songs[nxt_idx]
        if self._is_valid_cached_audio(nxt_item.get("local_cache_path"), nxt_item.get("duration", 0)):
            return
        key = f"{nxt_item.get('source', '')}:{nxt_item.get('id', '')}"
        if key in self._prefetching_daily_keys:
            return
        self._prefetching_daily_keys.add(key)
        worker = PreviewWorker(nxt_item, cache_local=True)
        worker.finished.connect(
            lambda ok, item, path, info, r=nxt_idx, k=key: self._on_daily_prefetched(r, k, ok, item, path, info)
        )
        self._track_bg_worker(worker)
        worker.start()

    def _on_daily_prefetched(self, row, key, ok, item, local_path, info):
        self._prefetching_daily_keys.discard(key)
        if not ok or not local_path:
            return
        if 0 <= row < len(self.daily_songs):
            target = self.daily_songs[row]
            if str(target.get("id", "")) == str(item.get("id", "")):
                target["local_cache_path"] = local_path
                target["preview_source"] = info

    def play_daily_at(self, row):
        if row < 0 or row >= len(self.daily_songs):
            return
        song_item = self.daily_songs[row]
        self.current_daily_index = row
        self.current_playing_id = None
        self._next_daily_index = -1
        self._highlight_playing_row()
        self._highlight_daily_row()
        self.daily_table.selectRow(row)

        title = song_item.get("title", "")
        artist = song_item.get("artist", "")
        self.setWindowTitle(f"▶ [推荐] {artist} - {title} | 车载音乐管家")
        self.tray_now_action.setText(f"每日推荐: {artist} - {title}")
        self.tray_icon.setToolTip(f"每日推荐: {artist} - {title}")

        cached_path = song_item.get("local_cache_path") or ""
        if not self._is_valid_cached_audio(cached_path, song_item.get("duration", 0)):
            legacy_url = song_item.get("preview_url") or ""
            if self._is_valid_cached_audio(legacy_url, song_item.get("duration", 0)):
                cached_path = legacy_url
                song_item["local_cache_path"] = cached_path
            else:
                cached_path = ""

        if cached_path:
            self._daily_play_req_id += 1
            source_label = song_item.get("preview_source") or "在线"
            self.player_bar.play_online_preview(song_item, cached_path, source_label=source_label, from_daily=True)
            self._fetch_online_meta_async(song_item)
            self.refresh_player_favorite_state()
            self._daily_consec_errors = 0
            self.daily_status_label.setStyleSheet("color: #10b981; font-size: 12px;")
            self.daily_status_label.setText(f"正在播放 [{source_label}]: {artist} - {title}")
            self._prefetch_next_daily_song(row)
            return

        self._daily_play_req_id += 1
        req_id = self._daily_play_req_id
        self.player_bar.show_online_loading(song_item, from_daily=True)
        self.daily_status_label.setStyleSheet("color: #38bdf8; font-size: 12px;")
        self.daily_status_label.setText(f"正在缓冲《{title}》...")

        worker = PreviewWorker(song_item, cache_local=True)
        worker.finished.connect(
            lambda ok, item, path, info, rid=req_id, r=row: self._on_daily_play_resolved(
                rid, r, ok, item, path, info
            )
        )
        self._track_bg_worker(worker)
        worker.start()

    def _on_daily_play_resolved(self, req_id, row, ok, _item, local_path, info):
        if req_id != self._daily_play_req_id:
            return
        if row < 0 or row >= len(self.daily_songs):
            return
        song_item = self.daily_songs[row]
        title = song_item.get("title", "")
        artist = song_item.get("artist", "")
        if ok and local_path:
            song_item["local_cache_path"] = local_path
            song_item["preview_source"] = info
            self.player_bar.play_online_preview(song_item, local_path, source_label=info, from_daily=True)
            self._fetch_online_meta_async(song_item)
            self.refresh_player_favorite_state()
            self._daily_consec_errors = 0
            self.daily_status_label.setStyleSheet("color: #10b981; font-size: 12px;")
            self.daily_status_label.setText(f"正在播放 [{info}]: {artist} - {title}")
            self._prefetch_next_daily_song(row)
        else:
            self.daily_status_label.setStyleSheet("color: #f59e0b; font-size: 12px;")
            self.daily_status_label.setText(f"《{title}》暂不可播（{info}），已跳下一首")
            self.on_daily_online_next("error")

    def play_daily_all(self):
        if not self.daily_songs:
            self.refresh_daily_recommendations(force=False)
            return
        self.play_daily_at(0)

    def on_daily_row_double_clicked(self, row, _col):
        self.play_daily_at(row)

    def on_online_stream_stalled(self, song_item, resume_ms):
        """在线流播中途断流/卡顿时后台刷新直链与缓存并尝试从断点续播"""
        if not song_item:
            return
        self._stall_recover_token += 1
        token = self._stall_recover_token

        fresh_item = dict(song_item)
        fresh_item.pop("preview_url", None)
        fresh_item.pop("local_cache_path", None)
        sid = str(fresh_item.get("id", ""))
        for s in self.daily_songs:
            if str(s.get("id", "")) == sid:
                s.pop("preview_url", None)
                s.pop("local_cache_path", None)
                break

        worker = PreviewWorker(fresh_item, cache_local=True, force_refresh=True)
        worker.finished.connect(
            lambda ok, item, path, info, tk=token, rms=resume_ms: self._on_stall_recovered(
                tk, ok, item, path, info, rms
            )
        )
        self._track_bg_worker(worker)
        self.stall_recover_worker = worker
        worker.start()

    def _on_stall_recovered(self, token, ok, song_item, new_path, info, resume_ms):
        if token != self._stall_recover_token:
            return
        cur_online = self.player_bar.online_song
        if not self.player_bar.is_preview_mode or not cur_online:
            return
        if str(cur_online.get("id", "")) != str(song_item.get("id", "")):
            return

        if ok and new_path:
            sid = str(song_item.get("id", ""))
            for s in self.daily_songs:
                if str(s.get("id", "")) == sid:
                    s["local_cache_path"] = new_path
                    s["preview_source"] = info
                    break
            self.player_bar.resume_online_stream(song_item, new_path, source_label=info, resume_ms=resume_ms)
            self._daily_consec_errors = 0
            return

        self.player_bar.reset_stall_recovery_state("在线音源重连失败")
        if self.player_bar.online_list_active:
            self.daily_status_label.setText(f"《{song_item.get('title', '')}》重连失败，已自动切下一首")
            self.on_daily_online_next("stall")

    def on_daily_online_next(self, _reason="auto"):
        if not self.daily_songs:
            return
        if _reason in ("error", "stall"):
            self._daily_consec_errors += 1
            if self._daily_consec_errors > 5:
                self.player_bar.release_media()
                self.daily_status_label.setText("连续多首在线音源异常，请检查网络或点击「换一批」")
                return
        else:
            self._daily_consec_errors = 0

        total = len(self.daily_songs)
        if (
            0 <= self._next_daily_index < total
            and (total == 1 or self._next_daily_index != self.current_daily_index)
        ):
            nxt_idx = self._next_daily_index
        else:
            nxt_idx = self._pick_next_daily_index(self.current_daily_index)
        self._next_daily_index = -1
        self.play_daily_at(nxt_idx)

    def on_daily_online_prev(self, _reason="manual"):
        if not self.daily_songs:
            return
        prev_idx = (self.current_daily_index - 1) % len(self.daily_songs)
        self.play_daily_at(prev_idx)

    def toggle_select_all_daily(self):
        row_count = self.daily_table.rowCount()
        if row_count == 0:
            return
        any_unchecked = False
        for row in range(row_count):
            chk = self.daily_table.item(row, 0)
            st = self.daily_table.item(row, 5)
            if chk and chk.checkState() == Qt.CheckState.Unchecked and (not st or "已入库" not in st.text()):
                any_unchecked = True
                break

        for row in range(row_count):
            chk = self.daily_table.item(row, 0)
            st = self.daily_table.item(row, 5)
            if not chk:
                continue
            if any_unchecked:
                if not st or "已入库" not in st.text():
                    chk.setCheckState(Qt.CheckState.Checked)
            else:
                chk.setCheckState(Qt.CheckState.Unchecked)

    def _get_daily_target_rows(self):
        checked = []
        for row in range(self.daily_table.rowCount()):
            chk = self.daily_table.item(row, 0)
            if chk and chk.checkState() == Qt.CheckState.Checked:
                checked.append(row)
        if checked:
            return checked
        sel = sorted({idx.row() for idx in self.daily_table.selectionModel().selectedRows()})
        return [r for r in sel if 0 <= r < len(self.daily_songs)]

    def download_selected_daily(self):
        rows = self._get_daily_target_rows()
        if not rows:
            QMessageBox.information(self, "提示", "请先勾选或选中要下载入库的推荐歌曲！")
            return
        songs_to_dl = [self._inject_cached_custom_lrc(self.daily_songs[r]) for r in rows]
        self._start_daily_download(songs_to_dl)

    def _start_daily_download(self, songs_to_dl):
        if self.daily_dl_worker and self.daily_dl_worker.isRunning():
            QMessageBox.information(self, "提示", "当前已有推荐歌曲正在下载入库，请稍候...")
            return
        if not self._ensure_library_writable_or_prompt("下载推荐歌曲"):
            return
        self.btn_daily_import_selected.setEnabled(False)
        self.daily_dl_progress.setVisible(True)
        self.daily_dl_progress.setValue(0)
        self.daily_status_label.setStyleSheet("color: #38bdf8; font-size: 12px;")

        self.daily_dl_worker = DownloadWorker(songs_to_dl, self.library_dir)
        self.daily_dl_worker.log_signal.connect(lambda m: self.daily_status_label.setText(m.strip()))
        self.daily_dl_worker.progress_signal.connect(
            lambda cur, tot: self.daily_dl_progress.setValue(int(cur / max(tot, 1) * 100))
        )
        self.daily_dl_worker.song_downloaded.connect(self.on_single_song_downloaded)
        self.daily_dl_worker.finished.connect(self.on_daily_download_finished)
        self.daily_dl_worker.start()

    def on_daily_download_finished(self, success, skipped, failed, _cancelled):
        self.btn_daily_import_selected.setEnabled(True)
        self.daily_dl_progress.setVisible(False)
        self.load_local_library()
        self.render_daily_songs()
        self.analyze_diff()

        srv_cfg = self._get_server_cfg()
        cloud_on = self._is_server_ready(srv_cfg) and srv_cfg.get("auto_upload", True)
        self.daily_status_label.setStyleSheet("color: #10b981; font-size: 12px;")
        self.daily_status_label.setText(
            f"入库完成：成功 {success} 首（已自动推送服务器），跳过已有 {skipped} 首，失败 {failed} 首"
            if cloud_on
            else f"入库完成：成功 {success} 首，跳过已有 {skipped} 首，失败 {failed} 首"
        )

    def dislike_selected_daily(self, explicit_rows=None):
        rows = explicit_rows if explicit_rows is not None else self._get_daily_target_rows()
        if not rows:
            QMessageBox.information(self, "提示", "请先勾选或选中不喜欢的推荐歌曲！")
            return

        rows = sorted(set(rows), reverse=True)
        playing_disliked = (
            self.player_bar.is_preview_mode
            and self.player_bar.online_list_active
            and self.current_daily_index in rows
        )

        removed_items = []
        for r in rows:
            if 0 <= r < len(self.daily_songs):
                s = self.daily_songs.pop(r)
                removed_items.append(s)
                daily_recommend.remove_song_from_daily_cache(s.get("title", ""), s.get("artist", ""))
                if r < self.current_daily_index:
                    self.current_daily_index -= 1

        if removed_items:
            daily_recommend.add_to_blacklist(removed_items)

        self.render_daily_songs()
        self.daily_status_label.setStyleSheet("color: #94a3b8; font-size: 12px;")
        self.daily_status_label.setText(f"已移出 {len(removed_items)} 首歌曲并加入不再推荐黑名单")

        if playing_disliked:
            if self.daily_songs:
                nxt_idx = max(0, min(self.current_daily_index, len(self.daily_songs) - 1))
                self.current_daily_index = -1
                self.play_daily_at(nxt_idx)
            else:
                self.player_bar.release_media()

    def show_daily_context_menu(self, pos):
        item = self.daily_table.itemAt(pos)
        if item is None:
            return
        row = item.row()
        if not self.daily_table.selectionModel().isRowSelected(row, self.daily_table.rootIndex()):
            self.daily_table.selectRow(row)
        if not (0 <= row < len(self.daily_songs)):
            return

        song_item = self.daily_songs[row]
        menu = QMenu(self)

        act_play = QAction("立即流式播放", self)
        act_play.triggered.connect(lambda: self.play_daily_at(row))
        menu.addAction(act_play)

        act_dl = QAction("下载入库并同步到服务器", self)
        act_dl.triggered.connect(lambda: self._start_daily_download([song_item]))
        menu.addAction(act_dl)

        act_fav = QAction("下载并收藏到我喜欢", self)
        act_fav.triggered.connect(lambda: self._download_and_favorite_online_songs([song_item]))
        menu.addAction(act_fav)

        menu.addSeparator()
        act_dis = QAction("不喜欢（不再推荐）", self)
        act_dis.triggered.connect(lambda: self.dislike_selected_daily(explicit_rows=[row]))
        menu.addAction(act_dis)

        menu.exec(self.daily_table.viewport().mapToGlobal(pos))

    # ----------------- Page 2: 在线搜歌下载 ----------------- #

    def init_search_page(self):
        layout = QVBoxLayout(self.page_search)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(14)

        title_lbl = QLabel("在线搜歌下载")
        title_lbl.setStyleSheet("color: #f8fafc; font-size: 20px; font-weight: 700;")
        sub_lbl = QLabel("多源高清检索 · 自动拦截试听/VIP 提示音 · 下载后自动内嵌 ID3 并上传服务器")
        sub_lbl.setStyleSheet("color: #64748b; font-size: 12px;")
        layout.addWidget(title_lbl)
        layout.addWidget(sub_lbl)

        search_bar = QHBoxLayout()
        search_bar.setSpacing(8)
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("输入歌名、歌手或关键字（如：周杰伦、晴天、方大同）...")
        self.search_input.returnPressed.connect(self.start_search)

        self.btn_search = QPushButton(" 搜索")
        self.btn_search.setProperty("variant", "primary")
        self.btn_search.setIcon(make_icon("search", "#ffffff", 15))
        self.btn_search.setIconSize(QSize(15, 15))
        self.btn_search.setFixedWidth(92)
        self.btn_search.clicked.connect(self.start_search)

        self.btn_toggle_all = QPushButton("全选 / 取消")
        self.btn_toggle_all.clicked.connect(self.toggle_select_all_search)

        self.btn_preview_search = QPushButton(" 试听")
        self.btn_preview_search.setIcon(make_icon("play", "#38bdf8", 14))
        self.btn_preview_search.setIconSize(QSize(14, 14))
        self.btn_preview_search.setToolTip("在线流式试听当前选中行，满意后再勾选下载")
        self.btn_preview_search.clicked.connect(self.preview_selected_search)

        self.btn_download_selected = QPushButton(" 下载所选")
        self.btn_download_selected.setProperty("variant", "success")
        self.btn_download_selected.setIcon(make_icon("download", "#ffffff", 15))
        self.btn_download_selected.setIconSize(QSize(15, 15))
        self.btn_download_selected.clicked.connect(self.download_selected)

        self.btn_cancel_download = QPushButton(" 停止")
        self.btn_cancel_download.setProperty("variant", "danger")
        self.btn_cancel_download.setIcon(make_icon("stop", "#fca5a5", 13))
        self.btn_cancel_download.setIconSize(QSize(13, 13))
        self.btn_cancel_download.setVisible(False)
        self.btn_cancel_download.clicked.connect(self.cancel_download)

        search_bar.addWidget(self.search_input, 1)
        search_bar.addWidget(self.btn_search)
        search_bar.addWidget(self.btn_toggle_all)
        search_bar.addWidget(self.btn_preview_search)
        search_bar.addWidget(self.btn_download_selected)
        search_bar.addWidget(self.btn_cancel_download)
        layout.addLayout(search_bar)

        # 音源切换、音质偏好与 QQ 会员状态条
        src_cfg = self.config.get("sources", {})
        enabled_srcs = set(src_cfg.get("enabled") or ["qq", "kuwo", "163"])
        source_bar = QHBoxLayout()
        source_bar.setSpacing(12)

        lbl_src = QLabel("搜索音源:")
        lbl_src.setStyleSheet("color: #94a3b8; font-size: 12px;")
        source_bar.addWidget(lbl_src)

        self._source_checkboxes = {}
        for skey, slabel in [("qq", "QQ音乐"), ("kuwo", "酷我"), ("163", "网易云"), ("bili", "B站音频")]:
            chk = QCheckBox(slabel)
            chk.setChecked(skey in enabled_srcs)
            chk.stateChanged.connect(lambda _st, k=skey: self._on_source_filter_changed(k))
            source_bar.addWidget(chk)
            self._source_checkboxes[skey] = chk

        lbl_q = QLabel("音质:")
        lbl_q.setStyleSheet("color: #94a3b8; font-size: 12px; margin-left: 4px;")
        source_bar.addWidget(lbl_q)

        self.cmb_search_quality = QComboBox()
        self.cmb_search_quality.addItem("320k MP3", "320")
        self.cmb_search_quality.addItem("无损转320k", "flac")
        self.cmb_search_quality.addItem("标准128k", "128")
        q_idx = self.cmb_search_quality.findData(src_cfg.get("quality", "320"))
        self.cmb_search_quality.setCurrentIndex(q_idx if q_idx >= 0 else 0)
        self.cmb_search_quality.currentIndexChanged.connect(self._on_search_quality_changed)
        source_bar.addWidget(self.cmb_search_quality)

        source_bar.addStretch()

        self.lbl_qq_vip_badge = QLabel()
        self.lbl_qq_vip_badge.setStyleSheet("font-size: 12px;")
        source_bar.addWidget(self.lbl_qq_vip_badge)

        self.btn_source_cfg = QPushButton(" QQ会员 / 音源配置")
        self.btn_source_cfg.setIcon(make_icon("plug", "#38bdf8", 13))
        self.btn_source_cfg.setIconSize(QSize(13, 13))
        self.btn_source_cfg.clicked.connect(self.open_source_config_dialog)
        source_bar.addWidget(self.btn_source_cfg)
        self._refresh_qq_badge()
        layout.addLayout(source_bar)

        self.search_table = QTableWidget(0, 7)
        self.search_table.setHorizontalHeaderLabels(["选择", "歌曲名", "歌手", "专辑", "时长", "音源", "状态"])
        self.search_table.verticalHeader().setVisible(False)
        self.search_table.setShowGrid(False)
        sh = self.search_table.horizontalHeader()
        sh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        sh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        sh.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        sh.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        sh.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        sh.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        sh.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)
        self.search_table.setColumnWidth(0, 48)
        self.search_table.setColumnWidth(2, 150)
        self.search_table.setColumnWidth(3, 160)
        self.search_table.setColumnWidth(4, 64)
        self.search_table.setColumnWidth(5, 96)
        self.search_table.setColumnWidth(6, 86)
        self.search_table.verticalHeader().setDefaultSectionSize(36)
        self.search_table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.search_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.search_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.search_table.setAlternatingRowColors(True)
        self.search_table.cellDoubleClicked.connect(self.on_search_row_double_clicked)
        self.search_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.search_table.customContextMenuRequested.connect(self.show_search_context_menu)
        layout.addWidget(self.search_table, 1)

        self.search_progress = QProgressBar()
        self.search_progress.setValue(0)
        self.search_progress.setFixedHeight(8)
        self.search_progress.setTextVisible(False)
        layout.addWidget(self.search_progress)

        self.search_log = QTextEdit()
        self.search_log.setReadOnly(True)
        self.search_log.setFixedHeight(104)
        self.search_log.setPlaceholderText("下载日志、防试听校验与自动上传服务器信息将在此实时输出...")
        layout.addWidget(self.search_log)

    def _get_selected_search_sources(self):
        return [k for k, chk in self._source_checkboxes.items() if chk.isChecked()]

    def _check_qq_cookie_on_startup(self):
        ck_str = (self.config.get("sources") or {}).get("qq_cookie", "")
        import music_sources
        info = music_sources.parse_qq_cookie(ck_str)
        if not info.get("has_auth"):
            self._qq_cookie_live_state = None
            self._qq_cookie_live_msg = ""
            self._refresh_qq_badge()
            return
        worker = QQCookieCheckWorker(ck_str)
        worker.finished.connect(self._on_startup_qq_cookie_checked)
        self._track_bg_worker(worker)
        self._startup_cookie_worker = worker
        worker.start()

    def _on_startup_qq_cookie_checked(self, ok, msg, _detail):
        self._qq_cookie_live_state = bool(ok)
        self._qq_cookie_live_msg = str(msg or "")
        self._refresh_qq_badge()
        if not ok and hasattr(self, "daily_status_label") and not (self.daily_worker and self.daily_worker.isRunning()):
            self.daily_status_label.setToolTip(self._qq_cookie_live_msg)

    def _refresh_qq_badge(self):
        ck_str = (self.config.get("sources") or {}).get("qq_cookie", "")
        import music_sources
        info = music_sources.parse_qq_cookie(ck_str)
        if not info["has_auth"]:
            self.lbl_qq_vip_badge.setStyleSheet("color: #94a3b8; font-size: 12px;")
            self.lbl_qq_vip_badge.setText("○ QQ会员未配置（仅公开源）")
            self.lbl_qq_vip_badge.setToolTip("")
        elif self._qq_cookie_live_state is False:
            self.lbl_qq_vip_badge.setStyleSheet("color: #f97316; font-size: 12px; font-weight: 600;")
            self.lbl_qq_vip_badge.setText(f"▲ QQ会员已过期，请重新扫码 ({info['masked_uin']})")
            self.lbl_qq_vip_badge.setToolTip(self._qq_cookie_live_msg or "Cookie 已过期或无会员权限，请点击「音源与会员设置」重新扫码。")
        elif self._qq_cookie_live_state is True:
            self.lbl_qq_vip_badge.setStyleSheet("color: #34d399; font-size: 12px; font-weight: 600;")
            self.lbl_qq_vip_badge.setText(f"● QQ会员有效 ({info['masked_uin']})")
            self.lbl_qq_vip_badge.setToolTip(self._qq_cookie_live_msg)
        else:
            self.lbl_qq_vip_badge.setStyleSheet("color: #38bdf8; font-size: 12px; font-weight: 600;")
            self.lbl_qq_vip_badge.setText(f"● QQ会员校验中 ({info['masked_uin']})")
            self.lbl_qq_vip_badge.setToolTip("正在联网校验 QQ 音乐会员凭证...")

    def _on_source_filter_changed(self, changed_key):
        selected = self._get_selected_search_sources()
        if not selected:
            # 至少保留 1 个启用音源
            chk = self._source_checkboxes.get(changed_key)
            if chk:
                chk.blockSignals(True)
                chk.setChecked(True)
                chk.blockSignals(False)
            selected = [changed_key]
        src_cfg = self.config.setdefault("sources", {})
        src_cfg["enabled"] = selected
        music_api.configure_sources(src_cfg)
        save_config(self.config)

    def _on_search_quality_changed(self):
        q = self.cmb_search_quality.currentData() or "320"
        src_cfg = self.config.setdefault("sources", {})
        src_cfg["quality"] = q
        music_api.configure_sources(src_cfg)
        save_config(self.config)

    def open_source_config_dialog(self):
        src_cfg = dict(self.config.get("sources", {}))
        dlg = SourceConfigDialog(src_cfg, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            updated = dlg.get_updated_config()
            updated["enabled"] = self._get_selected_search_sources() or ["qq", "kuwo", "163"]
            self.config["sources"] = updated
            music_api.configure_sources(updated)
            save_config(self.config)

            self.cmb_search_quality.blockSignals(True)
            q_idx = self.cmb_search_quality.findData(updated.get("quality", "320"))
            self.cmb_search_quality.setCurrentIndex(q_idx if q_idx >= 0 else 0)
            self.cmb_search_quality.blockSignals(False)

            self._qq_cookie_live_state = None
            self._qq_cookie_live_msg = ""
            self._refresh_qq_badge()
            self._check_qq_cookie_on_startup()
            self.search_log.append("✓ 已更新音源与 QQ 会员配置。")

    def start_search(self):
        kw = self.search_input.text().strip()
        if not kw:
            return
        selected_sources = self._get_selected_search_sources()
        names = "、".join(music_api.SOURCE_LABELS.get(k, k) for k in selected_sources)
        self.btn_search.setEnabled(False)
        self.search_log.append(f"正在并发检索 [{names}]: {kw}...")
        self.search_worker = SearchWorker(kw, sources=selected_sources)
        self.search_worker.finished.connect(self.on_search_finished)
        self.search_worker.error.connect(self.on_search_error)
        self.search_worker.start()

    def on_search_error(self, err_msg):
        self.btn_search.setEnabled(True)
        self.search_log.append(f"✗ 搜索异常: {err_msg}")

    def on_search_finished(self, results):
        self.btn_search.setEnabled(True)
        self.search_results = results
        self.search_table.setUpdatesEnabled(False)
        self.search_table.setRowCount(len(results))

        src_color_map = {
            "qq": "#34d399",
            "kuwo": "#38bdf8",
            "163": "#f87171",
            "bili": "#f472b6",
        }

        for row, s in enumerate(results):
            already = music_api.is_song_in_index(
                s["title"], s["artist"], self.existing_pair_keys, self.existing_file_keys
            )

            chk_item = QTableWidgetItem()
            chk_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable)
            chk_item.setCheckState(Qt.CheckState.Unchecked)
            self.search_table.setItem(row, 0, chk_item)
            self.search_table.setItem(row, 1, QTableWidgetItem(s["title"]))
            self.search_table.setItem(row, 2, QTableWidgetItem(s["artist"]))
            self.search_table.setItem(row, 3, QTableWidgetItem(s["album"]))
            self.search_table.setItem(row, 4, QTableWidgetItem(format_duration_sec(s["duration"])))

            src_key = s.get("source", "")
            base_name = music_api.SOURCE_LABELS.get(src_key, src_key or "未知")
            q_label = s.get("quality_label", "")
            src_disp = f"{base_name}·{q_label}" if (src_key == "qq" and q_label) else base_name
            src_item = QTableWidgetItem(src_disp)
            src_item.setForeground(QColor(src_color_map.get(src_key, "#94a3b8")))
            self.search_table.setItem(row, 5, src_item)

            status_item = QTableWidgetItem("曲库已有" if already else "可下载")
            status_item.setForeground(QColor("#10b981") if already else QColor("#64748b"))
            self.search_table.setItem(row, 6, status_item)

        self.search_table.setUpdatesEnabled(True)
        self.search_log.append(f"搜索完成，找到 {len(results)} 首相关歌曲（双击行可快速勾选）。")

    def on_search_row_double_clicked(self, row, _col):
        item = self.search_table.item(row, 0)
        if item:
            new_state = Qt.CheckState.Unchecked if item.checkState() == Qt.CheckState.Checked else Qt.CheckState.Checked
            item.setCheckState(new_state)

    def show_search_context_menu(self, pos):
        item = self.search_table.itemAt(pos)
        if item is None:
            return
        row = item.row()
        self.search_table.selectRow(row)
        menu = QMenu(self)
        act_prev = QAction("在线试听此曲", self)
        act_prev.triggered.connect(self.preview_selected_search)
        menu.addAction(act_prev)
        act_chk = QAction("勾选 / 取消勾选下载", self)
        act_chk.triggered.connect(lambda: self.on_search_row_double_clicked(row, 0))
        menu.addAction(act_chk)
        menu.exec(self.search_table.viewport().mapToGlobal(pos))

    def preview_selected_search(self):
        row = self.search_table.currentRow()
        if row < 0 or row >= len(self.search_results):
            QMessageBox.information(self, "提示", "请先点击选中一首搜索结果再试听！")
            return
        song_item = self.search_results[row]
        self.btn_preview_search.setEnabled(False)
        self.search_log.append(f"正在解析《{song_item['artist']} - {song_item['title']}》在线试听流...")
        self.preview_worker = PreviewWorker(song_item)
        self.preview_worker.finished.connect(self.on_preview_resolved)
        self.preview_worker.start()

    def on_preview_resolved(self, ok, song_item, url, info):
        self.btn_preview_search.setEnabled(True)
        if ok and url:
            self.current_daily_index = -1
            self.current_playing_id = None
            self._highlight_playing_row()
            self._highlight_daily_row()
            self.player_bar.play_online_preview(song_item, url, source_label=info, from_daily=False)
            self._fetch_online_meta_async(song_item)
            self.refresh_player_favorite_state()
            self.search_log.append(f"  ▶ 开始在线试听 [{info}]: {song_item['artist']} - {song_item['title']}")
        else:
            self.search_log.append(f"  ✗ 无法试听《{song_item['title']}》: {info}")
            QMessageBox.information(self, "暂无法试听", f"《{song_item['title']}》暂无法直接试听：\n{info}")

    def toggle_select_all_search(self):
        row_count = self.search_table.rowCount()
        if row_count == 0:
            return
        any_unchecked = False
        for row in range(row_count):
            chk = self.search_table.item(row, 0)
            st = self.search_table.item(row, 6)
            if chk and chk.checkState() == Qt.CheckState.Unchecked and (not st or "已有" not in st.text()):
                any_unchecked = True
                break

        for row in range(row_count):
            chk = self.search_table.item(row, 0)
            st = self.search_table.item(row, 6)
            if not chk:
                continue
            if any_unchecked:
                if not st or "已有" not in st.text():
                    chk.setCheckState(Qt.CheckState.Checked)
            else:
                chk.setCheckState(Qt.CheckState.Unchecked)

    def download_selected(self):
        selected_songs = []
        for row in range(self.search_table.rowCount()):
            item = self.search_table.item(row, 0)
            if item and item.checkState() == Qt.CheckState.Checked:
                selected_songs.append(self._inject_cached_custom_lrc(self.search_results[row]))

        if not selected_songs:
            QMessageBox.information(self, "提示", "请先勾选需要下载的歌曲！")
            return

        if not self._ensure_library_writable_or_prompt("下载歌曲"):
            return

        self.btn_download_selected.setEnabled(False)
        self.btn_cancel_download.setVisible(True)
        self.btn_cancel_download.setEnabled(True)
        self.search_progress.setValue(0)

        self.dl_worker = DownloadWorker(selected_songs, self.library_dir)
        self.dl_worker.log_signal.connect(self.search_log.append)
        self.dl_worker.progress_signal.connect(lambda cur, tot: self.search_progress.setValue(int(cur / max(tot, 1) * 100)))
        self.dl_worker.song_downloaded.connect(self.on_single_song_downloaded)
        self.dl_worker.finished.connect(self.on_download_finished)
        self.dl_worker.start()

    def on_single_song_downloaded(self, record):
        key = (
            music_api.normalize_key(record.get("title")),
            music_api.normalize_key(record.get("artist")),
        )
        first_artist = re.split(r"[/&_、,，]", key[1])[0].strip() if key[1] else ""
        matched_pending = None
        for pk in list(self.pending_favorite_keys):
            if pk == key or (first_artist and pk == (key[0], first_artist)):
                matched_pending = pk
                break
        if matched_pending is not None:
            self.pending_favorite_keys.discard(matched_pending)
            try:
                music_api.set_songs_favorite(self.library_dir, [record.get("id")], True)
            except Exception as e:
                self.player_bar.lyric_label.setText(f"已下载但收藏标记失败: {e}")

        self.load_local_library()
        srv_cfg = self._get_server_cfg()
        if self._is_server_ready(srv_cfg) and srv_cfg.get("auto_upload", True):
            self.cloud_worker.enqueue("upload", srv_cfg, self.library_dir, record)
            self.search_log.append(f"  → 已自动加入服务器上传队列: {record.get('title', '')}")

    def cancel_download(self):
        if self.dl_worker and self.dl_worker.isRunning():
            self.dl_worker.cancel()
            self.btn_cancel_download.setEnabled(False)
            self.search_log.append("正在请求停止当前下载队列，将在当前歌曲结束后停止...")

    def on_download_finished(self, success, skipped, failed, cancelled):
        self.btn_download_selected.setEnabled(True)
        self.btn_cancel_download.setVisible(False)
        self.search_progress.setValue(100 if not cancelled else self.search_progress.value())

        tag = "已手动停止" if cancelled else "批次下载完成"
        self.search_log.append(f"\n{tag}：成功 {success} 首，跳过已有 {skipped} 首，失败/VIP拦截 {failed} 首。")
        self.load_local_library()
        if self.search_results:
            self.on_search_finished(self.search_results)
        self.analyze_diff()

        srv_cfg = self._get_server_cfg()
        cloud_note = (
            "\n新歌曲已进入后台自动同步上传到服务器。"
            if (success > 0 and self._is_server_ready(srv_cfg) and srv_cfg.get("auto_upload", True))
            else ""
        )
        QMessageBox.information(
            self,
            tag,
            f"下载与 ID3v2.3 标签固化结束！\n成功入库: {success} 首\n重复跳过: {skipped} 首\nVIP限制/失败: {failed} 首{cloud_note}",
        )

    # ----------------- Page 2: 云端服务器同步 ----------------- #

    def init_server_page(self):
        layout = QVBoxLayout(self.page_server)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(14)

        title_lbl = QLabel("云端服务器同步")
        title_lbl.setStyleSheet("color: #f8fafc; font-size: 20px; font-weight: 700;")
        sub_lbl = QLabel("自动联动车机端音乐服务 · 下载即上传、听歌删歌即同步删除远端文件")
        sub_lbl.setStyleSheet("color: #64748b; font-size: 12px;")
        layout.addWidget(title_lbl)
        layout.addWidget(sub_lbl)

        srv = self.config.get("server", {})

        # 卡片 1：SSH / SFTP 连接配置（使用 scoped property card="true"，绝不污染子控件！）
        cfg_card = QFrame()
        cfg_card.setProperty("card", True)
        cfg_layout = QVBoxLayout(cfg_card)
        cfg_layout.setContentsMargins(18, 16, 18, 16)
        cfg_layout.setSpacing(12)

        cfg_title = QLabel("SSH / SFTP 连接配置")
        cfg_title.setStyleSheet("color: #f1f5f9; font-size: 14px; font-weight: 700;")
        cfg_layout.addWidget(cfg_title)

        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)

        self.srv_host_input = QLineEdit(srv.get("host", ""))
        self.srv_host_input.setPlaceholderText("例如: 服务器 IP 或域名")
        self.srv_port_input = QLineEdit(str(srv.get("port", 22)))
        self.srv_port_input.setFixedWidth(96)
        self.srv_user_input = QLineEdit(srv.get("user", "root"))
        self.srv_pass_input = QLineEdit(srv.get("password", ""))
        self.srv_pass_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.srv_pass_input.setPlaceholderText("SSH 登录密码")
        self.srv_dir_input = QLineEdit(srv.get("remote_dir", app_paths.DEFAULT_REMOTE_DIR))

        for row_idx, (l1, w1, l2, w2) in enumerate(
            [
                ("服务器地址", self.srv_host_input, "端口", self.srv_port_input),
                ("登录账号", self.srv_user_input, "密码", self.srv_pass_input),
            ]
        ):
            lbl1 = QLabel(l1)
            lbl1.setStyleSheet("color: #94a3b8; font-size: 12px;")
            lbl2 = QLabel(l2)
            lbl2.setStyleSheet("color: #94a3b8; font-size: 12px;")
            grid.addWidget(lbl1, row_idx, 0)
            grid.addWidget(w1, row_idx, 1)
            grid.addWidget(lbl2, row_idx, 2)
            grid.addWidget(w2, row_idx, 3)

        lbl_dir = QLabel("远端目录")
        lbl_dir.setStyleSheet("color: #94a3b8; font-size: 12px;")
        grid.addWidget(lbl_dir, 2, 0)
        grid.addWidget(self.srv_dir_input, 2, 1, 1, 3)
        cfg_layout.addLayout(grid)

        opt_row = QHBoxLayout()
        opt_row.setSpacing(20)
        self.chk_auto_upload = QCheckBox("下载新歌后自动上传到服务器")
        self.chk_auto_upload.setChecked(bool(srv.get("auto_upload", True)))
        self.chk_auto_delete = QCheckBox("听歌/管理删除歌曲时同步删除服务器歌曲")
        self.chk_auto_delete.setChecked(bool(srv.get("auto_delete", True)))
        opt_row.addWidget(self.chk_auto_upload)
        opt_row.addWidget(self.chk_auto_delete)
        opt_row.addStretch()
        cfg_layout.addLayout(opt_row)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        self.btn_save_srv = QPushButton(" 保存配置")
        self.btn_save_srv.setProperty("variant", "primary")
        self.btn_save_srv.setIcon(make_icon("save", "#ffffff", 15))
        self.btn_save_srv.setIconSize(QSize(15, 15))
        self.btn_save_srv.clicked.connect(self.save_server_config_action)

        self.btn_test_srv = QPushButton(" 测试连接并查看远端状态")
        self.btn_test_srv.setIcon(make_icon("plug", "#cbd5e1", 15))
        self.btn_test_srv.setIconSize(QSize(15, 15))
        self.btn_test_srv.clicked.connect(self.test_server_connection)

        self.btn_retry_cloud = QPushButton(" 重试离线失败任务")
        self.btn_retry_cloud.setIcon(make_icon("refresh", "#fbbf24", 14))
        self.btn_retry_cloud.setIconSize(QSize(14, 14))
        self.btn_retry_cloud.clicked.connect(self.retry_failed_cloud_tasks)

        self.srv_test_label = QLabel("配置保存在本机用户目录，开启联动后下歌/删歌全自动后台同步（支持断网任务持久化续传）。")
        self.srv_test_label.setStyleSheet("color: #64748b; font-size: 12px;")
        self.srv_test_label.setWordWrap(True)

        btn_row.addWidget(self.btn_save_srv)
        btn_row.addWidget(self.btn_test_srv)
        btn_row.addWidget(self.btn_retry_cloud)
        btn_row.addStretch()
        cfg_layout.addLayout(btn_row)
        cfg_layout.addWidget(self.srv_test_label)
        layout.addWidget(cfg_card)

        # 卡片 2：一键镜像对齐
        mirror_card = QFrame()
        mirror_card.setProperty("card", True)
        mirror_layout = QVBoxLayout(mirror_card)
        mirror_layout.setContentsMargins(18, 16, 18, 16)
        mirror_layout.setSpacing(10)

        mirror_title = QLabel("一键镜像对齐（以本地曲库为准补传新增 + 清理远端已删歌曲）")
        mirror_title.setStyleSheet("color: #f1f5f9; font-size: 14px; font-weight: 700;")
        mirror_layout.addWidget(mirror_title)

        mirror_bar = QHBoxLayout()
        self.chk_mirror_delete_extra = QCheckBox("同时清理服务器上已不存在于本地的多余歌曲与冗余文件")
        self.chk_mirror_delete_extra.setChecked(True)

        self.btn_mirror_sync = QPushButton(" 立即一键对齐服务器")
        self.btn_mirror_sync.setProperty("variant", "success")
        self.btn_mirror_sync.setIcon(make_icon("refresh", "#ffffff", 15))
        self.btn_mirror_sync.setIconSize(QSize(15, 15))
        self.btn_mirror_sync.clicked.connect(self.start_server_mirror)

        self.btn_cancel_mirror = QPushButton(" 停止")
        self.btn_cancel_mirror.setProperty("variant", "danger")
        self.btn_cancel_mirror.setIcon(make_icon("stop", "#fca5a5", 13))
        self.btn_cancel_mirror.setIconSize(QSize(13, 13))
        self.btn_cancel_mirror.setVisible(False)
        self.btn_cancel_mirror.clicked.connect(self.cancel_server_mirror)

        mirror_bar.addWidget(self.chk_mirror_delete_extra, 1)
        mirror_bar.addWidget(self.btn_mirror_sync)
        mirror_bar.addWidget(self.btn_cancel_mirror)
        mirror_layout.addLayout(mirror_bar)

        self.srv_progress = QProgressBar()
        self.srv_progress.setValue(0)
        self.srv_progress.setFixedHeight(8)
        self.srv_progress.setTextVisible(False)
        mirror_layout.addWidget(self.srv_progress)
        layout.addWidget(mirror_card)

        self.cloud_log = QTextEdit()
        self.cloud_log.setReadOnly(True)
        self.cloud_log.setPlaceholderText("云端自动上传、听歌联动删除与镜像对齐日志将在此实时记录...")
        layout.addWidget(self.cloud_log, 1)

    def _get_server_cfg(self):
        try:
            port = int(self.srv_port_input.text().strip() or 22)
        except Exception:
            port = 22
        return {
            "host": self.srv_host_input.text().strip(),
            "port": port,
            "user": self.srv_user_input.text().strip(),
            "password": self.srv_pass_input.text(),
            "remote_dir": self.srv_dir_input.text().strip() or app_paths.DEFAULT_REMOTE_DIR,
            "auto_upload": self.chk_auto_upload.isChecked(),
            "auto_delete": self.chk_auto_delete.isChecked(),
        }

    def _is_server_ready(self, cfg=None):
        c = cfg or self._get_server_cfg()
        return bool(c.get("host") and c.get("user") and c.get("password") and c.get("remote_dir"))

    def refresh_cloud_badge_idle(self):
        cfg = self._get_server_cfg()
        if self._is_server_ready(cfg):
            self.cloud_status_btn.setToolTip(f"服务器: {cfg['host']}:{cfg.get('port', 22)} ({cfg['remote_dir']})")
            self.on_cloud_status_changed("云端已就绪 · 自动同步", "#10b981")
        else:
            self.cloud_status_btn.setToolTip("点击前往配置云端音乐服务器")
            self.on_cloud_status_changed("云端未配置", "#64748b")

    def on_cloud_status_changed(self, text, color):
        self.cloud_dot.setStyleSheet(f"color: {color}; font-size: 10px;")
        self.cloud_status_btn.setText(text)
        self.cloud_status_btn.setStyleSheet(
            f"text-align: left; padding: 2px 4px; font-size: 12px; color: {color}; font-weight: 600;"
        )

    def append_cloud_log(self, msg):
        self.cloud_log.append(msg)

    def save_server_config_action(self):
        cfg = self._get_server_cfg()
        self.config["server"] = cfg
        save_config(self.config)
        self.refresh_cloud_badge_idle()
        self.srv_test_label.setStyleSheet("color: #10b981; font-size: 12px;")
        self.srv_test_label.setText("服务器配置已保存生效")

    def retry_failed_cloud_tasks(self):
        cnt = self.cloud_worker.retry_failed_tasks()
        if cnt == 0:
            cnt = self.cloud_worker.load_persisted_tasks()
        if cnt > 0:
            self.append_cloud_log(f"[{datetime.now().strftime('%H:%M:%S')}] 已重新触发 {cnt} 项离线云端同步任务...")
        else:
            QMessageBox.information(self, "提示", "当前没有待重试的离线失败任务。")

    def test_server_connection(self):
        cfg = self._get_server_cfg()
        if not self._is_server_ready(cfg):
            QMessageBox.warning(self, "配置不完整", "请先填写完整的服务器 IP、账号、密码和远端路径。")
            return
        self.config["server"] = cfg
        save_config(self.config)
        self.btn_test_srv.setEnabled(False)
        self.srv_test_label.setStyleSheet("color: #38bdf8; font-size: 12px;")
        self.srv_test_label.setText("正在连接服务器检测曲库与磁盘空间...")

        self.srv_test_worker = ServerTestWorker(cfg)
        self.srv_test_worker.finished.connect(self.on_server_test_finished)
        self.srv_test_worker.start()

    def on_server_test_finished(self, ok, msg):
        self.btn_test_srv.setEnabled(True)
        self.srv_test_label.setStyleSheet(f"color: {'#10b981' if ok else '#ef4444'}; font-size: 12px;")
        self.srv_test_label.setText(msg)
        self.append_cloud_log(f"[{datetime.now().strftime('%H:%M:%S')}] {'✓' if ok else '✗'} {msg}")
        if ok:
            self.cloud_worker.reset_error_count()
            self.refresh_cloud_badge_idle()

    def start_server_mirror(self):
        cfg = self._get_server_cfg()
        if not self._is_server_ready(cfg):
            QMessageBox.warning(self, "配置不完整", "请先填写并保存服务器连接信息。")
            return
        self.config["server"] = cfg
        save_config(self.config)

        del_extra = self.chk_mirror_delete_extra.isChecked()
        tip = "将补传本地缺失到服务器的新歌，并清理服务器上已删除的多余文件。" if del_extra else "仅补传本地缺失到服务器的新歌（不删远端文件）。"
        ans = QMessageBox.question(
            self,
            "确认镜像对齐服务器",
            f"即将以本地曲库为准同步至 {cfg['host']}:{cfg['remote_dir']}\n\n{tip}\n确定开始吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return

        self.btn_mirror_sync.setEnabled(False)
        self.btn_cancel_mirror.setVisible(True)
        self.btn_cancel_mirror.setEnabled(True)
        self.srv_progress.setValue(0)

        self.srv_mirror_worker = ServerMirrorWorker(cfg, self.library_dir, delete_remote_extra=del_extra)
        self.srv_mirror_worker.progress_signal.connect(self.on_server_mirror_progress)
        self.srv_mirror_worker.finished.connect(self.on_server_mirror_finished)
        self.srv_mirror_worker.start()

    def on_server_mirror_progress(self, msg, pct):
        self.srv_progress.setValue(pct)
        self.append_cloud_log(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}")

    def cancel_server_mirror(self):
        if self.srv_mirror_worker and self.srv_mirror_worker.isRunning():
            self.srv_mirror_worker.cancel()
            self.btn_cancel_mirror.setEnabled(False)
            self.append_cloud_log("正在安全停止服务器镜像同步...")

    def on_server_mirror_finished(self, ok, msg, _stats):
        self.btn_mirror_sync.setEnabled(True)
        self.btn_cancel_mirror.setVisible(False)
        if ok:
            self.srv_progress.setValue(100)
            self.cloud_worker.reset_error_count()
            self.on_cloud_status_changed("已与服务器对齐", "#10b981")
            QMessageBox.information(self, "对齐完成", msg)
        else:
            QMessageBox.warning(self, "对齐提示", msg)

    # ----------------- Page 3: 车载 U 盘制作 ----------------- #

    def init_usb_page(self):
        layout = QVBoxLayout(self.page_usb)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(14)

        title_lbl = QLabel("车载 U 盘制作")
        title_lbl.setStyleSheet("color: #f8fafc; font-size: 20px; font-weight: 700;")
        sub_lbl = QLabel("智能增量比对 · 仅同步新增音频与有效封面歌词 · 支持 FAT32 / exFAT 车载 U 盘")
        sub_lbl.setStyleSheet("color: #64748b; font-size: 12px;")
        layout.addWidget(title_lbl)
        layout.addWidget(sub_lbl)

        selector_card = QFrame()
        selector_card.setProperty("card", True)
        card_layout = QVBoxLayout(selector_card)
        card_layout.setContentsMargins(18, 16, 18, 16)
        card_layout.setSpacing(10)

        select_title = QLabel("选择目标车载 U 盘 / 移动存储设备")
        select_title.setStyleSheet("color: #f1f5f9; font-size: 14px; font-weight: 700;")
        card_layout.addWidget(select_title)

        drive_row = QHBoxLayout()
        drive_row.setSpacing(8)
        self.drive_combo = QComboBox()
        self.drive_combo.setMinimumHeight(34)
        self.drive_combo.currentIndexChanged.connect(self.on_drive_changed)

        btn_refresh_drives = QPushButton(" 重新扫描")
        btn_refresh_drives.setIcon(make_icon("refresh", "#cbd5e1", 15))
        btn_refresh_drives.setIconSize(QSize(15, 15))
        btn_refresh_drives.clicked.connect(self.refresh_usb_drives)

        btn_custom_folder = QPushButton(" 自定义目录")
        btn_custom_folder.setIcon(make_icon("folder", "#cbd5e1", 15))
        btn_custom_folder.setIconSize(QSize(15, 15))
        btn_custom_folder.clicked.connect(self.choose_custom_target)

        drive_row.addWidget(self.drive_combo, 1)
        drive_row.addWidget(btn_refresh_drives)
        drive_row.addWidget(btn_custom_folder)
        card_layout.addLayout(drive_row)

        sub_row = QHBoxLayout()
        sub_row.setSpacing(8)
        self.chk_usb_subfolder = QCheckBox("同步到目标子目录（推荐，规避老款车机 FAT32 根目录文件数限制）：")
        self.chk_usb_subfolder.setChecked(bool(self.config.get("usb_use_subfolder", True)))
        self.chk_usb_subfolder.stateChanged.connect(self.on_subfolder_option_changed)

        self.edt_usb_subfolder = QLineEdit(
            app_paths.sanitize_subfolder_name(self.config.get("usb_subfolder_name", app_paths.DEFAULT_USB_SUBFOLDER))
        )
        self.edt_usb_subfolder.setPlaceholderText(app_paths.DEFAULT_USB_SUBFOLDER)
        self.edt_usb_subfolder.setFixedWidth(120)
        self.edt_usb_subfolder.setEnabled(self.chk_usb_subfolder.isChecked())
        self.edt_usb_subfolder.editingFinished.connect(self.on_subfolder_option_changed)

        sub_row.addWidget(self.chk_usb_subfolder)
        sub_row.addWidget(self.edt_usb_subfolder)
        sub_row.addStretch()
        card_layout.addLayout(sub_row)

        self.drive_info_label = QLabel("正在扫描系统磁盘...")
        self.drive_info_label.setStyleSheet("color: #94a3b8; font-size: 12px;")
        card_layout.addWidget(self.drive_info_label)
        layout.addWidget(selector_card)

        diff_card = QFrame()
        diff_card.setProperty("card", True)
        diff_layout = QVBoxLayout(diff_card)
        diff_layout.setContentsMargins(18, 16, 18, 16)
        diff_layout.setSpacing(10)

        diff_title = QLabel("同步差异智能分析")
        diff_title.setStyleSheet("color: #f1f5f9; font-size: 14px; font-weight: 700;")
        diff_layout.addWidget(diff_title)

        self.diff_status_label = QLabel("请选择 U 盘后进行差异分析...")
        self.diff_status_label.setStyleSheet("color: #38bdf8; font-size: 13px;")
        self.diff_status_label.setWordWrap(True)
        diff_layout.addWidget(self.diff_status_label)

        action_row = QHBoxLayout()
        action_row.setSpacing(10)
        self.btn_check_diff = QPushButton(" 对比差异")
        self.btn_check_diff.setIcon(make_icon("search", "#cbd5e1", 15))
        self.btn_check_diff.setIconSize(QSize(15, 15))
        self.btn_check_diff.clicked.connect(self.analyze_diff)

        self.btn_sync_usb = QPushButton(" 一键增量同步到车载 U 盘")
        self.btn_sync_usb.setProperty("variant", "success")
        self.btn_sync_usb.setIcon(make_icon("usb", "#ffffff", 15))
        self.btn_sync_usb.setIconSize(QSize(15, 15))
        self.btn_sync_usb.clicked.connect(self.start_usb_sync)
        self.btn_sync_usb.setEnabled(False)

        self.btn_cancel_usb = QPushButton(" 停止同步")
        self.btn_cancel_usb.setProperty("variant", "danger")
        self.btn_cancel_usb.setIcon(make_icon("stop", "#fca5a5", 13))
        self.btn_cancel_usb.setIconSize(QSize(13, 13))
        self.btn_cancel_usb.setVisible(False)
        self.btn_cancel_usb.clicked.connect(self.cancel_usb_sync)

        action_row.addWidget(self.btn_check_diff)
        action_row.addWidget(self.btn_sync_usb)
        action_row.addWidget(self.btn_cancel_usb)
        action_row.addStretch()
        diff_layout.addLayout(action_row)
        layout.addWidget(diff_card)

        self.usb_progress = QProgressBar()
        self.usb_progress.setValue(0)
        self.usb_progress.setFixedHeight(8)
        self.usb_progress.setTextVisible(False)
        layout.addWidget(self.usb_progress)

        self.usb_log = QTextEdit()
        self.usb_log.setReadOnly(True)
        self.usb_log.setPlaceholderText("U 盘同步过程日志将显示在此...")
        layout.addWidget(self.usb_log, 1)

    def on_subfolder_option_changed(self):
        use_sub = self.chk_usb_subfolder.isChecked()
        self.edt_usb_subfolder.setEnabled(use_sub)
        sub_name = app_paths.sanitize_subfolder_name(self.edt_usb_subfolder.text())
        if self.edt_usb_subfolder.text().strip() != sub_name:
            self.edt_usb_subfolder.setText(sub_name)
        self.config["usb_use_subfolder"] = use_sub
        self.config["usb_subfolder_name"] = sub_name
        save_config(self.config)
        self.analyze_diff()

    def refresh_usb_drives(self):
        drives = usb_manager.get_removable_drives()
        self.drive_combo.blockSignals(True)
        self.drive_combo.clear()
        if not drives:
            self.drive_combo.addItem("未检测到可移动 U 盘（请插上 U 盘或选择自定义目录）", None)
            self.drive_combo.blockSignals(False)
            self.drive_info_label.setText("提示：请将 U 盘插入电脑 USB 接口，车载多媒体推荐使用 FAT32 或 exFAT 格式。")
            self.diff_status_label.setText("请先插入 U 盘或选择自定义目录。")
            self.btn_sync_usb.setEnabled(False)
            return

        for d in drives:
            self.drive_combo.addItem(d["label"], d)
        self.drive_combo.blockSignals(False)
        self.on_drive_changed(0)

    def on_drive_changed(self, idx):
        if idx < 0:
            return
        d = self.drive_combo.itemData(idx)
        if not isinstance(d, dict):
            self.btn_sync_usb.setEnabled(False)
            return

        mount = d["mount"]
        if d.get("is_custom"):
            free_gb = d.get("free_gb", -1)
            free_txt = f" | 所在盘可用空间: {free_gb:.1f} GB" if free_gb >= 0 else ""
            self.drive_info_label.setText(f"选定自定义目标文件夹: {mount}{free_txt}")
        else:
            fstype = d.get("fstype", "")
            free = d.get("free_gb", 0.0)
            if fstype.upper() == "NTFS":
                fs_tip = " <span style='color:#f59e0b;'>(注意：NTFS 部分老车机可能不识别，推荐 exFAT / FAT32)</span>"
            else:
                fs_tip = " <span style='color:#10b981;'>(车规推荐格式)</span>"
            self.drive_info_label.setText(f"选定设备: {mount} | 格式: {fstype}{fs_tip} | 可用空间: {free:.1f} GB")

        self.analyze_diff()

    def choose_custom_target(self):
        folder = QFileDialog.getExistingDirectory(self, "选择 U 盘或目标存储目录")
        if folder:
            free_bytes = usb_manager._get_free_bytes(folder)
            entry = {
                "mount": folder,
                "fstype": "",
                "is_removable": False,
                "free_bytes": free_bytes,
                "free_gb": free_bytes / (1024 ** 3) if free_bytes >= 0 else -1,
                "is_custom": True,
                "label": f"自定义目录: {folder}",
            }
            self.drive_combo.blockSignals(True)
            self.drive_combo.insertItem(0, entry["label"], entry)
            self.drive_combo.setCurrentIndex(0)
            self.drive_combo.blockSignals(False)
            self.on_drive_changed(0)

    def get_selected_target_dir(self):
        d = self.drive_combo.currentData()
        if isinstance(d, dict):
            return d.get("mount")
        return None

    def analyze_diff(self):
        target = self.get_selected_target_dir()
        if not target or not os.path.exists(target):
            self.diff_status_label.setStyleSheet("color: #64748b; font-size: 13px;")
            self.diff_status_label.setText("请先选择有效的目标 U 盘盘符或目录。")
            self.btn_sync_usb.setEnabled(False)
            return

        use_sub = self.chk_usb_subfolder.isChecked()
        sub_name = app_paths.sanitize_subfolder_name(self.edt_usb_subfolder.text())
        self.diff_info = usb_manager.scan_sync_diff(
            self.library_dir, target, use_subfolder=use_sub, subfolder_name=sub_name
        )

        mp3_cnt = len(self.diff_info["mp3_to_copy"])
        cov_cnt = len(self.diff_info["covers_to_copy"])
        lrc_cnt = len(self.diff_info["lyrics_to_copy"])
        total_bytes = self.diff_info["total_bytes"]
        actual_target = self.diff_info["actual_target"]
        space_enough = self.diff_info["space_enough"]
        free_bytes = self.diff_info["free_bytes"]

        size_str = f"{total_bytes / (1024 ** 3):.2f} GB" if total_bytes >= 1024 ** 3 else f"{total_bytes / (1024 ** 2):.1f} MB"

        if mp3_cnt == 0 and cov_cnt == 0 and lrc_cnt == 0 and not self.diff_info["need_playlist"]:
            self.diff_status_label.setStyleSheet("color: #10b981; font-size: 13px;")
            self.diff_status_label.setText(f"目标路径 [{actual_target}] 与本地曲库完全一致，已是最新状态。")
            self.btn_sync_usb.setEnabled(False)
        elif not space_enough:
            free_str = f"{free_bytes / (1024 ** 3):.2f} GB" if free_bytes >= 0 else "未知"
            self.diff_status_label.setStyleSheet("color: #ef4444; font-size: 13px; font-weight: 600;")
            self.diff_status_label.setText(
                f"目标磁盘空间不足：待同步音频 {mp3_cnt} 首 / 封面 {cov_cnt} 张 / 歌词 {lrc_cnt} 份（需 {size_str}），但当前仅剩 {free_str}。"
            )
            self.btn_sync_usb.setEnabled(False)
        else:
            self.diff_status_label.setStyleSheet("color: #38bdf8; font-size: 13px;")
            self.diff_status_label.setText(
                f"目标路径：{actual_target}\n"
                f"需增量同步：新增/更新音频 {mp3_cnt} 首 | 封面 {cov_cnt} 张 | 歌词 {lrc_cnt} 份 | 合计 {size_str}"
            )
            self.btn_sync_usb.setEnabled(True)

    def start_usb_sync(self):
        target = self.get_selected_target_dir()
        if not target or not self.diff_info:
            return
        if not self.diff_info.get("space_enough", True):
            QMessageBox.warning(self, "空间不足", "目标 U 盘可用空间不足，无法开始同步。")
            return

        self.btn_sync_usb.setEnabled(False)
        self.btn_check_diff.setEnabled(False)
        self.btn_cancel_usb.setVisible(True)
        self.btn_cancel_usb.setEnabled(True)
        self.usb_progress.setValue(0)
        self.usb_log.append(f"开始向 [{self.diff_info.get('actual_target', target)}] 增量同步数据...")

        self.sync_worker = UsbSyncWorker(self.library_dir, target, self.diff_info)
        self.sync_worker.progress_signal.connect(self.on_usb_progress)
        self.sync_worker.finished.connect(self.on_usb_sync_finished)
        self.sync_worker.start()

    def cancel_usb_sync(self):
        if self.sync_worker and self.sync_worker.isRunning():
            self.sync_worker.cancel()
            self.btn_cancel_usb.setEnabled(False)
            self.usb_log.append("正在请求中止同步，将在当前文件安全落盘后停止...")

    def on_usb_progress(self, msg, percent):
        self.usb_progress.setValue(percent)
        self.usb_log.append(msg)

    def on_usb_sync_finished(self, ok, msg):
        self.btn_check_diff.setEnabled(True)
        self.btn_cancel_usb.setVisible(False)
        if ok:
            self.usb_progress.setValue(100)
            self.usb_log.append(f"✓ {msg}")
            QMessageBox.information(self, "同步成功", f"{msg}\n\n拔出 U 盘插入车机 USB 接口即可秒速开播！")
        else:
            self.usb_log.append(f"✗ 同步未完全成功: {msg}")
            QMessageBox.warning(self, "同步提示", msg)
        self.analyze_diff()

    def choose_library_dir(self):
        start_dir = self.library_dir if os.path.isdir(self.library_dir) else os.path.expanduser("~")
        folder = QFileDialog.getExistingDirectory(self, "选择本地歌曲库目录", start_dir)
        if folder:
            ok, err = app_paths.ensure_writable_dir(folder)
            if not ok:
                QMessageBox.warning(
                    self,
                    "目录不可写",
                    f"所选曲库目录无法写入，请更换其他目录或检查权限：\n{folder}\n原因：{err}",
                )
                return
            self.library_dir = folder
            self.lib_btn.setToolTip(self.library_dir)
            if hasattr(self, "sb_lib_path"):
                self.sb_lib_path.setText(self._format_library_path_label(self.library_dir))
                self.sb_lib_path.setToolTip(self.library_dir)
            self.config["library_dir"] = folder
            save_config(self.config)
            self.load_local_library()
            self.analyze_diff()

    def closeEvent(self, event):
        # 保存窗口大小、位置与最大化状态
        self.config["window_maximized"] = self.isMaximized()
        if not self.isMaximized():
            g = self.geometry()
            self.config["window_geometry"] = [g.x(), g.y(), g.width(), g.height()]
        save_config(self.config)

        if not self._force_quit:
            event.ignore()
            self.hide()
            if not self._close_hint_shown:
                self._close_hint_shown = True
                self.tray_icon.showMessage(
                    "车载音乐管家后台播放中",
                    "点击任务栏左下角歌名或托盘图标可重新打开，右键可彻底退出。",
                    QSystemTrayIcon.MessageIcon.Information,
                    2500,
                )
            return

        # 退出前若有尚未到期提交的删歌任务，立即提交到持久化云端队列（避免漏删服务器）
        if self.pending_undo is not None:
            self._commit_pending_delete()

        running_workers = self._collect_running_workers()

        if running_workers and not self._updating_restart:
            names = "、".join(n for n, _ in running_workers)
            ans = QMessageBox.question(
                self,
                "任务仍在运行",
                f"当前正在执行【{names}】，强行退出可能中断当前任务（未完成的云端任务已持久化，下次启动将自动续传）。\n确定要退出软件吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                self._force_quit = False
                event.ignore()
                return

        if running_workers:
            for _, w in running_workers:
                if hasattr(w, "cancel"):
                    w.cancel()

        if hasattr(self, "hotkey_mgr") and self.hotkey_mgr is not None:
            self.hotkey_mgr.unregister_all()
        self.player_bar.release_media()
        self.cloud_worker.stop_worker()
        self.cloud_worker.wait(2500)
        for _, w in running_workers:
            if w is not self.cloud_worker:
                w.wait(2500)

        if hasattr(self, "taskbar_player") and self.taskbar_player is not None:
            self.taskbar_player.shutdown()
        self.tray_icon.hide()
        if getattr(self, "_ipc_server", None) is not None:
            try:
                self._ipc_server.close()
            except Exception:
                pass
            self._ipc_server = None
        event.accept()
        QApplication.instance().quit()


_EXCEPTION_HANDLING = False


def _log_unhandled_exception(exc_type, exc_value, exc_tb, thread_name="MainThread"):
    """将未捕获异常堆栈落盘至 crash.log，避免 --noconsole 打包程序无声闪退"""
    global _EXCEPTION_HANDLING
    if exc_type is KeyboardInterrupt:
        return
    try:
        log_path = app_paths.get_crash_log_path()
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        tb_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(f"\n[{ts}] [{thread_name}] 未捕获异常:\n{tb_text}\n")
    except Exception:
        log_path = ""
        tb_text = str(exc_value)

    if thread_name == "MainThread" and not _EXCEPTION_HANDLING:
        _EXCEPTION_HANDLING = True
        try:
            app = QApplication.instance()
            if app is not None:
                tip = f"程序运行遇到异常：{exc_value}"
                if log_path:
                    tip += f"\n\n详细日志已保存至：\n{log_path}"
                QMessageBox.critical(None, "程序异常提示", tip)
        except Exception:
            pass
        finally:
            _EXCEPTION_HANDLING = False


def _install_exception_hooks():
    def _sys_hook(exc_type, exc_value, exc_tb):
        _log_unhandled_exception(exc_type, exc_value, exc_tb, thread_name="MainThread")

    def _thread_hook(args):
        tname = getattr(args.thread, "name", "WorkerThread") if getattr(args, "thread", None) else "WorkerThread"
        _log_unhandled_exception(args.exc_type, args.exc_value, args.exc_traceback, thread_name=tname)

    sys.excepthook = _sys_hook
    if hasattr(threading, "excepthook"):
        threading.excepthook = _thread_hook


def main():
    _install_exception_hooks()
    # 若由自更新流程拉起，在初始化单实例锁前同步等待旧进程退出，防止被单实例误杀
    wait_pid = app_updater.parse_wait_pid_from_argv(sys.argv[1:])
    if wait_pid:
        app_updater.wait_for_parent_exit(wait_pid, timeout_sec=15.0)

    if sys.platform.startswith("win"):
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("CarMusicManager.Desktop.v2")
        except Exception:
            pass

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    # 单实例检测：若后台托盘已有实例在运行，直接唤醒已有窗口并退出新进程
    probe = QLocalSocket()
    probe.connectToServer(SINGLE_INSTANCE_KEY)
    if probe.waitForConnected(250):
        probe.write(b"SHOW")
        probe.flush()
        probe.waitForBytesWritten(250)
        probe.disconnectFromServer()
        sys.exit(0)

    QLocalServer.removeServer(SINGLE_INSTANCE_KEY)
    ipc_server = QLocalServer()
    ipc_server.listen(SINGLE_INSTANCE_KEY)

    window = MainWindow()
    window._ipc_server = ipc_server
    app.setWindowIcon(window.app_icon)

    def _on_wake_signal():
        conn = ipc_server.nextPendingConnection()
        if conn:
            conn.readyRead.connect(lambda: None)
            conn.disconnectFromServer()
        window.restore_from_tray()

    ipc_server.newConnection.connect(_on_wake_signal)

    if window.config.get("window_maximized"):
        window.showMaximized()
    else:
        window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()

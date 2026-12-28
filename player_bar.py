#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import os
import re
import time
import random
import bisect

from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QVBoxLayout, QLabel, QPushButton,
    QSlider, QCheckBox, QApplication, QListWidget, QListWidgetItem, QAbstractItemView
)
from PyQt6.QtCore import Qt, QUrl, QTimer, QSize, pyqtSignal
from PyQt6.QtGui import QFont, QPixmap, QPainter, QPainterPath, QColor
from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput, QMediaDevices

from ui_theme import make_icon
import music_api

LRC_LINE_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:\.(\d{1,3}))?\]")


def parse_lrc_text(raw_text):
    """解析标准时间戳 LRC 文本为有序的 [(ms, text), ...] 列表"""
    entries = []
    if not raw_text:
        return entries
    for raw_line in str(raw_text).splitlines():
        line = raw_line.strip()
        if not line:
            continue
        matches = list(LRC_LINE_RE.finditer(line))
        if not matches:
            continue
        text = LRC_LINE_RE.sub("", line).strip()
        if not text:
            continue
        for m in matches:
            mins = int(m.group(1))
            secs = int(m.group(2))
            frac = m.group(3) or "0"
            if len(frac) == 1:
                ms = int(frac) * 100
            elif len(frac) == 2:
                ms = int(frac) * 10
            else:
                ms = int(frac[:3])
            total_ms = (mins * 60 + secs) * 1000 + ms
            entries.append((total_ms, text))
    entries.sort(key=lambda x: x[0])
    return entries


def parse_lrc(lrc_path):
    """读取本地 LRC 文件并解析"""
    if not lrc_path or not os.path.exists(lrc_path):
        return []
    try:
        with open(lrc_path, "r", encoding="utf-8", errors="ignore") as f:
            return parse_lrc_text(f.read())
    except Exception:
        return []


def format_ms(ms):
    if ms is None or ms < 0:
        return "00:00"
    secs = int(ms // 1000)
    return f"{secs // 60:02d}:{secs % 60:02d}"


def _round_pixmap(pix, size, radius):
    if pix is None or pix.isNull():
        return None
    scaled = pix.scaled(
        size, size,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation,
    )
    x = (scaled.width() - size) // 2
    y = (scaled.height() - size) // 2
    cropped = scaled.copy(x, y, size, size)

    out = QPixmap(size, size)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(0, 0, size, size, radius, radius)
    painter.setClipPath(path)
    painter.drawPixmap(0, 0, cropped)
    painter.end()
    return out


def make_rounded_pixmap(src_path, size, radius):
    """生成高画质抗锯齿圆角封面图"""
    if not src_path or not os.path.exists(src_path):
        return None
    return _round_pixmap(QPixmap(src_path), size, radius)


def make_rounded_pixmap_from_bytes(img_bytes, size, radius):
    """从图片字节流生成高画质圆角封面图"""
    if not img_bytes:
        return None
    pix = QPixmap()
    if not pix.loadFromData(img_bytes):
        return None
    return _round_pixmap(pix, size, radius)


class ClickableSlider(QSlider):
    """支持直接点击轨道任意位置跳转的进度/音量条"""

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.orientation() == Qt.Orientation.Horizontal:
            ratio = max(0.0, min(1.0, event.position().x() / max(self.width(), 1)))
            val = self.minimum() + int(round(ratio * (self.maximum() - self.minimum())))
            self.setValue(val)
            self.sliderMoved.emit(val)
        super().mousePressEvent(event)


class ClickableLabel(QLabel):
    clicked = pyqtSignal()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class SignalLabel(QLabel):
    """在 setText 时发出 text_changed 信号，便于同步外部歌词展示组件"""

    text_changed = pyqtSignal(str)

    def setText(self, text):
        super().setText(text)
        self.text_changed.emit(str(text or ""))


class LyricDrawerPanel(QFrame):
    """
    右侧可展开的「沉浸听歌 & 多行同步滚动歌词」抽屉面板：
    - 展示 188x188 圆角大专辑封面、歌名/歌手/专辑
    - 展示完整多行时间戳 LRC 歌词，播放时自动高亮并居中滚动
    - 双击任意歌词行可直接跳转播放进度
    """

    seek_requested = pyqtSignal(int)  # ms
    close_requested = pyqtSignal()
    replace_lyric_requested = pyqtSignal()
    lyric_offset_step_requested = pyqtSignal(int)
    lyric_offset_reset_requested = pyqtSignal()
    lyric_offset_save_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("LyricDrawer")
        self.setFixedWidth(310)
        self._lrc_times = []
        self._active_idx = -1

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)

        # 顶栏
        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        hdr_title = QLabel("正在播放")
        hdr_title.setStyleSheet("color: #94a3b8; font-size: 12px; font-weight: 600; letter-spacing: 1px;")
        self.btn_replace_lyric = QPushButton("换歌词")
        self.btn_replace_lyric.setProperty("variant", "ghost")
        self.btn_replace_lyric.setEnabled(False)
        self.btn_replace_lyric.setToolTip("搜索替换当前歌词、导入本地 .lrc 或手动微调")
        self.btn_replace_lyric.setStyleSheet("color: #38bdf8; font-size: 12px; padding: 3px 8px;")
        self.btn_replace_lyric.clicked.connect(self.replace_lyric_requested.emit)
        btn_close = QPushButton("收起")
        btn_close.setProperty("variant", "ghost")
        btn_close.setStyleSheet("font-size: 12px; padding: 3px 8px;")
        btn_close.clicked.connect(self.close_requested.emit)
        hdr.addWidget(hdr_title)
        hdr.addStretch()
        hdr.addWidget(self.btn_replace_lyric)
        hdr.addWidget(btn_close)
        layout.addLayout(hdr)

        # 大封面
        cover_wrap = QHBoxLayout()
        cover_wrap.addStretch()
        self.big_cover = QLabel()
        self.big_cover.setFixedSize(188, 188)
        self.big_cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.big_cover.setStyleSheet(
            "background-color: #181c27; border: 1px solid #262c3d; border-radius: 14px;"
        )
        self.big_cover.setPixmap(make_icon("music", "#475569", 54).pixmap(54, 54))
        cover_wrap.addWidget(self.big_cover)
        cover_wrap.addStretch()
        layout.addLayout(cover_wrap)

        # 歌名与歌手
        self.song_title = QLabel("未在播放")
        self.song_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.song_title.setWordWrap(True)
        self.song_title.setStyleSheet("color: #f8fafc; font-size: 15px; font-weight: 700;")

        self.song_meta = QLabel("双击左侧列表开始听歌")
        self.song_meta.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.song_meta.setWordWrap(True)
        self.song_meta.setStyleSheet("color: #64748b; font-size: 12px;")

        layout.addWidget(self.song_title)
        layout.addWidget(self.song_meta)

        # 分隔细线
        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet("background-color: #1f2536;")
        layout.addWidget(sep)

        # 多行滚动歌词列表
        self.lyric_list = QListWidget()
        self.lyric_list.setObjectName("LyricList")
        self.lyric_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.lyric_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.lyric_list.setWordWrap(True)
        self.lyric_list.setToolTip("双击任意歌词行可跳转播放进度")
        self.lyric_list.itemDoubleClicked.connect(self._on_lyric_double_clicked)
        layout.addWidget(self.lyric_list, 1)

        # 轻量歌词时间轴微调条
        self.offset_bar = QFrame()
        self.offset_bar.setStyleSheet(
            "background-color: #131824; border: 1px solid #1f2738; border-radius: 8px;"
        )
        ob_lay = QHBoxLayout(self.offset_bar)
        ob_lay.setContentsMargins(8, 5, 8, 5)
        ob_lay.setSpacing(4)

        ob_lbl = QLabel("同步")
        ob_lbl.setStyleSheet("color: #64748b; font-size: 11px; border: none;")

        btn_css = (
            "QPushButton { background-color: #1b2232; color: #cbd5e1; border: 1px solid #283248; "
            "border-radius: 5px; font-size: 11px; padding: 2px 6px; }"
            "QPushButton:hover { border-color: #38bdf8; color: #f8fafc; }"
            "QPushButton:disabled { color: #475569; border-color: #1d2434; background-color: #141925; }"
        )
        self.btn_offset_minus = QPushButton("-0.5s")
        self.btn_offset_minus.setToolTip("歌词提前 0.5 秒")
        self.btn_offset_minus.setStyleSheet(btn_css)
        self.btn_offset_minus.clicked.connect(lambda: self.lyric_offset_step_requested.emit(-500))

        self.btn_offset_reset = QPushButton("0.0s")
        self.btn_offset_reset.setToolTip("点击重置偏移")
        self.btn_offset_reset.setStyleSheet(btn_css)
        self.btn_offset_reset.clicked.connect(self.lyric_offset_reset_requested.emit)

        self.btn_offset_plus = QPushButton("+0.5s")
        self.btn_offset_plus.setToolTip("歌词延后 0.5 秒")
        self.btn_offset_plus.setStyleSheet(btn_css)
        self.btn_offset_plus.clicked.connect(lambda: self.lyric_offset_step_requested.emit(500))

        self.btn_offset_save = QPushButton("保存")
        self.btn_offset_save.setToolTip("保存微调后的歌词时间轴")
        self.btn_offset_save.setStyleSheet(btn_css)
        self.btn_offset_save.clicked.connect(self.lyric_offset_save_requested.emit)

        ob_lay.addWidget(ob_lbl)
        ob_lay.addWidget(self.btn_offset_minus)
        ob_lay.addWidget(self.btn_offset_reset)
        ob_lay.addWidget(self.btn_offset_plus)
        ob_lay.addStretch()
        ob_lay.addWidget(self.btn_offset_save)
        layout.addWidget(self.offset_bar)
        self.set_offset_display(0, has_lyrics=False)

    def set_offset_display(self, offset_ms, has_lyrics=True):
        sec = float(offset_ms or 0) / 1000.0
        txt = f"+{sec:.1f}s" if sec > 0 else (f"{sec:.1f}s" if sec < 0 else "0.0s")
        self.btn_offset_reset.setText(txt)
        self.btn_offset_minus.setEnabled(bool(has_lyrics))
        self.btn_offset_plus.setEnabled(bool(has_lyrics))
        dirty = bool(has_lyrics and int(offset_ms or 0) != 0)
        self.btn_offset_reset.setEnabled(dirty)
        self.btn_offset_save.setEnabled(dirty)
        if dirty:
            self.btn_offset_save.setStyleSheet(
                "QPushButton { background-color: #0284c7; color: #ffffff; border: 1px solid #38bdf8; "
                "border-radius: 5px; font-size: 11px; font-weight: 600; padding: 2px 7px; }"
                "QPushButton:hover { background-color: #0ea5e9; }"
            )
        else:
            self.btn_offset_save.setStyleSheet(
                "QPushButton { background-color: #141925; color: #475569; border: 1px solid #1d2434; "
                "border-radius: 5px; font-size: 11px; padding: 2px 7px; }"
            )

    def update_song(self, song, cover_path, lrc_entries):
        title = song.get("title", "未知歌曲")
        artist = song.get("artist", "未知歌手")
        album = song.get("album", "")
        self.btn_replace_lyric.setEnabled(bool(song and title and title != "未在播放"))
        self.song_title.setText(title)
        self.song_meta.setText(f"{artist} · {album}" if album else artist)

        rounded = make_rounded_pixmap(cover_path, 186, 13)
        if rounded:
            self.big_cover.setPixmap(rounded)
        else:
            self.big_cover.setPixmap(make_icon("music", "#475569", 54).pixmap(54, 54))

        self.lyric_list.clear()
        self._lrc_times = [e[0] for e in lrc_entries]
        self._active_idx = -1

        if not lrc_entries:
            empty_item = QListWidgetItem("暂无同步时间戳歌词")
            empty_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            empty_item.setForeground(QColor("#64748b"))
            self.lyric_list.addItem(empty_item)
            return

        base_font = QFont("Microsoft YaHei UI", 10)
        for ms, text in lrc_entries:
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, ms)
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            item.setForeground(QColor("#64748b"))
            item.setFont(base_font)
            self.lyric_list.addItem(item)

    def highlight_line(self, idx):
        if idx == self._active_idx:
            return
        normal_font = QFont("Microsoft YaHei UI", 10)
        active_font = QFont("Microsoft YaHei UI", 11, QFont.Weight.Bold)

        if 0 <= self._active_idx < self.lyric_list.count():
            old_item = self.lyric_list.item(self._active_idx)
            if old_item:
                old_item.setForeground(QColor("#64748b"))
                old_item.setFont(normal_font)

        self._active_idx = idx
        if 0 <= idx < self.lyric_list.count():
            cur_item = self.lyric_list.item(idx)
            if cur_item:
                cur_item.setForeground(QColor("#38bdf8"))
                cur_item.setFont(active_font)
                self.lyric_list.scrollToItem(cur_item, QAbstractItemView.ScrollHint.PositionAtCenter)

    def _on_lyric_double_clicked(self, item):
        ms = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(ms, int) and ms >= 0:
            self.seek_requested.emit(ms)


class MusicPlayerBar(QFrame):
    """
    常驻底部高级音乐播放栏：
    - 全套抗锯齿矢量图标，零系统蓝底方块 Emoji
    - 支持封面点击定位当前歌曲、进度拖拽、音量调节、实时单行歌词、一键展开右侧多行歌词抽屉
    - 支持一键「删这首并切下一首」，安全释放 Windows 文件锁后无缝切歌
    """

    song_changed = pyqtSignal(dict)
    playback_state_changed = pyqtSignal(bool)
    delete_current_requested = pyqtSignal(dict)
    settings_changed = pyqtSignal()
    lyrics_loaded = pyqtSignal(dict, str, list)  # song, cover_path, lrc_entries
    lyric_index_changed = pyqtSignal(int)
    lyric_drawer_toggled = pyqtSignal()
    locate_current_requested = pyqtSignal()
    online_next_requested = pyqtSignal(str)
    online_prev_requested = pyqtSignal(str)
    online_stall_detected = pyqtSignal(dict, int)  # song_item, pos_ms
    favorite_toggled = pyqtSignal()
    display_info_changed = pyqtSignal(str, str, str)  # title, artist, cover_path
    lyric_text_changed = pyqtSignal(str)
    favorite_state_changed = pyqtSignal(bool, bool, str)  # is_favorite, enabled, tooltip
    play_mode_changed = pyqtSignal(str)  # shuffle | list | single

    MODE_META = {
        "shuffle": ("shuffle", "随机播放（点击切换）"),
        "list": ("repeat", "列表循环（点击切换）"),
        "single": ("repeat_one", "单曲循环（点击切换）"),
    }
    MODE_ORDER = ["shuffle", "list", "single"]

    def __init__(self, library_dir, initial_volume=70, initial_mode="shuffle", fast_delete=False, parent=None):
        super().__init__(parent)
        self.library_dir = library_dir
        self.playlist = []
        self.current_song = None
        self.online_song = None
        self.is_preview_mode = False
        self.online_list_active = False
        self.history = []
        self.up_next_queue = []
        self.lrc_times = []
        self.lrc_texts = []
        self._last_lrc_idx = -1
        self._is_seeking = False
        self._is_muted = False
        self._is_favorite = False
        self._last_volume = max(0, min(100, int(initial_volume)))
        self.play_mode = initial_mode if initial_mode in self.MODE_META else "shuffle"
        self._current_display_title = "双击曲库歌曲开始听歌"
        self._current_display_artist = "曲库已就绪"
        self._current_cover_path = ""
        self._current_lrc_raw = ""
        self._lyric_offset_ms = 0
        self._current_meta_song = None

        # QtMultimedia 播放内核（显式绑定系统默认输出设备，监听热插拔）
        self.media_devices = QMediaDevices(self)
        self.player = QMediaPlayer(self)
        self.audio_output = QAudioOutput(QMediaDevices.defaultAudioOutput(), self)
        self.player.setAudioOutput(self.audio_output)
        self.audio_output.setMuted(False)
        self.audio_output.setVolume(self._last_volume / 100.0)
        self.media_devices.audioOutputsChanged.connect(self._on_audio_outputs_changed)

        self.player.positionChanged.connect(self._on_position_changed)
        self.player.durationChanged.connect(self._on_duration_changed)
        self.player.playbackStateChanged.connect(self._on_playback_state_changed)
        self.player.mediaStatusChanged.connect(self._on_media_status_changed)
        self.player.errorOccurred.connect(self._on_media_error)

        # 在线流播卡顿/断流看门狗
        self._last_pos_ms = -1
        self._last_pos_ts = 0.0
        self._stall_retry_count = 0
        self._stall_recovery_pos_ms = 0
        self._stall_recovering = False
        self._pending_resume_ms = 0
        self._is_local_preview_file = False
        self._stall_timer = QTimer(self)
        self._stall_timer.setInterval(2000)
        self._stall_timer.timeout.connect(self._check_online_stall)

        self._init_ui(fast_delete)
        if not self.player.isAvailable():
            self.lyric_label.setText("音频解码引擎初始化失败，请检查系统音频服务")

    def _on_audio_outputs_changed(self):
        try:
            default_dev = QMediaDevices.defaultAudioOutput()
            if not default_dev.isNull():
                self.audio_output.setDevice(default_dev)
                self.audio_output.setVolume(self._last_volume / 100.0)
                self.audio_output.setMuted(self._is_muted)
        except Exception:
            pass

    def _init_ui(self, fast_delete):
        self.setObjectName("PlayerDock")
        self.setFixedHeight(88)

        root = QHBoxLayout(self)
        root.setContentsMargins(18, 10, 18, 10)
        root.setSpacing(18)

        # ---- 左侧：圆角封面 + 歌名/歌手 + 单行同步歌词 ----
        left_box = QHBoxLayout()
        left_box.setSpacing(12)

        self.cover_label = ClickableLabel()
        self.cover_label.setFixedSize(58, 58)
        self.cover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cover_label.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cover_label.setToolTip("点击在曲库中定位当前歌曲")
        self.cover_label.setStyleSheet(
            "background-color: #1a1f2c; border: 1px solid #283044; border-radius: 10px;"
        )
        self.cover_label.setPixmap(make_icon("music", "#475569", 24).pixmap(24, 24))
        self.cover_label.clicked.connect(self.locate_current_requested.emit)

        info_col = QVBoxLayout()
        info_col.setSpacing(2)
        info_col.setContentsMargins(0, 2, 0, 2)

        self.title_label = ClickableLabel("双击曲库歌曲开始听歌")
        self.title_label.setCursor(Qt.CursorShape.PointingHandCursor)
        self.title_label.setStyleSheet("color: #f8fafc; font-size: 13px; font-weight: 700; background: transparent;")
        self.title_label.setMaximumWidth(225)
        self.title_label.clicked.connect(self.locate_current_requested.emit)

        self.artist_label = QLabel("曲库已就绪")
        self.artist_label.setStyleSheet("color: #64748b; font-size: 12px; background: transparent;")
        self.artist_label.setMaximumWidth(225)

        self.lyric_label = SignalLabel("实时同步歌词将在此显示")
        self.lyric_label.setStyleSheet("color: #38bdf8; font-size: 11px; background: transparent;")
        self.lyric_label.setMaximumWidth(225)
        self.lyric_label.text_changed.connect(self.lyric_text_changed.emit)

        info_col.addWidget(self.title_label)
        info_col.addWidget(self.artist_label)
        info_col.addWidget(self.lyric_label)

        self.btn_favorite = QPushButton()
        self.btn_favorite.setProperty("variant", "ghost")
        self.btn_favorite.setFixedSize(32, 32)
        self.btn_favorite.setIcon(make_icon("heart", "#475569", 18))
        self.btn_favorite.setIconSize(QSize(18, 18))
        self.btn_favorite.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_favorite.setToolTip("收藏到我喜欢 (Ctrl+L)")
        self.btn_favorite.setEnabled(False)
        self.btn_favorite.clicked.connect(self.favorite_toggled.emit)

        left_box.addWidget(self.cover_label)
        left_box.addLayout(info_col)
        left_box.addWidget(self.btn_favorite)
        root.addLayout(left_box, 3)

        # ---- 中间：矢量播放控制 + 极简进度条 ----
        center_col = QVBoxLayout()
        center_col.setSpacing(6)

        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(10)
        ctrl_row.addStretch()

        self.btn_mode = QPushButton()
        self.btn_mode.setProperty("variant", "ghost")
        self.btn_mode.setFixedSize(32, 32)
        self.btn_mode.setIconSize(QSize(17, 17))
        self.btn_mode.clicked.connect(self.cycle_play_mode)
        self._refresh_mode_btn()

        self.btn_prev = QPushButton()
        self.btn_prev.setProperty("variant", "ghost")
        self.btn_prev.setFixedSize(34, 34)
        self.btn_prev.setIcon(make_icon("prev", "#cbd5e1", 17))
        self.btn_prev.setIconSize(QSize(17, 17))
        self.btn_prev.setToolTip("上一首 (Ctrl+Left)")
        self.btn_prev.clicked.connect(self.play_previous)

        self.btn_play_pause = QPushButton()
        self.btn_play_pause.setFixedSize(40, 40)
        self.btn_play_pause.setIcon(make_icon("play", "#ffffff", 18))
        self.btn_play_pause.setIconSize(QSize(18, 18))
        self.btn_play_pause.setStyleSheet(
            "QPushButton { background-color: #0284c7; border: none; border-radius: 20px; padding: 0; }"
            "QPushButton:hover { background-color: #0ea5e9; }"
            "QPushButton:pressed { background-color: #0369a1; }"
        )
        self.btn_play_pause.setToolTip("播放 / 暂停")
        self.btn_play_pause.clicked.connect(self.toggle_play_pause)

        self.btn_next = QPushButton()
        self.btn_next.setProperty("variant", "ghost")
        self.btn_next.setFixedSize(34, 34)
        self.btn_next.setIcon(make_icon("next", "#cbd5e1", 17))
        self.btn_next.setIconSize(QSize(17, 17))
        self.btn_next.setToolTip("下一首 (Ctrl+Right)")
        self.btn_next.clicked.connect(self.play_next)

        self.btn_lyrics = QPushButton()
        self.btn_lyrics.setProperty("variant", "ghost")
        self.btn_lyrics.setFixedSize(32, 32)
        self.btn_lyrics.setIcon(make_icon("lyrics", "#94a3b8", 17))
        self.btn_lyrics.setIconSize(QSize(17, 17))
        self.btn_lyrics.setToolTip("展开 / 收起沉浸歌词侧栏")
        self.btn_lyrics.clicked.connect(self.lyric_drawer_toggled.emit)

        ctrl_row.addWidget(self.btn_mode)
        ctrl_row.addWidget(self.btn_prev)
        ctrl_row.addWidget(self.btn_play_pause)
        ctrl_row.addWidget(self.btn_next)
        ctrl_row.addWidget(self.btn_lyrics)
        ctrl_row.addStretch()
        center_col.addLayout(ctrl_row)

        seek_row = QHBoxLayout()
        seek_row.setSpacing(8)
        self.cur_time_label = QLabel("00:00")
        self.cur_time_label.setStyleSheet("color: #64748b; font-size: 11px; font-family: Consolas; background: transparent;")
        self.cur_time_label.setFixedWidth(36)

        self.seek_slider = ClickableSlider(Qt.Orientation.Horizontal)
        self.seek_slider.setRange(0, 0)
        self.seek_slider.sliderPressed.connect(self._on_seek_pressed)
        self.seek_slider.sliderReleased.connect(self._on_seek_released)
        self.seek_slider.sliderMoved.connect(self._on_seek_moved)

        self.total_time_label = QLabel("00:00")
        self.total_time_label.setStyleSheet("color: #64748b; font-size: 11px; font-family: Consolas; background: transparent;")
        self.total_time_label.setFixedWidth(36)

        seek_row.addWidget(self.cur_time_label)
        seek_row.addWidget(self.seek_slider, 1)
        seek_row.addWidget(self.total_time_label)
        center_col.addLayout(seek_row)

        root.addLayout(center_col, 4)

        # ---- 右侧：听歌顺手删歌 + 极速开关 + 音量 ----
        right_col = QVBoxLayout()
        right_col.setSpacing(6)

        del_row = QHBoxLayout()
        del_row.setSpacing(10)
        del_row.addStretch()

        self.btn_delete_current = QPushButton(" 删这首并切下一首")
        self.btn_delete_current.setProperty("variant", "danger_solid")
        self.btn_delete_current.setIcon(make_icon("trash", "#ffffff", 15))
        self.btn_delete_current.setIconSize(QSize(15, 15))
        self.btn_delete_current.setStyleSheet("padding: 6px 12px; font-size: 12px;")
        self.btn_delete_current.setToolTip("快捷键 Ctrl+Del：删除本地与服务器当前歌曲，并自动切下一首")
        self.btn_delete_current.setEnabled(False)
        self.btn_delete_current.clicked.connect(self._on_delete_clicked)

        self.chk_fast_delete = QCheckBox("极速免确认")
        self.chk_fast_delete.setStyleSheet("color: #fca5a5; font-size: 12px;")
        self.chk_fast_delete.setToolTip("勾选后点击「删这首并切下一首」不再弹窗确认，适合上班快速筛歌")
        self.chk_fast_delete.setChecked(bool(fast_delete))
        self.chk_fast_delete.stateChanged.connect(lambda: self.settings_changed.emit())

        del_row.addWidget(self.btn_delete_current)
        del_row.addWidget(self.chk_fast_delete)
        right_col.addLayout(del_row)

        vol_row = QHBoxLayout()
        vol_row.setSpacing(6)
        vol_row.addStretch()

        self.btn_mute = QPushButton()
        self.btn_mute.setProperty("variant", "ghost")
        self.btn_mute.setFixedSize(26, 24)
        self.btn_mute.setIcon(make_icon("volume" if self._last_volume > 0 else "volume_mute", "#94a3b8", 15))
        self.btn_mute.setIconSize(QSize(15, 15))
        self.btn_mute.clicked.connect(self.toggle_mute)

        self.vol_slider = ClickableSlider(Qt.Orientation.Horizontal)
        self.vol_slider.setRange(0, 100)
        self.vol_slider.setValue(self._last_volume)
        self.vol_slider.setFixedWidth(118)
        self.vol_slider.valueChanged.connect(self._on_volume_changed)

        self.vol_label = QLabel(f"{self._last_volume}%")
        self.vol_label.setStyleSheet("color: #64748b; font-size: 11px; font-family: Consolas; background: transparent;")
        self.vol_label.setFixedWidth(34)

        vol_row.addWidget(self.btn_mute)
        vol_row.addWidget(self.vol_slider)
        vol_row.addWidget(self.vol_label)
        right_col.addLayout(vol_row)

        root.addLayout(right_col, 3)

    # ----------------- 公共控制方法 ----------------- #

    def set_lyrics_active(self, active):
        self.btn_lyrics.setProperty("active", active)
        self.btn_lyrics.setIcon(make_icon("lyrics", "#38bdf8" if active else "#94a3b8", 17))
        self.btn_lyrics.style().unpolish(self.btn_lyrics)
        self.btn_lyrics.style().polish(self.btn_lyrics)

    def set_library_dir(self, library_dir):
        self.library_dir = library_dir

    def set_favorite_state(self, is_favorite, enabled=True, tooltip=None):
        self._is_favorite = bool(is_favorite)
        self.btn_favorite.setEnabled(bool(enabled))
        if not enabled:
            self.btn_favorite.setIcon(make_icon("heart", "#475569", 18))
            self.btn_favorite.setToolTip(tooltip or "收藏到我喜欢 (Ctrl+L)")
            self.favorite_state_changed.emit(self._is_favorite, False, self.btn_favorite.toolTip())
            return
        if self._is_favorite:
            self.btn_favorite.setIcon(make_icon("heart_filled", "#f43f5e", 18))
            self.btn_favorite.setToolTip(tooltip or "取消收藏 (Ctrl+L)")
        else:
            self.btn_favorite.setIcon(make_icon("heart", "#94a3b8", 18))
            self.btn_favorite.setToolTip(tooltip or "收藏到我喜欢 (Ctrl+L)")
        self.favorite_state_changed.emit(self._is_favorite, True, self.btn_favorite.toolTip())

    def get_display_snapshot(self):
        return {
            "title": self._current_display_title,
            "artist": self._current_display_artist,
            "cover_path": self._current_cover_path,
            "lyric": self.lyric_label.text(),
            "is_playing": self.is_playing(),
            "is_favorite": self._is_favorite,
            "fav_enabled": self.btn_favorite.isEnabled(),
            "fav_tooltip": self.btn_favorite.toolTip(),
            "play_mode": self.play_mode,
        }

    def set_playlist(self, songs, keep_current=False):
        self.playlist = list(songs or [])
        if not keep_current and self.current_song:
            cur_id = self.current_song.get("id")
            if not any(s.get("id") == cur_id for s in self.playlist):
                self.current_song = None
                self.btn_delete_current.setEnabled(False)

    def is_fast_delete_enabled(self):
        return self.chk_fast_delete.isChecked()

    def get_volume(self):
        return self._last_volume

    def is_playing(self):
        return self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState

    def seek_to(self, ms):
        if self.current_song or self.is_preview_mode:
            self.player.setPosition(max(0, int(ms)))
            if not self.is_playing():
                self.player.play()

    def enqueue_play_next(self, song):
        """插队到下一首播放"""
        if not song:
            return
        sid = song.get("id")
        self.up_next_queue = [s for s in self.up_next_queue if s.get("id") != sid]
        self.up_next_queue.insert(0, song)

    def _set_player_source_url(self, stream_url):
        is_local = not str(stream_url).startswith(("http://", "https://", "file://")) and os.path.exists(stream_url)
        self._is_local_preview_file = bool(is_local)
        self.player.setSource(QUrl.fromLocalFile(stream_url) if is_local else QUrl(stream_url))

    def show_online_loading(self, song_item, from_daily=True):
        """异步缓存高清在线音频期间的加载态切换（立刻停播旧歌并提示缓冲）"""
        if not song_item:
            return
        self._stall_timer.stop()
        self.player.stop()
        self.is_preview_mode = True
        self.online_list_active = bool(from_daily)
        self.online_song = dict(song_item)
        self.current_song = None
        self.btn_delete_current.setEnabled(False)

        self._last_pos_ms = -1
        self._last_pos_ts = time.monotonic()
        self._stall_retry_count = 0
        self._stall_recovery_pos_ms = 0
        self._stall_recovering = False
        self._pending_resume_ms = 0
        self._is_local_preview_file = False

        title = song_item.get("title", "未知歌曲")
        artist = song_item.get("artist", "未知歌手")
        album = song_item.get("album", "")
        prefix = "每日推荐" if from_daily else "在线试听"
        disp_title = title if from_daily else f"[试听] {title}"
        self.title_label.setText(disp_title)
        self.title_label.setToolTip(f"{prefix}: {artist} - {title}")
        self.artist_label.setText(f"{artist} · {prefix} · 缓冲中...")
        self.cover_label.setPixmap(make_icon("spark" if from_daily else "music", "#38bdf8", 24).pixmap(24, 24))
        self._current_display_title = disp_title
        self._current_display_artist = artist
        self._current_cover_path = ""
        self.display_info_changed.emit(disp_title, artist, "")

        self.lrc_times = []
        self.lrc_texts = []
        self._last_lrc_idx = -1
        self._current_lrc_raw = ""
        self._lyric_offset_ms = 0
        meta_song = {"title": title, "artist": f"{artist} · {prefix}", "album": album}
        self._current_meta_song = meta_song
        self.cur_time_label.setText("00:00")
        self.total_time_label.setText("00:00")
        self.seek_slider.setRange(0, 0)
        self.lyric_label.setText(f"正在缓存高清音频《{title}》...")
        self.lyrics_loaded.emit(meta_song, "", [])

    def reset_stall_recovery_state(self, message=""):
        """在重连失败或取消时复位卡顿恢复锁，避免后续无法触发重连"""
        self._stall_recovering = False
        if message:
            self.lyric_label.setText(message)

    def play_online_preview(self, song_item, stream_url, source_label="", from_daily=False):
        """在线流式试听或每日推荐连播（不入库、禁用本地删除按钮防误操作）"""
        if not song_item or not stream_url:
            return False
        self.is_preview_mode = True
        self.online_list_active = bool(from_daily)
        self.online_song = dict(song_item)
        self.current_song = None
        self.btn_delete_current.setEnabled(False)

        self._last_pos_ms = -1
        self._last_pos_ts = time.monotonic()
        self._stall_retry_count = 0
        self._stall_recovery_pos_ms = 0
        self._stall_recovering = False
        self._pending_resume_ms = 0

        title = song_item.get("title", "未知歌曲")
        artist = song_item.get("artist", "未知歌手")
        album = song_item.get("album", "")
        prefix = "每日推荐" if from_daily else "在线试听"
        disp_title = title if from_daily else f"[试听] {title}"
        self.title_label.setText(disp_title)
        self.title_label.setToolTip(f"{prefix}: {artist} - {title}")
        tag = f"{prefix} · {source_label}" if source_label else prefix
        self.artist_label.setText(f"{artist} · {tag}")
        self.cover_label.setPixmap(make_icon("spark" if from_daily else "music", "#38bdf8", 24).pixmap(24, 24))
        self._current_display_title = disp_title
        self._current_display_artist = artist
        self._current_cover_path = ""
        self.display_info_changed.emit(disp_title, artist, "")
        self.lrc_times = []
        self.lrc_texts = []
        self._last_lrc_idx = -1
        self._current_lrc_raw = ""
        self._lyric_offset_ms = 0
        meta_song = {"title": title, "artist": f"{artist} · {prefix}", "album": album}
        self._current_meta_song = meta_song
        self.lyric_label.setText(f"正在加载《{title}》封面与歌词...")
        self.lyrics_loaded.emit(meta_song, "", [])

        self._set_player_source_url(stream_url)
        self.player.play()
        self._stall_timer.start()
        return True

    def resume_online_stream(self, song_item, stream_url, source_label="", resume_ms=0):
        """使用刷新后的新鲜直链从断点续播在线歌曲（不重置封面与歌词）"""
        if not self.is_preview_mode or not self.online_song or not stream_url:
            return False
        if str(self.online_song.get("id")) != str(song_item.get("id")):
            return False

        self.online_song = dict(song_item)
        artist = song_item.get("artist", "未知歌手")
        prefix = "每日推荐" if self.online_list_active else "在线试听"
        tag = f"{prefix} · {source_label}" if source_label else prefix
        self.artist_label.setText(f"{artist} · {tag}")

        self._stall_recovering = False
        self._stall_recovery_pos_ms = max(0, int(resume_ms))
        self._last_pos_ms = max(0, int(resume_ms))
        self._last_pos_ts = time.monotonic()
        self._pending_resume_ms = max(0, int(resume_ms))

        self._set_player_source_url(stream_url)
        self.player.play()
        self._stall_timer.start()
        return True

    def apply_online_metadata(self, song_id, cover_path="", lrc_text=""):
        """异步拉取到在线封面与 LRC 歌词后热更新底栏与右侧沉浸抽屉"""
        if not self.is_preview_mode or not self.online_song or str(self.online_song.get("id")) != str(song_id):
            return

        valid_cover = ""
        if cover_path and os.path.exists(cover_path):
            rounded = make_rounded_pixmap(cover_path, 56, 9)
            if rounded:
                self.cover_label.setPixmap(rounded)
                valid_cover = cover_path

        self._current_lrc_raw = str(lrc_text or "")
        self._lyric_offset_ms = 0
        entries = parse_lrc_text(lrc_text)
        self.lrc_times = [e[0] for e in entries]
        self.lrc_texts = [e[1] for e in entries]
        self._last_lrc_idx = -1

        title = self.online_song.get("title", "")
        artist = self.online_song.get("artist", "")
        album = self.online_song.get("album", "")
        prefix = "每日推荐" if self.online_list_active else "在线试听"
        disp_title = title if self.online_list_active else f"[试听] {title}"
        meta_song = {"title": title, "artist": f"{artist} · {prefix}", "album": album}
        self._current_meta_song = meta_song
        self._current_display_title = disp_title
        self._current_display_artist = artist
        self._current_cover_path = valid_cover
        self.display_info_changed.emit(disp_title, artist, valid_cover)
        if entries:
            pos_ms = self.player.position()
            idx = bisect.bisect_right(self.lrc_times, pos_ms) - 1
            if 0 <= idx < len(self.lrc_texts):
                self._last_lrc_idx = idx
                self.lyric_label.setText(self.lrc_texts[idx])
            else:
                self.lyric_label.setText(f"{title} - {artist}")
        else:
            self.lyric_label.setText("暂无同步歌词")

        self.lyrics_loaded.emit(
            meta_song,
            cover_path or "",
            entries,
        )
        if entries and self._last_lrc_idx >= 0:
            self.lyric_index_changed.emit(self._last_lrc_idx)

    def play_song(self, song, record_history=True, auto_play=True):
        if not song:
            return False
        mp3_path = os.path.join(self.library_dir, song.get("file", ""))
        if not os.path.exists(mp3_path):
            self.lyric_label.setText(f"未找到音频文件: {song.get('file', '')}")
            return False

        if record_history and self.current_song and self.current_song.get("id") != song.get("id"):
            self.history.append(self.current_song.get("id"))
            if len(self.history) > 100:
                self.history = self.history[-100:]

        self.is_preview_mode = False
        self.online_list_active = False
        self.online_song = None
        self._stall_timer.stop()
        self._stall_recovering = False
        self._pending_resume_ms = 0
        self.current_song = song
        self.btn_delete_current.setEnabled(True)

        title = song.get("title", "未知歌曲")
        artist = song.get("artist", "未知歌手")
        album = song.get("album", "")
        self.title_label.setText(title)
        self.title_label.setToolTip(f"{artist} - {title}")
        self.artist_label.setText(f"{artist} · {album}" if album else artist)

        sid = song.get("id")
        cov_rel = song.get("cover") or f"covers/{sid}.jpg"
        cov_path = os.path.join(self.library_dir, cov_rel.replace("/", os.sep))
        rounded = make_rounded_pixmap(cov_path, 56, 9)
        valid_cover = cov_path if rounded else ""
        if rounded:
            self.cover_label.setPixmap(rounded)
        else:
            self.cover_label.setPixmap(make_icon("music", "#475569", 24).pixmap(24, 24))
        self._current_display_title = title
        self._current_display_artist = artist
        self._current_cover_path = valid_cover
        self.display_info_changed.emit(title, artist, valid_cover)

        lrc_rel = song.get("lyric") or f"lyrics/{sid}.lrc"
        lrc_path = os.path.join(self.library_dir, lrc_rel.replace("/", os.sep))
        raw_lrc = ""
        if lrc_path and os.path.exists(lrc_path):
            try:
                with open(lrc_path, "r", encoding="utf-8", errors="ignore") as fl:
                    raw_lrc = fl.read()
            except Exception:
                raw_lrc = ""
        self._current_lrc_raw = raw_lrc
        self._lyric_offset_ms = 0
        self._current_meta_song = song
        entries = parse_lrc_text(raw_lrc)
        self.lrc_times = [e[0] for e in entries]
        self.lrc_texts = [e[1] for e in entries]
        self._last_lrc_idx = -1
        self.lyric_label.setText(f"{title} - {artist}" if entries else "暂无同步歌词")
        self.lyrics_loaded.emit(song, cov_path, entries)

        self.player.setSource(QUrl.fromLocalFile(mp3_path))
        if auto_play:
            self.player.play()
        else:
            self.cur_time_label.setText("00:00")
            self.seek_slider.setValue(0)
        self.song_changed.emit(song)
        return True

    def toggle_play_pause(self):
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        elif self.current_song or self.is_preview_mode:
            self.player.play()
        elif self.playlist:
            first = random.choice(self.playlist) if self.play_mode == "shuffle" else self.playlist[0]
            self.play_song(first, record_history=False)

    def _pick_next_song(self, exclude_id=None, ignore_single_loop=False):
        candidates = [s for s in self.playlist if s.get("id") != exclude_id]
        if not candidates:
            return None

        # 优先消费右键「下一首播放」插队队列
        valid_ids = {s.get("id") for s in candidates}
        while self.up_next_queue:
            queued = self.up_next_queue.pop(0)
            if queued.get("id") in valid_ids:
                return queued

        if self.play_mode == "single" and not ignore_single_loop and self.current_song and self.current_song.get("id") != exclude_id:
            return self.current_song

        if self.play_mode == "shuffle":
            cur_id = self.current_song.get("id") if self.current_song else None
            pool = [s for s in candidates if s.get("id") != cur_id] or candidates
            return random.choice(pool)

        if self.current_song:
            cur_id = self.current_song.get("id")
            for idx, s in enumerate(self.playlist):
                if s.get("id") == cur_id:
                    for offset in range(1, len(self.playlist) + 1):
                        cand = self.playlist[(idx + offset) % len(self.playlist)]
                        if cand.get("id") != exclude_id:
                            return cand
        return candidates[0]

    def play_next(self):
        if self.is_preview_mode and self.online_list_active:
            self.online_next_requested.emit("manual")
            return
        nxt = self._pick_next_song(ignore_single_loop=True)
        if nxt:
            self.play_song(nxt, record_history=True)

    def play_previous(self):
        if self.is_preview_mode and self.online_list_active:
            self.online_prev_requested.emit("manual")
            return
        if not self.playlist:
            return
        if self.play_mode == "shuffle" and self.history:
            id_map = {s.get("id"): s for s in self.playlist}
            while self.history:
                prev_id = self.history.pop()
                if prev_id in id_map:
                    self.play_song(id_map[prev_id], record_history=False)
                    return

        if self.current_song:
            cur_id = self.current_song.get("id")
            for idx, s in enumerate(self.playlist):
                if s.get("id") == cur_id:
                    prev_song = self.playlist[(idx - 1) % len(self.playlist)]
                    self.play_song(prev_song, record_history=False)
                    return
        self.play_song(self.playlist[0], record_history=False)

    def release_media(self):
        """强制停止并卸载当前音频，确保 Windows 立即释放 MP3 文件句柄"""
        self._stall_timer.stop()
        self._stall_recovering = False
        self._pending_resume_ms = 0
        self.player.stop()
        self.player.setSource(QUrl())
        QApplication.processEvents()

    def get_current_lrc_raw(self, with_offset=True):
        """返回当前歌词原始文本；若 with_offset=True 则叠加当前临时时间偏移"""
        raw = self._current_lrc_raw or ""
        if with_offset and self._lyric_offset_ms != 0 and raw:
            return music_api.shift_lrc_timestamps(raw, self._lyric_offset_ms)
        return raw

    def get_current_lyric_offset_ms(self):
        return int(self._lyric_offset_ms or 0)

    def get_current_duration_sec(self):
        """优先获取真实已加载音频时长（秒），否则回退歌曲元数据时长"""
        dur_ms = int(self.player.duration() or 0)
        if dur_ms > 0:
            return int(round(dur_ms / 1000.0))
        if self.current_song:
            return int(self.current_song.get("duration") or 0)
        if self.online_song:
            return int(self.online_song.get("duration") or 0)
        return 0

    def apply_live_lyrics(self, lrc_text, reset_offset=True):
        """不中断当前播放，立即热更新底栏单行歌词与右侧多行歌词抽屉"""
        text = str(lrc_text or "")
        if reset_offset:
            self._current_lrc_raw = text
            self._lyric_offset_ms = 0

        entries = parse_lrc_text(text)
        self.lrc_times = [e[0] for e in entries]
        self.lrc_texts = [e[1] for e in entries]
        self._last_lrc_idx = -1

        meta_song = self._current_meta_song
        if not meta_song:
            if self.current_song:
                meta_song = self.current_song
            elif self.online_song:
                prefix = "每日推荐" if self.online_list_active else "在线试听"
                meta_song = {
                    "title": self.online_song.get("title", "未知歌曲"),
                    "artist": f"{self.online_song.get('artist', '未知歌手')} · {prefix}",
                    "album": self.online_song.get("album", ""),
                }
            else:
                meta_song = {"title": "未在播放", "artist": "", "album": ""}

        if entries:
            pos_ms = max(0, int(self.player.position() or 0))
            idx = bisect.bisect_right(self.lrc_times, pos_ms) - 1
            if 0 <= idx < len(self.lrc_texts):
                self._last_lrc_idx = idx
                self.lyric_label.setText(self.lrc_texts[idx])
            else:
                self.lyric_label.setText(f"{meta_song.get('title', '')} - {self._current_display_artist}")
        else:
            self.lyric_label.setText("暂无同步歌词")

        self.lyrics_loaded.emit(meta_song, self._current_cover_path or "", entries)
        if entries and self._last_lrc_idx >= 0:
            self.lyric_index_changed.emit(self._last_lrc_idx)
        return len(entries)

    def nudge_lyric_offset(self, delta_ms):
        """基于原始歌词文本累计微调时间轴，避免反复触底截断丢失时间戳"""
        if not self._current_lrc_raw:
            return 0
        self._lyric_offset_ms += int(delta_ms or 0)
        shifted = music_api.shift_lrc_timestamps(self._current_lrc_raw, self._lyric_offset_ms)
        self.apply_live_lyrics(shifted, reset_offset=False)
        return self._lyric_offset_ms

    def reset_lyric_offset(self):
        self._lyric_offset_ms = 0
        if self._current_lrc_raw:
            self.apply_live_lyrics(self._current_lrc_raw, reset_offset=False)
        return 0

    def reopen_current_local_at(self, mp3_path, pos_ms=0, was_playing=True):
        """本地 MP3 写入 ID3 后重新打开并在原毫秒位置无缝续播"""
        if not mp3_path or not os.path.exists(mp3_path):
            return False
        resume_ms = max(0, int(pos_ms or 0))
        self._pending_resume_ms = resume_ms
        self.player.setSource(QUrl.fromLocalFile(mp3_path))
        if resume_ms > 0:
            self.seek_slider.setValue(resume_ms)
            self.cur_time_label.setText(format_ms(resume_ms))
        if was_playing:
            self.player.play()
        return True

    def prepare_delete_current(self):
        if not self.current_song:
            return None, None
        cur = self.current_song
        cur_id = cur.get("id")
        nxt = self._pick_next_song(exclude_id=cur_id, ignore_single_loop=True)
        self.release_media()
        self.current_song = None
        self._current_lrc_raw = ""
        self._lyric_offset_ms = 0
        self._current_meta_song = None
        self.btn_delete_current.setEnabled(False)
        self.cur_time_label.setText("00:00")
        self.total_time_label.setText("00:00")
        self.seek_slider.setRange(0, 0)
        self._current_display_title = "未在播放"
        self._current_display_artist = "曲库已就绪"
        self._current_cover_path = ""
        self.display_info_changed.emit("未在播放", "曲库已就绪", "")
        return cur, nxt

    def cycle_play_mode(self):
        idx = self.MODE_ORDER.index(self.play_mode)
        self.play_mode = self.MODE_ORDER[(idx + 1) % len(self.MODE_ORDER)]
        self._refresh_mode_btn()
        self.play_mode_changed.emit(self.play_mode)
        self.settings_changed.emit()

    def _refresh_mode_btn(self):
        icon_name, tip = self.MODE_META[self.play_mode]
        self.btn_mode.setIcon(make_icon(icon_name, "#38bdf8" if self.play_mode != "list" else "#94a3b8", 17))
        self.btn_mode.setToolTip(tip)

    def toggle_mute(self):
        self._is_muted = not self._is_muted
        self.audio_output.setMuted(self._is_muted)
        self.btn_mute.setIcon(make_icon("volume_mute" if self._is_muted else "volume", "#94a3b8", 15))

    # ----------------- 内部槽函数 ----------------- #

    def _on_volume_changed(self, value):
        self._last_volume = value
        self._is_muted = (value == 0)
        self.audio_output.setMuted(self._is_muted)
        self.audio_output.setVolume(value / 100.0)
        self.btn_mute.setIcon(make_icon("volume_mute" if value == 0 else "volume", "#94a3b8", 15))
        self.vol_label.setText(f"{value}%")
        self.settings_changed.emit()

    def _on_seek_pressed(self):
        self._is_seeking = True

    def _on_seek_released(self):
        self._is_seeking = False
        self.player.setPosition(self.seek_slider.value())

    def _on_seek_moved(self, val):
        self.cur_time_label.setText(format_ms(val))
        if not self._is_seeking:
            self.player.setPosition(val)

    def _on_duration_changed(self, dur_ms):
        self.seek_slider.setRange(0, max(0, dur_ms))
        self.total_time_label.setText(format_ms(dur_ms))

    def _on_position_changed(self, pos_ms):
        if pos_ms != self._last_pos_ms:
            self._last_pos_ms = pos_ms
            self._last_pos_ts = time.monotonic()
            if (
                self.is_preview_mode
                and self._stall_retry_count > 0
                and pos_ms >= self._stall_recovery_pos_ms + 3000
            ):
                self._stall_retry_count = 0

        if not self._is_seeking:
            self.seek_slider.setValue(pos_ms)
            self.cur_time_label.setText(format_ms(pos_ms))

        if self.lrc_times:
            idx = bisect.bisect_right(self.lrc_times, pos_ms) - 1
            if idx != self._last_lrc_idx and 0 <= idx < len(self.lrc_texts):
                self._last_lrc_idx = idx
                self.lyric_label.setText(self.lrc_texts[idx])
                self.lyric_index_changed.emit(idx)

    def _on_playback_state_changed(self, state):
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        if playing and self.is_preview_mode:
            self._last_pos_ts = time.monotonic()
        self.btn_play_pause.setIcon(make_icon("pause" if playing else "play", "#ffffff", 18))
        self.playback_state_changed.emit(playing)

    def _on_media_status_changed(self, status):
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            if self.is_preview_mode and not self._stall_recovering:
                dur = int(self.player.duration() or 0)
                pos = int(self.player.position() or 0)
                if dur > 30000 and 0 < pos < dur - 8000 and self._stall_retry_count < 2:
                    QTimer.singleShot(0, lambda: self._trigger_online_recovery("音频流提前中断"))
                    return
            QTimer.singleShot(0, self._handle_end_of_media)
            return

        if status in (QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia):
            if self._pending_resume_ms > 0:
                target_ms = self._pending_resume_ms
                self._pending_resume_ms = 0
                self.player.setPosition(target_ms)
        elif status == QMediaPlayer.MediaStatus.StalledMedia:
            if self.is_preview_mode and not self._stall_recovering:
                self.lyric_label.setText("网络缓冲中，如长时间卡顿将自动重连...")
        elif status == QMediaPlayer.MediaStatus.InvalidMedia:
            if self.is_preview_mode and not self._stall_recovering:
                QTimer.singleShot(0, lambda: self._trigger_online_recovery("音频流无效"))

    def _check_online_stall(self):
        if (
            not self.is_preview_mode
            or self._stall_recovering
            or self._is_seeking
            or self.player.playbackState() != QMediaPlayer.PlaybackState.PlayingState
        ):
            return

        now = time.monotonic()
        elapsed = now - self._last_pos_ts
        cur_pos = max(0, int(self.player.position()))
        is_stalled_status = self.player.mediaStatus() == QMediaPlayer.MediaStatus.StalledMedia

        if cur_pos <= 0:
            threshold = 10.0
        elif is_stalled_status:
            threshold = 7.0
        else:
            threshold = 8.0

        if elapsed >= threshold:
            self._trigger_online_recovery("音频流连接中断")

    def _trigger_online_recovery(self, reason="网络卡顿"):
        if not self.is_preview_mode or self._stall_recovering:
            return
        if self._stall_retry_count < 2 and self.online_song:
            self._stall_retry_count += 1
            self._stall_recovering = True
            resume_ms = max(0, int(self.player.position()))
            self.lyric_label.setText(f"{reason}，正在重新连接并从断点续播...")
            self.online_stall_detected.emit(dict(self.online_song), resume_ms)
            return

        self._stall_recovering = False
        self._stall_timer.stop()
        if self.online_list_active:
            self.lyric_label.setText(f"{reason}，即将切换下一首...")
            QTimer.singleShot(500, lambda: self.online_next_requested.emit("stall"))
        else:
            self.lyric_label.setText("在线音频流中断，请点击重播或重试")

    def _handle_end_of_media(self):
        self._stall_timer.stop()
        if self.is_preview_mode:
            if self.play_mode == "single":
                self.player.setPosition(0)
                self.player.play()
                self._last_pos_ts = time.monotonic()
                self._stall_timer.start()
            elif self.online_list_active:
                self.online_next_requested.emit("auto")
            return
        if self.play_mode == "single" and self.current_song:
            self.player.setPosition(0)
            self.player.play()
        else:
            nxt = self._pick_next_song(ignore_single_loop=False)
            if nxt:
                self.play_song(nxt, record_history=True)

    def _on_media_error(self, _err, err_str):
        if self.is_preview_mode:
            self._trigger_online_recovery(f"播放出错({err_str[:18]})")
        elif self.current_song:
            self.lyric_label.setText(f"播放出错: {err_str[:38]}")

    def _on_delete_clicked(self):
        if self.current_song:
            self.delete_current_requested.emit(self.current_song)

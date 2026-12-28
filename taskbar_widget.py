#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Windows 11 任务栏左下角迷你播放条（TaskbarMiniPlayer）：
- 精准贴合主屏任务栏左下角留白区域（居中任务栏模式下不遮挡图标）
- 无焦点（WS_EX_NOACTIVATE）悬浮置顶：切歌/红心/随机操作不打断当前工作窗口焦点
- 自动适配系统浅色 / 深色任务栏主题，支持全屏应用（视频/游戏）及任务栏自动隐藏避让
- 展示：迷你圆角封面、歌名、实时同步歌词、红心收藏、上一首、播放/暂停、下一首、播放模式
- 点击歌名/歌词/封面区域立即唤起并置顶主软件窗口
"""
import os
import sys
import ctypes
from ctypes import wintypes

if sys.platform.startswith("win"):
    import winreg
else:
    winreg = None

from PyQt6.QtWidgets import (
    QWidget, QFrame, QHBoxLayout, QVBoxLayout, QLabel, QPushButton,
    QMenu, QApplication, QSizePolicy
)
from PyQt6.QtCore import Qt, QTimer, QSize, QRect, pyqtSignal
from PyQt6.QtGui import QFont, QPainter, QColor, QAction, QFontMetrics

from ui_theme import make_icon
from player_bar import make_rounded_pixmap


# ----------------- Win32 API 常量与 64 位安全封装 ----------------- #

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WS_EX_APPWINDOW = 0x00040000

HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020

GW_HWNDPREV = 3
MONITOR_DEFAULTTONULL = 0
MONITOR_DEFAULTTOPRIMARY = 1
MONITORINFOF_PRIMARY = 1

_IGNORED_FULLSCREEN_CLASSES = {
    "Progman",
    "WorkerW",
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
}


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


class _Win32Api:
    """延迟初始化并设置完整 64 位 argtypes/restype 的 Win32 API 包装"""

    def __init__(self):
        self.available = False
        if not sys.platform.startswith("win"):
            return
        try:
            user32 = ctypes.windll.user32
            self.user32 = user32

            user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
            user32.FindWindowW.restype = wintypes.HWND

            user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
            user32.GetWindowRect.restype = wintypes.BOOL

            user32.GetForegroundWindow.argtypes = []
            user32.GetForegroundWindow.restype = wintypes.HWND

            user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
            user32.GetClassNameW.restype = ctypes.c_int

            user32.IsWindowVisible.argtypes = [wintypes.HWND]
            user32.IsWindowVisible.restype = wintypes.BOOL

            user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
            user32.GetWindow.restype = wintypes.HWND

            user32.SetWindowPos.argtypes = [
                wintypes.HWND,
                wintypes.HWND,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.UINT,
            ]
            user32.SetWindowPos.restype = wintypes.BOOL

            user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
            user32.MonitorFromWindow.restype = wintypes.HANDLE

            user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_MONITORINFO)]
            user32.GetMonitorInfoW.restype = wintypes.BOOL

            if hasattr(user32, "GetWindowLongPtrW") and hasattr(user32, "SetWindowLongPtrW"):
                self._get_long = user32.GetWindowLongPtrW
                self._set_long = user32.SetWindowLongPtrW
                self._get_long.argtypes = [wintypes.HWND, ctypes.c_int]
                self._get_long.restype = ctypes.c_ssize_t
                self._set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
                self._set_long.restype = ctypes.c_ssize_t
            else:
                self._get_long = user32.GetWindowLongW
                self._set_long = user32.SetWindowLongW
                self._get_long.argtypes = [wintypes.HWND, ctypes.c_int]
                self._get_long.restype = ctypes.c_long
                self._set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
                self._set_long.restype = ctypes.c_long

            self.available = True
        except Exception:
            self.available = False


_WIN32 = _Win32Api()


def _read_reg_dword(subkey_path, value_name, default=0):
    if winreg is None:
        return default
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey_path) as key:
            val, _ = winreg.QueryValueEx(key, value_name)
            return int(val)
    except Exception:
        return default


def _is_light_taskbar():
    # SystemUsesLightTheme: 1 为浅色任务栏，0 为深色任务栏
    val = _read_reg_dword(
        r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        "SystemUsesLightTheme",
        1,
    )
    return val != 0


def _is_widgets_enabled():
    val = _read_reg_dword(
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced",
        "TaskbarDa",
        0,
    )
    return val != 0


# ----------------- 辅助控件 ----------------- #


class _ClickableInfoArea(QWidget):
    """左侧歌名/歌词/封面可点击区域：左键点击直接唤起主软件"""

    clicked = pyqtSignal()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)


class ElidedLabel(QLabel):
    """支持超长文本自动省略号截断、且不撑宽父布局的轻量标签"""

    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        self._full_text = str(text or "")
        self._text_color = QColor("#0f172a")
        self.setMinimumWidth(40)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def setText(self, text):
        self._full_text = str(text or "")
        self.update()

    def text(self):
        return self._full_text

    def set_text_color(self, color_hex):
        self._text_color = QColor(color_hex)
        self.update()

    def sizeHint(self):
        fm = QFontMetrics(self.font())
        return QSize(120, fm.height() + 2)

    def minimumSizeHint(self):
        fm = QFontMetrics(self.font())
        return QSize(40, fm.height() + 2)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        p.setFont(self.font())
        p.setPen(self._text_color)
        rect = self.contentsRect()
        elided = QFontMetrics(self.font()).elidedText(
            self._full_text, Qt.TextElideMode.ElideRight, max(0, rect.width())
        )
        p.drawText(rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided)
        p.end()


# ----------------- 任务栏迷你播放条主组件 ----------------- #


class TaskbarMiniPlayer(QWidget):
    """集成在 Windows 11 任务栏左下角留白处的迷你音乐播放条"""

    restore_window_requested = pyqtSignal()
    favorite_clicked = pyqtSignal()
    prev_clicked = pyqtSignal()
    play_pause_clicked = pyqtSignal()
    next_clicked = pyqtSignal()
    mode_clicked = pyqtSignal()
    hide_requested = pyqtSignal()
    quit_requested = pyqtSignal()

    MODE_META = {
        "shuffle": ("shuffle", "随机播放（点击切换）"),
        "list": ("repeat", "列表循环（点击切换）"),
        "single": ("repeat_one", "单曲循环（点击切换）"),
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._user_enabled = True
        self._suppressed = False
        self._ex_style_applied = False
        self._is_light = _is_light_taskbar()
        self._last_geom = None

        # 播放状态缓存
        self._title = "双击曲库歌曲开始听歌"
        self._artist = "曲库已就绪"
        self._cover_path = ""
        self._lyric = "实时同步歌词将在此显示"
        self._is_playing = False
        self._is_favorite = False
        self._fav_enabled = False
        self._fav_tooltip = "收藏到我喜欢 (Ctrl+L)"
        self._play_mode = "shuffle"

        self._init_ui()
        self._apply_theme(self._is_light, force=True)

        self._watch_timer = QTimer(self)
        self._watch_timer.setInterval(450)
        self._watch_timer.timeout.connect(self._on_watch_tick)

        app = QApplication.instance()
        if app is not None:
            try:
                app.primaryScreenChanged.connect(lambda _s: self.reposition())
            except Exception:
                pass
            pri = app.primaryScreen()
            if pri is not None:
                try:
                    pri.geometryChanged.connect(lambda _r: self.reposition())
                    pri.availableGeometryChanged.connect(lambda _r: self.reposition())
                except Exception:
                    pass

    def _init_ui(self):
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.container = QFrame()
        self.container.setObjectName("TaskbarMiniContainer")
        root.addWidget(self.container)

        bar = QHBoxLayout(self.container)
        bar.setContentsMargins(6, 3, 6, 3)
        bar.setSpacing(6)

        # ---- 左侧：封面 + 歌名 + 实时歌词（整块左键点击唤起主界面）----
        self.info_area = _ClickableInfoArea()
        self.info_area.setCursor(Qt.CursorShape.PointingHandCursor)
        self.info_area.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.info_area.clicked.connect(self.restore_window_requested.emit)

        info_layout = QHBoxLayout(self.info_area)
        info_layout.setContentsMargins(0, 0, 2, 0)
        info_layout.setSpacing(8)

        self.cover_label = QLabel()
        self.cover_label.setFixedSize(32, 32)
        self.cover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cover_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        info_layout.addWidget(self.cover_label)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 1, 0, 1)
        text_col.setSpacing(0)

        self.title_label = ElidedLabel(self._title)
        self.title_label.setFont(QFont("Microsoft YaHei UI", 9, QFont.Weight.DemiBold))
        self.title_label.setFixedHeight(17)
        self.title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        self.lyric_label = ElidedLabel(self._lyric)
        self.lyric_label.setFont(QFont("Microsoft YaHei UI", 8))
        self.lyric_label.setFixedHeight(15)
        self.lyric_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        text_col.addWidget(self.title_label)
        text_col.addWidget(self.lyric_label)
        info_layout.addLayout(text_col, 1)

        bar.addWidget(self.info_area, 1)

        # ---- 右侧：红心、上一首、播放/暂停、下一首、随机播放 ----
        ctrl_row = QHBoxLayout()
        ctrl_row.setContentsMargins(0, 0, 0, 0)
        ctrl_row.setSpacing(2)

        self.btn_favorite = self._make_ctrl_btn("收藏到我喜欢 (Ctrl+L)", self.favorite_clicked.emit)
        self.btn_favorite.setEnabled(False)
        self.btn_prev = self._make_ctrl_btn("上一首 (Ctrl+Alt+Left)", self.prev_clicked.emit)
        self.btn_play_pause = self._make_ctrl_btn("播放 / 暂停 (Ctrl+Alt+Space)", self.play_pause_clicked.emit)
        self.btn_next = self._make_ctrl_btn("下一首 (Ctrl+Alt+Right)", self.next_clicked.emit)
        self.btn_mode = self._make_ctrl_btn("随机播放（点击切换）", self.mode_clicked.emit)

        ctrl_row.addWidget(self.btn_favorite)
        ctrl_row.addWidget(self.btn_prev)
        ctrl_row.addWidget(self.btn_play_pause)
        ctrl_row.addWidget(self.btn_next)
        ctrl_row.addWidget(self.btn_mode)

        bar.addLayout(ctrl_row)
        self._refresh_tooltip()

    def _make_ctrl_btn(self, tooltip, slot):
        btn = QPushButton()
        btn.setObjectName("TbCtrlBtn")
        btn.setFixedSize(28, 28)
        btn.setIconSize(QSize(15, 15))
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setToolTip(tooltip)
        btn.clicked.connect(slot)
        return btn

    # ----------------- 主题与图标渲染 ----------------- #

    def _theme_palette(self, is_light):
        if is_light:
            return {
                "idle_bg": "rgba(255, 255, 255, 1)",
                "hover_bg": "rgba(255, 255, 255, 185)",
                "hover_border": "rgba(15, 23, 42, 24)",
                "btn_hover": "rgba(15, 23, 42, 18)",
                "btn_press": "rgba(15, 23, 42, 34)",
                "play_bg": "rgba(2, 132, 199, 26)",
                "play_hover": "rgba(2, 132, 199, 48)",
                "cover_bg": "rgba(15, 23, 42, 12)",
                "cover_border": "rgba(15, 23, 42, 22)",
                "title": "#0f172a",
                "lyric": "#0369a1",
                "icon": "#1e293b",
                "icon_muted": "#94a3b8",
                "heart_on": "#e11d48",
                "accent": "#0284c7",
            }
        return {
            "idle_bg": "rgba(15, 23, 42, 1)",
            "hover_bg": "rgba(30, 41, 59, 195)",
            "hover_border": "rgba(148, 163, 184, 38)",
            "btn_hover": "rgba(255, 255, 255, 26)",
            "btn_press": "rgba(255, 255, 255, 44)",
            "play_bg": "rgba(56, 189, 248, 34)",
            "play_hover": "rgba(56, 189, 248, 58)",
            "cover_bg": "rgba(255, 255, 255, 16)",
            "cover_border": "rgba(255, 255, 255, 28)",
            "title": "#f8fafc",
            "lyric": "#38bdf8",
            "icon": "#e2e8f0",
            "icon_muted": "#64748b",
            "heart_on": "#f43f5e",
            "accent": "#38bdf8",
        }

    def _apply_theme(self, is_light, force=False):
        if not force and is_light == self._is_light:
            return
        self._is_light = is_light
        pal = self._theme_palette(is_light)

        self.setStyleSheet(
            f"""
            QFrame#TaskbarMiniContainer {{
                background-color: {pal["idle_bg"]};
                border: 1px solid transparent;
                border-radius: 8px;
            }}
            QFrame#TaskbarMiniContainer:hover {{
                background-color: {pal["hover_bg"]};
                border: 1px solid {pal["hover_border"]};
            }}
            QPushButton#TbCtrlBtn {{
                background-color: transparent;
                border: none;
                border-radius: 6px;
                padding: 0;
            }}
            QPushButton#TbCtrlBtn:hover {{
                background-color: {pal["btn_hover"]};
            }}
            QPushButton#TbCtrlBtn:pressed {{
                background-color: {pal["btn_press"]};
            }}
            """
        )
        self.cover_label.setStyleSheet(
            f"background-color: {pal['cover_bg']}; border: 1px solid {pal['cover_border']}; border-radius: 6px;"
        )
        self.btn_play_pause.setStyleSheet(
            f"""
            QPushButton#TbCtrlBtn {{
                background-color: {pal["play_bg"]};
                border: none;
                border-radius: 14px;
                padding: 0;
            }}
            QPushButton#TbCtrlBtn:hover {{
                background-color: {pal["play_hover"]};
            }}
            QPushButton#TbCtrlBtn:pressed {{
                background-color: {pal["btn_press"]};
            }}
            """
        )
        self.title_label.set_text_color(pal["title"])
        self.lyric_label.set_text_color(pal["lyric"])
        self._refresh_all_icons()

    def _refresh_all_icons(self):
        pal = self._theme_palette(self._is_light)
        self._refresh_cover_visual()

        self.btn_prev.setIcon(make_icon("prev", pal["icon"], 14))
        self.btn_next.setIcon(make_icon("next", pal["icon"], 14))
        play_icon = "pause" if self._is_playing else "play"
        self.btn_play_pause.setIcon(make_icon(play_icon, pal["accent"] if self._is_playing else pal["icon"], 15))

        if not self._fav_enabled:
            self.btn_favorite.setIcon(make_icon("heart", pal["icon_muted"], 14))
        elif self._is_favorite:
            self.btn_favorite.setIcon(make_icon("heart_filled", pal["heart_on"], 14))
        else:
            self.btn_favorite.setIcon(make_icon("heart", pal["icon"], 14))

        mode_icon, mode_tip = self.MODE_META.get(self._play_mode, self.MODE_META["shuffle"])
        mode_color = pal["accent"] if self._play_mode != "list" else pal["icon"]
        self.btn_mode.setIcon(make_icon(mode_icon, mode_color, 14))
        self.btn_mode.setToolTip(mode_tip)

    def _refresh_cover_visual(self):
        pal = self._theme_palette(self._is_light)
        if self._cover_path and os.path.exists(self._cover_path):
            rounded = make_rounded_pixmap(self._cover_path, 30, 5)
            if rounded:
                self.cover_label.setPixmap(rounded)
                return
        self.cover_label.setPixmap(make_icon("music", pal["accent"], 16).pixmap(16, 16))

    def _refresh_tooltip(self):
        if self._artist and self._title and self._artist != "曲库已就绪":
            tip = f"{self._artist} - {self._title}\n点击歌名打开车载音乐管家"
        else:
            tip = f"{self._title}\n点击打开车载音乐管家"
        self.info_area.setToolTip(tip)

    def _refresh_lyric_display(self):
        text = (self._lyric or "").strip()
        if not text or text == "暂无同步歌词":
            fallback = self._artist if self._artist else "暂无同步歌词"
            self.lyric_label.setText(fallback)
        else:
            self.lyric_label.setText(text)

    # ----------------- 对外状态同步接口 ----------------- #

    def apply_snapshot(self, snap):
        if not isinstance(snap, dict):
            return
        self.update_song_info(
            snap.get("title", "双击曲库歌曲开始听歌"),
            snap.get("artist", "曲库已就绪"),
            snap.get("cover_path", ""),
        )
        self.update_lyric(snap.get("lyric", ""))
        self.update_playback_state(bool(snap.get("is_playing", False)))
        self.update_favorite_state(
            bool(snap.get("is_favorite", False)),
            bool(snap.get("fav_enabled", False)),
            snap.get("fav_tooltip", ""),
        )
        self.update_play_mode(snap.get("play_mode", "shuffle"))

    def update_song_info(self, title, artist, cover_path=""):
        self._title = str(title or "未在播放")
        self._artist = str(artist or "")
        self._cover_path = str(cover_path or "")
        self.title_label.setText(self._title)
        self._refresh_cover_visual()
        self._refresh_lyric_display()
        self._refresh_tooltip()

    def update_lyric(self, text):
        self._lyric = str(text or "")
        self._refresh_lyric_display()

    def update_playback_state(self, playing):
        self._is_playing = bool(playing)
        pal = self._theme_palette(self._is_light)
        play_icon = "pause" if self._is_playing else "play"
        self.btn_play_pause.setIcon(make_icon(play_icon, pal["accent"] if self._is_playing else pal["icon"], 15))

    def update_favorite_state(self, is_favorite, enabled=True, tooltip=""):
        self._is_favorite = bool(is_favorite)
        self._fav_enabled = bool(enabled)
        self._fav_tooltip = tooltip or ("取消收藏 (Ctrl+L)" if self._is_favorite else "收藏到我喜欢 (Ctrl+L)")
        self.btn_favorite.setEnabled(self._fav_enabled)
        self.btn_favorite.setToolTip(self._fav_tooltip)

        pal = self._theme_palette(self._is_light)
        if not self._fav_enabled:
            self.btn_favorite.setIcon(make_icon("heart", pal["icon_muted"], 14))
        elif self._is_favorite:
            self.btn_favorite.setIcon(make_icon("heart_filled", pal["heart_on"], 14))
        else:
            self.btn_favorite.setIcon(make_icon("heart", pal["icon"], 14))

    def update_play_mode(self, mode):
        if mode in self.MODE_META:
            self._play_mode = mode
        pal = self._theme_palette(self._is_light)
        mode_icon, mode_tip = self.MODE_META.get(self._play_mode, self.MODE_META["shuffle"])
        mode_color = pal["accent"] if self._play_mode != "list" else pal["icon"]
        self.btn_mode.setIcon(make_icon(mode_icon, mode_color, 14))
        self.btn_mode.setToolTip(mode_tip)

    # ----------------- 任务栏定位、无焦点与全屏避让 ----------------- #

    def _apply_win32_ex_style(self):
        if not _WIN32.available or self._ex_style_applied:
            return
        try:
            hwnd = int(self.winId())
            if not hwnd:
                return
            ex_style = _WIN32._get_long(hwnd, GWL_EXSTYLE)
            new_style = (ex_style | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE) & ~WS_EX_APPWINDOW
            if new_style != ex_style:
                _WIN32._set_long(hwnd, GWL_EXSTYLE, new_style)
                _WIN32.user32.SetWindowPos(
                    hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED,
                )
            self._ex_style_applied = True
        except Exception:
            pass

    def _get_taskbar_info(self):
        """
        返回 (target_qrect, is_taskbar_hidden)
        优先使用 Win32 Shell_TrayWnd 真实区域，失败时回退到主屏几何差值。
        """
        pri = QApplication.primaryScreen()
        if pri is None:
            return QRect(8, 1000, 420, 40), False

        scr_geom = pri.geometry()
        avail_geom = pri.availableGeometry()
        dpr = max(1.0, float(pri.devicePixelRatio() or 1.0))

        tb_left = scr_geom.left()
        tb_top = avail_geom.bottom() + 1 if avail_geom.bottom() < scr_geom.bottom() else scr_geom.bottom() - 47
        tb_width = scr_geom.width()
        tb_height = max(36, scr_geom.bottom() - tb_top + 1)
        tb_hidden = False

        if _WIN32.available:
            try:
                hwnd_tb = _WIN32.user32.FindWindowW("Shell_TrayWnd", None)
                if hwnd_tb:
                    rect = wintypes.RECT()
                    if _WIN32.user32.GetWindowRect(hwnd_tb, ctypes.byref(rect)):
                        phys_w = rect.right - rect.left
                        phys_h = rect.bottom - rect.top
                        l = int(round(rect.left / dpr))
                        t = int(round(rect.top / dpr))
                        w = int(round(phys_w / dpr))
                        h = int(round(phys_h / dpr))
                        if w > 200 and h >= 12:
                            tb_left, tb_top, tb_width, tb_height = l, t, w, h
                        if not _WIN32.user32.IsWindowVisible(hwnd_tb) or h < 12 or t >= scr_geom.bottom() - 4:
                            tb_hidden = True
            except Exception:
                pass

        left_offset = 168 if _is_widgets_enabled() else 8
        widget_h = max(34, min(42, tb_height - 6))
        widget_y = tb_top + (tb_height - widget_h) // 2
        widget_w = min(436, max(320, int(tb_width * 0.28)))
        widget_x = tb_left + left_offset

        # 确保完全落在主屏水平范围内
        if widget_x + widget_w > scr_geom.right() - 120:
            widget_w = max(240, scr_geom.right() - 120 - widget_x)

        return QRect(widget_x, widget_y, widget_w, widget_h), tb_hidden

    def _is_primary_fullscreen(self):
        """检测主屏是否存在全屏运行的前台应用（视频全屏、游戏等），有则避让隐藏"""
        if not _WIN32.available:
            return False
        try:
            fg = _WIN32.user32.GetForegroundWindow()
            if not fg:
                return False
            if int(fg) == int(self.winId()):
                return False
            if not _WIN32.user32.IsWindowVisible(fg):
                return False

            cls_buf = ctypes.create_unicode_buffer(128)
            _WIN32.user32.GetClassNameW(fg, cls_buf, 128)
            if cls_buf.value in _IGNORED_FULLSCREEN_CLASSES:
                return False

            hmon = _WIN32.user32.MonitorFromWindow(fg, MONITOR_DEFAULTTONULL)
            if not hmon:
                return False
            mi = _MONITORINFO()
            mi.cbSize = ctypes.sizeof(_MONITORINFO)
            if not _WIN32.user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                return False
            if not (mi.dwFlags & MONITORINFOF_PRIMARY):
                return False

            win_rect = wintypes.RECT()
            if not _WIN32.user32.GetWindowRect(fg, ctypes.byref(win_rect)):
                return False

            mon = mi.rcMonitor
            return (
                win_rect.left <= mon.left
                and win_rect.top <= mon.top
                and win_rect.right >= mon.right
                and win_rect.bottom >= mon.bottom
            )
        except Exception:
            return False

    def _ensure_above_taskbar(self):
        """当用户点击任务栏其他区域导致 Shell_TrayWnd 盖住我们时，无焦点提回顶部"""
        if not _WIN32.available or not self.isVisible():
            return
        try:
            my_hwnd = int(self.winId())
            hwnd_tb = _WIN32.user32.FindWindowW("Shell_TrayWnd", None)
            if not my_hwnd or not hwnd_tb:
                return

            cur = _WIN32.user32.GetWindow(my_hwnd, GW_HWNDPREV)
            steps = 0
            tb_above_us = False
            while cur and steps < 64:
                if int(cur) == int(hwnd_tb):
                    tb_above_us = True
                    break
                cur = _WIN32.user32.GetWindow(cur, GW_HWNDPREV)
                steps += 1

            if tb_above_us:
                _WIN32.user32.SetWindowPos(
                    my_hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
                )
        except Exception:
            pass

    def reposition(self):
        rect, tb_hidden = self._get_taskbar_info()
        if rect != self._last_geom:
            self._last_geom = rect
            self.setGeometry(rect)
        return tb_hidden

    def _on_watch_tick(self):
        if not self._user_enabled:
            return

        light_now = _is_light_taskbar()
        if light_now != self._is_light:
            self._apply_theme(light_now)

        tb_hidden = self.reposition()
        should_suppress = tb_hidden or self._is_primary_fullscreen()

        if should_suppress:
            if self.isVisible():
                self.hide()
            self._suppressed = True
            return

        self._suppressed = False
        if not self.isVisible():
            self.show()
            self._apply_win32_ex_style()
        self._ensure_above_taskbar()

    def set_user_enabled(self, enabled):
        self._user_enabled = bool(enabled)
        if not self._user_enabled:
            self._watch_timer.stop()
            self.hide()
            return

        self._apply_theme(_is_light_taskbar(), force=True)
        tb_hidden = self.reposition()
        if not tb_hidden and not self._is_primary_fullscreen():
            self._suppressed = False
            self.show()
            self._apply_win32_ex_style()
            self._ensure_above_taskbar()
        else:
            self._suppressed = True
        self._watch_timer.start()

    def showEvent(self, event):
        super().showEvent(event)
        self._apply_win32_ex_style()

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        act_open = QAction("打开主界面", self)
        act_open.triggered.connect(self.restore_window_requested.emit)
        menu.addAction(act_open)

        act_hide = QAction("隐藏任务栏播放条", self)
        act_hide.triggered.connect(self.hide_requested.emit)
        menu.addAction(act_hide)

        menu.addSeparator()
        act_quit = QAction("彻底退出", self)
        act_quit.triggered.connect(self.quit_requested.emit)
        menu.addAction(act_quit)

        menu.exec(event.globalPos())

    def shutdown(self):
        self._user_enabled = False
        self._watch_timer.stop()
        self.hide()
        self.close()

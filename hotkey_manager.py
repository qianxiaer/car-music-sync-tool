#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Windows 系统级全局快捷键模块：
即使主窗口最小化到系统托盘，或在浏览器/微信/办公软件中操作，也能全局盲操切歌、暂停与删歌。
"""
import sys
import ctypes
from ctypes import wintypes

from PyQt6.QtCore import QAbstractNativeEventFilter, QObject, pyqtSignal

WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000

VK_BACK = 0x08
VK_SPACE = 0x20
VK_LEFT = 0x25
VK_RIGHT = 0x27
VK_L = 0x4C


class _WinHotkeyFilter(QAbstractNativeEventFilter):
    def __init__(self, callback):
        super().__init__()
        self._callback = callback

    def nativeEventFilter(self, event_type, message):
        try:
            if event_type in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY:
                    self._callback(int(msg.wParam))
                    return True, 0
        except Exception:
            pass
        return False, 0


class GlobalHotkeyManager(QObject):
    """
    注册并管理 Windows 系统级全局热键：
    - Ctrl + Alt + Space     : 播放 / 暂停
    - Ctrl + Alt + Right     : 下一首
    - Ctrl + Alt + Left      : 上一首
    - Ctrl + Alt + Backspace : 删除当前歌曲并切下一首（带 5 秒撤销保护）
    - Ctrl + Alt + L         : 收藏 / 取消收藏当前歌曲到我喜欢
    """

    play_pause_triggered = pyqtSignal()
    next_triggered = pyqtSignal()
    prev_triggered = pyqtSignal()
    delete_triggered = pyqtSignal()
    favorite_triggered = pyqtSignal()

    ID_PLAY_PAUSE = 9001
    ID_NEXT = 9002
    ID_PREV = 9003
    ID_DELETE = 9004
    ID_FAVORITE = 9005

    def __init__(self, app_instance, parent=None):
        super().__init__(parent)
        self._app = app_instance
        self._registered_ids = []
        self._filter = None
        self.registered_summary = []

    def register_all(self):
        if not sys.platform.startswith("win"):
            return False

        user32 = ctypes.windll.user32
        mods = MOD_CONTROL | MOD_ALT | MOD_NOREPEAT
        bindings = [
            (self.ID_PLAY_PAUSE, mods, VK_SPACE, "Ctrl+Alt+Space"),
            (self.ID_NEXT, mods, VK_RIGHT, "Ctrl+Alt+Right"),
            (self.ID_PREV, mods, VK_LEFT, "Ctrl+Alt+Left"),
            (self.ID_DELETE, mods, VK_BACK, "Ctrl+Alt+Backspace"),
            (self.ID_FAVORITE, mods, VK_L, "Ctrl+Alt+L"),
        ]

        self.registered_summary = []
        for hid, mod, vk, desc in bindings:
            try:
                if user32.RegisterHotKey(None, hid, mod, vk):
                    self._registered_ids.append(hid)
                    self.registered_summary.append(desc)
            except Exception:
                pass

        if self._registered_ids and self._app is not None:
            self._filter = _WinHotkeyFilter(self._dispatch)
            self._app.installNativeEventFilter(self._filter)
            return True
        return False

    def _dispatch(self, hotkey_id):
        if hotkey_id == self.ID_PLAY_PAUSE:
            self.play_pause_triggered.emit()
        elif hotkey_id == self.ID_NEXT:
            self.next_triggered.emit()
        elif hotkey_id == self.ID_PREV:
            self.prev_triggered.emit()
        elif hotkey_id == self.ID_DELETE:
            self.delete_triggered.emit()
        elif hotkey_id == self.ID_FAVORITE:
            self.favorite_triggered.emit()

    def unregister_all(self):
        if not sys.platform.startswith("win"):
            return
        if self._filter is not None and self._app is not None:
            try:
                self._app.removeNativeEventFilter(self._filter)
            except Exception:
                pass
            self._filter = None

        user32 = ctypes.windll.user32
        for hid in list(self._registered_ids):
            try:
                user32.UnregisterHotKey(None, hid)
            except Exception:
                pass
        self._registered_ids.clear()

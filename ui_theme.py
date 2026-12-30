#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
车载音乐管家 v2.1 现代暗黑座舱设计系统：
- 2x HiDPI 抗锯齿矢量图标绘制（彻底替换 Windows 蓝底方块 Emoji）
- 统一克制的深空暗黑配色、作用域隔离卡片、细暗黑滚动条与自定义复选框
"""
from PyQt6.QtCore import Qt, QPointF, QRectF
from PyQt6.QtGui import QIcon, QPixmap, QPainter, QPen, QBrush, QColor, QPainterPath, QFont


def make_icon(name, color="#cbd5e1", size=18):
    """使用 QPainter 绘制高分辨率抗锯齿极简线框/几何矢量图标"""
    scale = 2
    px = size * scale
    pix = QPixmap(px, px)
    pix.fill(Qt.GlobalColor.transparent)

    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    c = QColor(color)
    pen = QPen(c, 1.8 * scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    s = float(px)

    if name == "play":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(c))
        path = QPainterPath()
        path.moveTo(s * 0.30, s * 0.20)
        path.lineTo(s * 0.80, s * 0.50)
        path.lineTo(s * 0.30, s * 0.80)
        path.closeSubpath()
        p.drawPath(path)

    elif name == "pause":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(c))
        p.drawRoundedRect(QRectF(s * 0.26, s * 0.22, s * 0.17, s * 0.56), s * 0.05, s * 0.05)
        p.drawRoundedRect(QRectF(s * 0.57, s * 0.22, s * 0.17, s * 0.56), s * 0.05, s * 0.05)

    elif name == "prev":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(c))
        p.drawRoundedRect(QRectF(s * 0.20, s * 0.24, s * 0.11, s * 0.52), s * 0.04, s * 0.04)
        path = QPainterPath()
        path.moveTo(s * 0.76, s * 0.24)
        path.lineTo(s * 0.36, s * 0.50)
        path.lineTo(s * 0.76, s * 0.76)
        path.closeSubpath()
        p.drawPath(path)

    elif name == "next":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(c))
        p.drawRoundedRect(QRectF(s * 0.69, s * 0.24, s * 0.11, s * 0.52), s * 0.04, s * 0.04)
        path = QPainterPath()
        path.moveTo(s * 0.24, s * 0.24)
        path.lineTo(s * 0.64, s * 0.50)
        path.lineTo(s * 0.24, s * 0.76)
        path.closeSubpath()
        p.drawPath(path)

    elif name == "shuffle":
        p.drawLine(QPointF(s * 0.18, s * 0.30), QPointF(s * 0.42, s * 0.30))
        p.drawLine(QPointF(s * 0.42, s * 0.30), QPointF(s * 0.62, s * 0.70))
        p.drawLine(QPointF(s * 0.62, s * 0.70), QPointF(s * 0.82, s * 0.70))
        p.drawLine(QPointF(s * 0.18, s * 0.70), QPointF(s * 0.42, s * 0.70))
        p.drawLine(QPointF(s * 0.42, s * 0.70), QPointF(s * 0.62, s * 0.30))
        p.drawLine(QPointF(s * 0.62, s * 0.30), QPointF(s * 0.82, s * 0.30))
        # Arrowheads
        p.drawLine(QPointF(s * 0.73, s * 0.21), QPointF(s * 0.82, s * 0.30))
        p.drawLine(QPointF(s * 0.73, s * 0.39), QPointF(s * 0.82, s * 0.30))
        p.drawLine(QPointF(s * 0.73, s * 0.61), QPointF(s * 0.82, s * 0.70))
        p.drawLine(QPointF(s * 0.73, s * 0.79), QPointF(s * 0.82, s * 0.70))

    elif name in ("repeat", "repeat_one"):
        path = QPainterPath()
        path.moveTo(s * 0.20, s * 0.44)
        path.lineTo(s * 0.20, s * 0.34)
        path.quadTo(s * 0.20, s * 0.26, s * 0.30, s * 0.26)
        path.lineTo(s * 0.78, s * 0.26)
        p.drawPath(path)
        p.drawLine(QPointF(s * 0.69, s * 0.18), QPointF(s * 0.79, s * 0.26))
        p.drawLine(QPointF(s * 0.69, s * 0.34), QPointF(s * 0.79, s * 0.26))

        path2 = QPainterPath()
        path2.moveTo(s * 0.80, s * 0.56)
        path2.lineTo(s * 0.80, s * 0.66)
        path2.quadTo(s * 0.80, s * 0.74, s * 0.70, s * 0.74)
        path2.lineTo(s * 0.22, s * 0.74)
        p.drawPath(path2)
        p.drawLine(QPointF(s * 0.31, s * 0.66), QPointF(s * 0.21, s * 0.74))
        p.drawLine(QPointF(s * 0.31, s * 0.82), QPointF(s * 0.21, s * 0.74))

        if name == "repeat_one":
            p.setFont(QFont("Segoe UI", int(s * 0.28), QFont.Weight.Bold))
            p.drawText(QRectF(0, 0, s, s), Qt.AlignmentFlag.AlignCenter, "1")

    elif name == "music":
        p.drawLine(QPointF(s * 0.38, s * 0.68), QPointF(s * 0.38, s * 0.25))
        p.drawLine(QPointF(s * 0.38, s * 0.25), QPointF(s * 0.76, s * 0.18))
        p.drawLine(QPointF(s * 0.76, s * 0.18), QPointF(s * 0.76, s * 0.60))
        p.setBrush(QBrush(c))
        p.drawEllipse(QPointF(s * 0.30, s * 0.70), s * 0.10, s * 0.08)
        p.drawEllipse(QPointF(s * 0.68, s * 0.62), s * 0.10, s * 0.08)

    elif name == "search":
        p.drawEllipse(QRectF(s * 0.18, s * 0.18, s * 0.48, s * 0.48))
        p.drawLine(QPointF(s * 0.60, s * 0.60), QPointF(s * 0.82, s * 0.82))

    elif name == "cloud":
        path = QPainterPath()
        path.moveTo(s * 0.28, s * 0.72)
        path.lineTo(s * 0.74, s * 0.72)
        path.cubicTo(s * 0.88, s * 0.72, s * 0.88, s * 0.50, s * 0.74, s * 0.48)
        path.cubicTo(s * 0.74, s * 0.28, s * 0.46, s * 0.22, s * 0.38, s * 0.40)
        path.cubicTo(s * 0.20, s * 0.40, s * 0.14, s * 0.72, s * 0.28, s * 0.72)
        p.drawPath(path)

    elif name == "usb":
        p.drawRoundedRect(QRectF(s * 0.32, s * 0.40, s * 0.36, s * 0.42), s * 0.08, s * 0.08)
        p.drawRoundedRect(QRectF(s * 0.39, s * 0.18, s * 0.22, s * 0.22), s * 0.03, s * 0.03)
        p.drawLine(QPointF(s * 0.45, s * 0.26), QPointF(s * 0.45, s * 0.31))
        p.drawLine(QPointF(s * 0.55, s * 0.26), QPointF(s * 0.55, s * 0.31))

    elif name == "trash":
        p.drawLine(QPointF(s * 0.20, s * 0.28), QPointF(s * 0.80, s * 0.28))
        p.drawLine(QPointF(s * 0.38, s * 0.18), QPointF(s * 0.62, s * 0.18))
        p.drawRoundedRect(QRectF(s * 0.27, s * 0.28, s * 0.46, s * 0.54), s * 0.06, s * 0.06)
        p.drawLine(QPointF(s * 0.42, s * 0.42), QPointF(s * 0.42, s * 0.68))
        p.drawLine(QPointF(s * 0.58, s * 0.42), QPointF(s * 0.58, s * 0.68))

    elif name == "volume":
        path = QPainterPath()
        path.moveTo(s * 0.18, s * 0.40)
        path.lineTo(s * 0.34, s * 0.40)
        path.lineTo(s * 0.52, s * 0.24)
        path.lineTo(s * 0.52, s * 0.76)
        path.lineTo(s * 0.34, s * 0.60)
        path.lineTo(s * 0.18, s * 0.60)
        path.closeSubpath()
        p.drawPath(path)
        p.drawArc(QRectF(s * 0.50, s * 0.34, s * 0.20, s * 0.32), -55 * 16, 110 * 16)
        p.drawArc(QRectF(s * 0.54, s * 0.24, s * 0.30, s * 0.52), -55 * 16, 110 * 16)

    elif name == "volume_mute":
        path = QPainterPath()
        path.moveTo(s * 0.18, s * 0.40)
        path.lineTo(s * 0.34, s * 0.40)
        path.lineTo(s * 0.52, s * 0.24)
        path.lineTo(s * 0.52, s * 0.76)
        path.lineTo(s * 0.34, s * 0.60)
        path.lineTo(s * 0.18, s * 0.60)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(s * 0.64, s * 0.38), QPointF(s * 0.84, s * 0.62))
        p.drawLine(QPointF(s * 0.84, s * 0.38), QPointF(s * 0.64, s * 0.62))

    elif name == "lyrics":
        p.drawLine(QPointF(s * 0.20, s * 0.28), QPointF(s * 0.80, s * 0.28))
        p.drawLine(QPointF(s * 0.20, s * 0.50), QPointF(s * 0.68, s * 0.50))
        p.drawLine(QPointF(s * 0.20, s * 0.72), QPointF(s * 0.54, s * 0.72))

    elif name == "refresh":
        p.drawArc(QRectF(s * 0.20, s * 0.20, s * 0.60, s * 0.60), 35 * 16, 290 * 16)
        p.drawLine(QPointF(s * 0.68, s * 0.18), QPointF(s * 0.78, s * 0.30))
        p.drawLine(QPointF(s * 0.78, s * 0.30), QPointF(s * 0.62, s * 0.34))

    elif name == "folder":
        path = QPainterPath()
        path.moveTo(s * 0.16, s * 0.32)
        path.lineTo(s * 0.16, s * 0.76)
        path.lineTo(s * 0.84, s * 0.76)
        path.lineTo(s * 0.84, s * 0.34)
        path.lineTo(s * 0.48, s * 0.34)
        path.lineTo(s * 0.40, s * 0.24)
        path.lineTo(s * 0.16, s * 0.24)
        path.closeSubpath()
        p.drawPath(path)

    elif name == "tray":
        p.drawRoundedRect(QRectF(s * 0.18, s * 0.20, s * 0.64, s * 0.58), s * 0.08, s * 0.08)
        p.drawLine(QPointF(s * 0.34, s * 0.62), QPointF(s * 0.66, s * 0.62))

    elif name == "tag":
        path = QPainterPath()
        path.moveTo(s * 0.22, s * 0.22)
        path.lineTo(s * 0.52, s * 0.22)
        path.lineTo(s * 0.82, s * 0.52)
        path.lineTo(s * 0.52, s * 0.82)
        path.lineTo(s * 0.22, s * 0.52)
        path.closeSubpath()
        p.drawPath(path)
        p.setBrush(QBrush(c))
        p.drawEllipse(QPointF(s * 0.36, s * 0.36), s * 0.05, s * 0.05)

    elif name == "download":
        p.drawLine(QPointF(s * 0.50, s * 0.18), QPointF(s * 0.50, s * 0.64))
        p.drawLine(QPointF(s * 0.32, s * 0.48), QPointF(s * 0.50, s * 0.66))
        p.drawLine(QPointF(s * 0.68, s * 0.48), QPointF(s * 0.50, s * 0.66))
        p.drawLine(QPointF(s * 0.22, s * 0.78), QPointF(s * 0.78, s * 0.78))

    elif name == "stop":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(c))
        p.drawRoundedRect(QRectF(s * 0.26, s * 0.26, s * 0.48, s * 0.48), s * 0.08, s * 0.08)

    elif name == "save":
        p.drawRoundedRect(QRectF(s * 0.20, s * 0.20, s * 0.60, s * 0.60), s * 0.08, s * 0.08)
        p.drawLine(QPointF(s * 0.34, s * 0.52), QPointF(s * 0.46, s * 0.64))
        p.drawLine(QPointF(s * 0.46, s * 0.64), QPointF(s * 0.68, s * 0.38))

    elif name == "plug":
        p.drawEllipse(QRectF(s * 0.22, s * 0.22, s * 0.56, s * 0.56))
        p.drawLine(QPointF(s * 0.38, s * 0.50), QPointF(s * 0.48, s * 0.60))
        p.drawLine(QPointF(s * 0.48, s * 0.60), QPointF(s * 0.66, s * 0.40))

    elif name == "clean":
        p.drawLine(QPointF(s * 0.50, s * 0.16), QPointF(s * 0.50, s * 0.84))
        p.drawLine(QPointF(s * 0.16, s * 0.50), QPointF(s * 0.84, s * 0.50))
        p.drawLine(QPointF(s * 0.28, s * 0.28), QPointF(s * 0.72, s * 0.72))
        p.drawLine(QPointF(s * 0.72, s * 0.28), QPointF(s * 0.28, s * 0.72))

    elif name == "locate":
        p.drawEllipse(QRectF(s * 0.24, s * 0.24, s * 0.52, s * 0.52))
        p.drawLine(QPointF(s * 0.50, s * 0.12), QPointF(s * 0.50, s * 0.26))
        p.drawLine(QPointF(s * 0.50, s * 0.74), QPointF(s * 0.50, s * 0.88))
        p.drawLine(QPointF(s * 0.12, s * 0.50), QPointF(s * 0.26, s * 0.50))
        p.drawLine(QPointF(s * 0.74, s * 0.50), QPointF(s * 0.88, s * 0.50))

    elif name == "win_min":
        p.drawLine(QPointF(s * 0.24, s * 0.52), QPointF(s * 0.76, s * 0.52))

    elif name == "win_max":
        p.drawRoundedRect(QRectF(s * 0.24, s * 0.24, s * 0.52, s * 0.52), s * 0.05, s * 0.05)

    elif name == "win_restore":
        p.drawRoundedRect(QRectF(s * 0.22, s * 0.34, s * 0.44, s * 0.44), s * 0.04, s * 0.04)
        path = QPainterPath()
        path.moveTo(s * 0.34, s * 0.34)
        path.lineTo(s * 0.34, s * 0.24)
        path.lineTo(s * 0.76, s * 0.24)
        path.lineTo(s * 0.76, s * 0.66)
        path.lineTo(s * 0.66, s * 0.66)
        p.drawPath(path)

    elif name == "win_close":
        p.drawLine(QPointF(s * 0.26, s * 0.26), QPointF(s * 0.74, s * 0.74))
        p.drawLine(QPointF(s * 0.74, s * 0.26), QPointF(s * 0.26, s * 0.74))

    elif name == "spark":
        # 四角星芒（每日推荐专用）
        path = QPainterPath()
        path.moveTo(s * 0.50, s * 0.14)
        path.quadTo(s * 0.52, s * 0.48, s * 0.86, s * 0.50)
        path.quadTo(s * 0.52, s * 0.52, s * 0.50, s * 0.86)
        path.quadTo(s * 0.48, s * 0.52, s * 0.14, s * 0.50)
        path.quadTo(s * 0.48, s * 0.48, s * 0.50, s * 0.14)
        path.closeSubpath()
        p.drawPath(path)
        p.setBrush(QBrush(c))
        p.drawEllipse(QPointF(s * 0.78, s * 0.22), s * 0.045, s * 0.045)

    elif name == "heart":
        path = QPainterPath()
        path.moveTo(s * 0.50, s * 0.80)
        path.cubicTo(s * 0.16, s * 0.58, s * 0.14, s * 0.30, s * 0.33, s * 0.24)
        path.cubicTo(s * 0.43, s * 0.21, s * 0.50, s * 0.31, s * 0.50, s * 0.35)
        path.cubicTo(s * 0.50, s * 0.31, s * 0.57, s * 0.21, s * 0.67, s * 0.24)
        path.cubicTo(s * 0.86, s * 0.30, s * 0.84, s * 0.58, s * 0.50, s * 0.80)
        p.drawPath(path)

    elif name == "heart_filled":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(c))
        path = QPainterPath()
        path.moveTo(s * 0.50, s * 0.82)
        path.cubicTo(s * 0.14, s * 0.59, s * 0.12, s * 0.28, s * 0.33, s * 0.22)
        path.cubicTo(s * 0.43, s * 0.19, s * 0.50, s * 0.29, s * 0.50, s * 0.34)
        path.cubicTo(s * 0.50, s * 0.29, s * 0.57, s * 0.19, s * 0.67, s * 0.22)
        path.cubicTo(s * 0.88, s * 0.28, s * 0.86, s * 0.59, s * 0.50, s * 0.82)
        p.drawPath(path)

    elif name == "dislike":
        p.drawEllipse(QRectF(s * 0.18, s * 0.18, s * 0.64, s * 0.64))
        p.drawLine(QPointF(s * 0.32, s * 0.32), QPointF(s * 0.68, s * 0.68))

    elif name == "update":
        p.drawArc(QRectF(s * 0.18, s * 0.18, s * 0.64, s * 0.64), 45 * 16, 275 * 16)
        p.drawLine(QPointF(s * 0.72, s * 0.20), QPointF(s * 0.82, s * 0.32))
        p.drawLine(QPointF(s * 0.82, s * 0.32), QPointF(s * 0.66, s * 0.34))
        p.drawLine(QPointF(s * 0.50, s * 0.36), QPointF(s * 0.50, s * 0.64))
        p.drawLine(QPointF(s * 0.39, s * 0.53), QPointF(s * 0.50, s * 0.65))
        p.drawLine(QPointF(s * 0.61, s * 0.53), QPointF(s * 0.50, s * 0.65))

    p.end()
    return QIcon(pix)


def build_app_stylesheet():
    """生成应用全局 QSS，并自动准备勾选框白色对勾图标确保选中态清晰"""
    import os
    import app_paths
    asset_dir = app_paths.get_data_dir()
    os.makedirs(asset_dir, exist_ok=True)
    chk_path = os.path.join(asset_dir, "checkbox_tick.png")
    try:
        pix = QPixmap(24, 24)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor("#ffffff"), 2.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.drawLine(QPointF(5.5, 12.5), QPointF(10.0, 17.0))
        p.drawLine(QPointF(10.0, 17.0), QPointF(18.5, 7.5))
        p.end()
        pix.save(chk_path, "PNG")
        chk_url = chk_path.replace("\\", "/")
        chk_rule = f"image: url({chk_url});"
    except Exception:
        chk_rule = ""

    return APP_STYLESHEET.replace("/*CHECK_TICK*/", chk_rule)


APP_STYLESHEET = """
/* ==================== 全局基底 ==================== */
QMainWindow {
    background-color: #0d0f14;
}
QWidget {
    color: #e2e8f0;
    font-family: 'Microsoft YaHei UI', 'Microsoft YaHei', 'PingFang SC', sans-serif;
    font-size: 13px;
}

/* ==================== 无边框一体暗黑顶栏 ==================== */
QFrame#CustomTitleBar {
    background-color: #0e1017;
    border-bottom: 1px solid #191d28;
}
QPushButton[winbtn="true"] {
    background-color: transparent;
    border: none;
    border-radius: 0px;
    padding: 0px;
}
QPushButton[winbtn="true"]:hover {
    background-color: #1f2433;
}
QPushButton[winbtn="close"] {
    background-color: transparent;
    border: none;
    border-radius: 0px;
    padding: 0px;
}
QPushButton[winbtn="close"]:hover {
    background-color: #dc2626;
}

/* ==================== 左侧导航栏 ==================== */
QFrame#Sidebar {
    background-color: #12151e;
    border-right: 1px solid #1e2330;
}
QPushButton[nav="true"] {
    background-color: transparent;
    color: #94a3b8;
    border: none;
    border-radius: 8px;
    padding: 10px 14px;
    text-align: left;
    font-size: 13px;
    font-weight: 600;
}
QPushButton[nav="true"]:hover {
    background-color: #1a1f2c;
    color: #f1f5f9;
}
QPushButton[nav="true"][active="true"] {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #14324a, stop:1 #1a2438);
    color: #38bdf8;
    border-left: 3px solid #38bdf8;
}

/* ==================== 隔离卡片容器（不污染子控件） ==================== */
QFrame[card="true"] {
    background-color: #151822;
    border: 1px solid #222736;
    border-radius: 10px;
}
QFrame#LyricDrawer {
    background-color: #12151e;
    border-left: 1px solid #1e2330;
}
QFrame#PlayerDock {
    background-color: #131620;
    border-top: 1px solid #222736;
}

/* ==================== 按钮层级体系（克制统一） ==================== */
QPushButton {
    background-color: #1e2330;
    color: #e2e8f0;
    border: 1px solid #2c3345;
    border-radius: 7px;
    padding: 7px 14px;
    font-weight: 600;
    font-size: 13px;
}
QPushButton:hover {
    background-color: #272d3d;
    border-color: #3b445c;
    color: #ffffff;
}
QPushButton:pressed {
    background-color: #191d28;
}
QPushButton:disabled {
    background-color: #171a24;
    color: #4b5563;
    border-color: #1f2330;
}

/* 主强调按钮（青蓝） */
QPushButton[variant="primary"] {
    background-color: #0284c7;
    color: #ffffff;
    border: 1px solid #0ea5e9;
}
QPushButton[variant="primary"]:hover {
    background-color: #0369a1;
}
QPushButton[variant="primary"]:pressed {
    background-color: #075985;
}

/* 正向确认/同步按钮（翡翠绿） */
QPushButton[variant="success"] {
    background-color: #0f766e;
    color: #ffffff;
    border: 1px solid #14b8a6;
}
QPushButton[variant="success"]:hover {
    background-color: #115e59;
}

/* 危险删歌按钮（柔和暗红，悬停亮红） */
QPushButton[variant="danger"] {
    background-color: #2c151a;
    color: #fca5a5;
    border: 1px solid #7f1d1d;
}
QPushButton[variant="danger"]:hover {
    background-color: #dc2626;
    color: #ffffff;
    border-color: #ef4444;
}

/* 醒目快捷删歌按钮（底部播放栏专用） */
QPushButton[variant="danger_solid"] {
    background-color: #b91c1c;
    color: #ffffff;
    border: 1px solid #dc2626;
}
QPushButton[variant="danger_solid"]:hover {
    background-color: #dc2626;
}
QPushButton[variant="danger_solid"]:disabled {
    background-color: #1b1e28;
    color: #475569;
    border-color: #232836;
}

/* 幽灵轻量图标按钮 */
QPushButton[variant="ghost"] {
    background-color: transparent;
    color: #94a3b8;
    border: none;
    padding: 5px 8px;
}
QPushButton[variant="ghost"]:hover {
    background-color: #1e2330;
    color: #f8fafc;
}
QPushButton[variant="ghost"][active="true"] {
    color: #38bdf8;
    background-color: #162a3d;
}

/* 警示徽章按钮（清理冗余） */
QPushButton[variant="warning"] {
    background-color: #2b2112;
    color: #fbbf24;
    border: 1px solid #78350f;
    padding: 5px 10px;
    font-size: 12px;
}
QPushButton[variant="warning"]:hover {
    background-color: #92400e;
    color: #ffffff;
}

/* ==================== 输入框与下拉框 ==================== */
QLineEdit {
    background-color: #151923;
    border: 1px solid #272d3d;
    border-radius: 8px;
    padding: 8px 12px;
    color: #f8fafc;
    font-size: 13px;
    selection-background-color: #0284c7;
}
QLineEdit:focus {
    border: 1px solid #38bdf8;
    background-color: #171c28;
}
QComboBox {
    background-color: #151923;
    border: 1px solid #272d3d;
    border-radius: 8px;
    padding: 7px 12px;
    color: #f8fafc;
}
QComboBox:hover {
    border-color: #3b445c;
}
QComboBox::drop-down {
    border: none;
    width: 26px;
}
QComboBox QAbstractItemView {
    background-color: #181c27;
    color: #f8fafc;
    border: 1px solid #2c3345;
    selection-background-color: #14324a;
    selection-color: #38bdf8;
    outline: 0;
}

/* ==================== 定制暗黑复选框 ==================== */
QCheckBox {
    color: #cbd5e1;
    font-size: 13px;
    spacing: 8px;
    background: transparent;
}
QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1.5px solid #475569;
    background-color: #151923;
}
QCheckBox::indicator:hover {
    border-color: #38bdf8;
}
QCheckBox::indicator:checked {
    background-color: #0284c7;
    border-color: #38bdf8;
    /*CHECK_TICK*/
}

/* ==================== 现代无网格线曲库表格 ==================== */
QTableWidget {
    background-color: #11141c;
    alternate-background-color: #141822;
    border: 1px solid #1e2330;
    border-radius: 10px;
    color: #e2e8f0;
    gridline-color: transparent;
    outline: 0;
    selection-background-color: #16304a;
    selection-color: #ffffff;
}
QTableWidget::item {
    padding: 4px 10px;
    border: none;
}
QTableWidget::item:hover {
    background-color: #1b2233;
}
QTableWidget::item:selected {
    background-color: #16304a;
    color: #ffffff;
}
QHeaderView {
    background-color: #151923;
    border: none;
}
QHeaderView::section {
    background-color: #151923;
    color: #64748b;
    padding: 8px 10px;
    border: none;
    border-bottom: 1px solid #1f2536;
    font-weight: 600;
    font-size: 12px;
    text-align: left;
}
QTableCornerButton::section {
    background-color: #151923;
    border: none;
}

/* ==================== 进度条与日志框 ==================== */
QProgressBar {
    border: none;
    border-radius: 4px;
    background-color: #1e2330;
    text-align: center;
    color: #cbd5e1;
    font-size: 11px;
}
QProgressBar::chunk {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0284c7, stop:1 #38bdf8);
    border-radius: 4px;
}
QTextEdit {
    background-color: #0e1118;
    border: 1px solid #1e2330;
    border-radius: 8px;
    color: #94a3b8;
    padding: 8px;
    font-family: 'Consolas', 'Microsoft YaHei UI', monospace;
    font-size: 12px;
}

/* ==================== 歌词列表 ==================== */
QListWidget#LyricList {
    background-color: transparent;
    border: none;
    outline: 0;
}
QListWidget#LyricList::item {
    padding: 7px 10px;
    border-radius: 6px;
}
QListWidget#LyricList::item:hover {
    background-color: #1a1f2c;
}

/* ==================== 细暗黑滚动条 ==================== */
QScrollBar:vertical {
    background: transparent;
    width: 8px;
    margin: 4px 1px 4px 1px;
}
QScrollBar::handle:vertical {
    background: #2b3245;
    min-height: 36px;
    border-radius: 4px;
}
QScrollBar::handle:vertical:hover {
    background: #424c66;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
    height: 0px;
}
QScrollBar:horizontal {
    background: transparent;
    height: 8px;
    margin: 1px 4px 1px 4px;
}
QScrollBar::handle:horizontal {
    background: #2b3245;
    min-width: 36px;
    border-radius: 4px;
}
QScrollBar::handle:horizontal:hover {
    background: #424c66;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {
    background: transparent;
    width: 0px;
}

/* ==================== 滑块（进度/音量） ==================== */
QSlider::groove:horizontal {
    height: 4px;
    background: #282e3f;
    border-radius: 2px;
}
QSlider::sub-page:horizontal {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0284c7, stop:1 #38bdf8);
    border-radius: 2px;
}
QSlider::handle:horizontal {
    background: #f8fafc;
    width: 12px;
    height: 12px;
    margin: -4px 0;
    border-radius: 6px;
}
QSlider::handle:horizontal:hover {
    background: #38bdf8;
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 7px;
}

/* ==================== 右键菜单与弹窗 ==================== */
QMenu {
    background-color: #181c27;
    border: 1px solid #2c3345;
    border-radius: 8px;
    padding: 5px;
    color: #e2e8f0;
}
QMenu::item {
    padding: 7px 20px;
    border-radius: 5px;
}
QMenu::item:selected {
    background-color: #14324a;
    color: #38bdf8;
}
QMenu::separator {
    height: 1px;
    background: #252b3b;
    margin: 4px 8px;
}
QMessageBox {
    background-color: #151822;
}
"""

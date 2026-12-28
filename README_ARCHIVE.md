# 车载音乐管家 (Car Music Manager) — 项目归档说明

> 当前版本：**v2.2** · 归档日期：2026-12-02 · 项目类型：自研 Windows 桌面应用

---

## 一、项目基本信息

| 字段 | 内容 |
| :--- | :--- |
| **项目名称** | 车载音乐管家（Car Music Manager） |
| **项目类型** | 自研 |
| **项目状态** | 已完成 / 日常使用中 |
| **当前版本** | v2.2（无边框深空暗黑播放器版） |
| **源码目录** | `C:\Users\Administrator\Documents\antigravity\car-music-sync-tool\20261120_153500` |
| **成品程序** | `C:\Users\Administrator\Desktop\车载音乐管家.exe`（约 52 MB，独立单文件无黑框） |
| **本地曲库** | `C:\Users\Administrator\Music\MP3`（当前约 1,210 首高品质 MP3 / 11.11 GB） |
| **本机配置** | `C:\Users\Administrator\AppData\Roaming\CarMusicManager\config.json` |
| **云端目录** | `43.180.203.248` → `/www/wwwroot/music`（SSH/SFTP，密码已脱敏存本机配置） |

---

## 二、项目背景与核心目标

为解决日常上班听歌、随手淘汰不好听曲目、持续扩充个人曲库以及同步到车载大屏 / 车载 U 盘的需求，自研的一款集 **本地沉浸听歌、顺手删歌联动云端、多源搜歌试听下载、ID3 标签双嵌、车载 U 盘增量制作** 于一体的 Windows 桌面软件。

---

## 三、技术栈与模块架构

- **开发语言与框架**：Python 3.12 + PyQt6（`QtWidgets` / `QtMultimedia` / `QtNetwork`）
- **核心依赖**：`mutagen`（ID3v2.3 封面/歌词写入与时长校验）、`paramiko`（SSH/SFTP 云端同步）、`psutil` + `pywin32`（U 盘识别）、`Pillow`（图标处理）、`PyInstaller`（单文件打包）

| 模块文件 | 核心职责 |
| :--- | :--- |
| `app_gui.py` | 主程序入口、无边框 Win11 圆角窗口、左侧导航 + 四大功能页、单实例防多开、5 秒删歌撤销条、串行持久化云端队列、托盘常驻 |
| `player_bar.py` | 底部常驻内置播放器（`QMediaPlayer` + FFmpeg 后端）、右侧沉浸大封面与多行同步滚动 LRC 歌词抽屉、在线流式试听、插队下一首 |
| `ui_theme.py` | 深空暗黑座舱 QSS 设计系统、2x HiDPI 抗锯齿自绘矢量图标库、定制暗黑滚动条与勾选框 |
| `music_api.py` | 酷我/网易云多源搜歌、在线试听解析、HEAD + `mutagen` 真实时长防 VIP 试听拦截、软回收站删除与原位撤销恢复、重复曲目组检测、原子写 `playlist.json` |
| `server_sync.py` | SSH/SFTP 连接测试、新歌单曲原子上云（MP3 + 封面 + 歌词 + `playlist.json`）、删歌同步删远端、以本地为准的一键镜像对齐 |
| `usb_manager.py` | 移动 U 盘检测（FAT32/exFAT/NTFS 提示）、基于有效清单的增量差异扫描、磁盘空间校验、`CarMusic/` 子目录同步、按字节线性进度 |
| `id3_helper.py` | 标准 ID3v2.3（UTF-16）`APIC` 封面与 `USLT` 歌词内嵌、批量为存量曲库补写车机标签 |
| `hotkey_manager.py` | Windows 原生 `RegisterHotKey` 系统级全局快捷键（缩进托盘亦可盲操） |
| `app_icon.ico / .png` | 暗黑黑胶 + 青紫霓虹音符多分辨率透明圆角图标 |

---

## 四、核心功能清单

1. **日常听歌与沉浸歌词**
   - 无边框一体暗黑界面（支持 Win11 原生圆角、拖拽分屏、双击最大化、八向缩放与窗口位置记忆）。
   - 右侧可收起沉浸歌词面板（圆角大封面 + 多行同步滚动高亮 LRC 歌词，双击歌词行直接跳转进度）。
   - 支持随机（带历史栈可回退上一首）/ 列表循环 / 单曲循环；自动记住最后播放歌曲，下次启动居中定位预加载。
   - 音频设备热插拔自动跟随（切换蓝牙耳机 / 扬声器无缝出声）；单实例防多开，双击图标直接唤醒托盘窗口。

2. **上班顺手筛歌与防误删保护**
   - 一键 **「删这首并切下一首」**（支持「极速免确认」），安全释放 Windows 文件锁后无缝切播下一首。
   - **本地软回收站 + 5 秒撤销条**：删歌先移入 `.trash/`，5 秒内点「撤销恢复」原位还原且不触碰服务器；倒计时结束自动入队同步删除服务器对应文件（超过 3 天的历史回收文件自动清理）。
   - **一键筛重复**：自动识别同歌名同歌手的重复版本（如原版与 Live 版）相邻归组对比；支持点击表头排序与丰富右键菜单（立即播放、下一首插队、打开文件夹、复制歌名、删除）。

3. **多源搜歌、试听与下载上云**
   - 酷我 / 网易云多源检索，支持先「在线试听」再勾选下载，自动过滤 VIP 拦截提示音与试听残缺片段。
   - 下载自动匹配 500×500 封面与 LRC 歌词，内嵌 ID3v2.3 标签，并自动进入后台队列上传至服务器。

4. **云端同步与车载 U 盘制作**
   - 串行云端队列自动持久化到 `%APPDATA%\CarMusicManager\pending_cloud_tasks.json`（不含密码），断网失败任务下次启动自动续传，并支持一键镜像对齐服务器。
   - 插入 U 盘自动增量比对有效曲目，默认同步至 `CarMusic/` 子目录，兼顾新老车机读取。

---

## 五、快捷键速查

| 作用范围 | 快捷键 | 功能 |
| :--- | :--- | :--- |
| 系统全局（缩进托盘有效） | `Ctrl + Alt + Space` | 播放 / 暂停 |
| 系统全局（缩进托盘有效） | `Ctrl + Alt + Right` / `Left` | 下一首 / 上一首 |
| 系统全局（缩进托盘有效） | `Ctrl + Alt + Backspace` | 删除当前歌曲并切下一首（带 5 秒撤销） |
| 窗口前台 | `Space`（非输入态） | 播放 / 暂停 |
| 窗口前台 | `Ctrl + Delete` | 删除当前歌曲并切下一首 |
| 窗口前台 | `Ctrl + Right` / `Left` | 下一首 / 上一首 |

---

## 六、打包与维护命令

```powershell
# 1. 进入源码目录
Set-Location "C:\Users\Administrator\Documents\antigravity\car-music-sync-tool\20261120_153500"

# 2. 打包单文件无黑框 EXE（内置图标与资源）
& "C:\Users\Administrator\AppData\Local\Programs\Python\Python312\python.exe" -m PyInstaller `
  --noconsole --onefile --clean `
  --icon app_icon.ico `
  --add-data "app_icon.ico;." `
  --add-data "app_icon.png;." `
  --name "车载音乐管家" app_gui.py

# 3. 覆盖更新桌面程序（先关闭正在运行的旧实例）
Copy-Item ".\dist\车载音乐管家.exe" "C:\Users\Administrator\Desktop\车载音乐管家.exe" -Force
```

---

## 七、关键排障与踩坑记录（归档备忘）

1. **PyInstaller `--onefile` 播放无声**：`pyi_rth_pyqt6.py` 未将 `_MEIPASS\PyQt6\Qt6\bin` 加入 DLL 搜索路径导致 `ffmpegmediaplugin.dll` 静默加载失败。已在 `app_gui.py` 启动最顶部预加载 `avutil/swresample/swscale/avcodec/avformat` 并强制 `QT_MEDIA_BACKEND=ffmpeg` 解决。
2. **千行曲库刷新卡死未响应**：`QTableWidget` 列头设为 `ResizeToContents` 时对可见表格批量 `setItem` 会触发 $O(N^2)$ 排版重算。已改用 `Fixed / Interactive` 固定列宽，1,200+ 曲目刷新耗时降至约 70ms。
3. **Windows 删当前播放歌曲报 `WinError 32`**：删除前必须先 `player.stop(); player.setSource(QUrl()); processEvents()` 释放句柄，并配合短重试与回滚保护确保本地与服务器状态一致。
4. **Linux 服务器文件名超 255 字节**：下载阶段自动截断超长歌手/歌名，避免同步到 Linux ext4 文件系统时报 `OSError: Bad message`。

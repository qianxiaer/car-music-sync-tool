# 车载音乐管家 (Car Music Manager)

集本地听歌、顺手筛歌、多源搜歌下载、云端同步与车载 U 盘增量制作于一体的 Windows 桌面应用。日常上班听歌时随手淘汰不好听的曲目，持续扩充个人曲库，并同步到服务器与车载 U 盘。

## 功能

- **本地播放**：无边框深空暗黑界面（Win11 原生圆角、窗口位置记忆），沉浸歌词面板（大封面 + 同步滚动 LRC，双击歌词行跳转），随机（带历史栈）/ 列表循环 / 单曲循环，记住上次播放位置，音频设备热插拔自动跟随，单实例防多开、托盘常驻。
- **顺手筛歌**：一键「删这首并切下一首」，本地软回收站 + 5 秒撤销条，倒计时结束自动同步删除服务器文件；一键筛重复曲目相邻归组对比。
- **多源搜歌下载**：QQ 音乐（可填个人会员 Cookie 解锁高品质）、酷我、网易云、B 站公开音频多源检索，先在线试听再勾选下载，自动过滤 VIP 拦截提示音与残缺片段；下载自动匹配封面与歌词、内嵌 ID3v2.3 标签。
- **每日推荐**：按本地曲库高频歌手口味画像混合榜单生成推荐，剔除已有与黑名单歌曲，支持当日缓存与「换一批」。
- **云端同步**：SSH/SFTP 原子上传新歌（MP3 + 封面 + 歌词 + `playlist.json`）、删歌同步删远端、以本地为准一键镜像对齐；云端队列持久化，断网任务下次启动自动续传。服务器地址与凭据在应用设置里填写，存本机配置，不写死在代码里。
- **车载 U 盘制作**：插入 U 盘自动增量比对有效曲目，同步至 `CarMusic/` 子目录，含磁盘空间校验与进度显示。
- **任务栏迷你播放条**：贴合 Win11 任务栏左下角，无焦点悬浮，展示封面、歌名、同步歌词与播放控制，适配任务栏主题与全屏避让。
- **全局快捷键**：`Ctrl+Alt+Space` 播放/暂停，`Ctrl+Alt+Right/Left` 下一首/上一首，`Ctrl+Alt+Backspace` 删除当前歌曲并切下一首（缩进托盘亦有效）。

## 技术栈

- Python 3.12 + PyQt6（QtWidgets / QtMultimedia / QtNetwork）
- `mutagen`（ID3v2.3 封面/歌词写入）、`paramiko`（SSH/SFTP 同步）、`psutil` + `pywin32`（U 盘识别）、`Pillow`（图标处理）
- PyInstaller 打包为单文件 EXE

## 运行与打包

```powershell
pip install PyQt6 mutagen paramiko psutil pywin32 Pillow
python app_gui.py
```

打包单文件无黑框 EXE（需图标文件，见下方迁移说明）：

```powershell
python -m PyInstaller --noconsole --onefile --clean `
  --icon app_icon.ico `
  --add-data "app_icon.ico;." `
  --add-data "app_icon.png;." `
  --name "车载音乐管家" app_gui.py
```

仓库内另有 `车载音乐管家.spec` 可直接 `pyinstaller 车载音乐管家.spec`。

配置（曲库目录、服务器同步、QQ 音乐 Cookie 等）在应用内设置，存于用户目录 `CarMusicManager/config.json`；也支持便携模式（程序同目录放 `portable.flag` 或 `config.json`）与环境变量覆写，详见 `app_paths.py`。

## 目录结构

| 文件 | 职责 |
| :--- | :--- |
| `app_gui.py` | 主程序入口、主窗口与各功能页、云端队列、托盘常驻 |
| `player_bar.py` | 底部播放器、沉浸封面与同步歌词 |
| `taskbar_widget.py` | Win11 任务栏迷你播放条 |
| `ui_theme.py` | 深空暗黑 QSS 设计系统与自绘图标 |
| `music_sources.py` | 插件化多音源层（QQ / 酷我 / 网易云 / B 站） |
| `music_api.py` | 搜歌、试听解析、下载、软回收站、重复检测 |
| `daily_recommend.py` | 个性化每日推荐引擎 |
| `server_sync.py` | SSH/SFTP 云端同步与镜像对齐 |
| `usb_manager.py` | U 盘检测与增量同步 |
| `id3_helper.py` | ID3v2.3 封面/歌词内嵌 |
| `hotkey_manager.py` | Windows 全局快捷键 |
| `app_paths.py` | 路径与可写性管理（源码/打包/便携模式适配） |
| `README_ARCHIVE.md` | 项目归档说明与排障备忘 |

## 迁移说明（2026-12-28）

本仓库由自建 Gitea 迁移至 GitHub，为代码快照，完整提交历史保留在 Gitea 备份中。图标二进制文件（`app.ico`、`app_icon.ico`、`app_icon.png`）未随快照迁移，打包前需补回。

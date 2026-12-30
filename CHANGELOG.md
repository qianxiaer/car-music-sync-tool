# 更新日志 (Changelog)

## v3.0.0 (2026-12-30)

### 架构级重构（Rust + Tauri v2 + Vue 3）
- **全面迁移至 Rust + Tauri v2**：
  - 彻底摆脱 Python / PyQt6 / PyInstaller 打包体积与运行库依赖，单文件便携版与安装包由 Rust 原生编译产出。
  - 原生 Windows GUI 子系统（`windows_subsystem = "windows"`）+ 无边框一体暗黑顶栏 + 全程 `CREATE_NO_WINDOW` 子进程隔离。
- **纯 Rust 核心后端**：
  - **独立音频引擎**：基于 `rodio` + `symphonia` 在独立线程解码播放本地与在线试听音频，支持音频输出设备热插拔自动重建与删歌句柄即时释放。
  - **ID3v2.3 标签与曲库引擎**：基于 `id3` + `lofty` 写入 UTF-16 `APIC` 封面与 `USLT` 歌词；完全兼容既有 `config.json`、`playlist.json`、`.trash/` 软回收站（5 秒撤回）与重复检测。
  - **多源检索与扫码登录**：完整移植 QQ 音乐（含 QQ 音乐 App MQTT-over-WebSocket、手机 QQ、微信三端扫码一键登录）、酷我、网易云、B 站 4 大音源及每日推荐口味引擎。
  - **SSH/SFTP 云端同步与 U 盘制作**：使用纯 Rust `russh` + `russh-sftp` 实现原子上传、镜像对齐与断网持久化队列；Win32 原生可移动磁盘识别与 `CarMusic/` 增量拷贝。
  - **桌面集成与 GitHub 一键更新**：全局系统热键、Win11 任务栏悬浮迷你条、以及基于 GitHub Releases（`latest.json` + `SHA256` + PE `VS_FIXEDFILEINFO` 校验）的便携版替换回滚与安装包静默覆盖一键重启更新。

## v2.4.0 (2026-12-30)

- 原 Python 版新增检查更新、一键重启更新及双产物发版流水线设计（源码已归档于 `legacy-python-v2.3` 分支/标签）。

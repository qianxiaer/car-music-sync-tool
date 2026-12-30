# 更新日志 (Changelog)

## v2.4.0 (2026-12-30)

### 新增功能
- **自动检查更新与一键重启更新**：
  - 接入 GitHub Releases 自动更新系统（优先拉取免限流 `latest.json` 资产，支持 REST API 回退与 Windows 系统代理自动继承）。
  - 在左侧栏底部与系统托盘菜单新增「检查更新」入口，支持启动静默检查新版本并展示更新说明。
  - 下载更新包时自动校验文件大小、PE 可执行格式、`SHA256` 摘要与 Windows PE 版本号，校验通过后自动安全退出旧进程并无黑框重启进入新版本（支持便携单文件版自动替换回滚与 NSIS 安装版静默升级）。
  - 完善单实例锁与 `--wait-pid` 退出同步机制，杜绝一键重启更新时被防多开锁误拦截；支持取消下载防误重启及重启失败免重下重试。
- **云端双产物自动构建发版**：
  - 新增 GitHub Actions `windows-latest` 自动发版流水线，推送版本 Tag 自动产出便携单文件 EXE（`*-portable.exe`）与 Windows 安装包（`*-setup.exe`），附带 `SHA256SUMS.txt` 与 `latest.json`。
  - 补齐高分辨率应用图标资源（`app_icon.ico` / `app_icon.png`）及纯标准库图标生成脚本 `scripts/generate_app_icon.py`。

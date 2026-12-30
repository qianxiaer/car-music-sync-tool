# 车载音乐管家 (Car Music Manager)

集本地听歌、顺手筛歌、多源搜歌下载、云端同步与车载 U 盘增量制作于一体的 Windows 桌面应用（基于 **Rust + Tauri v2 + Vue 3** 构建）。

## 核心功能

- **本地播放与沉浸歌词**：无边框深空暗黑界面、独立 Rust 音频引擎（`rodio` + `symphonia`）、沉浸大封面与同步滚动 LRC 歌词（双击跳转、时间偏移微调固化）、随机（带历史栈）/ 列表循环 / 单曲循环、单实例防多开、托盘常驻后台听歌。
- **顺手筛歌与防误删**：一键「删这首并切下一首」，本地软回收站 `.trash/` + 5 秒撤销条，倒计时结束自动同步移除服务器文件；一键筛重复曲目归组对比；批量补写车机 ID3v2.3 封面与歌词。
- **多源搜歌下载**：QQ 音乐（支持 QQ 音乐 App / 手机 QQ / 微信扫码一键登录解锁 320k 与无损）、酷我、网易云、B 站音频多源检索，先在线试听再勾选下载，自动防 VIP 拦截片段与试听流。
- **每日推荐**：基于本地曲库高频歌手口味画像混合榜单生成推荐，自动避开库内已有与永久黑名单，支持当日缓存与「换一批」。
- **云端同步**：纯 Rust SSH/SFTP（`russh` + `russh-sftp`）原子上传新歌、删歌同步、一键镜像对齐与断网续传持久化队列。
- **车载 U 盘制作**：Win32 原生识别可移动 U 盘，增量比对有效曲目、封面、歌词与 `playlist.json`，支持 `CarMusic/` 子目录与磁盘空间校验。
- **任务栏迷你播放条**：贴合 Win11 任务栏左下角，无焦点悬浮、深浅主题自适应与全屏避让。
- **检查更新与一键重启**：内置对接 GitHub Releases 的静默/手动检查更新、SHA256 与 PE 版本校验，支持便携版原子替换回滚与安装版静默覆盖一键重启升级。

## 技术栈

- **后端**：Rust（Tauri v2、`rodio` / `symphonia`、`russh` / `russh-sftp`、`reqwest` (`rustls-tls` + `system-proxy`)、`tokio-tungstenite`、`id3` / `lofty`、`windows-sys`）
- **前端**：Vue 3 (`<script setup>`) + TypeScript + Tailwind CSS v4 + `@lucide/vue`

## 开发与校验

```powershell
npm install
npm run typecheck
npm run build
cargo test --manifest-path src-tauri/Cargo.toml
```

开发联调：

```powershell
npm run tauri dev
```

## 云端自动构建发版

推送版本 Tag（如 `v3.0.0`）时，[release.yml](.github/workflows/release.yml) 会在 `windows-latest` Runner 自动完成：
1. 类型检查、`cargo test` 与 `tauri build --bundles nsis`；
2. 同时输出 **单文件便携版**（`*-portable.exe`）与 **Windows 安装包**（`*-setup.exe`）；
3. 生成 `SHA256SUMS.txt`、`latest.json` 并发布至 GitHub Releases，完成匿名下载可达性校验。

> 注：重构前的 Python/PyQt6 历史源码已完整归档于 Git Tag `legacy-python-v2.3`。

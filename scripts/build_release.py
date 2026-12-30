#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
云端发版辅助脚本（纯标准库）：
1. check-version : 校验 Tag 与 app_updater.APP_VERSION 一致
2. gen-version-info : 生成 PyInstaller Windows PE VSVersionInfo 文件
3. verify-pe     : 校验打包后 exe 的 PE VS_FIXEDFILEINFO 版本号
4. gen-manifest  : 生成 SHA256SUMS.txt、latest.json 与当前版本 release_notes.md
"""
import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import app_updater  # noqa: E402


def _parse_numeric_tuple(tag: str) -> tuple[int, int, int, int]:
    maj, mino, pat, _, _ = app_updater.parse_version(tag)
    return (maj, mino, pat, 0)


def cmd_check_version(tag: str):
    norm_tag = app_updater.normalize_version_tag(tag)
    code_ver = app_updater.normalize_version_tag(app_updater.APP_VERSION)
    if norm_tag != code_ver:
        raise SystemExit(
            f"版本不一致：Git Tag={norm_tag}，但 app_updater.APP_VERSION={code_ver}"
        )
    print(f"Version check OK: {norm_tag}")


def cmd_gen_version_info(tag: str, out_path: str):
    ver_tuple = _parse_numeric_tuple(tag)
    ver_str = ".".join(str(x) for x in ver_tuple)
    short_str = f"{ver_tuple[0]}.{ver_tuple[1]}.{ver_tuple[2]}"
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    content = f"""# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={ver_tuple},
    prodvers={ver_tuple},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo(
      [
        StringTable(
          '080404B0',
          [
            StringStruct('CompanyName', 'qianxiaer'),
            StringStruct('FileDescription', '车载音乐管家 (Car Music Manager)'),
            StringStruct('FileVersion', '{ver_str}'),
            StringStruct('InternalName', 'CarMusicManager'),
            StringStruct('OriginalFilename', '车载音乐管家.exe'),
            StringStruct('ProductName', '车载音乐管家'),
            StringStruct('ProductVersion', '{short_str}'),
          ]
        )
      ]
    ),
    VarFileInfo([VarStruct('Translation', [2052, 1200])])
  ]
)
"""
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(content)
    print(f"Generated version_info: {out_path} ({ver_tuple})")


def cmd_verify_pe(exe_path: str, tag: str):
    expected = _parse_numeric_tuple(tag)[:3]
    actual = app_updater.read_pe_file_version(exe_path)
    if actual is None:
        raise SystemExit(f"未能从可执行文件读取 PE 版本信息：{exe_path}")
    if actual[:3] != expected:
        raise SystemExit(f"PE 版本不匹配：期望 {expected}，实际 {actual[:3]}")
    print(f"PE version verified OK: {exe_path} -> {actual}")


def extract_changelog_section(changelog_path: str, tag: str) -> str:
    if not changelog_path or not os.path.isfile(changelog_path):
        return ""
    with open(changelog_path, "r", encoding="utf-8") as f:
        text = f.read()

    norm_tag = app_updater.normalize_version_tag(tag)
    bare_tag = norm_tag.lstrip("vV")
    pattern = re.compile(
        rf"^##\s+\[?(?:v?{re.escape(bare_tag)})\]?.*$",
        re.MULTILINE | re.IGNORECASE,
    )
    m = pattern.search(text)
    if not m:
        return ""
    start = m.end()
    next_h2 = re.search(r"^##\s+", text[start:], re.MULTILINE)
    end = start + next_h2.start() if next_h2 else len(text)
    return text[start:end].strip()


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def cmd_gen_manifest(tag: str, repo: str, release_dir: str, changelog_path: str):
    norm_tag = app_updater.normalize_version_tag(tag)
    if not os.path.isdir(release_dir):
        raise SystemExit(f"发布目录不存在：{release_dir}")

    portable_name = f"car-music-sync-tool-{norm_tag}-windows-x64-portable.exe"
    installer_name = f"car-music-sync-tool-{norm_tag}-windows-x64-setup.exe"
    portable_path = os.path.join(release_dir, portable_name)
    installer_path = os.path.join(release_dir, installer_name)

    missing = [p for p in (portable_path, installer_path) if not os.path.isfile(p)]
    if missing:
        raise SystemExit(f"缺少必要发布产物：{missing}")

    notes = extract_changelog_section(changelog_path, norm_tag)
    if not notes:
        notes = f"车载音乐管家 {norm_tag} 正式发布，包含单文件便携版与 Windows 安装包双产物。"

    notes_path = os.path.join(release_dir, "release_notes.md")
    with open(notes_path, "w", encoding="utf-8") as f:
        f.write(notes + "\n")

    def _meta(path: str, fname: str) -> dict:
        return {
            "name": fname,
            "url": f"https://github.com/{repo}/releases/download/{norm_tag}/{fname}",
            "sha256": _sha256_file(path),
            "size": os.path.getsize(path),
        }

    p_meta = _meta(portable_path, portable_name)
    i_meta = _meta(installer_path, installer_name)

    sums_path = os.path.join(release_dir, "SHA256SUMS.txt")
    with open(sums_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(f"{p_meta['sha256']} *{p_meta['name']}\n")
        f.write(f"{i_meta['sha256']} *{i_meta['name']}\n")

    latest = {
        "app": app_updater.APP_NAME,
        "slug": app_updater.APP_SLUG,
        "tag_name": norm_tag,
        "version": norm_tag.lstrip("v"),
        "published_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "html_url": f"https://github.com/{repo}/releases/tag/{norm_tag}",
        "notes": notes,
        "assets": {
            "portable": p_meta,
            "installer": i_meta,
        },
    }
    latest_path = os.path.join(release_dir, "latest.json")
    with open(latest_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(latest, f, ensure_ascii=False, indent=2)
        f.write("\n")

    print(f"Generated manifest: {latest_path}")
    print(f"Generated checksums: {sums_path}")
    print(f"Generated notes: {notes_path}")


def main():
    parser = argparse.ArgumentParser(description="车载音乐管家云端发版辅助脚本")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_chk = sub.add_parser("check-version")
    p_chk.add_argument("--tag", required=True)

    p_ver = sub.add_parser("gen-version-info")
    p_ver.add_argument("--tag", required=True)
    p_ver.add_argument("--out", required=True)

    p_pe = sub.add_parser("verify-pe")
    p_pe.add_argument("--exe", required=True)
    p_pe.add_argument("--tag", required=True)

    p_man = sub.add_parser("gen-manifest")
    p_man.add_argument("--tag", required=True)
    p_man.add_argument("--repo", default=f"{app_updater.GITHUB_OWNER}/{app_updater.GITHUB_REPO}")
    p_man.add_argument("--release-dir", required=True)
    p_man.add_argument("--changelog", default=os.path.join(ROOT_DIR, "CHANGELOG.md"))

    args = parser.parse_args()
    if args.cmd == "check-version":
        cmd_check_version(args.tag)
    elif args.cmd == "gen-version-info":
        cmd_gen_version_info(args.tag, args.out)
    elif args.cmd == "verify-pe":
        cmd_verify_pe(args.exe, args.tag)
    elif args.cmd == "gen-manifest":
        cmd_gen_manifest(args.tag, args.repo, args.release_dir, args.changelog)


if __name__ == "__main__":
    main()

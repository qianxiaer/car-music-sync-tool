#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import hashlib
import http.server
import json
import os
import shutil
import socketserver
import sys
import tempfile
import threading
import unittest
import urllib.error

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import app_updater  # noqa: E402
from scripts import build_release  # noqa: E402


class _MockHttpHandler(http.server.BaseHTTPRequestHandler):
    routes = {}

    def log_message(self, format, *args):
        return

    def do_GET(self):
        entry = self.routes.get(self.path)
        if entry is None:
            self.send_response(404)
            self.end_headers()
            return
        status, headers, body = entry
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        # 分段写入以便测试进度与取消逻辑
        chunk_size = 64 * 1024
        for idx in range(0, len(body), chunk_size):
            try:
                self.wfile.write(body[idx : idx + chunk_size])
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                break


class TestAppUpdater(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="cmm_upd_test_")
        self._orig_data_dir_env = os.environ.get("CAR_MUSIC_DATA_DIR")
        os.environ["CAR_MUSIC_DATA_DIR"] = os.path.join(self.tmp_dir, "data")
        os.makedirs(os.environ["CAR_MUSIC_DATA_DIR"], exist_ok=True)

    def tearDown(self):
        if self._orig_data_dir_env is None:
            os.environ.pop("CAR_MUSIC_DATA_DIR", None)
        else:
            os.environ["CAR_MUSIC_DATA_DIR"] = self._orig_data_dir_env
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_version_parse_and_compare(self):
        self.assertTrue(app_updater.is_newer_version("v2.4.0", "v2.3"))
        self.assertTrue(app_updater.is_newer_version("2.4.1", "v2.4.0"))
        self.assertFalse(app_updater.is_newer_version("v2.4.0", "v2.4.0"))
        self.assertFalse(app_updater.is_newer_version("v2.4.0-beta.1", "v2.4.0"))
        self.assertTrue(app_updater.is_newer_version("v2.4.0", "v2.4.0-beta.1"))

    def test_error_chain_formatting(self):
        inner = OSError("连接超时")
        outer = urllib.error.URLError(inner)
        try:
            raise RuntimeError("检查更新失败") from outer
        except RuntimeError as e:
            msg = app_updater.format_error_chain(e)
        self.assertIn("检查更新失败", msg)
        self.assertIn("连接超时", msg)

    def test_wait_pid_parsing_and_self_guard(self):
        self.assertEqual(app_updater.parse_wait_pid_from_argv(["--wait-pid", "12345"]), 12345)
        self.assertEqual(app_updater.parse_wait_pid_from_argv(["--wait-pid=9876"]), 9876)
        self.assertEqual(app_updater.parse_wait_pid_from_argv(["--wait-pid", "bad"]), 0)
        self.assertTrue(app_updater.wait_for_parent_exit(0, timeout_sec=0.2))
        self.assertTrue(app_updater.wait_for_parent_exit(-5, timeout_sec=0.2))
        self.assertTrue(app_updater.wait_for_parent_exit(os.getpid(), timeout_sec=0.2))
        self.assertTrue(app_updater.wait_for_parent_exit(99999999, timeout_sec=0.2))

    def test_clean_subprocess_env(self):
        orig_mei = getattr(sys, "_MEIPASS", None)
        fake_mei = os.path.join(self.tmp_dir, "_MEI_FAKE")
        os.environ["_MEIPASS2"] = fake_mei
        os.environ["QT_PLUGIN_PATH"] = os.path.join(fake_mei, "PyQt6", "Qt6", "plugins")
        old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = fake_mei + os.pathsep + old_path
        sys._MEIPASS = fake_mei
        try:
            cleaned = app_updater.build_clean_subprocess_env()
            self.assertNotIn("_MEIPASS2", cleaned)
            self.assertNotIn("QT_PLUGIN_PATH", cleaned)
            self.assertNotIn(fake_mei, cleaned.get("PATH", "").split(os.pathsep))
        finally:
            os.environ.pop("_MEIPASS2", None)
            os.environ.pop("QT_PLUGIN_PATH", None)
            os.environ["PATH"] = old_path
            if orig_mei is None:
                delattr(sys, "_MEIPASS")
            else:
                sys._MEIPASS = orig_mei

    def test_verify_downloaded_asset(self):
        good_bin = b"MZ" + b"\x90" * 2048
        good_sha = hashlib.sha256(good_bin).hexdigest()
        good_path = os.path.join(self.tmp_dir, "good.exe")
        with open(good_path, "wb") as f:
            f.write(good_bin)

        ok, msg = app_updater.verify_downloaded_asset(
            good_path, expected_sha256=good_sha, expected_size=len(good_bin), min_size=1024
        )
        self.assertTrue(ok, msg)

        ok_bad_sha, _ = app_updater.verify_downloaded_asset(
            good_path, expected_sha256="0" * 64, expected_size=len(good_bin), min_size=1024
        )
        self.assertFalse(ok_bad_sha)

        bad_mz_path = os.path.join(self.tmp_dir, "not_pe.exe")
        with open(bad_mz_path, "wb") as f:
            f.write(b"NOPE" * 512)
        ok_bad_mz, _ = app_updater.verify_downloaded_asset(bad_mz_path, min_size=1024)
        self.assertFalse(ok_bad_mz)

    def test_mock_http_download_reuse_and_cancel(self):
        payload = b"MZ" + os.urandom(256 * 1024)
        sha = hashlib.sha256(payload).hexdigest()

        class Handler(_MockHttpHandler):
            routes = {
                "/pkg.exe": (200, {"Content-Type": "application/octet-stream"}, payload),
            }

        with socketserver.TCPServer(("127.0.0.1", 0), Handler) as httpd:
            port = httpd.server_address[1]
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            try:
                asset = app_updater.ReleaseAsset(
                    name="car-music-sync-tool-v2.5.0-windows-x64-portable.exe",
                    url=f"http://127.0.0.1:{port}/pkg.exe",
                    sha256=sha,
                    size=len(payload),
                )
                events = []
                out1 = app_updater.download_release_asset(
                    asset,
                    target_version="v2.5.0",
                    progress_cb=lambda d, tot, spd: events.append((d, tot)),
                    min_size=1024,
                )
                self.assertTrue(os.path.isfile(out1))
                self.assertEqual(app_updater.compute_sha256(out1), sha)
                self.assertTrue(len(events) >= 1)

                # 移除路由验证已校验缓存可直接复用（免重下）
                Handler.routes.clear()
                out2 = app_updater.download_release_asset(
                    asset, target_version="v2.5.0", min_size=1024
                )
                self.assertEqual(out1, out2)

                # 测试取消时清除 .part 临时文件
                Handler.routes["/cancel.exe"] = (
                    200,
                    {"Content-Type": "application/octet-stream"},
                    b"MZ" + b"\x00" * (256 * 1024),
                )
                cancel_asset = app_updater.ReleaseAsset(
                    name="cancel_pkg.exe",
                    url=f"http://127.0.0.1:{port}/cancel.exe",
                    sha256="",
                    size=256 * 1024 + 2,
                )
                with self.assertRaises(app_updater.UpdateCancelledError):
                    app_updater.download_release_asset(
                        cancel_asset,
                        target_version="v2.6.0",
                        is_cancelled=lambda: True,
                        min_size=1024,
                    )
                part_file = os.path.join(app_updater.get_update_cache_dir(), "v2.6.0", "cancel_pkg.exe.part")
                self.assertFalse(os.path.exists(part_file))

                # 测试 SHA256 不匹配自动删除 .part
                Handler.routes["/corrupt.exe"] = (
                    200,
                    {"Content-Type": "application/octet-stream"},
                    b"MZ" + b"\x11" * 4096,
                )
                bad_asset = app_updater.ReleaseAsset(
                    name="corrupt_pkg.exe",
                    url=f"http://127.0.0.1:{port}/corrupt.exe",
                    sha256="f" * 64,
                    size=4098,
                )
                with self.assertRaises(RuntimeError):
                    app_updater.download_release_asset(
                        bad_asset,
                        target_version="v2.6.0",
                        min_size=1024,
                    )
                bad_part = os.path.join(app_updater.get_update_cache_dir(), "v2.6.0", "corrupt_pkg.exe.part")
                self.assertFalse(os.path.exists(bad_part))
            finally:
                httpd.shutdown()

    def test_portable_apply_and_rollback(self):
        app_dir = os.path.join(self.tmp_dir, "app")
        os.makedirs(app_dir, exist_ok=True)
        cur_exe = os.path.join(app_dir, "app.exe")
        new_exe = os.path.join(self.tmp_dir, "new.exe")
        with open(cur_exe, "wb") as f:
            f.write(b"MZ_OLD_V1")
        with open(new_exe, "wb") as f:
            f.write(b"MZ_NEW_V2")

        # 1. 拉起失败必须回滚到旧版本内容
        def _fail_launch(_cmd, _cwd):
            raise OSError("模拟启动失败")

        ok_fail, err_fail = app_updater.apply_portable_update_and_launch(
            new_exe, current_exe=cur_exe, current_pid=4321, launch_fn=_fail_launch
        )
        self.assertFalse(ok_fail)
        self.assertIn("回滚", err_fail)
        with open(cur_exe, "rb") as f:
            self.assertEqual(f.read(), b"MZ_OLD_V1")

        # 2. 正常替换并传入 --wait-pid
        launched = []

        def _ok_launch(cmd, cwd):
            launched.append((cmd, cwd))

        ok_pass, err_pass = app_updater.apply_portable_update_and_launch(
            new_exe, current_exe=cur_exe, current_pid=4321, launch_fn=_ok_launch
        )
        self.assertTrue(ok_pass, err_pass)
        with open(cur_exe, "rb") as f:
            self.assertEqual(f.read(), b"MZ_NEW_V2")
        self.assertEqual(launched[0][0], [cur_exe, "--wait-pid", "4321"])

    def test_build_release_helpers(self):
        build_release.cmd_check_version(app_updater.APP_VERSION)
        ver_file = os.path.join(self.tmp_dir, "version_info.txt")
        build_release.cmd_gen_version_info(app_updater.APP_VERSION, ver_file)
        with open(ver_file, "r", encoding="utf-8") as f:
            txt = f.read()
        self.assertIn("VSVersionInfo", txt)
        self.assertIn("2, 4, 0, 0", txt)

        rel_dir = os.path.join(self.tmp_dir, "release")
        os.makedirs(rel_dir, exist_ok=True)
        tag = app_updater.APP_VERSION
        p_path = os.path.join(rel_dir, f"car-music-sync-tool-{tag}-windows-x64-portable.exe")
        i_path = os.path.join(rel_dir, f"car-music-sync-tool-{tag}-windows-x64-setup.exe")
        with open(p_path, "wb") as f:
            f.write(b"MZ" + b"P" * 2048)
        with open(i_path, "wb") as f:
            f.write(b"MZ" + b"I" * 4096)

        build_release.cmd_gen_manifest(
            tag=tag,
            repo="qianxiaer/car-music-sync-tool",
            release_dir=rel_dir,
            changelog_path=os.path.join(ROOT_DIR, "CHANGELOG.md"),
        )
        latest_json = os.path.join(rel_dir, "latest.json")
        sums_txt = os.path.join(rel_dir, "SHA256SUMS.txt")
        self.assertTrue(os.path.isfile(latest_json))
        self.assertTrue(os.path.isfile(sums_txt))
        with open(latest_json, "r", encoding="utf-8") as f:
            manifest = json.load(f)
        self.assertEqual(manifest["tag_name"], tag)
        self.assertEqual(manifest["assets"]["portable"]["size"], 2050)
        self.assertEqual(manifest["assets"]["installer"]["size"], 4098)


if __name__ == "__main__":
    unittest.main()

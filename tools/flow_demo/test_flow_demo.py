"""google_flow_demo 安全边界、原子落盘、错误基线与校验门禁单元测试（零网络、秒级可复用）。"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

import numpy as np
from PIL import Image

import google_flow_demo as gfd


class TestFlowDemoGuards(unittest.TestCase):
    def test_validate_urls_and_media_id(self) -> None:
        ok = gfd.validate_project_url("https://flow.google.com/project/00000000-0000-0000-0000-000000000001/?foo=1")
        self.assertEqual(ok, "https://flow.google.com/project/00000000-0000-0000-0000-000000000001")
        with self.assertRaises(ValueError):
            gfd.validate_project_url("https://example.com/project/abc")
        with self.assertRaises(ValueError):
            gfd.validate_project_url("https://flow.google.com/about")

        # login URL guard prevents CLI flag injection and arbitrary origin navigation
        self.assertEqual(gfd.validate_flow_entry_url("https://flow.google.com/"), "https://flow.google.com/")
        for bad in ("--remote-debugging-port=9222", "http://flow.google.com/", "file:///C:/Windows", "https://evil.com/"):
            with self.assertRaises(ValueError):
                gfd.validate_flow_entry_url(bad)

        # media_id guard prevents CSS selector injection
        self.assertEqual(gfd.validate_media_id("abc-123_XYZ"), "abc-123_XYZ")
        for bad_id in ("abc']", "a' OR '1'='1", ""):
            with self.assertRaises(ValueError):
                gfd.validate_media_id(bad_id)

    def test_profile_dir_rejects_git_repo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "my_repo"
            (repo / ".git").mkdir(parents=True)
            with self.assertRaises(RuntimeError):
                gfd.ensure_safe_profile_dir(repo / "profile")
            outside = Path(td) / "clean_profile"
            outside.mkdir()
            gfd.ensure_safe_profile_dir(outside)

    def test_resolve_safe_output_path_blocks_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "out"
            out_dir.mkdir()
            safe = gfd.resolve_safe_output_path(out_dir, "sub/01_wall.jpg")
            self.assertTrue(safe.is_relative_to(out_dir.resolve()))
            for bad in ("../escape.jpg", "..\\escape.jpg", r"C:\Windows\evil.jpg", "", "."):
                with self.assertRaises(ValueError):
                    gfd.resolve_safe_output_path(out_dir, bad)

    def test_preflight_batch_spec(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "out"
            spec_bad = {
                "items": [
                    {"id": "1", "title": "t1", "filename": "../evil.jpg", "prompt": "hi"},
                ]
            }
            with self.assertRaises(ValueError):
                gfd.preflight_batch_spec(spec_bad, out_dir)
            spec_dup = {
                "items": [
                    {"id": "1", "title": "t1", "filename": "a.jpg", "prompt": "hi"},
                    {"id": "2", "title": "t2", "filename": "a.jpg", "prompt": "hi2"},
                ]
            }
            with self.assertRaises(ValueError):
                gfd.preflight_batch_spec(spec_dup, out_dir)

    def test_normalizers_and_prompt_qualifier(self) -> None:
        self.assertEqual(gfd.normalize_ratio("21:9"), "21:9")
        self.assertEqual(gfd.normalize_download_tier("4k"), "4K")
        self.assertEqual(gfd.normalize_model("nano banana 3"), "Nano Banana 3")
        self.assertEqual(gfd.normalize_thinking("high"), "High")
        with self.assertRaises(ValueError):
            gfd.normalize_ratio("99:1")
        with self.assertRaises(ValueError):
            gfd.normalize_download_tier("16K")

        # ultra-wide only added for wide ratios >= 2.0
        p_wide = gfd.build_agent_prompt("snowy mountains", "21:9")
        self.assertIn("ultra-wide 21:9", p_wide)
        p_vert = gfd.build_agent_prompt("tall waterfall", "9:16")
        self.assertNotIn("ultra-wide", p_vert)
        self.assertTrue(p_vert.startswith("Generate 1 9:16 photograph:"))
        with self.assertRaises(ValueError):
            gfd.build_agent_prompt("   ", "21:9")

    def test_inspect_gates_including_vertical_relative_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # 1. Valid 4K 21:9
            p_ok = Path(td) / "ok_4k.jpg"
            rng = np.random.default_rng(42)
            arr = rng.integers(0, 255, size=(1680, 3920, 3), dtype=np.uint8)
            Image.fromarray(arr).save(p_ok, format="JPEG")
            insp = gfd.inspect_downloaded_image(p_ok, expected_tier="4K", expected_ratio="21:9")
            self.assertTrue(insp.passed_resolution)
            self.assertTrue(insp.passed_aspect)
            self.assertGreater(insp.sharpness_laplacian, 100.0)

            # 2. Vertical 1:4 must NOT pass 1:8 gate (relative error catches this!)
            p_v = Path(td) / "v_1x4.png"
            Image.new("RGB", (600, 2400), (20, 30, 40)).save(p_v)
            insp_v = gfd.inspect_downloaded_image(p_v, expected_tier="2K", expected_ratio="1:8")
            self.assertFalse(insp_v.passed_aspect)

            # 3. Valid 9:16 passes 9:16 gate, fails 2:3 gate
            p_916 = Path(td) / "v_9x16.png"
            Image.new("RGB", (1152, 2048), (20, 30, 40)).save(p_916)
            self.assertTrue(gfd.inspect_downloaded_image(p_916, "2K", "9:16").passed_aspect)
            self.assertFalse(gfd.inspect_downloaded_image(p_916, "2K", "2:3").passed_aspect)

    def test_finalize_staged_download_atomic_and_clean_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Case A: Staging file fails 4K resolution gate -> dest untouched & staging removed
            staging = root / ".flow_dl_bad.jpg"
            dest = root / "wall.png"
            Image.new("RGB", (1600, 686), (10, 20, 30)).save(staging, format="JPEG")
            with self.assertRaises(RuntimeError):
                gfd.finalize_staged_download(staging, dest, expected_tier="4K", expected_ratio="21:9")
            self.assertFalse(staging.exists())
            self.assertFalse(dest.exists())
            self.assertFalse(dest.with_suffix(".jpg").exists())

            # Case B: Valid 4K JPEG staged with .png dest -> atomically moved to .jpg, staging gone
            staging_ok = root / ".flow_dl_ok.tmp"
            Image.new("RGB", (4200, 1800), (40, 80, 120)).save(staging_ok, format="JPEG")
            insp = gfd.finalize_staged_download(staging_ok, dest, expected_tier="4K", expected_ratio="21:9")
            self.assertFalse(staging_ok.exists())
            self.assertEqual(Path(insp.path), dest.with_suffix(".jpg"))
            self.assertTrue(Path(insp.path).is_file())

    def test_evaluate_chat_error_retry_baseline(self) -> None:
        # Prior history already had 1 error -> no false trigger
        act, base, ret = gfd.evaluate_chat_error_retry(1, 1, 0, max_retries=1)
        self.assertEqual((act, base, ret), ("none", 1, 0))
        # New error appears -> triggers 1 retry and advances baseline to 2
        act, base, ret = gfd.evaluate_chat_error_retry(1, 2, 0, max_retries=1)
        self.assertEqual((act, base, ret), ("retry", 2, 1))
        # Next poll still sees same 2 errors -> does NOT falsely fail!
        act, base, ret = gfd.evaluate_chat_error_retry(base, 2, ret, max_retries=1)
        self.assertEqual((act, base, ret), ("none", 2, 1))
        # Another brand new error (count 3) after retry exhausted -> fails cleanly
        act, base, ret = gfd.evaluate_chat_error_retry(base, 3, ret, max_retries=1)
        self.assertEqual((act, base, ret), ("fail", 3, 1))

    def test_resolve_output_path_by_format(self) -> None:
        self.assertEqual(
            gfd.resolve_output_path_by_format(Path("out/pic.png"), "JPEG"),
            Path("out/pic.jpg"),
        )
        self.assertEqual(
            gfd.resolve_output_path_by_format(Path("out/pic.jpeg"), "JPEG"),
            Path("out/pic.jpeg"),
        )
        self.assertEqual(
            gfd.resolve_output_path_by_format(Path("out/pic.png"), "PNG"),
            Path("out/pic.png"),
        )


if __name__ == "__main__":
    unittest.main()

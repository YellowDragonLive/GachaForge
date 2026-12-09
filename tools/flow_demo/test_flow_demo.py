"""google_flow_demo 安全边界、原子落盘、并发认领与积分 RPC 解析单元测试（零网络、秒级可复用）。"""

from __future__ import annotations

import json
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

        self.assertEqual(gfd.validate_flow_entry_url("https://flow.google.com/"), "https://flow.google.com/")
        for bad in ("--remote-debugging-port=9222", "http://flow.google.com/", "file:///C:/Windows", "https://evil.com/"):
            with self.assertRaises(ValueError):
                gfd.validate_flow_entry_url(bad)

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
            spec_bad = {"items": [{"id": "1", "title": "t1", "filename": "../evil.jpg", "prompt": "hi"}]}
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
        self.assertEqual(gfd.normalize_thinking("medium"), "Medium")
        with self.assertRaises(ValueError):
            gfd.normalize_ratio("99:1")
        with self.assertRaises(ValueError):
            gfd.normalize_download_tier("16K")

        p_wide = gfd.build_agent_prompt("snowy mountains", "21:9")
        self.assertIn("ultra-wide 21:9", p_wide)
        p_vert = gfd.build_agent_prompt("tall waterfall", "9:16")
        self.assertNotIn("ultra-wide", p_vert)

    def test_inspect_gates_including_vertical_relative_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p_ok = Path(td) / "ok_4k.jpg"
            rng = np.random.default_rng(42)
            arr = rng.integers(0, 255, size=(1680, 3920, 3), dtype=np.uint8)
            Image.fromarray(arr).save(p_ok, format="JPEG")
            insp = gfd.inspect_downloaded_image(p_ok, expected_tier="4K", expected_ratio="21:9")
            self.assertTrue(insp.passed_resolution)
            self.assertTrue(insp.passed_aspect)
            self.assertGreater(insp.sharpness_laplacian, 100.0)

            p_v = Path(td) / "v_1x4.png"
            Image.new("RGB", (600, 2400), (20, 30, 40)).save(p_v)
            self.assertFalse(gfd.inspect_downloaded_image(p_v, "2K", "1:8").passed_aspect)

    def test_finalize_staged_download_atomic_and_clean_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            staging = root / ".flow_dl_bad.jpg"
            dest = root / "wall.png"
            Image.new("RGB", (1600, 686), (10, 20, 30)).save(staging, format="JPEG")
            with self.assertRaises(RuntimeError):
                gfd.finalize_staged_download(staging, dest, expected_tier="4K", expected_ratio="21:9")
            self.assertFalse(staging.exists())
            self.assertFalse(dest.exists())

            staging_ok = root / ".flow_dl_ok.tmp"
            Image.new("RGB", (4200, 1800), (40, 80, 120)).save(staging_ok, format="JPEG")
            insp = gfd.finalize_staged_download(staging_ok, dest, expected_tier="4K", expected_ratio="21:9")
            self.assertFalse(staging_ok.exists())
            self.assertEqual(Path(insp.path), dest.with_suffix(".jpg"))

    def test_evaluate_chat_error_retry_baseline(self) -> None:
        self.assertEqual(gfd.evaluate_chat_error_retry(1, 1, 0), ("none", 1, 0))
        self.assertEqual(gfd.evaluate_chat_error_retry(1, 2, 0), ("retry", 2, 1))
        self.assertEqual(gfd.evaluate_chat_error_retry(2, 2, 1), ("none", 2, 1))
        self.assertEqual(gfd.evaluate_chat_error_retry(2, 3, 1), ("fail", 3, 1))

    def test_rpc_credit_and_pricing_parsers(self) -> None:
        nz_inner = json.dumps([25050, 2, 3, 3, None, 25050, [1798619965, 0]])
        body = ")]}'\n\n120\n" + json.dumps([["wrb.fr", "nzlxg", nz_inner]])
        pairs = gfd.parse_batchexecute_payloads(body)
        self.assertEqual(len(pairs), 1)
        acc = gfd.parse_credits_rpc(pairs[0][1])
        self.assertEqual(acc["credits"], 25050)
        self.assertEqual(acc["tier_name"], "ULTRA")
        self.assertIsNotNone(acc["reset_local"])

        # Synthetic HTrJv pricing payload
        fake_ht = [[
            None, None, [], [],
            [
                ["Veo 3.1 - Lite", [["veo_3_1_t2v_lite", None, None, None, [[3, [[None, 5]]]]]]],
                ["Omni 1.2 Flash", [["macaron_cookie_t2v_8s", None, None, None, [[3, [[None, 24]]]]]]],
            ],
            [
                ["🍌 Nano Banana 3", [["BELUGA_THINKING_MED", None, None, None, [[3, [[None, 0]]]]]]],
            ],
        ]]
        pricing = gfd.parse_model_pricing_rpc(fake_ht, target_tier=3)
        cap = gfd.summarize_credit_capacity(25050, pricing)
        self.assertEqual(cap["images"][0]["cost_per_item"], 0)
        veo = next(r for r in cap["videos"] if r["variant"] == "veo_3_1_t2v_lite")
        omni8 = next(r for r in cap["videos"] if r["variant"] == "macaron_cookie_t2v_8s")
        self.assertEqual(veo["max_count"], 5010)
        self.assertEqual(omni8["max_count"], 1043)

    def test_as29s_prompt_attribution_and_similarity(self) -> None:
        payload = [
            "61caa7d6-bdbb-4831-8fb3-21803bac4c51",
            "00000000-0000-0000-0000-000000000001",
            [[["ultra-wide 21:9 National Geographic landscape photograph of Patagonia Fitz Roy alpenglow"]]],
        ]
        pair = gfd.extract_media_prompt_from_as29s(payload)
        self.assertIsNotNone(pair)
        assert pair is not None
        self.assertEqual(pair[0], "61caa7d6-bdbb-4831-8fb3-21803bac4c51")
        self.assertGreater(
            gfd.prompt_similarity_score(
                "Generate 1 ultra-wide 21:9 National Geographic photograph of Patagonia Fitz Roy alpenglow sunrise",
                pair[1],
            ),
            0.6,
        )
        self.assertLess(
            gfd.prompt_similarity_score("Milky Way stars over desert red canyon Utah", pair[1]),
            0.2,
        )


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Small sequential offline tests: no image generation, no Feishu calls."""
import hashlib
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
import zlib

from decode_sheet_csv import decode
from delivery_manifest import load
from validate_cover import TARGETS, verify_png

ROOT = Path(__file__).resolve().parents[1]


def write_test_png(path, width, height):
    def chunk(kind, payload):
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload) & 0xffffffff)
    row = b"\x00" + b"\xff\xff\xff" * width
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(row * height)) + chunk(b"IEND", b""))


class HelperTests(unittest.TestCase):
    def test_csv_multiline_real_rows(self):
        value = {"ok": True, "identity": "user", "data": {"annotated_csv": '[row=2] "标题1：第一行\n标题2：第二行"\n[row=5] "带,逗号"\n', "row_indices": [2, 5], "col_indices": ["A"]}}
        rows = decode(value)["rows"]
        self.assertEqual(rows[0]["cells"], ["标题1：第一行\n标题2：第二行"])
        self.assertEqual(rows[1], {"row": 5, "cells": ["带,逗号"]})

    def test_csv_rejects_partial_or_bot(self):
        for value in ({"ok": True, "identity": "bot", "data": {}}, {"ok": True, "identity": "user", "data": {"has_more": True}}):
            with self.assertRaises(ValueError):
                decode(value)

    def test_png_crc_corruption(self):
        with tempfile.TemporaryDirectory(prefix="cover-test-") as folder:
            file = Path(folder) / "corrupt.png"
            shutil.copy2(ROOT / "assets/example-cover-9-16.png", file)
            verify_png(file)
            with file.open("r+b") as stream:
                stream.seek(20)
                byte = stream.read(1)
                stream.seek(20)
                stream.write(bytes([byte[0] ^ 1]))
            with self.assertRaises(ValueError):
                verify_png(file)

    def test_wrong_orientation_rejected_without_output(self):
        with tempfile.TemporaryDirectory(prefix="cover-test-") as folder:
            result = subprocess.run([sys.executable, str(ROOT / "scripts/prepare_delivery.py"), str(ROOT / "assets/example-cover-16-9.png"), "--title", "测试，标题", "--ratio", "9:16", "--output-dir", folder], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(list(Path(folder).glob("*.png")))

    def test_prepare_three_by_four_and_four_by_three(self):
        with tempfile.TemporaryDirectory(prefix="cover-test-") as folder:
            root = Path(folder)
            for ratio, source_size, suffix in (("3:4", (540, 720), "3-4"), ("4:3", (720, 540), "4-3")):
                with self.subTest(ratio=ratio):
                    source = root / "source.png"
                    write_test_png(source, *source_size)
                    result = subprocess.run([sys.executable, str(ROOT / "scripts/prepare_delivery.py"), str(source), "--title", "测试，标题", "--ratio", ratio, "--output-dir", folder], capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    file = root / f"测试，标题 {suffix}.png"
                    result = subprocess.run([sys.executable, str(ROOT / "scripts/validate_cover.py"), str(file), "--title", "测试，标题", "--ratio", ratio], capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr)

    def test_manifest_pending_accept_hash_and_unicode_zip(self):
        with tempfile.TemporaryDirectory(prefix="cover-test-") as folder:
            root = Path(folder)
            titles = root / "titles.json"
            titles.write_text(json.dumps({"selected": [{"title": "测试，标题"}]}, ensure_ascii=False), encoding="utf-8")
            manifest = root / "manifest.json"
            def run(*args):
                return subprocess.run([sys.executable, str(ROOT / "scripts/delivery_manifest.py"), *map(str, args)], capture_output=True, text=True)
            self.assertEqual(run("init", "--manifest", manifest, "--titles", titles).returncode, 0)
            self.assertNotEqual(run("check", "--manifest", manifest).returncode, 0)

            self.assertEqual(json.loads(manifest.read_text())["ratios"], ["9:16", "3:4", "4:3", "16:9"])
            for ratio, (width, height, suffix) in TARGETS.items():
                file = root / f"测试，标题 {suffix}.png"
                write_test_png(file, width, height)
                self.assertNotEqual(run("accept", "--manifest", manifest, "--title", "测试，标题", "--ratio", ratio, "--file", file, "--visual-pass").returncode, 0)
                # Synthetic fixture tests record validation only, not actual visual quality.
                review = root / "review.json"
                record = {"title": "测试，标题", "ratio": ratio, "sha256": "incorrect", "highlight_text": "标题", "observations": {key: "synthetic test observation" for key in ("copy", "typography", "emphasis", "layout", "identity", "props", "color_texture", "thumbnail", "generation")}}
                review.write_text(json.dumps(record), encoding="utf-8")
                self.assertNotEqual(run("accept", "--manifest", manifest, "--title", "测试，标题", "--ratio", ratio, "--file", file, "--visual-pass", "--review", review).returncode, 0)
                record["sha256"] = hashlib.sha256(file.read_bytes()).hexdigest()
                review.write_text(json.dumps(record), encoding="utf-8")
                self.assertEqual(run("accept", "--manifest", manifest, "--title", "测试，标题", "--ratio", ratio, "--file", file, "--visual-pass", "--review", review).returncode, 0)
            self.assertEqual(run("check", "--manifest", manifest).returncode, 0)
            archive = root / "covers.zip"
            self.assertEqual(run("zip", "--manifest", manifest, "--output", archive).returncode, 0)
            with zipfile.ZipFile(archive) as pack:
                self.assertEqual(set(pack.namelist()), {f"测试，标题 {suffix}.png" for _, _, suffix in TARGETS.values()})
                self.assertIsNone(pack.testzip())
            with (root / "测试，标题 9-16.png").open("ab") as stream:
                stream.write(b"changed")
            self.assertNotEqual(run("check", "--manifest", manifest).returncode, 0)

    def test_existing_manifest_keeps_its_original_ratios(self):
        with tempfile.TemporaryDirectory(prefix="cover-test-") as folder:
            manifest = Path(folder) / "legacy.json"
            title = "上一批标题"
            ratios = ["9:16", "4:3", "16:9"]
            legacy = {
                "schema_version": 1,
                "skill_revision": "2026-12-14.1",
                "titles": [title],
                "ratios": ratios,
                "items": [{"title": title, "ratio": ratio, "status": "pending"} for ratio in ratios],
            }
            manifest.write_text(json.dumps(legacy), encoding="utf-8")
            self.assertEqual(load(manifest), legacy)


if __name__ == "__main__":
    unittest.main()

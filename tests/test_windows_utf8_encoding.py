#!/usr/bin/env python3
"""
Regression test suite for Windows UTF-8 encoding compatibility (cp1252 protection).

Verifies:
  1. Subprocesses launched via run_subprocess_safe inherit PYTHONUTF8=1 & PYTHONIOENCODING=utf-8.
  2. configure_utf8_io() reconfigures cp1252 TextIOWrapper streams without raising UnicodeEncodeError.
  3. run.bat explicitly sets PYTHONUTF8=1 and PYTHONIOENCODING=utf-8.
  4. Multilingual script/subtitle generation preserves Unicode characters in UTF-8 ASS files.
  5. server.py, tools/*.py, upload_youtube.py, test_kokoro.py contain no decorative non-ASCII
     console prints and specify encoding= on text file I/O and text subprocess calls.
"""

import ast
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server
from tools import pipeline_utils, video_compositor


class WindowsUtf8EncodingTests(unittest.TestCase):
    def test_01_subprocess_inherits_utf8_under_stripped_env(self):
        cleaned_env = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING")}
        script = (
            "import sys; "
            "print('\\u2713 check | नमस्ते | こんにちは | مرحبا'); "
            "sys.stderr.write('\\u2713 stderr-ok\\n')"
        )
        with patch.dict(os.environ, cleaned_env, clear=True):
            rc, out, err = pipeline_utils.run_subprocess_safe([sys.executable, "-c", script], cwd=ROOT)
        self.assertEqual(rc, 0, f"Child process failed on Unicode stdout/stderr: out={out!r} err={err!r}")
        self.assertIn("\u2713", out)
        self.assertIn("नमस्ते", out)
        self.assertIn("こんにちは", out)
        self.assertIn("مرحبا", out)
        self.assertIn("\u2713 stderr-ok", err)

    def test_02_configure_utf8_io_reconfigures_cp1252_streams(self):
        fake_out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict")
        fake_err = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict")
        # Under un-reconfigured cp1252, '\u2713' must raise UnicodeEncodeError (reproduces the original bug)
        with self.assertRaises(UnicodeEncodeError):
            fake_out.write("\u2713\n")
            fake_out.flush()

        with patch.object(sys, "stdout", fake_out), patch.object(sys, "stderr", fake_err):
            pipeline_utils.configure_utf8_io()
            sys.stdout.write("\u2713 stdout UTF-8 OK | हिन्दी\n")
            sys.stdout.flush()
            sys.stderr.write("\u2713 stderr UTF-8 OK\n")
            sys.stderr.flush()

        fake_out.buffer.seek(0)
        fake_err.buffer.seek(0)
        self.assertIn("\u2713 stdout UTF-8 OK | हिन्दी", fake_out.buffer.read().decode("utf-8"))
        self.assertIn("\u2713 stderr UTF-8 OK", fake_err.buffer.read().decode("utf-8"))

    def test_03_run_bat_configures_utf8(self):
        bat_text = (ROOT / "run.bat").read_text(encoding="utf-8")
        self.assertIn("PYTHONUTF8=1", bat_text)
        self.assertIn("PYTHONIOENCODING=utf-8", bat_text)

    def test_04_multilingual_subtitles_and_job_logs_preserve_unicode(self):
        with tempfile.TemporaryDirectory(prefix="vg_utf8_test_") as td:
            td_path = Path(td)
            ass_path = td_path / "captions.ass"
            vo = [
                {"text": "नमस्ते दोस्तों दुनिया", "start": 0.0, "end": 2.0},
                {"text": "¡Hola Español café!", "start": 2.1, "end": 4.0},
            ]
            video_compositor.generate_ass_subtitles(vo, ass_path)
            self.assertTrue(ass_path.exists())
            content = ass_path.read_text(encoding="utf-8")
            self.assertIn("नमस्ते", content)
            self.assertIn("CAFÉ", content)

            log_path = td_path / "generation.log"
            server.append_job_log(log_path, "Multilingual narration: こんにちは 世界")
            log_text = log_path.read_text(encoding="utf-8")
            self.assertIn("こんにちは 世界", log_text)

    def test_05_project_wide_encoding_and_console_print_hygiene(self):
        py_files = sorted(
            list((ROOT / "tools").glob("*.py"))
            + [ROOT / "server.py", ROOT / "upload_youtube.py", ROOT / "test_kokoro.py"]
        )
        violations = []
        for f in py_files:
            src = f.read_text(encoding="utf-8-sig")
            for lineno, line in enumerate(src.splitlines(), 1):
                s = line.strip()
                if any(ord(c) > 127 for c in s) and any(k in s for k in ("print(", "stderr.write(", "stdout.write(")):
                    violations.append(f"{f.name}:{lineno}: non-ASCII console output: {s[:80]}")

            tree = ast.parse(src, filename=str(f))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    fn = node.func
                    name = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
                    kw = {k.arg: k.value for k in node.keywords if k.arg}
                    if name in ("read_text", "write_text") and "encoding" not in kw:
                        violations.append(f"{f.name}:{node.lineno}: {name} missing encoding=")
                    elif name == "open" and isinstance(fn, ast.Name) and fn.id == "open":
                        mode_val = None
                        if "mode" in kw and isinstance(kw["mode"], ast.Constant):
                            mode_val = str(kw["mode"].value)
                        elif len(node.args) >= 2 and isinstance(node.args[1], ast.Constant):
                            mode_val = str(node.args[1].value)
                        if (not mode_val or "b" not in mode_val) and "encoding" not in kw:
                            violations.append(f"{f.name}:{node.lineno}: open(mode={mode_val!r}) missing encoding=")
                    elif name in ("run", "Popen", "check_output", "check_call"):
                        if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name) and fn.value.id == "subprocess":
                            if ("text" in kw or "universal_newlines" in kw) and "encoding" not in kw:
                                violations.append(f"{f.name}:{node.lineno}: subprocess.{name} missing encoding=")

        self.assertEqual(violations, [], "Encoding/console hygiene violations found:\n" + "\n".join(violations))


if __name__ == "__main__":
    unittest.main(verbosity=2)

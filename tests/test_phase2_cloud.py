#!/usr/bin/env python3
"""
Phase 2 Automated Test Suite — Cloud GPU Client, Provider Routing, Segmented Duration,
Server Handlers & API Contract (zero paid credits, synthetic MP4s, mock HTTP Cloud GPU server).

Run with:
  .venv-kokoro\\Scripts\\python.exe -m unittest tests/test_phase2_cloud.py -v
"""

import http.server
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server
from tools import cloud_gpu_client


def make_synthetic_mp4(path: Path, duration: float = 3.0, width: int = 360, height: int = 640) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-y", "-hide_banner",
        "-f", "lavfi", "-i", f"testsrc=size={width}x{height}:rate=24:duration={duration}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p",
        str(path),
    ]
    subprocess.run(cmd, capture_output=True, text=True, check=True)
    return path


class MockCloudState:
    """Configurable shared state for our mock v2 Cloud GPU inference server."""

    def __init__(self, sample_mp4: Path, required_token: str = "secret_tok_phase2"):
        self.sample_mp4 = sample_mp4
        self.required_token = required_token
        self.reset()

    def reset(self):
        self.mode = "normal"  # normal | html | fail | oom | drop_poll | slow_forever | corrupt_download | gpu_busy
        self.loaded_model = "LTX-Video-0.9.7-distilled"
        self.supported_models = ["LTX-Video-0.9.7-distilled"]
        self.max_clip_seconds = 5.0
        self.queue_depth = 0
        self.gpu_name = "Tesla T4"
        self.total_vram_mb = 15360
        self.available_vram_mb = 12800
        self.polls_until_done = 2
        self.generate_calls = 0
        self.cancel_calls = []
        self.jobs = {}


def make_mock_handler(state: MockCloudState):
    class MockCloudHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def _send_json(self, data: dict, status: int = 200):
            raw = json.dumps(data).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _check_auth(self) -> bool:
            if not state.required_token:
                return True
            auth = self.headers.get("Authorization", "")
            xtok = self.headers.get("X-API-Token", "")
            if auth == f"Bearer {state.required_token}" or xtok == state.required_token:
                return True
            self._send_json({"ok": False, "error": "Unauthorized token.", "error_type": "auth_error"}, status=401)
            return False

        def do_GET(self):
            path = self.path.split("?", 1)[0]

            if state.mode == "html":
                html = b"<!DOCTYPE html><html><head><title>Kaggle Tunnel Error</title></head><body><h1>Tunnel Landing Page</h1></body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return

            if not self._check_auth():
                return

            if path == "/api/health":
                self._send_json({
                    "ok": True,
                    "api_version": "2.0",
                    "ready": True,
                    "gpu_available": True,
                    "gpu_name": state.gpu_name,
                    "total_vram_mb": state.total_vram_mb,
                    "available_vram_mb": state.available_vram_mb,
                    "loaded_model": state.loaded_model,
                    "supported_models": state.supported_models,
                    "supported_modes": ["t2v"],
                    "supported_resolutions": ["576x1024", "640x1152"],
                    "max_clip_seconds": state.max_clip_seconds,
                    "queue_depth": state.queue_depth,
                    "active_job_id": None,
                })
                return

            if path == "/api/models":
                self._send_json({
                    "ok": True,
                    "models": [{"id": m, "name": m, "max_clip_seconds": state.max_clip_seconds} for m in state.supported_models],
                })
                return

            if path.startswith("/api/status/"):
                jid = path[len("/api/status/"):]
                if state.mode == "drop_poll":
                    # Abruptly close socket to simulate connection interruption
                    self.connection.close()
                    return
                job = state.jobs.get(jid)
                if not job:
                    self._send_json({"ok": False, "error": "Unknown job"}, status=404)
                    return

                job["polls"] += 1
                if job["status"] == "canceled":
                    self._send_json({"ok": True, "job_id": jid, "status": "canceled", "progress": job["progress"], "message": "Canceled."})
                    return

                if state.mode == "fail" and job["polls"] >= 1:
                    self._send_json({"ok": False, "job_id": jid, "status": "failed", "error": "Simulated CUDA execution failure", "error_type": "video_generation"})
                    return

                if state.mode == "oom" and job["polls"] >= 1:
                    self._send_json({
                        "ok": False,
                        "job_id": jid,
                        "status": "oom_recovered",
                        "error_type": "oom",
                        "error": "CUDA out of memory while denoising; GPU cache cleared.",
                    })
                    return

                if state.mode == "slow_forever":
                    self._send_json({"ok": True, "job_id": jid, "status": "running", "progress": 0.25, "message": "Still rendering step 2/8"})
                    return

                if job["polls"] < state.polls_until_done:
                    prog = round(job["polls"] / max(1, state.polls_until_done + 1), 2)
                    job["progress"] = prog
                    self._send_json({"ok": True, "job_id": jid, "status": "running", "progress": prog, "message": f"Denoising ({int(prog * 100)}%)"})
                    return

                job["status"] = "done"
                job["progress"] = 1.0
                self._send_json({
                    "ok": True,
                    "job_id": jid,
                    "status": "done",
                    "progress": 1.0,
                    "message": "Complete",
                    "download_url": f"/api/download/{jid}",
                })
                return

            if path.startswith("/api/download/"):
                if state.mode == "corrupt_download":
                    garbage = b"NOT_AN_MP4_CORRUPT_DATA_" * 120
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Length", str(len(garbage)))
                    self.end_headers()
                    self.wfile.write(garbage)
                    return

                raw_bytes = state.sample_mp4.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(raw_bytes)))
                self.end_headers()
                self.wfile.write(raw_bytes)
                return

            self._send_json({"ok": False, "error": "Not found"}, status=404)

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            if not self._check_auth():
                return
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}

            if path == "/api/generate":
                state.generate_calls += 1
                jid = uuid.uuid4().hex[:8]
                state.jobs[jid] = {
                    "job_id": jid,
                    "status": "queued",
                    "progress": 0.0,
                    "polls": 0,
                    "prompt": body.get("prompt", ""),
                    "model": body.get("model"),
                    "duration": body.get("duration", 5.0),
                }
                self._send_json({"ok": True, "job_id": jid, "status": "queued", "status_url": f"/api/status/{jid}"}, status=202)
                return

            if path.startswith("/api/cancel/"):
                jid = path[len("/api/cancel/"):]
                state.cancel_calls.append(jid)
                if jid in state.jobs:
                    state.jobs[jid]["status"] = "canceled"
                self._send_json({"ok": True, "job_id": jid, "status": "canceled"})
                return

            self._send_json({"ok": False, "error": "Not found"}, status=404)

    return MockCloudHandler


class Phase2CloudTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_root = Path(tempfile.mkdtemp(prefix="vg_phase2_test_"))
        cls.sample_mp4 = make_synthetic_mp4(cls.tmp_root / "sample_3s.mp4", duration=3.0)
        cls.mock_state = MockCloudState(cls.sample_mp4, required_token="secret_tok_phase2")
        cls.cloud_httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), make_mock_handler(cls.mock_state))
        cls.cloud_port = cls.cloud_httpd.server_address[1]
        cls.cloud_url = f"http://127.0.0.1:{cls.cloud_port}"
        cls.cloud_thread = threading.Thread(target=cls.cloud_httpd.serve_forever, daemon=True)
        cls.cloud_thread.start()

        # Also boot second mock server for multi-provider Auto selection tests
        cls.colab_state = MockCloudState(cls.sample_mp4, required_token="colab_tok_phase2")
        cls.colab_state.loaded_model = "Wan2.1-T2V-1.3B"
        cls.colab_state.supported_models = ["Wan2.1-T2V-1.3B"]
        cls.colab_state.gpu_name = "Colab L4"
        cls.colab_httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), make_mock_handler(cls.colab_state))
        cls.colab_port = cls.colab_httpd.server_address[1]
        cls.colab_url = f"http://127.0.0.1:{cls.colab_port}"
        cls.colab_thread = threading.Thread(target=cls.colab_httpd.serve_forever, daemon=True)
        cls.colab_thread.start()

        # Boot main VideoGenerator Studio server to verify Phase 2 HTTP routes
        cls.studio_httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), server.StudioRequestHandler)
        cls.studio_port = cls.studio_httpd.server_address[1]
        cls.studio_thread = threading.Thread(target=cls.studio_httpd.serve_forever, daemon=True)
        cls.studio_thread.start()

    @classmethod
    def tearDownClass(cls):
        for srv in (cls.cloud_httpd, cls.colab_httpd, cls.studio_httpd):
            srv.shutdown()
            srv.server_close()
        shutil.rmtree(cls.tmp_root, ignore_errors=True)

    def setUp(self):
        self.mock_state.reset()
        self.colab_state.reset()
        self.colab_state.loaded_model = "Wan2.1-T2V-1.3B"
        self.colab_state.supported_models = ["Wan2.1-T2V-1.3B"]
        self.colab_state.gpu_name = "Colab L4"
        with cloud_gpu_client._ACTIVE_JOBS_LOCK:
            cloud_gpu_client._ACTIVE_CLOUD_JOBS.clear()

    def _studio_http_json(self, method: str, path: str, body=None):
        url = f"http://127.0.0.1:{self.studio_port}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    # 1. Valid GPU connection (and auth enforcement)
    def test_01_valid_gpu_connection(self):
        # Missing/wrong token must be rejected
        bad = cloud_gpu_client.probe_cloud_endpoint(self.cloud_url, token="wrong_tok", provider_name="kaggle")
        self.assertFalse(bad["ok"])
        self.assertEqual(bad.get("error_type"), "auth_error")

        # Valid token succeeds and returns hardware + capabilities
        good = cloud_gpu_client.probe_cloud_endpoint(self.cloud_url, token="secret_tok_phase2", provider_name="kaggle")
        self.assertTrue(good["ok"])
        self.assertEqual(good["gpu_name"], "Tesla T4")
        self.assertEqual(good["loaded_model"], "LTX-Video-0.9.7-distilled")
        self.assertIn("LTX-Video-0.9.7-distilled", good["supported_models"])
        self.assertEqual(good["api_version"], "2.0")

    # 2. Invalid endpoint
    def test_02_invalid_endpoint(self):
        res_empty = cloud_gpu_client.probe_cloud_endpoint("", provider_name="kaggle")
        self.assertFalse(res_empty["ok"])
        self.assertEqual(res_empty["error_type"], "invalid_endpoint")

        res_dead = cloud_gpu_client.probe_cloud_endpoint("http://127.0.0.1:19", token="x", provider_name="kaggle", timeout=2.0)
        self.assertFalse(res_dead["ok"])
        self.assertIn(res_dead["error_type"], ("connection_error", "timeout"))

    # 3. HTML response instead of inference API (must fail even on HTTP 200!)
    def test_03_html_response_rejected(self):
        self.mock_state.mode = "html"
        res = cloud_gpu_client.probe_cloud_endpoint(self.cloud_url, token="secret_tok_phase2", provider_name="kaggle")
        self.assertFalse(res["ok"])
        self.assertEqual(res.get("error_type"), "html_response")

        # Also verify Studio's /api/test-cloud handler rejects HTML page cleanly
        code, body = self._studio_http_json("POST", "/api/test-cloud", {
            "provider": "kaggle",
            "url": self.cloud_url,
            "token": "secret_tok_phase2",
        })
        self.assertEqual(code, 200)
        self.assertFalse(body["ok"])
        self.assertEqual(body.get("error_type"), "html_response")

    # 4. Unsupported model selection
    def test_04_unsupported_model_rejected(self):
        out_mp4 = self.tmp_root / "unsupported.mp4"
        res = cloud_gpu_client.generate_clip(
            self.cloud_url,
            prompt="Cinematic shot",
            out_path=out_mp4,
            model="kling/kling-3.0-turbo",
            token="secret_tok_phase2",
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res.get("error_type"), "unsupported_model")
        self.assertEqual(self.mock_state.generate_calls, 0)

    # 5. Asynchronous job submission
    def test_05_async_job_submission(self):
        self.mock_state.polls_until_done = 1
        out_mp4 = self.tmp_root / "async_submit.mp4"
        res = cloud_gpu_client.generate_clip(
            self.cloud_url,
            prompt="Async submit verification",
            out_path=out_mp4,
            model="LTX-Video-0.9.7-distilled",
            duration=3.0,
            token="secret_tok_phase2",
            client_job_id="phase2_async_submit",
            poll_interval=0.05,
        )
        self.assertTrue(res["ok"], f"Expected ok, got {res}")
        self.assertEqual(self.mock_state.generate_calls, 1)
        self.assertTrue(res.get("remote_job_id"))
        self.assertIn(res["remote_job_id"], self.mock_state.jobs)

    # 6. Successful polling progress callbacks & validated atomic MP4 download
    def test_06_polling_and_atomic_download(self):
        self.mock_state.polls_until_done = 3
        out_mp4 = self.tmp_root / "async_valid.mp4"
        progress_events = []

        def on_prog(p, msg):
            progress_events.append((p, msg))

        res = cloud_gpu_client.generate_clip(
            self.cloud_url,
            prompt="Golden hour street scene",
            out_path=out_mp4,
            model="LTX-Video-0.9.7-distilled",
            duration=3.0,
            token="secret_tok_phase2",
            client_job_id="phase2_async_ok",
            poll_interval=0.05,
            progress_cb=on_prog,
        )
        self.assertTrue(res["ok"], f"Expected ok, got {res}")
        self.assertTrue(out_mp4.exists())
        self.assertGreater(res["duration"], 2.0)
        self.assertGreaterEqual(len(progress_events), 3)
        self.assertTrue(any(p >= 1.0 for p, _ in progress_events))

    # 7. Failed generation
    def test_07_failed_generation(self):
        self.mock_state.mode = "fail"
        out_mp4 = self.tmp_root / "failed_gen.mp4"
        res = cloud_gpu_client.generate_clip(
            self.cloud_url,
            prompt="Fail test",
            out_path=out_mp4,
            token="secret_tok_phase2",
            poll_interval=0.05,
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res.get("stage"), "video_generation")
        self.assertFalse(out_mp4.exists())

    # 8. Connection interruption during polling
    def test_08_connection_interruption(self):
        self.mock_state.mode = "drop_poll"
        out_mp4 = self.tmp_root / "drop_poll.mp4"
        res = cloud_gpu_client.generate_clip(
            self.cloud_url,
            prompt="Drop connection test",
            out_path=out_mp4,
            token="secret_tok_phase2",
            poll_interval=0.02,
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res.get("stage"), "gpu_connection")
        # Must NOT blindly resubmit POST /api/generate when polling drops
        self.assertEqual(self.mock_state.generate_calls, 1)

    # 9. Timeout handling (without blind duplicate POST resubmission)
    def test_09_timeout_no_duplicate_submit(self):
        self.mock_state.mode = "slow_forever"
        out_mp4 = self.tmp_root / "timeout_test.mp4"
        res = cloud_gpu_client.generate_clip(
            self.cloud_url,
            prompt="Slow test",
            out_path=out_mp4,
            token="secret_tok_phase2",
            client_job_id="phase2_timeout_1",
            poll_timeout=0.25,
            poll_interval=0.05,
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res.get("stage"), "timeout")
        self.assertEqual(res.get("error_type"), "timeout")
        self.assertEqual(self.mock_state.generate_calls, 1)

    # 10. Corrupted downloaded video rejected
    def test_10_corrupted_download_rejected(self):
        self.mock_state.mode = "corrupt_download"
        self.mock_state.polls_until_done = 1
        out_mp4 = self.tmp_root / "corrupted.mp4"
        res = cloud_gpu_client.generate_clip(
            self.cloud_url,
            prompt="Corrupt bytes test",
            out_path=out_mp4,
            token="secret_tok_phase2",
            poll_interval=0.02,
        )
        self.assertFalse(res["ok"])
        self.assertIn(res.get("stage", ""), ("ffprobe_validation", "media_validation", "ffmpeg_decode"))
        self.assertFalse(out_mp4.exists())

    # 11. GPU out-of-memory response
    def test_11_gpu_oom_response(self):
        self.mock_state.mode = "oom"
        out_mp4 = self.tmp_root / "oom.mp4"
        res = cloud_gpu_client.generate_clip(
            self.cloud_url,
            prompt="OOM test",
            out_path=out_mp4,
            token="secret_tok_phase2",
            poll_interval=0.02,
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res.get("stage"), "gpu_oom")
        self.assertEqual(res.get("error_type"), "oom")

    # 12. Job cancellation
    def test_12_job_cancellation(self):
        self.mock_state.mode = "slow_forever"
        out_mp4 = self.tmp_root / "canceled.mp4"
        cid = "phase2_cancel_job"

        def trigger_cancel():
            time.sleep(0.18)
            cloud_gpu_client.cancel_client_job(cid)

        t = threading.Thread(target=trigger_cancel, daemon=True)
        t.start()
        res = cloud_gpu_client.generate_clip(
            self.cloud_url,
            prompt="Cancel mid-run",
            out_path=out_mp4,
            token="secret_tok_phase2",
            client_job_id=cid,
            poll_timeout=5.0,
            poll_interval=0.05,
        )
        t.join(timeout=2.0)
        self.assertFalse(res["ok"])
        self.assertEqual(res.get("stage"), "canceled")
        self.assertEqual(len(self.mock_state.cancel_calls), 1)

        # Verify Studio POST /api/cancel-job works cleanly too
        code, body = self._studio_http_json("POST", "/api/cancel-job", {"jobId": "studio_cancel_test"})
        self.assertEqual(code, 200)
        self.assertTrue(body["ok"])
        self.assertTrue(body["canceled"])

    # 13. Duplicate job prevention
    def test_13_duplicate_job_prevention(self):
        self.mock_state.mode = "slow_forever"
        cid = "phase2_dedup_job"
        # First call times out quickly leaving remote_job_id registered & incomplete
        r1 = cloud_gpu_client.generate_clip(
            self.cloud_url,
            prompt="Dedup shot",
            out_path=self.tmp_root / "dedup1.mp4",
            token="secret_tok_phase2",
            client_job_id=cid,
            poll_timeout=0.12,
            poll_interval=0.04,
        )
        self.assertEqual(r1.get("stage"), "timeout")
        self.assertEqual(self.mock_state.generate_calls, 1)

        # Now switch mock server to normal; re-invoking same client_job_id attaches to existing remote job without POST /api/generate again!
        self.mock_state.mode = "normal"
        self.mock_state.polls_until_done = 1
        r2 = cloud_gpu_client.generate_clip(
            self.cloud_url,
            prompt="Dedup shot",
            out_path=self.tmp_root / "dedup2.mp4",
            token="secret_tok_phase2",
            client_job_id=cid,
            poll_timeout=5.0,
            poll_interval=0.04,
        )
        self.assertTrue(r2["ok"], f"Expected attach success, got {r2}")
        self.assertEqual(self.mock_state.generate_calls, 1)

    # 14. Free-provider selection (Auto picks ready Kaggle/Colab cleanly; routes by requested model)
    def test_14_free_provider_selection(self):
        env = {
            "KAGGLE_VIDEO_ENDPOINT": self.cloud_url,
            "KAGGLE_API_TOKEN": "secret_tok_phase2",
            "COLAB_VIDEO_ENDPOINT": self.colab_url,
            "COLAB_API_TOKEN": "colab_tok_phase2",
            "FAL_KEY": "fal_should_not_be_picked",
        }
        # Auto selects Kaggle when LTX-Video requested (or free first)
        pick_ltx = cloud_gpu_client.resolve_compute_provider(
            compute_mode="auto",
            requested_category="cloud_gpu",
            requested_model="LTX-Video-0.9.7-distilled",
            env=env,
        )
        self.assertTrue(pick_ltx["ok"])
        self.assertEqual(pick_ltx["provider"], "kaggle")
        self.assertEqual(pick_ltx["model"], "LTX-Video-0.9.7-distilled")

        # Auto selects Colab when Wan2.1-T2V-1.3B requested!
        pick_wan = cloud_gpu_client.resolve_compute_provider(
            compute_mode="auto",
            requested_category="cloud_gpu",
            requested_model="Wan2.1-T2V-1.3B",
            env=env,
        )
        self.assertTrue(pick_wan["ok"])
        self.assertEqual(pick_wan["provider"], "colab")
        self.assertEqual(pick_wan["model"], "Wan2.1-T2V-1.3B")

        # Verify Studio /api/cloud/capabilities reports live capabilities
        with patch.object(server, "load_env_dict", return_value=env):
            code, cap_body = self._studio_http_json("GET", "/api/cloud/capabilities")
        self.assertEqual(code, 200)
        self.assertTrue(cap_body["ok"])
        self.assertTrue(cap_body["providers"]["kaggle"]["ok"])
        self.assertTrue(cap_body["providers"]["colab"]["ok"])
        self.assertFalse(cap_body["localGpu"]["heavyDiffusionSupported"])

    # 15. Prevention of automatic paid API usage + blocking heavy diffusion on 4GB RTX 2050
    def test_15_no_automatic_paid_fallback_and_local_guard(self):
        env_paid_only = {
            "KAGGLE_VIDEO_ENDPOINT": "",
            "COLAB_VIDEO_ENDPOINT": "",
            "FAL_KEY": "fal_live_key_should_not_auto_run",
            "COMFY_API_KEY": "comfy_live_key_should_not_auto_run",
            "REPLICATE_API_TOKEN": "r8_live_key_should_not_auto_run",
        }
        res_auto = cloud_gpu_client.resolve_compute_provider(
            compute_mode="auto",
            requested_category="cloud_gpu",
            env=env_paid_only,
        )
        self.assertFalse(res_auto["ok"])
        self.assertEqual(res_auto["stage"], "gpu_connection")
        self.assertIn("never enabled automatically", res_auto["error"].lower())

        # Local GPU 4GB RTX 2050 guard
        res_local = cloud_gpu_client.resolve_compute_provider(
            compute_mode="local_gpu",
            requested_category="cloud_gpu",
            env=env_paid_only,
        )
        self.assertFalse(res_local["ok"])
        self.assertEqual(res_local["stage"], "hardware_compatibility")
        self.assertIn("4gb", res_local["error"].lower())

        # Explicit compute_mode="paid" IS allowed only when user explicitly opts in
        res_paid = cloud_gpu_client.resolve_compute_provider(
            compute_mode="paid",
            requested_category="cloud_gpu",
            env=env_paid_only,
        )
        self.assertTrue(res_paid["ok"])
        self.assertEqual(res_paid["provider"], "paid")

    # 16. Multi-segment duration planning + end-to-end FFmpeg xfade combination
    def test_16_multi_segment_duration_planning_and_stitching(self):
        segs_10 = cloud_gpu_client.plan_segments(10.0, max_clip_seconds=5.0, overlap_seconds=0.4)
        self.assertGreaterEqual(len(segs_10), 2)
        self.assertTrue(all(s["duration"] <= 5.0 for s in segs_10))

        segs_30 = cloud_gpu_client.plan_segments(30.0, max_clip_seconds=5.0, overlap_seconds=0.4)
        self.assertGreaterEqual(len(segs_30), 6)
        self.assertTrue(all(s["duration"] <= 5.0 for s in segs_30))

        segs_60 = cloud_gpu_client.plan_segments(60.0, max_clip_seconds=5.0, overlap_seconds=0.4)
        self.assertGreaterEqual(len(segs_60), 12)
        self.assertTrue(all(s["duration"] <= 5.0 for s in segs_60))

        # End-to-end segmented generation over mock server (6s total with max_clip=4s -> 2 separate segments -> FFmpeg xfade stitch)
        self.mock_state.max_clip_seconds = 4.0
        self.mock_state.polls_until_done = 1
        raw_dir = self.tmp_root / "seg_raw"
        out_combined = self.tmp_root / "combined_6s.mp4"
        res = cloud_gpu_client.generate_segmented_video(
            endpoint_url=self.cloud_url,
            prompt="Continuous walking shot down a rainy alley",
            out_path=out_combined,
            raw_dir=raw_dir,
            total_duration=6.0,
            model="LTX-Video-0.9.7-distilled",
            token="secret_tok_phase2",
            client_job_id="phase2_seg_test",
            overlap_seconds=0.4,
        )
        self.assertTrue(res["ok"], f"Expected segmented combine success, got {res}")
        self.assertEqual(len(res["segments"]), 2)
        self.assertTrue((raw_dir / "seg_01.mp4").exists())
        self.assertTrue((raw_dir / "seg_02.mp4").exists())
        self.assertTrue(out_combined.exists())
        # Two 3.0s synthetic clips xfade-combined with 0.4s overlap -> ~5.6s validated continuous video
        self.assertGreater(res["duration"], 5.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)

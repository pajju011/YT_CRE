#!/usr/bin/env python3
"""
Phase 1 Automated Test Suite (zero paid credits, synthetic media, mocked cloud providers).
Run with:
  .venv-kokoro\\Scripts\\python.exe -m unittest tests/test_phase1_pipeline.py -v
"""

import base64
import concurrent.futures
import http.server
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch
import urllib.error
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server
import upload_youtube
from tools import cinema_studio, face_swap_engine, gen_scene_images, pipeline_utils, storyboard_engine, video_compositor


def make_synthetic_mp4(path: Path, duration: float = 5.0, width: int = 360, height: int = 640, with_audio: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-y", "-hide_banner",
        "-f", "lavfi", "-i", f"testsrc=size={width}x{height}:rate=24:duration={duration}",
    ]
    if with_audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p"]
    if with_audio:
        cmd += ["-c:a", "aac"]
    cmd.append(str(path))
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return path


def make_synthetic_wav(path: Path, duration: float = 2.5, freq: int = 330) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-y", "-hide_banner",
        "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=24000:duration={duration}",
        "-c:a", "pcm_s16le",
        str(path),
    ]
    subprocess.run(cmd, capture_output=True, text=True, check=True)
    return path


def make_synthetic_png(path: Path, width: int = 320, height: int = 480) -> Path:
    from PIL import Image
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (width, height), color=(120, 160, 210))
    img.save(path, format="PNG")
    return path


class Phase1PipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_root = Path(tempfile.mkdtemp(prefix="vg_phase1_test_"))
        cls.created_workspace_paths = []
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), server.StudioRequestHandler)
        cls.port = cls.httpd.server_address[1]
        cls.server_thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.server_thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        shutil.rmtree(cls.tmp_root, ignore_errors=True)
        for p in cls.created_workspace_paths:
            if p.exists():
                if p.is_dir():
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    p.unlink(missing_ok=True)

    def _http_json(self, method: str, path: str, body=None):
        url = f"http://127.0.0.1:{self.port}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=120) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def _track_job(self, job_id: str):
        if job_id:
            self.created_workspace_paths.append(ROOT / "shorts" / "jobs" / job_id)

    # 1. Failed image generation
    def test_01_failed_image_generation(self):
        out_dir = self.tmp_root / "failed_img"
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("mocked network outage")):
            with patch("time.sleep"):
                res_cin = cinema_studio.generate_cinema_short("astronaut in space", out_dir)
        self.assertFalse(res_cin["ok"])
        self.assertEqual(res_cin["stage"], "image_generation")
        self.assertIn("failed", res_cin["error"].lower())
        self.assertFalse((out_dir / "cinema_frame0.jpg").exists(), "Must not substitute blank or dancing-girl image")

        sb_dir = self.tmp_root / "failed_sb"
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("mocked HTTP failure")):
            with patch("time.sleep"):
                res_sb = storyboard_engine.build_storyboard("deep ocean submarine", sb_dir, scene_count=3)
        self.assertFalse(res_sb["ok"])
        self.assertEqual(res_sb["stage"], "image_generation")

    # 2. Missing avatar image
    def test_02_missing_avatar_image(self):
        job_id = f"test_avatar_missing_{uuid.uuid4().hex[:6]}"
        self._track_job(job_id)
        status, payload = self._http_json("POST", "/api/generate-from-prompt", {
            "jobId": job_id,
            "prompt": "Hello world avatar test",
            "category": "avatar",
            "voice": "af_heart",
            "captions": False,
            "sfx": False,
            "music": "none",
        })
        self.assertEqual(status, 400)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["stage"], "input_validation")
        self.assertIn("portrait image is required", payload["error"].lower())

    # 3. Failed voice generation
    def test_03_failed_voice_generation(self):
        job_id = f"test_voice_fail_{uuid.uuid4().hex[:6]}"
        self._track_job(job_id)
        clip = ROOT / "media" / "uploads" / f"test_clip_{uuid.uuid4().hex[:6]}.mp4"
        self.created_workspace_paths.append(clip)
        make_synthetic_mp4(clip, duration=3.0)
        rel_clip = "/" + str(clip.relative_to(ROOT)).replace("\\", "/")

        with patch("tools.maitoken_client.generate_script", return_value=None):
            with patch.object(server, "run_subprocess_safe", return_value=(1, "", "Simulated Kokoro failure")):
                status, payload = self._http_json("POST", "/api/generate-from-prompt", {
                    "jobId": job_id,
                    "prompt": "Fail my voice generation",
                    "category": "cloud_gpu",
                    "videoPath": rel_clip,
                    "voice": "af_heart",
                    "duration": 2.0,
                })
        self.assertEqual(status, 500)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["stage"], "voice_generation")
        self.assertIn("Simulated Kokoro failure", payload["error"])

    # 4. Failed FFmpeg compositing (must never return raw_video)
    def test_04_failed_ffmpeg_compositing(self):
        vid = self.tmp_root / "good_5s.mp4"
        make_synthetic_mp4(vid, duration=5.0)
        out_mp4 = self.tmp_root / "comp_fail_out.mp4"
        # Missing music bed triggers deterministic failure inside audio mixing/compositing
        res = video_compositor.composite_short(
            vid, "none", [], out_mp4,
            music_bed="nonexistent-bed-id", sfx_enabled=False, captions_enabled=False, target_duration=4.0
        )
        self.assertFalse(res["ok"])
        self.assertFalse(out_mp4.exists())

        # Also test server endpoint never falls back to raw_video when compositor fails
        job_id = f"test_comp_fail_{uuid.uuid4().hex[:6]}"
        self._track_job(job_id)
        clip = ROOT / "media" / "uploads" / f"test_raw_{uuid.uuid4().hex[:6]}.mp4"
        self.created_workspace_paths.append(clip)
        make_synthetic_mp4(clip, duration=4.0)
        rel_clip = "/" + str(clip.relative_to(ROOT)).replace("\\", "/")
        status, payload = self._http_json("POST", "/api/generate-from-prompt", {
            "jobId": job_id,
            "prompt": "Compositor failure check",
            "category": "cloud_gpu",
            "videoPath": rel_clip,
            "voice": "none",
            "music": "nonexistent-bed-id",
            "sfx": False,
            "duration": 3.0,
        })
        self.assertEqual(status, 500)
        self.assertFalse(payload["ok"])
        self.assertNotIn("videoUrl", payload)

    # 5. Insufficient footage (10s requested, only 2s generated -> fail, do not loop)
    def test_05_insufficient_footage(self):
        vid = self.tmp_root / "short_2s.mp4"
        make_synthetic_mp4(vid, duration=2.0)
        out_mp4 = self.tmp_root / "should_not_exist_10s.mp4"
        res = video_compositor.composite_short(
            vid, "none", [], out_mp4,
            music_bed="none", sfx_enabled=False, captions_enabled=False, target_duration=10.0, allow_loop=False
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["stage"], "insufficient_footage")
        self.assertIn("Insufficient footage", res["error"])
        self.assertFalse(out_mp4.exists())

    # 6. Corrupted video
    def test_06_corrupted_video(self):
        corrupt = self.tmp_root / "corrupted.mp4"
        corrupt.write_bytes(b"NOT_A_REAL_MP4_STREAM_GARBAGE_1234567890" * 50)
        out_mp4 = self.tmp_root / "corrupt_out.mp4"
        res = video_compositor.composite_short(
            corrupt, "none", [], out_mp4,
            music_bed="none", sfx_enabled=False, captions_enabled=False, target_duration=2.0
        )
        self.assertFalse(res["ok"])
        self.assertIn(res["stage"], ("ffprobe_validation", "media_validation", "playability_validation"))
        self.assertFalse(out_mp4.exists())

    # 7. Concurrent generation requests (isolated workspaces, zero overwrite)
    def test_07_concurrent_generation_requests(self):
        clip1 = ROOT / "media" / "uploads" / f"test_conc1_{uuid.uuid4().hex[:6]}.mp4"
        clip2 = ROOT / "media" / "uploads" / f"test_conc2_{uuid.uuid4().hex[:6]}.mp4"
        self.created_workspace_paths.extend([clip1, clip2])
        make_synthetic_mp4(clip1, duration=3.0)
        make_synthetic_mp4(clip2, duration=3.0)
        j1 = f"test_conc_a_{uuid.uuid4().hex[:6]}"
        j2 = f"test_conc_b_{uuid.uuid4().hex[:6]}"
        self._track_job(j1)
        self._track_job(j2)

        def fire(jid, clip_path, text):
            rel = "/" + str(clip_path.relative_to(ROOT)).replace("\\", "/")
            return self._http_json("POST", "/api/generate-from-prompt", {
                "jobId": jid,
                "prompt": text,
                "category": "cloud_gpu",
                "videoPath": rel,
                "voice": "none",
                "music": "none",
                "sfx": False,
                "captions": False,
                "duration": 2.5,
            })

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(fire, j1, clip1, "Concurrent alpha")
            f2 = pool.submit(fire, j2, clip2, "Concurrent beta")
            (st1, p1), (st2, p2) = f1.result(), f2.result()

        self.assertEqual(st1, 200)
        self.assertEqual(st2, 200)
        self.assertTrue(p1["ok"] and p2["ok"])
        self.assertNotEqual(p1["videoUrl"], p2["videoUrl"])
        self.assertIn(j1, p1["videoUrl"])
        self.assertIn(j2, p2["videoUrl"])
        s1 = json.loads((ROOT / "shorts" / "jobs" / j1 / "script.json").read_text(encoding="utf-8"))
        s2 = json.loads((ROOT / "shorts" / "jobs" / j2 / "script.json").read_text(encoding="utf-8"))
        self.assertEqual(s1["prompt"], "Concurrent alpha")
        self.assertEqual(s2["prompt"], "Concurrent beta")
        self.assertTrue((ROOT / "shorts" / "jobs" / j1 / "generation.log").exists())
        self.assertTrue((ROOT / "shorts" / "jobs" / j2 / "generation.log").exists())

    # 8. Previous output contamination (failing job #2 never returns job #1 output)
    def test_08_previous_output_contamination(self):
        clip = ROOT / "media" / "uploads" / f"test_contam_{uuid.uuid4().hex[:6]}.mp4"
        self.created_workspace_paths.append(clip)
        make_synthetic_mp4(clip, duration=3.0)
        rel = "/" + str(clip.relative_to(ROOT)).replace("\\", "/")

        j_ok = f"test_ok_{uuid.uuid4().hex[:6]}"
        j_fail = f"test_fail_{uuid.uuid4().hex[:6]}"
        self._track_job(j_ok)
        self._track_job(j_fail)

        st_ok, p_ok = self._http_json("POST", "/api/generate-from-prompt", {
            "jobId": j_ok,
            "prompt": "First good job",
            "category": "cloud_gpu",
            "videoPath": rel,
            "voice": "none",
            "music": "none",
            "sfx": False,
            "duration": 2.5,
        })
        self.assertEqual(st_ok, 200)
        self.assertTrue(p_ok["ok"])

        with patch("tools.gen_hunyuan.generate_via_colab_tunnel", return_value=False):
            st_fail, p_fail = self._http_json("POST", "/api/generate-from-prompt", {
                "jobId": j_fail,
                "prompt": "Second failing job",
                "category": "cloud_gpu",
                "voice": "none",
                "music": "none",
                "sfx": False,
                "duration": 2.5,
            })
        self.assertEqual(st_fail, 500)
        self.assertFalse(p_fail["ok"])
        self.assertNotIn("videoUrl", p_fail)
        self.assertFalse((ROOT / "shorts" / "jobs" / j_fail / "final_short.mp4").exists())

    # 9. Disabled voice and captions
    def test_09_disabled_voice_and_captions(self):
        job_id = f"test_novoice_nocap_{uuid.uuid4().hex[:6]}"
        self._track_job(job_id)
        clip = ROOT / "media" / "uploads" / f"test_silent_{uuid.uuid4().hex[:6]}.mp4"
        self.created_workspace_paths.append(clip)
        make_synthetic_mp4(clip, duration=3.0)
        rel = "/" + str(clip.relative_to(ROOT)).replace("\\", "/")

        status, payload = self._http_json("POST", "/api/generate-from-prompt", {
            "jobId": job_id,
            "prompt": "Ambient visual clip",
            "category": "cloud_gpu",
            "videoPath": rel,
            "voice": "none",
            "captions": False,
            "sfx": False,
            "music": "none",
            "duration": 2.5,
        })
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        job_dir = ROOT / "shorts" / "jobs" / job_id
        self.assertFalse((job_dir / "voice.wav").exists())
        self.assertFalse((job_dir / "work" / "temp_captions.ass").exists())
        vcheck = pipeline_utils.validate_media_file(job_dir / "final_short.mp4", require_video=True, require_audio=False)
        self.assertTrue(vcheck["ok"], vcheck)

    # 10. Correct YouTube file selection using mocks
    def test_10_youtube_upload_mocked_selection(self):
        target_vid = self.tmp_root / "selected_upload.mp4"
        make_synthetic_mp4(target_vid, duration=2.5, with_audio=True)

        # Unconfirmed must fail
        res_unconf = upload_youtube.upload_video(target_vid, "My Custom Short", confirmed=False)
        self.assertFalse(res_unconf["ok"])
        self.assertEqual(res_unconf["stage"], "confirmation_required")

        # Missing/nonexistent video must fail (never fall back to short-2-math)
        res_missing = upload_youtube.upload_video(self.tmp_root / "does_not_exist.mp4", "My Custom Short", confirmed=True)
        self.assertFalse(res_missing["ok"])

        captured = {}
        mock_media_instances = []

        def fake_media_upload(filename, mimetype=None, resumable=False):
            m = MagicMock()
            mock_media_instances.append((filename, mimetype, resumable))
            return m

        mock_yt = MagicMock()
        def fake_insert(part=None, body=None, media_body=None):
            captured["part"] = part
            captured["body"] = body
            req = MagicMock()
            req.execute.return_value = {"id": "MOCK_YT_ID_123"}
            return req
        mock_yt.videos.return_value.insert.side_effect = fake_insert

        with patch("googleapiclient.http.MediaFileUpload", side_effect=fake_media_upload):
            res_ok = upload_youtube.upload_video(
                video_path=target_vid,
                title="Custom Verified Upload Title",
                description="Custom verified description",
                privacy="unlisted",
                confirmed=True,
                service_factory=lambda _tok: mock_yt,
            )

        self.assertTrue(res_ok["ok"], res_ok)
        self.assertEqual(res_ok["video_id"], "MOCK_YT_ID_123")
        self.assertEqual(mock_media_instances[0][0], str(target_vid.resolve()))
        self.assertEqual(captured["body"]["snippet"]["title"], "Custom Verified Upload Title")
        self.assertEqual(captured["body"]["snippet"]["description"], "Custom verified description")
        self.assertEqual(captured["body"]["status"]["privacyStatus"], "unlisted")
        self.assertNotIn("short-2-math", mock_media_instances[0][0])

    # 11. Successful local MP4 composition (with audio + captions + music + SFX)
    def test_11_successful_local_mp4_composition(self):
        raw_vid = self.tmp_root / "comp_src.mp4"
        voice_wav = self.tmp_root / "comp_voice.wav"
        out_mp4 = self.tmp_root / "comp_final.mp4"
        make_synthetic_mp4(raw_vid, duration=4.0, width=540, height=960)
        make_synthetic_wav(voice_wav, duration=2.2)

        beats = [
            {"beat": "hook", "text": "Look at this synchronized local render.", "start": 0.0, "end": 2.2},
        ]
        res = video_compositor.composite_short(
            raw_vid,
            voice_wav,
            beats,
            out_mp4,
            music_bed="lofi-warm",
            sfx_enabled=True,
            captions_enabled=True,
            target_duration=3.5,
            allow_loop=False,
            work_dir=self.tmp_root / "comp_work",
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["width"], 1080)
        self.assertEqual(res["height"], 1920)
        self.assertTrue(res["has_audio"])
        self.assertGreaterEqual(res["duration"], 2.2)
        self.assertTrue((self.tmp_root / "comp_work" / "temp_captions.ass").exists())

    # Bonus verification for Tasks 4, 5, 6 (redaction, YuNet ONNX, face upload, preset validation, env clear)
    def test_12_redaction_and_face_upload_and_env_clear(self):
        # Secret & URL redaction
        sample = "Error calling https://my-secret-box.trycloudflare.com/api with Bearer supersecret_tok_999 and sk-abc123456789xyz"
        red = pipeline_utils.redact_secrets(sample)
        self.assertNotIn("my-secret-box.trycloudflare.com", red)
        self.assertNotIn("supersecret_tok_999", red)
        self.assertNotIn("sk-abc123456789xyz", red)

        # YuNet model loaded cleanly via OpenCV
        import cv2
        yunet = ROOT / "models" / "face_detection_yunet_2023mar.onnx"
        self.assertTrue(yunet.exists() and yunet.stat().st_size == 232589)
        det = cv2.FaceDetectorYN.create(str(yunet), "", (320, 320))
        self.assertIsNotNone(det)

        # Dancing girl preset target video must exist on disk
        dg_video = Path(face_swap_engine.PRESET_TARGETS["dancing_girl"]["video_path"])
        self.assertTrue(dg_video.exists(), f"Missing preset video: {dg_video}")

        # Face upload JSON base64 works cleanly
        face_png = make_synthetic_png(self.tmp_root / "face_up.png")
        b64 = base64.b64encode(face_png.read_bytes()).decode("ascii")
        st_up, p_up = self._http_json("POST", "/api/upload-video", {
            "filename": "test_face.png",
            "data": f"data:image/png;base64,{b64}",
        })
        self.assertEqual(st_up, 200)
        self.assertTrue(p_up["ok"])
        uploaded_file = ROOT / p_up["path"]
        self.created_workspace_paths.append(uploaded_file)
        self.assertTrue(uploaded_file.exists())

        # Env clearing preserves unrelated credentials (isolated tmp_root)
        env_sandbox = self.tmp_root / "env_sandbox"
        env_sandbox.mkdir(parents=True, exist_ok=True)
        (env_sandbox / ".env").write_text("COLAB_VIDEO_ENDPOINT=https://old.trycloudflare.com\nMAITOKEN_API_KEY=keep_me_123\n", encoding="utf-8")
        with patch.object(pipeline_utils, "ROOT", env_sandbox):
            pipeline_utils.save_env_dict({}, clear_keys={"COLAB_VIDEO_ENDPOINT"})
        after = (env_sandbox / ".env").read_text(encoding="utf-8")
        self.assertIn("COLAB_VIDEO_ENDPOINT=\n", after)
        self.assertIn("MAITOKEN_API_KEY=keep_me_123", after)


if __name__ == "__main__":
    unittest.main(verbosity=2)

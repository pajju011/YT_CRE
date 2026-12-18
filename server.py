import atexit
import base64
from email.parser import BytesParser
from email.policy import default as email_default_policy
import http.server
import json
import mimetypes
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.pipeline_utils import (
    configure_utf8_io,
    load_env_dict,
    redact_secrets,
    run_subprocess_safe,
    save_env_dict,
    utf8_subprocess_env,
    validate_image_file,
    validate_media_file,
)

configure_utf8_io()

PORT = 5000
STUDIO_PROCESS = None

JOBS = {}
JOBS_LOCK = threading.Lock()


def _get_python_exe() -> str:
    venv_py = ROOT / ".venv-kokoro" / "Scripts" / "python.exe"
    return str(venv_py) if venv_py.exists() else sys.executable


def _resolve_safe_path(user_path: str) -> Path:
    p = Path(str(user_path).lstrip("/"))
    resolved = (p if p.is_absolute() else (ROOT / p)).resolve()
    try:
        resolved.relative_to(ROOT.resolve())
    except ValueError:
        raise ValueError(f"Path outside workspace is not allowed: {user_path}")
    return resolved


def set_job_status(job_id: str, **fields):
    with JOBS_LOCK:
        cur = JOBS.setdefault(job_id, {"jobId": job_id, "status": "queued", "stageIndex": 1, "stage": "queued", "statusText": "Queued...", "indeterminate": True})
        cur.update(fields)
        cur["updatedAt"] = time.time()


def append_job_log(log_path: Path, message: str):
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        clean = redact_secrets(message)
        with open(log_path, "a", encoding="utf-8", errors="replace") as f:
            f.write(f"[{ts}] {clean}\n")
    except Exception:
        pass

class StudioRequestHandler(http.server.BaseHTTPRequestHandler):

    def log_message(self, format, *args):
        sys.stderr.write(f"[{self.log_date_time_string()}] {format % args}\n")

    def send_json(self, data, status=200):
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def parse_body(self):
        content_length = int(self.headers.get("Content-Length", 0))
        if content_length > 0:
            raw = self.rfile.read(content_length).decode("utf-8")
            return json.loads(raw)
        return {}

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        if path == "/api/projects":
            self.handle_get_projects()
        elif path == "/api/project":
            proj_id = query.get("id", [""])[0]
            self.handle_get_project(proj_id)
        elif path == "/api/job-status":
            job_id = query.get("id", [""])[0]
            self.handle_get_job_status(job_id)
        elif path == "/api/cloud/capabilities":
            self.handle_get_cloud_capabilities()
        elif path == "/api/config":
            self.handle_get_config()
        elif path == "/api/voices":
            self.handle_get_voices()
        elif path == "/api/personas":
            self.handle_get_personas()
        elif path == "/api/music-beds":
            self.handle_get_music_beds()
        elif path == "/api/sfx-catalog":
            self.handle_get_sfx_catalog()
        elif path == "/api/freefield/status":
            self.handle_get_freefield_status()
        elif path == "/api/freefield/apps":
            self.handle_get_freefield_apps()
        elif path == "/api/cinema/metadata":
            self.handle_get_cinema_metadata()
        elif path == "/api/faceswap/presets":
            self.handle_get_faceswap_presets()
        elif path == "/" or path == "/index.html":
            self.serve_file(ROOT / "web/index.html")
        else:
            local_path = (ROOT / path.lstrip("/")).resolve()
            if local_path.is_file() and str(local_path).startswith(str(ROOT)):
                self.serve_file(local_path)
            else:
                self.send_error(404, "File Not Found")

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        try:
            if path == "/api/upload-video" and "multipart/form-data" in (self.headers.get("Content-Type") or "").lower():
                self.handle_upload_video_multipart()
                return

            body = self.parse_body()
            if path == "/api/save-beats":
                self.handle_save_beats(body)
            elif path == "/api/generate-voice":
                self.handle_generate_voice(body)
            elif path == "/api/sync-captions":
                self.handle_sync_captions(body)
            elif path == "/api/render":
                self.handle_render(body)
            elif path == "/api/mix-sfx":
                self.handle_mix_sfx(body)
            elif path == "/api/youtube-upload":
                self.handle_youtube_upload(body)
            elif path == "/api/create-short":
                self.handle_create_short(body)
            elif path == "/api/start-studio":
                self.handle_start_studio(body)
            elif path == "/api/config":
                self.handle_save_config(body)
            elif path == "/api/upload-video":
                self.handle_upload_video(body)
            elif path == "/api/storyboard/decompose":
                self.handle_storyboard_decompose(body)
            elif path == "/api/freefield/start":
                self.handle_start_freefield(body)
            elif path == "/api/faceswap/swap-image":
                self.handle_faceswap_image(body)
            elif path == "/api/faceswap/swap-video":
                self.handle_faceswap_video(body)
            elif path == "/api/generate-from-prompt":
                self.handle_generate_from_prompt(body)
            elif path == "/api/test-cloud":
                self.handle_test_cloud(body)
            elif path == "/api/cancel-job":
                self.handle_cancel_job(body)
            else:
                self.send_error(404, "Unknown API endpoint")
        except json.JSONDecodeError as e:
            self.send_json({"ok": False, "stage": "request_parse", "error": f"Invalid JSON request body: {e}"}, status=400)
        except Exception as e:
            self.send_json({"ok": False, "stage": "server_error", "error": redact_secrets(str(e))}, status=500)

    def handle_get_job_status(self, job_id):
        if not job_id:
            return self.send_json({"ok": False, "error": "Missing job id"}, status=400)
        with JOBS_LOCK:
            job = JOBS.get(job_id)
            if not job:
                return self.send_json({"ok": False, "error": "Job not found"}, status=404)
            return self.send_json({"ok": True, **job})

    # -------------------------------------------------------------------------
    # CONFIG & UPLOAD HANDLERS
    # -------------------------------------------------------------------------

    def handle_get_config(self):
        env = load_env_dict()
        def mask(val):
            if not val:
                return ""
            if len(val) <= 8:
                return val[:2] + "****"
            return val[:4] + "****" + val[-4:]

        self.send_json({
            "ok": True,
            "kaggleEndpoint": env.get("KAGGLE_VIDEO_ENDPOINT", ""),
            "hasKaggleToken": bool(env.get("KAGGLE_API_TOKEN")),
            "kaggleTokenMasked": mask(env.get("KAGGLE_API_TOKEN")),
            "colabEndpoint": env.get("COLAB_VIDEO_ENDPOINT", ""),
            "hasColabToken": bool(env.get("COLAB_API_TOKEN")),
            "colabTokenMasked": mask(env.get("COLAB_API_TOKEN")),
            "hunyuanEndpoint": env.get("HUNYUAN_ENDPOINT", ""),
            "freevideoEndpoint": env.get("FREEVIDEO_ENDPOINT", ""),
            "longcatEndpoint": env.get("LONGCAT_ENDPOINT", ""),
            "hasFalKey": bool(env.get("FAL_KEY")),
            "falKeyMasked": mask(env.get("FAL_KEY")),
            "hasReplicateToken": bool(env.get("REPLICATE_API_TOKEN")),
            "replicateTokenMasked": mask(env.get("REPLICATE_API_TOKEN")),
            "hasMaiTokenKey": bool(env.get("MAITOKEN_API_KEY")),
            "maiTokenKeyMasked": mask(env.get("MAITOKEN_API_KEY")),
            "hasComfyKey": bool(env.get("COMFY_API_KEY")),
            "comfyKeyMasked": mask(env.get("COMFY_API_KEY"))
        })

    def handle_save_config(self, body):
        url_keys = {"KAGGLE_VIDEO_ENDPOINT", "COLAB_VIDEO_ENDPOINT", "HUNYUAN_ENDPOINT", "FREEVIDEO_ENDPOINT", "LONGCAT_ENDPOINT", "TALKING_HEAD_ENDPOINT"}
        cred_keys = {"KAGGLE_API_TOKEN", "COLAB_API_TOKEN", "CLOUD_API_TOKEN", "FAL_KEY", "REPLICATE_API_TOKEN", "MAITOKEN_API_KEY", "COMFY_API_KEY"}
        all_keys = url_keys | cred_keys
        updates = {}
        clear_keys = set()

        for k in (body.get("clearKeys") or []):
            if k in all_keys:
                clear_keys.add(k)

        for key in url_keys:
            if key in body:
                val = str(body[key] or "").strip()
                if val == "":
                    clear_keys.add(key)
                else:
                    updates[key] = val

        for key in cred_keys:
            if key in body:
                val = str(body[key] or "").strip()
                if val != "":
                    updates[key] = val

        if updates or clear_keys:
            save_env_dict(updates, clear_keys=clear_keys)
        self.send_json({"ok": True, "cleared": sorted(clear_keys), "message": "Settings updated successfully."})

    def handle_test_cloud(self, body):
        from tools import cloud_gpu_client
        env = load_env_dict()
        provider = (body.get("provider") or "cloud").strip().lower()
        url = (body.get("url") or "").strip().rstrip("/")
        token = (body.get("token") or "").strip()

        if not url:
            if provider == "kaggle":
                url = env.get("KAGGLE_VIDEO_ENDPOINT", "").strip()
            elif provider == "colab":
                url = env.get("COLAB_VIDEO_ENDPOINT", "").strip()
        if not token:
            if provider == "kaggle":
                token = env.get("KAGGLE_API_TOKEN", "").strip() or env.get("CLOUD_API_TOKEN", "").strip()
            elif provider == "colab":
                token = env.get("COLAB_API_TOKEN", "").strip() or env.get("CLOUD_API_TOKEN", "").strip()

        res = cloud_gpu_client.probe_cloud_endpoint(url, token=token, provider_name=provider)
        if res.get("ok"):
            gpu_name = res.get("gpu_name", "Cloud GPU")
            avail = res.get("available_vram_mb", 0)
            tot = res.get("total_vram_mb", 0)
            model = res.get("loaded_model") or "ready"
            res["message"] = f"Connected to {provider.upper()} ({gpu_name}, {avail}/{tot} MB free, model: {model})"
        return self.send_json(res)

    def handle_get_cloud_capabilities(self):
        from tools import cloud_gpu_client
        env = load_env_dict()
        endpoints = cloud_gpu_client.get_configured_endpoints(env)
        providers = {}
        for pname in ("kaggle", "colab"):
            cfg = endpoints[pname]
            if cfg["url"]:
                providers[pname] = cloud_gpu_client.probe_cloud_endpoint(cfg["url"], token=cfg["token"], provider_name=pname, timeout=6.0)
            else:
                providers[pname] = {"ok": False, "configured": False, "provider": pname, "error": f"No {pname} URL configured."}
        auto_pick = cloud_gpu_client.resolve_compute_provider(compute_mode="auto", requested_category="cloud_gpu", env=env)
        self.send_json({
            "ok": True,
            "localGpu": {"name": "NVIDIA GeForce RTX 2050", "vramMb": 4096, "heavyDiffusionSupported": False},
            "providers": providers,
            "recommendedAuto": auto_pick.get("provider") if auto_pick.get("ok") else None,
            "paidConfigured": {
                "comfy": bool(env.get("COMFY_API_KEY") or env.get("COMFY_CLOUD_API_KEY")),
                "fal": bool(env.get("FAL_KEY")),
                "replicate": bool(env.get("REPLICATE_API_TOKEN")),
            },
        })

    def handle_cancel_job(self, body):
        from tools import cloud_gpu_client
        job_id = str(body.get("jobId") or "").strip()
        if not job_id:
            return self.send_json({"ok": False, "error": "Missing jobId"}, status=400)
        res = cloud_gpu_client.cancel_client_job(job_id)
        set_job_status(job_id, status="canceled", statusText="Cancellation requested by user...", indeterminate=False)
        return self.send_json({"ok": True, "jobId": job_id, **res})

    def handle_get_voices(self):
        try:
            from tools.gen_voice_multilingual import CURATED_VOICES
            self.send_json({
                "ok": True,
                "kokoro": [
                    {"id": "af_heart", "name": "Heart (Natural Female)", "lang": "English (US)"},
                    {"id": "am_adam", "name": "Adam (Deep Male)", "lang": "English (US)"},
                    {"id": "af_bella", "name": "Bella (Warm Female)", "lang": "English (US)"},
                    {"id": "am_michael", "name": "Michael (Clear Male)", "lang": "English (US)"}
                ],
                "multilingual": CURATED_VOICES
            })
        except Exception as e:
            self.send_json({"ok": False, "error": str(e)}, status=500)

    def handle_get_personas(self):
        try:
            from tools.character_consistency import get_available_personas
            self.send_json({"ok": True, "personas": get_available_personas()})
        except Exception as e:
            self.send_json({"ok": False, "error": str(e)}, status=500)

    def handle_get_music_beds(self):
        try:
            from tools.audio_ducker import get_available_music_beds
            self.send_json({"ok": True, "beds": get_available_music_beds()})
        except Exception as e:
            self.send_json({"ok": False, "error": str(e)}, status=500)

    def handle_get_sfx_catalog(self):
        try:
            from tools.auto_sound_designer import get_available_sfx
            self.send_json({"ok": True, "sfx": get_available_sfx()})
        except Exception as e:
            self.send_json({"ok": False, "error": str(e)}, status=500)

    def handle_get_freefield_status(self):
        try:
            from tools import freefield_bridge
            running = freefield_bridge.is_freefield_running()
            self.send_json({
                "ok": True,
                "running": running,
                "url": freefield_bridge.FREEFIELD_URL,
                "appsCount": 120
            })
        except Exception as e:
            self.send_json({"ok": False, "error": str(e)}, status=500)

    def handle_get_freefield_apps(self):
        try:
            from tools import freefield_bridge
            apps = freefield_bridge.get_freefield_catalog()
            self.send_json({"ok": True, "apps": apps, "count": len(apps)})
        except Exception as e:
            self.send_json({"ok": False, "error": str(e)}, status=500)

    def handle_start_freefield(self, body):
        try:
            from tools import freefield_bridge
            res = freefield_bridge.start_freefield_server()
            self.send_json(res)
        except Exception as e:
            self.send_json({"ok": False, "error": str(e)}, status=500)

    def handle_get_cinema_metadata(self):
        try:
            from tools import cinema_studio
            self.send_json({
                "ok": True,
                "camera_moves": [{"id": k, "name": v["name"], "desc": v["desc"]} for k, v in cinema_studio.CAMERA_MOVES.items()],
                "genres": [{"id": k, "name": k.title()} for k in cinema_studio.GENRES.keys()],
                "eras": [{"id": k, "name": k.title()} for k in cinema_studio.ERAS.keys()],
                "cameras": [{"id": k, "name": k.replace("_", " ").title()} for k in cinema_studio.CAMERAS.keys()],
                "lenses": [{"id": k, "name": k.replace("_", " ").title()} for k in cinema_studio.LENSES.keys()],
                "lightings": [{"id": k, "name": k.replace("_", " ").title()} for k in cinema_studio.LIGHTINGS.keys()],
                "palettes": [{"id": k, "name": k.replace("_", " ").title()} for k in cinema_studio.PALETTES.keys()],
                "presets": cinema_studio.CINEMA_PRESETS
            })
        except Exception as e:
            self.send_json({"ok": False, "error": str(e)}, status=500)

    def handle_get_faceswap_presets(self):
        try:
            from tools import face_swap_engine
            presets = []
            for k, v in face_swap_engine.PRESET_TARGETS.items():
                img_url = ""
                p = Path(v["image_path"])
                if p.exists():
                    img_url = "/" + str(p.relative_to(ROOT)).replace("\\", "/")
                vid_url = ""
                if "video_path" in v:
                    vp = Path(v["video_path"])
                    if vp.exists():
                        vid_url = "/" + str(vp.relative_to(ROOT)).replace("\\", "/")
                presets.append({
                    "id": v["id"],
                    "name": v["name"],
                    "category": v.get("category", "3d"),
                    "desc": v.get("desc", ""),
                    "imageUrl": img_url,
                    "videoUrl": vid_url
                })
            self.send_json({"ok": True, "presets": presets})
        except Exception as e:
            self.send_json({"ok": False, "error": str(e)}, status=500)

    def handle_faceswap_image(self, body):
        try:
            from tools import face_swap_engine
        except ImportError as e:
            return self.send_json({
                "ok": False,
                "stage": "missing_dependency",
                "error": f"Missing required computer-vision dependency for Face Swap: {e}. Install opencv-python and pillow in .venv-kokoro.",
            }, status=500)

        try:
            source_path_raw = body.get("sourceImage")
            source_preset = body.get("sourcePreset")
            target_preset = body.get("targetPreset", "dancing_girl")
            target_path_raw = body.get("targetImage")
            color_correct = bool(body.get("colorCorrect", True))

            if source_path_raw:
                source_path = _resolve_safe_path(source_path_raw)
            elif source_preset and source_preset in face_swap_engine.PRESET_TARGETS:
                source_path = Path(face_swap_engine.PRESET_TARGETS[source_preset]["image_path"]).resolve()
            else:
                return self.send_json({
                    "ok": False,
                    "stage": "input_validation",
                    "error": "Source face image is required. Please upload a source photo first.",
                }, status=400)

            src_check = validate_image_file(source_path)
            if not src_check.get("ok"):
                return self.send_json({"ok": False, "stage": "input_validation", "error": f"Invalid source face image: {src_check.get('error')}"}, status=400)

            if target_path_raw:
                target_path = _resolve_safe_path(target_path_raw)
            else:
                if target_preset not in face_swap_engine.PRESET_TARGETS:
                    return self.send_json({"ok": False, "stage": "input_validation", "error": f"Unknown target preset '{target_preset}'."}, status=400)
                target_path = Path(face_swap_engine.PRESET_TARGETS[target_preset]["image_path"]).resolve()

            tgt_check = validate_image_file(target_path)
            if not tgt_check.get("ok"):
                return self.send_json({"ok": False, "stage": "input_validation", "error": f"Invalid target image ({target_path}): {tgt_check.get('error')}"}, status=400)

            out_dir = ROOT / "shorts" / "faceswap-results"
            out_dir.mkdir(parents=True, exist_ok=True)
            timestamp = int(time.time() * 1000)
            out_file = out_dir / f"swap_{timestamp}_{uuid.uuid4().hex[:6]}.jpg"

            res = face_swap_engine.swap_face_cv(
                source_path,
                target_path,
                out_file,
                color_correct=color_correct
            )
            if res.get("ok"):
                url = "/" + str(out_file.relative_to(ROOT)).replace("\\", "/")
                self.send_json({"ok": True, "url": url, "details": res})
            else:
                self.send_json({"ok": False, "stage": "faceswap_image", **res}, status=400)
        except ValueError as e:
            self.send_json({"ok": False, "stage": "input_validation", "error": str(e)}, status=400)
        except Exception as e:
            self.send_json({"ok": False, "stage": "faceswap_image", "error": redact_secrets(str(e))}, status=500)

    def handle_faceswap_video(self, body):
        try:
            from tools import video_face_swapper, face_swap_engine
        except ImportError as e:
            return self.send_json({
                "ok": False,
                "stage": "missing_dependency",
                "error": f"Missing required computer-vision dependency for Video Face Swap: {e}. Install opencv-python and pillow in .venv-kokoro.",
            }, status=500)

        try:
            source_path_raw = body.get("sourceImage")
            source_preset = body.get("sourcePreset")
            target_preset = body.get("targetPreset", "dancing_girl")
            target_path_raw = body.get("targetVideo")
            duration = body.get("duration", 4.0)

            if source_path_raw:
                source_path = _resolve_safe_path(source_path_raw)
            elif source_preset and source_preset in face_swap_engine.PRESET_TARGETS:
                source_path = Path(face_swap_engine.PRESET_TARGETS[source_preset]["image_path"]).resolve()
            else:
                return self.send_json({
                    "ok": False,
                    "stage": "input_validation",
                    "error": "Source face image is required. Please upload a source photo first.",
                }, status=400)

            src_check = validate_image_file(source_path)
            if not src_check.get("ok"):
                return self.send_json({"ok": False, "stage": "input_validation", "error": f"Invalid source face image: {src_check.get('error')}"}, status=400)

            if target_path_raw:
                target_path = _resolve_safe_path(target_path_raw)
            else:
                if target_preset not in face_swap_engine.PRESET_TARGETS:
                    return self.send_json({"ok": False, "stage": "input_validation", "error": f"Unknown target preset '{target_preset}'."}, status=400)
                vpath_str = face_swap_engine.PRESET_TARGETS[target_preset].get("video_path")
                if not vpath_str:
                    return self.send_json({"ok": False, "stage": "input_validation", "error": f"Preset '{target_preset}' has no target video configured."}, status=400)
                target_path = Path(vpath_str).resolve()

            tgt_check = validate_media_file(target_path, require_video=True, require_audio=False, check_decode=False)
            if not tgt_check.get("ok"):
                return self.send_json({
                    "ok": False,
                    "stage": "input_validation",
                    "error": f"Invalid face swap target video ({target_path.name}): {tgt_check.get('error')}",
                }, status=400)

            out_dir = ROOT / "shorts" / "faceswap-results"
            out_dir.mkdir(parents=True, exist_ok=True)
            timestamp = int(time.time() * 1000)
            out_file = out_dir / f"swap_video_{timestamp}_{uuid.uuid4().hex[:6]}.mp4"

            res = video_face_swapper.swap_face_in_video(
                source_path,
                target_path,
                out_file,
                max_duration=float(duration) if duration else None
            )
            if res.get("ok"):
                url = "/" + str(out_file.relative_to(ROOT)).replace("\\", "/")
                self.send_json({"ok": True, "url": url, "details": res})
            else:
                self.send_json({"ok": False, "stage": "faceswap_video", **res}, status=400)
        except ValueError as e:
            self.send_json({"ok": False, "stage": "input_validation", "error": str(e)}, status=400)
        except Exception as e:
            self.send_json({"ok": False, "stage": "faceswap_video", "error": redact_secrets(str(e))}, status=500)

    def handle_storyboard_decompose(self, body):
        try:
            from tools.storyboard_engine import decompose_story
            from tools.character_consistency import BUILTIN_PERSONAS
            prompt = body.get("prompt", "Adventures in the crystal cave")
            persona_id = body.get("persona", "3d_cartoon")
            scenes_count = int(body.get("scenesCount", 4))
            p_info = BUILTIN_PERSONAS.get(persona_id, BUILTIN_PERSONAS["3d_cartoon"])
            scenes = decompose_story(prompt, p_info["name"], scenes_count)
            self.send_json({"ok": True, "scenes": scenes, "persona": p_info})
        except Exception as e:
            self.send_json({"ok": False, "error": redact_secrets(str(e))}, status=500)

    def _save_uploaded_bytes(self, filename: str, raw_bytes: bytes):
        if not raw_bytes:
            return self.send_json({"ok": False, "stage": "upload", "error": "Uploaded file is empty."}, status=400)
        safe_name = re.sub(r'[^a-zA-Z0-9_\-\.]', '_', Path(filename).name) or "upload.bin"
        ts = int(time.time() * 1000)
        dest_name = f"{ts}_{uuid.uuid4().hex[:6]}_{safe_name}"
        dest_path = ROOT / "media" / "uploads" / dest_name
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(raw_bytes)
        rel_url = f"/media/uploads/{dest_name}"
        self.send_json({
            "ok": True,
            "filename": dest_name,
            "videoUrl": rel_url,
            "path": str(dest_path.relative_to(ROOT)).replace("\\", "/")
        })

    def handle_upload_video_multipart(self):
        content_length = int(self.headers.get("Content-Length", 0))
        if content_length <= 0:
            return self.send_json({"ok": False, "stage": "upload", "error": "Empty upload body."}, status=400)
        raw_body = self.rfile.read(content_length)
        ct_header = self.headers.get("Content-Type", "")
        msg_bytes = f"Content-Type: {ct_header}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8") + raw_body
        msg = BytesParser(policy=email_default_policy).parsebytes(msg_bytes)
        if not msg.is_multipart():
            return self.send_json({"ok": False, "stage": "upload", "error": "Expected multipart/form-data payload."}, status=400)
        for part in msg.iter_parts():
            disp = part.get("Content-Disposition", "")
            if "filename=" in disp or part.get_filename():
                fname = part.get_filename() or "uploaded_file.bin"
                payload = part.get_payload(decode=True) or b""
                return self._save_uploaded_bytes(fname, payload)
        return self.send_json({"ok": False, "stage": "upload", "error": "No file field found in multipart upload."}, status=400)

    def handle_upload_video(self, body):
        filename = body.get("filename", "uploaded_clip.mp4")
        base64_data = body.get("data", "")
        if not base64_data:
            return self.send_json({"ok": False, "stage": "upload", "error": "Missing base64 'data' payload."}, status=400)
        if "," in base64_data:
            base64_data = base64_data.split(",", 1)[1]
        raw_bytes = base64.b64decode(base64_data)
        return self._save_uploaded_bytes(filename, raw_bytes)

    # -------------------------------------------------------------------------
    # API HANDLERS
    # -------------------------------------------------------------------------

    def get_project_dir(self, proj_id):
        if not proj_id:
            return None
        candidates = [
            ROOT / "shorts" / "jobs" / proj_id,
            ROOT / "shorts" / proj_id,
            ROOT / "ai-shorts" / proj_id,
            ROOT / "vox-shorts" / proj_id,
        ]
        for c in candidates:
            if c.exists() and c.is_dir():
                return c
        return None

    def handle_get_projects(self):
        projects = []
        scan_dirs = [
            (ROOT / "shorts", "tsx"),
            (ROOT / "ai-shorts", "generative"),
            (ROOT / "vox-shorts", "vox")
        ]

        for base_dir, track in scan_dirs:
            if not base_dir.exists():
                continue
            for item in sorted(base_dir.iterdir()):
                if item.is_dir() and not item.name.startswith(".") and item.name != "jobs":
                    beats_file = item / "beats.json"
                    scenes_file = item / "scenes.json"
                    target_file = beats_file if beats_file.exists() else (scenes_file if scenes_file.exists() else None)
                    
                    title = item.name
                    duration_sec = 42
                    comp_id = ""

                    if target_file:
                        try:
                            with open(target_file, encoding="utf-8") as f:
                                data = json.load(f)
                                title = data.get("title", title)
                                duration_sec = data.get("format", {}).get("durationSec", 42)
                                comp_id = data.get("composition", "")
                        except Exception:
                            pass

                    voice_file = item / "output" / "kokoro" / "voice.wav"
                    has_voice = voice_file.exists()

                    has_video = False
                    output_dir = item / "output"
                    if output_dir.exists():
                        has_video = any(output_dir.glob("*.mp4"))

                    projects.append({
                        "id": item.name,
                        "title": title,
                        "track": track,
                        "durationSec": duration_sec,
                        "composition": comp_id,
                        "hasVoice": has_voice,
                        "hasVideo": has_video,
                        "path": str(item.relative_to(ROOT)).replace("\\", "/")
                    })

        self.send_json({"ok": True, "projects": projects})

    def handle_get_project(self, proj_id):
        pdir = self.get_project_dir(proj_id)
        if not pdir:
            self.send_json({"ok": False, "error": f"Project {proj_id} not found"}, status=404)
            return

        beats_file = pdir / "beats.json"
        scenes_file = pdir / "scenes.json"
        manifest_file = beats_file if beats_file.exists() else scenes_file

        data = {}
        if manifest_file and manifest_file.exists():
            with open(manifest_file, encoding="utf-8") as f:
                data = json.load(f)

        script_file = pdir / "script.md"
        script_text = script_file.read_text(encoding="utf-8") if script_file.exists() else ""

        self.send_json({
            "ok": True,
            "id": proj_id,
            "manifest": data,
            "script": script_text
        })

    def handle_save_beats(self, body):
        proj_id = body.get("id")
        beats = body.get("beats")
        pdir = self.get_project_dir(proj_id)
        if not pdir or not beats:
            self.send_json({"ok": False, "error": "Invalid project or payload"}, status=400)
            return

        beats_file = pdir / "beats.json"
        with open(beats_file, "w", encoding="utf-8") as f:
            json.dump(beats, f, indent=2, ensure_ascii=False)

        self.send_json({"ok": True, "message": "beats.json updated"})

    def handle_generate_voice(self, body):
        proj_id = body.get("id")
        voice = body.get("voice", "af_heart")
        speed = float(body.get("speed", 1.0))
        pdir = self.get_project_dir(proj_id)
        if not pdir:
            self.send_json({"ok": False, "error": f"Project {proj_id} not found"}, status=404)
            return

        rel_proj = str(pdir.relative_to(ROOT)).replace("\\", "/")
        cmd = [sys.executable, str(ROOT / "tools" / "gen_voice_kokoro.py"), "--project", rel_proj, "--voice", voice, "--speed", str(speed)]
        res = subprocess.run(cmd, cwd=str(ROOT), env=utf8_subprocess_env(), capture_output=True, text=True, encoding="utf-8", errors="replace")
        if res.returncode == 0:
            self.send_json({"ok": True, "message": "Voice generated successfully"})
        else:
            self.send_json({"ok": False, "error": res.stderr or res.stdout}, status=500)

    def handle_sync_captions(self, body):
        proj_id = body.get("id")
        pdir = self.get_project_dir(proj_id)
        if not pdir:
            self.send_json({"ok": False, "error": f"Project {proj_id} not found"}, status=404)
            return

        rel_proj = str(pdir.relative_to(ROOT)).replace("\\", "/")
        cmd = [sys.executable, str(ROOT / "tools" / "update_kokoro_captions.py"), "--project", rel_proj]
        res = subprocess.run(cmd, cwd=str(ROOT), env=utf8_subprocess_env(), capture_output=True, text=True, encoding="utf-8", errors="replace")
        if res.returncode == 0:
            self.send_json({"ok": True, "message": "Captions synced into vo.gen.ts"})
        else:
            self.send_json({"ok": False, "error": res.stderr or res.stdout}, status=500)

    def handle_render(self, body):
        proj_id = body.get("id")
        comp_id = body.get("composition")
        pdir = self.get_project_dir(proj_id)

        remotion_dir = ROOT / "remotion"
        npm_cmd = "npm.cmd" if sys.platform == "win32" else "npm"

        render_args = [npm_cmd, "run", "render"]
        if comp_id:
            render_args.extend(["--", comp_id])

        res = subprocess.run(render_args, cwd=str(remotion_dir), env=utf8_subprocess_env(), capture_output=True, text=True, encoding="utf-8", errors="replace")
        if res.returncode == 0:
            self.send_json({"ok": True, "message": "Render completed", "output": res.stdout})
        else:
            self.send_json({"ok": False, "error": res.stderr or res.stdout}, status=500)

    def handle_mix_sfx(self, body):
        proj_id = body.get("id")
        pdir = self.get_project_dir(proj_id)
        if not pdir:
            self.send_json({"ok": False, "error": f"Project {proj_id} not found"}, status=404)
            return

        rel_proj = str(pdir.relative_to(ROOT)).replace("\\", "/")
        cmd = [sys.executable, str(ROOT / "tools" / "mix_sfx.py"), rel_proj]
        res = subprocess.run(cmd, cwd=str(ROOT), env=utf8_subprocess_env(), capture_output=True, text=True, encoding="utf-8", errors="replace")
        if res.returncode == 0:
            self.send_json({"ok": True, "message": "SFX mixed successfully", "output": res.stdout})
        else:
            self.send_json({"ok": False, "error": res.stderr or res.stdout}, status=500)

    def handle_youtube_upload(self, body):
        video_raw = (body.get("videoPath") or body.get("videoUrl") or "").strip()
        title = (body.get("title") or "").strip()
        description = (body.get("description") or "").strip()
        privacy = (body.get("privacy") or "private").strip().lower()
        confirmed = bool(body.get("confirmed", False))
        dry_run = bool(body.get("dryRun", False))

        if not confirmed:
            return self.send_json({"ok": False, "stage": "confirmation_required", "error": "Explicit user confirmation is required before YouTube upload."}, status=400)
        if not video_raw:
            return self.send_json({"ok": False, "stage": "input_validation", "error": "Selected video path is required for YouTube upload."}, status=400)
        if not title:
            return self.send_json({"ok": False, "stage": "input_validation", "error": "Video title is required for YouTube upload."}, status=400)

        try:
            vpath = _resolve_safe_path(video_raw)
        except ValueError as e:
            return self.send_json({"ok": False, "stage": "input_validation", "error": str(e)}, status=400)

        vcheck = validate_media_file(vpath, require_video=True, require_audio=False, min_duration=0.2, min_bytes=1024, check_decode=True)
        if not vcheck.get("ok"):
            return self.send_json({"ok": False, "stage": "media_validation", "error": f"Selected video is invalid: {vcheck.get('error')}"}, status=400)

        cmd = [
            _get_python_exe(),
            str(ROOT / "upload_youtube.py"),
            "--video", str(vpath),
            "--title", title,
            "--description", description,
            "--privacy", privacy,
            "--confirm",
        ]
        if dry_run:
            cmd.append("--dry-run")

        rc, out, err = run_subprocess_safe(cmd, cwd=ROOT, timeout=300)
        if rc == 0:
            try:
                parsed = json.loads(out)
                return self.send_json(parsed)
            except Exception:
                return self.send_json({"ok": True, "message": "Uploaded to YouTube!", "output": out})
        return self.send_json({"ok": False, "stage": "youtube_upload", "error": err or out or f"YouTube uploader exited with code {rc}"}, status=500)

    def handle_create_short(self, body):
        title = body.get("title", "New AI Short")
        track = body.get("track", "shorts")
        safe_name = re.sub(r'[^a-zA-Z0-9_\-]', '', title.lower().replace(" ", "-"))
        new_id = f"short-{int(time.time() % 10000)}-{safe_name}"

        target_dir = ROOT / track / new_id
        target_dir.mkdir(parents=True, exist_ok=True)
        (target_dir / "output" / "kokoro").mkdir(parents=True, exist_ok=True)

        template_beats = {
            "id": new_id,
            "title": title,
            "composition": "".join(w.capitalize() for w in re.split(r"[-_]", new_id)),
            "format": {
                "width": 1080,
                "height": 1920,
                "fps": 30,
                "durationSec": 42
            },
            "vo": [
                { "beat": "hook", "text": f"{title}. Watch this trick.", "start": 0.4, "end": 3.2 },
                { "beat": "setup", "text": "Normally this takes paper and ten seconds.", "start": 3.5, "end": 7.0 },
                { "beat": "quiz", "text": "Can you calculate the answer in your head?", "start": 7.2, "end": 12.0 },
                { "beat": "reveal", "text": "Here is the shortcut. Separate the digits and add them.", "start": 12.5, "end": 20.0 },
                { "beat": "twist", "text": "And it works for any two-digit number instantly.", "start": 20.5, "end": 30.0 },
                { "beat": "loop", "text": "Try it right now with sixty-three times eleven.", "start": 30.5, "end": 40.0 }
            ]
        }

        with open(target_dir / "beats.json", "w", encoding="utf-8") as f:
            json.dump(template_beats, f, indent=2, ensure_ascii=False)

        (target_dir / "script.md").write_text(f"# {title}\n\nGenerated via VideoGenerator Studio.\n", encoding="utf-8")
        self.send_json({"ok": True, "message": f"Created short {new_id}"})

    def handle_start_studio(self, body):
        global STUDIO_PROCESS
        remotion_dir = ROOT / "remotion"
        npm_cmd = "npm.cmd" if sys.platform == "win32" else "npm"

        if "STUDIO_PROCESS" not in globals() or STUDIO_PROCESS is None or STUDIO_PROCESS.poll() is not None:
            STUDIO_PROCESS = subprocess.Popen([npm_cmd, "run", "studio"], cwd=str(remotion_dir))

        self.send_json({"ok": True, "url": "http://localhost:3000", "message": "Remotion Studio launching at http://localhost:3000"})

    def handle_generate_from_prompt(self, body):
        raw_prompt = (body.get("prompt") or "").strip()
        prompt = raw_prompt or "A cinematic photorealistic video scene with smooth natural motion"
        category = (body.get("category") or "cloud_gpu").lower()
        voice = body.get("voice") or "af_heart"
        speed = float(body.get("speed", 1.0))
        sfx = bool(body.get("sfx", True))
        music = body.get("music") or "lofi-warm"
        captions = bool(body.get("captions", False))
        allow_loop = bool(body.get("allowLoop", False))
        imported_video_path = body.get("videoPath")

        req_job_id = re.sub(r'[^a-zA-Z0-9_\-]', '', str(body.get("jobId") or ""))
        job_id = req_job_id or f"job_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
        job_dir = ROOT / "shorts" / "jobs" / job_id
        if job_dir.exists():
            job_id = f"{job_id}_{uuid.uuid4().hex[:6]}"
            job_dir = ROOT / "shorts" / "jobs" / job_id

        raw_dir = job_dir / "raw"
        scenes_dir = job_dir / "scenes"
        work_dir = job_dir / "work"
        for d in (job_dir, raw_dir, scenes_dir, work_dir):
            d.mkdir(parents=True, exist_ok=True)

        log_path = job_dir / "generation.log"
        beats_file = job_dir / "beats.json"
        script_file = job_dir / "script.json"
        voice_out_wav = job_dir / "voice.wav"
        timings_json = job_dir / "timings.json"
        final_short_path = job_dir / "final_short.mp4"

        def fail_job(stage: str, error_msg: str, status_code: int = 500):
            safe_err = redact_secrets(error_msg)
            append_job_log(log_path, f"FAILED [{stage}]: {safe_err}")
            set_job_status(job_id, status="failed", stage=stage, statusText=safe_err, error=safe_err, indeterminate=False)
            return self.send_json({"ok": False, "jobId": job_id, "stage": stage, "error": safe_err}, status=status_code)

        set_job_status(job_id, status="running", stageIndex=1, stage="script_and_validation", statusText="Preparing isolated job workspace & script...", indeterminate=True)
        append_job_log(log_path, f"Started job={job_id} category={category} voice={voice} captions={captions} music={music} sfx={sfx}")

        from tools.gen_hunyuan import parse_duration_from_prompt
        req_dur = body.get("duration")
        if req_dur and float(req_dur) > 0:
            prompt_dur = parse_duration_from_prompt(prompt, 0.0)
            target_duration = prompt_dur if re.search(r'\b\d+\s*[- ]?\s*seconds?\b', prompt, re.IGNORECASE) else float(req_dur)
        else:
            target_duration = parse_duration_from_prompt(prompt, 10.0)

        is_visual_spec = any(tag in prompt.lower() for tag in ["no cgi", "24fps", "4k resolution", "no animation", "no distorted", "shallow depth of field", "duration exactly", "shot on a"])
        skip_voice = (voice == "none") or (is_visual_spec and category in ["cloud_gpu", "hunyuan", "wan", "kling", "freevideo", "longcat"])

        if category == "avatar" and voice == "none":
            return fail_job("input_validation", "Talking Avatar mode requires a spoken voiceover (select a voice instead of 'No Voiceover').", status_code=400)

        custom_title = (prompt[:48].strip() + "...") if len(prompt) > 48 else prompt
        custom_scenes = None
        custom_vo = [{"beat": "scene", "text": prompt, "start": 0.2, "end": max(3.0, min(target_duration, 5.0))}]

        if category == "storyboard":
            custom_title = "Multi-Scene Storyboard"
            persona_id = body.get("persona", "3d_cartoon")
            scenes_count = int(body.get("scenesCount", 4))
            custom_scenes = body.get("scenes")
            if not custom_scenes:
                from tools.storyboard_engine import decompose_story
                from tools.character_consistency import BUILTIN_PERSONAS
                p_info = BUILTIN_PERSONAS.get(persona_id, BUILTIN_PERSONAS["3d_cartoon"])
                custom_scenes = decompose_story(prompt, p_info["name"], scenes_count)
            cur_t = 0.0
            custom_vo = []
            for i, s in enumerate(custom_scenes):
                sdur = float(s.get("duration", 4.0))
                custom_vo.append({
                    "beat": s.get("beat", f"scene_{i+1}"),
                    "text": s.get("narration", s.get("text", "")),
                    "start": round(cur_t, 2),
                    "end": round(cur_t + sdur, 2),
                })
                cur_t += sdur

        bdata = {"title": custom_title, "format": {"width": 1080, "height": 1920, "fps": 30, "durationSec": target_duration}, "vo": custom_vo}
        if not skip_voice and category not in ("storyboard", "avatar"):
            try:
                from tools import maitoken_client
                ai_script = maitoken_client.generate_script(prompt, category)
                if ai_script and "vo" in ai_script:
                    bdata["title"] = ai_script.get("title", custom_title)
                    bdata["vo"] = ai_script["vo"]
            except Exception as e:
                append_job_log(log_path, f"Script generator warning (using prompt script): {e}")

        beats_file.write_text(json.dumps(bdata, indent=2, ensure_ascii=False), encoding="utf-8")
        script_file.write_text(json.dumps({
            "jobId": job_id,
            "prompt": prompt,
            "category": category,
            "targetDuration": target_duration,
            "voice": voice,
            "speed": speed,
            "music": music,
            "sfx": sfx,
            "captions": captions,
            "allowLoop": allow_loop,
            "title": bdata["title"],
            "vo": bdata["vo"],
        }, indent=2, ensure_ascii=False), encoding="utf-8")

        py_exe = _get_python_exe()
        is_edge = "-" in voice

        # 2. Voiceover Generation (strictly checked; never silent fallback)
        if skip_voice:
            set_job_status(job_id, stageIndex=2, stage="voice_generation", statusText="Skipping voiceover (ambient/visual mode)...", indeterminate=True)
            append_job_log(log_path, "Voice generation skipped (voice=none or visual-spec prompt).")
        elif is_edge:
            set_job_status(job_id, stageIndex=2, stage="voice_generation", statusText=f"Synthesizing Edge-TTS neural voice ({voice})...", indeterminate=True)
            full_text = prompt if category == "avatar" and prompt else (" ".join(item.get("text", "") for item in bdata.get("vo", [])) or prompt)
            cmd_voice = [
                py_exe, str(ROOT / "tools" / "gen_voice_multilingual.py"),
                "--text", full_text,
                "--voice", voice,
                "--speed", str(speed),
                "--out", str(voice_out_wav),
                "--timings", str(timings_json),
            ]
            rc, out, err = run_subprocess_safe(cmd_voice, cwd=ROOT, timeout=120)
            append_job_log(log_path, f"Edge-TTS rc={rc} out={out[-400:]} err={err[-400:]}")
            if rc != 0:
                stage = "missing_dependency" if "No module named" in err else "voice_generation"
                return fail_job(stage, f"Voice generation (Edge-TTS) failed: {err or out or f'exit code {rc}'}")
            vcheck = validate_media_file(voice_out_wav, require_video=False, require_audio=True, min_duration=0.1, min_bytes=256)
            if not vcheck.get("ok"):
                return fail_job("voice_generation", f"Edge-TTS produced invalid voice audio: {vcheck.get('error')}")
            if timings_json.exists():
                try:
                    w_list = json.loads(timings_json.read_text(encoding="utf-8"))
                    from tools.gen_voice_multilingual import words_to_vo_beats
                    vo_beats = words_to_vo_beats(w_list)
                    if vo_beats:
                        bdata = json.loads(beats_file.read_text(encoding="utf-8"))
                        bdata["vo"] = vo_beats
                        beats_file.write_text(json.dumps(bdata, indent=2, ensure_ascii=False), encoding="utf-8")
                except Exception as e:
                    append_job_log(log_path, f"Timings sync warning: {e}")
                    if captions:
                        return fail_job("caption_generation", f"Failed to synchronize caption timings: {e}")
        else:
            set_job_status(job_id, stageIndex=2, stage="voice_generation", statusText=f"Synthesizing Kokoro neural voice ({voice})...", indeterminate=True)
            cmd_voice = [
                py_exe, str(ROOT / "tools" / "gen_voice_kokoro.py"),
                "--beats", str(beats_file),
                "--out", str(voice_out_wav),
                "--timings", str(timings_json),
                "--voice", voice,
                "--speed", str(speed),
            ]
            rc, out, err = run_subprocess_safe(cmd_voice, cwd=ROOT, timeout=180)
            append_job_log(log_path, f"Kokoro rc={rc} out={out[-400:]} err={err[-400:]}")
            if rc != 0:
                stage = "missing_dependency" if "No module named" in err or "Missing Kokoro model" in err else "voice_generation"
                return fail_job(stage, f"Voice generation (Kokoro) failed: {err or out or f'exit code {rc}'}")
            vcheck = validate_media_file(voice_out_wav, require_video=False, require_audio=True, min_duration=0.1, min_bytes=256)
            if not vcheck.get("ok"):
                return fail_job("voice_generation", f"Kokoro produced invalid voice audio: {vcheck.get('error')}")

        # Reload updated metadata after TTS
        bdata = json.loads(beats_file.read_text(encoding="utf-8"))
        title = bdata.get("title", custom_title)
        script_text = " ".join(item.get("text", "") for item in bdata.get("vo", []))
        script_file.write_text(json.dumps({
            **json.loads(script_file.read_text(encoding="utf-8")),
            "title": title,
            "vo": bdata.get("vo", []),
            "script": script_text,
        }, indent=2, ensure_ascii=False), encoding="utf-8")

        # 3. Video Generation / Input Resolution (isolated inside job_dir)
        compute_mode = (body.get("computeMode") or "auto").strip().lower()
        requested_model = (body.get("model") or "auto").strip()
        active_provider = compute_mode
        set_job_status(job_id, stageIndex=3, stage="video_generation", statusText=f"Generating / validating visual footage ({category})...", provider=active_provider, indeterminate=True)
        raw_video = None

        if imported_video_path:
            active_provider = "local_upload"
            try:
                p_imp = _resolve_safe_path(imported_video_path)
            except ValueError as e:
                return fail_job("input_validation", str(e), status_code=400)
            imp_check = validate_media_file(p_imp, require_video=True, require_audio=False, min_duration=0.2, check_decode=True)
            if not imp_check.get("ok"):
                return fail_job(imp_check.get("stage", "media_validation"), f"Uploaded/selected video is invalid: {imp_check.get('error')}", status_code=400)
            raw_video = p_imp
            append_job_log(log_path, f"Using uploaded video: {p_imp.name} ({imp_check['duration']:.2f}s)")

        elif category == "avatar":
            active_provider = "avatar"
            avatar_img_path = body.get("avatarPath")
            demo_preset = body.get("demoAsset")
            if avatar_img_path:
                try:
                    p_img = _resolve_safe_path(avatar_img_path)
                except ValueError as e:
                    return fail_job("input_validation", str(e), status_code=400)
            elif demo_preset:
                try:
                    p_img = _resolve_safe_path(demo_preset)
                except ValueError as e:
                    return fail_job("input_validation", str(e), status_code=400)
            else:
                return fail_job("input_validation", "Portrait image is required for Talking Avatar mode. Please upload a portrait photo.", status_code=400)

            img_check = validate_image_file(p_img)
            if not img_check.get("ok"):
                return fail_job("input_validation", f"Invalid avatar portrait image: {img_check.get('error')}", status_code=400)

            out_avatar_mp4 = raw_dir / "avatar_raw.mp4"
            cmd_avatar = [
                py_exe, str(ROOT / "tools" / "gen_talking_avatar.py"),
                "--image", str(p_img),
                "--audio", str(voice_out_wav),
                "--out", str(out_avatar_mp4),
            ]
            if body.get("allowLocalAvatar"):
                cmd_avatar.append("--allow-local-fallback")
            rc, out, err = run_subprocess_safe(cmd_avatar, cwd=ROOT, timeout=360)
            append_job_log(log_path, f"Avatar rc={rc} out={out[-400:]} err={err[-400:]}")
            if rc != 0 or not out_avatar_mp4.exists():
                return fail_job("video_generation", f"Talking Avatar generation failed: {err or out or f'exit code {rc}'}")
            raw_video = out_avatar_mp4

        elif category == "storyboard":
            active_provider = "storyboard"
            persona_id = body.get("persona", "3d_cartoon")
            scenes_count = int(body.get("scenesCount", 4))
            c_scenes = body.get("scenes") or custom_scenes
            from tools.storyboard_engine import build_storyboard
            res_sb = build_storyboard(prompt, job_dir, persona_id=persona_id, scene_count=scenes_count, custom_scenes=c_scenes)
            append_job_log(log_path, f"Storyboard result ok={res_sb.get('ok')} stage={res_sb.get('stage')} err={res_sb.get('error')}")
            if not res_sb.get("ok"):
                return fail_job(res_sb.get("stage", "video_generation"), res_sb.get("error") or "Storyboard generation failed.")
            raw_video = Path(res_sb["raw_video"])

        elif category in ["cinema", "cinema-video"]:
            active_provider = "cinema_local"
            from tools.cinema_studio import generate_cinema_short
            res_cin = generate_cinema_short(
                prompt,
                raw_dir,
                camera_move=body.get("cameraMove", "dolly_in"),
                genre=body.get("genre", "general"),
                era=body.get("era", "modern"),
                camera=body.get("camera", "arri"),
                lens=body.get("lens", "anamorphic"),
                lighting=body.get("lighting", "cinematic"),
                palette=body.get("palette", "teal_orange"),
                duration=target_duration,
            )
            append_job_log(log_path, f"Cinema result ok={res_cin.get('ok')} stage={res_cin.get('stage')} err={res_cin.get('error')}")
            if not res_cin.get("ok"):
                return fail_job(res_cin.get("stage", "video_generation"), res_cin.get("error") or "Cinema Studio generation failed.")
            raw_video = Path(res_cin["raw_video"])

        elif category in ["cloud_gpu", "hunyuan", "freevideo", "longcat", "wan", "kling"]:
            from tools import cloud_gpu_client
            env = load_env_dict()
            # Resolve explicit model if caller picked a specific core without overriding model parameter
            core_model_map = {
                "hunyuan": "hunyuan-video",
                "freevideo": "freevideo",
                "longcat": "longcat-video",
            }
            eff_model = requested_model
            if eff_model == "auto" and category in core_model_map:
                eff_model = core_model_map[category]

            prov_res = cloud_gpu_client.resolve_compute_provider(
                compute_mode=compute_mode,
                requested_category=category,
                requested_model=eff_model,
                env=env,
            )
            if not prov_res.get("ok"):
                return fail_job(prov_res.get("stage", "gpu_connection"), prov_res.get("error") or "No compatible compute provider available.")

            active_provider = prov_res["provider"]
            append_job_log(log_path, f"Resolved compute provider={active_provider} model={prov_res.get('model')}")
            set_job_status(job_id, provider=active_provider, statusText=f"Connected to {active_provider.upper()} ({prov_res.get('capabilities', {}).get('gpu_name', 'GPU')})...")

            if active_provider in ("kaggle", "colab"):
                out_cloud = raw_dir / f"{active_provider}_raw.mp4"

                def _cloud_prog(prog_val: float, msg_text: str):
                    set_job_status(
                        job_id,
                        stageIndex=3,
                        stage="video_generation",
                        provider=active_provider,
                        progress=round(float(prog_val), 3),
                        statusText=f"[{active_provider.upper()}] {msg_text}",
                        indeterminate=False,
                    )

                res_seg = cloud_gpu_client.generate_segmented_video(
                    endpoint_url=prov_res["endpoint"],
                    prompt=prompt,
                    out_path=out_cloud,
                    raw_dir=raw_dir,
                    total_duration=target_duration,
                    model=prov_res.get("model") or "auto",
                    aspect_ratio=body.get("aspectRatio", "9:16"),
                    token=prov_res.get("token", ""),
                    client_job_id=job_id,
                    progress_cb=_cloud_prog,
                )
                cloud_gpu_client.clear_client_job(job_id)
                append_job_log(log_path, f"Cloud segmented result ok={res_seg.get('ok')} stage={res_seg.get('stage')} err={res_seg.get('error')}")
                if not res_seg.get("ok"):
                    return fail_job(res_seg.get("stage", "video_generation"), res_seg.get("error") or "Cloud GPU generation failed.")
                raw_video = out_cloud

            elif active_provider == "paid":
                if category in ["wan", "kling"]:
                    out_comfy = raw_dir / f"{category}_raw.mp4"
                    from tools import comfy_client
                    model_name = "kling/kling-3.0-turbo" if category == "kling" else "wan/wan2.5-t2v-preview"
                    res_cf = comfy_client.generate_video(prompt, out_comfy, model=model_name, duration=int(target_duration))
                    append_job_log(log_path, f"Comfy Router ok={res_cf.get('ok')} err={res_cf.get('error')}")
                    if not res_cf.get("ok") or not out_comfy.exists():
                        return fail_job("video_generation", f"Comfy Router failed: {res_cf.get('error') or 'No video returned'}")
                    raw_video = out_comfy
                elif category == "hunyuan":
                    out_hunyuan = raw_dir / "hunyuan_raw.mp4"
                    prov_flag = "fal" if env.get("FAL_KEY") else "replicate"
                    cmd_hunyuan = [py_exe, str(ROOT / "tools" / "gen_hunyuan.py"), "--prompt", prompt, "--out", str(out_hunyuan), "--provider", prov_flag, "--duration", str(target_duration)]
                    rc, out, err = run_subprocess_safe(cmd_hunyuan, cwd=ROOT, timeout=900)
                    append_job_log(log_path, f"Hunyuan paid rc={rc} out={out[-400:]} err={err[-400:]}")
                    if rc != 0 or not out_hunyuan.exists():
                        return fail_job("video_generation", f"HunyuanVideo failed: {err or out or f'exit code {rc}'}")
                    raw_video = out_hunyuan
                elif category == "freevideo":
                    out_freevideo = raw_dir / "freevideo_raw.mp4"
                    cmd_fv = [py_exe, str(ROOT / "tools" / "gen_freevideo.py"), "--prompt", prompt, "--out", str(out_freevideo), "--provider", "fal", "--duration", str(target_duration)]
                    rc, out, err = run_subprocess_safe(cmd_fv, cwd=ROOT, timeout=900)
                    append_job_log(log_path, f"FreeVideo paid rc={rc} out={out[-400:]} err={err[-400:]}")
                    if rc != 0 or not out_freevideo.exists():
                        return fail_job("video_generation", f"FreeVideo failed: {err or out or f'exit code {rc}'}")
                    raw_video = out_freevideo
                else:
                    return fail_job("provider_configuration", f"Category '{category}' has no configured paid API backend.")

        else:
            return fail_job("input_validation", f"Unsupported generation core '{category}'.", status_code=400)

        # Validate raw video strictly before compositing
        raw_check = validate_media_file(raw_video, require_video=True, require_audio=False, min_duration=0.1, check_decode=True)
        if not raw_check.get("ok"):
            return fail_job(raw_check.get("stage", "media_validation"), f"Generated raw video failed validation: {raw_check.get('error')}")

        # 4. Compositing & Validation (never return raw_video if compositing fails)
        set_job_status(job_id, stageIndex=4, stage="ffmpeg_compositing", statusText="Compositing video, audio bed, SFX & validating MP4...", indeterminate=True)
        audio_arg = str(voice_out_wav) if (not skip_voice and voice_out_wav.exists()) else "none"
        cmd_comp = [
            py_exe, str(ROOT / "tools" / "video_compositor.py"),
            "--video", str(raw_video),
            "--audio", audio_arg,
            "--beats", str(beats_file),
            "--out", str(final_short_path),
            "--work-dir", str(work_dir),
            "--music", str(music),
            "--duration", str(target_duration),
        ]
        if sfx and not skip_voice:
            cmd_comp.append("--sfx")
        else:
            cmd_comp.append("--no-sfx")
        if captions:
            cmd_comp.append("--captions")
        else:
            cmd_comp.append("--no-captions")
        if allow_loop:
            cmd_comp.append("--allow-loop")

        rc_c, out_c, err_c = run_subprocess_safe(cmd_comp, cwd=ROOT, timeout=300)
        append_job_log(log_path, f"Compositor rc={rc_c} out={out_c[-500:]} err={err_c[-500:]}")
        if rc_c != 0 or not final_short_path.exists():
            stage = "ffmpeg_compositing"
            err_msg = err_c or out_c or f"Compositor exited with code {rc_c}"
            for line in reversed((err_c or "").splitlines()):
                line = line.strip()
                if line.startswith("{") and '"error"' in line:
                    try:
                        parsed_err = json.loads(line)
                        stage = parsed_err.get("stage", stage)
                        err_msg = parsed_err.get("error", err_msg)
                        break
                    except Exception:
                        pass
            return fail_job(stage, err_msg)

        has_audio_track = (audio_arg != "none") or (sfx and not skip_voice) or (str(music).lower() not in ("none", "off", "disabled")) or bool(raw_check.get("has_audio"))
        final_check = validate_media_file(final_short_path, require_video=True, require_audio=has_audio_track, min_duration=0.2, min_bytes=2048, check_decode=True)
        if not final_check.get("ok"):
            return fail_job(final_check.get("stage", "media_validation"), f"Final MP4 validation failed: {final_check.get('error')}")

        video_url = "/" + str(final_short_path.relative_to(ROOT)).replace("\\", "/")
        voice_url = ("/" + str(voice_out_wav.relative_to(ROOT)).replace("\\", "/")) if voice_out_wav.exists() else None
        log_url = "/" + str(log_path.relative_to(ROOT)).replace("\\", "/")

        set_job_status(job_id, status="done", stageIndex=5, stage="completed", statusText="Video ready & validated.", provider=active_provider, progress=1.0, videoUrl=video_url, indeterminate=False)
        append_job_log(log_path, f"COMPLETED provider={active_provider} final_short={final_short_path.name} duration={final_check['duration']:.2f}s size={final_check['size']}")

        self.send_json({
            "ok": True,
            "jobId": job_id,
            "id": job_id,
            "provider": active_provider,
            "title": title,
            "script": script_text,
            "videoUrl": video_url,
            "voiceUrl": voice_url,
            "logUrl": log_url,
            "duration": final_check["duration"],
            "note": ""
        })

    # -------------------------------------------------------------------------
    # STATIC FILE SERVING WITH RANGE SUPPORT (FOR VIDEO SEEKING)
    # -------------------------------------------------------------------------

    def serve_file(self, file_path: Path):
        try:
            file_size = file_path.stat().st_size
            content_type, _ = mimetypes.guess_type(str(file_path))
            if not content_type:
                content_type = "application/octet-stream"

            range_header = self.headers.get("Range")
            if range_header and range_header.startswith("bytes="):
                byte_range = range_header.replace("bytes=", "").split("-")
                start = int(byte_range[0]) if byte_range[0] else 0
                end = int(byte_range[1]) if len(byte_range) > 1 and byte_range[1] else file_size - 1
                length = end - start + 1

                self.send_response(206)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
                self.send_header("Content-Length", str(length))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()

                with open(file_path, "rb") as f:
                    f.seek(start)
                    self.wfile.write(f.read(length))
            else:
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(file_size))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()

                with open(file_path, "rb") as f:
                    self.wfile.write(f.read())
        except Exception as e:
            self.send_error(500, f"Error streaming file: {e}")

def run_server():
    server_address = ("127.0.0.1", PORT)
    httpd = http.server.ThreadingHTTPServer(server_address, StudioRequestHandler)
    print("=" * 60)
    print(f"[VideoGenerator] Web Studio running at: http://localhost:{PORT}")
    print("=" * 60)
    print("Supported AI Video Cores:")
    print("  * Tencent HunyuanVideo (13B)")
    print("  * FlashML FreeVideo (MiniMax H3)")
    print("  * Meituan LongCat-Video (13.6B)")
    print("  * Kokoro Local Neural TTS")
    print("  * Remotion Kinetic Programmatic Shorts")
    print("=" * 60)
    print("Open your browser and navigate to http://localhost:5000\n")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping server...")
    finally:
        httpd.server_close()
        try:
            from tools import freefield_bridge
            freefield_bridge.stop_freefield_server()
        except Exception:
            pass


if __name__ == "__main__":
    run_server()


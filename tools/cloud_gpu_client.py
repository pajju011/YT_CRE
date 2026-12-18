#!/usr/bin/env python3
"""
cloud_gpu_client.py — Shared Cloud GPU Client, Capability Discovery, Provider Routing,
and Multi-Segment Video Generation Orchestrator for VideoAI Studio.

Implements the standardized v2 Cloud Inference API contract:
  GET  /api/health
  GET  /api/models
  POST /api/generate
  GET  /api/status/{job_id}
  GET  /api/download/{job_id}
  POST /api/cancel/{job_id}
"""

import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.pipeline_utils import configure_utf8_io, load_env_dict, redact_secrets, utf8_subprocess_env, validate_media_file

configure_utf8_io()

# Registry tracking in-flight / completed client job fingerprints to prevent blind duplicate resubmission
_ACTIVE_JOBS_LOCK = threading.Lock()
_ACTIVE_CLOUD_JOBS: Dict[str, Dict[str, Any]] = {}

# Local hardware profile (RTX 2050 4GB VRAM cannot run heavy diffusion video models)
LOCAL_GPU_HEAVY_MODELS = {"ltx-video", "wan", "hunyuan", "freevideo", "longcat", "kling"}

# Models associated with free notebooks vs optional paid APIs
FREE_CLOUD_MODELS = {
    "auto",
    "ltx-video-0.9.7-distilled",
    "wan2.1-t2v-1.3b",
    "hunyuan-video",
    "freevideo",
    "longcat-video",
}

PAID_PROVIDER_CORES = {"wan", "kling"}  # Explicit paid router cores (Comfy.org / Fal / Replicate)


class CloudGPUError(RuntimeError):
    """Structured error carrying stage, error_type, and safe redacted message."""

    def __init__(self, stage: str, message: str, error_type: str = "cloud_error"):
        super().__init__(message)
        self.stage = stage
        self.message = message
        self.error_type = error_type


def _urlopen(req: urllib.request.Request, timeout: float = 15.0):
    """Bypass HTTP proxies strictly for loopback addresses; use system defaults for remote tunnels."""
    full_url = req.full_url.lower()
    if full_url.startswith(("http://127.0.0.1", "http://localhost", "http://[::1]")):
        return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def _build_headers(token: str = "", json_body: bool = False) -> Dict[str, str]:
    headers = {"User-Agent": "VideoAI-Studio/2.0"}
    if json_body:
        headers["Content-Type"] = "application/json"
    tok = (token or "").strip()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
        headers["X-API-Token"] = tok
    return headers


def _http_json(
    url: str,
    method: str = "GET",
    payload: Optional[Dict[str, Any]] = None,
    token: str = "",
    timeout: float = 15.0,
) -> Tuple[int, Dict[str, Any], str]:
    """Perform an HTTP request expecting JSON; rejects HTML responses cleanly."""
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=_build_headers(token, json_body=(payload is not None)), method=method)
    try:
        with _urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "<html" in raw.lstrip()[:200].lower() or "text/html" in ctype:
                raise CloudGPUError(
                    "gpu_connection",
                    "Received an HTML webpage instead of a VideoAI inference JSON API.",
                    error_type="html_response",
                )
            try:
                return resp.status, json.loads(raw), raw
            except json.JSONDecodeError as je:
                raise CloudGPUError(
                    "gpu_connection",
                    f"Endpoint returned non-JSON response: {redact_secrets(raw[:200])} ({je})",
                    error_type="invalid_json",
                )
    except urllib.error.HTTPError as e:
        raw_err = e.read().decode("utf-8", errors="replace")
        safe_err = redact_secrets(raw_err[:400])
        if "<html" in raw_err.lstrip()[:200].lower():
            raise CloudGPUError(
                "gpu_connection",
                f"Endpoint returned HTML error page (HTTP {e.code}) instead of inference API.",
                error_type="html_response",
            )
        parsed = {}
        try:
            parsed = json.loads(raw_err)
        except Exception:
            pass
        msg = parsed.get("error") or parsed.get("detail") or safe_err or f"HTTP {e.code}"
        err_type = parsed.get("error_type") or ("auth_error" if e.code in (401, 403) else "http_error")
        raise CloudGPUError("gpu_connection", f"HTTP {e.code}: {redact_secrets(str(msg))}", error_type=err_type)
    except CloudGPUError:
        raise
    except TimeoutError as e:
        raise CloudGPUError("gpu_connection", f"Request timed out: {redact_secrets(str(e))}", error_type="timeout")
    except Exception as e:
        raise CloudGPUError("gpu_connection", f"Connection error: {redact_secrets(str(e))}", error_type="connection_error")


def probe_cloud_endpoint(endpoint_url: str, token: str = "", provider_name: str = "cloud", timeout: float = 10.0) -> Dict[str, Any]:
    """
    Validate a Kaggle/Colab endpoint via GET /api/health and GET /api/models.
    Rejects plain HTML pages (even on HTTP 200) and discovers exact hardware & model capabilities.
    """
    base = (endpoint_url or "").strip().rstrip("/")
    if base.endswith("/api/generate"):
        base = base[:-len("/api/generate")]
    if not base or not base.startswith(("http://", "https://")):
        return {
            "ok": False,
            "provider": provider_name,
            "stage": "gpu_connection",
            "error_type": "invalid_endpoint",
            "error": "Endpoint URL must start with http:// or https://.",
        }

    try:
        _, health, _ = _http_json(f"{base}/api/health", method="GET", token=token, timeout=timeout)
    except CloudGPUError as e:
        return {
            "ok": False,
            "provider": provider_name,
            "endpoint": base,
            "stage": e.stage,
            "error_type": e.error_type,
            "error": e.message,
        }

    if not isinstance(health, dict) or not health.get("ok"):
        return {
            "ok": False,
            "provider": provider_name,
            "endpoint": base,
            "stage": "gpu_connection",
            "error_type": "invalid_health_payload",
            "error": redact_secrets(str(health.get("error") if isinstance(health, dict) else "Invalid /api/health payload.")),
        }

    # Fetch model catalog cleanly; fall back to health's supported_models list if /api/models unavailable
    models: List[Dict[str, Any]] = []
    try:
        _, mdata, _ = _http_json(f"{base}/api/models", method="GET", token=token, timeout=timeout)
        if isinstance(mdata, dict) and isinstance(mdata.get("models"), list):
            models = mdata["models"]
    except CloudGPUError:
        for mid in health.get("supported_models", []):
            models.append({"id": mid, "name": mid})

    supported_model_ids = [m["id"] if isinstance(m, dict) else str(m) for m in models] or list(health.get("supported_models", []))

    return {
        "ok": True,
        "provider": provider_name,
        "endpoint": base,
        "api_version": health.get("api_version", "1.0"),
        "ready": bool(health.get("ready", True)),
        "gpu_available": bool(health.get("gpu_available", False)),
        "gpu_name": health.get("gpu_name", "Unknown GPU"),
        "total_vram_mb": int(health.get("total_vram_mb", 0) or 0),
        "available_vram_mb": int(health.get("available_vram_mb", 0) or 0),
        "loaded_model": health.get("loaded_model"),
        "supported_models": supported_model_ids,
        "models_detail": models,
        "supported_modes": health.get("supported_modes", ["t2v"]),
        "supported_resolutions": health.get("supported_resolutions", []),
        "max_clip_seconds": float(health.get("max_clip_seconds", 5.0) or 5.0),
        "queue_depth": int(health.get("queue_depth", 0) or 0),
        "active_job_id": health.get("active_job_id"),
    }


def _check_model_supported(requested_model: Optional[str], supported_models: List[str], loaded_model: Optional[str]) -> Optional[str]:
    """
    Validate model compatibility without silently swapping to an unrelated model.
    If requested_model is empty/'auto', returns loaded_model or first supported model.
    """
    req = (requested_model or "").strip()
    if not req or req == "auto":
        return loaded_model or (supported_models[0] if supported_models else None)

    if not supported_models:
        return req

    req_l = req.lower()
    for m in supported_models:
        if m.lower() == req_l:
            return m
    raise CloudGPUError(
        "model_validation",
        f"Requested model '{req}' is not supported by connected GPU server (supported: {', '.join(supported_models)}).",
        error_type="unsupported_model",
    )


def get_configured_endpoints(env: Optional[Dict[str, str]] = None) -> Dict[str, Dict[str, str]]:
    """Return configured Kaggle and Colab endpoints and tokens from .env/process env."""
    e = env if env is not None else load_env_dict()
    kaggle_url = (e.get("KAGGLE_VIDEO_ENDPOINT") or "").strip().rstrip("/")
    kaggle_tok = (e.get("KAGGLE_API_TOKEN") or e.get("CLOUD_API_TOKEN") or "").strip()
    colab_url = (e.get("COLAB_VIDEO_ENDPOINT") or "").strip().rstrip("/")
    colab_tok = (e.get("COLAB_API_TOKEN") or e.get("CLOUD_API_TOKEN") or "").strip()

    # Backward compatibility: if only COLAB_VIDEO_ENDPOINT is set and points to Kaggle URL or tunnel, expose it appropriately
    out = {
        "kaggle": {"url": kaggle_url, "token": kaggle_tok},
        "colab": {"url": colab_url, "token": colab_tok},
    }
    return out


def resolve_compute_provider(
    compute_mode: str = "auto",
    requested_category: str = "cloud_gpu",
    requested_model: Optional[str] = None,
    env: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """
    Resolve which compute provider to execute on without EVER auto-switching to paid APIs
    and without dispatching incompatible heavy diffusion models to the local 4GB RTX 2050.
    """
    mode = (compute_mode or "auto").strip().lower()
    cat = (requested_category or "cloud_gpu").strip().lower()
    endpoints = get_configured_endpoints(env)
    e = env if env is not None else load_env_dict()

    if mode == "local_gpu":
        if cat in ("cloud_gpu", "hunyuan", "freevideo", "longcat", "wan", "kling") or (requested_model and requested_model != "auto"):
            return {
                "ok": False,
                "stage": "hardware_compatibility",
                "error": (
                    "Local GPU (NVIDIA GeForce RTX 2050, 4GB VRAM) cannot run heavy generative video diffusion models. "
                    "Switch Compute Mode to Auto, Kaggle, or Google Colab."
                ),
            }
        return {"ok": True, "provider": "local_gpu", "capabilities": {"gpu_name": "RTX 2050 (4GB VRAM)", "max_clip_seconds": 15.0}}

    if mode == "paid" or cat in PAID_PROVIDER_CORES:
        has_comfy = bool((e.get("COMFY_API_KEY") or e.get("COMFY_CLOUD_API_KEY") or "").strip())
        has_fal = bool((e.get("FAL_KEY") or "").strip())
        has_rep = bool((e.get("REPLICATE_API_TOKEN") or "").strip())
        if mode != "paid" and cat in PAID_PROVIDER_CORES:
            # Explicit paid category selected directly by user (e.g. wan / kling) -> allow only because explicitly chosen
            pass
        if not (has_comfy or has_fal or has_rep):
            return {
                "ok": False,
                "stage": "provider_configuration",
                "error": "Paid Compute Mode selected, but no paid API key (COMFY_API_KEY, FAL_KEY, or REPLICATE_API_TOKEN) is configured.",
            }
        return {"ok": True, "provider": "paid", "capabilities": {"max_clip_seconds": 10.0}}

    # Specific free cloud selector: kaggle or colab
    if mode in ("kaggle", "colab"):
        cfg = endpoints[mode]
        if not cfg["url"]:
            return {
                "ok": False,
                "stage": "gpu_connection",
                "error": f"No {mode.title()} Cloud GPU URL configured in Settings. Follow CLOUD_GPU_SETUP.md to start your free GPU server.",
            }
        cap = probe_cloud_endpoint(cfg["url"], cfg["token"], provider_name=mode)
        if not cap.get("ok"):
            return cap
        if not cap.get("ready") or not cap.get("gpu_available"):
            return {
                "ok": False,
                "stage": "gpu_connection",
                "error": f"{mode.title()} endpoint is reachable but GPU is not ready (gpu_available={cap.get('gpu_available')}, ready={cap.get('ready')}).",
            }
        try:
            resolved_model = _check_model_supported(requested_model, cap["supported_models"], cap.get("loaded_model"))
        except CloudGPUError as ce:
            return {"ok": False, "stage": ce.stage, "error_type": ce.error_type, "error": ce.message}
        return {"ok": True, "provider": mode, "endpoint": cap["endpoint"], "token": cfg["token"], "model": resolved_model, "capabilities": cap}

    # AUTO MODE: Check free providers only (Kaggle -> Colab), NEVER auto-upgrade to paid APIs!
    candidates: List[Tuple[int, Dict[str, Any], str]] = []
    probe_errors: List[str] = []

    for pname in ("kaggle", "colab"):
        cfg = endpoints[pname]
        if not cfg["url"]:
            continue
        cap = probe_cloud_endpoint(cfg["url"], cfg["token"], provider_name=pname)
        if not cap.get("ok"):
            probe_errors.append(f"{pname}: {cap.get('error')}")
            continue
        if not cap.get("ready") or not cap.get("gpu_available"):
            probe_errors.append(f"{pname}: GPU not ready")
            continue
        try:
            resolved_model = _check_model_supported(requested_model, cap["supported_models"], cap.get("loaded_model"))
        except CloudGPUError as ce:
            probe_errors.append(f"{pname}: {ce.message}")
            continue
        # Score: prefer lowest queue_depth, and loaded_model matching requested_model
        score = cap.get("queue_depth", 0) * 10 + (0 if resolved_model == cap.get("loaded_model") else 5)
        candidates.append((score, {**cap, "resolved_model": resolved_model}, cfg["token"]))

    if candidates:
        candidates.sort(key=lambda item: item[0])
        _, best_cap, best_tok = candidates[0]
        return {
            "ok": True,
            "provider": best_cap["provider"],
            "endpoint": best_cap["endpoint"],
            "token": best_tok,
            "model": best_cap["resolved_model"],
            "capabilities": best_cap,
        }

    reason_detail = "; ".join(probe_errors) if probe_errors else "No Kaggle or Google Colab endpoint URL is configured."
    return {
        "ok": False,
        "stage": "gpu_connection",
        "error": (
            f"No compatible free Cloud GPU provider available ({reason_detail}). "
            "Paid providers are never enabled automatically in Auto mode. "
            "Open Settings -> Configure Kaggle or Colab (see CLOUD_GPU_SETUP.md)."
        ),
    }


def register_client_job(client_job_id: str, remote_endpoint: str, remote_job_id: str, token: str = "") -> None:
    with _ACTIVE_JOBS_LOCK:
        entry = _ACTIVE_CLOUD_JOBS.setdefault(client_job_id, {})
        entry.update({
            "endpoint": remote_endpoint,
            "remote_job_id": remote_job_id,
            "token": token,
            "canceled": False,
            "updated_at": time.time(),
        })


def is_client_job_canceled(client_job_id: str) -> bool:
    if not client_job_id:
        return False
    with _ACTIVE_JOBS_LOCK:
        return bool(_ACTIVE_CLOUD_JOBS.get(client_job_id, {}).get("canceled"))


def cancel_client_job(client_job_id: str) -> Dict[str, Any]:
    """Cancel an active cloud job locally and notify the remote inference server once."""
    with _ACTIVE_JOBS_LOCK:
        info = _ACTIVE_CLOUD_JOBS.setdefault(client_job_id, {})
        info["canceled"] = True
        endpoint = info.get("endpoint")
        remote_job_id = info.get("remote_job_id")
        token = info.get("token", "")
        already_sent = bool(info.get("remote_canceled"))
        if endpoint and remote_job_id and not already_sent:
            info["remote_canceled"] = True

    if endpoint and remote_job_id and not already_sent:
        try:
            _, resp, _ = _http_json(
                f"{endpoint.rstrip('/')}/api/cancel/{remote_job_id}",
                method="POST",
                payload={},
                token=token,
                timeout=10.0,
            )
            return {"ok": True, "canceled": True, "remote": resp}
        except CloudGPUError as e:
            return {"ok": True, "canceled": True, "remote_warning": e.message}
    return {"ok": True, "canceled": True}


def clear_client_job(client_job_id: str) -> None:
    with _ACTIVE_JOBS_LOCK:
        _ACTIVE_CLOUD_JOBS.pop(client_job_id, None)


def _download_validated_mp4(url: str, out_path: Path, token: str = "", timeout: float = 180.0) -> Dict[str, Any]:
    """Atomically download an MP4 and run full FFprobe/FFmpeg playability checks before committing."""
    out_path = Path(out_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_name(f".tmp_{uuid.uuid4().hex[:6]}_{out_path.name}")
    req = urllib.request.Request(url, headers=_build_headers(token))
    try:
        with _urlopen(req, timeout=timeout) as resp, open(tmp_path, "wb") as f_out:
            shutil.copyfileobj(resp, f_out)
        vcheck = validate_media_file(tmp_path, require_video=True, require_audio=False, min_duration=0.2, min_bytes=1024, check_decode=True)
        if not vcheck.get("ok"):
            tmp_path.unlink(missing_ok=True)
            return {"ok": False, "stage": vcheck.get("stage", "media_validation"), "error": f"Downloaded video corrupted or invalid: {vcheck.get('error')}"}
        tmp_path.replace(out_path)
        return {"ok": True, **vcheck, "path": str(out_path)}
    except Exception as e:
        tmp_path.unlink(missing_ok=True)
        return {"ok": False, "stage": "download_error", "error": f"Failed downloading video: {redact_secrets(str(e))}"}


def generate_clip(
    endpoint_url: str,
    prompt: str,
    out_path: Path,
    model: str = "auto",
    aspect_ratio: str = "9:16",
    duration: float = 5.0,
    token: str = "",
    client_job_id: Optional[str] = None,
    seed: Optional[int] = None,
    negative_prompt: str = "",
    submit_timeout: float = 30.0,
    poll_timeout: float = 600.0,
    poll_interval: float = 2.0,
    max_submit_retries: int = 2,
    progress_cb: Optional[Callable[[float, str], None]] = None,
) -> Dict[str, Any]:
    """
    Submit one generation request to a Cloud GPU endpoint and download the validated MP4.
    - Prevents blind duplicate submissions on read timeout via _ACTIVE_CLOUD_JOBS.
    - Supports both synchronous video_url responses and async job_id polling.
    """
    cap = probe_cloud_endpoint(endpoint_url, token=token)
    if not cap.get("ok"):
        return cap

    base = cap["endpoint"]
    try:
        resolved_model = _check_model_supported(model, cap["supported_models"], cap.get("loaded_model"))
    except CloudGPUError as ce:
        return {"ok": False, "stage": ce.stage, "error_type": ce.error_type, "error": ce.message}

    if is_client_job_canceled(client_job_id or ""):
        return {"ok": False, "stage": "canceled", "error": "Generation canceled by user before submission."}

    dedup_key = client_job_id or f"clip_{uuid.uuid4().hex[:8]}"
    # Prevent duplicate submission if this exact client_job_id already has a remote job on this endpoint
    existing_remote_id = None
    with _ACTIVE_JOBS_LOCK:
        prev = _ACTIVE_CLOUD_JOBS.get(dedup_key, {})
        if prev.get("remote_job_id") and prev.get("endpoint") == base and not prev.get("completed"):
            existing_remote_id = prev["remote_job_id"]

    remote_job_id = existing_remote_id
    video_url = None

    if not remote_job_id:
        payload: Dict[str, Any] = {
            "prompt": prompt,
            "model": resolved_model or "auto",
            "aspect_ratio": aspect_ratio,
            "duration": float(duration),
            "client_job_id": dedup_key,
        }
        if seed is not None:
            payload["seed"] = int(seed)
        if negative_prompt:
            payload["negative_prompt"] = negative_prompt

        last_err: Optional[CloudGPUError] = None
        for attempt in range(max_submit_retries):
            if is_client_job_canceled(dedup_key):
                return {"ok": False, "stage": "canceled", "error": "Generation canceled by user."}
            try:
                _, resp, _ = _http_json(f"{base}/api/generate", method="POST", payload=payload, token=token, timeout=submit_timeout)
                remote_job_id = resp.get("job_id")
                video_url = resp.get("video_url") or resp.get("download_url") or resp.get("url")
                if remote_job_id:
                    register_client_job(dedup_key, base, remote_job_id, token=token)
                break
            except CloudGPUError as e:
                last_err = e
                # NEVER blindly resubmit after a read timeout or validation/auth error!
                if e.error_type in ("timeout", "auth_error", "http_error", "html_response"):
                    return {"ok": False, "stage": e.stage, "error_type": e.error_type, "error": e.message}
                if attempt < max_submit_retries - 1:
                    time.sleep(1.5)
        else:
            err = last_err or CloudGPUError("gpu_connection", "Failed submitting job to Cloud GPU.")
            return {"ok": False, "stage": err.stage, "error_type": err.error_type, "error": err.message}

    # Asynchronous polling if no immediate video_url was returned
    if remote_job_id and not video_url:
        deadline = time.time() + float(poll_timeout)
        consecutive_net_failures = 0
        while time.time() < deadline:
            if is_client_job_canceled(dedup_key):
                cancel_client_job(dedup_key)
                return {"ok": False, "stage": "canceled", "error": "Generation canceled by user."}
            try:
                _, st_data, _ = _http_json(f"{base}/api/status/{remote_job_id}", method="GET", token=token, timeout=15.0)
                consecutive_net_failures = 0
            except CloudGPUError as pe:
                consecutive_net_failures += 1
                if consecutive_net_failures >= 5:
                    return {"ok": False, "stage": "gpu_connection", "error_type": pe.error_type, "error": f"Lost connection while polling job {remote_job_id}: {pe.message}"}
                time.sleep(min(poll_interval, 2.0))
                continue

            status = str(st_data.get("status", "")).lower()
            prog = float(st_data.get("progress") or 0.0)
            msg = st_data.get("message") or status
            if progress_cb:
                progress_cb(prog, msg)

            if status == "done":
                video_url = st_data.get("download_url") or st_data.get("video_url") or f"/api/download/{remote_job_id}"
                break
            elif status == "canceled":
                return {"ok": False, "stage": "canceled", "error": "Remote Cloud GPU job was canceled."}
            elif status in ("failed", "oom_recovered", "error"):
                err_type = st_data.get("error_type") or "video_generation"
                err_msg = redact_secrets(st_data.get("error") or "Cloud GPU generation failed.")
                if err_type == "oom" or "out of memory" in err_msg.lower():
                    return {"ok": False, "stage": "gpu_oom", "error_type": "oom", "error": f"Cloud GPU out of memory: {err_msg}"}
                return {"ok": False, "stage": "video_generation", "error_type": err_type, "error": err_msg}

            time.sleep(poll_interval)
        else:
            return {"ok": False, "stage": "timeout", "error_type": "timeout", "error": f"Timed out after {poll_timeout:.0f}s waiting for Cloud GPU job {remote_job_id} (not resubmitting duplicate)."}

    if not video_url:
        return {"ok": False, "stage": "video_generation", "error": "Cloud GPU completed without returning a downloadable video URL."}

    if str(video_url).startswith("/"):
        video_url = f"{base}{video_url}"

    dl = _download_validated_mp4(video_url, out_path, token=token)
    if not dl.get("ok"):
        return dl

    with _ACTIVE_JOBS_LOCK:
        if dedup_key in _ACTIVE_CLOUD_JOBS:
            _ACTIVE_CLOUD_JOBS[dedup_key]["completed"] = True

    return {
        "ok": True,
        "path": str(out_path),
        "remote_job_id": remote_job_id,
        "model": resolved_model,
        "provider": cap.get("provider"),
        "gpu_name": cap.get("gpu_name"),
        "duration": dl.get("duration", float(duration)),
        "width": dl.get("width", 0),
        "height": dl.get("height", 0),
    }


def plan_segments(total_duration: float, max_clip_seconds: float = 5.0, overlap_seconds: float = 0.4) -> List[Dict[str, float]]:
    """
    Break a target duration (e.g. 10s, 30s, 60s) into multiple valid sub-segments,
    each <= max_clip_seconds, accounting accurately for xfade transition overlap.
    Never generates 60s in a single call unless max_clip_seconds >= 60.0.
    """
    total = max(1.0, float(total_duration))
    max_clip = max(2.0, float(max_clip_seconds))
    overlap = max(0.0, min(float(overlap_seconds), max_clip * 0.25))

    if total <= max_clip:
        return [{"index": 1, "duration": round(total, 2), "overlap_after": 0.0}]

    step_gain = max(1.0, max_clip - overlap)
    count = max(2, int(math.ceil((total - overlap) / step_gain)))
    raw_seg = (total + (count - 1) * overlap) / count
    seg_dur = round(min(max_clip, max(2.0, raw_seg)), 2)

    segments = []
    for i in range(1, count + 1):
        segments.append({
            "index": i,
            "duration": seg_dur,
            "overlap_after": overlap if i < count else 0.0,
        })
    return segments


def combine_segments_ffmpeg(segment_paths: List[Path], out_path: Path, overlap_seconds: float = 0.4) -> Dict[str, Any]:
    """
    Combine validated MP4 segments into one continuous video using FFmpeg xfade transitions
    computed from actual measured clip durations.
    """
    valid_meta: List[Tuple[Path, float]] = []
    for p in segment_paths:
        v = validate_media_file(p, require_video=True, require_audio=False, min_duration=0.4, check_decode=True)
        if not v.get("ok"):
            return {"ok": False, "stage": "segment_validation", "error": f"Segment {Path(p).name} failed validation: {v.get('error')}"}
        valid_meta.append((Path(p).resolve(), float(v["duration"])))

    out_path = Path(out_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if len(valid_meta) == 1:
        shutil.copyfile(valid_meta[0][0], out_path)
        v_single = validate_media_file(out_path, require_video=True, require_audio=False, check_decode=True)
        return {"ok": bool(v_single.get("ok")), **v_single, "path": str(out_path)}

    # Normalize resolution/fps across segments first, then chain xfade transitions using measured durations
    target_w = 576
    target_h = 1024
    # Probe first segment aspect ratio so landscape stays landscape and vertical stays vertical
    first_probe = validate_media_file(valid_meta[0][0], require_video=True, require_audio=False, check_decode=False)
    if first_probe.get("width", 0) > first_probe.get("height", 0):
        target_w, target_h = 1024, 576

    cmd = ["ffmpeg", "-y", "-hide_banner"]
    for seg_p, _ in valid_meta:
        cmd.extend(["-i", str(seg_p)])

    filter_parts = []
    for idx in range(len(valid_meta)):
        filter_parts.append(
            f"[{idx}:v]scale={target_w}:{target_h}:force_original_aspect_ratio=increase,"
            f"crop={target_w}:{target_h},fps=24,format=yuv420p,setpts=PTS-STARTPTS[s{idx}]"
        )

    cur_label = "[s0]"
    cur_dur = valid_meta[0][1]
    for idx in range(1, len(valid_meta)):
        seg_dur = valid_meta[idx][1]
        eff_overlap = min(float(overlap_seconds), cur_dur * 0.35, seg_dur * 0.35)
        eff_overlap = max(0.05, eff_overlap)
        offset = max(0.05, cur_dur - eff_overlap)
        out_label = f"[x{idx}]"
        filter_parts.append(
            f"{cur_label}[s{idx}]xfade=transition=fade:duration={eff_overlap:.3f}:offset={offset:.3f}{out_label}"
        )
        cur_label = out_label
        cur_dur = offset + seg_dur

    filter_parts.append(f"{cur_label}format=yuv420p[vout]")
    cmd.extend([
        "-filter_complex", ";".join(filter_parts),
        "-map", "[vout]",
        "-c:v", "libx264",
        "-preset", "fast",
        "-crf", "18",
        "-pix_fmt", "yuv420p",
        "-movflags", "+faststart",
        str(out_path),
    ])

    res = subprocess.run(cmd, env=utf8_subprocess_env(), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    if res.returncode != 0 or not out_path.exists():
        return {"ok": False, "stage": "ffmpeg_compositing", "error": f"Failed stitching segments: {redact_secrets(res.stderr or res.stdout)}"}

    vcheck = validate_media_file(out_path, require_video=True, require_audio=False, min_duration=max(0.5, cur_dur * 0.7), check_decode=True)
    if not vcheck.get("ok"):
        return {"ok": False, "stage": "media_validation", "error": f"Combined segment video invalid: {vcheck.get('error')}"}
    return {"ok": True, **vcheck, "path": str(out_path)}


def generate_segmented_video(
    endpoint_url: str,
    prompt: str,
    out_path: Path,
    raw_dir: Path,
    total_duration: float = 10.0,
    model: str = "auto",
    aspect_ratio: str = "9:16",
    token: str = "",
    client_job_id: Optional[str] = None,
    max_clip_override: Optional[float] = None,
    overlap_seconds: float = 0.4,
    progress_cb: Optional[Callable[[float, str], None]] = None,
) -> Dict[str, Any]:
    """
    Orchestrate single or multi-segment cloud video generation bounded by the remote GPU's
    max_clip_seconds, store every segment separately, validate durations, and FFmpeg-combine.
    """
    cap = probe_cloud_endpoint(endpoint_url, token=token)
    if not cap.get("ok"):
        return cap

    max_clip = float(max_clip_override or cap.get("max_clip_seconds") or 5.0)
    segments = plan_segments(total_duration, max_clip_seconds=max_clip, overlap_seconds=overlap_seconds)
    raw_dir = Path(raw_dir).resolve()
    raw_dir.mkdir(parents=True, exist_ok=True)

    seg_paths: List[Path] = []
    base_seed = int(time.time()) % 100000
    total_segs = len(segments)

    for seg in segments:
        idx = int(seg["index"])
        seg_dur = float(seg["duration"])
        seg_path = raw_dir / f"seg_{idx:02d}.mp4"
        seg_job_id = f"{client_job_id or 'job'}_seg{idx:02d}"
        seg_prompt = prompt if total_segs == 1 else f"{prompt} (Shot {idx} of {total_segs}, smooth visual continuity, cohesive lighting and subject consistency)"

        def _seg_prog(p: float, msg: str, _idx: int = idx):
            if progress_cb:
                overall = ((_idx - 1) + max(0.0, min(1.0, p))) / total_segs
                progress_cb(overall, f"Segment {_idx}/{total_segs}: {msg}")

        res = generate_clip(
            endpoint_url=endpoint_url,
            prompt=seg_prompt,
            out_path=seg_path,
            model=model,
            aspect_ratio=aspect_ratio,
            duration=seg_dur,
            token=token,
            client_job_id=seg_job_id,
            seed=base_seed + idx * 17,
            progress_cb=_seg_prog,
        )
        if not res.get("ok"):
            return res
        seg_paths.append(seg_path)

    if len(seg_paths) == 1:
        shutil.copyfile(seg_paths[0], out_path)
        vcheck = validate_media_file(out_path, require_video=True, require_audio=False, check_decode=True)
        return {"ok": bool(vcheck.get("ok")), **vcheck, "path": str(out_path), "segments": [str(seg_paths[0])], "provider": cap.get("provider"), "gpu_name": cap.get("gpu_name")}

    if progress_cb:
        progress_cb(0.95, f"Combining {total_segs} validated segments cleanly...")
    comb = combine_segments_ffmpeg(seg_paths, out_path, overlap_seconds=overlap_seconds)
    if not comb.get("ok"):
        return comb
    return {
        **comb,
        "segments": [str(p) for p in seg_paths],
        "provider": cap.get("provider"),
        "gpu_name": cap.get("gpu_name"),
    }

#!/usr/bin/env python3
"""
pipeline_utils.py — Shared helpers for environment management, secret/URL redaction,
and strict FFmpeg/FFprobe media validation across VideoAI Studio.
"""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Dict, Iterable, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent


def configure_utf8_io() -> None:
    """Configure process env and stdout/stderr streams to UTF-8 where supported."""
    os.environ["PYTHONUTF8"] = "1"
    os.environ["PYTHONIOENCODING"] = "utf-8"
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def utf8_subprocess_env(extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Return a subprocess environment with UTF-8 Python stdio explicitly enabled."""
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if extra:
        env.update(extra)
    return env


configure_utf8_io()

SECRET_ENV_KEYS = (
    "MAITOKEN_API_KEY",
    "FAL_KEY",
    "REPLICATE_API_TOKEN",
    "COMFY_API_KEY",
    "COMFY_CLOUD_API_KEY",
    "ELEVENLABS_API_KEY",
    "GEMINI_API_KEY",
    "FREEFIELD_TOKEN",
    "KAGGLE_API_TOKEN",
    "COLAB_API_TOKEN",
    "CLOUD_API_TOKEN",
)

SENSITIVE_URL_KEYS = (
    "KAGGLE_VIDEO_ENDPOINT",
    "COLAB_VIDEO_ENDPOINT",
    "HUNYUAN_ENDPOINT",
    "FREEVIDEO_ENDPOINT",
    "LONGCAT_ENDPOINT",
    "TALKING_HEAD_ENDPOINT",
    "COMFY_BASE_URL",
)


def load_env_dict() -> Dict[str, str]:
    """Load key=value pairs from project .env merged with process environment."""
    env: Dict[str, str] = {}
    env_path = ROOT / ".env"
    if env_path.exists():
        with open(env_path, encoding="utf-8") as f:
            for raw_line in f:
                line = raw_line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip().strip('"').strip("'")
    return {**env, **os.environ}


def save_env_dict(updates: Dict[str, Optional[str]], clear_keys: Optional[Iterable[str]] = None) -> None:
    """Update or explicitly clear keys in project .env without disturbing unrelated entries."""
    env_path = ROOT / ".env"
    clear_set = set(clear_keys or [])
    effective: Dict[str, str] = {}
    for k, v in (updates or {}).items():
        if v is None or v == "":
            clear_set.add(k)
        else:
            effective[k] = str(v)

    lines = env_path.read_text(encoding="utf-8").splitlines(keepends=True) if env_path.exists() else []
    new_lines = []
    seen_keys = set()

    for line in lines:
        sline = line.strip()
        if sline and not sline.startswith("#") and "=" in sline:
            k, _ = sline.split("=", 1)
            k = k.strip()
            seen_keys.add(k)
            if k in clear_set:
                new_lines.append(f"{k}=\n")
                os.environ.pop(k, None)
            elif k in effective:
                new_lines.append(f"{k}={effective[k]}\n")
                os.environ[k] = effective[k]
            else:
                new_lines.append(line)
        else:
            new_lines.append(line)

    for k, v in effective.items():
        if k not in seen_keys:
            new_lines.append(f"{k}={v}\n")
            os.environ[k] = v

    for k in clear_set:
        if k not in seen_keys:
            os.environ.pop(k, None)

    with open(env_path, "w", encoding="utf-8") as f:
        f.writelines(new_lines)


def redact_secrets(text: str) -> str:
    """Scrub API keys, tokens, and sensitive tunnel URLs from logs and error messages."""
    if not text:
        return ""
    out = str(text)

    try:
        env = load_env_dict()
        for key in SECRET_ENV_KEYS:
            val = env.get(key, "")
            if val and len(val) >= 6:
                out = out.replace(val, f"[REDACTED_{key}]")
        for key in SENSITIVE_URL_KEYS:
            val = env.get(key, "").strip().rstrip("/")
            if val and len(val) >= 8:
                out = out.replace(val, f"[REDACTED_{key}]")
    except Exception:
        pass

    patterns = [
        (r"(?i)(authorization\s*[:=]\s*(?:bearer|key)\s+)[^\s\"',;]+", r"\1[REDACTED]"),
        (r"(?i)\b(bearer|x-api-key)\s+[^\s\"',;]+", r"\1 [REDACTED]"),
        (r"\bsk-[A-Za-z0-9_\-]{8,}", "[REDACTED_KEY]"),
        (r"\br8_[A-Za-z0-9_\-]{8,}", "[REDACTED_REPLICATE_KEY]"),
        (r"\bfal_key_[A-Za-z0-9_\-]{6,}", "[REDACTED_FAL_KEY]"),
        (r"\bcomfy(?:ui)?-[A-Za-z0-9_\-]{8,}", "[REDACTED_COMFY_KEY]"),
        (r"https?://[a-zA-Z0-9.-]+\.trycloudflare\.com", "https://[REDACTED_TUNNEL].trycloudflare.com"),
        (r"https?://[a-zA-Z0-9.-]+\.lhr\.life", "https://[REDACTED_TUNNEL].lhr.life"),
        (r"([?&](?:api_key|key|token|auth|secret)=)[^&\s\"']+", r"\1[REDACTED]"),
    ]
    for pattern, repl in patterns:
        out = re.sub(pattern, repl, out)
    return out


def validate_image_file(path: Path) -> Dict[str, Any]:
    """Verify that an image file exists, is non-empty, and decodes cleanly."""
    p = Path(path)
    if not p.exists() or not p.is_file():
        return {"ok": False, "stage": "image_validation", "error": f"Image file does not exist: {p}"}
    size = p.stat().st_size
    if size < 512:
        return {"ok": False, "stage": "image_validation", "error": f"Image file is too small ({size} bytes): {p}"}

    try:
        from PIL import Image
        with Image.open(p) as im:
            im.verify()
        with Image.open(p) as im2:
            w, h = im2.size
        if w <= 0 or h <= 0:
            return {"ok": False, "stage": "image_validation", "error": f"Invalid image dimensions ({w}x{h}): {p}"}
        return {"ok": True, "width": w, "height": h, "size": size}
    except ImportError:
        head = p.read_bytes()[:16]
        is_magic = (
            head.startswith(b"\x89PNG\r\n\x1a\n")
            or head.startswith(b"\xff\xd8\xff")
            or (head.startswith(b"RIFF") and head[8:12] == b"WEBP")
        )
        if not is_magic:
            return {"ok": False, "stage": "image_validation", "error": f"Unrecognized image header in {p}"}
        return {"ok": True, "size": size}
    except Exception as e:
        return {"ok": False, "stage": "image_validation", "error": f"Corrupt image file {p}: {redact_secrets(str(e))}"}


def probe_media(path: Path) -> Dict[str, Any]:
    """Run ffprobe on a media file and strictly check return code and stream metadata."""
    p = Path(path)
    if not p.exists() or not p.is_file():
        return {"ok": False, "stage": "ffprobe_validation", "error": f"Media file not found: {p}"}
    size = p.stat().st_size
    if size == 0:
        return {"ok": False, "stage": "ffprobe_validation", "error": f"Media file is empty (0 bytes): {p}"}

    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration,size:stream=index,codec_type,codec_name,width,height,r_frame_rate",
        "-of", "json",
        str(p),
    ]
    try:
        res = subprocess.run(cmd, env=utf8_subprocess_env(), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    except FileNotFoundError:
        return {"ok": False, "stage": "missing_dependency", "error": "ffprobe executable not found on PATH."}
    except Exception as e:
        return {"ok": False, "stage": "ffprobe_validation", "error": f"ffprobe failed for {p}: {redact_secrets(str(e))}"}

    if res.returncode != 0:
        err = redact_secrets(res.stderr.strip() or res.stdout.strip() or f"exit code {res.returncode}")
        return {"ok": False, "stage": "ffprobe_validation", "error": f"ffprobe rejected {p.name}: {err}"}

    try:
        meta = json.loads(res.stdout or "{}")
    except Exception as e:
        return {"ok": False, "stage": "ffprobe_validation", "error": f"Invalid ffprobe JSON for {p.name}: {e}"}

    streams = meta.get("streams", [])
    fmt = meta.get("format", {})
    v_streams = [s for s in streams if s.get("codec_type") == "video"]
    a_streams = [s for s in streams if s.get("codec_type") == "audio"]

    try:
        duration = float(fmt.get("duration") or 0.0)
    except (TypeError, ValueError):
        duration = 0.0

    width = int(v_streams[0].get("width") or 0) if v_streams else 0
    height = int(v_streams[0].get("height") or 0) if v_streams else 0

    return {
        "ok": True,
        "size": size,
        "duration": duration,
        "has_video": len(v_streams) > 0,
        "has_audio": len(a_streams) > 0,
        "width": width,
        "height": height,
        "video_codec": v_streams[0].get("codec_name") if v_streams else None,
        "audio_codec": a_streams[0].get("codec_name") if a_streams else None,
    }


def validate_media_file(
    path: Path,
    require_video: bool = True,
    require_audio: bool = False,
    min_duration: float = 0.1,
    min_bytes: int = 1024,
    check_decode: bool = True,
) -> Dict[str, Any]:
    """Validate file existence, size, streams, duration, and FFmpeg decodability."""
    info = probe_media(path)
    if not info.get("ok"):
        return info

    if info["size"] < min_bytes:
        return {"ok": False, "stage": "media_validation", "error": f"Media file too small ({info['size']} bytes < {min_bytes}): {Path(path).name}"}
    if require_video and (not info["has_video"] or info["width"] <= 0 or info["height"] <= 0):
        return {"ok": False, "stage": "media_validation", "error": f"Missing or invalid video stream in {Path(path).name}"}
    if require_audio and not info["has_audio"]:
        return {"ok": False, "stage": "media_validation", "error": f"Missing required audio stream in {Path(path).name}"}
    if info["duration"] < min_duration:
        return {"ok": False, "stage": "media_validation", "error": f"Media duration too short ({info['duration']:.2f}s < {min_duration:.2f}s): {Path(path).name}"}

    if check_decode:
        cmd = ["ffmpeg", "-v", "error", "-i", str(path), "-f", "null", "-"]
        try:
            res = subprocess.run(cmd, env=utf8_subprocess_env(), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        except FileNotFoundError:
            return {"ok": False, "stage": "missing_dependency", "error": "ffmpeg executable not found on PATH."}
        except Exception as e:
            return {"ok": False, "stage": "playability_validation", "error": f"FFmpeg decode check failed: {redact_secrets(str(e))}"}
        if res.returncode != 0 or res.stderr.strip():
            err = redact_secrets(res.stderr.strip() or f"exit code {res.returncode}")
            return {"ok": False, "stage": "playability_validation", "error": f"Corrupted or unplayable media ({Path(path).name}): {err}"}

    return info


def run_subprocess_safe(cmd: list, cwd: Optional[Path] = None, timeout: Optional[int] = None) -> Tuple[int, str, str]:
    """Execute a subprocess capturing UTF-8 output and redacting sensitive secrets/URLs."""
    res = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        env=utf8_subprocess_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    return res.returncode, redact_secrets(res.stdout or ""), redact_secrets(res.stderr or "")

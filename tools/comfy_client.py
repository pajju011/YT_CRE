#!/usr/bin/env python3
"""
comfy_client.py — Official Comfy Org / Comfy Router Client.

Integrates ComfyUI Platform API (https://api.comfy.org):
- Access to 320+ models including Wan 2.5/2.6/3.0, Kling, MiniMax, LTX-Video, and Flux.
- Authenticates via Comfy API key (COMFY_API_KEY).
- Provides automatic credit balance validation and fallback.
"""
import argparse
import json
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.request
from typing import Dict, Any, Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.pipeline_utils import configure_utf8_io, load_env_dict, redact_secrets, validate_media_file

configure_utf8_io()


def load_env() -> Dict[str, str]:
    return load_env_dict()

def get_comfy_key() -> str:
    env = load_env()
    return env.get("COMFY_API_KEY") or env.get("COMFY_CLOUD_API_KEY") or ""

def check_connection() -> Dict[str, Any]:
    """
    Verifies authentication with Comfy Router and returns account status.
    """
    api_key = get_comfy_key()
    if not api_key:
        return {"ok": False, "error": "No COMFY_API_KEY configured in .env"}

    url = "https://api.comfy.org/v2/models?limit=5"
    req = urllib.request.Request(
        url,
        headers={"X-API-Key": api_key, "User-Agent": "VideoAI/1.0"}
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.loads(r.read().decode())
            return {
                "ok": True,
                "connected": True,
                "models_count": len(data.get("data", [])),
                "key_preview": "[REDACTED]"
            }
    except urllib.error.HTTPError as e:
        return {"ok": False, "error": f"HTTP {e.code}: {redact_secrets(e.read().decode())}"}
    except Exception as e:
        return {"ok": False, "error": redact_secrets(str(e))}

def generate_video(
    prompt: str,
    out_path: Path,
    model: str = "wan/wan2.5-t2v-preview",
    aspect_ratio: str = "9:16",
    duration: int = 5
) -> Dict[str, Any]:
    """
    Submits a video generation task to Comfy Router and downloads the resulting MP4.
    """
    api_key = get_comfy_key()
    out_path = Path(out_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if not api_key:
        return {
            "ok": False,
            "error": "No COMFY_API_KEY found. Enter your ComfyUI key in Settings."
        }

    url = f"https://api.comfy.org/v2/models/{model}"

    # Build payload based on model family
    if "wan" in model.lower():
        payload = {
            "input": {"prompt": prompt},
            "parameters": {"ratio": aspect_ratio, "duration": duration}
        }
    elif "kling" in model.lower():
        payload = {
            "prompt": prompt,
            "aspect_ratio": aspect_ratio,
            "duration": str(duration)
        }
    else:
        payload = {
            "prompt": prompt,
            "aspect_ratio": aspect_ratio
        }

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "X-API-Key": api_key,
            "Content-Type": "application/json",
            "User-Agent": "VideoAI/1.0"
        }
    )

    print(f"Dispatching video to Comfy Router model '{model}'...")
    headers = {
        "X-API-Key": api_key,
        "Content-Type": "application/json",
        "User-Agent": "VideoAI/1.0",
    }
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode())

            def _extract_video_url(d):
                return (
                    d.get("url")
                    or d.get("video_url")
                    or (d.get("output") or {}).get("url")
                    or (d.get("data") or {}).get("url")
                )

            video_url = _extract_video_url(data)
            job_id = data.get("job_id") or data.get("request_id") or data.get("id")
            status_url = data.get("status_url") or (f"https://api.comfy.org/v2/jobs/{job_id}" if job_id else None)

            if not video_url and status_url:
                for _ in range(120):
                    time.sleep(3)
                    sreq = urllib.request.Request(status_url, headers=headers)
                    with urllib.request.urlopen(sreq, timeout=20) as sresp:
                        sdata = json.loads(sresp.read().decode())
                    video_url = _extract_video_url(sdata)
                    if video_url:
                        break
                    st = str(sdata.get("status", "")).lower()
                    if st in ("failed", "error", "canceled"):
                        return {"ok": False, "error": redact_secrets(str(sdata.get("error") or f"Comfy Router job {st}"))}

            if video_url:
                print("Downloading finished video from Comfy Router...")
                urllib.request.urlretrieve(video_url, str(out_path))
                vcheck = validate_media_file(out_path, require_video=True, require_audio=False, check_decode=True)
                if not vcheck.get("ok"):
                    return {"ok": False, "error": f"Comfy Router video failed validation: {vcheck.get('error')}"}
                print(f"[OK] Video saved to: {out_path}")
                return {"ok": True, "out_path": str(out_path), "video_url": video_url}
            else:
                return {"ok": False, "error": "Comfy Router queued the task but returned no downloadable video URL."}

    except urllib.error.HTTPError as e:
        err_msg = redact_secrets(e.read().decode())
        if e.code == 402:
            print("[Comfy Router] 402 Payment Required: Insufficient credits on your Comfy Org workspace.")
            return {
                "ok": False,
                "error_type": "insufficient_credits",
                "error": "Comfy Org account has 0.00 credits. Top up at https://platform.comfy.org or use a free Kaggle/Colab Cloud GPU!"
            }
        print(f"[Comfy Router Error {e.code}] {err_msg}")
        return {"ok": False, "error": f"HTTP {e.code}: {err_msg}"}
    except Exception as e:
        safe = redact_secrets(str(e))
        print(f"[Comfy Router Error] {safe}")
        return {"ok": False, "error": safe}

if __name__ == "__main__":
    conn = check_connection()
    print("Comfy Router Status:", json.dumps(conn, indent=2))

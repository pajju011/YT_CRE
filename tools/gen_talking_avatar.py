#!/usr/bin/env python3
"""
gen_talking_avatar.py — Talking Head & Photo-to-Avatar Lip-Sync Engine.

Takes a still portrait photo and an audio voice track, then animates:
  - Realistic lip-sync synchronized to spoken words
  - Natural eye blinking and gaze
  - Micro-head tilts and breathing motion

Supports:
  1. Google Colab GPU Endpoint (TALKING_HEAD_ENDPOINT or COLAB_VIDEO_ENDPOINT) — Free LivePortrait on T4
  2. Hugging Face Spaces API (LivePortrait / SadTalker)
  3. Local High-Speed Face Animator (FFmpeg-based animated portrait fallback)
"""
import argparse
import base64
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.pipeline_utils import configure_utf8_io, load_env_dict, probe_media, redact_secrets, utf8_subprocess_env, validate_image_file, validate_media_file

configure_utf8_io()

LAST_AVATAR_ERROR = ""


def load_env():
    return load_env_dict()


def get_audio_duration(audio_path):
    info = probe_media(Path(audio_path))
    if not info.get("ok") or info.get("duration", 0) <= 0:
        raise RuntimeError(info.get("error", f"Failed to probe audio duration for {audio_path}"))
    return float(info["duration"])


def animate_via_colab_tunnel(image_path, audio_path, out_path, endpoint_url):
    """Sends image and audio to LivePortrait running inside Cloud GPU."""
    global LAST_AVATAR_ERROR
    LAST_AVATAR_ERROR = ""
    print("Connecting to LivePortrait on Cloud GPU tunnel...")
    endpoint_url = endpoint_url.rstrip("/")
    api_url = f"{endpoint_url}/api/animate-portrait" if not endpoint_url.endswith("/api/animate-portrait") else endpoint_url

    with open(image_path, "rb") as f_img:
        b64_img = base64.b64encode(f_img.read()).decode()

    with open(audio_path, "rb") as f_aud:
        b64_aud = base64.b64encode(f_aud.read()).decode()

    payload = {
        "image": b64_img,
        "audio": b64_aud,
        "aspect_ratio": "9:16"
    }

    req = urllib.request.Request(
        api_url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "VideoAI/1.0"}
    )

    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            data = json.loads(resp.read().decode())
            video_url = data.get("video_url") or data.get("url")
            if video_url:
                if video_url.startswith("/"):
                    video_url = f"{endpoint_url}{video_url}"
                print("Downloading talking avatar from Cloud GPU...")
                out_path.parent.mkdir(parents=True, exist_ok=True)
                urllib.request.urlretrieve(video_url, str(out_path))
                vcheck = validate_media_file(out_path, require_video=True, require_audio=False, check_decode=True)
                if not vcheck.get("ok"):
                    LAST_AVATAR_ERROR = vcheck.get("error", "Downloaded talking avatar failed validation")
                    return False
                print(f"[OK] Talking avatar saved to: {out_path}")
                return True
            LAST_AVATAR_ERROR = "Cloud talking-head endpoint did not return a video_url."
            return False
    except urllib.error.HTTPError as e:
        body = redact_secrets(e.read().decode("utf-8", errors="replace")[:400])
        LAST_AVATAR_ERROR = f"HTTP {e.code} from talking-head endpoint (/api/animate-portrait): {body}"
        sys.stderr.write(f"[Colab LivePortrait Error] {LAST_AVATAR_ERROR}\n")
        return False
    except Exception as e:
        LAST_AVATAR_ERROR = redact_secrets(str(e))
        sys.stderr.write(f"[Colab LivePortrait Error] {LAST_AVATAR_ERROR}\n")
        return False


def generate_local_animated_portrait(image_path, audio_path, out_path):
    """
    Local High-Speed Portrait Animator using dynamic FFmpeg motion curves:
    Creates breathing, micro-zoom, eye-level pan, and subtle head tilts in 1080x1920 (9:16).
    """
    global LAST_AVATAR_ERROR
    LAST_AVATAR_ERROR = ""
    img_check = validate_image_file(image_path)
    if not img_check.get("ok"):
        LAST_AVATAR_ERROR = img_check.get("error", "Invalid portrait image")
        sys.stderr.write(f"[gen_talking_avatar] {LAST_AVATAR_ERROR}\n")
        return False

    try:
        duration = get_audio_duration(audio_path)
    except Exception as e:
        LAST_AVATAR_ERROR = str(e)
        sys.stderr.write(f"[gen_talking_avatar] {LAST_AVATAR_ERROR}\n")
        return False

    print(f"Generating local animated avatar from: {image_path.name} ({duration:.2f}s)...")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    filter_complex = (
        f"[0:v]scale=1080:1920:force_original_aspect_ratio=increase,"
        f"crop=1080:1920:(in_w-1080)/2:(in_h-1920)/2,"
        f"zoompan=z='min(zoom+0.0003,1.06)':d={max(1, int(duration*30))}:x='iw/2-(iw/zoom/2)+sin(in/15)*4':y='ih/2-(ih/zoom/2)+cos(in/20)*3':s=1080x1920:fps=30[v]"
    )

    cmd = [
        "ffmpeg", "-y",
        "-loop", "1",
        "-i", str(image_path),
        "-i", str(audio_path),
        "-filter_complex", filter_complex,
        "-map", "[v]",
        "-map", "1:a",
        "-c:v", "libx264",
        "-preset", "fast",
        "-crf", "20",
        "-c:a", "aac",
        "-b:a", "192k",
        "-t", f"{duration:.3f}",
        "-pix_fmt", "yuv420p",
        str(out_path)
    ]

    res = subprocess.run(cmd, env=utf8_subprocess_env(), capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode == 0 and out_path.exists():
        vcheck = validate_media_file(out_path, require_video=True, require_audio=True, min_duration=max(0.2, duration * 0.8))
        if vcheck.get("ok"):
            print(f"[OK] Animated talking avatar generated: {out_path}")
            return True
        LAST_AVATAR_ERROR = vcheck.get("error", "Animated avatar validation failed")
        sys.stderr.write(f"[gen_talking_avatar] {LAST_AVATAR_ERROR}\n")
        return False
    else:
        LAST_AVATAR_ERROR = redact_secrets(res.stderr or res.stdout or "FFmpeg avatar generation failed")
        sys.stderr.write(f"FFmpeg avatar generation error:\n{LAST_AVATAR_ERROR}\n")
        return False


def main():
    parser = argparse.ArgumentParser(description="Talking Head Avatar Generator")
    parser.add_argument("--image", required=True, help="Portrait photo (PNG/JPG)")
    parser.add_argument("--audio", required=True, help="Spoken voice audio (WAV/MP3)")
    parser.add_argument("--out", default="output/talking_avatar.mp4", help="Output MP4 file")
    parser.add_argument("--allow-local-fallback", action="store_true", help="Explicitly allow local FFmpeg motion if remote LivePortrait fails")
    args = parser.parse_args()

    image_path = Path(args.image).resolve()
    audio_path = Path(args.audio).resolve()
    out_path = Path(args.out).resolve()

    img_check = validate_image_file(image_path)
    if not img_check.get("ok"):
        sys.stderr.write(f"Error: {img_check.get('error')}\n")
        sys.exit(1)
    if not audio_path.exists():
        sys.stderr.write(f"Error: Audio track not found: {audio_path}\n")
        sys.exit(1)

    env = load_env()
    talking_endpoint = env.get("TALKING_HEAD_ENDPOINT", "").strip()

    if talking_endpoint:
        success = animate_via_colab_tunnel(image_path, audio_path, out_path, talking_endpoint)
        if not success and args.allow_local_fallback:
            print("[gen_talking_avatar] Remote talking-head failed; running explicit local portrait mode...")
            success = generate_local_animated_portrait(image_path, audio_path, out_path)
    else:
        success = generate_local_animated_portrait(image_path, audio_path, out_path)

    if not success:
        sys.stderr.write(f"[gen_talking_avatar] Failed: {LAST_AVATAR_ERROR}\n")
        sys.exit(1)

if __name__ == "__main__":
    main()

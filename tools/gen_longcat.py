#!/usr/bin/env python3
"""
gen_longcat.py — Meituan LongCat-Video Generation Client.

LongCat-Video is Meituan's open-source 13.6B foundation video generation model
and audio-driven human talking-avatar system (https://github.com/meituan-longcat/LongCat-Video).

It unifies Text-to-Video (T2V), Image-to-Video (I2V), and Talking Avatar generation.
Because local inference requires 16GB–40GB VRAM (user GPU: 4GB VRAM), this client supports:
  1. Google Colab Tunnel Endpoint (LONGCAT_ENDPOINT or COLAB_VIDEO_ENDPOINT) — Free on Colab!
  2. Hugging Face Spaces API for LongCat-Video
  3. Local runner wrapper if user clones the repo into tools/longcat

Usage:
  python tools/gen_longcat.py --prompt "A cute little girl dancing happily" --out output/longcat.mp4
"""
import argparse
import json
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

from tools.cloud_gpu_client import generate_clip
from tools.pipeline_utils import configure_utf8_io, load_env_dict, redact_secrets, validate_media_file

configure_utf8_io()

LAST_LONGCAT_ERROR = ""


def load_env():
    return load_env_dict()


def generate_via_colab_tunnel(prompt, out_path, endpoint_url, aspect_ratio="9:16", duration=5.0, token=""):
    """Sends prompt to Cloud GPU tunnel using standardized async v2 API."""
    global LAST_LONGCAT_ERROR
    LAST_LONGCAT_ERROR = ""
    res = generate_clip(
        endpoint_url=endpoint_url,
        prompt=prompt,
        out_path=Path(out_path),
        model="longcat-video",
        aspect_ratio=aspect_ratio,
        duration=float(duration),
        token=token,
    )
    if res.get("ok"):
        return True
    LAST_LONGCAT_ERROR = redact_secrets(res.get("error") or "LongCat-Video cloud generation failed.")
    sys.stderr.write(f"[LongCat Cloud Error] {LAST_LONGCAT_ERROR}\n")
    return False

def generate_via_hf_spaces(prompt, out_path, aspect_ratio="9:16"):
    """Queries Hugging Face Space for Meituan LongCat."""
    print("Checking Hugging Face Spaces for Meituan LongCat-Video...")
    try:
        url = "https://meituan-longcat-longcat-video.hf.space/api/predict"
        payload = {"data": [prompt, 30, 6.0, "9:16"]}
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"}
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode())
            if "data" in data and len(data["data"]) > 0:
                res_url = data["data"][0]
                if isinstance(res_url, dict):
                    res_url = res_url.get("name") or res_url.get("url")
                if res_url:
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    urllib.request.urlretrieve(res_url, str(out_path))
                    print(f"[OK] Video saved to: {out_path}")
                    return True
    except Exception as e:
        print(f"[HF Space Error] {e}")
    return False

def main():
    parser = argparse.ArgumentParser(description="Meituan LongCat-Video Client")
    parser.add_argument("--prompt", required=True, help="Video prompt")
    parser.add_argument("--out", default="output/longcat.mp4", help="Output MP4 path")
    parser.add_argument("--provider", choices=["auto", "colab", "hf"], default="auto")
    parser.add_argument("--aspect", default="9:16", help="Aspect ratio")
    parser.add_argument("--duration", type=float, default=5.0, help="Target clip duration in seconds")
    args = parser.parse_args()

    env = load_env()
    out_path = Path(args.out).resolve()
    colab_endpoint = env.get("LONGCAT_ENDPOINT") or env.get("KAGGLE_VIDEO_ENDPOINT") or env.get("COLAB_VIDEO_ENDPOINT")
    token = env.get("KAGGLE_API_TOKEN") or env.get("COLAB_API_TOKEN") or env.get("CLOUD_API_TOKEN") or ""

    provider = args.provider
    if provider == "auto":
        if colab_endpoint:
            provider = "colab"
        else:
            print("=" * 60)
            print("Meituan LongCat-Video (13.6B Parameters)")
            print("=" * 60)
            print("Notice: LongCat-Video requires 16GB-40GB VRAM (your GPU has 4GB VRAM).")
            print("To generate on free Cloud GPU: follow CLOUD_GPU_SETUP.md")
            print("=" * 60)
            sys.exit(1)

    success = False
    if provider == "colab" and colab_endpoint:
        success = generate_via_colab_tunnel(args.prompt, out_path, colab_endpoint, aspect_ratio=args.aspect, duration=args.duration, token=token)
    elif provider == "hf":
        success = generate_via_hf_spaces(args.prompt, out_path)

    if not success:
        if LAST_LONGCAT_ERROR:
            sys.stderr.write(LAST_LONGCAT_ERROR + "\n")
        sys.exit(1)

if __name__ == "__main__":
    main()

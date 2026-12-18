#!/usr/bin/env python3
"""
gen_scene_images.py — 100% Free AI Scene Image Generator.

Generates high-resolution 9:16 vertical images (720x1280 or 1080x1920)
using free NVIDIA Sana / SDXL via Pollinations AI (0 API keys required).
Falls back gracefully if offline.
"""
import argparse
import os
from pathlib import Path
import sys
import time
import urllib.parse
import urllib.request
import urllib.error

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.pipeline_utils import configure_utf8_io, redact_secrets, validate_image_file

configure_utf8_io()

LAST_IMAGE_ERROR = ""


def generate_scene_image(prompt: str, out_path: Path, seed: int = 42, width: int = 512, height: int = 910) -> bool:
    """
    Downloads an AI image generated from prompt using Pollinations AI.
    Never substitutes a blank black canvas on failure; sets LAST_IMAGE_ERROR instead.
    """
    global LAST_IMAGE_ERROR
    LAST_IMAGE_ERROR = ""
    out_path = Path(out_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_name(f".tmp_{out_path.name}")

    clean_prompt = prompt.strip().replace("\n", " ")
    encoded_prompt = urllib.parse.quote(clean_prompt)
    url = f"https://image.pollinations.ai/prompt/{encoded_prompt}?width={width}&height={height}&model=sana&nologo=true&seed={seed}"

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        }
    )

    last_err = "Unknown image generation error"
    max_retries = 3
    for attempt in range(1, max_retries + 1):
        try:
            print(f"Generating scene image (attempt {attempt}/{max_retries})...")
            with urllib.request.urlopen(req, timeout=45) as resp:
                data = resp.read()
                tmp_path.write_bytes(data)
                check = validate_image_file(tmp_path)
                if check.get("ok"):
                    tmp_path.replace(out_path)
                    print(f"[OK] Scene image saved: {out_path} ({len(data)} bytes)")
                    return True
                last_err = check.get("error", "Invalid image data returned")
                tmp_path.unlink(missing_ok=True)
        except urllib.error.HTTPError as e:
            last_err = f"HTTP {e.code} {e.reason}"
            print(f"[HTTP Error {e.code}] {e.reason}")
            if e.code == 402:
                fallback_url = f"https://image.pollinations.ai/prompt/{encoded_prompt}?width={width}&height={height}&nologo=true&seed={seed}"
                try:
                    req_fb = urllib.request.Request(fallback_url, headers=req.headers)
                    with urllib.request.urlopen(req_fb, timeout=45) as resp_fb:
                        data = resp_fb.read()
                        tmp_path.write_bytes(data)
                        check = validate_image_file(tmp_path)
                        if check.get("ok"):
                            tmp_path.replace(out_path)
                            print(f"[OK] Fallback scene image saved: {out_path}")
                            return True
                        last_err = check.get("error", "Invalid fallback image data")
                        tmp_path.unlink(missing_ok=True)
                except Exception as fb_err:
                    last_err = redact_secrets(str(fb_err))
                    print(f"[Fallback error] {last_err}")
            time.sleep(2)
        except Exception as e:
            last_err = redact_secrets(str(e))
            print(f"[Network error] {last_err}")
            time.sleep(2)

    tmp_path.unlink(missing_ok=True)
    LAST_IMAGE_ERROR = f"Image generation failed after {max_retries} attempts: {last_err}"
    sys.stderr.write(f"[image_generation] {LAST_IMAGE_ERROR}\n")
    return False

def main():
    parser = argparse.ArgumentParser(description="Free AI Scene Image Generator")
    parser.add_argument("--prompt", required=True, help="Image prompt")
    parser.add_argument("--out", required=True, help="Output image file path")
    parser.add_argument("--seed", type=int, default=42, help="Generation seed")
    parser.add_argument("--width", type=int, default=512, help="Image width")
    parser.add_argument("--height", type=int, default=910, help="Image height")
    args = parser.parse_args()

    success = generate_scene_image(args.prompt, Path(args.out), args.seed, args.width, args.height)
    if not success:
        sys.exit(1)

if __name__ == "__main__":
    main()

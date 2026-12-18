import argparse
import json
from pathlib import Path
import sys

import numpy as np
import soundfile as sf
from kokoro_onnx import Kokoro

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.pipeline_utils import configure_utf8_io

configure_utf8_io()

parser = argparse.ArgumentParser(description="Kokoro ONNX Voice Generator")
parser.add_argument("--project", default="shorts/short-2-math", help="Project relative path")
parser.add_argument("--beats", default=None, help="Explicit beats.json path (overrides --project)")
parser.add_argument("--out", default=None, help="Explicit output voice.wav path")
parser.add_argument("--timings", default=None, help="Optional output timings.json path")
parser.add_argument("--voice", default="af_heart", help="Kokoro voice name")
parser.add_argument("--speed", type=float, default=1.0, help="Speech speed multiplier")
args = parser.parse_args()

PROJECT_DIR = ROOT / args.project
BEATS = Path(args.beats).resolve() if args.beats else (PROJECT_DIR / "beats.json")
if not BEATS.exists():
    print(f"Error: {BEATS} not found!")
    sys.exit(1)

MODEL = ROOT / "models/kokoro/kokoro-v1.0.int8.onnx"
VOICES = ROOT / "models/kokoro/voices-v1.0.bin"

if args.out:
    output = Path(args.out).resolve()
    OUTPUT_DIR = output.parent
else:
    OUTPUT_DIR = PROJECT_DIR / "output/kokoro"
    output = OUTPUT_DIR / "voice.wav"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

VOICE = args.voice
SPEED = args.speed

if not MODEL.exists() or not VOICES.exists():
    sys.stderr.write(f"Missing Kokoro model files ({MODEL} / {VOICES})\n")
    sys.exit(1)

print(f"Loading Kokoro model for project: {args.project}...")
model = Kokoro(str(MODEL), str(VOICES))

with open(BEATS, encoding="utf-8") as f:
    data = json.load(f)

lines = data.get("vo", [])
sample_rate = 24000
chunks = []
word_timings = []
cursor_sec = 0.0

print(f"Generating {len(lines)} narration lines with voice '{VOICE}'...")

for i, line in enumerate(lines):
    text = str(line.get("text", "")).strip()
    if not text:
        continue
    requested_start = float(line.get("start", cursor_sec))
    actual_start = max(cursor_sec, requested_start)

    if actual_start > cursor_sec:
        gap_samples = int(round((actual_start - cursor_sec) * sample_rate))
        if gap_samples > 0:
            chunks.append(np.zeros(gap_samples, dtype=np.float32))
            cursor_sec = actual_start

    print(f"{i + 1}/{len(lines)}: {text}")

    samples, rate = model.create(
        text,
        voice=VOICE,
        speed=SPEED,
        lang="en-us"
    )

    samples = np.asarray(samples, dtype=np.float32)
    clip_path = OUTPUT_DIR / f"line_{i + 1:02d}.wav"
    sf.write(clip_path, samples, rate)

    duration = len(samples) / float(rate)
    actual_end = cursor_sec + duration
    chunks.append(samples)
    line["start"] = round(cursor_sec, 3)
    line["end"] = round(actual_end, 3)

    words = text.split()
    if words:
        w_dur = duration / len(words)
        for wi, w in enumerate(words):
            word_timings.append({
                "word": w,
                "start": round(cursor_sec + wi * w_dur, 3),
                "duration": round(w_dur, 3),
                "end": round(cursor_sec + (wi + 1) * w_dur, 3),
            })

    cursor_sec = actual_end + 0.15
    print(f"   Start: {line['start']:.2f}s | Duration: {duration:.2f}s")

if not chunks:
    sys.stderr.write("Error: No narration lines synthesized from beats.json\n")
    sys.exit(1)

final_audio = np.concatenate(chunks).astype(np.float32)
sf.write(output, final_audio, sample_rate)

# Persist synchronized timestamps back to beats.json and timings.json
with open(BEATS, "w", encoding="utf-8") as f:
    json.dump(data, f, indent=2, ensure_ascii=False)

if args.timings:
    t_path = Path(args.timings).resolve()
    t_path.parent.mkdir(parents=True, exist_ok=True)
    t_path.write_text(json.dumps(word_timings, indent=2, ensure_ascii=False), encoding="utf-8")

print("\n[OK] Kokoro narration generated successfully!")
print("Output:", output)

#!/usr/bin/env python3
"""
video_compositor.py — Universal Video, Voice, Music & Captions Compositor.

Takes ANY video clip (from HunyuanVideo, FreeVideo, LongCat-Video, Seedance, Storyboard,
Talking Avatar, or user upload), layers:
1. Spoken voiceover (Kokoro / Edge-TTS multilingual)
2. Auto-sound design (SFX bus placed at narrative beat transitions)
3. Background music bed (ducked under speech with sidechain compression)
4. Kinetic yellow/white high-retention subtitles (ASS TikTok/Shorts style)
and exports a broadcast-quality 1080×1920 (9:16) viral YouTube Short.

Uses standard FFmpeg (pre-installed).
"""
import argparse
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent

# Import audio engine & validation helpers
try:
    from tools.audio_ducker import mix_voice_and_music
    from tools.auto_sound_designer import design_and_render_sfx
    from tools.pipeline_utils import configure_utf8_io, probe_media, redact_secrets, utf8_subprocess_env, validate_media_file
except ImportError:
    sys.path.insert(0, str(ROOT))
    from tools.audio_ducker import mix_voice_and_music
    from tools.auto_sound_designer import design_and_render_sfx
    from tools.pipeline_utils import configure_utf8_io, probe_media, redact_secrets, utf8_subprocess_env, validate_media_file

configure_utf8_io()


class CompositorError(RuntimeError):
    """Structured error carrying failed pipeline stage and reason."""
    def __init__(self, stage: str, message: str):
        super().__init__(message)
        self.stage = stage
        self.message = message


def get_media_duration(file_path):
    """Returns verified duration in seconds using ffprobe, raising CompositorError on failure."""
    info = probe_media(Path(file_path))
    if not info.get("ok") or info.get("duration", 0.0) <= 0.0:
        raise CompositorError(
            info.get("stage", "ffprobe_validation"),
            info.get("error", f"Failed to probe media duration: {file_path}"),
        )
    return float(info["duration"])


def format_ass_time(seconds):
    """Converts seconds into ASS timestamp H:MM:SS.cs"""
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    cs = int((seconds - int(seconds)) * 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def generate_ass_subtitles(beats_or_vo, out_ass_path):
    """Generates a viral-styled ASS subtitle file (TikTok / YouTube Shorts style)."""
    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: ShortsDefault,Arial,64,&H0000FFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,1,0,1,4,2,2,40,40,320,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = []
    for item in beats_or_vo:
        text = item.get("text", "") or item.get("narration", "")
        text = text.strip()
        if not text:
            continue
        start = float(item.get("start", 0))
        end = float(item.get("end", start + 3.0))

        # Split into punchy 4-6 word chunks so viewers can read effortlessly
        words = text.split()
        chunk_size = 5
        if len(words) <= chunk_size:
            start_str = format_ass_time(start)
            end_str = format_ass_time(end)
            events.append(f"Dialogue: 0,{start_str},{end_str},ShortsDefault,,0,0,0,,{text.upper()}")
        else:
            total_chunks = math.ceil(len(words) / chunk_size)
            chunk_dur = (end - start) / total_chunks
            for idx in range(total_chunks):
                sub_words = words[idx * chunk_size : (idx + 1) * chunk_size]
                c_start = start + idx * chunk_dur
                c_end = start + (idx + 1) * chunk_dur
                events.append(
                    f"Dialogue: 0,{format_ass_time(c_start)},{format_ass_time(c_end)},ShortsDefault,,0,0,0,,{' '.join(sub_words).upper()}"
                )

    out_ass_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_ass_path, "w", encoding="utf-8") as f:
        f.write(header + "\n".join(events) + "\n")


def prepare_master_audio(audio_in, beats_data, work_dir, music_bed="lofi-warm", sfx_enabled=True, sfx_file=None, target_duration=None):
    """
    Masters the audio pass:
    Voice + Auto-SFX + Ducked Music Bed -> single clean 48kHz stereo WAV.
    If audio_in is None / 'none', generates a clean ambient track of target_duration seconds.
    Checks every FFmpeg step strictly and never silently discards errors.
    """
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    audio_str = str(audio_in) if audio_in else ""
    audio_path = Path(audio_in).resolve() if (audio_in and audio_str.lower() != "none") else None
    has_spoken_voice = False

    if not audio_path:
        total_dur = float(target_duration) if target_duration else 10.0
        silent_stem = work_dir / "temp_silent_stem.wav"
        res_sil = subprocess.run([
            "ffmpeg", "-y", "-hide_banner",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
            "-t", f"{total_dur:.3f}", "-c:a", "pcm_s16le", str(silent_stem)
        ], env=utf8_subprocess_env(), capture_output=True, text=True, encoding="utf-8", errors="replace")
        if res_sil.returncode != 0 or not silent_stem.exists():
            raise CompositorError(
                "ffmpeg_compositing",
                f"Failed to synthesize base silent audio stem: {redact_secrets(res_sil.stderr or res_sil.stdout)}",
            )
        current_voice_stem = silent_stem
        voice_dur = 0.0
    else:
        if not audio_path.exists():
            raise CompositorError("voice_generation", f"Expected voice audio file does not exist: {audio_path}")
        voice_info = validate_media_file(audio_path, require_video=False, require_audio=True, min_duration=0.05, min_bytes=256)
        if not voice_info.get("ok"):
            raise CompositorError("voice_generation", f"Invalid voice audio track: {voice_info.get('error')}")
        voice_dur = float(voice_info["duration"])
        has_spoken_voice = True
        # Never cut narration shorter than actual spoken audio
        if target_duration:
            total_dur = max(float(target_duration), voice_dur + 0.25)
        else:
            total_dur = voice_dur + 0.3
        current_voice_stem = audio_path

    # Step 1: Render and layer SFX bus if enabled
    if sfx_enabled:
        sfx_bus_path = work_dir / "temp_sfx_bus.wav"
        if sfx_file and Path(sfx_file).exists():
            sfx_bus_path = Path(sfx_file).resolve()
        else:
            print(f"[video_compositor] Scoring auto-SFX bus for {len(beats_data)} beats...")
            design_and_render_sfx(beats_data, total_dur, sfx_bus_path)

        if not sfx_bus_path.exists():
            raise CompositorError("audio_mixing", "Auto-SFX bus generation did not produce an audio file.")

        voice_sfx_path = work_dir / "temp_voice_sfx.wav"
        cmd_mix_sfx = [
            "ffmpeg", "-y", "-hide_banner",
            "-i", str(current_voice_stem),
            "-i", str(sfx_bus_path),
            "-filter_complex",
            "[0:a]aformat=sample_rates=48000:channel_layouts=stereo[a0];"
            "[1:a]aformat=sample_rates=48000:channel_layouts=stereo[a1];"
            "[a0][a1]amix=inputs=2:normalize=0:dropout_transition=0[mix];"
            "[mix]alimiter=level_in=1:level_out=1:limit=0.97[outa]",
            "-map", "[outa]",
            "-c:a", "pcm_s16le",
            "-t", f"{total_dur:.3f}",
            str(voice_sfx_path)
        ]
        res_sfx = subprocess.run(cmd_mix_sfx, env=utf8_subprocess_env(), capture_output=True, text=True, encoding="utf-8", errors="replace")
        if res_sfx.returncode != 0 or not voice_sfx_path.exists():
            raise CompositorError(
                "ffmpeg_compositing",
                f"FFmpeg SFX mixing failed: {redact_secrets(res_sfx.stderr or res_sfx.stdout)}",
            )
        current_voice_stem = voice_sfx_path

    # Step 2: Layer ducked background music bed if enabled
    if music_bed and str(music_bed).lower() not in ["none", "off", "disabled"]:
        master_audio_path = work_dir / f"temp_master_{music_bed}.wav"
        print(f"[video_compositor] Applying sidechain ducking for music bed '{music_bed}'...")
        try:
            mix_voice_and_music(
                current_voice_stem,
                music_bed,
                master_audio_path,
                bed_gain_db=-12.0,
                duck_db=10.0,
                fade_sec=1.5,
                target_duration=total_dur,
            )
        except Exception as e:
            raise CompositorError("audio_mixing", f"Music ducking failed: {redact_secrets(str(e))}")
        if not master_audio_path.exists():
            raise CompositorError("audio_mixing", "Music ducking failed to create output WAV.")
        return master_audio_path, total_dur, has_spoken_voice, voice_dur

    return current_voice_stem, total_dur, has_spoken_voice, voice_dur


def composite_short(
    video_in,
    audio_in,
    beats_data,
    out_path,
    music_bed="lofi-warm",
    sfx_enabled=True,
    sfx_in=None,
    captions_enabled=False,
    target_duration=None,
    allow_loop=False,
    work_dir=None,
):
    """
    Composites video + voice + ducked music + SFX into a 1080x1920 Short.
    Captions are only burned when captions_enabled is explicitly True.
    Never automatically loops short clips unless allow_loop=True, never silently cuts narration,
    and validates the final MP4 with FFprobe + FFmpeg decode checks.
    Returns a dict: {"ok": bool, "stage": str, "error": str, ...}.
    """
    video_in = Path(video_in).resolve()
    out_path = Path(out_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    w_dir = Path(work_dir).resolve() if work_dir else out_path.parent
    w_dir.mkdir(parents=True, exist_ok=True)

    # 0. Strict input video validation (catches corrupt/missing/truncated inputs early)
    vin_check = validate_media_file(video_in, require_video=True, require_audio=False, min_duration=0.1, min_bytes=512, check_decode=True)
    if not vin_check.get("ok"):
        err = vin_check.get("error", "Invalid input video")
        sys.stderr.write(f"[video_compositor] Input video validation failed: {err}\n")
        return {"ok": False, "stage": vin_check.get("stage", "media_validation"), "error": err}

    video_dur = float(vin_check["duration"])
    eff_target_dur = float(target_duration) if target_duration else None

    # 1. Master Audio Pass (Voice + SFX + Ducked Music)
    try:
        master_audio, audio_dur, has_spoken_voice, voice_dur = prepare_master_audio(
            audio_in,
            beats_data,
            w_dir,
            music_bed=music_bed,
            sfx_enabled=sfx_enabled,
            sfx_file=sfx_in,
            target_duration=eff_target_dur,
        )
    except CompositorError as ce:
        sys.stderr.write(f"[video_compositor:{ce.stage}] {ce.message}\n")
        return {"ok": False, "stage": ce.stage, "error": ce.message}
    except Exception as e:
        msg = redact_secrets(str(e))
        sys.stderr.write(f"[video_compositor:audio_mixing] {msg}\n")
        return {"ok": False, "stage": "audio_mixing", "error": msg}

    # Never cut narration; honor target_duration when voice fits inside it
    out_dur = max(eff_target_dur or 0.0, audio_dur, (voice_dur + 0.25) if has_spoken_voice else 0.0)
    if out_dur <= 0.0:
        out_dur = video_dur

    # 2. Enforce footage sufficiency unless user explicitly enabled allow_loop
    tolerance = 0.5
    if not allow_loop and video_dur < (out_dur - tolerance):
        if has_spoken_voice and voice_dur > video_dur + 0.25:
            msg = (
                f"Insufficient footage for narration: voiceover is {voice_dur:.2f}s "
                f"(target {out_dur:.2f}s), but generated video is only {video_dur:.2f}s."
            )
        else:
            msg = (
                f"Insufficient footage: requested {out_dur:.2f}s video, "
                f"but generated video is only {video_dur:.2f}s."
            )
        sys.stderr.write(f"[video_compositor:insufficient_footage] {msg}\n")
        return {"ok": False, "stage": "insufficient_footage", "error": msg}

    # 3. Optional Subtitles pass
    if captions_enabled and beats_data:
        try:
            ass_path = w_dir / "temp_captions.ass"
            generate_ass_subtitles(beats_data, ass_path)
            if not ass_path.exists() or ass_path.stat().st_size == 0:
                raise RuntimeError("Generated ASS subtitle file is empty.")
            ass_escaped = str(ass_path).replace("\\", "/").replace(":", "\\:")
            filter_graph = f"[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,subtitles='{ass_escaped}'[v]"
        except Exception as e:
            msg = f"Caption generation failed: {redact_secrets(str(e))}"
            sys.stderr.write(f"[video_compositor:caption_generation] {msg}\n")
            return {"ok": False, "stage": "caption_generation", "error": msg}
    else:
        filter_graph = "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920[v]"

    cmd = ["ffmpeg", "-y", "-hide_banner"]

    # Loop ONLY when explicitly authorized by allow_loop=True
    if allow_loop and video_dur < (out_dur - 0.15):
        cmd.extend(["-stream_loop", "-1"])

    cmd.extend(["-i", str(video_in)])

    has_expected_audio = False
    if master_audio and master_audio.exists():
        cmd.extend(["-i", str(master_audio)])
        audio_map = "1:a"
        has_expected_audio = True
    elif vin_check.get("has_audio"):
        audio_map = "0:a"
        has_expected_audio = True
    else:
        # No audio bed, SFX, or voice requested -> add explicit silent track for universal MP4 playback
        audio_map = None

    cmd.extend([
        "-filter_complex", filter_graph,
        "-map", "[v]",
    ])
    if audio_map:
        cmd.extend(["-map", audio_map])

    cmd.extend([
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-movflags", "+faststart",
        "-preset", "fast",
        "-crf", "20",
    ])
    if audio_map:
        cmd.extend(["-c:a", "aac", "-b:a", "192k"])
    else:
        cmd.append("-an")

    cmd.extend(["-t", f"{out_dur:.3f}", str(out_path)])

    print(f"Compositing short: {out_path}...")
    res = subprocess.run(cmd, env=utf8_subprocess_env(), capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0 or not out_path.exists():
        err = redact_secrets(res.stderr or res.stdout or f"FFmpeg exited with code {res.returncode}")
        sys.stderr.write(f"FFmpeg compositing error:\n{err}\n")
        return {"ok": False, "stage": "ffmpeg_compositing", "error": f"FFmpeg compositing failed: {err}"}

    # 4. Strict output validation (existence, size, video stream, required audio stream, duration, playability)
    min_expected = max(0.2, min(out_dur, video_dur if not allow_loop else out_dur) - 0.6)
    vout_check = validate_media_file(
        out_path,
        require_video=True,
        require_audio=has_expected_audio,
        min_duration=min_expected,
        min_bytes=2048,
        check_decode=True,
    )
    if not vout_check.get("ok"):
        err = vout_check.get("error", "Composited MP4 validation failed")
        sys.stderr.write(f"[video_compositor] Output validation failed: {err}\n")
        return {"ok": False, "stage": vout_check.get("stage", "media_validation"), "error": err}

    if has_spoken_voice and vout_check["duration"] < (voice_dur - 0.25):
        err = f"Composited duration ({vout_check['duration']:.2f}s) cut narration ({voice_dur:.2f}s)."
        sys.stderr.write(f"[video_compositor:narration_truncated] {err}\n")
        return {"ok": False, "stage": "narration_sync", "error": err}

    print(f"[OK] Final Short ready: {out_path} ({vout_check['duration']:.2f}s, {vout_check['width']}x{vout_check['height']})")
    return {
        "ok": True,
        "output_path": str(out_path),
        "duration": vout_check["duration"],
        "width": vout_check["width"],
        "height": vout_check["height"],
        "has_audio": vout_check["has_audio"],
        "size": vout_check["size"],
    }


def main():
    parser = argparse.ArgumentParser(description="Universal Video Compositor")
    parser.add_argument("--video", required=True, help="Input video MP4")
    parser.add_argument("--audio", required=True, help="Voiceover audio WAV/MP3 or 'none'")
    parser.add_argument("--beats", required=True, help="beats.json or text script")
    parser.add_argument("--out", required=True, help="Output MP4")
    parser.add_argument("--work-dir", default=None, help="Temporary working directory for stems/subtitles")
    parser.add_argument("--music", default="lofi-warm", help="Background music bed (e.g. lofi-warm, ambient-pad, none)")
    parser.add_argument("--sfx", action="store_true", default=True, help="Enable auto sound effects")
    parser.add_argument("--no-sfx", dest="sfx", action="store_false", help="Disable auto sound effects")
    parser.add_argument("--sfx-file", help="Optional pre-rendered SFX audio track")
    parser.add_argument("--captions", dest="captions", action="store_true", default=False, help="Burn kinetic captions into the video (disabled by default)")
    parser.add_argument("--no-captions", dest="captions", action="store_false", help="Do not burn captions (default)")
    parser.add_argument("--allow-loop", action="store_true", default=False, help="Explicitly allow looping short video clips")
    parser.add_argument("--duration", type=float, default=None, help="Explicit output duration in seconds")
    args = parser.parse_args()

    beats_data = []
    p_beats = Path(args.beats)
    if p_beats.exists():
        try:
            with open(p_beats, encoding="utf-8") as f:
                b_json = json.load(f)
                beats_data = b_json.get("scenes") or b_json.get("vo") or []
        except Exception as e:
            sys.stderr.write(f"[video_compositor] Failed to parse beats file {p_beats}: {e}\n")
            if args.captions:
                sys.exit(1)

    res = composite_short(
        args.video,
        args.audio,
        beats_data,
        args.out,
        music_bed=args.music,
        sfx_enabled=args.sfx,
        sfx_in=args.sfx_file,
        captions_enabled=args.captions,
        target_duration=args.duration,
        allow_loop=args.allow_loop,
        work_dir=args.work_dir,
    )
    if not res.get("ok"):
        sys.stderr.write(json.dumps(res) + "\n")
        sys.exit(1)


if __name__ == "__main__":
    main()

# VideoGenerator / VideoAI Studio — Complete Technical Audit (`PROJECT_AUDIT.md`)

**Audit Scope:** Full read-only technical audit of frontend (`web/index.html`), HTTP backend (`server.py`), AI video generation clients, Cinema Studio, Storyboard & Character Consistency engines, Voiceover & Subtitle pipelines, FFmpeg Audio/Video Compositor, Face Swap & Video Recast (Phase 4), Google Colab & Kaggle notebooks, Freefield & Remotion integrations, launcher scripts, local GPU/VRAM compatibility, and installed dependencies.

**Constraints Honored:** No source code modified, no files deleted, no API keys or secrets exposed, and no paid API credits consumed.

---

## 1. Verified Hardware, OS, Runtimes & Environment Inventory

### 1.1 Local Hardware & OS
| Component | Verified Value |
| :--- | :--- |
| **OS / Platform** | `Windows-10-10.0.26300-SP0` (`AMD64`) |
| **CPU** | 12 logical cores (`CPU_Count: 12`) |
| **System RAM** | `15.73 GB` |
| **GPU (`nvidia-smi`)** | `NVIDIA GeForce RTX 2050` |
| **VRAM** | `4096 MiB` (4 GB) |
| **GPU Driver / CUDA** | Driver `555.97`, CUDA `12.5` |

### 1.2 Toolchain & Runtime Versions
| Tool / Runtime | Verified Version / Status |
| :--- | :--- |
| **FFmpeg** | `8.1.2-full_build-www.gyan.dev` |
| **Node.js** | `v24.18.0` |
| **npm** | `12.0.2` |
| **Active Project Python** | `.venv-kokoro\Scripts\python.exe` (`Python 3.11.15`) |
| **Global `python`** | Outside sandbox: `C:\Users\ASUS\AppData\Local\hermes\hermes-agent\venv\Scripts\python.exe` (`Python 3.11.15`, `No module named pip`). Inside sandbox: `Access is denied`. |
| **Node Dependencies** | `remotion/node_modules` present (`remotion ^4.0.486`, `react ^18.3.1`, `lucide-react ^1.23.0`, `chroma-js ^3.2.0`); `freefield/node_modules` present (`@comfyorg/sdk 0.5.0`, `ajv ^8.20.0`, `typescript ^7.0.2`, requires `node >=22.6.0`). |

### 1.3 Python Packages in `.venv-kokoro`
- **Installed:** `kokoro-onnx 0.6.1`, `edge-tts 7.3.1`, `onnxruntime 1.32.0`, `numpy 2.4.6`, `soundfile 0.14.0`, `phonemizer 3.6.0`, `espeakng-loader 0.2.4`, `requests 2.34.2`, `google-api-python-client 2.202.0`, `kaggle` (importable).
- **Missing:** `cv2` (`opencv-python`), `PIL` (`pillow`), `torch`, `diffusers`, `transformers`, `accelerate`, `rembg`.

### 1.4 Local Model Files & Environment Configuration (Redacted)
| File / Asset | Verified State |
| :--- | :--- |
| `models/kokoro/kokoro-v1.0.int8.onnx` | Present (`114,119,327` bytes) |
| `models/kokoro/voices-v1.0.bin` | Present (`28,214,398` bytes) |
| `models/haarcascade_frontalface_default.xml` | Present (`930,127` bytes) |
| `models/face_detection_yunet_2023mar.onnx` | **Corrupt / Unpulled Git LFS pointer (`131` bytes)** — text pointer `oid sha256:8f2383e4...` instead of binary weights |
| `.env` (keys redacted) | Populated: `MAITOKEN_API_KEY`, `MAITOKEN_BASE_URL`, `COLAB_VIDEO_ENDPOINT`, `COMFY_BASE_URL`, `COMFY_API_KEY`, `COMFY_CLOUD_API_KEY`. Empty: `ELEVENLABS_API_KEY`, `GEMINI_API_KEY`, `FAL_KEY`. |
| `freefield/.env` (keys redacted) | Populated: `COMFY_BASE_URL`, `FREEFIELD_TOKEN`, `PORT`, `FREEFIELD_HOST`, `FREEFIELD_DRAFTS`. |

---

## 2. Executive Summary: Why Generated Videos Fail Expectations

1. **2D Slideshows Disguised as AI Video:** Both `Cinema Studio` (`tools/cinema_studio.py`) and `Multi-Scene Storyboard` (`tools/storyboard_engine.py`, `tools/animate_scenes.py`) plus the `Talking Avatar` local fallback (`tools/gen_talking_avatar.py`) generate **static 512×910 still images** (from Pollinations or a fallback still) and animate them strictly with **FFmpeg 2D `zoompan`**, upscaling 2.1× to 1080×1920. No video diffusion or neural portrait lip-sync runs in those modes.
2. **Short/Looping Clips & Mismatched Durations:** Measured sample `shorts/short-14-dance/output/colab_raw.mp4` is **512×512 @ 8 fps, 2.00s**. `tools/video_compositor.py` infinitely loops short raw clips (`-stream_loop -1`) to cover 10s–15.3s audio, producing repetitive loops. Conversely, passing `--duration` cuts audio/video mid-stream (`-t`).
3. **Colab vs. Kaggle Protocol & Model Desync:** `colab/VideoAI_Unified_Studio.ipynb` Step 3 is a duplicate copy of ComfyUI (`port 8188`) and lacks any `/api/generate` or `/api/status` endpoints. `gen_freevideo.py` and `gen_longcat.py` lack async job polling against Kaggle's `/api/status/{job_id}`, and `/api/animate-portrait` (`tools/gen_talking_avatar.py`) does not exist in either notebook. Kaggle's LTX-Video notebook also faces T4 14.56 GB VRAM pressure on 241 frames (`10s @ 24fps`), `bfloat16`/`float16` mixed dtypes, and downscales output to `540×960` before FFmpeg upscales back to `1080×1920`.
4. **Hardcoded Templates & Ignored User Prompts:** `storyboard_engine.py` uses 5 generic beat templates (`action` barely uses the topic), `server.py` invokes `maitoken_client.py` (which requests non-existent `gemini-3.8-flash` in a 40s 6-beat schema) on every run, `upload_youtube.py` ignores `--title` and always uploads `short-2-math` with a math title, and `cinema_studio.py` hardcodes `seed=42` and `duration=6.0`.
5. **Broken Face Swap & Missing `.venv-kokoro` Dependencies:** `run.bat` launches `server.py` using `.venv-kokoro\Scripts\python.exe`, which lacks `cv2` and `PIL`. Meanwhile, `web/index.html` sends `FormData` to `/api/upload-video` (which only accepts JSON+base64), and the default `dancing_girl` preset points to a nonexistent `short-14-dance-final.mp4`.

---

## 3. Detailed Technical Audit by Investigation Area

### 3.1 Irrelevant Video Generation

| Severity | File & Line | Root Cause | Recommended Solution |
| :--- | :--- | :--- | :--- |
| **Critical** | [cinema_studio.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/cinema_studio.py#L431-L436) | If Pollinations image generation fails, `generate_cinema_short` silently copies `media/projects/dancing-girl/b1-dance.png` and renders a video of a 3D dancing girl regardless of the user's prompt. | Return explicit failure (`{"ok": False, "error": ...}`) on still-generation failure instead of substituting an unrelated image asset. |
| **Critical** | [gen_scene_images.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/gen_scene_images.py#L74-L96) | On Pollinations failure (HTTP 402/rate limit/network timeout), `create_canvas_fallback` generates a blank `#0d1117` solid-color 1-frame image and returns `True`, producing a blank black video. | Fail loudly with actionable diagnostics, or route still generation to a configured local/ComfyUI/Gemini (`tools/gen_image.py`) image workflow. |
| **High** | [storyboard_engine.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/storyboard_engine.py#L42-L86) | `decompose_story()` hardcodes 5 generic visual `action` strings (`"looking directly forward with intense curiosity... at a mysterious glowing phenomenon"`) and only inserts `topic_clean` once in beat 1's narration. Scenes 2–5 do not reflect the user's prompt. | Decompose the user's prompt dynamically via LLM (with structured per-scene visual actions derived from the prompt) and validate scene relevance before rendering. |
| **High** | [server.py](file:///d:/Antigravity_Projects/VideoGenerator/server.py#L811-L812) | When in Avatar mode (or if an avatar upload fails), if `avatarPath` is falsy, `server.py` silently defaults to `media/projects/dancing-girl/b1-dance.png` instead of requiring a user portrait. | Require `avatarPath` explicitly when `category == "avatar"` and return HTTP 400 with a clear UI prompt if missing. |
| **High** | [server.py](file:///d:/Antigravity_Projects/VideoGenerator/server.py#L685-L687) & [server.py](file:///d:/Antigravity_Projects/VideoGenerator/server.py#L728-L738) | `maitoken_client.generate_script` is called on every prompt (including visual T2V and 10s Cloud GPU clips), injecting a 6-beat narration structure. `skip_voice` only skips voice if exact substrings (`"no cgi"`, `"24fps"`, `"4k resolution"`, etc.) match, so normal visual prompts without those tags get read aloud as voiceover. | Separate visual prompt vs. narration script explicitly in the UI; never auto-enable spoken narration of raw camera prompts for visual T2V cores unless the user supplies a narration script or selects "AI Narrator". |

---

### 3.2 Slideshow-Like Animations

| Severity | File & Line | Root Cause | Recommended Solution |
| :--- | :--- | :--- | :--- |
| **Critical** | [cinema_studio.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/cinema_studio.py#L333-L452) | `compile_cinema_prompts` generates a `motion_prompt` intended for `Wan 2.5 / Kling / LTX-Video`, but `generate_cinema_short` **never sends it to a video model** — it creates one 512×910 still and applies 2D FFmpeg `zoompan` (`render_cinema_motion_clip`, lines 348–396). | Route Cinema Studio's `still_prompt` / `motion_prompt` to an I2V/T2V backend (ComfyUI Freefield/Cloud GPU/Comfy Router) and reserve FFmpeg `zoompan` strictly for an explicit "2D Ken Burns Preview" mode. |
| **Critical** | [animate_scenes.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/animate_scenes.py#L62-L141) | Every storyboard scene is a static image animated with 2D `zoompan` (lines 63–67). Furthermore, `stitch_scene_clips` declares `transition_dur: float = 0.3` (line 90) and claims "smooth transitions" in its docstring (line 92), but uses FFmpeg `concat` demuxer (lines 110–127) with hard cuts. | Dispatch each scene beat to an I2V model (`image -> video` using scene still as frame 0) or implement actual `xfade` transitions (`offset`, `duration=transition_dur`) in `stitch_scene_clips`. |
| **High** | [gen_talking_avatar.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/gen_talking_avatar.py#L94-L135) | `generate_local_animated_portrait` does not synthesize lip movement, jaw motion, or blinking; it applies `zoompan=z='min(zoom+0.0003,1.06)':...:x='...+sin(in/15)*4'` (line 108) over a static photo. | Integrate an actual talking-head pipeline (LivePortrait / SadTalker / MuseTalk / EchoMimic) on the Cloud GPU notebook and expose it clearly instead of faking lip-sync with 2D pan/zoom. |

---

### 3.3 Poor Video Quality

| Severity | File & Line | Root Cause | Recommended Solution |
| :--- | :--- | :--- | :--- |
| **Critical** | [gen_scene_images.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/gen_scene_images.py#L20-L31) & [animate_scenes.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/animate_scenes.py#L63-L67) | Still images are requested at **512×910** (`storyboard_engine.py:129`, `cinema_studio.py:429`) from Pollinations (`model=sana`, fallback default). `zoompan` then scales **512×910 up ~2.1× to 1080×1920** and zooms further in, amplifying compression noise and producing blurry frames and pixel shimmer. | Generate stills at ≥720×1280 or 1080×1920 (e.g., Flux/SDXL via ComfyUI/Cloud GPU or `tools/gen_image.py`), and apply `lanczos` scaling + sub-pixel `zoompan` upscale pre-factor (e.g., scale 2160×3840 before `zoompan`) to avoid integer-pixel jitter. |
| **Critical** | `shorts/short-14-dance/output/colab_raw.mp4` (`ffprobe`) | Verified raw Cloud GPU artifact is **512×512 @ 8 fps, 2.00s**. `video_compositor.py:215` stretches 512×512 up to 1080×1920 (`force_original_aspect_ratio=increase,crop=1080:1920`), destroying detail and clarity. | Upgrade cloud generator output resolution/fps (e.g. 720p/576×1024+ @ 24fps) and optionally run temporal interpolation (`RIFE`) / spatial upscaling before compositing. |
| **High** | [Kaggle_VideoAI_Studio.ipynb](file:///d:/Antigravity_Projects/VideoGenerator/kaggle/Kaggle_VideoAI_Studio.ipynb#L203-L209) & [Kaggle_VideoAI_Studio.ipynb](file:///d:/Antigravity_Projects/VideoGenerator/kaggle/Kaggle_VideoAI_Studio.ipynb#L305-L314) | After running the 2× latent upscaler to `640×1152`, line 305 **downscales frames back to `540×960` (`exp_w, exp_h`)** before encoding, and `video_compositor.py:215` upscales `540×960` back to `1080×1920` — double resampling loss. | Keep the full `640×1152` (or `720×1280` / `576×1024`) resolution during `export_to_video` and FFmpeg encode instead of downscaling to `540×960`. |
| **Medium** | [video_face_swapper.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/video_face_swapper.py#L72-L73) | Intermediate video is written using OpenCV `mp4v` (MPEG-4 Part 2), introducing heavy block compression before `ffmpeg` re-encodes with `libx264` (`crf 19`, lines 149–151). | Pipe raw BGR frames directly to an `ffmpeg` `libx264` subprocess (lossless/near-lossless `-crf 14` or `rawvideo`) to eliminate generational loss. |

---

### 3.4 Character Inconsistency

| Severity | File & Line | Root Cause | Recommended Solution |
| :--- | :--- | :--- | :--- |
| **Critical** | [character_consistency.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/character_consistency.py#L114-L136) & [storyboard_engine.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/storyboard_engine.py#L124-L129) | "Character consistency" consists solely of prepending `prompt_prefix` text and offsetting the integer seed (`base_seed + scene_index * 19`, line 135). Pollinations (`sana`/default) has **no reference image conditioning (no IP-Adapter, PuLID, or Flux Kontext)**, so facial structure, hair, and outfit mutate on every scene. | Generate a single canonical character reference sheet/portrait first, then condition every subsequent scene image/clip via IP-Adapter FaceID, PuLID, or Flux Kontext on Cloud GPU / ComfyUI. |
| **High** | [face_swap_engine.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/face_swap_engine.py#L64-L100) & [face_swap_engine.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/face_swap_engine.py#L140-L179) | Does not use facial landmark detection or neural identity swap (`InsightFace`/`InSwapper`). `get_face_roi` uses static YCrCb human skin thresholds (`[0,133,77]`–`[255,173,127]`, lines 72–73) in the upper 55% of the frame, falling back to a hardcoded rectangle `(0.25w, 0.12h, 0.50w, 0.35h)` (line 99), and pastes an unaligned rectangular crop via `cv2.seamlessClone`. Fails on tilted heads, expressions, stylized/3D characters, dark scenes, and hands near the face. | Fix `models/face_detection_yunet_2023mar.onnx` (replace LFS pointer) or use MediaPipe/InsightFace for 5-point affine alignment (`warpAffine`) + neural face swap (`inswapper_128.onnx` or Cloud ComfyUI ReActor/FLUX Klein). |

---

### 3.5 Voiceover and Subtitle Synchronization

| Severity | File & Line | Root Cause | Recommended Solution |
| :--- | :--- | :--- | :--- |
| **Critical** | [server.py](file:///d:/Antigravity_Projects/VideoGenerator/server.py#L727-L738) & [maitoken_client.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/maitoken_client.py#L55-L68) | `beats.json` is written with estimated hardcoded timestamps (`start: 0.2..5.0` or MaiToken's 40s 6-beat schema) **before** TTS runs, and is never scaled to the selected `target_duration` (5s/10s/15s). | Generate TTS audio first (or derive beat durations directly from measured audio clip durations), then build `beats.json` timestamps from real audio lengths. |
| **Critical** | [gen_voice_kokoro.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/gen_voice_kokoro.py#L39-L83) | Kokoro reads `start = float(line["start"])` from `beats.json` and adds audio via `final_audio[start_sample:end_sample] += samples` (line 72). If a generated line is longer than the gap to the next `start`, **lines overlap/collide**; if `explicit_dur` is unset, `duration_sec = 60.0` (line 42). Actual line durations are **never written back to `beats.json`**. | Sequence lines sequentially with explicit gaps (`cursor += len(samples)/rate + gap`), write updated `start`/`end` timestamps back into `beats.json`, and emit word timings (`timings.json`). |
| **Critical** | [server.py](file:///d:/Antigravity_Projects/VideoGenerator/server.py#L777-L781) & [update_kokoro_captions.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/update_kokoro_captions.py#L26-L68) | `update_kokoro_captions.py` writes timings to `remotion/src/shots/<shot>/vo.gen.ts` (line 26), which `video_compositor.py` **never reads**. `video_compositor.py:211-215` generates `temp_captions.ass` from `beats.json`, which still has stale pre-TTS timestamps when Kokoro is used! | Write actual Kokoro line/word timings back to `beats.json` (and `timings.json`) so `video_compositor.py` burns synced subtitles. |
| **High** | [video_compositor.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/video_compositor.py#L84-L100) & [video_compositor.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/video_compositor.py#L70) | Captions divide each beat uniformly (`chunk_dur = (end - start) / total_chunks`, line 93) ignoring `timings.json` word timestamps captured by `gen_voice_multilingual.py:152-154`! Also places subtitles at `MarginV=320` on `1920` height, while [shorts.tsx](file:///d:/Antigravity_Projects/VideoGenerator/remotion/src/lib/shorts.tsx#L10-L13) notes the bottom `500px` is covered by YouTube Shorts UI. | Use `timings.json` / `words` timings directly for ASS dialogue events (or `\kf` karaoke tags) and raise `MarginV` to `>= 520` inside safe zones. |
| **High** | [video_compositor.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/video_compositor.py#L131), [video_compositor.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/video_compositor.py#L208), [video_compositor.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/video_compositor.py#L245) | Passing `--duration` sets `out_dur = eff_target_dur` and passes `-t {out_dur:.3f}` to FFmpeg. If Kokoro/Edge-TTS narration is longer than `target_duration` (e.g., a 14s script over a 10s Cloud GPU clip), **the voiceover is abruptly truncated mid-word**. | Either constrain script word count to `~2.3 words/sec * target_duration` before TTS, or adjust `atempo` / extend output duration cleanly rather than hard-cutting speech. |
| **Medium** | [server.py](file:///d:/Antigravity_Projects/VideoGenerator/server.py#L750) | For Edge-TTS, `full_text = prompt if (category == "avatar" or is_edge) and prompt else ...` ignores `bdata["vo"]` (including MaiToken scripts and storyboard scene narrations) and speaks the raw `prompt` text literally. | Speak `bdata["vo"]` narrations for storyboard/scripted modes and only pass raw `prompt` directly in Avatar lip-sync mode. |

---

### 3.6 Hardcoded Templates

| Severity | File & Line | Root Cause | Recommended Solution |
| :--- | :--- | :--- | :--- |
| **High** | [upload_youtube.py](file:///d:/Antigravity_Projects/VideoGenerator/upload_youtube.py#L11-L22) & [server.py](file:///d:/Antigravity_Projects/VideoGenerator/server.py#L610-L617) | `server.py` invokes `upload_youtube.py --title <title>`, but `upload_youtube.py` parses **no CLI flags** and hardcodes `VIDEO = ROOT / "shorts/short-2-math/output/short-2-final.mp4"` and `TITLE = "The ×11 Math Trick That Feels Like Magic!"`. Clicking "Publish Directly to YouTube Shorts" uploads the wrong video with a math title! | Add `argparse` (`--video`, `--title`, `--description`, `--privacy`) to `upload_youtube.py` and pass the active `final_short_*.mp4` path from the UI/backend. |
| **High** | [server.py](file:///d:/Antigravity_Projects/VideoGenerator/server.py#L619-L653) | `handle_create_short` generates a hardcoded 42s `"sixty-three times eleven"` math trick template for every new short. | Make `/api/create-short` accept custom beats/topic or prompt-generated beats instead of math boilerplate. |
| **High** | [storyboard_engine.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/storyboard_engine.py#L42-L86) | Only 5 `beat_archetypes` exist (`hook`, `setup`, `build`, `reveal`, `loop`), so `web/index.html:863` offering `6 Scenes (~27s)` truncates to 5 scenes (`beat_archetypes[:6]`). | Support arbitrary `scene_count` (3–8+) dynamically instead of slicing a 5-element list. |
| **Medium** | [cinema_studio.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/cinema_studio.py#L30-L185), [cinema_studio.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/cinema_studio.py#L429), [cinema_studio.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/cinema_studio.py#L443) | UI & code claim `"33 Camera Moves"`, but `CAMERA_MOVES` defines only **19**. Also `generate_cinema_short` hardcodes `seed=42` and `duration=6.0`, ignoring the user's selected `target_duration` (`5s`/`10s`/`15s`) from `server.py:869-873`. | Pass `duration=target_duration` and a dynamic/random seed into `generate_cinema_short`, and either implement all 33 moves or align UI labels to 19. |
| **Medium** | [maitoken_client.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/maitoken_client.py#L72) | Hardcodes non-existent model `"gemini-3.8-flash"`, and its `load_env()` (lines 9–19) does not strip quotes or read `os.environ` (`server.py` writes `.env` unquoted, but system env vars are ignored). | Use a valid configured model ID, make timeout/model configurable via `.env`, and reuse a shared `load_env_dict()` helper. |

---

### 3.7 Google Colab and Kaggle Failures

| Severity | File & Line | Root Cause | Recommended Solution |
| :--- | :--- | :--- | :--- |
| **Critical** | [VideoAI_Unified_Studio.ipynb](file:///d:/Antigravity_Projects/VideoGenerator/colab/VideoAI_Unified_Studio.ipynb#L62-L138) | Step 3 ("Launch Unified Video AI Server (Hunyuan + FreeVideo + LongCat)") contains an **identical copy-paste of Step 4 (ComfyUI + `ComfyUI-freefield` on port `8188`)**. It does **not** run a FastAPI server exposing `/api/generate` or `/api/status/{job_id}`, so any Colab URL pasted into `Cloud GPU Tunnel URL` fails on generation. | Replace Step 3 with a real FastAPI `/api/generate` + `/api/status/{job_id}` server matching `gen_hunyuan.py` (or use Kaggle notebook), leaving ComfyUI strictly in Step 4 for `COMFY_BASE_URL`. |
| **Critical** | [gen_freevideo.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/gen_freevideo.py#L42-L74) & [gen_longcat.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/gen_longcat.py#L41-L73) | Both scripts send a synchronous `POST /api/generate` expecting `video_url` immediately (and `server.py:889-901` invokes them without `--duration` or `--aspect`). Against `kaggle/Kaggle_VideoAI_Studio.ipynb:331-337` (which returns `{"ok": true, "job_id": ..., "status": "queued"}` without `video_url`), they immediately return `False` without polling `/api/status/{job_id}`. | Share a single async tunnel client helper with `/api/status/{job_id}` polling across `gen_hunyuan.py`, `gen_freevideo.py`, `gen_longcat.py`, and `gen_talking_avatar.py`. |
| **Critical** | [gen_talking_avatar.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/gen_talking_avatar.py#L54-L92) | Calls `POST {endpoint}/api/animate-portrait`, which **does not exist** in either `colab/VideoAI_Unified_Studio.ipynb` or `kaggle/Kaggle_VideoAI_Studio.ipynb`. Every avatar request silently falls back to 2D `zoompan`. | Implement `/api/animate-portrait` in the Cloud GPU notebook (e.g., LivePortrait / SadTalker) or disable remote avatar calls until deployed. |
| **High** | [Kaggle_VideoAI_Studio.ipynb](file:///d:/Antigravity_Projects/VideoGenerator/kaggle/Kaggle_VideoAI_Studio.ipynb#L159), [Kaggle_VideoAI_Studio.ipynb](file:///d:/Antigravity_Projects/VideoGenerator/kaggle/Kaggle_VideoAI_Studio.ipynb#L243-L296) | Multiple T4 GPU stability/performance hazards: (1) `T5EncoderModel` loads in `bfloat16` while T4 is `sm_75` (`float16` native); (2) lines 243–245 move `transformer`, `vae`, AND `upsampler` onto CUDA simultaneously while generating up to **241 frames** (`10s @ 24fps`, line 200) and upscaling to `640×1152`, risking T4 `14.56 GB` OOM; (3) line 287 sets `denoise_strength=0.999` on the 2× upscaled refinement pass instead of light img2img refinement (`~0.35-0.5`), forcing heavy full-noise pass on high-res latents; (4) `localhost.run` SSH fallback (line 118) can hang or fail without interactive TTY/key setup if Cloudflare rate-limits. | Load T5 in `float16` on `cc_major < 8` (or use quantized T5 / `enable_model_cpu_offload()`), move `upsampler` & `vae` to CUDA only during their respective stages (`transformer -> cpu` before VAE decode), lower refine `denoise_strength` (or keep clip frames `<= 121–161` and interpolate to 24fps), and report explicit health diagnostics. |
| **High** | [gen_hunyuan.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/gen_hunyuan.py#L66-L72), [gen_hunyuan.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/gen_hunyuan.py#L125-L210) | `generate_via_colab_tunnel` hardcodes `"model": "wan2.1"` and `"steps": 30` even when calling LTX-Video on Kaggle; `generate_via_replicate` ignores `aspect_ratio`; `generate_via_replicate` (line 158) and `generate_via_fal` (line 205) use **unbounded `while True` loops** without timeout; CLI `main()` ignores `--duration`. | Add `--duration`, bounded polling timeouts, and model-accurate payloads; also pass `aspect_ratio` cleanly to Replicate/Fal where supported. |
| **Medium** | [server.py](file:///d:/Antigravity_Projects/VideoGenerator/server.py#L205-L215) | `handle_test_cloud` only runs `GET /` on the tunnel URL. Even a broken ComfyUI HTML page or unrelated server returns HTTP 200 `"Successfully connected to Cloud GPU!"`. | Verify JSON schema (`engine` / `/api/status/ping` or `ok: true`) in `handle_test_cloud` and surface whether the endpoint is VideoAI FastAPI vs. ComfyUI. |

---

### 3.8 Silent Fallbacks

| Severity | File & Line | Root Cause | Recommended Solution |
| :--- | :--- | :--- | :--- |
| **High** | [server.py](file:///d:/Antigravity_Projects/VideoGenerator/server.py#L760), [server.py](file:///d:/Antigravity_Projects/VideoGenerator/server.py#L778-L781), [server.py](file:///d:/Antigravity_Projects/VideoGenerator/server.py#L820), [server.py](file:///d:/Antigravity_Projects/VideoGenerator/server.py#L880-L902) | `subprocess.run(..., capture_output=True)` discards `returncode` and `stderr` for TTS (`gen_voice_multilingual.py`, `gen_voice_kokoro.py`), `gen_talking_avatar.py`, and never copies `stderr` into `cloud_err` when `gen_hunyuan.py`, `gen_freevideo.py`, or `gen_longcat.py` exit non-zero! `comfy_client` errors set `cloud_err`, but `hunyuan`/`freevideo`/`longcat` failures show blank `"Cloud GPU failed"`. | Always check `returncode`, capture and surface `stderr`/`stdout` tails in `cloud_err` / API `error` / `note` fields, and log failures clearly. |
| **High** | [server.py](file:///d:/Antigravity_Projects/VideoGenerator/server.py#L960-L976) & [video_compositor.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/video_compositor.py#L47-L48), [video_compositor.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/video_compositor.py#L160-L180) | `video_compositor.py` swallows `ffprobe` errors (returning `30.0`), skips failed SFX/music mixes returning dry/silent stems without failing, and `server.py:961-968` falls back to serving uncomposited `raw_video` while explicitly resetting `balance_note = ""` at line 976 — hiding audio/compositing failure from the user. | Propagate compositor errors or attach visible warnings into `note` whenever audio mixing, music ducking, SFX, or compositing falls back. |
| **High** | [gen_scene_images.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/gen_scene_images.py#L74-L96), [audio_ducker.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/audio_ducker.py#L102-L106), [auto_sound_designer.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/auto_sound_designer.py#L270-L280) | Silent black canvas on image failure, dry voice on missing music bed/FFmpeg error, and silent WAV on SFX bus error — all return success without flagging degraded output. | Raise or return structured status `{ok, degraded, warning}` so callers know whether an artifact is a fallback. |
| **Medium** | [web/index.html](file:///d:/Antigravity_Projects/VideoGenerator/web/index.html#L1688-L1694) | `planStoryboard()` prints `'Offline fallback'` in `#storyboardStatus` on error without resetting stale `currentStoryboardScenes` or alerting the user. | Clear stale scene cards and surface the real HTTP/JSON error message. |

---

### 3.9 Repeated Video Clips

| Severity | File & Line | Root Cause | Recommended Solution |
| :--- | :--- | :--- | :--- |
| **High** | [video_compositor.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/video_compositor.py#L221-L224) | When `video_dur < out_dur - 0.15`, FFmpeg adds `-stream_loop -1`, infinitely looping short 2s–6s clips (`colab_raw.mp4` 2s -> 15.3s in `final_short.mp4`; `cinema_raw.mp4` 6s -> 10s/15s). | Generate clips matching `target_duration` (or generate sequential multi-shot clips via I2V frame-chaining from last frame) instead of looping a 2s clip. |
| **High** | [server.py](file:///d:/Antigravity_Projects/VideoGenerator/server.py#L813), [server.py](file:///d:/Antigravity_Projects/VideoGenerator/server.py#L881-L905), [cinema_studio.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/cinema_studio.py#L427-L439), [storyboard_engine.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/storyboard_engine.py#L117-L118) | Static output filenames (`avatar_raw.mp4`, `hunyuan_raw.mp4`, `freevideo_raw.mp4`, `longcat_raw.mp4`, `{category}_raw.mp4`, `cinema_raw.mp4`, `storyboard_raw.mp4`, `scene_01..mp4`) overwrite previous jobs in shared project folders (`shorts/short-prompt/`, `short-cinema/`, `short-storyboard/`), and if a subprocess fails after partial write or skips regeneration, stale clips from an earlier prompt can be reused. | Use unique per-job directories (`shorts/jobs/<job_id>/`) or timestamped filenames across every stage (`raw_video`, `voice`, `beats.json`, `temp_captions.ass`, `final_short`). |

---

### 3.10 Local GPU and VRAM Compatibility

| Severity | Issue & Evidence | Root Cause | Recommended Solution |
| :--- | :--- | :--- | :--- |
| **Critical** | Local GPU is `NVIDIA GeForce RTX 2050` with **`4096 MiB` (4 GB) VRAM** (`nvidia-smi`), Driver `555.97`, CUDA `12.5`. | Heavy generative video models referenced in UI/backend (`HunyuanVideo 13B`, `LongCat 13.6B`, `Wan 2.1/2.5`, `LTX-Video`, ComfyUI `freefield` workflows) require **12–45 GB VRAM** and cannot execute locally on 4 GB VRAM. Additionally, `.venv-kokoro` has no CUDA PyTorch installed. | Enforce 4 GB VRAM boundary: keep TTS (`Kokoro` CPU/ONNX, `Edge-TTS`), FFmpeg compositing, and lightweight OpenCV/MediaPipe locally; route all diffusion video/image/neural face-swap workloads to Cloud GPU (Kaggle `T4 x2` / `P100` / Colab / Comfy Cloud) or hosted APIs. |
| **Medium** | `freefield/.env` points `COMFY_BASE_URL` to a temporary tunnel (`set=True`) for Freefield's 120+ apps (`freefield/server/runner.ts:204`). | Whenever a Colab/Kaggle ComfyUI session expires, the Freefield Suite on port `3005` fails all runs unless `freefield/.env` is manually updated. | Add an endpoint updater in `server.py` / Settings UI that syncs `COMFY_BASE_URL` in `freefield/.env` (when configuring ComfyUI tunnel) and surfaces Freefield backend `/api/gpu` readiness in the Studio header. |

---

### 3.11 Missing Dependencies

| Severity | Location / Package | Root Cause | Recommended Solution |
| :--- | :--- | :--- | :--- |
| **Critical** | `.venv-kokoro` missing **`cv2`** (`opencv-python`), **`PIL`** (`pillow`) (`face_swap_engine.py:23`, `video_face_swapper.py:20`, `cutout.py:33`) | `run.bat:7-11,36` launches `server.py` inside `.venv-kokoro\Scripts\python.exe`, which was only provisioned with audio packages (`kokoro-onnx`, `edge-tts`, `soundfile`). Calling `/api/faceswap/swap-image` or `/api/faceswap/swap-video` (`server.py:328,366`) imports `cv2` **in-process** and crashes with `ModuleNotFoundError: No module named 'cv2'`. `tools/cutout.py` fails on `from PIL import Image`. | Create a complete `requirements.txt` and install `opencv-python`, `pillow` (and optionally `rembg` / `onnxruntime` for matting) into `.venv-kokoro` (or unify into a single project `.venv`). |
| **Critical** | [models/face_detection_yunet_2023mar.onnx](file:///d:/Antigravity_Projects/VideoGenerator/models/face_detection_yunet_2023mar.onnx) (`131` bytes) | File is an **un-hydrated Git LFS pointer** (`oid sha256:8f2383e4...`, `size 232589`), not a valid ONNX model binary. Attempting to load it with OpenCV `FaceDetectorYN` fails. | Download the actual binary via `git lfs pull` or direct OpenCV Zoo download (and add `face_detection_yunet_2023mar.onnx` verification check at startup). |
| **Medium** | Optional/unused tool packages (`torch`, `diffusers`, `transformers`, `rembg`, `google-genai`) & empty `.env` keys (`ELEVENLABS_API_KEY`, `GEMINI_API_KEY`, `FAL_KEY`) | Scripts such as `tools/gen_image.py` (`GEMINI_API_KEY`), `tools/gen_clip.py` (`FAL_KEY`), and `tools/gen_voice_elevenlabs_backup.py` (`ELEVENLABS_API_KEY`) cannot run until those dependencies and keys are supplied, while Kaggle cell `!pip install -U` in [Kaggle_VideoAI_Studio.ipynb](file:///d:/Antigravity_Projects/VideoGenerator/kaggle/Kaggle_VideoAI_Studio.ipynb#L55) also triggers `moviepy 1.0.3` / `decorator` dependency resolver conflict warnings on Kaggle. | Document optional vs. required dependencies clearly in `requirements.txt` and suppress/pin clean dependencies in Kaggle Step 2 (`--no-deps` or compatible pins where needed). |

---

### 3.12 Broken or Incomplete Features

| Severity | File & Line | Root Cause | Recommended Solution |
| :--- | :--- | :--- | :--- |
| **Critical** | [web/index.html](file:///d:/Antigravity_Projects/VideoGenerator/web/index.html#L1586-L1595) vs [server.py](file:///d:/Antigravity_Projects/VideoGenerator/server.py#L73-L78), [server.py](file:///d:/Antigravity_Projects/VideoGenerator/server.py#L415-L437) | `handleFaceSelected()` in `web/index.html` posts **`FormData` (`multipart/form-data`)** to `/api/upload-video`, whereas `server.py:parse_body()` parses the raw body with `json.loads()` expecting `{filename, data: "data:image/...;base64,..."}`. Uploading a selfie in Face Swap crashes with HTTP 500 JSONDecodeError (`currentUploadedFacePath` stays `null`), and the UI silently swaps the fallback `b2-dance.png` instead of the user's photo! (Compare with `handleAvatarSelected` at `1828-1846` which uses `FileReader.readAsDataURL`.) | Switch `handleFaceSelected()` to `FileReader.readAsDataURL` + JSON (matching `handleAvatarSelected`), OR add `multipart/form-data` support in `server.py` (which also improves large video uploads). |
| **Critical** | [face_swap_engine.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/face_swap_engine.py#L37) & [server.py](file:///d:/Antigravity_Projects/VideoGenerator/server.py#L377-L380) | Default Face Swap video preset `dancing_girl` references `shorts/short-14-dance/output/short-14-dance-final.mp4`, which **does not exist on disk** (`shorts/short-14-dance/output/` only contains `final_short.mp4`, `colab_raw.mp4`, `cinema_raw.mp4`). Running "Swap Face & Recast Video" with default preset fails with `"Target video not found"`. | Point `dancing_girl` `video_path` to an existing valid MP4 (e.g. `final_short.mp4`) and add custom target image/video upload UI controls in `#faceswapSection` (`web/index.html:1032-1044`). |
| **Critical** | [comfy_client.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/comfy_client.py#L121-L135) & [server.py](file:///d:/Antigravity_Projects/VideoGenerator/server.py#L904-L913) | When selecting `Wan 2.5 / 2.7` or `Kling 3.0 / 4.0`, if `api.comfy.org/v2` queues the task asynchronously (no immediate `url` field), `comfy_client.generate_video` returns `{"ok": True, "message": "Task queued on Comfy Router"}` **without polling or downloading the MP4**. `out_comfy.exists()` is `False`, `cloud_err` stays empty (`line 911`), and `server.py:935` reports generic `"Cloud GPU failed"`. | Implement polling on the Comfy Router status/job endpoint inside `comfy_client.generate_video`, and populate `cloud_err` whenever `not out_comfy.exists()`. |
| **High** | [run.bat](file:///d:/Antigravity_Projects/VideoGenerator/run.bat#L74) | Menu option `[3] Test Local Kokoro TTS Voice Engine` runs `"%PY_CMD%" tools/test_kokoro.py`, which **does not exist** (`test_kokoro.py` is in the project root, not `tools/`). | Fix `run.bat:74` to invoke `"%PY_CMD%" test_kokoro.py`. |
| **High** | [server.py](file:///d:/Antigravity_Projects/VideoGenerator/server.py#L196-L203) & [web/index.html](file:///d:/Antigravity_Projects/VideoGenerator/web/index.html#L2084-L2104) | `handle_save_config` ignores empty strings (`if key in body and body[key] != ""`) and `save_env_dict` ignores `None`, making it impossible to clear an expired `COLAB_VIDEO_ENDPOINT` or API key from the UI once saved. | Support explicit clearing of keys when requested (e.g., `"COLAB_VIDEO_ENDPOINT": ""` removes/empties the entry in `.env`). |
| **High** | [freefield_bridge.py](file:///d:/Antigravity_Projects/VideoGenerator/tools/freefield_bridge.py#L48-L55) & [server.py](file:///d:/Antigravity_Projects/VideoGenerator/server.py#L275-L281) | Spawns `node server/server.ts` with `stdout=subprocess.PIPE, stderr=subprocess.PIPE` that are **never read/drained**, risking child-process deadlock once OS pipe buffers fill; child process is also never cleaned up when `server.py` exits. | Redirect child logs to a log file (`out/freefield.log`) or `DEVNULL`, and register an `atexit` termination handler. |
| **Medium** | [web/index.html](file:///d:/Antigravity_Projects/VideoGenerator/web/index.html#L1535-L1542), [web/index.html](file:///d:/Antigravity_Projects/VideoGenerator/web/index.html#L1083-L1093), [web/index.html](file:///d:/Antigravity_Projects/VideoGenerator/web/index.html#L1920-L1924) | Multiple UI state inconsistencies: (1) switching to `Drag & Drop Existing Video` (`upload` mode) forces `optCategory = 'cloud_gpu'` (`line 1541`), and changing `#optCategory` manually does not toggle `#cinemaSection`, `#storyboardSection`, or `#avatarDropzone`; (2) `setStep(1..4)` uses fake `setTimeout` timers (`1.2s`, `2.8s`, `4.8s`) instead of real server progress; (3) `remotion/src/shots/short-cinema` and `short-storyboard` are empty unused stubs, and Remotion (`handle_render` / `handle_sync_captions`) has no UI controls in `web/index.html`. | Sync `#optCategory` `onchange` with `switchMode()`, add real backend job-progress polling (`/api/jobs/<id>`), and remove or wire up unused Remotion stubs. |

---

## 4. Prioritized Remediation Roadmap

### Priority 0 — Immediate Unblocks (Broken Paths, Missing Deps, Crashes)
1. **Install missing `.venv-kokoro` packages & fix YuNet weights:** Install `opencv-python` and `pillow` into `.venv-kokoro` (or unify environment) and download the real `models/face_detection_yunet_2023mar.onnx` binary (`232,589` bytes).
2. **Fix Face Swap upload & target path:** Change `handleFaceSelected` (`web/index.html:1586`) to base64 JSON matching `handleAvatarSelected` (or add multipart handling in `server.py`), and update `PRESET_TARGETS["dancing_girl"]["video_path"]` (`face_swap_engine.py:37`) to an existing video + allow custom target video/image upload.
3. **Fix `run.bat:74`** (`tools/test_kokoro.py` -> `test_kokoro.py`) and **`upload_youtube.py`** (accept `--video` and `--title` CLI args).
4. **Fix `.env` key clearing** (`server.py:198-202`, `web/index.html:2092`) and **`handle_test_cloud`** validation (`server.py:205-215`).

### Priority 1 — Fix Cloud GPU (Kaggle & Colab) & Sync Engine
1. **Fix `colab/VideoAI_Unified_Studio.ipynb` Step 3:** Replace the duplicate ComfyUI cell with the actual FastAPI `/api/generate` + `/api/status/{job_id}` inference server (or standardize cleanly on Kaggle).
2. **Unify Cloud Polling across `gen_hunyuan.py`, `gen_freevideo.py`, `gen_longcat.py`:** Add `/api/status/{job_id}` polling, `--duration`, `--aspect`, and full `stderr` capture in `server.py`.
3. **Stabilize `kaggle/Kaggle_VideoAI_Studio.ipynb` for T4 14.56 GB VRAM:** Avoid holding `transformer`, `vae`, and `upsampler` on CUDA simultaneously; fix `T5EncoderModel` dtype for `sm_75` (`float16`); lower refine `denoise_strength` on upscaled latents; preserve full upscaled `9:16` resolution instead of downscaling to `540×960`.
4. **Implement async polling in `tools/comfy_client.py`** so queued `Wan 2.5` / `Kling 3.0` jobs actually wait and download the MP4.

### Priority 2 — Fix Quality, Relevance, Storyboard & Audio/Subtitle Sync
1. **Eliminate silent fallbacks:** Remove `dancing-girl/b1-dance.png` and blank `#0d1117` silent fallbacks; surface explicit errors/warnings in `server.py` and UI.
2. **Per-job isolated workdirs & multi-shot continuity:** Stop overwriting static `cinema_raw.mp4`, `avatar_raw.mp4`, `storyboard_raw.mp4` and stop `-stream_loop -1` looping of 2s clips over 15s timelines.
3. **True Audio-First Subtitle & Beat Sync:** Generate TTS first, compute real segment/word timestamps (`timings.json` + Kokoro line durations) back into `beats.json`, move ASS subtitles above YouTube Shorts' bottom 500px UI zone (`MarginV >= 520`), and prevent `video_compositor.py` from cutting off speech with `-t`.
4. **True I2V & Character Consistency:** Route Cinema Studio and Storyboard scenes through Cloud GPU / ComfyUI I2V (`xfade` in `animate_scenes.py`) and IP-Adapter/PuLID character conditioning rather than 512×910 Pollinations stills + 2D `zoompan`.

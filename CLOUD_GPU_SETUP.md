# Cloud GPU Setup Guide — Kaggle & Google Colab (Free Tier)

VideoAI Studio separates heavy video diffusion onto free cloud GPUs (**Kaggle** and **Google Colab**) because the local **NVIDIA GeForce RTX 2050 (4 GB VRAM)** cannot fit modern text-to-video diffusion models cleanly.

- **Default behavior:** `Auto (Free Cloud First)` checks your configured **Kaggle** and **Colab** endpoints and never spends paid API credits automatically.
- **Supported free models:**
  - **Kaggle:** `Lightricks/LTX-Video-0.9.7-distilled` + 2x latent upscaler (`ltx-video-0.9.7-distilled`)
  - **Google Colab:** `Wan-AI/Wan2.1-T2V-1.3B-Diffusers` (`wan2.1-t2v-1.3b`)

---

## Option A — Kaggle Free GPU Setup (Recommended: 30 hrs/week, P100 / T4 x2)

### 1. Open and Import the Notebook
1. Go to [https://www.kaggle.com/code](https://www.kaggle.com/code) and sign in (phone-verified account required for GPU & Internet access).
2. Click **Create** -> **New Notebook**.
3. Click **File** -> **Import Notebook** and upload `kaggle/Kaggle_VideoAI_Studio.ipynb` from your local project folder.

### 2. Enable GPU & Internet Access
1. Open **Notebook options** (right sidebar -> settings gear / arrow icon).
2. Under **Accelerator**, select **GPU T4 x2** (or **GPU P100**).
3. Turn **Internet** -> **On**.
4. *(Recommended for Authentication)* Open **Add-ons** -> **Secrets** -> **Add Secret**:
   - **Label:** `VIDEOAI_API_TOKEN`
   - **Value:** Any private passphrase you choose (e.g., a long random password you will paste into VideoAI Studio).

### 3. Run Notebook Steps 1–8 in Order
Run each cell one by one from **Step 1** through **Step 7** (wait for each cell to finish before starting the next):
1. **Step 1: Environment Verification** — Confirms Python & disk availability.
2. **Step 2: Dependency Installation** — Installs `diffusers`, `transformers`, `accelerate`, `fastapi`, `uvicorn`, `pycloudflared`, and `imageio-ffmpeg`.
3. **Step 3: GPU Detection & Capability Inspection** — Detects VRAM (`Total VRAM >= 14 GB`) and picks `torch.float16` (T4/P100) or `torch.bfloat16` (Ampere+) and native 2x output resolutions (`640x1152` portrait / `1152x640` landscape on 16 GB GPUs).
4. **Step 4: Authentication & Connection Configuration** — Loads `VIDEOAI_API_TOKEN` from Kaggle Secrets, or prompts you to type a secret passphrase for this session. Type a passphrase you remember so you can paste it into VideoAI Studio.
5. **Step 5: Model Loading (Staged CPU Offload)** — Downloads and stages `LTX-Video-0.9.7-distilled` and `ltxv-spatial-upscaler-0.9.7` on CPU RAM (keeps VRAM free until inference).
6. **Step 6: Inference Server Startup & Public Tunnel** — Starts the FastAPI v2 server (`port 8000`) and prints:
   ```text
   KAGGLE LTX-VIDEO 0.9.7 INFERENCE URL:
   https://xxxx-yyyy.trycloudflare.com
   ```
   **Copy that exact `https://...trycloudflare.com` URL.** Keep Step 6 running (if you ran it cleanly in its background thread, wait for the URL printout; do not restart Step 6 while idle unless the tunnel closes).
7. **Step 7: Health Verification** — Confirms local `/api/health` and `/api/models` return `ok: True` and your auth check passes.
8. **Step 8: Test Generation *(Optional)*** — Runs one quick smoke clip directly inside Kaggle to confirm inference works end-to-end.
9. **Step 9: Server Shutdown** — Run when finished to cleanly free GPU memory before stopping your Kaggle session.

---

## Option B — Google Colab Free GPU Setup (T4 / L4)

### 1. Open the Notebook & Select GPU Runtime
1. Open [Google Colab](https://colab.research.google.com/) and upload `colab/VideoAI_Unified_Studio.ipynb` (or click **⚡ Open Google Colab** inside VideoAI Studio Settings).
2. Go to **Runtime** -> **Change runtime type** -> select **T4 GPU** (or **L4 GPU** on Colab Pro) -> click **Save**.
3. *(Recommended for Authentication)* Click the **Key icon (Secrets)** in the left sidebar -> add `VIDEOAI_API_TOKEN` with your chosen private passphrase and toggle **Notebook access** ON.

### 2. Run Steps 1–7 in Order
1. **Step 1: Environment Verification** — Checks free space (`df -h`) and environment.
2. **Step 2: Dependency Installation** — Installs `diffusers`, `transformers`, `accelerate`, `ftfy`, `fastapi`, `uvicorn`, `pycloudflared`, `imageio-ffmpeg` without downgrading Colab's preinstalled CUDA PyTorch.
3. **Step 3: GPU Detection & Capability Inspection** — Detects T4 (`480x832` / `832x480`, `5.0s` max clip) or L4 (`480x832`, `720x1280`, `8.0s` max clip) for `Wan2.1-T2V-1.3B-Diffusers`.
4. **Step 4: Authentication & Connection Configuration** — Reads `VIDEOAI_API_TOKEN` from Colab Secrets or prompts you to type one interactively.
5. **Step 5: Model Loading (Wan 2.1 1.3B + CPU Offload)** — Loads `AutoencoderKLWan`, `WanPipeline`, `UniPCMultistepScheduler`, enables `enable_model_cpu_offload()`, `vae.enable_tiling()`, and `vae.enable_slicing()`.
6. **Step 6: Inference Server Startup & Public Tunnel** — Prints:
   ```text
   GOOGLE COLAB VIDEOAI INFERENCE URL:
   https://xxxx-yyyy.trycloudflare.com
   ```
   Copy this URL.
7. **Step 7: Health Verification** — Confirms `/api/health` and `/api/models` respond properly.
8. **Step 8: Test Generation *(Optional)*** — Quick smoke test on Colab.
9. **Step 9: Server Shutdown** — Unloads weights and clears CUDA cache when done.
10. **Step 10 *(Optional)*:** Standalone ComfyUI + Freefield backend if you want direct ComfyUI workflows separately on port `8188`.

---

## Connecting Your Local VideoAI Studio Application

1. Start your local app (`run.bat`) and open `http://localhost:5000`.
2. Click **⚙️ AI Cores & Cloud Endpoints** in the top-right header.
3. Paste your notebook details into the matching provider card:
   - **Kaggle GPU Endpoint URL** -> paste Kaggle's `https://...trycloudflare.com` URL.
   - **Kaggle Auth Token** -> paste your `VIDEOAI_API_TOKEN` passphrase.
   - *(And/or)* **Google Colab GPU Endpoint URL** + **Colab Auth Token**.
4. Click **⚡ Test Kaggle** or **⚡ Test Colab**.
   - **Valid connection** shows green `✅` with exact **GPU Name**, **Free/Total VRAM**, **Loaded Model**, and **Supported Resolutions**.
   - **HTML webpage / dead tunnel** shows red `❌ [html_response]` or `❌ [connection_error]` — it will never show fake green status!
5. Click **Save & Connect**.

---

## Testing Your First Short Video

1. Select **AI Video Generation Core**: `🚀 Kaggle / Cloud GPU (Realistic 3D Motion)`.
2. Leave **Compute Mode** on `⚡ Auto (Free Cloud First)` (or explicitly choose `Kaggle` or `Colab`).
3. Leave **Target Video Model** on `Auto (Use Connected Server Model)` (or pick the exact model loaded on your server).
4. Choose **Target Duration**:
   - Start with `5 Seconds (Single Clip)` for your first verification test (~1–3 minutes on T4).
   - Select `10 Seconds`, `30 Seconds`, or `60 Seconds` once verified — VideoAI Studio automatically plans multiple validated segments (`seg_01.mp4`, `seg_02.mp4`, ...) within the GPU's `max_clip_seconds` limit and stitches them with FFmpeg `xfade` transitions.
5. Enter a realistic prompt and click **Generate Video Short**.
6. Watch the live progress card showing active provider (`KAGGLE` / `COLAB`), step percentage, and optional **✕ Cancel** button.

---

## Troubleshooting Common Errors

| Error / Symptom | Root Cause | Fix |
|---|---|---|
| `[html_response] Received an HTML webpage instead of a VideoAI inference JSON API` | Tunnel URL expired, Kaggle/Colab session stopped, or wrong URL (e.g., Kaggle webpage URL instead of `trycloudflare.com`). | Re-run **Step 6** in the notebook to get a fresh `trycloudflare.com` URL and click **Test** again. |
| `[auth_error] HTTP 401 Unauthorized token` | Token in VideoAI Studio does not match `VIDEOAI_API_TOKEN` set in notebook **Step 4**. | Re-check the passphrase in notebook Step 4 (or Secrets) and re-save **Auth Token** in Settings. |
| `Local GPU (NVIDIA GeForce RTX 2050, 4GB VRAM) cannot run heavy generative video diffusion models` | `Compute Mode` was set to `Local GPU (RTX 2050 4GB)` for a heavy diffusion core. | Switch **Compute Mode** to `Auto (Free Cloud First)`, `Kaggle`, or `Colab`. |
| `Requested model '...' is not supported by connected GPU server` | Selected e.g. `Wan2.1-T2V-1.3B` while only connected to Kaggle's `LTX-Video-0.9.7-distilled` server (or selected a paid Kling/Wan 2.5 core without Paid Compute Mode). | Set **Target Video Model** to `Auto`, connect Colab for Wan 2.1, or choose Paid Compute Mode manually if you have configured API keys. |
| `Cloud GPU out of memory` / `oom_recovered` | Long or oversized segment exhausted 15 GB T4 VRAM. | Retry with `5 Seconds` / lower duration, restart Step 9 -> Step 5/6 in notebook, or verify Step 3 set `480x832` / `640x1152` correctly. |
| `Cloudflared failed to start` in Kaggle Step 6 | An older `cloudflared` process stayed alive from a previous run. | Notebook Step 6 runs `pkill -f cloudflared`; wait 3 seconds and re-run Step 6 once, or restart the Kaggle session (`Run -> Restart & Clear Cell Outputs`). |
| `No compatible free Cloud GPU provider available` | Neither Kaggle nor Colab URL is configured or reachable, and `Auto` refuses to spend paid API credits automatically. | Configure/start Kaggle or Colab first, or explicitly switch Compute Mode to **Optional Paid API** if intended. |

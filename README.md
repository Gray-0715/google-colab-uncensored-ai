# Google Colab Uncensored AI (Muse Glimmer 1.5)

Run **Muse Glimmer 1.5 30B** (uncensored, tool-calling capable LLM) on **Google Colab GPUs** and connect it seamlessly to your Windows PC as a local OpenAI-compatible API (`http://127.0.0.1:8080/v1`) for **OpenCode**, **T3 Code**, **DeepSeek Harness**, or any OpenAI-compatible client.

No local GPU required. Includes a one-click Windows desktop launcher with automatic Colab discovery, Cloudflare WebSocket streaming tunnel, live compute-unit quota tracking, and safe one-click GPU shutdown.

---

## Features

- **Auto-sizing GPU Runtime (`colab/Muse_Glimmer_Colab.ipynb`)**: Automatically detects your Colab GPU VRAM and picks the best quantization and context length with full CUDA offload:

| Detected VRAM | Quantization | Default Context |
| --- | --- | ---: |
| `>= 60 GB` (H100 / A100 80 GB) | `Q8_0` | `65,536` (up to `131,072`) |
| `36 – 59 GB` (A100 40 GB) | `Q4_K_M` | `65,536` (`32,768` fallback) |
| `22 – 35 GB` (L4) | `Q4_K_M` | `32,768` |
| `12 – 21 GB` (T4) | `Q2_K` + `Q8_0` KV cache | `16,384` |

- **One-Click Windows Launcher (`Muse Colab`)**:
  - Click **ON** to open your Colab notebook in Firefox and start the local bridge.
  - Auto-discovers the active Colab tunnel via the official `google-colab-cli` (no manual URL copy-pasting needed).
  - Bridges streaming responses over WebSocket (working around Cloudflare Quick Tunnel SSE limits).
  - Automatically syncs OpenCode's context limit to the active GPU and strips unsupported image blocks on text-only runtimes.
  - Click **OFF** to cleanly unassign all active Colab runtimes so you don't burn compute units.

---

## Prerequisites (Windows)

- **Python 3.12** (with `py` launcher and Tk support)
- **Git**
- **Mozilla Firefox** (signed in to your Google account with Colab compute units)
- **OpenCode** (on `PATH`) and **T3 Code** (or any OpenAI-compatible client)
- *(Optional)* **DeepSeek Harness** desktop app for the backup chat button

---

## Quick Start

### 1. Clone or Download

Clone this repository (or download and extract the ZIP) to a permanent writable folder on Windows, e.g. `C:\AI-Colab\`:

```powershell
git clone https://github.com/Gray-0715/google-colab-uncensored-ai.git
cd google-colab-uncensored-ai
```

### 2. Install the Windows Launcher

Run the installer script from PowerShell:

```powershell
.\Install-Launcher.ps1
```

This creates a local `venv`, installs dependencies from `requirements.txt`, and adds a **Muse Colab** shortcut to your Windows Start Menu.

### 3. Authorize Google Colab CLI

Make sure you are signed into your Google account in Firefox, then authorize the Colab CLI once from PowerShell:

```powershell
.\venv\Scripts\colab.exe usage
```

Complete the Google sign-in prompt with the same account. Once finished, it prints your compute unit balance and active session count.

### 4. Upload the Notebook to Your Google Drive

1. Open [Google Colab](https://colab.research.google.com/) in Firefox.
2. Upload `colab/Muse_Glimmer_Colab.ipynb` and save a copy in your Google Drive.
3. Open **Muse Colab** from the Start Menu -> **Settings**, paste your saved notebook's `https://colab.research.google.com/drive/...` URL, and click **Save**.

### 5. Connect OpenCode / T3 Code

Run `opencode debug paths` to find your OpenCode config directory, and merge the `colab-muse` provider from `opencode.example.json` into your `opencode.json` (the `sk-colab-local` key is a loopback-only placeholder):

```json
{
  "provider": {
    "colab-muse": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "Colab Muse",
      "options": {
        "baseURL": "http://127.0.0.1:8080/v1",
        "apiKey": "sk-colab-local"
      },
      "models": {
        "muse-glimmer-1.5": {
          "name": "Muse Glimmer 1.5 30B (Colab)",
          "tool_call": true,
          "limit": {
            "context": 65536,
            "output": 8192
          }
        }
      }
    }
  }
}
```

Verify with `opencode models` that `colab-muse/muse-glimmer-1.5` appears. In **T3 Code**, enable **OpenCode** under **Settings -> Providers** and refresh.

---

## Daily Usage

1. Open **Muse Colab** from Start and click **ON**.
2. In Firefox, pick your NVIDIA GPU runtime, click **Connect**, and click **Run all**.
3. Wait for the model weights to download and warm up (first load takes a few minutes). When the launcher shows **Online**, click **Open T3 Code** and choose **OpenCode -> Muse Glimmer 1.5 30B (Colab)**.
4. When finished, click **OFF** in the launcher and wait for **Offline** (`0 active runtimes`) to release your Colab GPU.

> **Note:** Clicking **OFF** releases all active Colab runtimes on the authenticated Google account so no background GPU keeps billing. Finish any other Colab work before clicking **OFF**.

---

## Troubleshooting

- **Stuck on "Waiting for Colab"**: Confirm Firefox and `.\venv\Scripts\colab.exe` are signed into the same Google account and that all cells in the notebook are running. If automatic discovery is delayed, you can reveal the one-session pairing link in the notebook and paste it into the launcher.
- **Loading Model fails**: Check the last cell output in Colab for download, checksum, or CUDA errors. Click **OFF** to close the runtime before retrying.
- **Model missing in T3 Code**: Make sure the launcher shows **Online** (bridge listening on `http://127.0.0.1:8080/v1`), then refresh providers in T3 Code.

---

## Architecture

See [ARCHITECTURE.md](ARCHITECTURE.md) for a technical breakdown of the notebook runtime, WebSocket relay, tool-schema sanitizer, and shutdown lifecycle.

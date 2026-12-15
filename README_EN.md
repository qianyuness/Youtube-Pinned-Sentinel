# YouTube Pinned & Video Sentinel 🎯

[简体中文文档](./README.md) | **English**

A lightweight, self-hosted **YouTube new video + pinned comment monitor with instant AI video summaries** and multi-channel push notifications.

YouTube's native notifications never alert you when a creator **pins a comment, edits a pinned comment, or posts follow-up updates under their pinned thread**. **YouTube Pinned & Video Sentinel** fills that gap for both **public videos (cookie-free)** and **channel members-only videos**, while optionally summarizing newly uploaded videos using **Google Gemini** or any **OpenAI-compatible LLM** (DeepSeek, OpenAI, Qwen, Ollama, etc.).

---

## ✨ Features

- 📌 **Pinned Comment & Creator Follow-up Tracking**: Detects newly pinned comments, edits to existing pinned comments, and follow-up replies posted by the creator under their own pinned comment.
- 🔓 **Public & Members-Only Support**:
  - **Public mode (`"scope": "public"`)**: Works out of the box **without** any YouTube login or `cookies.txt`.
  - **Members-only mode (`"scope": "member"` / `"both"`)**: Monitors the channel's `UUMO` members-only playlist using a browser-exported `cookies.txt`.
- 👥 **Multi-Channel & `@Handle` Auto-Resolution**: Monitor multiple creators at once using `@handle`, channel URLs, or `UC...` channel IDs.
- 🧠 **Instant AI Video Summaries**:
  - **Fast Subtitle Extraction + Multimodal Audio Fallback**: Pulls timestamped transcripts (`[MM:SS]`) in under a second; falls back to lightweight audio listening via Gemini when subtitles are unavailable.
  - **Multi-Provider & Domain Presets**: Supports **Google Gemini** (`AIza...` and `AQ....` keys) and any **OpenAI-compatible endpoint** (`DeepSeek`, `OpenAI`, `Ollama`, etc.), with built-in presets (`general`, `finance`, `tech`) or custom prompts. Never blocks notifications—automatically falls back to standard alerts if an AI API times out.
- 📲 **9+ Notification Channels with Smart Split-Routing**:
  - **Global / Open-Source**: Telegram Bot, Bark (iOS time-sensitive), ntfy (Android/Desktop), Discord, Slack, and generic JSON Webhooks.
  - **Mainland China Direct Push (VPN-free on mobile)**: WeCom (Enterprise WeChat), DingTalk (HMAC signed), Feishu/Lark (HMAC signed), PushPlus, and ServerChan—automatically bypasses local proxies so notifications still arrive even if your proxy disconnects.

---

## 🚀 Quick Start

### 1. Install Dependencies

Requires **Python 3.10+** (or use Docker below):

```bash
git clone https://github.com/qianyuness/Youtube-Pinned-Sentinel.git
cd Youtube-Pinned-Sentinel
pip install -U -r requirements.txt
```

### 2. Configure

Copy `config.example.json` to `config.json` (or run `python manage.py` for an interactive setup wizard):

```bash
cp config.example.json config.json
python manage.py
```

Example `config.json`:

```json
{
  "channels": [
    {
      "channel": "@mkbhd",
      "name": "MKBHD",
      "scope": "public",
      "summary_preset": "tech",
      "check_pinned_videos": 1,
      "monitor_pinned_replies": true
    }
  ],
  "interval_seconds": 600,
  "enable_video_summary": true,
  "ai_provider": "auto",
  "gemini_api_key": "YOUR_GEMINI_API_KEY",
  "telegram_bots": [
    {
      "bot_token": "123456:ABC-DEF",
      "chat_id": "987654321"
    }
  ],
  "ntfy_topics": []
}
```

### 3. CLI Commands

```bash
python monitor.py --test-push             # Send a test notification
python monitor.py --test-summary          # Preview AI summary of the latest video in console
python monitor.py --test-summary --push   # Generate & push a test AI summary
python monitor.py --once                  # Run a single check cycle and exit
python monitor.py --status                # Show daemon status and recent logs
python monitor.py                         # Start continuous monitoring
```

---

## 🐳 Docker Deployment

```bash
cp config.example.json config.json
# Edit config.json with your channels, notification webhooks, and optional AI key
docker compose up -d
docker compose logs -f
```

---

## 🔒 Security Note

`.gitignore` automatically excludes `config.json`, `cookies.txt`, `state.json`, and `*.log` so your personal API keys, webhooks, and YouTube cookies are never committed to Git.

## 📄 License

Released under the [MIT License](./LICENSE).

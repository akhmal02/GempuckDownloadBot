# Media Saver Bot

An all-in-one Telegram bot that downloads **HD videos, Reels, photos, carousels, and MP3 audio** from:

- **YouTube** (`youtube.com`, `youtu.be`, Shorts) — Best HD, 720p Fast, or MP3 Audio
- **TikTok** (`tiktok.com`, `vm.tiktok.com`, `vt.tiktok.com`) — Videos & photo slideshows
- **Facebook** (`facebook.com`, `fb.watch`, Reels, public posts & photos)
- **Instagram** (`instagram.com` Reels, videos, single photos & multi-photo carousels)
- **Twitter / X** (`x.com`, `twitter.com`) — Videos, GIFs & single/multi-photo tweets
- **Telegram** — Public post links (`https://t.me/channel/123`) AND forwarded media saver (forward any unrestricted Telegram photo/video to save it as an uncompressed Document)

---

## Free 1-Click Deploy on Render (\$0/month, No Credit Card)

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/akhmal02/GempuckDownloadBot)

1. Create a **new** bot token with [@BotFather](https://t.me/BotFather) → `/newbot` *(each Telegram bot needs its own token!)*.
2. Click **Deploy to Render** above, connect `akhmal02/GempuckDownloadBot`, and paste your new `TELEGRAM_BOT_TOKEN`.
3. Click **Apply** — Render builds the Docker container with `ffmpeg`, `deno`, `yt-dlp[default]`, and `gallery-dl`.
4. To keep the free tier awake 24/7, add `https://<your-render-url>.onrender.com/health` to a free pinger like UptimeRobot or cron-job.org every 10 minutes.

---

## Usage Tips on Android
- **Instant Downloads (Default):** Just paste any link from YT, TikTok, FB, IG, X, or Telegram — the bot downloads and replies automatically.
- **Extract MP3 Audio:** Tap **🎵 Extract MP3 Audio** under any downloaded video (or switch to **🎛️ Ask Quality** in `/settings`).
- **Pair with Social HD Bot:** Switch **Delivery** to **📁 File (Zero Compression)** in `/settings` so you can forward downloaded clips directly into your **Social HD Bot** without losing quality!
- **Optional Cookies for YouTube/IG/FB:** If YouTube or Instagram asks for sign-in on a cloud IP, export your Netscape `cookies.txt`, base64-encode it (`base64 -w0 cookies.txt`), and paste it into `COOKIES_TXT_B64` in Render → **Environment**.

---

## Local Windows & Docker Setup

### Docker
```bash
git clone https://github.com/akhmal02/GempuckDownloadBot.git
cd GempuckDownloadBot
cp .env.example .env
# Paste TELEGRAM_BOT_TOKEN in .env
docker compose up -d --build
```

### Windows Local Runner
```bat
copy .env.example .env
:: Paste TELEGRAM_BOT_TOKEN in .env
run.bat
```

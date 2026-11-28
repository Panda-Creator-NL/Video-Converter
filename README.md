# 🎬 Video Converter GUI (Unraid WebUI) 🚀

A powerful, lightweight WebUI to scan folders and batch-convert your video library directly on your Unraid server. Built with Python, Flask, Gunicorn, and `FFmpeg`, this Docker container automatically accelerates conversions using Intel QuickSync / VAAPI when available, saves the converted files right next to the originals, and keeps you updated with live progress and Discord alerts.

## ✨ Features
*   **Native Server Browser:** Browse your Unraid `/videos` share directly within the WebUI. Navigate subfolders with ease and select exactly the directory you want to process!
*   **Hardware Acceleration with Auto-Fallback:** Automatically detects and tests `/dev/dri` for Intel QuickSync (`h264_qsv`) and VAAPI (`h264_vaapi`). If no GPU is attached—or if a specific legacy file isn't supported in hardware—it seamlessly falls back to fast CPU encoding (`libx264 veryfast`).
*   **Multiple Target Formats:** Easily convert your videos to **MP4**, **MKV**, **AVI**, **MOV**, **WebM**, or extract audio directly to **MP3**.
*   **Background Engine & Live Logs:** Start a batch conversion and safely close your browser. The engine runs independently in the background with a real-time progress bar and live logbook whenever you check back in.
*   **Smart Pre-Checking & Safe Temp Files:** Automatically skips files that already exist in the target format and ignores `featurettes` folders. Conversions are written to temporary `.tmp_conv_*` files first so media servers (like Plex or Jellyfin) never scan incomplete files, and partial files are cleanly deleted if you hit Stop.
*   **Universal Playback Compatibility:** Automatically applies `yuv420p`, even dimensions, and `+faststart` for MP4/MOV outputs so your converted videos play smoothly on smart TVs, phones, and web browsers.
*   **Unraid Friendly Permissions:** Automatically applies your configured `PUID` / `PGID` (default `99:100`) and file permissions to newly created files so you can manage them over SMB without permission issues.
*   **Detailed Discord Notifications:** Receive a clean status message on your Discord server the moment a batch finishes, including counts for converted, skipped, and failed files.

## ⚡ Hardware Acceleration & Feedback
To enable hardware-accelerated encoding, pass `/dev/dri` through to the container in your Unraid template (for Intel iGPUs or compatible AMD GPUs). If your server does not have a GPU, simply leave the device field empty and the container will automatically run in optimized CPU mode.

**Found a bug or have an idea?** If you run into a tricky video codec, have a feature request, or want to suggest an improvement, please let me know! You can open an Issue on this GitHub repository, or use the **✉️ Contact** button directly in the WebUI.

## 📦 Unraid Installation
1. Go to the **Apps** tab (Community Applications) in Unraid.
2. Search for **VideoConverterGUI**.
3. Click **Install**.
4. **Configuration:**
   * Map **Video Map** (`/videos`) to your media share (e.g., `/mnt/user/media/`).
   * By default, the WebUI runs on host port `5053` (mapped to container port `5000`). If `5053` is already in use, change the **WebUI Port** to any free port.
   * *(Optional)* Enter `/dev/dri` in the **Intel / AMD GPU** field for hardware acceleration, or leave it blank for CPU encoding.
   * *(Optional)* Paste your **Discord Webhook** URL to receive completion notifications.

## ☕ Support & Buy Me a Coffee
This project is developed with passion in my free time. If you enjoy using Video Converter GUI and want to help keep the app running, updated, and bug-free, please consider buying me a coffee!

👉 **Buy me a coffee via PayPal (Panda-Creator):** [https://www.paypal.com/paypalme/PandaCreatorNL](https://www.paypal.com/paypalme/PandaCreatorNL)

Thank you for your support! ❤️

## 🛠️ Manual Docker Installation
If you prefer to run it via CLI:

```bash
docker run -d \
  --name video-converter-gui \
  -p 5053:5000 \
  -v /mnt/user/media:/videos \
  --device /dev/dri:/dev/dri \
  -e DISCORD_WEBHOOK="optional_discord_webhook_url" \
  -e TZ="Europe/Amsterdam" \
  -e PUID=99 \
  -e PGID=100 \
  --restart unless-stopped \
  pandaboynl/videoconvertergui:latest
```

> **Note:** Remove the `--device /dev/dri:/dev/dri` line if your host machine does not have a GPU available.

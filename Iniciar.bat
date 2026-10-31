@echo off
cd /d "%~dp0"
python -c "import yt_dlp, imageio_ffmpeg, windows_toasts, pystray, PIL" 2>nul || python -m pip install -U -r requirements.txt
start "" pythonw app.py %*

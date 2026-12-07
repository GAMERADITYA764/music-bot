"""Local checks only; never prints tokens or contacts Discord."""
import ctypes.util
import importlib
import importlib.metadata
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

print('Python:', sys.version.split()[0], '| Platform:', platform.platform())
for package, module in [('discord.py', 'discord'), ('aiohttp', 'aiohttp'), ('yt-dlp', 'yt_dlp'), ('PyNaCl', 'nacl'), ('python-dotenv', 'dotenv'), ('davey', 'davey')]:
    try:
        importlib.import_module(module)
        print(f'{package}: OK ({importlib.metadata.version(package)})')
    except Exception as exc:
        print(f'{package}: ERROR ({type(exc).__name__}: {exc})')

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

configured = os.getenv('FFMPEG_PATH', '').strip().strip('"')
ffmpeg = None
if configured:
    path = Path(configured).expanduser()
    if path.is_dir(): path = path / ('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')
    if path.is_file(): ffmpeg = str(path)
if not ffmpeg: ffmpeg = shutil.which('ffmpeg')
if not ffmpeg:
    base = Path(__file__).resolve().parent
    name = 'ffmpeg.exe' if os.name == 'nt' else 'ffmpeg'
    for path in (base / name, base / 'ffmpeg' / 'bin' / name, base / 'bin' / name):
        if path.is_file(): ffmpeg = str(path); break
if not ffmpeg:
    try:
        import imageio_ffmpeg
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        pass
print('FFmpeg:', ffmpeg or 'not found (bot also searches common Windows install paths)')
if ffmpeg:
    try:
        # Generate a short PCM tone to validate the binary without network or Discord.
        result = subprocess.run([ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=0.1', '-f', 's16le', '-ar', '48000', '-ac', '2', 'pipe:1'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
        if result.returncode == 0 and result.stdout:
            print('FFmpeg local audio test: OK')
        else:
            print('FFmpeg local audio test: FAILED', result.stderr.decode('utf-8', errors='replace')[-1000:])
    except Exception as exc:
        print('FFmpeg local audio test: FAILED', type(exc).__name__, str(exc))
try:
    import discord
    print('Opus library:', 'already loaded' if discord.opus.is_loaded() else (ctypes.util.find_library('opus') or 'not found by system lookup; Discord may still find it'))
except ImportError:
    pass
print('Discord token:', 'set' if os.getenv('DISCORD_TOKEN') else 'not set (diagnostic does not display it)')
print('Note: these checks do not test Discord voice UDP, playback permissions, or media provider access.')

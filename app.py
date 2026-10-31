"""Baixador de vídeos leve (YouTube / Twitter-X / Instagram) usando yt-dlp + tkinter.

Monitora a área de transferência, cola automaticamente URLs de vídeo suportadas
e avisa com uma notificação do Windows que tem os botões "Baixar" e "Baixar MP3".
Pode ficar em segundo plano, na bandeja do sistema, só vigiando a área de transferência.
"""

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

try:
    import imageio_ffmpeg
except ImportError:
    imageio_ffmpeg = None

try:
    from windows_toasts import InteractableWindowsToaster, Toast, ToastButton
except ImportError:
    InteractableWindowsToaster = None

try:
    import pystray
    from PIL import Image, ImageDraw
except ImportError:
    pystray = None

APP_TITLE = "Video Downloader"
APP_AUMID = "VideoDownloader.App"
CLIPBOARD_POLL_MS = 500
BACKGROUND_POLL_MS = 1000
CONFIG_PATH = Path(os.environ.get("APPDATA", Path.home())) / "VideoDownloader" / "config.json"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
FROZEN = getattr(sys, "frozen", False)
# No .exe não há pip: o botão "Atualizar yt-dlp" baixa a versão nova para esta pasta,
# que tem preferência sobre a versão embutida.
YTDLP_DIR = CONFIG_PATH.parent / "yt-dlp"
if FROZEN and (YTDLP_DIR / "yt_dlp" / "__init__.py").exists():
    sys.path.insert(0, str(YTDLP_DIR))
# O yt-dlp só é importado na hora do download: em segundo plano economiza ~40 MB de RAM.
HAS_YTDLP = importlib.util.find_spec("yt_dlp") is not None

URL_PATTERN = re.compile(
    r"https?://(?:www\.|m\.|mobile\.)?"
    r"(?:"
    r"youtube\.com/(?:watch\?[^\s]*v=|shorts/|live/|embed/)[\w-]+[^\s]*"
    r"|youtu\.be/[\w-]+[^\s]*"
    r"|(?:twitter|x)\.com/\w+/status/\d+[^\s]*"
    r"|instagram\.com/(?:[\w.]+/)?(?:p|reel|reels|tv)/[\w-]+[^\s]*"
    r")",
    re.IGNORECASE,
)

AUDIO_ONLY = "Somente áudio"
QUALITY_OPTIONS = ["Melhor qualidade", "1080p", "720p", "480p", AUDIO_ONLY]


def find_video_url(text):
    if not text:
        return None
    match = URL_PATTERN.search(text)
    return match.group(0) if match else None


def find_ffmpeg():
    path = shutil.which("ffmpeg")
    if path or imageio_ffmpeg is None:
        return path
    # Acha o binário direto: o get_ffmpeg_exe() roda "ffmpeg -version" para validar, e no .exe
    # o antivírus examina o ffmpeg recém-extraído antes de deixar rodar (~7 s na abertura).
    bundled = sorted((Path(imageio_ffmpeg.__file__).parent / "binaries").glob("ffmpeg-*.exe"))
    if bundled:
        return str(bundled[-1])
    try:
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def find_js_runtimes():
    # O YouTube exige um runtime JS para liberar todos os formatos.
    return {name: {} for name in ("deno", "node", "bun") if shutil.which(name)}


def known_folder(guid, fallback_name):
    """Pasta do Windows (pode ter sido movida pelo usuário para outro disco)."""
    if sys.platform == "win32":
        try:
            import ctypes
            import uuid
            from ctypes import wintypes

            folder_id = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(guid).bytes_le)
            path_ptr = ctypes.c_wchar_p()
            shell32 = ctypes.windll.shell32
            shell32.SHGetKnownFolderPath.argtypes = [
                ctypes.c_void_p, wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_wchar_p)
            ]
            if shell32.SHGetKnownFolderPath(folder_id, 0, None, ctypes.byref(path_ptr)) == 0:
                path = path_ptr.value
                ctypes.windll.ole32.CoTaskMemFree(path_ptr)
                if path and os.path.isdir(path):
                    return path
        except Exception:
            pass
    path = Path.home() / fallback_name
    return str(path if path.exists() else Path.home())


def default_download_dir():
    return known_folder("374DE290-123F-4565-9164-39C4925E467B", "Downloads")


def default_audio_dir():
    return known_folder("4BD8D571-6D19-48D3-BE97-422220080E43", "Music")


def build_format(quality, has_ffmpeg):
    if quality == AUDIO_ONLY:
        return "bestaudio[ext=m4a]/bestaudio/best"
    height = {"1080p": 1080, "720p": 720, "480p": 480}.get(quality)
    limit = f"[height<={height}]" if height else ""
    if has_ffmpeg:
        return f"bestvideo{limit}+bestaudio/best{limit}/best"
    # Sem ffmpeg não dá para juntar vídeo e áudio separados: usa arquivo único.
    return f"best{limit}[vcodec!=none][acodec!=none]/best{limit}/best"


def load_config():
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_config(config):
    try:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def console_python():
    # pythonw não tem console; para rodar o pip preferimos o python.exe ao lado dele.
    exe = Path(sys.executable)
    candidate = exe.with_name("python.exe")
    return str(candidate if exe.name.lower() == "pythonw.exe" and candidate.exists() else exe)


def run_python(*args):
    return subprocess.run(
        [console_python(), *args], capture_output=True, text=True, creationflags=NO_WINDOW
    )


def installed_ytdlp_version():
    if FROZEN:
        version_file = YTDLP_DIR / "VERSION"
        if version_file.exists():
            return version_file.read_text(encoding="utf-8").strip()
        try:
            from importlib.metadata import version

            return version("yt-dlp")
        except Exception:
            return None
    result = run_python("-c", "import yt_dlp; print(yt_dlp.version.__version__)")
    return result.stdout.strip() if result.returncode == 0 else None


def update_ytdlp_from_pypi(current):
    """Baixa do PyPI o yt-dlp mais recente para YTDLP_DIR (usado no .exe). Retorna a versão."""
    import hashlib
    import io
    import urllib.request
    import zipfile

    with urllib.request.urlopen("https://pypi.org/pypi/yt-dlp/json", timeout=30) as resp:
        data = json.load(resp)
    latest = data["info"]["version"]
    if latest == current:
        return current
    wheel = next(f for f in data["urls"] if f["packagetype"] == "bdist_wheel")
    with urllib.request.urlopen(wheel["url"], timeout=120) as resp:
        content = resp.read()
    if hashlib.sha256(content).hexdigest() != wheel["digests"]["sha256"]:
        raise ValueError("o arquivo baixado veio corrompido")

    # Extrai numa pasta à parte e só troca no final, para não deixar uma versão pela metade.
    staging = YTDLP_DIR.with_name("yt-dlp.new")
    shutil.rmtree(staging, ignore_errors=True)
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        archive.extractall(staging, [n for n in archive.namelist() if n.startswith("yt_dlp/")])
    (staging / "VERSION").write_text(latest, encoding="utf-8")
    shutil.rmtree(YTDLP_DIR, ignore_errors=True)
    staging.rename(YTDLP_DIR)
    return latest


def import_ytdlp():
    try:
        import yt_dlp
    except Exception:
        # A versão baixada pelo botão não carregou: volta para a que veio no .exe.
        if str(YTDLP_DIR) not in sys.path:
            raise
        sys.path.remove(str(YTDLP_DIR))
        for name in [m for m in sys.modules if m == "yt_dlp" or m.startswith("yt_dlp.")]:
            del sys.modules[name]
        import yt_dlp
    return yt_dlp


def clipboard_sequence():
    """Contador do Windows que muda a cada cópia; ler ele é bem mais barato que ler o conteúdo."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        return ctypes.windll.user32.GetClipboardSequenceNumber()
    except Exception:
        return None


def trim_memory():
    """Devolve ao Windows a memória que o processo não está usando (ao ir para segundo plano)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.SetProcessWorkingSetSize.argtypes = [wintypes.HANDLE, ctypes.c_size_t, ctypes.c_size_t]
        kernel32.SetProcessWorkingSetSize(kernel32.GetCurrentProcess(), ctypes.c_size_t(-1).value, ctypes.c_size_t(-1).value)
    except Exception:
        pass


def acquire_single_instance():
    """Retorna False se outra cópia do programa já estiver aberta."""
    if sys.platform != "win32":
        return True
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        acquire_single_instance.handle = kernel32.CreateMutexW(None, False, f"Local\\{APP_AUMID}")
        return kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS
    except Exception:
        return True


def restart():
    # Solta o mutex antes, senão a cópia nova acha que o programa ainda está aberto.
    handle = getattr(acquire_single_instance, "handle", None)
    if handle:
        import ctypes

        ctypes.windll.kernel32.CloseHandle(handle)
    if FROZEN:
        # Pede ao PyInstaller uma extração nova em vez de herdar a pasta temporária desta cópia.
        subprocess.Popen([sys.executable], env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})
    else:
        subprocess.Popen([sys.executable, os.path.abspath(__file__)])


def register_aumid():
    """Registra o app para o Windows aceitar cliques nos botões da notificação."""
    if sys.platform != "win32":
        return None
    try:
        import winreg

        key_path = rf"Software\Classes\AppUserModelId\{APP_AUMID}"
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, APP_TITLE)
        return APP_AUMID
    except OSError:
        return None


def make_tray_image():
    image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse((2, 2, 62, 62), fill=(220, 40, 40))
    draw.polygon([(24, 16), (24, 48), (50, 32)], fill="white")
    return image


class Notifier:
    def __init__(self):
        self.toaster = None
        if InteractableWindowsToaster is None:
            return
        try:
            self.toaster = InteractableWindowsToaster(APP_TITLE, register_aumid())
        except Exception:
            self.toaster = None

    @property
    def available(self):
        return self.toaster is not None

    def show_url(self, url, video_dir, audio_dir, on_download, on_open):
        if not self.available:
            return

        def activated(event):
            action, _, target = (event.arguments or "").partition("=")
            if action in ("download", "mp3") and target:
                on_download(target, action == "mp3")
            else:
                on_open()

        if os.path.normcase(video_dir) == os.path.normcase(audio_dir):
            where = f"Salvar em: {video_dir}"
        else:
            where = f"Vídeo: {video_dir}\nMP3: {audio_dir}"
        toast = Toast(["Link de vídeo detectado", url, where], on_activated=activated)
        toast.AddAction(ToastButton("Baixar", f"download={url}"))
        toast.AddAction(ToastButton("Baixar MP3", f"mp3={url}"))
        self._show(toast)

    def show_text(self, title, text, on_open=None):
        if not self.available:
            return
        toast = Toast([title, text], on_activated=(lambda _e: on_open()) if on_open else None)
        self._show(toast)

    def _show(self, toast):
        try:
            self.toaster.show_toast(toast)
        except Exception:
            pass


class App:
    def __init__(self, root, start_hidden=False):
        self.root = root
        self.ffmpeg = find_ffmpeg()
        self.has_ffmpeg = self.ffmpeg is not None
        self.js_runtimes = find_js_runtimes()
        self.notifier = Notifier()
        self.config = load_config()
        self.last_clipboard = None
        self.last_clipboard_seq = None
        self.last_kind = "video"
        self.downloading = False
        self.updating = False
        self.hidden = False
        self.tray = None

        root.title(APP_TITLE)
        root.geometry("620x320")
        root.minsize(500, 300)
        root.protocol("WM_DELETE_WINDOW", self._on_close)

        legacy_dir = self.config.get("download_dir")
        self.url_var = tk.StringVar()
        self.video_dir_var = tk.StringVar(value=self.config.get("video_dir") or legacy_dir or default_download_dir())
        self.audio_dir_var = tk.StringVar(value=self.config.get("audio_dir") or legacy_dir or default_audio_dir())
        self.quality_var = tk.StringVar(value=QUALITY_OPTIONS[0])
        self.auto_paste_var = tk.BooleanVar(value=True)
        self.bg_on_close_var = tk.BooleanVar(value=self.config.get("background_on_close", True))
        self.status_var = tk.StringVar(value="Copie um link do YouTube, Twitter/X ou Instagram.")
        # Cópia em bool comum para a thread da bandeja (variáveis do Tk só podem ser lidas na thread principal).
        self.monitoring = True
        self.auto_paste_var.trace_add("write", lambda *_: self._sync_monitoring())
        for var in (self.video_dir_var, self.audio_dir_var, self.bg_on_close_var):
            var.trace_add("write", lambda *_: self._save_settings())

        self._build_ui()
        self._check_dependencies()
        self._start_tray()
        if start_hidden:
            self.root.after(0, self.hide_to_background)
        self.root.after(CLIPBOARD_POLL_MS, self._poll_clipboard)

    def _build_ui(self):
        frame = ttk.Frame(self.root, padding=14)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(1, weight=1)

        ttk.Label(frame, text="Link:").grid(row=0, column=0, sticky="w")
        url_entry = ttk.Entry(frame, textvariable=self.url_var)
        url_entry.grid(row=0, column=1, columnspan=2, sticky="ew", padx=(8, 0))
        url_entry.bind("<Return>", lambda _e: self.start_download())
        url_entry.focus_set()

        for row, label, var in (
            (1, "Pasta de vídeos:", self.video_dir_var),
            (2, "Pasta de áudios:", self.audio_dir_var),
        ):
            ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", pady=(10, 0))
            ttk.Entry(frame, textvariable=var).grid(
                row=row, column=1, sticky="ew", padx=(8, 0), pady=(10, 0)
            )
            ttk.Button(frame, text="...", width=4, command=lambda v=var: self._choose_dir(v)).grid(
                row=row, column=2, padx=(6, 0), pady=(10, 0)
            )

        ttk.Label(frame, text="Qualidade:").grid(row=3, column=0, sticky="w", pady=(10, 0))
        ttk.Combobox(
            frame, textvariable=self.quality_var, values=QUALITY_OPTIONS,
            state="readonly", width=18,
        ).grid(row=3, column=1, sticky="w", padx=(8, 0), pady=(10, 0))

        checks = ttk.Frame(frame)
        checks.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        ttk.Checkbutton(
            checks, text="Colar links da área de transferência", variable=self.auto_paste_var
        ).pack(side="left")
        ttk.Checkbutton(
            checks, text="Ao fechar, continuar em segundo plano", variable=self.bg_on_close_var
        ).pack(side="right")

        self.progress = ttk.Progressbar(frame, mode="determinate", maximum=100)
        self.progress.grid(row=5, column=0, columnspan=3, sticky="ew", pady=(14, 0))

        ttk.Label(frame, textvariable=self.status_var, foreground="#555").grid(
            row=6, column=0, columnspan=3, sticky="w", pady=(6, 0)
        )

        bottom = ttk.Frame(frame)
        bottom.grid(row=7, column=0, columnspan=3, sticky="ew", pady=(14, 0))
        self.update_btn = ttk.Button(bottom, text="Atualizar yt-dlp", command=self.start_update)
        self.update_btn.pack(side="left")
        self.bg_btn = ttk.Button(bottom, text="Segundo plano", command=self.hide_to_background)
        self.bg_btn.pack(side="left", padx=(6, 0))
        self.download_btn = ttk.Button(bottom, text="Baixar", command=self.start_download)
        self.download_btn.pack(side="right")
        self.mp3_btn = ttk.Button(bottom, text="Baixar MP3", command=lambda: self.start_download(mp3=True))
        self.mp3_btn.pack(side="right", padx=(0, 6))
        ttk.Button(bottom, text="Abrir pasta", command=self._open_dir).pack(side="right", padx=(0, 6))

    def _check_dependencies(self):
        if pystray is None:
            self.bg_btn.state(["disabled"])
        if not HAS_YTDLP:
            self.status_var.set("yt-dlp não instalado. Clique em 'Atualizar yt-dlp' para instalar.")
            self._set_download_buttons(False)
        elif not self.has_ffmpeg:
            self.mp3_btn.state(["disabled"])
            self.status_var.set("Dica: rode 'pip install imageio-ffmpeg' para baixar em qualidade máxima no YouTube.")

    def _set_download_buttons(self, enabled):
        self.download_btn.state(["!disabled" if enabled else "disabled"])
        mp3_ok = enabled and self.has_ffmpeg
        self.mp3_btn.state(["!disabled" if mp3_ok else "disabled"])

    def _save_settings(self):
        self.config.pop("download_dir", None)
        self.config["video_dir"] = self.video_dir_var.get().strip()
        self.config["audio_dir"] = self.audio_dir_var.get().strip()
        self.config["background_on_close"] = self.bg_on_close_var.get()
        save_config(self.config)

    # --- Segundo plano / bandeja -------------------------------------------------

    def _start_tray(self):
        if pystray is None:
            return
        menu = pystray.Menu(
            pystray.MenuItem("Abrir", lambda: self._ui(self.show_window), default=True),
            pystray.MenuItem(
                "Monitorar área de transferência",
                lambda: self._ui(self._toggle_monitor),
                checked=lambda _item: self.monitoring,
            ),
            pystray.MenuItem("Sair", lambda: self._ui(self.quit)),
        )
        self.tray = pystray.Icon("video_downloader", make_tray_image(), APP_TITLE, menu)
        threading.Thread(target=self.tray.run, daemon=True).start()

    def _toggle_monitor(self):
        self.auto_paste_var.set(not self.auto_paste_var.get())

    def _sync_monitoring(self):
        self.monitoring = self.auto_paste_var.get()
        if self.tray:
            self.tray.update_menu()

    def hide_to_background(self):
        if self.tray is None:
            self.root.iconify()
            return
        self.root.withdraw()
        if not self.hidden:
            self.hidden = True
            if not self.config.get("background_hint_shown"):
                self.config["background_hint_shown"] = True
                save_config(self.config)
                self.notifier.show_text(
                    "Rodando em segundo plano",
                    "Continuo monitorando a área de transferência. Use o ícone da bandeja para abrir ou sair.",
                    on_open=lambda: self._ui(self.show_window),
                )
        trim_memory()
        # De novo um pouco depois, quando a bandeja e a notificação já terminaram de carregar.
        self.root.after(3000, lambda: self.hidden and trim_memory())

    def show_window(self):
        self.hidden = False
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(200, lambda: self.root.attributes("-topmost", False))
        self.root.focus_force()

    def _on_close(self):
        if self.bg_on_close_var.get() and self.tray is not None:
            self.hide_to_background()
        else:
            self.quit()

    def quit(self):
        if self.tray:
            self.tray.stop()
        self.root.destroy()

    # --- Área de transferência ---------------------------------------------------

    def _poll_clipboard(self):
        try:
            if self.auto_paste_var.get() and not self.downloading:
                self._check_clipboard()
        finally:
            self.root.after(BACKGROUND_POLL_MS if self.hidden else CLIPBOARD_POLL_MS, self._poll_clipboard)

    def _check_clipboard(self):
        seq = clipboard_sequence()
        if seq is not None:
            if seq == self.last_clipboard_seq:
                return
            self.last_clipboard_seq = seq
        try:
            text = self.root.clipboard_get()
        except tk.TclError:
            text = None
        if text == self.last_clipboard:
            return
        self.last_clipboard = text
        url = find_video_url(text)
        if url and url != self.url_var.get():
            self.url_var.set(url)
            self.status_var.set("Link detectado na área de transferência.")
            self.notifier.show_url(
                url, self._out_dir("video"), self._out_dir("audio"),
                on_download=lambda u, mp3: self._ui(self._download_from_toast, u, mp3),
                on_open=lambda: self._ui(self.show_window),
            )

    def _download_from_toast(self, url, mp3=False):
        self.url_var.set(url)
        self.start_download(mp3=mp3)

    # --- Pastas -------------------------------------------------------------------

    def _out_dir(self, kind):
        if kind == "audio":
            return self.audio_dir_var.get().strip() or default_audio_dir()
        return self.video_dir_var.get().strip() or default_download_dir()

    def _choose_dir(self, var):
        path = filedialog.askdirectory(initialdir=var.get())
        if path:
            var.set(os.path.normpath(path))

    def _open_dir(self):
        path = self._out_dir(self.last_kind)
        if not os.path.isdir(path):
            return
        if sys.platform == "win32":
            os.startfile(path)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])

    # --- Download -----------------------------------------------------------------

    def start_download(self, mp3=False):
        if self.downloading or self.updating or not HAS_YTDLP:
            return
        if mp3 and not self.has_ffmpeg:
            self.status_var.set("O MP3 precisa do ffmpeg: rode 'pip install imageio-ffmpeg'.")
            return
        url = self.url_var.get().strip()
        if not url:
            self.status_var.set("Cole um link primeiro.")
            return
        quality = self.quality_var.get()
        kind = "audio" if mp3 or quality == AUDIO_ONLY else "video"
        out_dir = self._out_dir(kind)
        os.makedirs(out_dir, exist_ok=True)

        self.last_kind = kind
        self.downloading = True
        self._set_download_buttons(False)
        self.update_btn.state(["disabled"])
        self.progress["value"] = 0
        self.status_var.set("Iniciando...")
        threading.Thread(
            target=self._download, args=(url, out_dir, quality, mp3), daemon=True
        ).start()

    def _download(self, url, out_dir, quality, mp3=False):
        yt_dlp = import_ytdlp()

        opts = {
            "format": "bestaudio/best" if mp3 else build_format(quality, self.has_ffmpeg),
            "outtmpl": os.path.join(out_dir, "%(title).150B [%(id)s].%(ext)s"),
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "progress_hooks": [lambda d: self._on_progress(d, mp3)],
        }
        if self.has_ffmpeg:
            opts["ffmpeg_location"] = self.ffmpeg
            if mp3:
                opts["postprocessors"] = [
                    {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}
                ]
            elif quality != AUDIO_ONLY:
                opts["merge_output_format"] = "mp4"
        if self.js_runtimes:
            opts["js_runtimes"] = self.js_runtimes
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
            title = (info or {}).get("title") or "vídeo"
            self._ui(self._finish, f"Concluído: {title}", 100, True)
        except Exception as exc:
            message = str(exc).replace("ERROR: ", "").splitlines()[0][:160]
            self._ui(self._finish, f"Erro: {message}", 0, False)

    def _on_progress(self, d, mp3=False):
        if self.hidden:
            return  # ninguém está vendo a barra: evita trabalho à toa
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            done = d.get("downloaded_bytes", 0)
            pct = done / total * 100 if total else 0
            speed = d.get("speed")
            speed_txt = f" — {speed / 1024 / 1024:.1f} MB/s" if speed else ""
            self._ui(self._set_progress, pct, f"Baixando... {pct:.0f}%{speed_txt}")
        elif d["status"] == "finished":
            self._ui(self._set_progress, 100, "Convertendo para MP3..." if mp3 else "Processando arquivo...")

    # --- Atualização do yt-dlp ---------------------------------------------------

    def start_update(self):
        if self.downloading or self.updating:
            return
        self.updating = True
        self.update_btn.state(["disabled"])
        self._set_download_buttons(False)
        self.progress.configure(mode="indeterminate")
        self.progress.start(12)
        self.status_var.set("Atualizando yt-dlp...")
        threading.Thread(target=self._update, daemon=True).start()

    def _update(self):
        before = installed_ytdlp_version()
        if FROZEN:
            import urllib.error

            try:
                after = update_ytdlp_from_pypi(before)
            except urllib.error.URLError:
                self._ui(self._update_done, "Falha ao atualizar: sem conexão com a internet.", False)
                return
            except Exception as exc:
                self._ui(self._update_done, f"Falha ao atualizar: {str(exc)[:140] or 'erro desconhecido'}", False)
                return
        else:
            result = run_python("-m", "pip", "install", "-U", "--disable-pip-version-check", "yt-dlp[default]")
            after = installed_ytdlp_version()
            if result.returncode != 0 or after is None:
                lines = (result.stderr or result.stdout).strip().splitlines()
                self._ui(self._update_done, f"Falha ao atualizar: {lines[-1][:140] if lines else 'erro desconhecido'}", False)
                return
        if before == after:
            self._ui(self._update_done, f"yt-dlp já está na versão mais recente ({after}).", False)
        else:
            self._ui(self._update_done, f"yt-dlp atualizado: {before or 'nenhum'} → {after}.", True)

    def _update_done(self, text, changed):
        self.updating = False
        self.progress.stop()
        self.progress.configure(mode="determinate", value=0)
        self.update_btn.state(["!disabled"])
        if HAS_YTDLP:
            self._set_download_buttons(True)
        self.status_var.set(text)
        if changed and messagebox.askyesno(APP_TITLE, f"{text}\n\nReiniciar o programa para usar a nova versão?"):
            self.quit()
            restart()

    def _ui(self, fn, *args):
        self.root.after(0, fn, *args)

    def _set_progress(self, pct, text):
        self.progress["value"] = pct
        self.status_var.set(text)

    def _finish(self, text, pct, ok):
        self.downloading = False
        self._set_download_buttons(True)
        self.update_btn.state(["!disabled"])
        self.progress["value"] = pct
        self.status_var.set(text)
        if self.hidden:
            self.notifier.show_text(
                "Download concluído" if ok else "Falha no download",
                text.split(": ", 1)[-1],
                on_open=lambda: self._ui(self._open_dir if ok else self.show_window),
            )
            trim_memory()


def main():
    if not acquire_single_instance():
        messagebox.showinfo(APP_TITLE, "O programa já está aberto. Procure o ícone na bandeja do sistema.")
        return
    root = tk.Tk()
    try:
        ttk.Style().theme_use("vista" if sys.platform == "win32" else "clam")
    except tk.TclError:
        pass
    App(root, start_hidden="--background" in sys.argv)
    root.mainloop()


if __name__ == "__main__":
    main()

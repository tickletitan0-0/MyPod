"""MyPod - a minimal, dark, iPod-style music player.

Install:  pip install PyQt6 "yt-dlp[default]"   (mutagen comes with it: tags + album art)
YouTube:  Home > Download Song... (or Ctrl+D): paste a link, or type a name and pick from the results.
          Needs a JavaScript runtime on PATH (Deno, or Node.js 20+).
          Keep yt-dlp up to date: pip install -U "yt-dlp[default]"
Run:      python quiet_player.py [files or folders...]
Icon:     keep music.ico next to this script (the MyPod logo).
Font:     keep ChicagoFLF.ttf next to this script (otherwise an installed
          Chicago is used, or the system font).

Click wheel: drag around the ring to scroll (or change volume on Now Playing).
MENU = back, left/right = prev/next, bottom = play/pause, center = select.
Right-click a song (or press Delete) to remove it from the library; your
files stay on disk.
Click or drag on the song progress bar to seek.
The wheel ticks like a real iPod; turn that off in Settings > Click Sound.
Music > Playlists: make playlists, then right-click a song > Add to Playlist.
In a playlist, Delete or right-click removes a song from it (not your files).
Up Next (Q) shows what plays after this song; right-click a song > Play Next.
Settings > Sleep Timer pauses playback after 15, 30 or 60 minutes.
Songs load in the background, so big libraries no longer freeze the window.
Search from the home menu, or press / or Ctrl+F; type, use Up/Down, then Return.
Volume keys: + / - (or Ctrl+Up / Ctrl+Down, or the keyboard volume keys), 0 = mute.
Music > Most Played, Recently Played and Listening Time track what you listen to.
A song counts as played after 30 seconds (or half of a short song).
Lyrics: add your own .lrc with Ctrl+L, the song's right-click menu, or by dropping it on the player.
Click the album art on Now Playing (or press L). Synced .lrc files next to a song scroll
with the music; plain .txt/.lrc and lyrics embedded in the tags show too. Press F to look the song
up on lrclib.net; what it finds is saved as a .lrc next to the song.
Lyrics out of step? ] shows them later and [ earlier (0.1 s a press; hold Ctrl for 0.5 s);
\\ resets. The delay is remembered for each song.
Right-click a song > Edit Info... (or press E) changes its title, artist, album, album artist
and track number. The change is written into the file's tags.
The song list from a search stays open: keep picking songs and they download one after another
([Queued], [42%], [Saved] show on each row). Esc closes the list; Ctrl+D searches again.
Download Song... saves YouTube audio (m4a) to ~/Music/MyPod, adds it to the library and shows
a progress bar at the bottom of the screen. Only download what you have the right to.
Your library, queue, position, volume, shuffle, repeat, play counts, listening time
and window position are saved to ~/.quiet_player.json and restored on the next launch.
"""
import base64
import gc
import json
import math
import os
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
from bisect import bisect_right
from datetime import date, timedelta
from pathlib import Path


def _yt_worker(mode, out_path, args_json):
    """Child process: runs yt-dlp and reports back as JSON lines in a file.

    yt-dlp loads ~30 MB of site extractors. Running it in its own short-lived process (started
    before PyQt6 is imported) keeps all of that out of the player and gives it back when it ends."""
    args = json.loads(args_json)
    out = open(out_path, "a", encoding="utf-8")

    def emit(**kw):
        out.write(json.dumps(kw) + "\n")
        out.flush()

    class Quiet:  # no console in a windowed exe: yt-dlp must not print anywhere
        def debug(self, m): pass
        def info(self, m): pass
        def warning(self, m): pass
        def error(self, m): pass

    try:
        try:
            import yt_dlp
        except ImportError:
            emit(t="error", msg="yt-dlp is not installed.\n\npip install \"yt-dlp[default]\"")
            return
        if mode == "search":
            opts = {"extract_flat": True, "skip_download": True, "logger": Quiet(),
                    "noplaylist": True, "socket_timeout": 20, "retries": 2}
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"ytsearch10:{args['query']}", download=False)
            hits = []
            for e in (info or {}).get("entries") or []:
                if e and e.get("id"):
                    hits.append([e["id"], e.get("title") or "Untitled",
                                 e.get("uploader") or e.get("channel") or "", int(e.get("duration") or 0)])
            emit(t="found", hits=hits)
            return
        last = [None, 0.0]

        def hook(d):
            if d.get("status") == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                title = (d.get("info_dict") or {}).get("title", "")
                if not total:
                    pct, text = -1, f"Downloading  {title}"
                else:
                    pct = min(99, int((d.get("downloaded_bytes") or 0) * 100 / total))
                    speed = d.get("speed")
                    text = f"{pct}%" + (f"  {speed / 1048576:.1f} MB/s" if speed else "") + f"  {title}"
                now = time.time()
                if pct != last[0] or now - last[1] > 1:  # report changes, not every chunk
                    last[0], last[1] = pct, now
                    emit(t="progress", pct=pct, text=text)
            elif d.get("status") == "finished":
                emit(t="progress", pct=100, text="Finishing...")

        opts = {
            "format": "bestaudio[ext=m4a]/bestaudio/best",
            "paths": {"home": args["folder"]},
            "outtmpl": "%(title).150s.%(ext)s",
            "windowsfilenames": True,
            "noplaylist": True,
            "default_search": "ytsearch",
            "js_runtimes": {"deno": {}, "node": {}, "quickjs": {}},
            "progress_hooks": [hook],
            "logger": Quiet(),
            "noprogress": True,
            "socket_timeout": 20,
            "retries": 3,
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(args["query"], download=True)
            if info and info.get("entries"):  # a search returns a list; take the first hit
                info = next((e for e in info["entries"] if e), None)
            if not info:
                raise RuntimeError("Nothing found.")
            got = info.get("requested_downloads") or []
            path = (got[0].get("filepath") if got else None) or ydl.prepare_filename(info)
        slim = {k: info.get(k) for k in ("title", "track", "artist", "creator", "uploader", "album", "thumbnail")}
        slim["thumbnails"] = [{"url": t.get("url")} for t in (info.get("thumbnails") or [])[-3:]]
        emit(t="done", path=str(path), info=slim)
    except Exception as e:
        emit(t="error", msg=re.sub(r"\x1b\[[0-9;]*m", "", str(e)).strip() or "Failed.")
    finally:
        out.close()


if __name__ == "__main__" and len(sys.argv) > 4 and sys.argv[1] == "--yt-worker":
    _yt_worker(*sys.argv[2:5])
    sys.exit(0)

from PyQt6.QtCore import QBuffer, QEvent, QIODevice, QPointF, QRect, QRectF, QSize, Qt, QThread, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import (
    QColor, QFont, QFontDatabase, QFontMetrics, QIcon, QImage, QImageReader, QIntValidator, QKeySequence, QLinearGradient, QPainter, QPen, QPixmap,
    QPolygonF, QRadialGradient, QShortcut, QConicalGradient, QBrush,
)
from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer, QSoundEffect
from PyQt6.QtWidgets import (
    QApplication, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMenu, QMessageBox, QProgressBar, QSizePolicy, QStackedWidget, QStyle,
    QStyledItemDelegate, QVBoxLayout, QWidget,
)

try:
    import mutagen
except ImportError:  # works without it: file names only, no art
    mutagen = None

AUDIO_EXT = {".mp3", ".m4a", ".wav", ".ogg", ".flac", ".opus", ".aac", ".wma"}
STATE_FILE = Path.home() / ".quiet_player.json"
BODY, INK = "#e7e9ed", "#2a2d33"                       # the case: silvery white
SCREEN, SCREEN_INK, SCREEN_MUTE = "#e0e9b4", "#1b2210", "#5c6a36"  # the LCD: green-yellow tint
LINE, ACCENT = "#b6c288", "#111214"
SEL_TOP, SEL_BOT = "#4a4c52", "#050506"                  # selection gradient (glossy black)
CORNER = 32                                              # case corner radius
LABEL = "#7f8590"                                        # wheel markings
NAV_ROLE = Qt.ItemDataRole.UserRole                      # row opens a submenu
PLAY_ROLE = Qt.ItemDataRole.UserRole + 1                 # row is the playing song
ART = 112
APP_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))  # PyInstaller unpacks data here
FONT_FILE = APP_DIR / "ChicagoFLF.ttf"
ICON_FILE = APP_DIR / "music.ico"


def load_font():
    """Family name of the bundled Chicago font, falling back to "Chicago"."""
    i = QFontDatabase.addApplicationFont(str(FONT_FILE))
    families = QFontDatabase.applicationFontFamilies(i) if i >= 0 else []
    return families[0] if families else "Chicago"


def fmt(ms):
    s = max(0, int(ms // 1000))
    return f"{s // 60}:{s % 60:02d}"


def fmt_dur(ms):
    """Listening time for the stats page: 1h 05m, or 12m 05s under an hour."""
    s = int(ms // 1000)
    h, m = s // 3600, s % 3600 // 60
    return f"{h}h {m:02d}m" if h else f"{m}m {s % 60:02d}s"


def trim_memory():
    """Collect garbage and hand free memory back to the OS (Task Manager then shows a smaller working set)."""
    gc.collect()
    try:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes
            k = ctypes.windll.kernel32
            k.GetCurrentProcess.restype = wintypes.HANDLE
            k.SetProcessWorkingSetSize.argtypes = [wintypes.HANDLE, ctypes.c_size_t, ctypes.c_size_t]
            k.SetProcessWorkingSetSize(k.GetCurrentProcess(), ctypes.c_size_t(-1), ctypes.c_size_t(-1))
        elif sys.platform.startswith("linux"):
            import ctypes
            ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass


def run_yt_worker(mode, args, on_event, cancelled=lambda: False, timeout=None):
    """Run yt-dlp in a child process and pass its events to on_event. Stops it on cancel/timeout."""
    fd, out_path = tempfile.mkstemp(prefix="mypod_yt_", suffix=".jsonl")
    os.close(fd)
    base = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, str(Path(__file__).resolve())]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    proc = subprocess.Popen(base + ["--yt-worker", mode, out_path, json.dumps(args)],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=flags)
    pos, started = [0], time.time()

    def drain():
        with open(out_path, "rb") as f:
            f.seek(pos[0])
            chunk = f.read()
        end = chunk.rfind(b"\n")
        if end < 0:
            return
        pos[0] += end + 1
        for line in chunk[:end].split(b"\n"):
            try:
                on_event(json.loads(line.decode("utf-8")))
            except ValueError:
                pass

    try:
        while proc.poll() is None:
            if cancelled() or (timeout and time.time() - started > timeout):
                proc.terminate()
                try:
                    proc.wait(3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                return False
            drain()
            time.sleep(0.1)
        drain()
        return True
    finally:
        try:
            os.remove(out_path)
        except OSError:
            pass


def make_click():
    """A tiny wheel 'tick' as a QSoundEffect (None if it cannot be made)."""
    try:
        path = Path(tempfile.gettempdir()) / "quiet_player_click.wav"
        rate, n = 44100, int(44100 * 0.011)
        frames = bytearray()
        for i in range(n):
            env = (1 - i / n) ** 3
            v = (math.sin(2 * math.pi * 3000 * i / rate) * 0.6 + (random.random() * 2 - 1) * 0.4) * env
            frames += struct.pack("<h", int(v * 18000))
        with wave.open(str(path), "wb") as f:
            f.setnchannels(1); f.setsampwidth(2); f.setframerate(rate)
            f.writeframes(bytes(frames))
        fx = QSoundEffect()
        fx.setSource(QUrl.fromLocalFile(str(path)))
        fx.setVolume(0.35)
        return fx
    except Exception:
        return None


def collect(paths):
    out = []
    for p in map(Path, paths):
        if p.is_dir():
            out += sorted(f for f in p.rglob("*") if f.suffix.lower() in AUDIO_EXT)
        elif p.suffix.lower() in AUDIO_EXT:
            out.append(p)
    return out


class Track:
    __slots__ = ("path", "title", "artist", "album", "album_artist", "no")  # thousands of these: keep them lean

    def __init__(self, path):
        self.path = Path(path)
        self.title = self.path.stem.replace("_", " ")
        self.artist = "Unknown Artist"
        self.album = "Unknown Album"
        self.album_artist = None
        self.no = 0
        if not mutagen:
            return
        try:
            m = mutagen.File(str(self.path), easy=True)
            if not m:
                return
            g = lambda k: (m.get(k) or [None])[0]
            self.title = g("title") or self.title
            self.artist = g("artist") or self.artist
            self.album = g("album") or self.album
            self.album_artist = g("albumartist")
            try:
                self.no = int(str(g("tracknumber") or 0).split("/")[0])
            except ValueError:
                pass
        except Exception:
            pass
        self.album_artist = self.album_artist or self.artist
        for attr in ("artist", "album", "album_artist"):  # one shared copy of each repeated name
            v = getattr(self, attr)
            if isinstance(v, str):
                setattr(self, attr, sys.intern(v))

    _cover_cache = {}

    @staticmethod
    def shrink(data, side=320):
        """Album art as a small image. JPEGs decode already scaled down, so a 4000 px cover never
        becomes a 60 MB bitmap, and only the small version is kept."""
        try:
            buf = QBuffer()
            buf.setData(data)
            buf.open(QIODevice.OpenModeFlag.ReadOnly)
            rd = QImageReader(buf)
            sz = rd.size()
            if sz.isValid() and max(sz.width(), sz.height()) > side:
                rd.setScaledSize(sz.scaled(side, side, Qt.AspectRatioMode.KeepAspectRatio))
            elif sz.isValid() and len(data) <= 60000:
                return data  # already small
            img = rd.read()
            if img.isNull():
                return None
            out = QBuffer()
            out.open(QIODevice.OpenModeFlag.WriteOnly)
            img.save(out, "PNG" if img.hasAlphaChannel() else "JPEG", 88)
            return bytes(out.data())
        except Exception:
            return None

    def cover(self):
        """Embedded album art as raw bytes, or None (cached for recent tracks)."""
        key = str(self.path)
        if key in Track._cover_cache:
            return Track._cover_cache[key]
        data = self._read_cover()
        data = self.shrink(data) if data else None
        if len(Track._cover_cache) > 8:
            Track._cover_cache.pop(next(iter(Track._cover_cache)))
        Track._cover_cache[key] = data
        return data

    def _read_cover(self):
        if not mutagen:
            return None
        try:
            m = mutagen.File(str(self.path))
            if m is None:
                return None
            if getattr(m, "pictures", None):
                return m.pictures[0].data
            tags = m.tags
            if tags:
                for k in tags.keys():
                    if str(k).startswith("APIC"):
                        return tags[k].data
                if "covr" in tags:
                    return bytes(tags["covr"][0])
                # Ogg Vorbis / Opus: base64-encoded FLAC picture block
                from mutagen.flac import Picture
                for b64 in tags.get("metadata_block_picture") or []:
                    return Picture(base64.b64decode(b64)).data
        except Exception:
            pass
        return None


class Loader(QThread):
    """Runs a slow job (folder scan, tag reading) off the UI thread."""

    done = pyqtSignal(object)

    def __init__(self, work, parent=None):
        super().__init__(parent)
        self.work = work

    def run(self):
        try:
            res = self.work()
        except Exception:
            res = []
        self.done.emit(res)


class ElidedLabel(QLabel):
    """A one-line label that ends in "..." when its text does not fit."""

    def __init__(self, text=""):
        super().__init__(text)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def minimumSizeHint(self):
        return QSize(0, super().minimumSizeHint().height())

    def paintEvent(self, _):
        p = QPainter(self)
        p.setPen(self.palette().color(self.foregroundRole()))
        r = self.contentsRect()
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, r.width())
        p.drawText(r, self.alignment() | Qt.AlignmentFlag.AlignVCenter, text)


class SeekBar(QProgressBar):
    """Thin progress bar with a taller click target; click or drag to seek."""

    seek = pyqtSignal(float)  # fraction of the song, 0..1

    def __init__(self):
        super().__init__()
        self.setRange(0, 1000)
        self.setTextVisible(False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def sizeHint(self):
        return QSize(100, 14)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        track = QRectF(0.5, self.height() / 2 - 4, self.width() - 1, 8)
        g = QLinearGradient(0, track.top(), 0, track.bottom())
        g.setColorAt(0, QColor("#a9b57c")); g.setColorAt(1, QColor("#e8efc8"))
        p.setPen(QPen(QColor("#8a9660"), 1)); p.setBrush(g)
        p.drawRoundedRect(track, 4, 4)
        if self.value() > 0:
            fill = QRectF(track)
            fill.setWidth(max(8.0, track.width() * self.value() / self.maximum()))
            g = QLinearGradient(0, fill.top(), 0, fill.bottom())
            g.setColorAt(0, QColor(SEL_TOP)); g.setColorAt(1, QColor(SEL_BOT))
            p.setPen(QPen(QColor("#000000"), 1)); p.setBrush(g)
            p.drawRoundedRect(fill, 4, 4)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.seek.emit(max(0.0, min(1.0, e.position().x() / self.width())))

    def mouseMoveEvent(self, e):
        if e.buttons() & Qt.MouseButton.LeftButton:
            self.seek.emit(max(0.0, min(1.0, e.position().x() / self.width())))


class Wheel(QWidget):
    menu = pyqtSignal()
    nxt = pyqtSignal()
    prv = pyqtSignal()
    play = pyqtSignal()
    center = pyqtSignal()
    step = pyqtSignal(int)

    def __init__(self):
        super().__init__()
        self.setFixedSize(230, 230)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hub = 40
        self._drag = False
        self._moved = False
        self._hub_down = False

    def _polar(self, pos):
        dx, dy = pos.x() - self.width() / 2, pos.y() - self.height() / 2
        return math.hypot(dx, dy), math.atan2(dy, dx), dx, dy

    def mousePressEvent(self, e):
        dist, ang, *_ = self._polar(e.position())
        self._drag = dist > self.hub
        self._hub_down = not self._drag
        self.update()
        self._last, self._acc, self._moved = ang, 0.0, False

    def mouseMoveEvent(self, e):
        if not self._drag:
            return
        _, ang, *_ = self._polar(e.position())
        d = (ang - self._last + math.pi) % (2 * math.pi) - math.pi
        self._last = ang
        self._acc += d
        while abs(self._acc) > 0.38:
            self._moved = True
            s = 1 if self._acc > 0 else -1
            self.step.emit(s)
            self._acc -= s * 0.38

    def mouseReleaseEvent(self, e):
        self._hub_down = False
        self.update()
        if self._moved:
            return
        dist, _, dx, dy = self._polar(e.position())
        if dist <= self.hub:
            self.center.emit()
        elif abs(dy) > abs(dx):
            (self.menu if dy < 0 else self.play).emit()
        else:
            (self.nxt if dx > 0 else self.prv).emit()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx, cy = self.width() / 2, self.height() / 2
        p.setPen(Qt.PenStyle.NoPen)
        # machined-aluminium ring: conical sheen + soft radial highlight
        g = QConicalGradient(cx, cy, 35)
        for pos, col in ((0.0, "#f4f5f7"), (0.12, "#b9bec6"), (0.25, "#eef0f3"), (0.37, "#9ea4ad"),
                         (0.5, "#f6f7f9"), (0.62, "#b4b9c1"), (0.75, "#eceef1"), (0.87, "#a3a9b2"), (1.0, "#f4f5f7")):
            g.setColorAt(pos, QColor(col))
        p.setBrush(g)
        p.drawEllipse(QPointF(cx, cy), 113, 113)
        g = QRadialGradient(cx, cy - 40, 140)
        g.setColorAt(0, QColor(255, 255, 255, 110)); g.setColorAt(1, QColor(255, 255, 255, 0))
        p.setBrush(g)
        p.drawEllipse(QPointF(cx, cy), 113, 113)
        p.setPen(QPen(QColor("#8d939d"), 1.2)); p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, cy), 112.5, 112.5)
        p.setPen(QPen(QColor(255, 255, 255, 170), 1)); p.drawEllipse(QPointF(cx, cy), 110.5, 110.5)
        # hub: polished metal disc
        g = QConicalGradient(cx, cy, 60)
        cols = ("#cfd3d9", "#f8f9fa", "#aeb3bb", "#eef0f2", "#c4c8cf", "#f8f9fa", "#aeb3bb", "#cfd3d9")
        if self._hub_down:
            cols = ("#b9bec6", "#dfe2e6", "#9aa0a8", "#d6d9de", "#b0b5bc", "#dfe2e6", "#9aa0a8", "#b9bec6")
        for i, col in enumerate(cols):
            g.setColorAt(i / (len(cols) - 1), QColor(col))
        p.setPen(QPen(QColor("#858b95"), 1.5)); p.setBrush(g)
        p.drawEllipse(QPointF(cx, cy), self.hub, self.hub)
        p.setPen(QPen(QColor(255, 255, 255, 150), 1)); p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, cy), self.hub - 2, self.hub - 2)

        p.setPen(QColor(LABEL))
        f = QFont()
        f.setPixelSize(11)
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.5)
        p.setFont(f)
        p.drawText(QRectF(cx - 30, cy - 90, 60, 20), Qt.AlignmentFlag.AlignCenter, "MENU")

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(LABEL))

        def tri(x, y, s):
            p.drawPolygon(QPolygonF([QPointF(x, y - 7), QPointF(x, y + 7), QPointF(x + 9 * s, y)]))

        x, y = cx + 78, cy
        tri(x - 9, y, 1); tri(x, y, 1); p.drawRect(QRectF(x + 9, y - 7, 2, 14))
        x = cx - 78
        tri(x + 9, y, -1); tri(x, y, -1); p.drawRect(QRectF(x - 11, y - 7, 2, 14))
        x, y = cx, cy + 78
        tri(x - 12, y, 1)
        p.drawRect(QRectF(x + 2, y - 7, 3, 14)); p.drawRect(QRectF(x + 8, y - 7, 3, 14))


class StatusBar(QWidget):
    """iPod title bar: play/pause icon, centered title, small status text, battery."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(24)
        self.title, self.note, self.playing = "", "", 0  # playing: 0 none, 1 playing, 2 paused

    def setText(self, text):
        self.title = text
        self.update()

    def set_note(self, text):
        self.note = text
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        g = QLinearGradient(0, 0, 0, h)
        g.setColorAt(0, QColor("#f2f7d9")); g.setColorAt(0.5, QColor("#d4e0a2")); g.setColorAt(1, QColor("#b3c17b"))
        p.fillRect(self.rect(), g)
        p.setPen(QColor("#7d8b4f")); p.drawLine(0, h - 1, w, h - 1)

        ink, cy = QColor("#17191d"), h / 2
        p.setPen(Qt.PenStyle.NoPen); p.setBrush(ink)
        if self.playing == 1:
            p.drawPolygon(QPolygonF([QPointF(9, cy - 6), QPointF(9, cy + 6), QPointF(19, cy)]))
        elif self.playing == 2:
            p.drawRect(QRectF(9, cy - 6, 3.5, 12)); p.drawRect(QRectF(15, cy - 6, 3.5, 12))

        p.setPen(QPen(QColor("#4b5362"), 1)); p.setBrush(Qt.BrushStyle.NoBrush)   # battery
        p.drawRoundedRect(QRectF(w - 31.5, cy - 5.5, 21, 11), 2, 2)
        p.setPen(Qt.PenStyle.NoPen); p.setBrush(QColor("#4b5362"))
        p.drawRect(QRectF(w - 10, cy - 2.5, 2.5, 5))
        g = QLinearGradient(0, cy - 4, 0, cy + 4)
        g.setColorAt(0, QColor("#9be37a")); g.setColorAt(1, QColor("#3aa12c"))
        p.setBrush(g)
        p.drawRoundedRect(QRectF(w - 29.5, cy - 3.5, 17, 7), 1, 1)

        f = QFont(self.font()); f.setPixelSize(10); p.setFont(f)
        left, right = 36, w - 40
        if self.note:
            fm = p.fontMetrics()
            nw = min(fm.horizontalAdvance(self.note) + 3, 120)
            p.setPen(QColor("#2b303a"))
            p.drawText(QRectF(right - nw, 0, nw, h), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                       fm.elidedText(self.note, Qt.TextElideMode.ElideRight, nw))
            right -= nw + 6
        f.setPixelSize(13); p.setFont(f)
        rect = QRectF(left, 0, max(0, right - left), h)
        p.setPen(ink)
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter,
                   p.fontMetrics().elidedText(self.title, Qt.TextElideMode.ElideRight, int(rect.width())))


class RowDelegate(QStyledItemDelegate):
    """Menu rows: black gradient selection, chevron on submenus, play mark on the current song."""

    ROW = 26

    def sizeHint(self, option, index):
        return QSize(option.rect.width(), self.ROW)

    def paint(self, p, opt, idx):
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = opt.rect
        sel = bool(opt.state & QStyle.StateFlag.State_Selected)
        if sel:
            g = QLinearGradient(0, r.top(), 0, r.bottom())
            g.setColorAt(0, QColor(SEL_TOP)); g.setColorAt(1, QColor(SEL_BOT))
            p.fillRect(r, g)
        ink = QColor("#ffffff" if sel else SCREEN_INK)
        right, cy = r.right() - 8, r.center().y()
        if idx.data(NAV_ROLE):
            p.setPen(QPen(ink, 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPolyline(QPolygonF([QPointF(right - 5, cy - 5), QPointF(right, cy), QPointF(right - 5, cy + 5)]))
            right -= 16
        elif idx.data(PLAY_ROLE):
            p.setPen(Qt.PenStyle.NoPen); p.setBrush(ink)
            p.drawPolygon(QPolygonF([QPointF(right - 8, cy - 5), QPointF(right - 8, cy + 5), QPointF(right, cy)]))
            right -= 18
        p.setFont(opt.font)
        p.setPen(ink)
        text = QRect(r.left() + 10, r.top(), max(0, right - r.left() - 14), r.height())
        p.drawText(text, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   opt.fontMetrics.elidedText(idx.data(Qt.ItemDataRole.DisplayRole) or "",
                                              Qt.TextElideMode.ElideRight, text.width()))
        p.restore()


_STAMP = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")


def parse_lyrics(text):
    """(lines, synced) from LRC or plain text. lines = [(ms or None, text)]. None when empty."""
    timed, plain, offset = [], [], 0
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.strip()
        m = re.match(r"\[offset:\s*([+-]?\d+)\]", line, re.I)
        if m:
            offset = int(m.group(1))
            continue
        if re.match(r"\[[A-Za-z]{2,}:.*\]$", line):  # [ar:..] [ti:..] and other LRC tags
            continue
        stamps, at = [], 0
        while True:
            mm = _STAMP.match(line, at)
            if not mm:
                break
            stamps.append(int(mm.group(1)) * 60000 + int(mm.group(2)) * 1000
                          + int((mm.group(3) or "0").ljust(3, "0")[:3]))
            at = mm.end()
        body = re.sub(r"<\d+:\d+(?:\.\d+)?>", "", line[at:]).strip()  # drop word-by-word stamps
        for t in stamps:
            timed.append((max(0, t - offset), body))
        plain.append((None, line))
    if timed:
        return sorted(timed, key=lambda x: x[0]), True
    while plain and not plain[0][1]:
        plain.pop(0)
    while plain and not plain[-1][1]:
        plain.pop()
    return (plain, False) if plain else None


def embedded_lyrics(path):
    """Lyrics stored inside the file's tags (ID3 USLT, MP4 lyr, Vorbis LYRICS), or None."""
    if not mutagen:
        return None
    try:
        m = mutagen.File(str(path))
        tags = m.tags if m is not None else None
        if not tags:
            return None
        for k in list(tags.keys()):
            if str(k).startswith("USLT"):
                return str(tags[k].text)
    except Exception:
        return None
    for key in ("lyrics", "unsyncedlyrics", "\xa9lyr"):  # Vorbis/FLAC/Opus, then MP4
        try:  # each lookup on its own: Vorbis rejects the MP4 key as invalid
            v = tags.get(key)
            if v:
                return str(v[0])
        except Exception:
            continue
    return None


def find_lyrics(path):
    """Lyrics for a song file: a .lrc/.txt next to it, else the embedded tag. (lines, synced) or None."""
    for ext in (".lrc", ".LRC", ".txt"):
        f = path.with_suffix(ext)
        try:
            if f.is_file():
                raw = f.read_bytes()
                try:
                    text = raw.decode("utf-8-sig")
                except UnicodeDecodeError:
                    text = raw.decode("latin-1")
                got = parse_lyrics(text)
                if got:
                    return got
        except OSError:
            pass
    text = embedded_lyrics(path)
    return parse_lyrics(text) if text and text.strip() else None


class LyricsView(QWidget):
    """Scrolling lyrics: the current line is dark and centred (synced), or the text drifts with progress (plain)."""

    clicked = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(60)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.lines, self.times, self.synced, self.note = [], [], False, ""
        self.pos = self.dur = 0
        self.delay = 0         # ms the lyrics are held back (negative = shown early)
        self.active, self.scroll = -1, 0.0
        self._blocks, self._width = [], -1

    def set_lines(self, lines, synced, note=""):
        self.lines, self.synced, self.note = list(lines), synced, note
        self.times = [t for t, _ in self.lines] if synced else []
        self._width, self.pos, self.active, self.scroll = -1, 0, -1, 0.0
        self.update()

    def set_pos(self, pos, dur):
        self.pos, self.dur = pos, dur
        if self.synced:
            self.active = bisect_right(self.times, pos - self.delay) - 1
        if self.lines and self.isVisible():
            self.ease()
            self.update()

    def _font(self):
        f = QFont(self.font())
        f.setPixelSize(12)
        return f

    def _layout(self):
        """Word-wrap every lyric line to the current width: [(top, rows)], total height."""
        w = max(40, self.width() - 20)
        if w == self._width and self._blocks:
            return self._blocks
        fm = QFontMetrics(self._font())
        blocks, y, gap = [], 0, 5
        for _, text in self.lines:
            rows, cur = [], ""
            for word in text.split():
                t = f"{cur} {word}".strip()
                if cur and fm.horizontalAdvance(t) > w:
                    rows.append(cur)
                    cur = word
                else:
                    cur = t
            rows.append(cur)
            blocks.append((y, rows))
            y += len(rows) * fm.lineSpacing() + gap
        self._width, self._blocks, self._total = w, blocks, y
        return blocks

    def target(self):
        blocks = self._layout()
        lh = QFontMetrics(self._font()).lineSpacing()
        if self.synced:
            i = max(0, self.active)
            top, rows = blocks[i]
            return top + len(rows) * lh / 2
        frac = min(1.0, self.pos / self.dur) if self.dur else 0.0
        return frac * self._total

    def ease(self):
        if not self.lines:
            return
        t = self.target()
        far = abs(t - self.scroll) > self.height()
        self.scroll = t if far else self.scroll + (t - self.scroll) * 0.35

    def resizeEvent(self, e):
        self._width = -1
        super().resizeEvent(e)

    def mousePressEvent(self, e):
        self.clicked.emit()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setFont(self._font())
        if not self.lines:
            p.setPen(QColor(SCREEN_MUTE))
            p.drawText(QRectF(self.rect()).adjusted(10, 0, -10, 0),
                       Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.note)
            return
        blocks = self._layout()
        lh = p.fontMetrics().lineSpacing()
        base = self.height() / 2 - self.scroll
        for i, (top, rows) in enumerate(blocks):
            y = base + top
            if y > self.height() or y + len(rows) * lh < 0:
                continue
            on = self.synced and i == self.active
            p.setPen(QColor(SCREEN_INK if on or not self.synced else "#8c9866"))
            for k, row in enumerate(rows):
                p.drawText(QRectF(10, y + k * lh, self.width() - 20, lh), Qt.AlignmentFlag.AlignCenter, row)


class LyricsFetcher(QThread):
    """Looks a song up on lrclib.net (free, no key). Emits the lyrics text, synced when available."""
    found = pyqtSignal(str)
    failed = pyqtSignal(str)
    API = "https://lrclib.net/api"

    def __init__(self, artist, title, album, secs, parent=None):
        super().__init__(parent)
        self.artist = "" if artist == "Unknown Artist" else artist
        self.title, self.album, self.secs = title, album, secs

    def get(self, path, **params):
        url = f"{self.API}/{path}?" + urllib.parse.urlencode({k: v for k, v in params.items() if v})
        req = urllib.request.Request(url, headers={"User-Agent": "MyPod/1.0 (personal music player)"})
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code < 500:  # not found / bad request: just no match
                return None
            raise

    def pick(self, results):
        """Best result: has lyrics, synced first, closest length (and within 15 s when we know ours)."""
        ok = [r for r in results or [] if r.get("syncedLyrics") or r.get("plainLyrics")]
        if self.secs:
            ok = [r for r in ok if abs((r.get("duration") or 0) - self.secs) <= 15]
        return min(ok, key=lambda r: (0 if r.get("syncedLyrics") else 1,
                                      abs((r.get("duration") or 0) - self.secs))) if ok else None

    def lookup(self):
        t = self.title
        clean = re.sub(r"\s*[\(\[].*?[\)\]]", "", t).strip() or t   # "Song (Official Video)" -> "Song"
        if self.artist:
            hit = self.pick([self.get("get", artist_name=self.artist, track_name=t,
                                      album_name=self.album, duration=self.secs) or {}])
            if hit:
                return hit
        tries = []
        if self.artist:
            tries.append({"artist_name": self.artist, "track_name": clean})
        tries.append({"q": f"{self.artist} {clean}".strip()})
        if " - " in clean:  # uploads titled "Artist - Song"
            a, b = clean.split(" - ", 1)
            tries.append({"artist_name": a.strip(), "track_name": b.strip()})
            tries.append({"q": f"{a} {b}"})
        for params in tries:
            hit = self.pick(self.get("search", **params))
            if hit:
                return hit
        return None

    def run(self):
        try:
            hit = self.lookup()
        except Exception as e:
            self.failed.emit(f"Couldn't reach the lyrics service ({type(e).__name__}).")
            return
        text = hit and (hit.get("syncedLyrics") or hit.get("plainLyrics"))
        if text:
            self.found.emit(text)
        else:
            self.failed.emit("No lyrics found.")


class SearchJob(QThread):
    """Looks a song name up on YouTube and returns the top results to pick from."""
    found = pyqtSignal(list)   # [(video id, title, channel, seconds or 0), ...]
    failed = pyqtSignal(str)

    def __init__(self, query, parent=None):
        super().__init__(parent)
        self.query, self.cancelled = query, False

    def run(self):
        got = {}
        run_yt_worker("search", {"query": self.query},
                      lambda ev: got.update(ev) if ev.get("t") in ("found", "error") else None,
                      lambda: self.cancelled, timeout=60)
        if got.get("t") == "found":
            self.found.emit([tuple(h) for h in got["hits"]])
        else:
            self.failed.emit(got.get("msg") or "Search failed.")


class Downloader(QThread):
    """Downloads one song's audio with yt-dlp, tags it, and reports progress."""
    progress = pyqtSignal(int, str)   # percent (-1 = unknown), status text
    done = pyqtSignal(str, str)       # file path, title
    failed = pyqtSignal(str)          # message ("cancelled" when the user stopped it)

    def __init__(self, query, folder, parent=None):
        super().__init__(parent)
        self.query, self.folder, self.cancelled = query, Path(folder), False

    def run(self):
        if not any(shutil.which(x) for x in ("deno", "node", "qjs", "quickjs")):
            self.failed.emit("YouTube needs a JavaScript runtime.\n\nInstall Deno (deno.com) or "
                             "Node.js 20+, then restart MyPod.")
            return
        got = {}
        self.progress.emit(-1, "Looking up...")

        def on_event(ev):
            kind = ev.get("t")
            if kind == "progress":
                self.progress.emit(ev["pct"], ev["text"])
            elif kind in ("done", "error"):
                got.update(ev)

        run_yt_worker("download", {"query": self.query, "folder": str(self.folder)}, on_event,
                      lambda: self.cancelled)
        if self.cancelled:
            self.failed.emit("cancelled")
        elif got.get("t") == "done":
            path, info = Path(got["path"]), got["info"]
            self.progress.emit(100, "Tagging...")
            try:
                self.tag(path, info)
            except Exception:
                pass  # untagged is fine: the title comes from the file name
            self.done.emit(str(path), info.get("track") or info.get("title") or path.stem)
        else:
            msg = got.get("msg") or "The download stopped unexpectedly."
            if "JavaScript" in msg or "n challenge" in msg or "Signature" in msg:
                msg += "\n\nUpdate yt-dlp and make sure Deno or Node.js is installed."
            self.failed.emit(msg)

    @staticmethod
    def cover(info):
        """Square JPEG of the video thumbnail, or None."""
        urls = [info.get("thumbnail")] + [t.get("url") for t in reversed(info.get("thumbnails") or [])]
        for url in [u for u in urls if u][:3]:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=8) as r:
                    img = QImage.fromData(r.read())
                if img.isNull():
                    continue
                side = min(img.width(), img.height())  # video thumbnails are 16:9: crop the middle
                img = img.copy((img.width() - side) // 2, (img.height() - side) // 2, side, side)
                buf = QBuffer()
                buf.open(QIODevice.OpenModeFlag.WriteOnly)
                img.save(buf, "JPEG", 90)
                return bytes(buf.data())
            except Exception:
                continue
        return None

    def tag(self, path, info):
        if path.suffix.lower() not in (".m4a", ".mp4"):
            return
        from mutagen.mp4 import MP4, MP4Cover
        m = MP4(str(path))
        m["\xa9nam"] = [info.get("track") or info.get("title") or path.stem]
        artist = info.get("artist") or info.get("creator") or info.get("uploader") or ""
        artist = re.sub(r"\s*-\s*Topic$", "", artist)  # YouTube's auto-generated music channels
        if artist:
            m["\xa9ART"] = [artist]
        if info.get("album"):
            m["\xa9alb"] = [info["album"]]
        art = self.cover(info)
        if art:
            m["covr"] = [MP4Cover(art, imageformat=MP4Cover.FORMAT_JPEG)]
        m.save()


class Player(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("MyPod")
        self.setFixedSize(330, 620)
        self.setAcceptDrops(True)
        # frameless + transparent so the case itself can have big rounded corners
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        self.lib = []          # every track in the library
        self.queue = []        # what is currently playing through
        self.qi = -1
        self.shuffle = False
        self.repeat = 0        # 0 = off, 1 = all, 2 = one
        self.history = []      # shuffle: tracks already left, for Prev
        self.bag = None        # shuffle: tracks not yet played this round
        self.want_play = False
        self.fail_streak = 0
        self.pages = []        # menu navigation stack
        self.rows = []
        self.pending_pos = 0
        self.clicks = True     # wheel tick sound
        self.sleep_at = 0      # monotonic deadline for the sleep timer, 0 = off
        self.jobs = []         # queued background loads: (work, then)
        self.worker = None     # the running Loader, if any
        self.then = None
        self.restoring = False # saved state not applied yet: do not overwrite it
        self.playlists = {}    # name -> list of song paths (as strings), in order
        self.fx, self.fx_tried = None, False   # the tick sound is made on first use
        self.dl = None         # running Downloader
        self.dl_cur = None     # the queue entry it is working on
        self.dl_queue = []     # songs waiting their turn: {"query", "vid", "title"}
        self.dl_state = {}     # video id -> "Queued" / "42%" / "Saved" / "Failed" (shown on the results list)
        self.dl_errors = []    # failures to report once the queue is done
        self.dl_text = ""      # what the download strip says right now
        self.srch = None       # running SearchJob
        self.lyr_on = False    # lyrics shown instead of the album art
        self.lyr_job = None    # running LyricsFetcher
        self.lyr_for = None    # the song that fetch is for
        self.dl_folder = Path.home() / "Music" / "MyPod"
        self.lyr_delays = {}   # song path -> lyrics delay in ms (+ later, - earlier)
        self.stats = {}        # song path -> {"plays": n, "ms": time listened, "last": last played}
        self.daily = {}        # "YYYY-MM-DD" -> ms listened that day
        self.last_pos = None   # previous position, to measure real listening time
        self.load_ms = 0       # time listened to the current load of the song
        self.counted = False   # this load already counted as a play

        self.audio = QAudioOutput()
        self.audio.setVolume(0.8)
        self.player = QMediaPlayer()
        self.player.setAudioOutput(self.audio)
        self.player.positionChanged.connect(self.on_position)
        self.player.durationChanged.connect(lambda _: self.on_position(self.player.position()))
        self.player.playbackStateChanged.connect(self.on_state)
        self.player.mediaStatusChanged.connect(self.on_status)
        self.player.errorOccurred.connect(self.on_error)

        self.build()
        self.keys()
        self.push("MyPod", self.home_rows)
        self.restore()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.autosave)
        self.timer.start(10000)
        self.note_timer = QTimer(self)       # puts the status note back after a volume flash
        self.note_timer.setSingleShot(True)
        self.note_timer.timeout.connect(self.on_state)
        self.sleep_timer = QTimer(self)
        self.sleep_timer.timeout.connect(self.check_sleep)
        self.sleep_timer.start(1000)

    def _metal(self, w, h):
        """Brushed-aluminium case: banded sheen, fine horizontal grain, bevelled edge."""
        pm = QPixmap(w, h)
        q = QPainter(pm)
        g = QLinearGradient(0, 0, w, h * 0.55)
        for pos, col in ((0.0, "#f3f4f6"), (0.18, "#d5d8dd"), (0.34, "#f1f2f4"), (0.52, "#c3c7ce"),
                         (0.68, "#e9ebee"), (0.84, "#cfd2d8"), (1.0, "#b9bdc5")):
            g.setColorAt(pos, QColor(col))
        q.fillRect(0, 0, w, h, g)
        rng = random.Random(7)                      # brushed grain: thin 1px streaks
        for y in range(h):
            a = rng.randint(0, 26)
            q.setPen(QColor(255, 255, 255, a) if rng.random() < 0.5 else QColor(40, 45, 55, a // 2))
            x0 = rng.randint(-w // 4, w // 3)
            q.drawLine(x0, y, x0 + rng.randint(w // 2, w), y)
        g = QLinearGradient(0, 0, 0, h)             # gentle vertical shading over the grain
        g.setColorAt(0, QColor(255, 255, 255, 70)); g.setColorAt(0.5, QColor(255, 255, 255, 0))
        g.setColorAt(1, QColor(0, 0, 0, 38))
        q.fillRect(0, 0, w, h, g)
        q.setPen(QColor(255, 255, 255, 230)); q.drawLine(0, 0, w, 0); q.drawLine(0, 0, 0, h)
        q.setPen(QColor(90, 96, 108, 160)); q.drawLine(0, h - 1, w, h - 1); q.drawLine(w - 1, 0, w - 1, h)
        q.end()
        return pm

    def paintEvent(self, _):
        size = self.size()
        if getattr(self, "_metal_size", None) != size:
            self._metal_pm, self._metal_size = self._metal(size.width(), size.height()), size
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(Qt.PenStyle.NoPen); p.setBrush(QBrush(self._metal_pm))
        p.drawRoundedRect(r, CORNER, CORNER)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(110, 116, 128, 210), 1)); p.drawRoundedRect(r, CORNER, CORNER)
        p.setPen(QPen(QColor(255, 255, 255, 190), 1)); p.drawRoundedRect(r.adjusted(1, 1, -1, -1), CORNER - 1, CORNER - 1)
        for cx, kind in self._dots():                     # window buttons: minimise, close
            g = QRadialGradient(cx, 13, 8)
            g.setColorAt(0, QColor("#ffffff")); g.setColorAt(1, QColor("#aeb3bb"))
            p.setPen(QPen(QColor("#7d838d"), 1)); p.setBrush(g)
            p.drawEllipse(QPointF(cx, 14), 6, 6)
            p.setPen(QPen(QColor("#2a2d33"), 1.4))
            if kind == "min":
                p.drawLine(QPointF(cx - 2.5, 14), QPointF(cx + 2.5, 14))
            else:
                p.drawLine(QPointF(cx - 2.2, 11.8), QPointF(cx + 2.2, 16.2))
                p.drawLine(QPointF(cx - 2.2, 16.2), QPointF(cx + 2.2, 11.8))

    def _dots(self):
        return ((self.width() - 44, "min"), (self.width() - 24, "close"))

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            pos = e.position()
            for cx, kind in self._dots():
                if abs(pos.x() - cx) <= 8 and abs(pos.y() - 14) <= 8:
                    self.showMinimized() if kind == "min" else self.close()
                    return
            if self.windowHandle():
                self.windowHandle().startSystemMove()    # drag the player by its case
        super().mousePressEvent(e)

    # ---------- layout ----------
    def build(self):
        self.setStyleSheet(f"""
            QWidget {{ background:{BODY}; color:{INK}; font-size:14px;
                       font-family:"{QApplication.font().family()}"; }}
            QFrame#screen {{ background:{SCREEN}; border:3px solid #050506; border-radius:4px; }}
            QFrame#screen QWidget {{ background:{SCREEN}; color:{SCREEN_INK}; }}
            QLabel#mute {{ color:{SCREEN_MUTE}; font-size:12px; }}
            QLabel#title {{ font-size:17px; }}
            QLabel#artist {{ font-size:13px; }}
            QFrame#screen QLineEdit#search {{ background:#f7fae8; border:1px solid {LINE}; border-radius:4px;
                                             padding:4px 8px; margin:6px 8px;
                                             selection-background-color:{ACCENT}; selection-color:#fff; }}
            QListWidget {{ border:0; outline:0; }}
            QScrollBar:vertical {{ width:10px; margin:0; background:#cdd8a2; border-left:1px solid #b2be85; }}
            QScrollBar::handle:vertical {{ min-height:24px; margin:2px 1px; border-radius:3px;
                background:qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #b3c086, stop:1 #7e8b55); }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height:0; }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background:transparent; }}
            QProgressBar {{ background:#c8d39b; border:1px solid #8a9660; border-radius:4px;
                            max-height:8px; min-height:8px; }}
            QFrame#screen QProgressBar {{ background:#c8d39b; }}
            QFrame#screen QProgressBar#seek {{ background:transparent; border:0; max-height:14px; min-height:14px; }}
            QFrame#screen QFrame#dlbox {{ background:#d0dba5; border-top:1px solid {LINE}; }}
            QFrame#screen QLabel#dllabel {{ background:transparent; color:{SCREEN_MUTE}; font-size:11px; }}
            QFrame#screen QProgressBar#dl {{ background:#bcc88f; border:1px solid #8a9660; border-radius:5px;
                                            max-height:10px; min-height:10px; }}
            QProgressBar#dl::chunk {{ border-radius:4px;
                background:qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 {SEL_TOP}, stop:1 {SEL_BOT}); }}
            QProgressBar#vol::chunk {{ border-radius:3px;
                background:qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #8f9c63, stop:1 #566339); }}
        """)
        root = QVBoxLayout(self)
        root.setContentsMargins(30, 30, 30, 28)

        screen = QFrame(); screen.setObjectName("screen")
        sv = QVBoxLayout(screen); sv.setContentsMargins(0, 0, 0, 0); sv.setSpacing(0)
        self.head = StatusBar()
        sv.addWidget(self.head)

        self.search = QLineEdit(); self.search.setObjectName("search")
        self.search.setPlaceholderText("Song, artist or album")
        self.search.textChanged.connect(self.on_search)
        self.search.hide()
        sv.addWidget(self.search)

        self.stack = QStackedWidget()
        self.list = QListWidget()
        self.list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.list.setUniformItemSizes(True)
        self.list.setItemDelegate(RowDelegate(self.list))
        self.list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.list.itemClicked.connect(lambda _: self.select())
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self.song_menu)
        self.stack.addWidget(self.list)

        np = QWidget(); nv = QVBoxLayout(np); nv.setContentsMargins(14, 12, 14, 10); nv.setSpacing(2)
        self.art = QLabel(); self.art.setFixedSize(ART, ART)
        self.art.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title = ElidedLabel("Nothing playing"); self.title.setObjectName("title")
        self.artist = ElidedLabel(); self.artist.setObjectName("artist")
        self.album = ElidedLabel(); self.album.setObjectName("mute")
        for l in (self.title, self.artist, self.album):
            l.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.bar = SeekBar(); self.bar.setObjectName("seek"); self.bar.seek.connect(self.seek_to)
        tm = QHBoxLayout()
        self.t_cur, self.t_dur, self.t_n = QLabel("0:00"), QLabel("0:00"), QLabel("")
        for l in (self.t_cur, self.t_dur, self.t_n): l.setObjectName("mute")
        tm.addWidget(self.t_cur); tm.addStretch(); tm.addWidget(self.t_n); tm.addStretch(); tm.addWidget(self.t_dur)
        self.vol = QProgressBar(); self.vol.setObjectName("vol"); self.vol.setRange(0, 100)
        self.vol.setValue(80); self.vol.setTextVisible(False)
        self.art.setCursor(Qt.CursorShape.PointingHandCursor)
        self.art.mousePressEvent = lambda e: self.toggle_lyrics()   # click the art for lyrics
        self.lyrics = LyricsView(); self.lyrics.clicked.connect(self.toggle_lyrics); self.lyrics.hide()
        nv.addWidget(self.art, alignment=Qt.AlignmentFlag.AlignHCenter)
        nv.addWidget(self.lyrics, 1)
        nv.addSpacing(8)
        nv.addWidget(self.title); nv.addWidget(self.artist); nv.addWidget(self.album)
        nv.addStretch()
        nv.addWidget(self.bar); nv.addLayout(tm)
        nv.addSpacing(6); nv.addWidget(self.vol)
        self.stack.addWidget(np)
        self.set_cover(None)
        sv.addWidget(self.stack, 1)

        self.dl_box = QFrame(); self.dl_box.setObjectName("dlbox")   # download progress strip
        dv = QVBoxLayout(self.dl_box); dv.setContentsMargins(10, 5, 10, 7); dv.setSpacing(4)
        self.dl_label = QLabel(); self.dl_label.setObjectName("dllabel")
        self.dl_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.dl_bar = QProgressBar(); self.dl_bar.setObjectName("dl")
        self.dl_bar.setRange(0, 100); self.dl_bar.setTextVisible(False)
        dv.addWidget(self.dl_label); dv.addWidget(self.dl_bar)
        self.dl_box.hide()
        sv.addWidget(self.dl_box)
        root.addWidget(screen, 1)
        root.addSpacing(26)

        w = Wheel()
        w.menu.connect(self.back); w.nxt.connect(lambda: self.next(False))
        w.prv.connect(self.prev); w.play.connect(self.toggle)
        w.center.connect(self.select); w.step.connect(self.step)
        root.addWidget(w, alignment=Qt.AlignmentFlag.AlignHCenter)

    def keys(self):
        def k(seq, fn): QShortcut(QKeySequence(seq), self, activated=fn)
        k("Space", self.toggle); k("Return", self.select); k("Escape", self.back)
        k("M", self.back); k("N", lambda: self.next(False)); k("P", self.prev)
        k("Up", lambda: self.step(-1)); k("Down", lambda: self.step(1))
        k("Right", lambda: self.player.setPosition(self.player.position() + 5000))
        k("Left", lambda: self.player.setPosition(max(0, self.player.position() - 5000)))
        k("Ctrl+W", self.close); k("Ctrl+Q", self.close)
        k("S", self.flip_shuffle); k("R", self.flip_repeat); k("Ctrl+O", self.pick_files)
        k("Ctrl+Shift+O", self.pick_folder)
        k("Delete", self.remove_selected); k("Backspace", self.remove_selected)
        k("Q", lambda: self.push("Up Next", self.queue_rows)); k("Ctrl+F", self.open_search); k("/", self.open_search)
        for seq in ("+", "=", "Ctrl+Up", "Volume Up"):
            k(seq, lambda: self.vol_step(1))
        for seq in ("-", "Ctrl+Down", "Volume Down"):
            k(seq, lambda: self.vol_step(-1))
        k("Ctrl+D", self.download_prompt); k("E", self.edit_selected)
        k("L", self.toggle_lyrics); k("F", self.fetch_lyrics); k("Ctrl+L", self.add_lyrics_file)
        k("]", lambda: self.adjust_lyrics_delay(100)); k("[", lambda: self.adjust_lyrics_delay(-100))
        k("Ctrl+]", lambda: self.adjust_lyrics_delay(500)); k("Ctrl+[", lambda: self.adjust_lyrics_delay(-500))
        k("\\", lambda: self.adjust_lyrics_delay(0))
        k("0", self.toggle_mute); k("Volume Mute", self.toggle_mute)

    # ---------- menus ----------
    @property
    def cur(self):
        return self.queue[self.qi] if 0 <= self.qi < len(self.queue) else None

    def push(self, title, build, search=False, kind=None, name=None):
        if self.pages:
            self.pages[-1]["sel"] = self.list.currentRow()
        self.pages.append({"title": title, "build": build, "sel": 0, "search": search,
                           "kind": kind, "name": name})
        self.stack.setCurrentIndex(0)
        self.render()

    def render(self):
        pg = self.pages[-1]
        self.rows = pg["build"]() or [("Nothing here yet", lambda: None, None)]
        self.list.clear()
        for row in self.rows:
            it = QListWidgetItem(row[0])
            it.setData(NAV_ROLE, len(row) > 3 and bool(row[3]))   # 4th item: opens a submenu
            it.setData(PLAY_ROLE, row[2] is not None and row[2] is self.cur)
            self.list.addItem(it)
        self.list.setCurrentRow(max(0, min(pg["sel"], len(self.rows) - 1)))
        if self.stack.currentIndex() == 0:  # do not clobber "Now Playing"
            self.head.setText(pg["title"])
        self.sync_search()

    def sync_search(self):
        """Show the search field, and give it the keyboard, only on the search list."""
        on = self.stack.currentIndex() == 0 and bool(self.pages) and self.pages[-1]["search"]
        self.search.setVisible(on)
        if on:
            self.search.setFocus()
        else:
            self.search.clearFocus()

    def open_search(self):
        self.stack.setCurrentIndex(0)
        if self.pages[-1]["search"]:
            self.render()
        else:
            self.search.blockSignals(True)
            self.search.clear()
            self.search.blockSignals(False)
            self.push("Search", self.search_rows, search=True)

    def on_search(self, _):
        if self.pages[-1]["search"]:
            self.pages[-1]["sel"] = 0
            self.render()

    def search_rows(self):
        words = self.search.text().casefold().split()
        if not words:
            return [("Type to search", lambda: None, None)]
        hits = [t for t in self.lib
                if all(w in f"{t.title} {t.artist} {t.album}".casefold() for w in words)]
        hits.sort(key=lambda t: t.title.lower())
        return self.song_rows(hits) or [("No matches", lambda: None, None)]

    def back(self):
        if self.stack.currentIndex() == 1:
            self.stack.setCurrentIndex(0)
            self.head.setText(self.pages[-1]["title"])
            self.sync_search()
        elif len(self.pages) > 1:
            self.pages.pop()
            self.render()

    def home_rows(self):
        return [
            ("Music", lambda: self.push("Music", self.music_rows), None, True),
            ("Now Playing", self.show_now, None, True),
            ("Up Next", lambda: self.push("Up Next", self.queue_rows), None, True),
            ("Shuffle Songs", self.shuffle_all, None),
            ("Search", self.open_search, None, True),
            ("Add Files...", self.pick_files, None),
            ("Add Folder...", self.pick_folder, None),
            ("Cancel Download", self.dl_cancel, None) if self.dl else ("Download Song...", self.download_prompt, None),
            ("Settings", lambda: self.push("Settings", self.settings_rows), None, True),
        ]

    def music_rows(self):
        return [
            ("Playlists", lambda: self.push("Playlists", self.playlists_rows, kind="playlists"), None, True),
            ("Artists", lambda: self.push("Artists", lambda: self.group_rows("artist")), None, True),
            ("Albums", lambda: self.push("Albums", lambda: self.group_rows("album")), None, True),
            ("Songs", lambda: self.push("Songs", lambda: self.song_rows(
                sorted(self.lib, key=lambda t: t.title.lower()))), None, True),
            ("Recently Added", lambda: self.push("Recently Added", lambda: self.song_rows(
                self.lib[::-1][:50])), None, True),
            ("Recently Played", lambda: self.push("Recently Played", self.recent_rows), None, True),
            ("Most Played", lambda: self.push("Most Played", self.most_played_rows), None, True),
            ("Listening Time", lambda: self.push("Listening Time", self.stats_rows, kind="stats"), None, True),
        ]

    def group_rows(self, field):
        groups = {}
        for t in self.lib:
            key = (t.album, t.album_artist) if field == "album" else (t.artist,)
            groups.setdefault(key, []).append(t)
        counts = {}
        for k in groups:
            counts[k[0]] = counts.get(k[0], 0) + 1
        rows = []
        for key in sorted(groups, key=lambda k: tuple(x.lower() for x in k)):
            ts = sorted(groups[key], key=lambda t: (t.album.lower(), t.no, t.title.lower()))
            name = key[0]
            label = f"{name} ({key[1]})" if len(key) > 1 and counts[name] > 1 else name
            rows.append((label, lambda n=name, ts=ts: self.push(n, lambda: self.song_rows(ts)), None, True))
        return rows

    def playlists_rows(self):
        rows = [("New Playlist...", self.new_playlist, None)]
        for n, paths in self.playlists.items():
            rows.append((f"{n} ({len(paths)})",
                         lambda n=n: self.push(n, lambda: self.playlist_rows(n), kind="playlist", name=n),
                         None, True))
        return rows

    def playlist_rows(self, name):
        by_path = {str(t.path): t for t in self.lib}
        tracks = [by_path[p] for p in self.playlists.get(name, []) if p in by_path]
        return self.song_rows(tracks)

    def new_playlist(self):
        name, ok = QInputDialog.getText(self, "New Playlist", "Name:")
        name = name.strip()
        if not ok or not name:
            return None
        self.playlists.setdefault(name, [])
        self.save()
        self.render()
        return name

    def rename_playlist(self, old):
        name, ok = QInputDialog.getText(self, "Rename Playlist", "Name:", text=old)
        name = name.strip()
        if not ok or not name or name == old or name in self.playlists:
            return
        self.playlists = {(name if k == old else k): v for k, v in self.playlists.items()}
        self.save()
        self.render()

    def delete_playlist(self, name):
        if QMessageBox.question(self, "Delete Playlist", f"Delete \"{name}\"? Your songs stay in the library."
                                ) != QMessageBox.StandardButton.Yes:
            return
        self.playlists.pop(name, None)
        self.pages[-1]["sel"] = max(0, self.list.currentRow() - 1)
        self.save()
        self.render()

    def add_to_playlist(self, name, track):
        paths = self.playlists.setdefault(name, [])
        key = str(track.path)
        if key not in paths:
            paths.append(key)
            self.save()
        self.head.set_note(f"Added to {name}"[:30])
        QTimer.singleShot(1500, self.on_state)

    def playlist_remove(self, name, track):
        paths = self.playlists.get(name, [])
        key = str(track.path)
        if key in paths:
            paths.remove(key)
            self.save()
            self.render()

    def song_rows(self, tracks, label=None):
        have = set(self.lib)
        tracks = [t for t in tracks if t in have]  # an open page may list removed songs
        return [(label(t) if label else t.title, lambda i=i: self.play_list(tracks, i), t)
                for i, t in enumerate(tracks)]

    def played(self, key):
        """Library songs with a play count, sorted by key(stats entry), best first."""
        by = {str(t.path): t for t in self.lib}
        hits = [(self.stats[p], by[p]) for p in self.stats if p in by and self.stats[p]["plays"] > 0]
        hits.sort(key=lambda h: key(h[0]), reverse=True)
        return hits[:25]

    def most_played_rows(self):
        hits = self.played(lambda e: (e["plays"], e["ms"]))
        counts = {t: e["plays"] for e, t in hits}
        return self.song_rows([t for _, t in hits], lambda t: f"{counts[t]}x {t.title}")

    def recent_rows(self):
        return self.song_rows([t for _, t in self.played(lambda e: e["last"])])

    def stats_rows(self):
        by = {str(t.path): t for t in self.lib}
        today = date.today()
        span = lambda n: sum(self.daily.get((today - timedelta(days=i)).isoformat(), 0) for i in range(n))
        rows = [f"Today: {fmt_dur(span(1))}",
                f"Last 7 Days: {fmt_dur(span(7))}",
                f"Last 30 Days: {fmt_dur(span(30))}",
                f"Daily Average: {fmt_dur(span(7) // 7)}",
                f"All Time: {fmt_dur(sum(e['ms'] for e in self.stats.values()))}",
                f"Songs Played: {sum(e['plays'] for e in self.stats.values())}"]
        by_artist = {}
        for p, e in self.stats.items():
            if p in by and by[p].artist != "Unknown Artist":
                by_artist[by[p].artist] = by_artist.get(by[p].artist, 0) + e["ms"]
        if by_artist:
            rows.append("Top Artist: " + max(by_artist, key=by_artist.get))
        top = max((p for p in self.stats if p in by and self.stats[p]["plays"]),
                  key=lambda p: (self.stats[p]["plays"], self.stats[p]["ms"]), default=None)
        if top:
            rows.append("Top Song: " + by[top].title)
        return [(r, lambda: None, None) for r in rows]

    def tick(self, pos):
        """Add real listening time (not seeks, not pauses) to the stats."""
        last, self.last_pos = self.last_pos, pos
        t = self.cur
        if not t or last is None or not self.player.isPlaying():
            return
        d = pos - last
        if not 0 < d <= 2000:  # a seek or a restart, not listening
            return
        e = self.stats.setdefault(str(t.path), {"plays": 0, "ms": 0, "last": 0.0})
        e["ms"] += d
        day = date.today().isoformat()
        self.daily[day] = self.daily.get(day, 0) + d
        self.load_ms += d
        dur = self.player.duration()
        if not self.counted and self.load_ms >= (min(30000, dur / 2) if dur else 30000):
            self.counted = True
            e["plays"] += 1
            e["last"] = time.time()

    def new_play(self):
        self.last_pos, self.load_ms, self.counted = None, 0, False

    def autosave(self):
        self.save()
        if self.stack.currentIndex() == 0 and self.pages and self.pages[-1].get("kind") == "stats":
            self.pages[-1]["sel"] = self.list.currentRow()
            self.render()  # keep the listening-time page live

    # ---------- volume ----------
    def flash(self, text):
        self.head.set_note(text)
        self.note_timer.start(1200)

    def vol_step(self, s):
        if self.audio.isMuted():
            self.audio.setMuted(False)
        v = max(0, min(100, self.vol.value() + 5 * s))
        self.vol.setValue(v)
        self.audio.setVolume(v / 100)
        self.flash(f"Volume {v}%")

    def toggle_mute(self):
        self.audio.setMuted(not self.audio.isMuted())
        self.flash("Muted" if self.audio.isMuted() else f"Volume {self.vol.value()}%")

    def settings_rows(self):
        on = lambda b: "On" if b else "Off"
        return [(f"Shuffle: {on(self.shuffle)}", self.flip_shuffle, None),
                (f"Repeat: {('Off', 'All', 'One')[self.repeat]}", self.flip_repeat, None),
                (f"Click Sound: {on(self.clicks)}", self.flip_clicks, None),
                (f"Sleep Timer: {self.sleep_label()}", self.cycle_sleep, None),
                (f"Download Folder: {self.dl_folder.name or self.dl_folder}", self.pick_dl_dir, None),
                ("Clear Library", lambda: self.push("Clear Library?", self.clear_rows), None, True)]

    def clear_rows(self):
        return [("Cancel", self.back, None),
                ("Remove All Songs", self.clear_library, None)]

    def queue_rows(self):
        """Songs after the current one, in play order (shuffle shows the rest of the bag)."""
        if self.qi < 0:
            return []
        if self.shuffle and self.bag:
            order = [self.queue[i] for i in reversed(self.bag)]
        else:
            order = self.queue[self.qi + 1:]
        return [(t.title, lambda t=t: self.jump_to(t), t) for t in order]

    def jump_to(self, track):
        if track in self.queue:
            self.qi = self.queue.index(track)
            self.reset_order()
            self.load_current(True)
            self.show_now()

    def play_next(self, track):
        """Insert a library song right after the current one."""
        if not self.queue:
            return self.play_list([track], 0)
        if track in self.queue:
            old = self.queue.index(track)
            if old == self.qi:
                return
            self.queue.pop(old)
            if old < self.qi:
                self.qi -= 1
        self.queue.insert(self.qi + 1, track)
        self.reset_order()
        self.t_n.setText(f"{self.qi + 1} of {len(self.queue)}")
        self.head.set_note("Playing next")
        QTimer.singleShot(1500, self.on_state)

    SLEEP_STEPS = (0, 15, 30, 60)

    def sleep_label(self):
        if not self.sleep_at:
            return "Off"
        return f"{max(1, int((self.sleep_at - time.monotonic()) // 60) + 1)} min"

    def cycle_sleep(self):
        self.pages[-1]["sel"] = self.list.currentRow()
        left = (self.sleep_at - time.monotonic()) / 60 if self.sleep_at else 0
        nxt = next((m for m in self.SLEEP_STEPS if m > left + 0.5), 0) if left else 15
        self.sleep_at = time.monotonic() + nxt * 60 if nxt else 0
        self.render()

    def check_sleep(self):
        if self.sleep_at and time.monotonic() >= self.sleep_at:
            self.sleep_at = 0
            self.player.pause()
            if self.pages and self.stack.currentIndex() == 0:
                self.render()

    def step(self, s):
        if self.stack.currentIndex() == 0:
            before = self.list.currentRow()
            self.list.setCurrentRow(max(0, min(self.list.count() - 1, before + s)))
            moved = self.list.currentRow() != before
        else:
            before = self.vol.value()
            self.vol.setValue(max(0, min(100, before + 3 * s)))
            self.audio.setVolume(self.vol.value() / 100)
            moved = self.vol.value() != before
        if moved and self.clicks:
            if self.fx is None and not self.fx_tried:
                self.fx_tried, self.fx = True, make_click()
            if self.fx:
                self.fx.play()

    def select(self):
        if self.stack.currentIndex() == 1:
            return self.toggle()
        r = self.list.currentRow()
        if 0 <= r < len(self.rows):
            self.pages[-1]["sel"] = r
            self.rows[r][1]()

    def show_now(self):
        if self.cur:
            self.stack.setCurrentIndex(1)
            self.head.setText("Now Playing")
            self.sync_search()

    # ---------- library ----------
    def pick_files(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "Add audio", "", "Audio (*.mp3 *.m4a *.wav *.ogg *.flac *.opus *.aac *.wma)")
        self.add(files)

    def download_prompt(self):
        clip = QApplication.clipboard().text().strip()
        guess = clip if clip.startswith(("http://", "https://")) and "youtu" in clip else ""
        text, ok = QInputDialog.getText(self, "Download Song", "YouTube link, or a song to search for:", text=guess)
        text = text.strip()
        if not ok or not text:
            return
        if text.lower().startswith(("http://", "https://")):
            self.start_download(text)
        else:
            self.start_search(text)

    def start_search(self, query):
        if self.srch:
            return
        self.srch = SearchJob(query, self)
        self.srch.found.connect(self.search_found)
        self.srch.failed.connect(self.search_failed)
        self.srch.finished.connect(self.srch.deleteLater)
        if self.dl:
            self.head.set_note("Searching...")  # the strip is busy showing a download
        else:
            self.dl_progress(-1, f"Searching: {query}")
            self.dl_box.show()
        self.srch.start()

    def search_found(self, hits):
        self.srch = None
        if not self.dl:
            self.dl_box.hide()
        self.on_state()
        if not hits:
            QMessageBox.information(self, "Download Song", "No results.")
            return
        if self.pages and self.pages[-1].get("kind") == "results":
            self.pages.pop()  # a new search replaces the list that is open
        self.push("Pick a Song", lambda: self.result_rows(hits), kind="results")

    def search_failed(self, msg):
        self.srch = None
        if not self.dl:
            self.dl_box.hide()
        self.on_state()
        QMessageBox.warning(self, "Search failed", msg)

    def result_rows(self, hits):
        """The pick list. It stays open while songs download: each row shows [Queued], [42%], [Saved]..."""
        rows = []
        for vid, title, who, secs in hits:
            clock = f"{secs // 60}:{secs % 60:02d}" if secs else "--:--"
            state = self.dl_state.get(vid)
            label = (f"[{state}] " if state else "") + f"{clock}  {title}" + (f" - {who}" if who else "")
            rows.append((label, lambda v=vid, t=title: self.pick_result(v, t), None))
        return rows

    def pick_result(self, vid, title):
        state = self.dl_state.get(vid)
        if state == "Saved":
            self.flash("Already saved")
        elif state and state != "Failed":
            self.flash("Already queued")
        else:
            self.start_download(f"https://www.youtube.com/watch?v={vid}", vid, title)

    def start_download(self, query, vid=None, title=None):
        try:
            self.dl_folder.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            QMessageBox.warning(self, "Download Song", f"Can't use the download folder:\n{e}")
            return
        self.dl_queue.append({"query": query, "vid": vid, "title": title})
        if vid:
            self.dl_state[vid] = "Queued"
        if self.dl:  # busy: it will be picked up when the current one finishes
            self.dl_relabel()  # the strip now says how many are waiting
            self.refresh_page()
        else:
            self.next_download()

    def next_download(self):
        if self.dl or not self.dl_queue:
            return
        job = self.dl_queue.pop(0)
        self.dl_cur = job
        self.dl = Downloader(job["query"], self.dl_folder, self)
        self.dl.progress.connect(self.dl_progress)
        self.dl.done.connect(self.dl_done)
        self.dl.failed.connect(self.dl_failed)
        self.dl.finished.connect(self.dl.deleteLater)
        self.dl_progress(-1, "Looking up...")
        self.dl_box.show()
        self.dl.start()
        self.refresh_page()  # the home row turns into Cancel Download, the pick list shows the state

    def refresh_page(self):
        if self.stack.currentIndex() == 0 and self.pages:
            self.pages[-1]["sel"] = self.list.currentRow()
            self.render()

    def dl_relabel(self):
        shown = (f"(+{len(self.dl_queue)}) " if self.dl_queue else "") + self.dl_text
        self.dl_label.setText(self.dl_label.fontMetrics().elidedText(shown, Qt.TextElideMode.ElideRight, 240))

    def dl_progress(self, pct, text):
        self.dl_text = text
        if pct < 0:
            self.dl_bar.setRange(0, 0)  # busy: size not known yet
        else:
            self.dl_bar.setRange(0, 100)
            self.dl_bar.setValue(pct)
        self.dl_relabel()
        job = self.dl_cur
        if job and job["vid"]:
            state = f"{pct}%" if pct >= 0 else "Starting"
            if self.dl_state.get(job["vid"]) != state:
                self.dl_state[job["vid"]] = state
                if self.pages and self.pages[-1].get("kind") == "results":
                    self.refresh_page()

    def dl_done(self, path, title):
        job, self.dl, self.dl_cur = self.dl_cur, None, None
        if job and job["vid"]:
            self.dl_state[job["vid"]] = "Saved"
        self.add([path])  # loads it into the library and re-renders
        if self.dl_queue:
            self.next_download()
            return
        self.dl_progress(100, f"Saved: {title}")
        QTimer.singleShot(3000, self.dl_hide)
        self.dl_finished()

    def dl_failed(self, msg):
        job, self.dl, self.dl_cur = self.dl_cur, None, None
        vid = job and job["vid"]
        if msg == "cancelled":
            if vid:
                self.dl_state.pop(vid, None)
            self.flash("Download cancelled")
        else:
            if vid:
                self.dl_state[vid] = "Failed"
            if msg.startswith(("YouTube needs", "yt-dlp is not")):  # setup problem: the rest would fail too
                for j in self.dl_queue:
                    self.dl_state.pop(j["vid"], None)
                self.dl_queue.clear()
                QMessageBox.warning(self, "Download failed", msg)
            else:
                self.dl_errors.append(f"{(job or {}).get('title') or 'Download'}: {msg}")
        if self.dl_queue:
            self.next_download()
            return
        self.dl_box.hide()
        self.dl_finished()

    def dl_finished(self):
        """Nothing left to download: report any failures once, and refresh the list."""
        QTimer.singleShot(1500, trim_memory)
        if self.dl_errors:
            errs, self.dl_errors = self.dl_errors, []
            more = f"\n\n+{len(errs) - 4} more" if len(errs) > 4 else ""
            QMessageBox.warning(self, "Download failed", "\n\n".join(errs[:4]) + more)
        self.refresh_page()

    def dl_hide(self):
        if not self.dl and not self.dl_queue:
            self.dl_box.hide()

    def dl_cancel(self):
        """Stop the current download and drop everything still queued."""
        for j in self.dl_queue:
            self.dl_state.pop(j["vid"], None)
        self.dl_queue.clear()
        if self.dl:
            self.dl.cancelled = True
            self.dl_progress(-1, "Cancelling...")

    def pick_dl_dir(self):
        folder = QFileDialog.getExistingDirectory(self, "Download folder", str(self.dl_folder))
        if folder:
            self.dl_folder = Path(folder)
            self.save()
            self.render()

    def pick_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Add folder")
        if folder:  # an empty string would otherwise scan the current directory
            self.add([folder])

    def song_menu(self, pos):
        item = self.list.itemAt(pos)
        if not item:
            return
        row = self.list.row(item)
        if not (0 <= row < len(self.rows)):
            return
        pg = self.pages[-1]
        where = self.list.viewport().mapToGlobal(pos)
        self.list.setCurrentRow(row)
        menu = QMenu(self)
        if pg.get("kind") == "playlists":
            names = list(self.playlists)
            if not 1 <= row <= len(names):
                return
            ren = menu.addAction("Rename...")
            dele = menu.addAction("Delete Playlist")
            chosen = menu.exec(where)
            if chosen == ren:
                self.rename_playlist(names[row - 1])
            elif chosen == dele:
                self.delete_playlist(names[row - 1])
            return
        track = self.rows[row][2]
        if track is None:
            return
        nxt = menu.addAction("Play Next")
        edit = menu.addAction("Edit Info...")
        lyr = menu.addAction("Add Lyrics File...")
        sub = menu.addMenu("Add to Playlist")
        picks = {sub.addAction(n): n for n in self.playlists}
        newp = sub.addAction("New Playlist...")
        rm_pl = menu.addAction("Remove from Playlist") if pg.get("kind") == "playlist" else None
        rm_lib = menu.addAction("Remove from Library")
        chosen = menu.exec(where)
        if chosen is None:
            return
        self.pages[-1]["sel"] = row
        if chosen == nxt:
            self.play_next(track)
        elif chosen == edit:
            self.edit_info(track)
        elif chosen == lyr:
            self.add_lyrics_file(track)
        elif chosen in picks:
            self.add_to_playlist(picks[chosen], track)
        elif chosen == newp:
            name = self.new_playlist()
            if name:
                self.add_to_playlist(name, track)
        elif rm_pl is not None and chosen == rm_pl:
            self.playlist_remove(pg["name"], track)
        elif chosen == rm_lib:
            self.remove({track})

    # ---------- lyrics ----------
    def toggle_lyrics(self):
        if not self.cur:
            return
        if self.stack.currentIndex() != 1:
            self.show_now()
            self.set_lyrics(True)
        else:
            self.set_lyrics(not self.lyr_on)

    def set_lyrics(self, on):
        self.lyr_on = on
        self.art.setVisible(not on)
        self.album.setVisible(not on)
        self.lyrics.setVisible(on)
        if on:
            self.load_lyrics()

    def load_lyrics(self):
        t = self.cur
        found = find_lyrics(t.path) if t else None
        self.lyrics.delay = self.lyr_delays.get(str(t.path), 0) if t else 0
        if found:
            self.lyrics.set_lines(*found)
            self.lyrics.set_pos(self.player.position(), self.player.duration())
        else:
            self.lyrics.set_lines([], False, "No lyrics for this song.\n\nF: look them up\nCtrl+L: add a .lrc file" if t else "")

    def adjust_lyrics_delay(self, step):
        """Nudge the lyrics later (+) or earlier (-) by step ms; step 0 resets. Saved per song."""
        t = self.cur
        if not t or self.stack.currentIndex() != 1 or self.search.hasFocus():
            return
        if not self.lyr_on:
            self.set_lyrics(True)
        if not self.lyrics.synced:
            self.flash("Lyrics aren't synced")
            return
        key = str(t.path)
        new = 0 if step == 0 else max(-30000, min(30000, self.lyr_delays.get(key, 0) + step))
        if new:
            self.lyr_delays[key] = new
        else:
            self.lyr_delays.pop(key, None)
        self.lyrics.delay = new
        self.lyrics.set_pos(self.player.position(), self.player.duration())
        self.flash("Lyrics delay 0.0s" if not new else f"Lyrics delay {new / 1000:+.1f}s")
        self.save()

    def fetch_lyrics(self):
        t = self.cur
        if not t or self.lyr_job or self.stack.currentIndex() != 1 or self.search.hasFocus():
            return
        if not self.lyr_on:
            self.set_lyrics(True)
        self.lyrics.set_lines([], False, "Looking up lyrics...")
        album = "" if t.album == "Unknown Album" else t.album
        self.lyr_for = t
        self.lyr_job = LyricsFetcher(t.artist, t.title, album, self.player.duration() // 1000, self)
        self.lyr_job.found.connect(lambda text, t=t: self.lyrics_found(t, text))
        self.lyr_job.failed.connect(self.lyrics_failed)
        self.lyr_job.finished.connect(self.lyr_job.deleteLater)
        self.lyr_job.start()

    def lyrics_found(self, t, text):
        self.lyr_job = None
        try:
            t.path.with_suffix(".lrc").write_text(text, encoding="utf-8")  # keep it next to the song
        except OSError:
            pass
        got = parse_lyrics(text)
        if t is self.cur and self.lyr_on and got:
            self.lyrics.set_lines(*got)
            self.lyrics.set_pos(self.player.position(), self.player.duration())

    def add_lyrics_file(self, t=None):
        """Pick a .lrc (or .txt) file and attach it to a song."""
        t = t if isinstance(t, Track) else self.cur
        if not t:
            return
        src, _ = QFileDialog.getOpenFileName(self, f"Lyrics for {t.title}", str(t.path.parent),
                                             "Lyrics (*.lrc *.txt);;All files (*)")
        if src:
            self.attach_lyrics(t, Path(src))

    def attach_lyrics(self, t, src):
        """Copy lyrics next to the song as <song>.lrc, which is where MyPod looks first."""
        try:
            raw = src.read_bytes()
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = raw.decode("latin-1")
        except OSError as e:
            QMessageBox.warning(self, "Add Lyrics", f"Can't read that file:\n{e}")
            return
        if not parse_lyrics(text):
            QMessageBox.warning(self, "Add Lyrics", "That file has no lyrics in it.")
            return
        dst = t.path.with_suffix(".lrc")
        try:
            same = dst.exists() and dst.samefile(src)
        except OSError:
            same = False
        if dst.exists() and not same:
            ask = QMessageBox.question(self, "Add Lyrics", f"Replace the lyrics already saved for {t.title}?")
            if ask != QMessageBox.StandardButton.Yes:
                return
        try:
            dst.write_text(text, encoding="utf-8")
        except OSError as e:
            QMessageBox.warning(self, "Add Lyrics", f"Couldn't save the lyrics:\n{e}")
            return
        self.flash("Lyrics added")
        if t is self.cur and self.lyr_on:
            self.load_lyrics()

    def lyrics_failed(self, msg):
        self.lyr_job = None
        if self.lyr_for is self.cur and self.lyr_on:
            self.lyrics.set_lines([], False, msg + "\n\nF: try again\nCtrl+L: add a .lrc file")

    # ---------- edit song info ----------
    TAGGABLE = {".mp3", ".m4a", ".mp4", ".flac", ".ogg", ".opus"}  # formats whose tags we can write
    INFO_FIELDS = (("title", "Title"), ("artist", "Artist"), ("album", "Album"),
                   ("albumartist", "Album Artist"), ("tracknumber", "Track #"))

    def edit_selected(self):
        """E key: edit the song on Now Playing, or the highlighted song in a list."""
        if self.search.hasFocus():
            return
        if self.stack.currentIndex() == 1:
            track = self.cur
        else:
            row = self.list.currentRow()
            track = self.rows[row][2] if 0 <= row < len(self.rows) else None
        if track is not None:
            self.edit_info(track)

    def edit_info(self, t):
        if not mutagen:
            QMessageBox.warning(self, "Edit Info", "Editing tags needs mutagen:\npip install mutagen")
            return
        if t.path.suffix.lower() not in self.TAGGABLE:
            QMessageBox.information(self, "Edit Info", f"{t.path.suffix.lower()} files can't be edited here.\n\n"
                                    "Works for MP3, M4A, FLAC, OGG and Opus.")
            return
        old = {"title": t.title,
               "artist": "" if t.artist == "Unknown Artist" else t.artist,
               "album": "" if t.album == "Unknown Album" else t.album,
               "albumartist": "" if t.album_artist in (None, t.artist) else t.album_artist,
               "tracknumber": str(t.no) if t.no else ""}
        dlg = QDialog(self)
        dlg.setWindowTitle("Edit Info")
        dlg.setMinimumWidth(320)
        dlg.setStyleSheet("QLineEdit { background:#fff; color:#14161a; border:1px solid #a5aab4;"
                          " border-radius:4px; padding:4px 6px; }")
        form = QFormLayout(dlg)
        edits = {}
        for key, label in self.INFO_FIELDS:
            e = QLineEdit(old[key])
            if key == "tracknumber":
                e.setValidator(QIntValidator(0, 9999, e))
            edits[key] = e
            form.addRow(label, e)
        form.addRow(QLabel(t.path.name))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        form.addRow(buttons)
        edits["title"].setFocus()
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        new = {k: e.text().strip() for k, e in edits.items()}
        if new != old:
            self.apply_info(t, new)

    def apply_info(self, t, values):
        """Write tags into the file, then refresh the song everywhere it shows."""
        was_cur = t is self.cur
        if was_cur:  # release the file first: Windows will not let us write to a song that is playing
            pos, playing = self.player.position(), self.player.isPlaying()
            self.player.stop()
            self.player.setSource(QUrl())
        err = None
        try:
            m = mutagen.File(str(t.path), easy=True)
            if m is None:
                raise ValueError("This file type can't be tagged.")
            if m.tags is None:
                m.add_tags()
            for k, v in values.items():
                if v:
                    m[k] = [v]
                elif k in m:
                    del m[k]
            m.save()
        except Exception as e:
            err = e
        fresh = Track(t.path)  # re-read, so what we show is what is really in the file
        for attr in ("title", "artist", "album", "album_artist", "no"):
            setattr(t, attr, getattr(fresh, attr))
        if was_cur:
            self.pending_pos = pos
            self.load_current(playing, True)  # reloads the labels, art and list
        else:
            self.render()
        self.save()
        if err:
            QMessageBox.warning(self, "Edit Info", f"Couldn't save the changes:\n{err}")
        else:
            self.flash("Saved")

    def remove_selected(self):
        """Delete key: drop the song from the open playlist, or else from the library."""
        row = self.list.currentRow()
        if self.stack.currentIndex() != 0 or not (0 <= row < len(self.rows)):
            return
        track = self.rows[row][2]
        if track is None:
            return
        self.pages[-1]["sel"] = row
        pg = self.pages[-1]
        if pg.get("kind") == "playlist":
            self.playlist_remove(pg["name"], track)
        else:
            self.remove({track})

    def clear_library(self):
        self.remove(set(self.lib))
        self.back()

    def remove(self, gone):
        """Take tracks out of the library and queue. Files are not touched."""
        cur, playing = self.cur, self.player.isPlaying()
        before = sum(t in gone for t in self.queue[:max(self.qi, 0)])
        self.lib = [t for t in self.lib if t not in gone]
        self.queue = [t for t in self.queue if t not in gone]
        self.qi = self.qi - before if cur else -1
        self.reset_order()  # shuffle history holds queue positions, which just moved
        if not self.queue:
            self.unload()
        elif cur in gone:
            if self.qi >= len(self.queue):  # removed the last song: wrap, don't play on
                self.qi, playing = 0, False
            self.load_current(playing)
        elif cur:
            self.t_n.setText(f"{self.qi + 1} of {len(self.queue)}")
        self.render()
        self.on_state()
        self.save()

    def unload(self):
        self.qi, self.pending_pos, self.want_play = -1, 0, False
        self.player.stop()
        self.player.setSource(QUrl())
        self.title.setText("Nothing playing")
        for label in (self.artist, self.album, self.t_n):
            label.setText("")
        for label in (self.t_cur, self.t_dur):
            label.setText("0:00")
        self.bar.setValue(0)
        self.set_cover(None)
        self.setWindowTitle("MyPod")
        if self.lyr_on:
            self.lyrics.set_lines([], False, "")

    # ---------- background loading ----------
    def run_job(self, work, then):
        self.jobs.append((work, then))
        self.next_job()

    def next_job(self):
        if self.worker or not self.jobs:
            return
        work, self.then = self.jobs.pop(0)
        self.worker = Loader(work, self)
        self.worker.done.connect(self.job_done)
        self.head.set_note("Loading...")
        self.worker.start()

    def job_done(self, result):
        w, then = self.worker, self.then
        self.worker = self.then = None
        w.wait()
        w.deleteLater()
        then(result)
        self.next_job()
        if not self.worker:
            self.on_state()
            QTimer.singleShot(1500, trim_memory)

    def add(self, paths):
        paths = list(paths)
        if paths:
            self.run_job(lambda: [Track(p) for p in collect(paths)], self.added)

    def added(self, tracks):
        have = {t.path for t in self.lib}
        new = []
        for t in tracks:
            if t.path not in have:
                have.add(t.path)
                new.append(t)
        self.lib += new
        if new and not self.queue:
            self.queue, self.qi = list(self.lib), 0
            self.reset_order()
            self.load_current(False)
        self.render()
        self.save()

    def play_list(self, tracks, i):
        self.queue, self.qi = list(tracks), i
        self.reset_order()
        self.load_current(True)
        self.show_now()

    def shuffle_all(self):
        if self.lib:
            self.shuffle = True
            self.on_state()
            self.play_list(self.lib, random.randrange(len(self.lib)))

    def reset_order(self):
        self.history, self.bag = [], None

    def set_cover(self, data):
        pm = QPixmap()
        if data and pm.loadFromData(data):
            pm = pm.scaled(ART, ART, Qt.AspectRatioMode.KeepAspectRatio,
                           Qt.TransformationMode.SmoothTransformation)
        else:
            pm = QPixmap(ART, ART)
            pm.fill(QColor(LINE))
        self.art.setPixmap(pm)

    def load_current(self, go, keep_pos=False):
        t = self.cur
        if not t:
            return
        if not keep_pos:
            self.pending_pos = 0  # a restored position belongs to the restored track only
        self.new_play()
        self.want_play = go
        self.player.setSource(QUrl.fromLocalFile(str(t.path)))
        self.title.setText(t.title)
        self.artist.setText(t.artist)
        self.album.setText(t.album)
        self.t_n.setText(f"{self.qi + 1} of {len(self.queue)}")
        self.set_cover(t.cover())
        self.setWindowTitle(f"{t.title} - MyPod")
        if self.lyr_on:
            self.load_lyrics()
        self.render()
        if go:
            self.player.play()

    # ---------- transport ----------
    def toggle(self):
        if not self.cur and self.lib:
            self.play_list(self.lib, 0)
        elif self.player.isPlaying():
            self.player.pause()
        else:
            self.player.play()

    def next(self, auto):
        if not self.queue:
            return
        if auto and self.repeat == 2:  # repeat one
            self.new_play(); self.player.setPosition(0); self.player.play(); return
        n = len(self.queue)
        if self.shuffle and n > 1:
            if self.bag is None:
                self.bag = [i for i in range(n) if i != self.qi]
                random.shuffle(self.bag)
            if not self.bag:  # everything played this round
                if auto and self.repeat != 1:
                    return
                self.bag = [i for i in range(n) if i != self.qi]
                random.shuffle(self.bag)
            self.history.append(self.qi)
            del self.history[:-300]
            self.qi = self.bag.pop()
        else:
            self.qi += 1
            if self.qi >= n:
                if auto and self.repeat != 1:  # end of queue, repeat not on
                    self.qi = n - 1
                    return
                self.qi = 0
        self.load_current(True)

    def prev(self):
        if self.player.position() > 3000:
            self.player.setPosition(0)
        elif self.queue:
            if self.shuffle and self.history:
                if self.bag is not None:
                    self.bag.append(self.qi)  # Next returns to where we were
                self.qi = self.history.pop()
            else:
                self.qi = self.qi - 1 if self.qi > 0 else len(self.queue) - 1
            self.load_current(self.player.isPlaying())

    def flip_shuffle(self):
        self.pages[-1]["sel"] = self.list.currentRow()
        self.shuffle = not self.shuffle
        self.reset_order()
        self.render(); self.on_state()

    def flip_clicks(self):
        self.pages[-1]["sel"] = self.list.currentRow()
        self.clicks = not self.clicks
        self.render(); self.save()

    def flip_repeat(self):
        self.pages[-1]["sel"] = self.list.currentRow()
        self.repeat = (self.repeat + 1) % 3
        self.render(); self.on_state()

    def seek_to(self, fraction):
        d = self.player.duration()
        if d > 0:
            self.pending_pos = 0  # the user's choice beats a restored position
            self.player.setPosition(int(fraction * d))

    # ---------- events ----------
    def on_position(self, pos):
        self.tick(pos)
        d = self.player.duration()
        self.t_cur.setText(fmt(pos))
        left = max(0, d // 1000 - pos // 1000) * 1000  # whole seconds, so both clocks tick together
        self.t_dur.setText(f"-{fmt(left)}" if d else "0:00")
        self.bar.setValue(int(pos / d * 1000) if d else 0)
        if self.lyr_on:
            self.lyrics.set_pos(pos, d)

    def on_state(self, *_):
        self.head.playing = 1 if self.player.isPlaying() else 2 if self.cur else 0
        bits = []
        if self.shuffle: bits.append("Shuffle")
        if self.repeat: bits.append("Repeat" + (" One" if self.repeat == 2 else ""))
        self.head.set_note("  ".join(bits))

    def on_status(self, status):
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            self.next(True)
        elif status == QMediaPlayer.MediaStatus.LoadedMedia:
            self.fail_streak = 0
            if self.pending_pos:
                self.player.setPosition(self.pending_pos)
                self.pending_pos = 0

    def on_error(self, err, msg=""):
        if err == QMediaPlayer.Error.NoError:
            return
        name = self.cur.title if self.cur else "file"
        self.head.set_note(f"Can't play: {name}"[:34])
        QTimer.singleShot(2500, self.on_state)
        self.fail_streak += 1
        # skip ahead only if we were playing, and never loop forever on a bad queue
        if self.want_play and self.fail_streak < len(self.queue):
            QTimer.singleShot(0, lambda: self.next(True))

    def wheelEvent(self, e):
        self.step(1 if e.angleDelta().y() < 0 else -1)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        files = [u.toLocalFile() for u in e.mimeData().urls()]
        lrcs = [f for f in files if f.lower().endswith(".lrc")]
        if lrcs and self.cur:  # a dropped .lrc goes to the song that is loaded
            self.attach_lyrics(self.cur, Path(lrcs[0]))
        self.add([f for f in files if not f.lower().endswith(".lrc")])

    # ---------- saved state ----------
    def save(self):
        if self.restoring:
            return
        pos = self.pending_pos or self.player.position()
        if len(self.daily) > 400:  # keep about a year of daily totals
            self.daily = dict(sorted(self.daily.items())[-400:])
        try:
            tmp = STATE_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps({
                "library": [str(t.path) for t in self.lib],
                "queue": [str(t.path) for t in self.queue],
                "index": self.qi,
                "position": pos,
                "volume": self.vol.value(),
                "shuffle": self.shuffle,
                "repeat": self.repeat,
                "clicks": self.clicks,
                "playlists": self.playlists,
                "stats": self.stats,
                "daily": self.daily,
                "pos": [self.x(), self.y()],
                "dl_dir": str(self.dl_folder),
                "lyrics": self.lyr_on,
                "lyr_delay": self.lyr_delays,
            }))
            os.replace(tmp, STATE_FILE)
        except OSError:
            pass

    def restore(self):
        try:
            s = json.loads(STATE_FILE.read_text())
        except (OSError, ValueError):
            return
        self.restoring = True
        self.restore_extras(s)
        paths = list(s.get("library", []))
        self.run_job(lambda: [Track(p) for p in paths if Path(p).exists()],
                     lambda tracks: self.restored(s, tracks))

    def restore_extras(self, s):
        """Play counts, listening time and window position (read before the library loads)."""
        try:
            self.stats = {str(k): {"plays": int(v.get("plays", 0)), "ms": int(v.get("ms", 0)),
                                   "last": float(v.get("last", 0))}
                          for k, v in s.get("stats", {}).items() if isinstance(v, dict)}
            self.daily = {str(k): int(v) for k, v in s.get("daily", {}).items()}
        except (AttributeError, TypeError, ValueError):
            self.stats, self.daily = {}, {}
        try:
            self.lyr_delays = {str(k): int(v) for k, v in (s.get("lyr_delay") or {}).items() if int(v)}
        except (AttributeError, TypeError, ValueError):
            self.lyr_delays = {}
        if isinstance(s.get("dl_dir"), str) and s["dl_dir"]:
            self.dl_folder = Path(s["dl_dir"])
        try:
            x, y = (int(c) for c in s.get("pos"))
        except (TypeError, ValueError):
            return
        grab = QRect(x, y, 120, 40)  # the top-left corner must still be on some screen
        if any(sc.availableGeometry().intersects(grab) for sc in QApplication.screens()):
            self.move(x, y)

    def restored(self, s, tracks):
        by_path = {str(t.path): t for t in tracks}
        self.lib = list(by_path.values())
        self.queue = [by_path[p] for p in s.get("queue", []) if p in by_path]
        self.shuffle = bool(s.get("shuffle"))
        self.clicks = bool(s.get("clicks", True))
        pl = s.get("playlists")
        self.playlists = ({str(k): [str(x) for x in v] for k, v in pl.items() if isinstance(v, list)}
                          if isinstance(pl, dict) else {})
        r = s.get("repeat", 0)
        self.repeat = 2 if r is True else (int(r) % 3 if isinstance(r, int) else 0)  # old files stored a bool = repeat one
        v = int(s.get("volume", 80))
        self.vol.setValue(v); self.audio.setVolume(v / 100)
        qi = int(s.get("index", -1))
        if self.queue and 0 <= qi < len(self.queue):
            self.qi = qi
            self.pending_pos = int(s.get("position", 0))
            self.reset_order()
            self.load_current(False, True)
        if s.get("lyrics") and self.cur:
            self.set_lyrics(True)
        self.restoring = False
        self.render(); self.on_state()
        QTimer.singleShot(2000, trim_memory)  # the library scan is done: drop its temporary memory

    def changeEvent(self, e):
        if e.type() == QEvent.Type.WindowStateChange and self.isMinimized():
            QTimer.singleShot(800, trim_memory)  # minimised: nobody is looking, release what we can
        super().changeEvent(e)

    def closeEvent(self, e):
        if self.worker:
            self.worker.wait()
        if self.srch:
            self.srch.cancelled = True
            self.srch.wait(3000)
        if self.lyr_job:
            self.lyr_job.wait(3000)
        self.dl_queue.clear()
        if self.dl:
            self.dl.cancelled = True
            if not self.dl.wait(4000):
                self.dl.terminate()
                self.dl.wait(500)
        self.save()
        super().closeEvent(e)


def main():
    for name in ("stdout", "stderr"):  # a --windowed exe has no console: give libraries a sink
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w"))
    if sys.platform == "win32":  # own taskbar identity, so the taskbar shows our icon
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("mypod.player")
        except Exception:
            pass
    app = QApplication(sys.argv)
    app.setApplicationName("MyPod")
    if ICON_FILE.exists():
        app.setWindowIcon(QIcon(str(ICON_FILE)))
    app.setFont(QFont(load_font()))
    win = Player()
    win.add(sys.argv[1:])
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()

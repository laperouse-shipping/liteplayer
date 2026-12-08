"""Lite Player — backend. UI лежит в ui.html (liquid glass)."""
import os
import re
import sys
import json
import time
import base64
import urllib.parse
import urllib.request

BASE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
os.environ["PATH"] = BASE + os.pathsep + os.environ.get("PATH", "")

import webview  # noqa: E402
import yt_dlp  # noqa: E402
import mpv  # noqa: E402

SETTINGS_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "LitePlayer")
SETTINGS_FILE = os.path.join(SETTINGS_DIR, "settings.json")


def load_settings():
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_settings(data):
    os.makedirs(SETTINGS_DIR, exist_ok=True)
    with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f)


def pick_thumb(e):
    if e.get("thumbnail"):
        return e["thumbnail"]
    th = e.get("thumbnails") or []
    for t in reversed(th):
        if t.get("url", "").startswith("http"):
            return t["url"]
    return ""


def norm(e):
    url = e.get("webpage_url") or e.get("url") or ""
    if url and not url.startswith("http"):
        url = f"https://www.youtube.com/watch?v={url}"
    return {
        "title": e.get("title") or "Без названия",
        "artist": e.get("uploader") or e.get("channel") or "",
        "duration": e.get("duration"),
        "url": url,
        "thumb": pick_thumb(e),
    }


FLAT = {"quiet": True, "no_warnings": True, "extract_flat": True, "skip_download": True}


def resolve_stream(url):
    opts = {"quiet": True, "no_warnings": True, "format": "bestaudio/best", "noplaylist": True}
    with yt_dlp.YoutubeDL(opts) as y:
        info = y.extract_info(url, download=False)
    if "entries" in info:
        info = next(e for e in info["entries"] if e)
    return info["url"], info.get("http_headers", {})


class Api:
    def __init__(self):
        self.p = mpv.MPV(
            vid="no", ytdl=False, keep_open="yes", audio_display="no",
            input_default_bindings=False, input_vo_keyboard=False,
            cache="yes", demuxer_max_bytes="8MiB", demuxer_max_back_bytes="2MiB",
        )
        self.p.volume = 70
        self._tok = None
        self._tok_exp = 0

    # ---------- поиск ----------
    def search(self, source, query):
        try:
            if source == "Spotify":
                return {"items": self._sp_search(query)}
            prefix = "ytsearch" if source == "YouTube" else "scsearch"
            with yt_dlp.YoutubeDL(FLAT) as y:
                info = y.extract_info(f"{prefix}20:{query}", download=False)
            return {"items": [norm(e) for e in info.get("entries", []) if e]}
        except Exception as ex:
            return {"error": str(ex)[:160]}

    def load_link(self, link):
        try:
            if "open.spotify.com" in link:
                return {"items": self._sp_link(link)}
            with yt_dlp.YoutubeDL(FLAT) as y:
                info = y.extract_info(link, download=False)
            if "entries" in info:
                return {"items": [norm(e) for e in info["entries"] if e]}
            n = norm(info)
            n["url"] = info.get("webpage_url") or link
            return {"items": [n]}
        except Exception as ex:
            return {"error": str(ex)[:160]}

    # ---------- Spotify (метаданные; звук берём с YouTube) ----------
    def has_spotify(self):
        s = load_settings()
        return bool(s.get("sp_id") and s.get("sp_secret"))

    def save_spotify(self, cid, secret):
        s = load_settings()
        s["sp_id"], s["sp_secret"] = cid.strip(), secret.strip()
        save_settings(s)
        self._tok = None
        return True

    def _sp_token(self):
        if self._tok and time.time() < self._tok_exp:
            return self._tok
        s = load_settings()
        if not (s.get("sp_id") and s.get("sp_secret")):
            raise RuntimeError("NO_SPOTIFY_KEYS")
        auth = base64.b64encode(f"{s['sp_id']}:{s['sp_secret']}".encode()).decode()
        req = urllib.request.Request(
            "https://accounts.spotify.com/api/token",
            data=b"grant_type=client_credentials",
            headers={"Authorization": "Basic " + auth,
                     "Content-Type": "application/x-www-form-urlencoded"},
        )
        with urllib.request.urlopen(req, timeout=12) as r:
            d = json.load(r)
        self._tok = d["access_token"]
        self._tok_exp = time.time() + d.get("expires_in", 3600) - 60
        return self._tok

    def _sp_get(self, path):
        req = urllib.request.Request(
            "https://api.spotify.com/v1" + path,
            headers={"Authorization": "Bearer " + self._sp_token()},
        )
        with urllib.request.urlopen(req, timeout=12) as r:
            return json.load(r)

    @staticmethod
    def _sp_item(t, album=None):
        if not t:
            return None
        artist = ", ".join(a["name"] for a in t.get("artists", []))
        imgs = (t.get("album") or album or {}).get("images", [])
        thumb = imgs[1]["url"] if len(imgs) > 1 else (imgs[0]["url"] if imgs else "")
        return {
            "title": t["name"], "artist": artist,
            "duration": (t.get("duration_ms") or 0) / 1000,
            "url": f"ytsearch1:{artist} - {t['name']}", "thumb": thumb,
        }

    def _sp_search(self, q):
        d = self._sp_get("/search?type=track&limit=10&q=" + urllib.parse.quote(q))
        return [i for i in (self._sp_item(t) for t in d["tracks"]["items"]) if i]

    def _sp_link(self, link):
        m = re.search(r"open\.spotify\.com/(?:intl-\w+/)?(track|album|playlist)/(\w+)", link)
        if not m:
            raise RuntimeError("Не понимаю эту Spotify-ссылку")
        kind, sid = m.groups()
        try:
            if kind == "track":
                return [self._sp_item(self._sp_get(f"/tracks/{sid}"))]
            if kind == "album":
                a = self._sp_get(f"/albums/{sid}")
                return [self._sp_item(t, a) for t in a["tracks"]["items"]]
            d = self._sp_get(f"/playlists/{sid}/tracks?limit=100")
            return [i for i in (self._sp_item(x.get("track")) for x in d["items"]) if i]
        except RuntimeError as ex:
            if str(ex) != "NO_SPOTIFY_KEYS" or kind != "track":
                raise
        # без ключей одиночный трек читаем через oEmbed и ищем на YouTube
        api = "https://open.spotify.com/oembed?url=" + urllib.parse.quote(link, safe="")
        with urllib.request.urlopen(api, timeout=10) as r:
            title = json.load(r).get("title", "")
        return [{"title": title, "artist": "Spotify", "duration": None,
                 "url": f"ytsearch1:{title}", "thumb": ""}]

    # ---------- плеер ----------
    def play(self, url):
        try:
            stream, headers = resolve_stream(url)
            ua = headers.get("User-Agent")
            if ua:
                self.p["user-agent"] = ua
            self.p.play(stream)
            self.p.pause = False
            return {"ok": True}
        except Exception as ex:
            return {"error": str(ex)[:160]}

    def toggle(self):
        self.p.pause = not self.p.pause
        return bool(self.p.pause)

    def seek(self, frac):
        d = self.p.duration
        if d:
            self.p.seek(float(frac) * d, "absolute")

    def volume(self, v):
        self.p.volume = float(v)

    def state(self):
        try:
            return {
                "pos": self.p.time_pos or 0,
                "dur": self.p.duration or 0,
                "paused": bool(self.p.pause),
                "eof": bool(self.p.eof_reached),
            }
        except Exception:
            return {"pos": 0, "dur": 0, "paused": True, "eof": False}


def main():
    api = Api()
    window = webview.create_window(
        "Lite Player", os.path.join(BASE, "ui.html"), js_api=api,
        width=1040, height=720, min_size=(760, 560), background_color="#f4f6fc",
    )

    def on_closed():
        try:
            api.p.terminate()
        finally:
            os._exit(0)

    window.events.closed += on_closed
    webview.start()


if __name__ == "__main__":
    main()

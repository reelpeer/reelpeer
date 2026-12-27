#!/usr/bin/env python3
"""Reelpeer: browse, search and stream torrents from any browser.

- Catalogue: Cinemeta (movies/TV) + Kitsu (anime)            -> catalog.py
- Sources:   user-supplied Stremio addons, Torznab feeds + optional local plugin -> sources.py
- Engine:    TorrServer (RAM ring buffer) or rqbit (disk)    -> engine.py
- MKV for Safari: on-the-fly HLS via ffmpeg                   -> hls.py
- Settings, watchlist, watch progress, torrent context       -> state.py (JSON on disk)
- Background: auto-cleanup of idle streams, pre-buffering.

Streams are proxied through this server (Range/seek supported), so the engine stays on localhost/
internal network and only this port needs to be reachable from the LAN. Stdlib only.
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(APP_DIR)
WEB_DIR = os.path.join(ROOT_DIR, "web")
sys.path.insert(0, APP_DIR)  # python -I skips the script dir; also keeps `import sources` working for plugins
import catalog  # noqa: E402
import engine  # noqa: E402
import hls  # noqa: E402
import sources  # noqa: E402
import state  # noqa: E402

ENG = engine.from_env()
EngineError = engine.EngineError
LISTEN = os.environ.get("LISTEN", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8772"))
HERE = WEB_DIR
UA = sources.UA
VIDEO_EXT = (".mp4", ".mkv", ".avi", ".m4v", ".mov", ".webm", ".ts", ".wmv")
HASH_RE = re.compile(r"^[0-9a-f]{40}$")
human = sources.human
PREBUFFER_HEAD = 12 * 1024 * 1024   # first 12 MB of the file
PREBUFFER_TAIL = 2 * 1024 * 1024    # and the last 2 MB (MP4 index often lives at the end)
FEATURES = ["streams", "settings", "progress", "watchlist", "prebuffer", "users", "upnext", "hls_seek", "live_search", "files", "tmdb", "prefs_per_user", "pin", "maturity", "tracks", "avatars", "stremio_addons", "catalog_filters", "stremio_catalogs"]
COOKIE = "rp_user"          # active profile cookie ('u-xxxx' or 'u-xxxx.<pin_ver>' when PIN-locked)


class AuthError(Exception):   # 401: no (valid) profile chosen
    pass


class Forbidden(Exception):   # 403: not allowed for this profile
    pass
try:
    with open(os.path.join(ROOT_DIR, "VERSION")) as _f:
        VERSION = _f.read().strip() or "dev"
except OSError:
    VERSION = "dev"


# ---------- search ----------

NO_SOURCES = "No sources set up yet. Add a Stremio-compatible addon URL or Torznab feed in Settings."
ID_ONLY_SOURCES = "Pick a title above to see streams. Your configured addons look up streams by title ID; add a Torznab feed for direct release search."


def _is_admin(user):
    return (not state.users()) or bool(user and user.get("role") == "admin")


def _visible_settings(user):
    return sources.filter_addons(state.settings(reveal=True), allow_admin=_is_admin(user))


def _valid_stream_id(kind, mid):
    if not mid:
        return False
    if kind == "anime":
        return bool(catalog.KITSU_RE.match(mid) or catalog.STREMIO_ID_RE.match(mid))
    return bool(catalog.ID_RE.match(mid) or catalog.STREMIO_ID_RE.match(mid))


def search(q, user=None):
    try:
        res, failed = sources.text_search(q, _visible_settings(user))
    except sources.IdOnlySources:
        return []
    except sources.NoSources as e:
        raise EngineError(NO_SOURCES) from e
    except RuntimeError as e:
        raise EngineError(str(e)) from e
    return res


def streams(kind, mid, season, episode, q, user=None):
    """Precise lookup for a title/episode page (sources that search by id) + text search."""
    if kind not in ("movie", "series", "anime"):
        raise ValueError("bad type")
    if not _valid_stream_id(kind, mid):
        raise ValueError("bad id")
    try:
        res, failed = sources.id_search(kind, mid, season, episode, q, _visible_settings(user))
    except sources.NoSources:
        return {"results": [], "failed": [], "no_sources": True, "message": NO_SOURCES}
    except RuntimeError as e:
        raise EngineError(str(e)) from e
    return {"results": res, "failed": failed}


def settings_view(user=None):
    """Admins get everything; members get only their own playback preferences."""
    s = state.settings()
    if user:
        s["prefs"] = state.user_prefs(user["id"])
    if user and user.get("role") != "admin":
        return {"prefs": s["prefs"]}
    s["providers"] = sources.catalog(state.settings(reveal=True))
    return s


def _tmdb():
    return state.settings(reveal=True).get("tmdb") or {}


def _max_maturity(user):
    return (user.get("maturity") or "all") if user else "all"


def _addon_entry_for(user, addon_id):
    entry = next((a for a in (state.settings(reveal=True).get("addons") or []) if a.get("id") == addon_id), None)
    if not entry or not entry.get("enabled", True) or not entry.get("url"):
        raise ValueError("Addon not found or disabled")
    if entry.get("admin_only") and not _is_admin(user):
        raise Forbidden("This addon is restricted to admin profiles")
    return entry


def _addon_meta_type(info, kind, mid):
    """Return raw Stremio type string if this addon provides meta for (kind, mid), else None."""
    if not info or not info.get("has_meta"):
        return None
    mc = info.get("meta_caps") or {}
    prefixes = mc.get("id_prefixes")
    if prefixes and not any((mid or "").startswith(p) for p in prefixes):
        return None
    types = mc.get("types") or []
    if not types:
        return kind
    if kind in types:
        return kind
    if kind == "series" and "tv" in types:
        return "tv"
    if kind == "anime" and "series" in types:
        return "series"
    return None


def addon_catalog_for(user, addon_id, kind, cat_id, genre="", skip=0, search=""):
    entry = _addon_entry_for(user, addon_id)
    info = sources.stremio_addon_info(entry["url"])
    if not info:
        raise catalog.CatalogError("Addon manifest is unreachable right now.")
    cat = next((c for c in (info.get("catalogs") or []) if c["type"] == kind and c["id"] == cat_id), None)
    if not cat:
        raise ValueError("Catalog not found on this addon")
    base = sources.stremio_base_url(entry["url"])
    return catalog.addon_catalog(base, cat["raw_type"], cat["id"], kind, addon_id,
                                 genre=genre, skip=skip, search=search, max_maturity=_max_maturity(user))


def meta_for(user, kind, mid, addon_id=None):
    m = None
    is_standard = (kind == "anime" and bool(catalog.KITSU_RE.match(mid or ""))) or \
                  (kind in ("movie", "series") and bool(catalog.ID_RE.match(mid or "")))
    if addon_id:
        entry = _addon_entry_for(user, addon_id)
        info = sources.stremio_addon_info(entry["url"])
        raw_t = _addon_meta_type(info, kind, mid)
        if raw_t:
            try:
                m = catalog.addon_meta(sources.stremio_base_url(entry["url"]), raw_t, mid, kind, addon_id)
            except catalog.CatalogError:
                if not is_standard:
                    raise
    if m is None and is_standard:
        m = catalog.meta(kind, mid, tmdb=_tmdb())
    if m is None:
        if not catalog.STREMIO_ID_RE.match(mid or ""):
            raise ValueError("bad title id")
        for entry in _visible_settings(user).get("addons") or []:
            if not entry.get("enabled", True) or not entry.get("url"):
                continue
            info = sources.stremio_addon_info(entry["url"])
            raw_t = _addon_meta_type(info, kind, mid)
            if not raw_t:
                continue
            try:
                m = catalog.addon_meta(sources.stremio_base_url(entry["url"]), raw_t, mid, kind, entry["id"])
                break
            except catalog.CatalogError:
                continue
        if m is None:
            raise catalog.CatalogError("Title not found.")
    pm = _max_maturity(user)
    if not catalog.maturity_allowed(m.get("maturity"), pm, m.get("genres")):
        label = m.get("cert") or ("mature" if pm == "teen" else "restricted")
        raise Forbidden(f"Blocked by this profile's age limit ({label})")
    return m


def _check_search_allowed(user):
    if _max_maturity(user) == "kids":
        raise Forbidden("Direct torrent search is disabled for Kids profiles")


def test_tmdb(body):
    key = str(body.get("apikey") or "").strip() or (_tmdb().get("apikey") or "")
    if not key:
        raise ValueError("Paste a TMDB API key or Read Access Token first")
    return catalog.tmdb_test(key)


def test_source(body):
    """Check a Torznab URL + key from the Settings page (empty key = the stored one for that feed)."""
    url = str(body.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        raise ValueError("The URL must start with http:// or https://")
    key = str(body.get("apikey") or "")
    if not key and body.get("id"):
        key = next((t.get("apikey", "") for t in state.settings(reveal=True)["torznab"] if t["id"] == body["id"]), "")
    try:
        title = sources.torznab_caps(url, key)
    except Exception as e:  # network, auth, not a Torznab endpoint...
        raise EngineError(f"Not working: {str(e)[:150]}") from e
    return {"ok": True, "title": title}


def test_addon(body):
    """Check a Stremio-compatible addon manifest URL (empty URL = the stored one for that addon)."""
    url = state.normalize_addon_url(body.get("url"))
    if not url and body.get("id"):
        url = next((a.get("url", "") for a in state.settings(reveal=True)["addons"] if a["id"] == body["id"]), "")
    if not url.startswith(("http://", "https://")):
        raise ValueError("The URL must start with http://, https://, or stremio://")
    try:
        info = sources.stremio_manifest(url)
    except Exception as e:  # network, invalid manifest, unsupported addon...
        raise EngineError(f"Not working: {str(e)[:150]}") from e
    return {
        "ok": True,
        "name": info["name"],
        "version": info["version"],
        "types": info["types"],
        "resources": info.get("resources") or [],
        "catalog_count": len(info.get("catalogs") or []),
        "has_stream": bool(info.get("has_stream")),
        "has_meta": bool(info.get("has_meta")),
    }


# ---------- engine ----------

def is_video(f):
    return f["name"].lower().endswith(VIDEO_EXT) and "sample" not in f["name"].lower()


def best_video(files, hint=None):
    vids = [f for f in files if is_video(f)]
    if hint and vids:  # season pack / batch: pick the asked episode
        i = catalog.pick_episode([f["name"] for f in vids], hint)
        if i is not None:
            return vids[i]
    return max(vids, key=lambda f: f["size"]) if vids else None


def pick_video(files, hint=None, file_idx=None, file_name=None, trusted_idx=False):
    """Select the target video from a torrent's file list.

    On engines that keep raw torrent metainfo order (rqbit, trusted_idx=True), file_idx maps directly.
    On engines that sort file lists (TorrServer, trusted_idx=False), match by filename hint first,
    then episode hint, then largest non-sample video.
    """
    if trusted_idx and isinstance(file_idx, int) and 0 <= file_idx < len(files) and is_video(files[file_idx]):
        return files[file_idx]
    if file_name:
        want = file_name.strip().replace("\\", "/").lower()
        want_base = os.path.basename(want)
        vids = [f for f in files if is_video(f)]
        exact = next((f for f in vids if f["name"].replace("\\", "/").lower().endswith(want)), None)
        if exact:
            return exact
        if want_base:
            by_base = next((f for f in vids if os.path.basename(f["name"].replace("\\", "/")).lower() == want_base), None)
            if by_base:
                return by_base
    return best_video(files, hint)


def links(host, ih, f, scheme="http"):
    name = os.path.basename(f["name"])
    url = f"{scheme}://{host}/stream/{ih}/{f['idx']}/" + urllib.parse.quote(name)
    out = {"file": name, "url": url,
           "vlc": "vlc-x-callback://x-callback-url/stream?url=" + urllib.parse.quote(url, safe="")}
    if hls.AVAILABLE and not name.lower().endswith((".mp4", ".m4v", ".mov")):
        out["hls"] = f"{scheme}://{host}/hls/{ih}/{f['idx']}/index.m3u8"
        out["hls_subs"] = f"{scheme}://{host}/hlss/{ih}/{f['idx']}/index.m3u8"  # + WebVTT subtitles
        out["remux"] = f"{scheme}://{host}/remux/{ih}/{f['idx']}/video.mp4"    # desktop fMP4 audio remux
    return out


def play(magnet, host, hint=None, file_idx=None, file_name=None, ctx=None, owner=None, scheme="http"):
    # a magnet link, or an http(s) link to a .torrent file (some Torznab indexers only give those)
    magnet = (magnet or "").strip()
    m = re.search(r"btih:([0-9a-fA-F]{40})", magnet)
    if not (magnet.startswith("magnet:?") and m) and not re.match(r"^https?://\S{3,2000}$", magnet):
        raise ValueError("Not a magnet or torrent link")
    res = ENG.add(magnet, lambda fl, trusted: pick_video(fl, hint, file_idx, file_name, trusted))
    ih, v = res["id"], res["file"]
    state.touch_torrent(ih, ctx, owner, file=v)
    return {"id": ih, "ctx": state.torrent_info(ih).get("ctx") or {}, **links(host, ih, v, scheme)}


def now_playing(host, uid, scheme="http"):
    """Only the streams this user started (or shares); other users' streams stay invisible."""
    tracked = {ih: info for ih, info in state.get("torrents").items() if uid in info.get("owners", [])}
    out = []
    for item in ENG.list_active(tracked, lambda fl, _: best_video(fl)):
        ih = item["id"]
        v = item.pop("file_obj", None)
        info = tracked.get(ih) or {}
        item["ctx"] = info.get("ctx") or {}
        item["last_access"] = info.get("last_access")
        if v:
            item.update(links(host, ih, v, scheme))
        out.append(item)
    return out


def torrent_files(user, ih):
    """List video files inside a torrent the caller owns (for season-pack / batch file picking)."""
    if not HASH_RE.match(ih):
        raise ValueError("bad id")
    info = state.torrent_info(ih)
    if user["id"] not in info.get("owners", []) and user["role"] != "admin":
        raise Forbidden("That stream belongs to another profile")
    vids = [f for f in ENG.list_files(ih) if is_video(f)]
    cur = (info.get("file") or {}).get("idx")
    return {
        "id": ih,
        "active": cur,
        "files": [{"idx": f["idx"], "name": os.path.basename(f["name"]), "path": f["name"],
                   "size": human(f["size"]), "bytes": f["size"]} for f in vids],
    }


def switch_file(user, ih, host, scheme="http", idx=None, hint=None, ctx=None):
    """Switch an already-loaded torrent to another video file (by explicit idx or episode hint)."""
    if not HASH_RE.match(ih):
        raise ValueError("bad id")
    info = state.torrent_info(ih)
    if user["id"] not in info.get("owners", []) and user["role"] != "admin":
        raise Forbidden("That stream belongs to another profile")
    if idx is None:
        if not hint:
            raise ValueError("idx or hint required")
        vids = [f for f in ENG.list_files(ih) if is_video(f)]
        picked = catalog.pick_episode([f["name"] for f in vids], hint) if vids else None
        if picked is None:
            return {"matched": False}
        idx = vids[picked]["idx"]
    v = ENG.switch_file(ih, idx)
    hls.stop(ih)
    job = _prebuf.pop(ih, None)
    if job:
        job["cancel"] = True
    state.touch_torrent(ih, ctx, user["id"], file=v)
    return {"matched": True, "id": ih, "ctx": state.torrent_info(ih).get("ctx") or {}, **links(host, ih, v, scheme)}


def stop_for(user, ih):
    """Stop a stream for this user. Shared streams are only left by this user; the engine entry goes
    when the last owner stops it. Admins may stop anything."""
    owners = state.torrent_info(ih).get("owners", [])
    if user["id"] not in owners and user["role"] != "admin":
        raise Forbidden("That download belongs to another profile")
    if user["id"] in owners and len(owners) > 1:
        state.drop_owner(ih, user["id"])
        return {"ok": True, "kept": True}
    return stop(ih)


def stop(ih):
    hls.stop(ih)
    job = _prebuf.pop(ih, None)
    if job:
        job["cancel"] = True
    ENG.delete(ih)
    state.forget_torrent(ih)
    return {"ok": True}


def disk():
    return ENG.disk_usage()


def next_ep(kind, mid, season=None, episode=None, ep=None):
    """Resolve the next released episode for a series or anime."""
    if kind not in ("series", "anime"):
        return {"next": None}
    m = catalog.meta(kind, mid, tmdb=_tmdb())
    ctx = {"type": kind, "id": mid}
    if kind == "series":
        if season is None or episode is None:
            return {"next": None}
        ctx["season"], ctx["episode"] = season, episode
    else:
        if ep is None:
            return {"next": None}
        ctx["ep"] = ep
    return {"next": catalog.next_episode(m, ctx)}


def up_next_for(uid, now=None):
    """Continue watching list: in-progress titles + auto-advanced 'Up next' for finished episodes."""
    now = now or time.time()
    cutoff = now - 60 * 86400
    all_prog = state.progress(uid)
    prog_by_key = {p["key"]: p for p in all_prog}
    latest_by_title = {}
    for p in all_prog:  # already sorted newest updated first
        c = p.get("ctx") or {}
        if p.get("updated", 0) <= cutoff or not c.get("type") or not c.get("id"):
            continue
        tk = (c["type"], c["id"])
        if tk not in latest_by_title:
            latest_by_title[tk] = p
            if len(latest_by_title) >= 15:
                break

    out, to_advance = [], []
    for p in latest_by_title.values():
        c = p["ctx"]
        if not p.get("watched"):
            out.append({**p, "up_next": False})
        elif c["type"] in ("series", "anime"):
            to_advance.append(p)

    def _resolve(p):
        c = p["ctx"]
        try:
            m = catalog.meta(c["type"], c["id"], tmdb=_tmdb())
            nxt = catalog.next_episode(m, c)
        except (catalog.CatalogError, ValueError):
            return None
        if not nxt:
            return None
        nkey = state.progress_key(nxt["ctx"])
        existing = prog_by_key.get(nkey)
        if existing and existing.get("watched"):
            return None
        if existing and not existing.get("watched"):
            return {**existing, "up_next": False}
        return {"key": nkey, "pos": 0, "dur": 0, "pct": 0, "watched": False,
                "updated": p["updated"], "ctx": nxt["ctx"], "up_next": True}

    if to_advance:
        with ThreadPoolExecutor(min(6, len(to_advance))) as ex:
            for item in ex.map(_resolve, to_advance):
                if item:
                    out.append(item)
    out.sort(key=lambda x: x.get("updated", 0), reverse=True)
    return out[:15]


# ---------- pre-buffering ----------
# Read the start and end of the chosen file through the engine's stream endpoint: that makes the
# engine fetch those pieces first, so the player starts smoothly. Progress is bytes read / bytes wanted.

_prebuf = {}


def _prebuffer_worker(ih, idx, size):
    job = _prebuf.get(ih)
    if not job:
        return
    head = ENG.prebuffer_head(PREBUFFER_HEAD)
    ranges = [(0, min(size, head) - 1)]
    if size > head + PREBUFFER_TAIL:
        ranges.append((size - PREBUFFER_TAIL, size - 1))
    url = ENG.stream_url(ih, idx)
    try:
        for a, b in ranges:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Range": f"bytes={a}-{b}"})
            with urllib.request.urlopen(req, timeout=300) as r:
                while chunk := r.read(256 * 1024):
                    job["done"] += len(chunk)
                    if job.get("cancel"):
                        return
        job["finished"] = True
    except OSError as e:
        job["error"] = str(e)[:200]


def prebuffer_start(ih):
    if not HASH_RE.match(ih):
        raise ValueError("bad id")
    job = _prebuf.get(ih)
    if job and not job.get("error"):
        return prebuffer_status(ih)
    stored = state.torrent_info(ih).get("file")
    v = ENG.selected_file(ih, stored, lambda fl, _: best_video(fl))
    if not v:
        raise EngineError("No video file in this torrent.")
    head = ENG.prebuffer_head(PREBUFFER_HEAD)
    want = min(v["size"], head) + (PREBUFFER_TAIL if v["size"] > head + PREBUFFER_TAIL else 0)
    _prebuf[ih] = {"done": 0, "want": want, "finished": False, "started": time.time()}
    threading.Thread(target=_prebuffer_worker, args=(ih, v["idx"], v["size"]), daemon=True).start()
    return prebuffer_status(ih)


def prebuffer_status(ih):
    job = _prebuf.get(ih)
    if not job:
        return {"pct": 0, "finished": False}
    pct = 100 if job["finished"] else min(99, int(100 * job["done"] / max(1, job["want"])))
    return {"pct": pct, "finished": job["finished"], "error": job.get("error")}


# ---------- auto-cleanup ("don't keep what you're not watching") ----------

def cleanup_once(now=None):
    c = state.get("cleanup")
    if not c.get("enabled"):
        return []
    now = now or time.time()
    removed = []
    sizes = {}
    for ih in ENG.list_ids():
        info = state.torrent_info(ih)
        if not info:  # started before Reelpeer tracked it: start its idle clock now
            state.touch_torrent(ih)
            continue
        last = info.get("last_access") or info.get("added") or now
        if now - last > c["idle_hours"] * 3600:
            stop(ih)
            removed.append((ih, "idle"))
            continue
        if ENG.mode == "disk":
            sizes[ih] = (ENG.downloaded_bytes(ih), last)
    cap = c.get("max_gb") or 0
    if cap and ENG.mode == "disk":
        total = sum(b for b, _ in sizes.values())
        for ih, (b, last) in sorted(sizes.items(), key=lambda kv: kv[1][1]):  # oldest use first
            if total <= cap * 1e9:
                break
            if now - last < 30 * 60:  # never remove something used in the last 30 minutes
                continue
            stop(ih)
            total -= b
            removed.append((ih, "space"))
    return removed


def _cleanup_loop():
    while True:
        time.sleep(300)
        try:
            for ih, why in cleanup_once():
                print(f"cleanup: removed {ih} ({why})", flush=True)
        except Exception as e:  # keep the loop alive
            print(f"cleanup error: {e}", flush=True)


# ---------- http ----------

class Handler(BaseHTTPRequestHandler):
    server_version = "Reelpeer/" + VERSION
    protocol_version = "HTTP/1.1"

    def host(self):
        """host[:port] exactly as the browser reached us (so links work behind Docker port mapping)."""
        h = (self.headers.get("Host") or "").strip()
        return h if re.fullmatch(r"[A-Za-z0-9.\-]+(:\d{1,5})?", h) else f"127.0.0.1:{PORT}"

    def scheme(self):
        """Respect X-Forwarded-Proto behind an HTTPS reverse proxy (avoids Mixed Content)."""
        proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        return "https" if proto == "https" else "http"

    def send(self, code, body, ctype="application/json", headers=None):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def cookie_uid(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == COOKIE:
                return v.strip()
        return ""

    def user(self):
        return state.get_user_by_cookie(self.cookie_uid())

    def need(self, admin=False):
        u = self.user()
        if not u:
            raise AuthError("Choose a profile first" if state.users() else "Create a profile first")
        if admin and u["role"] != "admin":
            raise Forbidden("Only an admin can do that")
        return u

    @staticmethod
    def session_cookie(uid):
        if not uid:
            return {"Set-Cookie": f"{COOKIE}=; Path=/; Max-Age=0; SameSite=Lax; HttpOnly"}
        return {"Set-Cookie": f"{COOKIE}={uid}; Path=/; Max-Age=31536000; SameSite=Lax; HttpOnly"}

    def guard(self, fn, headers=None):
        try:
            self.send(200, fn(), headers=headers)
        except AuthError as e:
            self.send(401, {"error": str(e), "auth": True})
        except Forbidden as e:
            self.send(403, {"error": str(e)})
        except ValueError as e:
            self.send(400, {"error": str(e)})
        except (EngineError, catalog.CatalogError, hls.HlsError) as e:
            self.send(502, {"error": str(e)})

    def proxy_stream(self, ih, idx):
        state.touch_quiet(ih)
        headers = {"User-Agent": UA}
        if self.headers.get("Range"):
            headers["Range"] = self.headers["Range"]
        try:
            up = urllib.request.urlopen(urllib.request.Request(
                ENG.stream_url(ih, idx), headers=headers, method=self.command), timeout=60)
        except urllib.error.HTTPError as e:
            return self.send(e.code, {"error": "stream not available"})
        except OSError:
            return self.send(502, {"error": "engine not running"})
        with up:
            self.send_response(up.status)
            for k in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges", "Last-Modified"):
                if up.headers.get(k):
                    self.send_header(k, up.headers[k])
            self.end_headers()
            if self.command == "HEAD":
                return
            try:
                while chunk := up.read(256 * 1024):
                    self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass  # player seeked or closed; normal

    def proxy_remux(self, ih, idx, start_sec=0, audio_idx=0, sub_idx=None, sub_sid=None):
        state.touch_quiet(ih)
        sub_out = None
        if sub_idx is not None and sub_sid and self.command != "HEAD":
            try:
                sub_out = hls.remux_sub_open(sub_sid)
            except ValueError as e:
                return self.send(400, {"error": str(e)})
        try:
            cmd = hls.remux_cmd(ENG.stream_url(ih, idx), start_sec=start_sec,
                                audio_idx=audio_idx, sub_idx=sub_idx, sub_out=sub_out)
        except hls.HlsError as e:
            if sub_sid:
                hls.remux_sub_done(sub_sid)
            return self.send(502, {"error": str(e)})
        self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "none")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        if self.command == "HEAD":
            return
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            while True:
                chunk = proc.stdout.read(256 * 1024)
                if not chunk:
                    break
                state.touch_quiet(ih)
                self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass  # player seeked or closed
        finally:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except OSError:
                    pass
            if sub_sid:
                hls.remux_sub_done(sub_sid)

    def send_sse(self, gen_fn):
        """Stream progressive source search results as Server-Sent Events."""
        try:
            u = self.need()
            gen = gen_fn(u)
        except AuthError as e:
            return self.send(401, {"error": str(e), "auth": True})
        except Forbidden as e:
            return self.send(403, {"error": str(e)})
        except ValueError as e:
            return self.send(400, {"error": str(e)})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        def push(obj):
            self.wfile.write(("data: " + json.dumps(obj) + "\n\n").encode("utf-8"))
            self.wfile.flush()

        try:
            last = None
            for done, total, res, failed in gen:
                last = (done, total, res, failed)
                push({"done": done, "total": total, "results": res, "failed": failed, "final": done >= total})
            if last is None:
                push({"done": 0, "total": 0, "results": [], "failed": [], "final": True})
        except sources.IdOnlySources:
            try:
                push({"results": [], "failed": [], "id_only": True, "message": ID_ONLY_SOURCES, "final": True})
            except OSError:
                pass
        except sources.NoSources:
            try:
                push({"results": [], "failed": [], "no_sources": True, "message": NO_SOURCES, "final": True})
            except OSError:
                pass
        except (RuntimeError, EngineError) as e:
            try:
                push({"error": str(e), "final": True})
            except OSError:
                pass
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass  # client cancelled search

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(u.query)
        g = lambda k, d="": (qs.get(k) or [d])[0]  # noqa: E731
        m = re.fullmatch(r"/(hlss?)/([0-9a-f]{40})/(\d+)(?:/at(\d{1,5}))?/([A-Za-z0-9_.]+)", u.path)
        if m:
            kind, ih, idx, at, name = m.groups()
            state.touch_quiet(ih)
            try:
                data, ctype = hls.get_file(f"{ih}_{idx}", ENG.stream_url(ih, idx), name,
                                           subs=kind == "hlss", start_sec=int(at) if at else 0)
            except ValueError as e:
                return self.send(400, {"error": str(e)})
            except hls.HlsError as e:
                return self.send(502, {"error": str(e)})
            return self.send(200, data, ctype)
        m = re.fullmatch(r"/remux/([0-9a-f]{40})/(\d+)(?:/at(\d{1,5}))?/video\.mp4", u.path)
        if m:
            a_raw, s_raw, sid = g("a"), g("s"), g("sid").lower() or None
            a_idx = int(a_raw) if a_raw.isdigit() else 0
            s_idx = int(s_raw) if s_raw.isdigit() else None
            return self.proxy_remux(m.group(1), m.group(2), int(m.group(3)) if m.group(3) else 0,
                                    a_idx, s_idx, sid)
        m = re.fullmatch(r"/stream/([0-9a-f]{40})/(\d+)(?:/[^/]*)?", u.path)
        if m:
            return self.proxy_stream(m.group(1), m.group(2))
        if u.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                return self.send(200, f.read(), "text/html; charset=utf-8")
        if u.path == "/manifest.json":
            return self.send(200, {"name": "Reelpeer", "short_name": "Reelpeer", "display": "standalone",
                                   "start_url": "/", "background_color": "#0b0f14", "theme_color": "#0b0f14",
                                   "icons": [{"src": "/icon.png", "sizes": "180x180", "type": "image/png"},
                                             {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"},
                                             {"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"}]})
        if u.path in ("/icon.png", "/icon-512.png", "/favicon.png", "/icon.svg"):
            with open(os.path.join(HERE, u.path[1:]), "rb") as f:
                return self.send(200, f.read(), "image/svg+xml" if u.path.endswith(".svg") else "image/png")
        if u.path == "/api/config":
            tm = _tmdb()
            vis = _visible_settings(self.user())
            return self.send(200, {
                "name": "Reelpeer", "version": VERSION, "key": "sb", "accent": "#2f9bff",
                "features": FEATURES, "engine": ENG.name, "engine_mode": ENG.mode, "note": "",
                "catalog": {
                    "provider": "tmdb" if catalog._tmdb_active(tm) else "cinemeta",
                    "tmdb_active": catalog._tmdb_active(tm),
                    "country": tm.get("country", ""),
                    "language": tm.get("language", ""),
                    "countries": [{"code": c, "name": n} for c, n in catalog.COUNTRIES],
                    "languages": [{"code": c, "name": n} for c, n in catalog.LANGUAGES],
                },
                "addon_catalogs": sources.stremio_catalogs(vis.get("addons") or []),
            })
        if u.path == "/api/search":
            q = g("q").strip()
            if not q:
                return self.send(400, {"error": "Type something to search"})
            return self.guard(lambda: (lambda me: (_check_search_allowed(me), search(q, me))[1])(self.need()))
        if u.path == "/api/search/live":
            q = g("q").strip()
            if not q:
                return self.send(400, {"error": "Type something to search"})
            return self.send_sse(lambda me: (_check_search_allowed(me),
                                             sources.iter_text_search(q, _visible_settings(me)))[1])
        if u.path == "/api/streams":
            def num(k):
                v = g(k)
                return int(v) if v.isdigit() else None
            return self.guard(lambda: (lambda me: streams(g("type"), g("id"), num("season"), num("episode"),
                                                          g("q").strip(), me))(self.need()))
        if u.path == "/api/streams/live":
            def num(k):
                v = g(k)
                return int(v) if v.isdigit() else None
            kind, mid, q = g("type"), g("id"), g("q").strip()
            if kind not in ("movie", "series", "anime"):
                return self.send(400, {"error": "bad type"})
            if not _valid_stream_id(kind, mid):
                return self.send(400, {"error": "bad id"})
            return self.send_sse(lambda me: sources.iter_id_search(kind, mid, num("season"), num("episode"), q,
                                                                   _visible_settings(me)))
        if u.path == "/api/files":
            return self.guard(lambda: torrent_files(self.need(), g("id").lower()))
        if u.path == "/api/now":
            return self.guard(lambda: now_playing(self.host(), self.need()["id"], self.scheme()))
        if u.path == "/api/me":
            return self.guard(lambda: {"user": self.user(), "has_users": bool(state.users())})
        if u.path == "/api/profiles":   # for the "Who's watching?" screen
            return self.guard(lambda: [
                {"id": x["id"], "name": x["name"], "role": x["role"],
                 "maturity": x.get("maturity", "all"), "has_pin": bool(x.get("has_pin")),
                 "avatar": x.get("avatar", "")}
                for x in state.users()
            ])
        if u.path == "/api/users":
            return self.guard(lambda: (self.need(admin=True), state.users())[1])
        if u.path == "/api/recent":
            return self.guard(lambda: state.recent(self.need()["id"]))
        if u.path == "/api/options":
            return self.guard(lambda: catalog.options(tmdb=_tmdb(), max_maturity=_max_maturity(self.user())))
        if u.path == "/api/catalog":
            country = g("country") if "country" in qs else None
            language = g("language") if "language" in qs else None
            return self.guard(lambda: catalog.catalog(g("type", "movie"), g("cat", "top"), g("genre"),
                                                      int(g("skip", "0") or 0), g("search").strip(),
                                                      tmdb=_tmdb(), max_maturity=_max_maturity(self.user()),
                                                      country=country, language=language))
        if u.path == "/api/addon/catalog":
            return self.guard(lambda: addon_catalog_for(self.need(), g("addon"), g("type", "movie"), g("id"),
                                                        g("genre"), int(g("skip", "0") or 0), g("search").strip()))
        if u.path == "/api/meta":
            return self.guard(lambda: meta_for(self.user(), g("type"), g("id"), g("addon") or None))
        if u.path == "/api/disk":
            return self.guard(disk)
        if u.path == "/api/settings":
            return self.guard(lambda: settings_view(self.need()))
        if u.path == "/api/watchlist":
            return self.guard(lambda: state.watchlist(self.need()["id"]))
        if u.path == "/api/progress":
            return self.guard(lambda: state.progress(self.need()["id"], g("prefix") or None))
        if u.path == "/api/upnext":
            return self.guard(lambda: up_next_for(self.need()["id"]))
        if u.path == "/api/next":
            def num(k):
                v = g(k)
                return int(v) if v.isdigit() else None
            return self.guard(lambda: (self.need(), next_ep(g("type"), g("id"), num("season"), num("episode"), num("ep")))[1])
        if u.path == "/api/prebuffer":
            return self.guard(lambda: (self.need(), prebuffer_status(g("id")))[1])
        if u.path == "/api/media":
            ih, idx = g("id").lower(), g("idx")
            if not HASH_RE.match(ih) or not idx.isdigit():
                return self.send(400, {"error": "bad id"})
            return self.guard(lambda: (self.need(), hls.probe_info(ENG.stream_url(ih, int(idx))))[1])
        if u.path == "/api/sublive":
            off_raw = g("off", "0")
            return self.guard(lambda: (self.need(), hls.remux_sub_read(g("sid").lower(), int(off_raw) if off_raw.isdigit() else 0))[1])
        self.send(404, {"error": "not found"})

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        ct = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ct != "application/json":
            return self.send(415, {"error": "Content-Type must be application/json"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            return self.send(400, {"error": "bad json"})
        if not isinstance(body, dict):
            return self.send(400, {"error": "bad json"})
        if u.path == "/api/play":
            hint = {k: body[k] for k in ("season", "episode", "ep", "abs") if isinstance(body.get(k), int)}
            fidx = body.get("file_idx") if isinstance(body.get("file_idx"), int) else None
            fname = str(body.get("file") or "").strip() or None
            ctx = body.get("ctx") if isinstance(body.get("ctx"), dict) else None
            return self.guard(lambda: play(str(body.get("magnet", "")), self.host(), hint or None, fidx, fname, ctx,
                                           self.need()["id"], self.scheme()))
        if u.path == "/api/switch":
            ih = str(body.get("id", "")).lower()
            idx = body.get("idx") if isinstance(body.get("idx"), int) else None
            hint = {k: body["hint"][k] for k in ("season", "episode", "ep", "abs")
                    if isinstance(body.get("hint"), dict) and isinstance(body["hint"].get(k), int)}
            ctx = body.get("ctx") if isinstance(body.get("ctx"), dict) else None
            return self.guard(lambda: switch_file(self.need(), ih, self.host(), self.scheme(), idx, hint or None, ctx))
        if u.path == "/api/stop":
            ih = str(body.get("id", "")).lower()
            if not HASH_RE.match(ih):
                return self.send(400, {"error": "bad id"})
            return self.guard(lambda: stop_for(self.need(), ih))
        if u.path == "/api/prebuffer":
            return self.guard(lambda: (self.need(), prebuffer_start(str(body.get("id", "")).lower()))[1])
        if u.path == "/api/settings":
            def save_all():
                me = self.need(admin=True)
                state.save_settings(body)
                if isinstance(body.get("prefs"), dict):
                    state.save_user_prefs(me["id"], body["prefs"])
                sources.clear_cache()
                catalog.clear_cache()
                return settings_view(me)
            return self.guard(save_all)
        if u.path == "/api/prefs":
            return self.guard(lambda: {"prefs": state.save_user_prefs(self.need()["id"], body)})
        if u.path == "/api/sources/test":
            return self.guard(lambda: (self.need(admin=True), test_source(body))[1])
        if u.path == "/api/addons/test":
            return self.guard(lambda: (self.need(admin=True), test_addon(body))[1])
        if u.path == "/api/tmdb/test":
            return self.guard(lambda: (self.need(admin=True), test_tmdb(body))[1])
        # ---- profiles ----
        if u.path == "/api/session":          # pick a profile on this browser
            try:
                prof, tok = state.session_token(str(body.get("id", "")), body.get("pin"))
            except ValueError as e:
                return self.send(400, {"error": str(e)})
            except PermissionError as e:
                time.sleep(0.4)
                return self.send(403, {"error": str(e), "need_pin": True})
            return self.send(200, {"user": prof}, headers=self.session_cookie(tok))
        if u.path == "/api/session/end":      # switch profile
            return self.send(200, {"ok": True}, headers=self.session_cookie(""))
        if u.path == "/api/users":            # first profile: anyone (becomes admin); later: admins only
            first = not state.users()
            def create():
                if not first:
                    self.need(admin=True)
                return state.create_user(body.get("name"), str(body.get("role") or "member"),
                                         str(body.get("maturity") or "all"), body.get("pin"),
                                         body.get("avatar") or "")
            try:
                made = create()
            except (AuthError, Forbidden, ValueError) as e:
                code = 401 if isinstance(e, AuthError) else 403 if isinstance(e, Forbidden) else 400
                return self.send(code, {"error": str(e)})
            hdrs = None
            if first:
                _, tok = state.session_token(made["id"], body.get("pin"))
                hdrs = self.session_cookie(tok)
            return self.send(200, made, headers=hdrs)
        if u.path == "/api/me/avatar":        # any signed-in profile can change its own avatar
            return self.guard(lambda: state.update_user(self.need()["id"], avatar=body.get("avatar", "")))
        if u.path == "/api/users/update":
            try:
                me = self.need(admin=True)
                uid = str(body.get("id", ""))
                pin = body.get("pin")
                clear_pin = bool(body.get("clear_pin"))
                av = body["avatar"] if "avatar" in body else None
                updated = state.update_user(uid, body.get("name"), body.get("role"),
                                            body.get("maturity"), pin, clear_pin, av)
            except AuthError as e:
                return self.send(401, {"error": str(e), "auth": True})
            except Forbidden as e:
                return self.send(403, {"error": str(e)})
            except ValueError as e:
                return self.send(400, {"error": str(e)})
            hdrs = None
            if uid == me["id"] and (clear_pin or (pin is not None and str(pin).strip())):
                if clear_pin:
                    hdrs = self.session_cookie(uid)
                else:
                    _, tok = state.session_token(uid, pin)
                    hdrs = self.session_cookie(tok)
            return self.send(200, updated, headers=hdrs)
        if u.path == "/api/users/delete":
            def delete():
                me = self.need(admin=True)
                for ih in state.delete_user(str(body.get("id", ""))):
                    try:
                        stop(ih)
                    except EngineError:
                        pass
                return {"ok": True, "self": body.get("id") == me["id"]}
            return self.guard(delete)
        if u.path == "/api/recent":
            return self.guard(lambda: state.set_recent(self.need()["id"], body.get("items")))
        if u.path == "/api/watchlist":
            item = body.get("item") if isinstance(body.get("item"), dict) else {}
            if item.get("type") not in ("movie", "series", "anime") or not item.get("id"):
                return self.send(400, {"error": "bad item"})
            return self.guard(lambda: state.set_watchlist(self.need()["id"], item, bool(body.get("on", True))))
        if u.path == "/api/progress":
            ctx = body.get("ctx") if isinstance(body.get("ctx"), dict) else {}
            return self.guard(lambda: state.set_progress(self.need()["id"], ctx, body.get("pos"), body.get("dur")))
        if u.path == "/api/progress/remove":
            return self.guard(lambda: (state.remove_progress(self.need()["id"], str(body.get("key", ""))), {"ok": True})[1])
        self.send(404, {"error": "not found"})

    def log_message(self, fmt, *args):
        line = args[0] if args else ""
        if not any(x in str(line) for x in ("/api/now", "/api/prebuffer", "/api/progress", "/stream/", "/hls", "/remux/")):
            print("%s %s" % (self.address_string(), fmt % args), flush=True)


if __name__ == "__main__":
    print(f"Reelpeer {VERSION} on http://{LISTEN}:{PORT} -> {ENG.name} ({ENG.url})", flush=True)
    threading.Thread(target=_cleanup_loop, daemon=True).start()
    ThreadingHTTPServer((LISTEN, PORT), Handler).serve_forever()

"""Torrent engine backends for Reelpeer: TorrServer (RAM ring buffer) and rqbit (disk).

Selected via ENGINE=torrserver|rqbit (default: torrserver, or rqbit if only RQBIT_URL is set).
Both backends expose the same minimal interface to server.py:
  - add(magnet_or_url, pick_fn) -> {"id": hash, "file": {idx, name, size}}
  - list_active(tracked, pick_fn) -> normalized Now Streaming items
  - list_ids() -> [infohash, ...]
  - selected_file(ih, stored_file, pick_fn) -> {idx, name, size} | None
  - stream_url(ih, idx) -> HTTP URL supporting Range/HEAD
  - prebuffer_head(default_bytes) -> bytes to prebuffer from start of file
  - downloaded_bytes(ih) -> disk bytes used (0 for memory engines)
  - delete(ih)
  - disk_usage() -> {"mode": "memory", "cache_mb": N} | {"mode": "disk", "free": "..."}

Stdlib only, Python 3.8+ compatible.
"""
import json
import os
import re
import shutil
import threading
import urllib.error
import urllib.parse
import urllib.request

import sources

UA = sources.UA
human = sources.human
HASH_RE = re.compile(r"^[0-9a-f]{40}$")


class EngineError(Exception):
    pass


def _env_int(name, default, lo, hi):
    try:
        return max(lo, min(hi, int(float(os.environ.get(name, default)))))
    except (TypeError, ValueError):
        return default


class RqbitEngine:
    """Disk-backed engine talking to rqbit's HTTP API."""

    name = "rqbit"
    mode = "disk"

    def __init__(self, url, download_dir, reserve_bytes):
        self.url = url.rstrip("/")
        self.download_dir = os.path.expanduser(download_dir)
        self.reserve_bytes = int(reserve_bytes)

    def _req(self, path, data=None, timeout=20):
        try:
            req = urllib.request.Request(self.url + path, data=data, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            raise EngineError(f"rqbit: {e.read().decode('utf-8', 'replace')[:200]}") from e
        except OSError as e:
            raise EngineError("The torrent engine (rqbit) is not running.") from e

    @staticmethod
    def _files_of(details):
        return [{"idx": i, "name": "/".join(f.get("components") or [f.get("name", "")]),
                 "size": int(f.get("length") or 0), "included": f.get("included", True)}
                for i, f in enumerate(details.get("files") or [])]

    def add(self, magnet, pick_fn):
        m = re.search(r"btih:([0-9a-fA-F]{40})", magnet)
        known = set(self.list_ids())
        d = self._req("/torrents?overwrite=true&paused=true", data=magnet.encode(), timeout=60)
        details = d.get("details") or d
        ih = (details.get("info_hash") or (m.group(1) if m else "")).lower()
        existed = ih in known
        fl = self._files_of(details)
        v = pick_fn(fl, True)
        if not v:
            if not existed:
                self.delete(ih)
            raise EngineError("This torrent has no video file.")
        have = 0
        try:
            fp = self._req(f"/torrents/{ih}/stats/v1").get("file_progress") or []
            have = fp[v["idx"]] if v["idx"] < len(fp) else 0
        except EngineError:
            pass
        free = shutil.disk_usage(self.download_dir).free
        if v["size"] - have > free - self.reserve_bytes:
            if not existed:
                self.delete(ih)
            raise EngineError(f"Not enough disk space: needs {human(v['size'] - have)}, "
                              f"only {human(max(0, free - self.reserve_bytes))} usable. Stop another download first.")
        try:
            self._req(f"/torrents/{ih}/update_only_files", data=json.dumps({"only_files": [v["idx"]]}).encode())
        except EngineError:
            pass
        try:
            self._req(f"/torrents/{ih}/start", data=b"")
        except EngineError:
            pass
        return {"id": ih, "file": {"idx": v["idx"], "name": v["name"], "size": v["size"]}}

    def list_files(self, ih):
        det = self._req(f"/torrents/{ih}")
        return self._files_of(det)

    def switch_file(self, ih, idx):
        fl = self.list_files(ih)
        v = next((f for f in fl if f["idx"] == idx), None)
        if not v:
            raise EngineError("File not found in this torrent.")
        have = 0
        try:
            fp = self._req(f"/torrents/{ih}/stats/v1").get("file_progress") or []
            have = fp[v["idx"]] if v["idx"] < len(fp) else 0
        except EngineError:
            pass
        free = shutil.disk_usage(self.download_dir).free
        if v["size"] - have > free - self.reserve_bytes:
            raise EngineError(f"Not enough disk space: needs {human(v['size'] - have)}, "
                              f"only {human(max(0, free - self.reserve_bytes))} usable.")
        try:
            self._req(f"/torrents/{ih}/update_only_files", data=json.dumps({"only_files": [v["idx"]]}).encode())
        except EngineError:
            pass
        try:
            self._req(f"/torrents/{ih}/start", data=b"")
        except EngineError:
            pass
        return {"idx": v["idx"], "name": v["name"], "size": v["size"]}

    def selected_file(self, ih, stored_file=None, pick_fn=None):
        det = self._req(f"/torrents/{ih}")
        fl = self._files_of(det)
        inc = [f for f in fl if f["included"]]
        v = (pick_fn(inc, False) if pick_fn else None) or (pick_fn(fl, False) if pick_fn else None)
        return {"idx": v["idx"], "name": v["name"], "size": v["size"]} if v else None

    def list_ids(self):
        return [(t.get("info_hash") or "").lower()
                for t in (self._req("/torrents") or {}).get("torrents") or [] if t.get("info_hash")]

    def list_active(self, tracked, pick_fn):
        out = []
        for t in (self._req("/torrents") or {}).get("torrents") or []:
            ih = (t.get("info_hash") or "").lower()
            if ih not in tracked:
                continue
            try:
                v = self.selected_file(ih, tracked[ih].get("file"), pick_fn)
                st = self._req(f"/torrents/{ih}/stats/v1")
            except EngineError:
                continue
            prog = 0.0
            if v and st.get("file_progress") and v["idx"] < len(st["file_progress"]):
                prog = 100.0 * st["file_progress"][v["idx"]] / max(1, v["size"])
            live = st.get("live") or {}
            peers = (live.get("snapshot") or {}).get("peer_stats") or {}
            out.append({
                "id": ih,
                "name": t.get("name") or ih,
                "progress": round(prog, 1),
                "rate": round(((live.get("download_speed") or {}).get("mbps") or 0) * 1024),
                "seeds": peers.get("live", 0),
                "size": human(v["size"]) if v else "",
                "file_obj": v,
                "mode": self.mode,
            })
        return out

    def downloaded_bytes(self, ih):
        try:
            return int((self._req(f"/torrents/{ih}/stats/v1") or {}).get("progress_bytes") or 0)
        except EngineError:
            return 0

    def stream_url(self, ih, idx):
        return f"{self.url}/torrents/{ih}/stream/{idx}"

    def prebuffer_head(self, default_bytes):
        return default_bytes

    def delete(self, ih):
        self._req(f"/torrents/{ih}/delete", data=b"")

    def disk_usage(self):
        return {"mode": self.mode, "free": human(shutil.disk_usage(self.download_dir).free)}


class TorrServerEngine:
    """In-memory ring-buffer streaming engine talking to YouROK/TorrServer."""

    name = "torrserver"
    mode = "memory"

    def __init__(self, url, cache_mb=64, rate_kb=0, peers=50, listen_port=4240, disconnect_s=60):
        self.url = url.rstrip("/")
        self.cache_mb = max(16, min(2048, int(cache_mb)))
        self.cache_bytes = self.cache_mb * 1024 * 1024
        self.rate_kb = max(0, int(rate_kb))
        self.peers = max(5, int(peers))
        self.listen_port = max(0, int(listen_port))
        self.disconnect_s = max(15, int(disconnect_s))
        self._configured = False
        self._cfg_lock = threading.Lock()

    def _req(self, path, payload=None, timeout=20):
        data = None
        headers = {"User-Agent": UA}
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        try:
            req = urllib.request.Request(self.url + path, data=data, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:250]
            try:
                msg = json.loads(body).get("error") or body
            except ValueError:
                msg = body
            raise EngineError(f"torrserver: {msg}") from e
        except OSError as e:
            raise EngineError("The torrent engine (TorrServer) is not running.") from e

    def _ensure_configured(self):
        """Apply RAM-only ring-buffer and rate/peer settings to TorrServer once if anything differs."""
        if self._configured:
            return
        with self._cfg_lock:
            if self._configured:
                return
            sets = self._req("/settings", {"action": "get"}, timeout=10)
            if not isinstance(sets, dict):
                sets = {}
            desired = {
                "UseDisk": False,
                "TorrentsSavePath": "",
                "CacheSize": self.cache_bytes,
                "PreloadCache": 25,
                "ReaderReadAHead": 95,
                "ResponsiveMode": True,
                "DownloadRateLimit": self.rate_kb,
                "ConnectionsLimit": self.peers,
                "PeersListenPort": self.listen_port,
                "TorrentDisconnectTimeout": self.disconnect_s,
                "EnableDLNA": False,
                "EnableBonjour": False,
                "EnableRutorSearch": False,
                "EnableTorznabSearch": False,
            }
            if all(sets.get(k) == v for k, v in desired.items()):
                self._configured = True
                return
            sets.update(desired)
            self._req("/settings", {"action": "set", "sets": sets}, timeout=10)
            self._configured = True

    @staticmethod
    def _files_of(status):
        raw = status.get("file_stats") or []
        if not raw and status.get("data"):
            # When TorrServer evicted a saved torrent to DB (stat == 5), file_stats is omitted
            # but data JSON still holds {"TorrServer": {"Files": [{id, path, length}, ...]}}.
            try:
                raw = (json.loads(status["data"]).get("TorrServer") or {}).get("Files") or []
            except (ValueError, TypeError, AttributeError):
                raw = []
        out = []
        for f in raw:
            fid = f.get("id")
            if isinstance(fid, int) and fid > 0:
                out.append({"idx": fid, "name": f.get("path") or "", "size": int(f.get("length") or 0),
                            "included": True})
        return out

    def list_files(self, ih):
        self._ensure_configured()
        st = self._req("/torrents", {"action": "get", "hash": ih}) or {}
        return self._files_of(st)

    def switch_file(self, ih, idx):
        fl = self.list_files(ih)
        v = next((f for f in fl if f["idx"] == idx), None)
        if not v:
            raise EngineError("File not found in this torrent.")
        return {"idx": v["idx"], "name": v["name"], "size": v["size"]}

    def add(self, magnet, pick_fn):
        self._ensure_configured()
        try:
            known = set(self.list_ids())
        except EngineError:
            known = set()
        # TorrServer's /stream handler calls url.QueryUnescape a second time on ?link= (unescapeQuery),
        # so pre-quoting once preserves '+', '%', and '&' inside magnet or .torrent URLs verbatim.
        qs = urllib.parse.urlencode({"link": urllib.parse.quote(magnet, safe=""), "stat": "1", "save": "1"})
        st = self._req("/stream?" + qs, timeout=90) or {}
        ih = (st.get("hash") or "").lower()
        if not HASH_RE.match(ih):
            raise EngineError("TorrServer did not return a valid infohash.")
        existed = ih in known
        fl = self._files_of(st)
        # TorrServer sorts file_stats by Path (1-based), not raw metainfo order -> trusted_idx=False
        v = pick_fn(fl, False)
        if not v:
            if not existed:
                try:
                    self.delete(ih)
                except EngineError:
                    pass
            raise EngineError("This torrent has no video file.")
        return {"id": ih, "file": {"idx": v["idx"], "name": v["name"], "size": v["size"]}}

    def selected_file(self, ih, stored_file=None, pick_fn=None):
        if stored_file and isinstance(stored_file.get("idx"), int) and stored_file.get("name"):
            return {"idx": stored_file["idx"], "name": stored_file["name"], "size": int(stored_file.get("size") or 0)}
        try:
            st = self._req("/torrents", {"action": "get", "hash": ih}) or {}
        except EngineError:
            return None
        fl = self._files_of(st)
        v = pick_fn(fl, False) if pick_fn else (fl[0] if fl else None)
        return {"idx": v["idx"], "name": v["name"], "size": v["size"]} if v else None

    def list_ids(self):
        self._ensure_configured()
        items = self._req("/torrents", {"action": "list"}) or []
        return [(t.get("hash") or "").lower() for t in items if t.get("hash")]

    def list_active(self, tracked, pick_fn):
        self._ensure_configured()
        items = self._req("/torrents", {"action": "list"}) or []
        out = []
        for t in items:
            ih = (t.get("hash") or "").lower()
            if ih not in tracked:
                continue
            info = tracked[ih]
            stored = info.get("file") if isinstance(info.get("file"), dict) else None
            fl = self._files_of(t)
            v = None
            if stored and isinstance(stored.get("idx"), int):
                v = next((f for f in fl if f["idx"] == stored["idx"]), None) or {
                    "idx": stored["idx"], "name": stored.get("name") or "", "size": int(stored.get("size") or 0)
                }
            elif fl and pick_fn:
                v = pick_fn(fl, False)
            stat_code = t.get("stat")
            active = stat_code not in (4, 5)  # 4 = TorrentClosed, 5 = TorrentInDB (paused/evicted from RAM)
            buf = int(t.get("preloaded_bytes") or 0) if active else 0
            pct = min(100.0, round(100.0 * buf / max(1, self.cache_bytes), 1)) if buf else 0.0
            rate = round((t.get("download_speed") or 0) / 1024) if active else 0
            seeds = int(t.get("connected_seeders") or t.get("active_peers") or 0) if active else 0
            out.append({
                "id": ih,
                "name": t.get("title") or t.get("name") or ih,
                "progress": pct,
                "rate": rate,
                "seeds": seeds,
                "size": human(v["size"]) if v and v.get("size") else "",
                "buffered": human(buf) if active else "",
                "active": active,
                "file_obj": v,
                "mode": self.mode,
            })
        return out

    def downloaded_bytes(self, ih):
        return 0

    def stream_url(self, ih, idx):
        return f"{self.url}/play/{ih}/{idx}"

    def prebuffer_head(self, default_bytes):
        return min(default_bytes, max(4 * 1024 * 1024, self.cache_bytes // 3))

    def delete(self, ih):
        self._req("/torrents", {"action": "rem", "hash": ih})

    def disk_usage(self):
        return {"mode": self.mode, "cache_mb": self.cache_mb}


def from_env():
    """Instantiate the configured engine from environment variables."""
    kind = (os.environ.get("ENGINE") or "").strip().lower()
    if not kind:
        if os.environ.get("RQBIT_URL") and not (os.environ.get("TORRSERVER_URL") or os.environ.get("ENGINE_URL")):
            kind = "rqbit"
        else:
            kind = "torrserver"
    if kind == "rqbit":
        url = os.environ.get("ENGINE_URL") or os.environ.get("RQBIT_URL") or "http://127.0.0.1:3030"
        download_dir = os.environ.get("DOWNLOAD_DIR", "~/Videos/reelpeer")
        try:
            reserve = int(float(os.environ.get("RESERVE_GB", "1")) * 1e9)
        except ValueError:
            reserve = int(1e9)
        return RqbitEngine(url, download_dir, reserve)
    if kind == "torrserver":
        url = os.environ.get("ENGINE_URL") or os.environ.get("TORRSERVER_URL") or "http://127.0.0.1:8090"
        return TorrServerEngine(
            url,
            cache_mb=_env_int("TORRSERVER_CACHE_MB", 64, 16, 2048),
            rate_kb=_env_int("TORRSERVER_RATE_KB", 0, 0, 1_000_000),
            peers=_env_int("TORRSERVER_PEERS", 50, 5, 500),
            listen_port=_env_int("TORRSERVER_PORT", 4240, 0, 65535),
            disconnect_s=_env_int("TORRSERVER_DISCONNECT_S", 60, 15, 3600),
        )
    raise ValueError(f"Unknown ENGINE: {kind!r} (expected 'torrserver' or 'rqbit')")

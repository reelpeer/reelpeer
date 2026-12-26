"""Torrent sources for Reelpeer. Reelpeer ships no site-specific sources: you bring your own.

Two kinds of providers, both optional:

- **Torznab feeds** (configured in Settings): the standard search API of Jackett and Prowlarr.
  Title pages ask by IMDb id (t=movie / t=tvsearch with season+episode) and fall back to text search;
  the Search tab and anime use text search.
- **A local plugin** (env SOURCES_PLUGIN=/path/to/file.py): a Python file exposing
  PROVIDERS = [{"id", "label", "id_search": fn(kind, mid, season, episode) -> list | None,
  "text_search": fn(q, kind=None) -> list | None, "text_on_title_pages": bool}].
  It can import this module for helpers (magnet_for, parse_size, get_json, HASH_RE, TRACKERS).

Every provider returns dicts {title, hash, magnet, seeds, peers, bytes, provider, file_idx?, file?,
langs?, exact?, mp4?}; finalize() merges them by infohash. Stdlib only.
"""
import importlib.util
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed

UA = "Mozilla/5.0 (X11; Linux x86_64) Reelpeer/1"
HASH_RE = re.compile(r"^[0-9a-f]{40}$")
TRACKERS = [
    "udp://tracker.opentrackr.org:1337/announce", "udp://open.demonii.com:1337/announce",
    "udp://tracker.openbittorrent.com:6969/announce", "udp://exodus.desync.com:6969/announce",
    "udp://tracker.torrent.eu.org:451/announce", "udp://open.stealth.si:80/announce",
]
TIMEOUT = 15
TZ = "{http://torznab.com/schemas/2015/feed}"
PLUGIN_PATH = os.environ.get("SOURCES_PLUGIN", "")


def get_bytes(url, data=None, headers=None, timeout=TIMEOUT):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # follows redirects
        return r.read()


def get_json(url, data=None, headers=None):
    return json.loads(get_bytes(url, data, headers) or b"null")


def human(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1000 or unit == "TB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.2f} {unit}"
        n /= 1000


def parse_size(s):
    m = re.search(r"([\d.,]+)\s*([KMGT]?)i?B", s or "", re.I)
    if not m:
        return 0
    return int(float(m.group(1).replace(",", "")) * {"": 1, "K": 1e3, "M": 1e6, "G": 1e9, "T": 1e12}[m.group(2).upper()])


def magnet_for(h, name, trackers=None):
    return f"magnet:?xt=urn:btih:{h}&dn={urllib.parse.quote_plus(name or h)}" + "".join(
        "&tr=" + urllib.parse.quote(t, safe="") for t in (trackers or TRACKERS))


# ---------------- Torznab ----------------

def _int(x):
    try:
        return int(float(x))
    except (TypeError, ValueError):
        return 0


def parse_torznab(xml_bytes, label):
    """RSS feed from a Torznab endpoint -> provider results. Accepts magnet or .torrent links."""
    root = ET.fromstring(xml_bytes)
    err = root if root.tag == "error" else root.find("error")
    if err is not None:
        raise RuntimeError(f"{label}: {err.get('description') or err.get('code') or 'error'}")
    out = []
    for item in root.iter("item"):
        attrs = {a.get("name"): a.get("value") for a in item.iter(TZ + "attr")}
        title = (item.findtext("title") or "").strip()
        magnet = attrs.get("magneturl") or ""
        link = (item.findtext("link") or "").strip()
        enc = item.find("enclosure")
        if not magnet and link.startswith("magnet:"):
            magnet = link
        url = magnet or (enc.get("url") if enc is not None else "") or link
        ih = (attrs.get("infohash") or "").lower()
        if not HASH_RE.match(ih):
            m = re.search(r"btih:([0-9a-fA-F]{40})", magnet)
            ih = m.group(1).lower() if m else ""
        if not title or not url.startswith(("magnet:", "http://", "https://")):
            continue
        size = _int(attrs.get("size")) or _int(item.findtext("size")) or (_int(enc.get("length")) if enc is not None else 0)
        out.append({"title": title, "hash": ih, "magnet": url, "seeds": _int(attrs.get("seeders")),
                    "peers": _int(attrs.get("peers")), "bytes": size, "provider": label})
    return out


def torznab_query(entry, params):
    q = {**params, "apikey": entry.get("apikey") or ""}
    sep = "&" if "?" in entry["url"] else "?"
    return parse_torznab(get_bytes(entry["url"] + sep + urllib.parse.urlencode(q)), entry.get("name") or "Torznab")


def torznab_caps(url, apikey):
    """Check a Torznab URL + key: returns the server's title, raises on failure."""
    sep = "&" if "?" in url else "?"
    root = ET.fromstring(get_bytes(url + sep + urllib.parse.urlencode({"t": "caps", "apikey": apikey or ""})))
    if root.tag == "error":
        raise RuntimeError(root.get("description") or "error")
    srv = root.find("server")
    return (srv.get("title") if srv is not None else "") or "Torznab"


CATS = {"movie": "2000", "series": "5000", "anime": "5070,5000"}


def torznab_provider(entry):
    def text_search(q, kind=None):
        p = {"t": "search", "q": q}
        if kind in CATS:
            p["cat"] = CATS[kind]
        return torznab_query(entry, p)

    def id_search(kind, mid, season, episode):
        if not (mid or "").startswith("tt"):
            return None                      # anime (Kitsu ids): text search only
        if kind == "movie":
            p = {"t": "movie", "imdbid": mid[2:], "cat": CATS["movie"]}
        elif kind == "series" and season is not None:
            p = {"t": "tvsearch", "imdbid": mid[2:], "season": season, "ep": episode, "cat": CATS["series"]}
        else:
            return None
        try:
            res = torznab_query(entry, p)
        except (RuntimeError, OSError, ET.ParseError):
            return None                      # indexer without id search: the text search covers it
        return [dict(r, exact=True) for r in res]

    return {"id": entry["id"], "label": entry.get("name") or "Torznab", "origin": "torznab",
            "id_search": id_search, "text_search": text_search, "text_on_title_pages": True}


# ---------------- plugin ----------------

_plugin_cache = {}


def plugin_providers():
    if not PLUGIN_PATH:
        return []
    if PLUGIN_PATH not in _plugin_cache:
        try:
            spec = importlib.util.spec_from_file_location("reelpeer_sources_plugin", PLUGIN_PATH)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            provs = [dict(p, origin="plugin") for p in getattr(mod, "PROVIDERS", []) if p.get("id")]
        except Exception as e:  # a broken plugin must not take the app down
            print(f"sources plugin {PLUGIN_PATH} failed to load: {e}", flush=True)
            provs = []
        _plugin_cache[PLUGIN_PATH] = provs
    return _plugin_cache[PLUGIN_PATH]


def providers(settings):
    """Enabled providers: Torznab feeds from settings + plugin providers (switchable in settings)."""
    out = [torznab_provider(t) for t in settings.get("torznab") or [] if t.get("enabled", True) and t.get("url")]
    enabled = settings.get("sources") or {}
    out += [p for p in plugin_providers() if enabled.get(p["id"], True)]
    return out


def catalog(settings):
    """All known providers (enabled or not), for the Settings page."""
    tz = [{"id": t["id"], "label": t.get("name") or "Torznab", "origin": "torznab"} for t in settings.get("torznab") or []]
    return tz + [{"id": p["id"], "label": p.get("label") or p["id"], "origin": "plugin"} for p in plugin_providers()]


# ---------------- merge ----------------

def finalize(results):
    merged = {}
    for r in results:
        key = r.get("hash") or r.get("magnet")
        m = merged.get(key)
        if m:
            m["seeds"] = max(m["seeds"], r.get("seeds", 0))
            m["bytes"] = m["bytes"] or r.get("bytes", 0)
            if r["provider"] not in m["providers"]:
                m["providers"].append(r["provider"])
            for k in ("file_idx", "file", "langs", "exact", "mp4"):
                if r.get(k) and not m.get(k):
                    m[k] = r[k]
            continue
        merged[key] = {**r, "providers": [r["provider"]]}
    out = []
    for r in merged.values():
        low = (r["title"] + " " + r.get("file", "")).lower()
        q = next((x for x in ("2160p", "1080p", "720p", "480p") if x in low), "")
        if not q and re.search(r"\b4k\b|\buhd\b", low):
            q = "2160p"
        magnet = r.get("magnet") or (magnet_for(r["hash"], r["title"]) if r.get("hash") else "")
        if not magnet:
            continue
        item = {"title": r["title"], "hash": r.get("hash") or "", "magnet": magnet,
                "providers": r["providers"], "seeds": r.get("seeds", 0), "peers": r.get("peers", 0),
                "quality": "4K" if q == "2160p" else q, "size": human(r.get("bytes", 0)), "bytes": r.get("bytes", 0),
                "hevc": bool(re.search(r"hevc|x265|h\.?265", low)),
                "cam": bool(re.search(r"\b(cam|hdcam|camrip|ts|hdts|telesync|tc|telecine)\b", low)),
                "mp4": bool(r.get("mp4") or re.search(r"\.mp4\b|\bmp4\b", low)),
                "langs": r.get("langs") or [], "exact": bool(r.get("exact"))}
        if r.get("file_idx") is not None:
            item["file_idx"] = r["file_idx"]
        if r.get("file"):
            item["file"] = r["file"]
        out.append(item)
    out.sort(key=lambda r: r["seeds"], reverse=True)
    return out


def _run(jobs):
    """jobs: list of (label, fn, args). Returns (results, failed labels)."""
    results, failed = [], []
    if not jobs:
        return results, failed
    with ThreadPoolExecutor(len(jobs)) as ex:
        futs = {ex.submit(fn, *args): label for label, fn, args in jobs}
        for f in as_completed(futs):
            try:
                results.extend(f.result() or [])
            except Exception:  # one dead source must not kill the search
                failed.append(futs[f])
    return results, failed


class NoSources(Exception):
    pass


CACHE_TTL = 300   # 5 minutes
_scache, _scache_lock = {}, threading.Lock()


def clear_cache():
    with _scache_lock:
        _scache.clear()


def _prov_sig(settings):
    """Cache-key signature of currently enabled providers (invalidates automatically when feeds change)."""
    tz = tuple((t.get("id"), t.get("url")) for t in settings.get("torznab") or [] if t.get("enabled", True) and t.get("url"))
    en = settings.get("sources") or {}
    pl = tuple(p["id"] for p in plugin_providers() if en.get(p["id"], True))
    return (tz, pl)


def _cache_get(key):
    now = time.time()
    with _scache_lock:
        hit = _scache.get(key)
        if hit and now - hit[0] < CACHE_TTL:
            return hit[1]
    return None


def _cache_put(key, val):
    now = time.time()
    with _scache_lock:
        if len(_scache) > 120:
            _scache.clear()
        _scache[key] = (now, val)


def _iter_jobs(jobs, cache_key=None):
    """Yield (done, total, partial_results, failed_labels) as each provider finishes."""
    total = len(jobs)
    if not total:
        yield (0, 0, [], [])
        return
    raw, failed, done = [], [], 0
    with ThreadPoolExecutor(total) as ex:
        futs = {ex.submit(fn, *args): label for label, fn, args in jobs}
        for f in as_completed(futs):
            done += 1
            try:
                raw.extend(f.result() or [])
            except Exception:  # one dead source must not kill the search
                failed.append(futs[f])
            yield (done, total, finalize(raw), list(failed))
    final_res = finalize(raw)
    if cache_key is not None and (final_res or len(set(failed)) < len({j[0] for j in jobs})):
        _cache_put(cache_key, (final_res, list(failed)))


def iter_text_search(q, settings, kind=None):
    provs = [p for p in providers(settings) if p.get("text_search")]
    if not provs:
        raise NoSources()
    ck = ("text", q.strip().lower(), kind or "", _prov_sig(settings))
    hit = _cache_get(ck)
    if hit is not None:
        res, failed = hit
        yield (len(provs), len(provs), res, failed)
        return
    jobs = [(p["label"], p["text_search"], (q, kind)) for p in provs]
    last = ([], [])
    for done, total, res, failed in _iter_jobs(jobs, ck):
        last = (res, failed)
        yield (done, total, res, failed)
    if not last[0] and len(last[1]) == len(provs):
        raise RuntimeError("All sources failed: " + ", ".join(last[1]))


def iter_id_search(kind, mid, season, episode, query, settings):
    provs = providers(settings)
    if not provs:
        raise NoSources()
    jobs = []
    for p in provs:
        if p.get("id_search"):
            jobs.append((p["label"], p["id_search"], (kind, mid, season, episode)))
        if query and p.get("text_search") and p.get("text_on_title_pages", False):
            jobs.append((p["label"], p["text_search"], (query, kind)))
    ck = ("id", kind, mid, season, episode, (query or "").strip().lower(), _prov_sig(settings))
    hit = _cache_get(ck)
    if hit is not None:
        res, failed = hit
        yield (len(jobs), len(jobs), res, failed)
        return
    last = ([], [])
    for done, total, res, failed in _iter_jobs(jobs, ck):
        last = (res, failed)
        yield (done, total, res, failed)
    if not last[0] and jobs and len(set(last[1])) == len({j[0] for j in jobs}):
        raise RuntimeError("All sources failed: " + ", ".join(sorted(set(last[1]))))


def text_search(q, settings, kind=None):
    res, failed = [], []
    for _, _, res, failed in iter_text_search(q, settings, kind):
        pass
    return res, failed


def id_search(kind, mid, season, episode, query, settings):
    """Precise lookup for a title or episode (providers that search by id) plus text search."""
    res, failed = [], []
    for _, _, res, failed in iter_id_search(kind, mid, season, episode, query, settings):
        pass
    return res, failed

"""Torrent sources for Reelpeer. Reelpeer ships no site-specific sources: you bring your own.

Three kinds of providers, all optional:

- **Stremio-compatible stream addons** (configured in Settings): any URL serving the open Stremio
  addon HTTP protocol (`/manifest.json` + `/stream/<type>/<id>.json`) returning torrent `infoHash`
  streams. Title pages ask by IMDb or Kitsu id.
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


# ---------------- Stremio addons ----------------

FLAG_RE = re.compile("[\U0001F1E6-\U0001F1FF]{2}")
SEEDS_RE = re.compile(r"(?:👤|🌱|\bseeds?\s*[:=]?|\bseeders?\s*[:=]?|\bS\s*:)\s*(\d+)", re.I)
SOURCE_TAG_RE = re.compile(r"⚙️\s*([^\n]+)")
QUAL_RE = re.compile(r"\b(2160p|4k|uhd|1080p|720p|480p)\b", re.I)
_manifest_cache, _manifest_lock = {}, threading.Lock()
MANIFEST_TTL = 1800  # 30 minutes


def stremio_base_url(url):
    """Normalize a Stremio addon manifest, configure, or base URL to its base URL."""
    u = str(url or "").strip()
    if u.lower().startswith("stremio://"):
        u = "https://" + u[10:]
    p = urllib.parse.urlsplit(u)
    if p.scheme not in ("http", "https") or not p.netloc:
        raise ValueError("The URL must start with http://, https://, or stremio://")
    path = (p.path or "").rstrip("/")
    low = path.lower()
    if low.endswith("/manifest.json"):
        path = path[:-14]
    elif low.endswith("/configure"):
        path = path[:-10]
    path = path.rstrip("/")
    return urllib.parse.urlunsplit((p.scheme, p.netloc, path, "", ""))


def _manifest_resource_caps(manifest, res_name):
    """Extract capabilities for a named Stremio resource ('stream', 'meta', 'catalog'), or None."""
    if not isinstance(manifest, dict):
        return None
    resources = manifest.get("resources")
    if not isinstance(resources, list):
        return None
    found = None
    for r in resources:
        if r == res_name:
            found = {}
            break
        if isinstance(r, dict) and r.get("name") == res_name:
            found = r
            break
    if found is None:
        return None
    raw_types = found.get("types") if isinstance(found.get("types"), list) else manifest.get("types")
    types = [str(t).strip().lower() for t in (raw_types or []) if isinstance(t, str) and t.strip()]
    raw_pref = found.get("idPrefixes") if "idPrefixes" in found else manifest.get("idPrefixes")
    prefixes = [str(x) for x in raw_pref if isinstance(x, str) and x] if isinstance(raw_pref, list) else None
    return {"types": types, "id_prefixes": prefixes}


def _manifest_stream_caps(manifest):
    """Extract stream resource capabilities from a Stremio manifest dict, or None if unsupported."""
    return _manifest_resource_caps(manifest, "stream")


def _norm_addon_type(raw_type):
    t = str(raw_type or "").strip().lower()
    if t == "tv":
        return "series"
    return t if t in ("movie", "series", "anime") else ""


def _manifest_catalogs(manifest):
    """Extract browsable catalog definitions from a Stremio manifest dict."""
    if not isinstance(manifest, dict):
        return []
    raw_cats = manifest.get("catalogs")
    if not isinstance(raw_cats, list):
        return []
    out = []
    seen = set()
    for c in raw_cats[:30]:
        if not isinstance(c, dict):
            continue
        raw_type = str(c.get("type") or "").strip()
        kind = _norm_addon_type(raw_type)
        cid = str(c.get("id") or "").strip()
        if not kind or not cid or len(cid) > 100 or "/" in cid:
            continue
        key = (kind, cid)
        if key in seen:
            continue
        extras = c.get("extra") if isinstance(c.get("extra"), list) else []
        req = {str(x).strip().lower() for x in (c.get("extraRequired") or []) if isinstance(x, str)}
        sup = {str(x).strip().lower() for x in (c.get("extraSupported") or []) if isinstance(x, str)}
        genres = []
        search_required = False
        unsupported_req = False
        for e in extras:
            if not isinstance(e, dict):
                continue
            ename = str(e.get("name") or "").strip().lower()
            if not ename:
                continue
            sup.add(ename)
            if e.get("isRequired"):
                req.add(ename)
            if ename == "genre" and isinstance(e.get("options"), list):
                genres = [str(g).strip()[:60] for g in e["options"] if isinstance(g, str) and g.strip()][:80]
        if "search" in req:
            search_required = True
        for rname in req:
            if rname not in ("genre", "skip", "search"):
                unsupported_req = True
        # Skip catalogs that require an unsupported extra or are search-only (cannot be browsed)
        if unsupported_req or search_required:
            continue
        seen.add(key)
        cname = str(c.get("name") or cid).strip()[:60]
        out.append({
            "type": kind,
            "raw_type": raw_type,
            "id": cid,
            "name": cname,
            "genres": genres,
            "supports_search": "search" in sup,
            "supports_skip": "skip" in sup or not extras,
        })
    return out


def stremio_manifest(url):
    """Fetch and validate a Stremio addon's /manifest.json. Supports stream, catalog, and meta addons."""
    base = stremio_base_url(url)
    m = get_json(base + "/manifest.json")
    if not isinstance(m, dict) or not m.get("id") or not m.get("name"):
        raise RuntimeError("Not a valid Stremio addon manifest")
    stream_caps = _manifest_stream_caps(m)
    meta_caps = _manifest_resource_caps(m, "meta")
    cat_caps = _manifest_resource_caps(m, "catalog")
    catalogs = _manifest_catalogs(m)
    has_catalog = bool(catalogs) and (cat_caps is not None or bool(m.get("catalogs")))
    if stream_caps is None and not has_catalog and meta_caps is None:
        offered = []
        for r in (m.get("resources") or []):
            rn = r if isinstance(r, str) else (r.get("name") if isinstance(r, dict) else "")
            rn = str(rn or "").strip()
            if rn and rn not in offered:
                offered.append(rn)
        if offered:
            raise RuntimeError(f"Addon provides {', '.join(offered)} only (no streams or catalogs)")
        raise RuntimeError("Addon does not provide streams or catalogs")
    resources = []
    if stream_caps is not None:
        resources.append("stream")
    if has_catalog:
        resources.append("catalog")
    if meta_caps is not None:
        resources.append("meta")
    types = []
    for t in ((stream_caps or {}).get("types") or []) + [c["type"] for c in catalogs] + ((meta_caps or {}).get("types") or []):
        if t and t not in types:
            types.append(t)
    info = {
        "id": str(m["id"]),
        "name": str(m["name"]).strip()[:60],
        "version": str(m.get("version") or "").strip()[:30],
        "resources": resources,
        "types": types,
        "id_prefixes": (stream_caps or {}).get("id_prefixes"),
        "has_stream": stream_caps is not None,
        "stream_caps": stream_caps,
        "has_meta": meta_caps is not None,
        "meta_caps": meta_caps,
        "catalogs": catalogs if has_catalog else [],
    }
    with _manifest_lock:
        _manifest_cache[base] = (time.time(), info)
    return info


def stremio_addon_info(url):
    """Return cached full manifest info for an addon URL, or None if unreachable/invalid."""
    try:
        base = stremio_base_url(url)
    except ValueError:
        return None
    now = time.time()
    with _manifest_lock:
        hit = _manifest_cache.get(base)
        if hit and now - hit[0] < MANIFEST_TTL:
            return hit[1]
    try:
        return stremio_manifest(base)
    except Exception:
        with _manifest_lock:
            _manifest_cache[base] = (now - MANIFEST_TTL + 60, None)  # brief negative cache
        return None


def _addon_caps(base):
    info = stremio_addon_info(base)
    if not info:
        return None
    return info.get("stream_caps")


def stremio_catalogs(addons):
    """Collect browsable catalog descriptors from enabled Stremio addons (no raw URLs exposed)."""
    active = [a for a in (addons or []) if a.get("enabled", True) and a.get("url")]
    if not active:
        return []
    infos = {}
    with ThreadPoolExecutor(min(6, len(active))) as ex:
        futs = {ex.submit(stremio_addon_info, a["url"]): a["id"] for a in active}
        for f in as_completed(futs):
            aid = futs[f]
            try:
                infos[aid] = f.result()
            except Exception:
                infos[aid] = None
    out = []
    for a in active:
        info = infos.get(a["id"])
        if not info:
            continue
        aname = a.get("name") or info.get("name") or "Addon"
        for c in info.get("catalogs") or []:
            out.append({
                "addon_id": a["id"],
                "addon_name": aname,
                "admin_only": bool(a.get("admin_only")),
                "type": c["type"],
                "raw_type": c["raw_type"],
                "id": c["id"],
                "name": c["name"],
                "genres": c["genres"],
                "supports_search": c["supports_search"],
                "supports_skip": c["supports_skip"],
            })
    return out


def filter_addons(settings, allow_admin=True):
    """Return a copy of settings with admin_only addons removed when allow_admin is False."""
    if allow_admin or not isinstance(settings, dict):
        return settings
    out = dict(settings)
    out["addons"] = [a for a in (settings.get("addons") or []) if not a.get("admin_only")]
    return out


def parse_stremio_streams(payload, label):
    """Convert a Stremio /stream/<type>/<id>.json response into Reelpeer torrent results."""
    streams = payload.get("streams") if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
    if not isinstance(streams, list):
        return []
    out = []
    for s in streams:
        if not isinstance(s, dict):
            continue
        ih = str(s.get("infoHash") or "").strip().lower()
        raw_url = str(s.get("url") or "").strip()
        if not HASH_RE.match(ih):
            if raw_url.startswith("magnet:"):
                m = re.search(r"btih:([0-9a-fA-F]{40})", raw_url)
                ih = m.group(1).lower() if m else ""
            else:
                ih = ""
        if not HASH_RE.match(ih):
            continue
        desc = str(s.get("title") or s.get("description") or "").strip()
        lines = [ln.strip() for ln in desc.splitlines() if ln.strip()]
        sname = str(s.get("name") or "").strip()
        bh = s.get("behaviorHints") if isinstance(s.get("behaviorHints"), dict) else {}
        fname = str(bh.get("filename") or "").strip()
        title = lines[0] if lines else (fname or sname or ih)
        if sname and not QUAL_RE.search(title + " " + fname):
            qm = QUAL_RE.search(sname)
            if qm:
                title = f"{title} [{qm.group(1)}]"
        size = _int(bh.get("videoSize"))
        if not size:
            size = parse_size(desc) or parse_size(sname)
        sm = SEEDS_RE.search(desc)
        seeds = int(sm.group(1)) if sm else 0
        trackers = [x[8:] for x in (s.get("sources") or []) if isinstance(x, str) and x.startswith("tracker:")][:8]
        magnet = raw_url if raw_url.startswith("magnet:") else magnet_for(ih, title, trackers or None)
        src_m = SOURCE_TAG_RE.search(desc)
        prov = f"{label} · {src_m.group(1).strip()}" if src_m else label
        langs = sorted(set(FLAG_RE.findall(desc + " " + sname)))
        rec = {
            "title": title,
            "hash": ih,
            "magnet": magnet,
            "seeds": seeds,
            "peers": 0,
            "bytes": size,
            "provider": prov,
            "langs": langs,
            "exact": True,
        }
        if s.get("fileIdx") is not None:
            try:
                rec["file_idx"] = int(s["fileIdx"])
            except (TypeError, ValueError):
                pass
        if fname:
            rec["file"] = fname
        out.append(rec)
    return out


def stremio_provider(entry):
    base = stremio_base_url(entry["url"])
    label = entry.get("name") or "Addon"

    def id_search(kind, mid, season, episode):
        if not mid:
            return None
        info = stremio_addon_info(base)
        if info is not None and not info.get("has_stream"):
            return None
        caps = info.get("stream_caps") if info else None
        types = caps["types"] if caps and caps.get("types") else None
        prefixes = caps["id_prefixes"] if caps else None
        if prefixes and not any(mid.startswith(p) for p in prefixes):
            return None
        if kind == "movie":
            if types and "movie" not in types:
                return None
            stype, sid = "movie", mid
        elif kind == "series":
            if season is None or episode is None or (types and "series" not in types):
                return None
            stype, sid = "series", f"{mid}:{int(season)}:{int(episode)}"
        elif kind == "anime":
            if types:
                if "anime" in types:
                    stype = "anime"
                elif "series" in types:
                    stype = "series"
                else:
                    return None
            else:
                stype = "anime"
            sid = f"{mid}:{int(episode)}" if episode is not None else mid
        else:
            return None
        url = f"{base}/stream/{stype}/{urllib.parse.quote(sid, safe=':')}.json"
        return parse_stremio_streams(get_json(url), label)

    return {"id": entry["id"], "label": label, "origin": "stremio", "id_search": id_search}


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
    """Enabled providers: Stremio addons + Torznab feeds from settings + plugin providers."""
    out = [stremio_provider(a) for a in settings.get("addons") or [] if a.get("enabled", True) and a.get("url")]
    out += [torznab_provider(t) for t in settings.get("torznab") or [] if t.get("enabled", True) and t.get("url")]
    enabled = settings.get("sources") or {}
    out += [p for p in plugin_providers() if enabled.get(p["id"], True)]
    return out


def catalog(settings):
    """All known providers (enabled or not), for the Settings page."""
    st = [{"id": a["id"], "label": a.get("name") or "Addon", "origin": "stremio"} for a in settings.get("addons") or []]
    tz = [{"id": t["id"], "label": t.get("name") or "Torznab", "origin": "torznab"} for t in settings.get("torznab") or []]
    return st + tz + [{"id": p["id"], "label": p.get("label") or p["id"], "origin": "plugin"} for p in plugin_providers()]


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
            if r.get("file_idx") is not None and m.get("file_idx") is None:
                m["file_idx"] = r["file_idx"]
            for k in ("file", "langs", "exact", "mp4"):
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


class IdOnlySources(Exception):
    """Raised on text search when enabled providers only support ID lookups (e.g. Stremio addons)."""
    pass


CACHE_TTL = 300   # 5 minutes
_scache, _scache_lock = {}, threading.Lock()


def clear_cache():
    with _scache_lock:
        _scache.clear()
    with _manifest_lock:
        _manifest_cache.clear()


def _prov_sig(settings):
    """Cache-key signature of currently enabled providers (invalidates automatically when feeds change)."""
    st = tuple((a.get("id"), a.get("url")) for a in settings.get("addons") or [] if a.get("enabled", True) and a.get("url"))
    tz = tuple((t.get("id"), t.get("url")) for t in settings.get("torznab") or [] if t.get("enabled", True) and t.get("url"))
    en = settings.get("sources") or {}
    pl = tuple(p["id"] for p in plugin_providers() if en.get(p["id"], True))
    return (st, tz, pl)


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
    all_provs = providers(settings)
    if not all_provs:
        raise NoSources()
    provs = [p for p in all_provs if p.get("text_search")]
    if not provs:
        raise IdOnlySources()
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

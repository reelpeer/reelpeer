"""Small JSON state for Reelpeer: settings, watchlist, watch progress, torrent context/last access.

Kept on the server (not in the browser) so every device sees the same Continue watching and
watchlist. One file, written atomically; a lock guards all access.
"""
import copy
import hashlib
import hmac
import json
import os
import re
import threading
import time
import urllib.parse

PATH = os.path.expanduser(os.environ.get("STATE_FILE", "~/.local/share/reelpeer/state.json"))
QUALITIES = ("4K", "1080p", "720p", "SD")

DEFAULTS = {
    "prefs": {
        "quality": "1080p",        # preferred quality for auto-play
        "allow_4k": False,         # let auto-play pick 4K
        "max_movie_gb": 8.0,       # skip bigger releases when auto-picking a movie
        "max_episode_gb": 3.0,     # ... an episode
        "allow_hevc": True,
        "avoid_cam": True,
        "min_seeds": 3,
        "prefer_browser": True,    # favour MP4 (plays right in the page) when seeds are similar
        "english": True,           # avoid releases whose language flags don't include English
        "anime_groups": "SubsPlease, Erai-raws, Judas, EMBER, ASW, ToonsHub",
    },
    "sources": {},                 # provider id -> enabled (plugin providers; default on)
    "torznab": [],                 # [{id, name, url, apikey, enabled}] user-supplied Torznab feeds
    "addons": [],                  # [{id, name, url, enabled}] user-supplied Stremio-compatible addon URLs
    "tmdb": {"apikey": "", "enabled": False, "country": "", "language": ""},  # optional TMDB key (server-side secret)
    "cleanup": {
        "enabled": True,
        "idle_hours": 6,           # delete a torrent this long after it was last streamed
        "max_gb": 40,              # keep total downloads under this (oldest unused first); 0 = no cap
    },
    "users": [],                   # [{id, name, role, created}] profiles (username only)
    "user_data": {},               # uid -> {watchlist, progress, recent}  (private per user)
    "torrents": {},                # hash -> {ctx, added, last_access, owners: [uid]}
}

_lock = threading.RLock()
_data = None


def _load():
    global _data
    if _data is None:
        try:
            with open(PATH) as f:
                d = json.load(f)
        except (OSError, ValueError):
            d = {}
        merged = copy.deepcopy(DEFAULTS)
        for k, v in d.items():
            if isinstance(merged.get(k), dict) and isinstance(v, dict) and k in ("prefs", "sources", "cleanup", "tmdb"):
                merged[k].update(v)
            else:
                merged[k] = v
        _data = merged
    return _data


def _save():
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    tmp = PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(_data, f, ensure_ascii=False)
    os.replace(tmp, PATH)


def get(section):
    with _lock:
        return copy.deepcopy(_load()[section])


# ---------- settings ----------

def _num(v, lo, hi, default):
    try:
        return max(lo, min(hi, float(v)))
    except (TypeError, ValueError):
        return default


def normalize_addon_url(url):
    """Trim and normalize a Stremio-compatible addon URL (supports stremio:// -> https://)."""
    u = str(url or "").strip()
    if u.lower().startswith("stremio://"):
        u = "https://" + u[10:]
    return u


def mask_addon_url(url):
    """Return a safe display form of an addon URL without any embedded config path, query, or auth."""
    u = normalize_addon_url(url)
    if not u:
        return ""
    p = urllib.parse.urlsplit(u)
    if not p.scheme or not p.hostname:
        return ""
    host = f"{p.hostname}:{p.port}" if p.port else p.hostname
    path = p.path or ""
    if path.lower().endswith("/manifest.json"):
        path = path[:-14]
    has_secret_parts = bool(path.strip("/") or p.query or p.username or p.password)
    return f"{p.scheme}://{host}/…/manifest.json" if has_secret_parts else f"{p.scheme}://{host}/manifest.json"


def settings(reveal=False):
    """Settings for the UI. Secrets (API keys, configured addon URLs) stay server-side unless reveal."""
    with _lock:
        d = _load()
        tz = [dict({k: t.get(k) for k in ("id", "name", "url", "enabled")},
                   **({"apikey": t.get("apikey", "")} if reveal else {"apikey_set": bool(t.get("apikey"))}))
              for t in d.get("torznab") or []]
        ad = [dict({k: a.get(k) for k in ("id", "name", "enabled")},
                   admin_only=bool(a.get("admin_only")),
                   **({"url": a.get("url", "")} if reveal else {
                       "url_set": bool(a.get("url")),
                       "url_masked": mask_addon_url(a.get("url", "")),
                   }))
              for a in d.get("addons") or []]
        tm = d.get("tmdb") or {}
        tmdb = {"enabled": bool(tm.get("enabled")),
                "country": tm.get("country", ""),
                "language": tm.get("language", ""),
                **({"apikey": tm.get("apikey", "")} if reveal else {"apikey_set": bool(tm.get("apikey"))})}
        return {"prefs": copy.deepcopy(d["prefs"]), "sources": copy.deepcopy(d["sources"]),
                "cleanup": copy.deepcopy(d["cleanup"]), "torznab": tz, "addons": ad, "tmdb": tmdb}


SOURCE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9:_-]{0,40}$")
URL_RE = re.compile(r"^https?://[^\s]{3,500}$")
ADDON_URL_RE = re.compile(r"^https?://[^\s]{3,2000}$")
COUNTRY_RE = re.compile(r"^[A-Z]{2}$")
LANG_RE = re.compile(r"^[a-z]{2}$")


def _clean_addons(new_list, old_list):
    """Validate Stremio-compatible addon URLs from the UI. Empty/missing url keeps the stored one."""
    old = {a.get("id"): a for a in old_list or []}
    out, seen = [], set()
    for i, a in enumerate(new_list[:20] if isinstance(new_list, list) else []):
        if not isinstance(a, dict):
            continue
        aid = str(a.get("id") or "")
        if not aid.startswith("st-") or aid in seen:
            aid = "st-" + os.urandom(4).hex()
        seen.add(aid)
        raw_url = normalize_addon_url(a.get("url"))
        if raw_url:
            if not ADDON_URL_RE.match(raw_url):
                raise ValueError(f"Addon {i + 1}: the URL must start with http://, https://, or stremio://")
            url = raw_url
        else:
            url = (old.get(aid) or {}).get("url", "")
            if not url:
                raise ValueError(f"Addon {i + 1}: enter a manifest.json URL")
        host = urllib.parse.urlsplit(url).hostname or "Addon"
        name = (str(a.get("name") or "").strip() or host)[:60]
        out.append({"id": aid, "name": name, "url": url, "enabled": a.get("enabled", True) is not False,
                    "admin_only": bool(a.get("admin_only"))})
    return out


def _clean_torznab(new_list, old_list):
    """Validate Torznab feeds from the UI. An empty/missing apikey keeps the stored one."""
    old = {t.get("id"): t for t in old_list or []}
    out, seen = [], set()
    for i, t in enumerate(new_list[:20] if isinstance(new_list, list) else []):
        if not isinstance(t, dict):
            continue
        url = str(t.get("url") or "").strip()
        if not URL_RE.match(url):
            raise ValueError(f"Source {i + 1}: the URL must start with http:// or https://")
        tid = str(t.get("id") or "")
        if not tid.startswith("tz-") or tid in seen:
            tid = "tz-" + os.urandom(4).hex()
        seen.add(tid)
        key = t.get("apikey")
        key = str(key)[:200] if isinstance(key, str) and key else (old.get(tid) or {}).get("apikey", "")
        out.append({"id": tid, "name": (str(t.get("name") or "").strip() or "Torznab")[:60], "url": url,
                    "apikey": key, "enabled": t.get("enabled", True) is not False})
    return out


def _clean_prefs(p, base):
    """Validate playback preference fields into a copy of base."""
    P = copy.deepcopy(base)
    if not isinstance(p, dict):
        return P
    if p.get("quality") in QUALITIES:
        P["quality"] = p["quality"]
    for k in ("allow_4k", "allow_hevc", "avoid_cam", "prefer_browser", "english"):
        if isinstance(p.get(k), bool):
            P[k] = p[k]
    P["max_movie_gb"] = _num(p.get("max_movie_gb", P["max_movie_gb"]), 0.5, 200, P["max_movie_gb"])
    P["max_episode_gb"] = _num(p.get("max_episode_gb", P["max_episode_gb"]), 0.2, 50, P["max_episode_gb"])
    P["min_seeds"] = int(_num(p.get("min_seeds", P["min_seeds"]), 0, 1000, P["min_seeds"]))
    if isinstance(p.get("anime_groups"), str):
        P["anime_groups"] = p["anime_groups"][:300]
    return P


def save_settings(new):
    """Validate and store. Unknown keys are ignored."""
    with _lock:
        d = _load()
        p, s, c = new.get("prefs") or {}, new.get("sources") or {}, new.get("cleanup") or {}
        d["prefs"] = _clean_prefs(p, d["prefs"])
        for k, v in s.items():
            if isinstance(v, bool) and SOURCE_ID_RE.match(str(k)):
                d["sources"][k] = v
        if "torznab" in new:
            d["torznab"] = _clean_torznab(new.get("torznab"), d.get("torznab"))
        if "addons" in new:
            d["addons"] = _clean_addons(new.get("addons"), d.get("addons"))
        if isinstance(new.get("tmdb"), dict):
            tm = d.setdefault("tmdb", {"apikey": "", "enabled": False, "country": "", "language": ""})
            nt = new["tmdb"]
            if isinstance(nt.get("enabled"), bool):
                tm["enabled"] = nt["enabled"]
            if nt.get("clear_key"):
                tm["apikey"] = ""
            elif isinstance(nt.get("apikey"), str) and nt["apikey"].strip():
                tm["apikey"] = nt["apikey"].strip()[:400]
            if "country" in nt:
                cval = str(nt.get("country") or "").strip().upper()
                if cval and not COUNTRY_RE.match(cval):
                    raise ValueError("Country must be a 2-letter ISO code (e.g. PH, US, JP)")
                tm["country"] = cval
            if "language" in nt:
                lval = str(nt.get("language") or "").strip().lower()
                if lval and not LANG_RE.match(lval):
                    raise ValueError("Language must be a 2-letter ISO code (e.g. tl, en, ko)")
                tm["language"] = lval
        C = d["cleanup"]
        if isinstance(c.get("enabled"), bool):
            C["enabled"] = c["enabled"]
        C["idle_hours"] = _num(c.get("idle_hours", C["idle_hours"]), 0.25, 24 * 30, C["idle_hours"])
        C["max_gb"] = _num(c.get("max_gb", C["max_gb"]), 0, 100000, C["max_gb"])
        _save()
        return settings()


# ---------- users (profiles: optional PIN, maturity filter, private data & prefs) ----------
# Each user's watchlist, watch progress, search history and playback prefs live in user_data[<uid>];
# downloads record their owners. Nothing per-user is ever returned for another user. PIN hashes are
# stored server-side only (PBKDF2-SHA256) and never returned to browsers.

ROLES = ("admin", "member")
MATURITIES = ("all", "teen", "kids")
NAME_RE = re.compile(r"^[^\x00-\x1f<>]{1,24}$")
AVATAR_RE = re.compile(r"^[a-z0-9_-]{0,24}$")
PIN_RE = re.compile(r"^\d{4,8}$")
PIN_ITERS = 120_000


def _clean_avatar(val):
    s = str(val or "").strip().lower()
    if not AVATAR_RE.match(s):
        raise ValueError("Invalid avatar")
    return s


def _hash_pin(pin):
    pin = str(pin or "").strip()
    if not PIN_RE.match(pin):
        raise ValueError("PIN must be 4-8 digits")
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt, PIN_ITERS)
    return f"pbkdf2:{salt.hex()}:{dk.hex()}"


def _check_pin(pin, stored):
    if not stored:
        return True
    parts = str(stored).split(":")
    if len(parts) != 3 or parts[0] != "pbkdf2":
        return False
    try:
        salt = bytes.fromhex(parts[1])
        want = bytes.fromhex(parts[2])
    except ValueError:
        return False
    got = hashlib.pbkdf2_hmac("sha256", str(pin or "").strip().encode("utf-8"), salt, PIN_ITERS)
    return hmac.compare_digest(got, want)


def _public_user(u):
    return {
        "id": u["id"],
        "name": u["name"],
        "role": u["role"],
        "created": u.get("created", 0),
        "maturity": u.get("maturity") if u.get("maturity") in MATURITIES else "all",
        "has_pin": bool(u.get("pin_hash")),
        "avatar": u.get("avatar") or "",
    }


def users():
    with _lock:
        return [_public_user(u) for u in _load().get("users") or []]


def get_user(uid):
    with _lock:
        u = next((x for x in _load().get("users") or [] if x["id"] == uid), None)
        return _public_user(u) if u else None


def get_user_by_cookie(token):
    """Validate rp_user cookie (format 'u-xxxx' when no PIN, or 'u-xxxx.<pin_ver>' when PIN-locked)."""
    if not token:
        return None
    uid, _, ver = str(token).partition(".")
    with _lock:
        u = next((x for x in _load().get("users") or [] if x["id"] == uid), None)
        if not u:
            return None
        if u.get("pin_hash"):
            expected = u.get("pin_ver") or ""
            if not expected or not hmac.compare_digest(ver, expected):
                return None
        return _public_user(u)


def session_token(uid, pin=None):
    """Verify optional PIN and return (public_user, cookie_value) or raise ValueError/PermissionError."""
    with _lock:
        u = next((x for x in _load().get("users") or [] if x["id"] == uid), None)
        if not u:
            raise ValueError("No such profile")
        if u.get("pin_hash"):
            if not pin:
                raise PermissionError("PIN required")
            if not _check_pin(pin, u["pin_hash"]):
                raise PermissionError("Wrong PIN")
            ver = u.get("pin_ver")
            if not ver:
                ver = u["pin_ver"] = os.urandom(8).hex()
                _save()
            return _public_user(u), f"{u['id']}.{ver}"
        return _public_user(u), u["id"]


def _udata(d, uid):
    ud = d.setdefault("user_data", {}).setdefault(uid, {})
    ud.setdefault("watchlist", [])
    ud.setdefault("progress", {})
    ud.setdefault("recent", [])
    return ud


def user_prefs(uid):
    """Effective playback preferences for a profile (global defaults + per-profile overrides)."""
    with _lock:
        d = _load()
        base = copy.deepcopy(d["prefs"])
        ov = (d.get("user_data") or {}).get(uid, {}).get("prefs")
        if isinstance(ov, dict):
            base.update(ov)
        return base


def save_user_prefs(uid, new_prefs):
    with _lock:
        d = _load()
        if not any(u["id"] == uid for u in d.get("users") or []):
            raise ValueError("No such profile")
        ud = _udata(d, uid)
        cur = copy.deepcopy(d["prefs"])
        if isinstance(ud.get("prefs"), dict):
            cur.update(ud["prefs"])
        ud["prefs"] = _clean_prefs(new_prefs, cur)
        _save()
        return copy.deepcopy(ud["prefs"])


def _clean_name(name, d, skip_id=None):
    name = " ".join(str(name or "").split())
    if not NAME_RE.match(name):
        raise ValueError("Names are 1-24 characters")
    if any(u["name"].lower() == name.lower() and u["id"] != skip_id for u in d.get("users") or []):
        raise ValueError(f"There is already a profile called {name}")
    return name


def create_user(name, role="member", maturity="all", pin=None, avatar=""):
    with _lock:
        d = _load()
        d.setdefault("users", [])
        first = not d["users"]
        if len(d["users"]) >= 30:
            raise ValueError("At most 30 profiles")
        mat = maturity if maturity in MATURITIES else "all"
        av = _clean_avatar(avatar)
        u = {"id": "u-" + os.urandom(5).hex(), "name": _clean_name(name, d),
             "role": "admin" if first else (role if role in ROLES else "member"),
             "maturity": "all" if first else mat, "avatar": av, "created": int(time.time())}
        if pin:
            u["pin_hash"] = _hash_pin(pin)
            u["pin_ver"] = os.urandom(8).hex()
        d["users"].append(u)
        ud = _udata(d, u["id"])
        if first:  # adopt everything from before profiles existed
            ud["watchlist"] = d.pop("watchlist", []) or []
            ud["progress"] = d.pop("progress", {}) or {}
            for t in d.get("torrents", {}).values():
                t.setdefault("owners", [u["id"]])
        _save()
        return _public_user(u)


def update_user(uid, name=None, role=None, maturity=None, pin=None, clear_pin=False, avatar=None):
    with _lock:
        d = _load()
        u = next((x for x in d.get("users") or [] if x["id"] == uid), None)
        if not u:
            raise ValueError("No such profile")
        if name is not None:
            u["name"] = _clean_name(name, d, skip_id=uid)
        if role is not None:
            if role not in ROLES:
                raise ValueError("Unknown access type")
            if u["role"] == "admin" and role != "admin" and sum(x["role"] == "admin" for x in d["users"]) == 1:
                raise ValueError("Keep at least one admin")
            u["role"] = role
        if maturity is not None:
            if maturity not in MATURITIES:
                raise ValueError("Unknown age limit")
            u["maturity"] = maturity
        if avatar is not None:
            u["avatar"] = _clean_avatar(avatar)
        if clear_pin:
            u.pop("pin_hash", None)
            u.pop("pin_ver", None)
        elif pin is not None and str(pin).strip():
            u["pin_hash"] = _hash_pin(pin)
            u["pin_ver"] = os.urandom(8).hex()  # invalidate older cookies on PIN change
        _save()
        return _public_user(u)


def delete_user(uid):
    """Remove a profile and its private data; returns the downloads only it owned (for the caller to stop)."""
    with _lock:
        d = _load()
        u = next((x for x in d.get("users") or [] if x["id"] == uid), None)
        if not u:
            raise ValueError("No such profile")
        if u["role"] == "admin" and sum(x["role"] == "admin" for x in d["users"]) == 1:
            raise ValueError("Keep at least one admin")
        d["users"] = [x for x in d["users"] if x["id"] != uid]
        d.get("user_data", {}).pop(uid, None)
        orphans = []
        for ih, t in d.get("torrents", {}).items():
            if uid in t.get("owners", []):
                t["owners"] = [o for o in t["owners"] if o != uid]
                if not t["owners"]:
                    orphans.append(ih)
        _save()
        return orphans


# ---------- search history (per user) ----------

def recent(uid):
    with _lock:
        return list(_udata(_load(), uid)["recent"])


def set_recent(uid, items):
    clean = []
    for q in items if isinstance(items, list) else []:
        q = " ".join(str(q).split())[:100]
        if q and q.lower() not in (x.lower() for x in clean):
            clean.append(q)
    with _lock:
        _udata(_load(), uid)["recent"] = clean[:8]
        _save()
        return clean[:8]


# ---------- watchlist (per user) ----------

def _clean_item(it):
    return {k: str(it.get(k) or "")[:300] for k in ("type", "id", "name", "poster", "year")}


def watchlist(uid):
    with _lock:
        return copy.deepcopy(_udata(_load(), uid)["watchlist"])


def set_watchlist(uid, item, on):
    with _lock:
        ud = _udata(_load(), uid)
        it = _clean_item(item)
        key = f"{it['type']}:{it['id']}"
        ud["watchlist"] = [w for w in ud["watchlist"] if w.get("key") != key]
        if on:
            ud["watchlist"].insert(0, {**it, "key": key, "added": int(time.time())})
            ud["watchlist"] = ud["watchlist"][:500]
        _save()
        return copy.deepcopy(ud["watchlist"])


# ---------- progress (per user) ----------

def _clean_ctx(ctx):
    ctx = ctx or {}
    out = {k: str(ctx.get(k) or "")[:300] for k in ("type", "id", "name", "poster", "background", "label")}
    for k in ("season", "episode", "ep"):
        if isinstance(ctx.get(k), int):
            out[k] = ctx[k]
    return out


def progress_key(ctx):
    t, i = ctx.get("type"), ctx.get("id")
    if not t or not i:
        return None
    if t == "series" and "season" in ctx and "episode" in ctx:
        return f"series:{i}:{ctx['season']}:{ctx['episode']}"
    if t == "anime" and "ep" in ctx:
        return f"anime:{i}:{ctx['ep']}"
    return f"{t}:{i}"


def set_progress(uid, ctx, pos, dur):
    ctx = _clean_ctx(ctx)
    key = progress_key(ctx)
    if not key:
        raise ValueError("missing title context")
    pos, dur = _num(pos, 0, 1e6, 0), _num(dur, 0, 1e6, 0)
    with _lock:
        prog = _udata(_load(), uid)["progress"]
        pct = round(100 * pos / dur, 1) if dur else 0
        old = prog.get(key) or {}
        prog[key] = {"pos": pos, "dur": dur, "pct": pct, "watched": pct >= 90 or bool(old.get("watched")),
                     "updated": int(time.time()), "ctx": ctx}
        if len(prog) > 1000:  # keep the newest
            for k in sorted(prog, key=lambda k: prog[k]["updated"])[:200]:
                del prog[k]
        _save()
        return {"key": key, **prog[key]}


def progress(uid, prefix=None):
    with _lock:
        prog = _udata(_load(), uid)["progress"]
        items = [{"key": k, **v} for k, v in prog.items() if not prefix or k.startswith(prefix)]
    return sorted(items, key=lambda x: x["updated"], reverse=True)


def remove_progress(uid, key):
    with _lock:
        _udata(_load(), uid)["progress"].pop(key, None)
        _save()


# ---------- torrents (context + last access, for cleanup and resume) ----------

def touch_torrent(ih, ctx=None, owner=None, file=None):
    with _lock:
        d = _load()
        t = d["torrents"].setdefault(ih, {"added": int(time.time())})
        t["last_access"] = int(time.time())
        if ctx:
            t["ctx"] = _clean_ctx(ctx)
        if owner and owner not in t.setdefault("owners", []):
            t["owners"].append(owner)
        if isinstance(file, dict) and isinstance(file.get("idx"), int):
            t["file"] = {"idx": file["idx"], "name": str(file.get("name") or "")[:500],
                         "size": int(file.get("size") or 0)}
        _save()


def drop_owner(ih, uid):
    """Remove a user from a download's owners; returns True if nobody owns it any more."""
    with _lock:
        t = _load()["torrents"].get(ih)
        if not t:
            return True
        t["owners"] = [o for o in t.get("owners", []) if o != uid]
        _save()
        return not t["owners"]


def touch_quiet(ih, every=60):
    """Mark a torrent as in use, writing to disk at most once a minute (called for every stream chunk)."""
    with _lock:
        t = _load()["torrents"].setdefault(ih, {"added": int(time.time())})
        now = int(time.time())
        if now - t.get("last_access", 0) >= every:
            t["last_access"] = now
            _save()


def torrent_info(ih):
    with _lock:
        return copy.deepcopy(_load()["torrents"].get(ih) or {})


def forget_torrent(ih):
    with _lock:
        if _load()["torrents"].pop(ih, None) is not None:
            _save()

"""Browse catalogue (movies + TV) from Cinemeta (default, no key) or optional TMDB API key,
plus anime from Kitsu. Responses are cached in memory for 30 minutes.
"""
import html
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

BASE = "https://v3-cinemeta.strem.io"
KITSU = "https://anime-kitsu.strem.fun"  # Stremio's Kitsu anime add-on: catalogues + episodes, no key
TMDB = "https://api.themoviedb.org/3"
TMDB_IMG = "https://image.tmdb.org/t/p/"
UA = "Mozilla/5.0 (X11; Linux x86_64) Reelpeer/1"
TYPES = ("movie", "series")
ANIME_CATS = {"trending": "kitsu-anime-trending", "airing": "kitsu-anime-airing",
              "popular": "kitsu-anime-popular", "rating": "kitsu-anime-rating"}
KITSU_RE = re.compile(r"^kitsu:\d{1,9}$")
CATS = ("top", "imdbRating", "year")
IMDB_RE = re.compile(r"^tt\d{5,10}$")
TMDB_RE = re.compile(r"^tmdb:\d{1,10}$")
ID_RE = re.compile(r"^(?:tt\d{5,10}|tmdb:\d{1,10})$")
STREMIO_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:._-]{0,120}$")
COUNTRY_RE = re.compile(r"^[A-Z]{2}$")
LANG_RE = re.compile(r"^[a-z]{2}$")

COUNTRIES = (
    ("AU", "Australia"),
    ("BR", "Brazil"),
    ("CA", "Canada"),
    ("CN", "China"),
    ("FR", "France"),
    ("DE", "Germany"),
    ("HK", "Hong Kong"),
    ("IN", "India"),
    ("ID", "Indonesia"),
    ("IT", "Italy"),
    ("JP", "Japan"),
    ("MX", "Mexico"),
    ("PH", "Philippines"),
    ("KR", "South Korea"),
    ("ES", "Spain"),
    ("TW", "Taiwan"),
    ("TH", "Thailand"),
    ("TR", "Turkey"),
    ("GB", "United Kingdom"),
    ("US", "United States"),
)

LANGUAGES = (
    ("zh", "Chinese"),
    ("en", "English"),
    ("fr", "French"),
    ("de", "German"),
    ("hi", "Hindi"),
    ("id", "Indonesian"),
    ("it", "Italian"),
    ("ja", "Japanese"),
    ("ko", "Korean"),
    ("pt", "Portuguese"),
    ("es", "Spanish"),
    ("tl", "Tagalog / Filipino"),
    ("ta", "Tamil"),
    ("te", "Telugu"),
    ("th", "Thai"),
    ("tr", "Turkish"),
)

_cache, _lock = {}, threading.Lock()


def normalize_country(val):
    s = str(val or "").strip().upper()
    if not s or s == "ALL":
        return ""
    if not COUNTRY_RE.match(s):
        raise ValueError("Country must be a 2-letter ISO code (e.g. PH, US, JP)")
    return s


def normalize_language(val):
    s = str(val or "").strip().lower()
    if not s or s == "all":
        return ""
    if not LANG_RE.match(s):
        raise ValueError("Language must be a 2-letter ISO code (e.g. tl, en, ko)")
    return s

KIDS_CERTS = {"G", "TV-Y", "TV-Y7", "TV-Y7-FV", "TV-G", "PG", "TV-PG", "U", "ALL", "0", "6", "7"}
TEEN_CERTS = KIDS_CERTS | {"PG-13", "PG13", "PG12", "TV-14", "R-13", "12", "12A", "12+", "13", "13+", "14", "14A", "UA", "U/A 13+", "M"}
KIDS_BLOCK_GENRES = {"horror", "crime", "thriller", "war", "war & politics", "romance", "ecchi", "hentai",
                     "seinen", "gore", "psychological", "erotica", "adult"}
TEEN_BLOCK_GENRES = {"ecchi", "hentai", "erotica", "adult"}

# TMDB /discover/movie certification caps by country: (cert_country, kids_lte, teen_lte).
TMDB_MOVIE_CERTS = {
    "AU": ("AU", "PG", "M"),
    "CA": ("CA", "PG", "14A"),
    "DE": ("DE", "6", "12"),
    "FR": ("FR", "U", "12"),
    "GB": ("GB", "PG", "12A"),
    "IN": ("IN", "U", "UA"),
    "JP": ("JP", "G", "PG12"),
    "KR": ("KR", "ALL", "12"),
    "PH": ("PH", "PG", "R-13"),
    "US": ("US", "PG", "PG-13"),
}


def maturity_of(cert):
    """Map MPAA / TV / Kitsu rating string to 'kids', 'teen', 'adult', or '' (unknown)."""
    c = (cert or "").strip().upper()
    if not c:
        return ""
    if c in KIDS_CERTS:
        return "kids"
    if c in TEEN_CERTS:
        return "teen"
    return "adult"


def maturity_allowed(item_maturity, profile_maturity, genres=None):
    """Return True if a title with item_maturity/genres is allowed for profile_maturity."""
    pm = (profile_maturity or "all").lower()
    if pm == "all":
        return True
    gset = {str(g).strip().lower() for g in (genres or [])}
    im = (item_maturity or "").lower()
    if pm == "kids":
        if gset & KIDS_BLOCK_GENRES:
            return False
        return im in ("", "kids")
    if pm == "teen":
        if gset & TEEN_BLOCK_GENRES:
            return False
        return im in ("", "kids", "teen")
    return True


def clear_cache():
    with _lock:
        _cache.clear()


class CatalogError(Exception):
    pass


def _get(path, ttl=1800, base=BASE):
    url = base + path
    now = time.time()
    with _lock:
        hit = _cache.get(url)
        if hit and now - hit[0] < ttl:
            return hit[1]
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=15) as r:
            data = json.loads(r.read() or b"null")
    except (OSError, ValueError) as e:
        label = "Kitsu" if base == KITSU else ("Cinemeta" if base == BASE else "Addon")
        raise CatalogError("The catalogue (%s) is unreachable right now." % label) from e
    with _lock:
        if len(_cache) > 400:
            _cache.clear()
        _cache[url] = (now, data)
    return data


def _tmdb_active(tmdb):
    return isinstance(tmdb, dict) and bool(tmdb.get("enabled")) and bool((tmdb.get("apikey") or "").strip())


def _tmdb_get(path, key, params=None, ttl=1800):
    """Call TMDB v3 REST API. Accepts either a v3 API key or a v4 Bearer Read Access Token."""
    key = (key or "").strip()
    if not key:
        raise CatalogError("TMDB API key is missing.")
    q = dict(params or {})
    headers = {"User-Agent": UA, "Accept": "application/json"}
    if len(key) > 64 or "." in key:
        headers["Authorization"] = "Bearer " + key
    else:
        q["api_key"] = key
    qs = urllib.parse.urlencode({k: v for k, v in q.items() if v not in (None, "")})
    url = TMDB + path + (("?" + qs) if qs else "")
    cache_key = "tmdb:" + path + "?" + urllib.parse.urlencode(sorted((k, v) for k, v in (params or {}).items() if v not in (None, "")))
    now = time.time()
    if ttl > 0:
        with _lock:
            hit = _cache.get(cache_key)
            if hit and now - hit[0] < ttl:
                return hit[1]
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=15) as r:
            data = json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise CatalogError("TMDB rejected the API key.") from e
        if e.code == 404:
            raise CatalogError("Title not found on TMDB.") from e
        raise CatalogError(f"TMDB error ({e.code}).") from e
    except (OSError, ValueError) as e:
        raise CatalogError("TMDB is unreachable right now.") from e
    if ttl > 0:
        with _lock:
            if len(_cache) > 400:
                _cache.clear()
            _cache[cache_key] = (now, data)
    return data


def tmdb_test(key):
    """Validate a TMDB API key / Bearer token via /configuration."""
    d = _tmdb_get("/configuration", key, ttl=0)
    if not isinstance(d, dict) or "images" not in d:
        raise CatalogError("Unexpected response from TMDB.")
    return {"ok": True, "title": "TMDB"}


def _tmdb_genres(kind, key):
    mt = "tv" if kind == "series" else "movie"
    d = _tmdb_get(f"/genre/{mt}/list", key, {"language": "en-US"}, ttl=86400) or {}
    return [(int(g["id"]), g["name"]) for g in d.get("genres") or [] if g.get("id") and g.get("name")]


def _tmdb_item(m, kind, gmap):
    is_tv = kind == "series"
    title = m.get("name") if is_tv else m.get("title")
    date = (m.get("first_air_date") if is_tv else m.get("release_date")) or ""
    gids = m.get("genre_ids") or []
    genres = [gmap[i] for i in gids if i in gmap][:3] or [g["name"] for g in (m.get("genres") or []) if g.get("name")][:3]
    vote = m.get("vote_average")
    rating = f"{float(vote):.1f}" if vote and float(vote) > 0 else ""
    poster = (TMDB_IMG + "w342" + m["poster_path"]) if m.get("poster_path") else ""
    bg = (TMDB_IMG + "w1280" + m["backdrop_path"]) if m.get("backdrop_path") else ""
    return {
        "id": f"tmdb:{m['id']}", "type": kind, "name": _t(title or ""),
        "year": date[:4], "poster": poster, "rating": rating, "genres": genres,
        "background": bg, "blurb": _t(m.get("overview") or "")[:160],
    }


def _tmdb_cert_movie(doc, country=""):
    rel = (doc.get("release_dates") or {}).get("results") or []
    order = []
    if country:
        order.append(country.upper())
    if "US" not in order:
        order.append("US")
    order.append(None)
    for want in order:
        for entry in rel:
            if want and entry.get("iso_3166_1") != want:
                continue
            for r in entry.get("release_dates") or []:
                c = (r.get("certification") or "").strip()
                if c:
                    return c
    return ""


def _tmdb_cert_tv(doc, country=""):
    res = (doc.get("content_ratings") or {}).get("results") or []
    order = []
    if country:
        order.append(country.upper())
    if "US" not in order:
        order.append("US")
    order.append(None)
    for want in order:
        for entry in res:
            if want and entry.get("iso_3166_1") != want:
                continue
            c = (entry.get("rating") or "").strip()
            if c:
                return c
    return ""


def _tmdb_catalog(kind, key, cat="top", genre="", skip=0, search="", max_maturity="all", country="", language=""):
    mt = "tv" if kind == "series" else "movie"
    glist = _tmdb_genres(kind, key)
    gmap = dict(glist)
    g_by_name = {name.lower(): gid for gid, name in glist}
    page = max(1, int(skip // 20) + 1)
    country = normalize_country(country)
    language = normalize_language(language)
    if search:
        d = _tmdb_get(f"/search/{mt}", key, {"query": search, "page": page, "include_adult": "false"})
    else:
        params = {"page": page, "include_adult": "false", "language": "en-US"}
        if country:
            params["with_origin_country"] = country
        if language:
            params["with_original_language"] = language
        if cat == "imdbRating":
            params["sort_by"] = "vote_average.desc"
            # Regional / non-English titles have fewer TMDB votes than global blockbusters.
            params["vote_count.gte"] = "25" if (country or language) else "300"
        elif cat == "year":
            yr = genre or time.strftime("%Y")
            params["sort_by"] = "popularity.desc"
            params["first_air_date_year" if mt == "tv" else "primary_release_year"] = yr
        else:
            params["sort_by"] = "popularity.desc"
        if genre and cat != "year":
            gid = g_by_name.get(genre.lower())
            if gid:
                params["with_genres"] = str(gid)
        if max_maturity == "kids":
            if mt == "movie":
                cc, klte, _ = TMDB_MOVIE_CERTS.get(country, TMDB_MOVIE_CERTS["US"])
                params["certification_country"] = cc
                params["certification.lte"] = klte
            else:
                if not params.get("with_genres"):
                    params["with_genres"] = "10762|10751|16"
                params["without_genres"] = "80,10768"
        elif max_maturity == "teen" and mt == "movie":
            cc, _, tlte = TMDB_MOVIE_CERTS.get(country, TMDB_MOVIE_CERTS["US"])
            params["certification_country"] = cc
            params["certification.lte"] = tlte
        d = _tmdb_get(f"/discover/{mt}", key, params)
    items = [_tmdb_item(m, kind, gmap) for m in (d or {}).get("results") or [] if m.get("id")]
    if max_maturity in ("kids", "teen"):
        items = [it for it in items if maturity_allowed("", max_maturity, it.get("genres"))]
    return items


def _tmdb_meta(kind, mid, key, country=""):
    mt = "tv" if kind == "series" else "movie"
    if IMDB_RE.match(mid):
        found = _tmdb_get(f"/find/{mid}", key, {"external_source": "imdb_id"}) or {}
        hits = found.get("tv_results" if mt == "tv" else "movie_results") or []
        if not hits:
            raise CatalogError("Title not found on TMDB.")
        tid = hits[0]["id"]
    elif TMDB_RE.match(mid):
        tid = int(mid.split(":")[1])
    else:
        raise ValueError("bad title id")
    append = "external_ids,credits,videos," + ("content_ratings" if mt == "tv" else "release_dates")
    m = _tmdb_get(f"/{mt}/{tid}", key, {"append_to_response": append, "language": "en-US"}) or {}
    if not m.get("id"):
        raise CatalogError("Title not found.")
    imdb_id = (m.get("external_ids") or {}).get("imdb_id") or (mid if IMDB_RE.match(mid) else "")
    vids = (m.get("videos") or {}).get("results") or []
    tr = next((v.get("key") for v in vids if v.get("site") == "YouTube" and v.get("type") == "Trailer" and v.get("key")), "")
    if not tr:
        tr = next((v.get("key") for v in vids if v.get("site") == "YouTube" and v.get("key")), "")
    cred = m.get("credits") or {}
    cast = [_t(c.get("name") or "") for c in (cred.get("cast") or [])[:6] if c.get("name")]
    directors = [_t(c.get("name") or "") for c in (cred.get("crew") or []) if c.get("job") == "Director" and c.get("name")][:2]
    if not directors and mt == "tv":
        directors = [_t(c.get("name") or "") for c in (m.get("created_by") or [])[:2] if c.get("name")]
    cert = _tmdb_cert_tv(m, country) if mt == "tv" else _tmdb_cert_movie(m, country)
    rt = m.get("runtime") or ((m.get("episode_run_time") or [0])[0] if mt == "tv" else 0)
    base = _tmdb_item(m, kind, {})
    base["id"] = imdb_id if IMDB_RE.match(imdb_id or "") else f"tmdb:{tid}"
    out = {
        **base,
        "imdb_id": imdb_id if IMDB_RE.match(imdb_id or "") else "",
        "tmdb_id": tid,
        "cert": cert,
        "maturity": maturity_of(cert),
        "description": _t(m.get("overview") or ""),
        "runtime": f"{int(rt)} min" if rt else "",
        "cast": cast,
        "director": directors,
        "trailer": tr,
        "seasons": [],
    }
    if kind == "series":
        snums = [int(s["season_number"]) for s in (m.get("seasons") or [])
                 if s.get("season_number") is not None and (s.get("episode_count") or 0) > 0]
        order = sorted(k for k in snums if k > 0)[:15] + ([0] if 0 in snums else [])

        def _fetch_season(sn):
            try:
                sd = _tmdb_get(f"/tv/{tid}/season/{sn}", key, {"language": "en-US"}) or {}
            except CatalogError:
                return sn, []
            eps = []
            for e in sd.get("episodes") or []:
                en = e.get("episode_number")
                if not isinstance(en, int):
                    continue
                eps.append({
                    "s": sn, "e": en,
                    "name": _t(e.get("name") or f"Episode {en}"),
                    "released": (e.get("air_date") or "")[:10],
                    "overview": _t(e.get("overview") or "")[:300],
                    "thumb": (TMDB_IMG + "w300" + e["still_path"]) if e.get("still_path") else "",
                })
            return sn, sorted(eps, key=lambda x: x["e"])

        if order:
            with ThreadPoolExecutor(min(6, len(order))) as ex:
                got = dict(ex.map(_fetch_season, order))
            out["seasons"] = [{"season": sn, "episodes": got[sn]} for sn in order if got.get(sn)]
    return out


def options(tmdb=None, max_maturity="all"):
    """{"movie": {"top": [genres], "imdbRating": [genres], "year": [years]}, "series": {...}}"""
    blocked = KIDS_BLOCK_GENRES if max_maturity == "kids" else (TEEN_BLOCK_GENRES if max_maturity == "teen" else set())
    keep_g = lambda lst: [g for g in lst if str(g).strip().lower() not in blocked]  # noqa: E731
    out = {t: {} for t in TYPES}
    out["anime"] = {}
    try:
        for c in (_get("/manifest.json", ttl=86400, base=KITSU) or {}).get("catalogs") or []:
            cat = next((k for k, v in ANIME_CATS.items() if v == c.get("id")), None)
            for e in c.get("extra") or [] if cat else []:
                if e.get("name") == "genre" and e.get("options"):
                    out["anime"][cat] = keep_g([g for g in e["options"] if g not in ("Hentai", "Yaoi", "Yuri", "Ecchi")])
    except CatalogError:
        pass
    if _tmdb_active(tmdb):
        key = tmdb["apikey"]
        yr = int(time.strftime("%Y"))
        years = [str(y) for y in range(yr, 1979, -1)]
        for t in TYPES:
            try:
                gnames = keep_g([name for _, name in _tmdb_genres(t, key)])
                out[t] = {"top": gnames, "imdbRating": gnames, "year": years}
            except CatalogError:
                pass
        if out["movie"] or out["series"]:
            return out
    for c in (_get("/manifest.json", ttl=86400) or {}).get("catalogs") or []:
        if c.get("type") in TYPES and c.get("id") in CATS:
            for e in c.get("extra") or []:
                if e.get("name") == "genre" and e.get("options"):
                    out[c["type"]][c["id"]] = e["options"] if c.get("id") == "year" else keep_g(e["options"])
    return out


def _t(x):
    """Cinemeta text sometimes carries HTML entities (O&apos;Dea)."""
    return html.unescape(x) if isinstance(x, str) else x


def _item(m):
    return {"id": m.get("imdb_id") or m.get("id"), "type": m.get("type"), "name": _t(m.get("name") or ""),
            "year": str(m.get("releaseInfo") or m.get("year") or ""), "poster": m.get("poster") or "",
            "rating": m.get("imdbRating") or "", "genres": (m.get("genres") or m.get("genre") or [])[:3],
            "background": m.get("background") or "", "blurb": _t(m.get("description") or "")[:160]}


def _anime_item(m):
    it = _item(m)
    it.update(id=m.get("id"), type="anime", aliases=[_t(a) for a in (m.get("aliases") or [])][:6])
    return it


def anime_catalog(cat="trending", genre="", skip=0, search=""):
    if search:
        path = f"/catalog/anime/kitsu-anime-list/search={urllib.parse.quote(search)}.json"
    else:
        if cat not in ANIME_CATS:
            raise ValueError("unknown category")
        extra = ([f"genre={urllib.parse.quote(genre)}"] if genre and cat != "trending" else []) + \
                ([f"skip={int(skip)}"] if skip and cat != "trending" else [])
        path = f"/catalog/anime/{ANIME_CATS[cat]}" + ("/" + "&".join(extra) if extra else "") + ".json"
    metas = (_get(path, base=KITSU) or {}).get("metas") or []
    return [_anime_item(m) for m in metas if KITSU_RE.match(m.get("id") or "")]


def anime_meta(mid):
    if not KITSU_RE.match(mid or ""):
        raise ValueError("bad title id")
    m = (_get(f"/meta/anime/{mid}.json", base=KITSU) or {}).get("meta")
    if not m:
        raise CatalogError("Title not found.")
    trailer = next((t.get("source") for t in m.get("trailers") or [] if t.get("source")), "")
    eps = []
    for v in m.get("videos") or []:
        try:
            e = int(v.get("episode"))
        except (TypeError, ValueError):
            continue
        eps.append({"s": 1, "e": e, "name": _t(v.get("title") or v.get("name") or f"Episode {e}"),
                    "released": (v.get("released") or "")[:10], "overview": _t(v.get("overview") or "")[:300],
                    "thumb": v.get("thumbnail") or "", "imdbS": v.get("imdbSeason"), "imdbE": v.get("imdbEpisode"),
                    "abs": v.get("absoluteEpisode")})
    eps.sort(key=lambda x: x["e"])
    cert = (m.get("ageRating") or "").strip()
    return {**_anime_item(m), "description": _t(m.get("description") or ""), "runtime": m.get("runtime") or "",
            "background": m.get("background") or "", "cast": [], "director": [], "trailer": trailer,
            "cert": cert, "maturity": maturity_of(cert),
            "animeType": m.get("animeType") or "", "seasons": [{"season": 1, "episodes": eps}] if eps else []}


def catalog(kind, cat="top", genre="", skip=0, search="", tmdb=None, max_maturity="all", country=None, language=None):
    if kind == "anime":
        items = anime_catalog(cat, genre, skip, search)
        return [it for it in items if maturity_allowed("", max_maturity, it.get("genres"))] if max_maturity != "all" else items
    if kind not in TYPES:
        raise ValueError("type must be movie or series")
    if _tmdb_active(tmdb):
        eff_country = (tmdb or {}).get("country", "") if country is None else country
        eff_lang = (tmdb or {}).get("language", "") if language is None else language
        return _tmdb_catalog(kind, tmdb["apikey"], cat, genre, skip, search, max_maturity=max_maturity,
                             country=eff_country, language=eff_lang)
    if search:
        path = f"/catalog/{kind}/top/search={urllib.parse.quote(search)}.json"
    else:
        if cat not in CATS:
            raise ValueError("unknown category")
        if cat == "year" and not genre:
            genre = time.strftime("%Y")
        extra = []
        if genre:
            extra.append("genre=" + urllib.parse.quote(genre))
        if skip:
            extra.append(f"skip={int(skip)}")
        path = f"/catalog/{kind}/{cat}" + ("/" + "&".join(extra) if extra else "") + ".json"
    metas = (_get(path) or {}).get("metas") or []
    items = [_item(m) for m in metas if IMDB_RE.match(m.get("imdb_id") or m.get("id") or "")]
    return [it for it in items if maturity_allowed("", max_maturity, it.get("genres"))] if max_maturity != "all" else items


def meta(kind, mid, tmdb=None):
    if kind == "anime":
        return anime_meta(mid)
    if kind not in TYPES or not ID_RE.match(mid or ""):
        raise ValueError("bad title id")
    if _tmdb_active(tmdb) or TMDB_RE.match(mid):
        key = (tmdb or {}).get("apikey") or ""
        if not key:
            raise CatalogError("TMDB API key is required for TMDB titles.")
        return _tmdb_meta(kind, mid, key, country=(tmdb or {}).get("country", ""))
    m = (_get(f"/meta/{kind}/{mid}.json") or {}).get("meta")
    if not m:
        raise CatalogError("Title not found.")
    trailer = next((t.get("ytId") for t in m.get("trailerStreams") or [] if t.get("ytId")), "")
    out = {**_item(m), "imdb_id": mid, "cert": "", "maturity": "",
           "description": _t(m.get("description") or ""), "runtime": m.get("runtime") or "",
           "background": m.get("background") or "", "cast": [_t(x) for x in (m.get("cast") or [])[:6]],
           "director": [_t(x) for x in (m.get("director") or [])[:2]], "trailer": trailer, "seasons": []}
    if kind == "series":
        seasons = {}
        for v in m.get("videos") or []:
            try:
                s, e = int(v.get("season")), int(v.get("episode") or v.get("number"))
            except (TypeError, ValueError):
                continue
            seasons.setdefault(s, []).append({
                "s": s, "e": e, "name": _t(v.get("name") or v.get("title") or f"Episode {e}"),
                "released": (v.get("released") or v.get("firstAired") or "")[:10],
                "overview": _t(v.get("overview") or v.get("description") or "")[:300],
                "thumb": v.get("thumbnail") or ""})
        order = sorted(k for k in seasons if k > 0) + ([0] if 0 in seasons else [])  # specials last
        out["seasons"] = [{"season": k, "episodes": sorted(seasons[k], key=lambda x: x["e"])} for k in order]
    return out


def _addon_item(m, kind, addon_id):
    mid = str(m.get("imdb_id") or m.get("id") or "").strip()
    if not STREMIO_ID_RE.match(mid):
        return None
    raw_g = m.get("genres") or m.get("genre") or []
    genres = [_t(str(g)) for g in raw_g if g][:4] if isinstance(raw_g, list) else []
    item = {
        "id": mid,
        "type": kind,
        "name": _t(str(m.get("name") or mid)),
        "year": str(m.get("releaseInfo") or m.get("year") or ""),
        "poster": str(m.get("poster") or ""),
        "rating": str(m.get("imdbRating") or ""),
        "genres": genres,
        "background": str(m.get("background") or ""),
        "blurb": _t(str(m.get("description") or ""))[:160],
        "addon_id": addon_id,
    }
    if kind == "anime" and isinstance(m.get("aliases"), list):
        item["aliases"] = [_t(str(a)) for a in m["aliases"] if a][:6]
    return item


def addon_catalog(base_url, raw_type, cat_id, kind, addon_id, genre="", skip=0, search="", max_maturity="all"):
    """Fetch a catalog from a user-configured Stremio addon and normalize into Reelpeer items."""
    extra = []
    if search:
        extra.append("search=" + urllib.parse.quote(str(search).strip()))
    else:
        if genre:
            extra.append("genre=" + urllib.parse.quote(str(genre)))
        if skip:
            extra.append(f"skip={int(skip)}")
    path = f"/catalog/{urllib.parse.quote(raw_type, safe='')}/{urllib.parse.quote(cat_id, safe='')}"
    if extra:
        path += "/" + "&".join(extra)
    path += ".json"
    metas = (_get(path, ttl=300, base=base_url) or {}).get("metas") or []
    items = []
    for m in metas:
        if not isinstance(m, dict):
            continue
        it = _addon_item(m, kind, addon_id)
        if it:
            items.append(it)
    if max_maturity != "all":
        items = [it for it in items if maturity_allowed("", max_maturity, it.get("genres"))]
    return items


def addon_meta(base_url, raw_type, mid, kind, addon_id):
    """Fetch title metadata from a user-configured Stremio addon."""
    if not STREMIO_ID_RE.match(mid or ""):
        raise ValueError("bad title id")
    path = f"/meta/{urllib.parse.quote(raw_type, safe='')}/{urllib.parse.quote(mid, safe=':')}.json"
    m = (_get(path, ttl=1800, base=base_url) or {}).get("meta")
    if not isinstance(m, dict):
        raise CatalogError("Title not found.")
    base_it = _addon_item(m, kind, addon_id) or {"id": mid, "type": kind, "name": _t(str(m.get("name") or mid)),
                                                  "year": "", "poster": "", "rating": "", "genres": [],
                                                  "background": "", "blurb": "", "addon_id": addon_id}
    trailer = next((t.get("ytId") or t.get("source") for t in (m.get("trailerStreams") or m.get("trailers") or [])
                    if isinstance(t, dict) and (t.get("ytId") or t.get("source"))), "")
    cert = str(m.get("ageRating") or m.get("certification") or "").strip()
    out = {
        **base_it,
        "imdb_id": mid if IMDB_RE.match(mid) else (str(m.get("imdb_id") or "") if IMDB_RE.match(str(m.get("imdb_id") or "")) else ""),
        "cert": cert,
        "maturity": maturity_of(cert),
        "description": _t(str(m.get("description") or "")),
        "runtime": str(m.get("runtime") or ""),
        "cast": [_t(str(x)) for x in (m.get("cast") or [])[:6] if x],
        "director": [_t(str(x)) for x in (m.get("director") or [])[:2] if x],
        "trailer": str(trailer or ""),
        "seasons": [],
    }
    if kind == "anime":
        eps = []
        for v in m.get("videos") or []:
            if not isinstance(v, dict):
                continue
            try:
                e = int(v.get("episode") or v.get("number"))
            except (TypeError, ValueError):
                continue
            eps.append({
                "s": 1, "e": e,
                "name": _t(str(v.get("title") or v.get("name") or f"Episode {e}")),
                "released": str(v.get("released") or v.get("firstAired") or "")[:10],
                "overview": _t(str(v.get("overview") or v.get("description") or ""))[:300],
                "thumb": str(v.get("thumbnail") or ""),
                "imdbS": v.get("imdbSeason"),
                "imdbE": v.get("imdbEpisode"),
                "abs": v.get("absoluteEpisode"),
            })
        eps.sort(key=lambda x: x["e"])
        if eps:
            out["seasons"] = [{"season": 1, "episodes": eps}]
    elif kind == "series":
        seasons = {}
        for v in m.get("videos") or []:
            if not isinstance(v, dict):
                continue
            try:
                s = int(v.get("season"))
                e = int(v.get("episode") or v.get("number"))
            except (TypeError, ValueError):
                continue
            seasons.setdefault(s, []).append({
                "s": s, "e": e,
                "name": _t(str(v.get("name") or v.get("title") or f"Episode {e}")),
                "released": str(v.get("released") or v.get("firstAired") or "")[:10],
                "overview": _t(str(v.get("overview") or v.get("description") or ""))[:300],
                "thumb": str(v.get("thumbnail") or ""),
            })
        order = sorted(k for k in seasons if k > 0) + ([0] if 0 in seasons else [])
        out["seasons"] = [{"season": k, "episodes": sorted(seasons[k], key=lambda x: x["e"])} for k in order]
    return out


def episode_match(name, season, episode):
    """True if a file/torrent name looks like the given episode (S01E02, 1x02, ...)."""
    s, e = int(season), int(episode)
    return bool(re.search(rf"(?i)(?:s0*{s}[ ._-]*e0*{e}(?!\d)|(?<!\d){s}x0*{e}(?!\d))", name))


def anime_episode_match(name, episode):
    """Anime-style absolute numbering: '[Group] Show - 05 (1080p)', 'Show - 05v2', 'Show E05', 'Show 05 [..]'."""
    e = int(episode)
    base = os.path.basename(name)
    return bool(re.search(rf"(?i)(?:\s-\s*|\b(?:e|ep|episode)\s*|[\s_](?=0*{e}[\s_.\[(]))0*{e}(?:v\d)?(?=[\s_.\[(\]-]|$)", base))


def pick_episode(names, hint):
    """Index into names of the file for hint {season, episode, ep, abs}; None if nothing matches."""
    tests = []
    if hint.get("season") is not None and hint.get("episode") is not None:
        tests.append(lambda n: episode_match(n, hint["season"], hint["episode"]))
    for k in ("ep", "abs"):
        if hint.get(k) is not None:
            tests.append(lambda n, v=hint[k]: anime_episode_match(n, v))
    for t in tests:
        for i, n in enumerate(names):
            if t(n):
                return i
    return None


def next_episode(meta_dict, ctx, today=None):
    """Return info for the next released episode after ctx, or None if at the end.

    For series: advances within the current season, then into the next regular season (> 0),
    skipping specials (season 0) unless already watching specials.
    For anime: advances to the next episode number.
    """
    today = today or time.strftime("%Y-%m-%d")
    kind = (ctx or {}).get("type") or meta_dict.get("type")
    seasons = meta_dict.get("seasons") or []
    if not seasons:
        return None
    if kind == "anime":
        cur_ep = (ctx or {}).get("ep")
        if cur_ep is None:
            return None
        eps = sorted((seasons[0] or {}).get("episodes") or [], key=lambda x: x.get("e", 0))
        nxt = next((e for e in eps if e.get("e", 0) > int(cur_ep)), None)
        if not nxt or (nxt.get("released") and nxt["released"] > today):
            return None
        hint = {"ep": nxt["e"]}
        if isinstance(nxt.get("abs"), int):
            hint["abs"] = nxt["abs"]
        if isinstance(nxt.get("imdbS"), int) and isinstance(nxt.get("imdbE"), int):
            hint["season"], hint["episode"] = nxt["imdbS"], nxt["imdbE"]
        return {
            "ep": nxt["e"],
            "name": nxt.get("name") or f"Episode {nxt['e']}",
            "label": f"Episode {nxt['e']} · {nxt.get('name') or ''}".rstrip(" ·"),
            "short": f"Ep {nxt['e']}",
            "hint": hint,
            "ctx": {
                "type": "anime", "id": meta_dict["id"], "name": meta_dict.get("name") or "",
                "poster": meta_dict.get("poster") or "", "background": meta_dict.get("background") or "",
                "ep": nxt["e"], "label": f"Episode {nxt['e']} · {nxt.get('name') or ''}".rstrip(" ·"),
            },
        }
    if kind == "series":
        cur_s, cur_e = (ctx or {}).get("season"), (ctx or {}).get("episode")
        if cur_s is None or cur_e is None:
            return None
        cur_s, cur_e = int(cur_s), int(cur_e)
        ordered = [s for s in seasons if (s.get("season") == 0 if cur_s == 0 else (s.get("season") or 0) > 0)]
        ordered.sort(key=lambda s: s.get("season", 0))
        flat = []
        for s in ordered:
            for e in sorted(s.get("episodes") or [], key=lambda x: x.get("e", 0)):
                flat.append((s["season"], e))
        nxt = next(((sn, e) for sn, e in flat if (sn, e.get("e", 0)) > (cur_s, cur_e)), None)
        if not nxt:
            return None
        sn, ep = nxt
        if ep.get("released") and ep["released"] > today:
            return None
        code = f"S{sn:02d}E{ep['e']:02d}"
        label = f"{code} · {ep.get('name') or ''}".rstrip(" ·")
        return {
            "season": sn, "episode": ep["e"],
            "name": ep.get("name") or f"Episode {ep['e']}",
            "label": label, "short": code,
            "hint": {"season": sn, "episode": ep["e"]},
            "ctx": {
                "type": "series", "id": meta_dict["id"], "name": meta_dict.get("name") or "",
                "poster": meta_dict.get("poster") or "", "background": meta_dict.get("background") or "",
                "season": sn, "episode": ep["e"], "label": label,
            },
        }
    return None

"""On-the-fly HLS for files Safari can't play directly (MKV/AVI), so iPhones can watch in the page.

- Video is copied untouched when it's H.264 or HEVC (cheap); anything else is refused (use VLC).
- Audio is copied when AAC, otherwise converted to AAC stereo 192k.
- Output is fragmented-MP4 HLS (works for HEVC too) as an EVENT playlist: playback starts after the
  first segments and you can seek within what's been converted; ffmpeg runs much faster than
  real time once the data is downloaded.
- One ffmpeg per file, at most MAX_SESSIONS; idle sessions are killed and their files removed.
"""
import json
import os
import re
import shutil
import subprocess
import threading
import time

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
AVAILABLE = bool(FFMPEG and FFPROBE)
ROOT = os.path.expanduser(os.environ.get("HLS_DIR", "~/.cache/reelpeer-hls"))
IDLE_SECONDS = 15 * 60
MAX_SESSIONS = 2
SEG_SECONDS = 6
TEXT_SUBS = ("ass", "ssa", "subrip", "srt", "webvtt", "mov_text", "text")
SUB_SID_RE = re.compile(r"^[0-9a-f]{8,32}$")
LANG_NAMES = {
    "eng": "English", "en": "English", "jpn": "Japanese", "ja": "Japanese",
    "spa": "Spanish", "es": "Spanish", "fre": "French", "fra": "French", "fr": "French",
    "ger": "German", "deu": "German", "de": "German", "kor": "Korean", "ko": "Korean",
    "chi": "Chinese", "zho": "Chinese", "zh": "Chinese", "ita": "Italian", "it": "Italian",
    "por": "Portuguese", "pt": "Portuguese", "rus": "Russian", "ru": "Russian",
    "tgl": "Filipino", "tl": "Filipino", "fil": "Filipino", "ind": "Indonesian", "id": "Indonesian",
    "hin": "Hindi", "hi": "Hindi", "ara": "Arabic", "ar": "Arabic", "tha": "Thai", "th": "Thai",
    "vie": "Vietnamese", "vi": "Vietnamese", "dut": "Dutch", "nld": "Dutch", "nl": "Dutch",
    "pol": "Polish", "pl": "Polish", "tur": "Turkish", "tr": "Turkish", "und": "",
}

_sessions, _remux_subs, _lock = {}, {}, threading.Lock()
_probe_cache, _tracks_cache, _probe_lock = {}, {}, threading.Lock()
PROBE_TTL = 300


class HlsError(Exception):
    pass


def _lang_name(code):
    c = (code or "").strip().lower()
    if not c:
        return ""
    return LANG_NAMES.get(c, c.upper() if len(c) <= 3 else c.title())


def _ch_label(ch):
    try:
        n = int(ch or 0)
    except (TypeError, ValueError):
        return ""
    return {1: "1.0", 2: "2.0", 6: "5.1", 8: "7.1"}.get(n, f"{n}ch" if n > 0 else "")


def _track_label(tags, fallback, extra=""):
    t = tags or {}
    lang = _lang_name(t.get("language"))
    title = (t.get("title") or "").strip()
    if title and lang and lang.lower() not in title.lower():
        base = f"{lang} · {title}"
    else:
        base = title or lang or fallback
    return f"{base} ({extra})" if extra else base


def _parse_probe(doc):
    """Parse ffprobe JSON output into (vcodec, acodec, default_sub, dur, audio_tracks, sub_tracks)."""
    streams = (doc or {}).get("streams") or []
    try:
        dur = float(((doc or {}).get("format") or {}).get("duration") or 0)
    except (TypeError, ValueError):
        dur = 0.0
    v = next((s for s in streams if s.get("codec_type") == "video" and s.get("codec_name") not in ("mjpeg", "png")), None)
    if not v:
        raise HlsError("No video track found.")
    raw_audios = [s for s in streams if s.get("codec_type") == "audio"]
    audios = []
    for i, s in enumerate(raw_audios):
        t = s.get("tags") or {}
        codec = (s.get("codec_name") or "").lower()
        ch = _ch_label(s.get("channels"))
        extra = " ".join(x for x in (codec.upper(), ch) if x)
        audios.append({
            "idx": i,
            "codec": codec,
            "lang": (t.get("language") or "").lower(),
            "title": (t.get("title") or "").strip(),
            "channels": int(s.get("channels") or 0) if str(s.get("channels") or "").isdigit() else 0,
            "label": _track_label(t, f"Audio {i + 1}", extra),
        })
    raw_subs = [s for s in streams if s.get("codec_type") == "subtitle"]
    subs = []
    for i, s in enumerate(raw_subs):
        codec = (s.get("codec_name") or "").lower()
        if codec not in TEXT_SUBS:
            continue
        t = s.get("tags") or {}
        subs.append({
            "idx": i,
            "codec": codec,
            "lang": (t.get("language") or "").lower(),
            "title": (t.get("title") or "").strip(),
            "label": _track_label(t, f"Subtitle {len(subs) + 1}"),
        })

    def english(st):
        return st["lang"] in ("eng", "en") or "english" in st["title"].lower()
    pick = next((x for x in subs if english(x)), subs[0] if subs else None)
    sub = {"rel": pick["idx"], "name": pick["label"]} if pick else None
    acodec = audios[0]["codec"] if audios else None
    return v.get("codec_name"), acodec, sub, dur, audios, subs


def _probe(url):
    now = time.time()
    with _probe_lock:
        hit = _probe_cache.get(url)
        if hit and now - hit[0] < PROBE_TTL:
            return hit[1]
    try:
        out = subprocess.run([FFPROBE, "-v", "error", "-show_entries",
                              "stream=index,codec_type,codec_name,channels:stream_tags=language,title:format=duration",
                              "-of", "json", "-rw_timeout", "60000000", url],
                             capture_output=True, text=True, timeout=90).stdout
        doc = json.loads(out or "{}")
    except (subprocess.TimeoutExpired, ValueError, OSError) as e:
        raise HlsError("Couldn't read the video yet (still fetching from peers). Try again in a moment.") from e
    vcodec, acodec, sub, dur, audios, subs = _parse_probe(doc)
    res = (vcodec, acodec, sub, dur)
    with _probe_lock:
        if len(_probe_cache) > 32:
            _probe_cache.clear()
            _tracks_cache.clear()
        _probe_cache[url] = (now, res)
        _tracks_cache[url] = (now, audios, subs)
    return res


def _cached_tracks(url):
    with _probe_lock:
        hit = _tracks_cache.get(url)
        if hit and time.time() - hit[0] < PROBE_TTL:
            return hit[1], hit[2]
    return [], []


def probe_info(url):
    """Return {"vcodec", "acodec", "duration", "can_remux", "audio", "subtitles"} for a stream URL."""
    if not AVAILABLE:
        return {"duration": 0.0, "can_remux": False, "audio": [], "subtitles": []}
    vcodec, acodec, _, dur = _probe(url)
    audios, subs = _cached_tracks(url)
    return {
        "vcodec": vcodec or "",
        "acodec": acodec or "",
        "duration": round(dur, 1) if dur > 0 else 0.0,
        "can_remux": vcodec in ("h264", "hevc"),
        "audio": audios,
        "subtitles": subs,
    }


def remux_cmd(url, start_sec=0, audio_idx=0, sub_idx=None, sub_out=None):
    """Build ffmpeg command to stream fragmented MP4 to stdout (video copy, selected audio -> AAC stereo),
    and optionally write live WebVTT cues for a selected embedded subtitle track to sub_out in the same pass."""
    if not AVAILABLE:
        raise HlsError("ffmpeg isn't installed on this server.")
    vcodec, acodec, _, _ = _probe(url)
    if vcodec not in ("h264", "hevc"):
        raise HlsError(f"Video is {vcodec}, which can't be remuxed for browsers. Use VLC.")
    start_sec = max(0, min(86400, int(start_sec or 0)))
    audio_idx = max(0, min(32, int(audio_idx or 0)))
    audios, _ = _cached_tracks(url)
    a_codec = next((a["codec"] for a in audios if a["idx"] == audio_idx), acodec)
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", "-rw_timeout", "120000000"]
    if start_sec > 0:
        cmd += ["-ss", str(start_sec)]
    cmd += ["-i", url, "-map", "0:v:0", "-map", f"0:a:{audio_idx}?", "-sn", "-dn", "-c:v", "copy"]
    if vcodec == "hevc":
        cmd += ["-tag:v", "hvc1"]
    cmd += ["-c:a", "copy"] if a_codec == "aac" else ["-c:a", "aac", "-ac", "2", "-b:a", "192k"]
    cmd += ["-f", "mp4", "-movflags", "frag_keyframe+empty_moov+default_base_moof", "pipe:1"]
    if sub_idx is not None and sub_out:
        s_idx = max(0, min(64, int(sub_idx)))
        cmd += ["-map", f"0:s:{s_idx}?", "-c:s", "webvtt", "-flush_packets", "1", "-f", "webvtt", sub_out]
    return cmd


def remux_sub_open(sid):
    """Allocate a sidecar WebVTT file for an active remux stream."""
    if not SUB_SID_RE.match(str(sid or "")):
        raise ValueError("bad sid")
    os.makedirs(ROOT, exist_ok=True)
    path = os.path.join(ROOT, f"sub_{sid}.vtt")
    try:
        os.remove(path)
    except OSError:
        pass
    now = time.time()
    with _lock:
        if len(_remux_subs) > 32:
            oldest = sorted(_remux_subs.items(), key=lambda kv: kv[1]["last"])[:8]
            for k, v in oldest:
                try:
                    os.remove(v["path"])
                except OSError:
                    pass
                del _remux_subs[k]
        _remux_subs[sid] = {"path": path, "last": now, "done": False}
    return path


def remux_sub_done(sid):
    with _lock:
        ent = _remux_subs.get(sid)
        if ent:
            ent["done"] = True
            ent["last"] = time.time()


def remux_sub_read(sid, offset=0):
    """Read newly flushed WebVTT bytes from an active sidecar subtitle file starting at byte offset."""
    if not SUB_SID_RE.match(str(sid or "")):
        raise ValueError("bad sid")
    offset = max(0, int(offset or 0))
    with _lock:
        ent = _remux_subs.get(sid)
        if not ent:
            return {"text": "", "offset": offset, "done": True}
        ent["last"] = time.time()
        path, done = ent["path"], ent["done"]
    if not os.path.exists(path):
        return {"text": "", "offset": offset, "done": done}
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            raw = f.read(256 * 1024)
    except OSError:
        return {"text": "", "offset": offset, "done": done}
    # Trim trailing incomplete UTF-8 sequence if ffmpeg flushed mid-character
    while raw:
        try:
            text = raw.decode("utf-8")
            break
        except UnicodeDecodeError as e:
            if e.start == 0:
                text = raw.decode("utf-8", "replace")
                break
            raw = raw[:e.start]
    else:
        text = ""
    return {"text": text, "offset": offset + len(raw), "done": done}


class Session:
    def __init__(self, key, url, subs=False, start_sec=0):
        self.key, self.url, self.want_subs = key, url, subs
        self.start_sec = max(0, min(86400, int(start_sec or 0)))
        self.sub = None  # chosen subtitle track (when want_subs and the file has a text track)
        self.dir = os.path.join(ROOT, key)
        self.last = time.time()
        self.proc = None
        self.error = None

    def start(self):
        vcodec, acodec, sub, _ = _probe(self.url)
        self.sub = sub if self.want_subs else None
        if vcodec not in ("h264", "hevc"):
            raise HlsError(f"Video is {vcodec}, which can't be repackaged for Safari. Use VLC.")
        shutil.rmtree(self.dir, ignore_errors=True)
        os.makedirs(self.dir, exist_ok=True)
        cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin",
               "-rw_timeout", "120000000"]
        if self.start_sec > 0:
            cmd += ["-ss", str(self.start_sec)]  # input-level HTTP Range seek
        cmd += ["-i", self.url,
                "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn",
                "-c:v", "copy"]
        if vcodec == "hevc":
            cmd += ["-tag:v", "hvc1"]  # Safari needs hvc1, not hev1
        cmd += ["-c:a", "copy"] if acodec == "aac" else ["-c:a", "aac", "-ac", "2", "-b:a", "192k"]
        common = ["-f", "hls", "-hls_time", str(SEG_SECONDS), "-hls_playlist_type", "event",
                  "-hls_segment_type", "fmp4", "-hls_fmp4_init_filename", "init.mp4",
                  "-hls_flags", "independent_segments+temp_file"]
        if self.sub:
            # index.m3u8 = master (video variant + WebVTT subtitle group); styling is reduced to plain text
            cmd[cmd.index("-sn"):cmd.index("-sn") + 1] = ["-map", f"0:s:{self.sub['rel']}"]
            cmd += ["-c:s", "webvtt"] + common + [
                "-hls_segment_filename", os.path.join(self.dir, "seg_%v_%05d.m4s"),
                "-master_pl_name", "index.m3u8", "-var_stream_map", "v:0,a:0,s:0,sgroup:subs,name:main",
                os.path.join(self.dir, "stream_%v.m3u8")]
        else:
            cmd += common + ["-hls_segment_filename", os.path.join(self.dir, "seg%05d.m4s"),
                             os.path.join(self.dir, "index.m3u8")]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                     start_new_session=True)
        threading.Thread(target=self._watch, daemon=True).start()

    def _watch(self):
        err = self.proc.stderr.read().decode("utf-8", "replace") if self.proc.stderr else ""
        rc = self.proc.wait()
        if rc not in (0, -15, 255) and not self.error:
            self.error = (err.strip().splitlines() or [f"ffmpeg exited with {rc}"])[-1][:200]

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def stop(self):
        if self.alive():
            try:
                os.killpg(self.proc.pid, 15)
            except OSError:
                pass
        shutil.rmtree(self.dir, ignore_errors=True)


def _reap():
    now = time.time()
    with _lock:
        for k, s in list(_sessions.items()):
            if now - s.last > IDLE_SECONDS:
                s.stop()
                del _sessions[k]
        for sid, ent in list(_remux_subs.items()):
            ttl = 60 if ent["done"] else IDLE_SECONDS
            if now - ent["last"] > ttl:
                try:
                    os.remove(ent["path"])
                except OSError:
                    pass
                del _remux_subs[sid]


def _janitor():
    while True:
        time.sleep(60)
        _reap()


if AVAILABLE:
    shutil.rmtree(ROOT, ignore_errors=True)  # leftovers from a previous run
    threading.Thread(target=_janitor, daemon=True).start()


def stop(prefix):
    """Stop all sessions whose key starts with prefix (e.g. the torrent hash), with or without subs."""
    with _lock:
        for k in [k for k in _sessions if k.startswith(prefix)]:
            _sessions.pop(k).stop()


CTYPES = {".m3u8": "application/vnd.apple.mpegurl", ".mp4": "video/mp4", ".m4s": "video/iso.segment",
          ".vtt": "text/vtt; charset=utf-8"}


def get_file(key, url, name, subs=False, start_sec=0):
    """Return (bytes, content_type) for a playlist/init/segment/subtitle file, starting ffmpeg if needed.
    subs=True: index.m3u8 is a master playlist with a WebVTT subtitle group (if the file has text subs).
    start_sec>0: seek input to start_sec seconds before transcoding (fast Range resume/seek)."""
    if not AVAILABLE:
        raise HlsError("ffmpeg isn't installed on this server.")
    ext = os.path.splitext(name)[1]
    if ext not in CTYPES or "/" in name or name.startswith("."):
        raise ValueError("bad file")
    start_sec = max(0, min(86400, int(start_sec or 0)))
    base_key = key
    key = base_key + (f"_at{start_sec}" if start_sec else "") + ("_s" if subs else "")
    with _lock:
        s = _sessions.get(key)
        if s is None or (not s.alive() and s.error):
            if s:
                s.stop()
            # Reap older seek/subs sessions for the same file so seeking doesn't stack ffmpeg jobs
            for old_k in [k for k in _sessions if k == base_key or k.startswith(base_key + "_")]:
                if old_k != key:
                    _sessions.pop(old_k).stop()
            if len(_sessions) >= MAX_SESSIONS:  # drop the least recently used
                old = min(_sessions.values(), key=lambda x: x.last)
                old.stop()
                del _sessions[old.key]
            s = _sessions[key] = Session(key, url, subs, start_sec)
            try:
                s.start()
            except Exception:
                del _sessions[key]
                raise
        s.last = time.time()
    path = os.path.join(s.dir, name)
    deadline = time.time() + (90 if ext == ".m3u8" else 45)
    while time.time() < deadline:
        if s.error:
            raise HlsError("Conversion failed: " + s.error)
        if os.path.exists(path):
            with open(path, "rb") as f:
                data = f.read()
            if ext != ".m3u8":
                return data, CTYPES[ext]
            if b"#EXT-X-STREAM-INF" in data:  # master: wait until the video playlist has a segment
                vp = os.path.join(s.dir, "stream_main.m3u8")
                if os.path.exists(vp) and b"#EXTINF" in open(vp, "rb").read():
                    label = (s.sub or {}).get("name", "Subtitles").replace('"', "'")
                    data = data.replace(b'NAME="subtitle_0"', f'NAME="{label}",LANGUAGE="en",AUTOSELECT=YES'.encode())
                    return data, CTYPES[ext]
            elif b"#EXTINF" in data:  # media playlist: wait for at least one segment
                return data, CTYPES[ext]
        elif not s.alive() and ext != ".m3u8":
            break
        time.sleep(0.5)
    raise HlsError("Timed out waiting for video data (slow torrent?).")

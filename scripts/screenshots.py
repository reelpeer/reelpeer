#!/usr/bin/env python3
"""Automated, zero-dependency screenshot generator for Reelpeer's README.

Starts Reelpeer in an isolated temporary demo mode (clean profiles, synthetic Torznab results,
and a generated local MP4 clip — never touches your real state or private plugins) and drives
headless Chromium over Chrome DevTools Protocol (CDP) to capture crisp PNGs into docs/screenshots/.

Usage:
    python3 scripts/screenshots.py
    CHROME=/path/to/chromium python3 scripts/screenshots.py
"""
import base64
import glob
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(ROOT, "docs", "screenshots")
sys.path.insert(0, os.path.join(ROOT, "reelpeer"))


# ---------- minimal RFC 6455 CDP WebSocket client (stdlib only) ----------

class CDPClient:
    def __init__(self, ws_url):
        assert ws_url.startswith("ws://"), ws_url
        rest = ws_url[5:]
        hostport, _, path = rest.partition("/")
        host, _, port = hostport.partition(":")
        self.sock = socket.create_connection((host, int(port)), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (
            f"GET /{path} HTTP/1.1\r\n"
            f"Host: {hostport}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            buf += self.sock.recv(4096)
        assert b"101 " in buf.split(b"\r\n", 1)[0], buf[:200]
        self._extra = buf.split(b"\r\n\r\n", 1)[1]
        self._id = 0

    def _read_exact(self, n):
        out = bytearray()
        if self._extra:
            take = min(n, len(self._extra))
            out.extend(self._extra[:take])
            self._extra = self._extra[take:]
        while len(out) < n:
            chunk = self.sock.recv(min(65536, n - len(out)))
            if not chunk:
                raise EOFError("WebSocket closed")
            out.extend(chunk)
        return bytes(out)

    def _send_text(self, text):
        data = text.encode("utf-8")
        mask = os.urandom(4)
        hdr = bytearray([0x81])
        n = len(data)
        if n < 126:
            hdr.append(0x80 | n)
        elif n < 65536:
            hdr.append(0x80 | 126)
            hdr.extend(struct.pack("!H", n))
        else:
            hdr.append(0x80 | 127)
            hdr.extend(struct.pack("!Q", n))
        hdr.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        self.sock.sendall(bytes(hdr) + masked)

    def _recv_message(self):
        chunks = []
        while True:
            b1, b2 = self._read_exact(2)
            fin = bool(b1 & 0x80)
            op = b1 & 0x0F
            masked = bool(b2 & 0x80)
            ln = b2 & 0x7F
            if ln == 126:
                ln = struct.unpack("!H", self._read_exact(2))[0]
            elif ln == 127:
                ln = struct.unpack("!Q", self._read_exact(8))[0]
            mkey = self._read_exact(4) if masked else None
            payload = self._read_exact(ln)
            if mkey:
                payload = bytes(b ^ mkey[i % 4] for i, b in enumerate(payload))
            if op == 8:
                raise EOFError("WebSocket close frame")
            if op == 9:  # ping -> pong
                self._send_pong(payload)
                continue
            if op == 10:  # pong
                continue
            chunks.append(payload)
            if fin:
                return b"".join(chunks).decode("utf-8", "replace")

    def _send_pong(self, payload):
        mask = os.urandom(4)
        hdr = bytes([0x8A, 0x80 | len(payload)]) + mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(hdr + masked)

    def call(self, method, params=None):
        self._id += 1
        mid = self._id
        self._send_text(json.dumps({"id": mid, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(self._recv_message())
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError(f"CDP {method} failed: {msg['error']}")
                return msg.get("result") or {}

    def eval(self, expr):
        r = self.call("Runtime.evaluate", {"expression": expr, "awaitPromise": True, "returnByValue": True})
        if "exceptionDetails" in r:
            raise RuntimeError(f"JS error: {r['exceptionDetails']}")
        return (r.get("result") or {}).get("value")

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def find_chrome():
    if os.environ.get("CHROME"):
        return os.environ["CHROME"]
    for name in ("chromium", "google-chrome", "chromium-browser", "chrome-headless-shell"):
        hit = shutil.which(name)
        if hit:
            return hit
    pw_hits = sorted(
        glob.glob(os.path.expanduser("~/.cache/ms-playwright/chromium*/chrome-headless-shell*/chrome-headless-shell"))
        + glob.glob(os.path.expanduser("~/.cache/ms-playwright/chromium*/chrome-linux*/chrome")),
        reverse=True,
    )
    if pw_hits:
        return pw_hits[0]
    raise SystemExit("No headless Chromium found. Set CHROME=/path/to/chromium or install Playwright Chromium.")


def make_demo_video(path, bg_url=""):
    """Create a 3-second 1280x720 demo MP4 (using bg_url still image if available, else dark frame)."""
    ff = shutil.which("ffmpeg")
    if not ff:
        return False
    bg_img = None
    if bg_url and bg_url.startswith("https://"):
        try:
            bg_img = path + ".jpg"
            req = urllib.request.Request(bg_url, headers={"User-Agent": "Mozilla/5.0 Reelpeer/1"})
            with urllib.request.urlopen(req, timeout=10) as r:
                open(bg_img, "wb").write(r.read())
        except Exception:
            bg_img = None
    if bg_img and os.path.exists(bg_img):
        cmd = [
            ff, "-y", "-loglevel", "error",
            "-loop", "1", "-i", bg_img,
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
            "-vf", "scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720",
            "-t", "3", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-movflags", "+faststart", path,
        ]
    else:
        cmd = [
            ff, "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=#0f1b2d:s=1280x720:d=3",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
            "-t", "3", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-movflags", "+faststart", path,
        ]
    subprocess.run(cmd, check=True)
    return True


def start_demo_server(tmp_dir):
    os.environ["STATE_FILE"] = os.path.join(tmp_dir, "state.json")
    os.environ["HLS_DIR"] = os.path.join(tmp_dir, "hls")
    os.environ["PORT"] = "0"

    import catalog  # noqa: E402
    import hls  # noqa: E402
    import server  # noqa: E402
    import sources  # noqa: E402
    import state  # noqa: E402

    demo_mp4 = os.path.join(tmp_dir, "demo.mp4")
    demo_ih = "a" * 40
    demo_file = "Severance.S01E01.1080p.WEB-DL.DDP5.1.H264.mkv"

    # Seed clean demo profiles & data
    alex = state.create_user("Alex", "admin", maturity="all", pin="1234")
    state.create_user("Sam", "member", maturity="teen")
    state.create_user("Kids", "member", maturity="kids")

    # Fetch a couple real titles from Cinemeta for authentic Continue Watching & Watchlist
    def safe_meta(kind, mid):
        try:
            return catalog.meta(kind, mid)
        except Exception:
            return {"id": mid, "name": "Demo Title", "poster": "", "background": "", "year": "2024"}

    sev = safe_meta("series", "tt11280740")
    dune = safe_meta("movie", "tt15239678")
    frieren = safe_meta("anime", "kitsu:46474")
    andor = safe_meta("series", "tt9253284")
    has_mp4 = make_demo_video(demo_mp4, sev.get("background", ""))

    state.set_progress(alex["id"], {
        "type": "series", "id": sev["id"], "name": sev["name"],
        "poster": sev.get("poster", ""), "background": sev.get("background", ""),
        "season": 1, "episode": 1, "label": "S01E01 · Good News About Hell",
    }, pos=1480, dur=3420)
    state.set_progress(alex["id"], {
        "type": "series", "id": andor["id"], "name": andor["name"],
        "poster": andor.get("poster", ""), "background": andor.get("background", ""),
        "season": 1, "episode": 1, "label": "S01E01 · Kassa",
    }, pos=2390, dur=2400)  # triggers "Up next" S01E02
    state.set_progress(alex["id"], {
        "type": "movie", "id": dune["id"], "name": dune["name"],
        "poster": dune.get("poster", ""), "background": dune.get("background", ""),
        "label": dune.get("year", "2024"),
    }, pos=4120, dur=9960)

    for t, m in (("movie", dune), ("series", sev), ("anime", frieren), ("series", andor)):
        state.set_watchlist(alex["id"], {
            "type": t, "id": m["id"], "name": m["name"],
            "poster": m.get("poster", ""), "year": m.get("year", ""),
        }, True)
    state.set_recent(alex["id"], ["Severance", "Dune", "Frieren"])
    state.touch_torrent(demo_ih, ctx={
        "type": "series", "id": sev["id"], "name": sev["name"],
        "season": 1, "episode": 1, "label": "S01E01 · Good News About Hell",
    }, owner=alex["id"], file={"idx": 1, "name": demo_file, "size": 2_140_000_000})

    # Synthetic clean Torznab stream results (zero real sites/magnets)
    demo_streams = [
        {"title": "Severance.S01E01.1080p.WEB-DL.DDP5.1.H264", "hash": demo_ih,
         "magnet": f"magnet:?xt=urn:btih:{demo_ih}&dn=Severance+S01E01",
         "seeds": 142, "peers": 18, "size": "2.14 GB", "bytes": 2_140_000_000,
         "quality": "1080p", "providers": ["Prowlarr"], "cam": False, "hevc": False,
         "mp4": False, "exact": True, "langs": []},
        {"title": "Severance.S01E01.2160p.WEB-DL.HDR.HEVC", "hash": "b" * 40,
         "magnet": "magnet:?xt=urn:btih:" + "b" * 40,
         "seeds": 86, "peers": 9, "size": "4.82 GB", "bytes": 4_820_000_000,
         "quality": "4K", "providers": ["Prowlarr"], "cam": False, "hevc": True,
         "mp4": False, "exact": True, "langs": []},
        {"title": "Severance.S01E01.1080p.WEB.x265", "hash": "c" * 40,
         "magnet": "magnet:?xt=urn:btih:" + "c" * 40,
         "seeds": 64, "peers": 7, "size": "1.12 GB", "bytes": 1_120_000_000,
         "quality": "1080p", "providers": ["Jackett"], "cam": False, "hevc": True,
         "mp4": False, "exact": True, "langs": []},
        {"title": "Severance.S01E01.720p.WEB-DL.MP4", "hash": "d" * 40,
         "magnet": "magnet:?xt=urn:btih:" + "d" * 40,
         "seeds": 51, "peers": 4, "size": "780 MB", "bytes": 780_000_000,
         "quality": "720p", "providers": ["Prowlarr"], "cam": False, "hevc": False,
         "mp4": True, "exact": True, "langs": []},
    ]

    sources.id_search = lambda *a, **kw: (demo_streams, [])
    sources.iter_id_search = lambda *a, **kw: iter([(1, 1, demo_streams, [])])
    sources.text_search = lambda *a, **kw: (demo_streams, [])
    sources.iter_text_search = lambda *a, **kw: iter([(1, 1, demo_streams, [])])

    class DemoEngine:
        name = "torrserver"
        mode = "memory"
        def disk_usage(self):
            return {"mode": "memory", "cache_mb": 128}
        def list_active(self, tracked, pick_fn):
            return [{
                "id": demo_ih, "name": demo_file, "progress": 100, "rate": 2840, "seeds": 24,
                "size": "2.14 GB", "buffered": "64.0 MB", "active": True, "mode": "memory",
                "file_obj": {"idx": 1, "name": demo_file, "size": 2_140_000_000},
            }]
        def list_files(self, ih):
            return [
                {"idx": 1, "name": "Severance/Severance.S01E01.1080p.mkv", "size": 2_140_000_000},
                {"idx": 2, "name": "Severance/Severance.S01E02.1080p.mkv", "size": 2_050_000_000},
                {"idx": 3, "name": "Severance/Severance.S01E03.1080p.mkv", "size": 2_210_000_000},
            ]
        def add(self, magnet, pick_fn):
            return {"id": demo_ih, "file": {"idx": 1, "name": demo_file, "size": 2_140_000_000}}
        def stream_url(self, ih, idx):
            return "http://demo/play"
        def prebuffer_head(self, d):
            return d

    server.ENG = DemoEngine()
    hls.AVAILABLE = True
    hls.probe_info = lambda url: {
        "vcodec": "h264", "acodec": "eac3", "duration": 3420.0, "can_remux": True,
        "audio": [
            {"idx": 0, "codec": "eac3", "lang": "eng", "title": "English 5.1", "channels": 6, "label": "English 5.1 (EAC3 5.1)"},
            {"idx": 1, "codec": "aac", "lang": "spa", "title": "Spanish", "channels": 2, "label": "Spanish (AAC 2.0)"},
        ],
        "subtitles": [
            {"idx": 0, "codec": "subrip", "lang": "eng", "title": "English", "label": "English"},
            {"idx": 1, "codec": "subrip", "lang": "spa", "title": "Spanish", "label": "Spanish"},
            {"idx": 2, "codec": "subrip", "lang": "jpn", "title": "Japanese", "label": "Japanese"},
        ],
    }

    # Serve demo MP4 on /stream/ and /remux/
    mp4_bytes = open(demo_mp4, "rb").read() if has_mp4 else b""
    def fake_stream(self, ih, idx, *a, **kw):
        self.send(200, mp4_bytes, "video/mp4")
    server.Handler.proxy_stream = fake_stream
    server.Handler.proxy_remux = fake_stream
    server.prebuffer_start = lambda ih: {"pct": 100, "finished": True}
    server.prebuffer_status = lambda ih: {"pct": 100, "finished": True}
    hls.remux_sub_read = lambda sid, off=0: {
        "text": "" if off > 0 else "WEBVTT\n\n00:00.000 --> 00:10.000\nWelcome to Reelpeer — streaming from RAM.\n\n",
        "offset": 90, "done": True,
    }

    httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    _, tok = state.session_token(alex["id"], "1234")
    return httpd, f"http://127.0.0.1:{port}", tok


def wait_for_images(cdp, timeout=15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        ready = cdp.eval("""
            (() => {
              const imgs = [...document.querySelectorAll('img')];
              if (!imgs.length || !imgs.every(i => i.complete)) return false;
              window.__bgReady = window.__bgReady || {};
              const bgs = [...document.querySelectorAll('.sbg, .bg')]
                .map(e => getComputedStyle(e).backgroundImage)
                .map(s => { const m = /url\\("?([^")]+)"?\\)/.exec(s || ''); return m ? m[1] : ''; })
                .filter(Boolean);
              for (const u of bgs) {
                if (!(u in window.__bgReady)) {
                  window.__bgReady[u] = false;
                  const im = new Image();
                  im.onload = im.onerror = () => { window.__bgReady[u] = true; };
                  im.src = u;
                }
                if (!window.__bgReady[u]) return false;
              }
              return true;
            })()
        """)
        if ready:
            time.sleep(0.4)
            return
        time.sleep(0.25)


def capture(cdp, path, width, height, mobile=False):
    cdp.eval("if (document.activeElement && document.activeElement.blur) document.activeElement.blur()")
    cdp.call("Emulation.setDeviceMetricsOverride", {
        "width": width, "height": height, "deviceScaleFactor": 2 if mobile else 1.5,
        "mobile": mobile,
    })
    time.sleep(0.35)
    res = cdp.call("Page.captureScreenshot", {"format": "png", "fromSurface": True})
    with open(path, "wb") as f:
        f.write(base64.b64decode(res["data"]))
    print(f"Saved {os.path.relpath(path, ROOT)} ({os.path.getsize(path) // 1024} KB)")


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    tmp_dir = tempfile.mkdtemp(prefix="reelpeer-shots-")
    chrome_bin = find_chrome()
    httpd, base_url, cookie_tok = start_demo_server(tmp_dir)

    # Pick a free port for CDP
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    dbg_port = s.getsockname()[1]
    s.close()

    chrome_proc = subprocess.Popen([
        chrome_bin,
        f"--remote-debugging-port={dbg_port}",
        "--no-sandbox",
        "--disable-gpu",
        "--disable-dev-shm-usage",
        "--autoplay-policy=no-user-gesture-required",
        "--window-size=1280,800",
        "about:blank",
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    cdp = None
    try:
        ws_url = None
        for _ in range(40):
            try:
                pages = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{dbg_port}/json", timeout=2).read())
                pg = next((p for p in pages if p.get("type") == "page" and p.get("webSocketDebuggerUrl")), None)
                if pg:
                    ws_url = pg["webSocketDebuggerUrl"]
                    break
            except Exception:
                time.sleep(0.2)
        if not ws_url:
            raise RuntimeError("Headless Chromium CDP did not come up")

        cdp = CDPClient(ws_url)
        cdp.call("Page.enable")
        cdp.call("Network.enable")
        cdp.call("Runtime.enable")
        cdp.call("Emulation.setDeviceMetricsOverride", {
            "width": 1280, "height": 800, "deviceScaleFactor": 1.5, "mobile": False,
        })

        # Set logged-in session cookie for Alex
        cdp.call("Network.setCookie", {
            "name": "rp_user", "value": cookie_tok, "url": base_url, "path": "/", "httpOnly": True,
        })

        # 1. Home (Desktop)
        cdp.call("Page.navigate", {"url": base_url + "/#home"})
        time.sleep(2.5)
        wait_for_images(cdp)
        capture(cdp, os.path.join(OUT_DIR, "home.png"), 1280, 800)

        # 2. Mobile Home (iPhone PWA viewport)
        capture(cdp, os.path.join(OUT_DIR, "mobile.png"), 390, 844, mobile=True)

        # Reset to Desktop
        cdp.call("Emulation.setDeviceMetricsOverride", {
            "width": 1280, "height": 800, "deviceScaleFactor": 1.5, "mobile": False,
        })

        # 3. Title page + focused Episode stream sheet
        cdp.call("Page.navigate", {"url": base_url + "/#title/series/tt11280740/1/1"})
        time.sleep(2.2)
        wait_for_images(cdp)
        capture(cdp, os.path.join(OUT_DIR, "episode-sheet.png"), 1280, 800)

        # 4. Desktop Custom Player with Subtitle overlay + CC menu open
        cdp.eval("""
            (() => {
              const btn = document.querySelector('#sBody .autoplay button');
              if (btn) btn.click();
            })()
        """)
        time.sleep(1.2)
        # Click "Play here" icon button in the ready sheet
        cdp.eval("""
            (() => {
              const b = document.querySelector('#sBtns button[aria-label="Play here"]');
              if (b) b.click();
            })()
        """)
        time.sleep(1.6)
        # Turn on English subtitle track + pause cleanly + reopen CC menu so both subtitle & menu show
        cdp.eval("""
            (() => {
              const cc = document.querySelector('.pbar button[aria-label="Subtitles"]');
              if (cc) cc.click();
            })()
        """)
        time.sleep(0.3)
        cdp.eval("""
            (() => {
              const items = [...document.querySelectorAll('.pmenu button')];
              const en = items.find(b => b.textContent.trim().startsWith('English'));
              if (en) en.click();
            })()
        """)
        time.sleep(1.2)
        cdp.eval("""
            (() => {
              const v = document.querySelector('.vwrap video');
              if (v) { v.pause(); }
              const vw = document.querySelector('.vwrap');
              if (vw) vw.classList.remove('idle', 'busy');
              const cc = document.querySelector('.pbar button[aria-label="Subtitles"]');
              if (cc) cc.click();
            })()
        """)
        # Hide transient toast before capturing player shot
        cdp.eval("const t=document.getElementById('toast'); if(t) t.className='toast';")
        time.sleep(0.35)
        capture(cdp, os.path.join(OUT_DIR, "player.png"), 1280, 800)

        # 5. Profiles screen + 3x4 PIN Keypad (fresh page load logged out so Alex prompts for PIN)
        cdp.call("Network.clearBrowserCookies")
        cdp.call("Page.navigate", {"url": base_url + "/#profiles"})
        cdp.call("Page.reload", {"ignoreCache": True})
        time.sleep(1.5)
        cdp.eval("""
            (() => {
              const alex = [...document.querySelectorAll('.pbtn')].find(b => b.textContent.includes('Alex'));
              if (alex) alex.click();
            })()
        """)
        time.sleep(0.4)
        cdp.eval("""
            (() => {
              ['1','2','3'].forEach(d => {
                const k = [...document.querySelectorAll('.keypad button')].find(b => b.textContent.trim() === d);
                if (k) k.click();
              });
            })()
        """)
        time.sleep(0.3)
        capture(cdp, os.path.join(OUT_DIR, "profiles-pin.png"), 1280, 800)

    finally:
        if cdp:
            cdp.close()
        chrome_proc.terminate()
        try:
            chrome_proc.wait(timeout=3)
        except Exception:
            chrome_proc.kill()
        httpd.shutdown()
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()

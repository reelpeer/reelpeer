"""Unit tests for Reelpeer's pure logic (no network, no engine). Run: python -m unittest discover -s tests"""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "reelpeer"))
_tmp = tempfile.mkdtemp()
os.environ["STATE_FILE"] = os.path.join(_tmp, "state.json")  # before importing state
os.environ["HLS_DIR"] = os.path.join(_tmp, "hls")

import catalog  # noqa: E402
import sources  # noqa: E402
import state  # noqa: E402


class SizeAndMagnet(unittest.TestCase):
    def test_parse_size(self):
        self.assertEqual(sources.parse_size("1.5 GB"), 1_500_000_000)
        self.assertEqual(sources.parse_size("700 MiB"), 700_000_000)
        self.assertEqual(sources.parse_size("💾 2.3 GB ⚙️ x"), 2_300_000_000)
        self.assertEqual(sources.parse_size("nothing"), 0)

    def test_human(self):
        self.assertEqual(sources.human(512), "512 B")
        self.assertEqual(sources.human(1_510_000_000), "1.51 GB")

    def test_magnet(self):
        m = sources.magnet_for("a" * 40, "Some Movie")
        self.assertTrue(m.startswith("magnet:?xt=urn:btih:" + "a" * 40))
        self.assertIn("dn=Some+Movie", m)
        self.assertIn("&tr=", m)


class Finalize(unittest.TestCase):
    def test_merge_by_hash_and_flags(self):
        h = "b" * 40
        res = sources.finalize([
            {"title": "Film.2020.1080p.WEB.x265", "hash": h, "seeds": 10, "peers": 1, "bytes": 0, "provider": "A"},
            {"title": "Film 2020 1080p", "hash": h, "seeds": 50, "peers": 2, "bytes": 2_000_000_000, "provider": "B",
             "file_idx": 3, "exact": True},
            {"title": "Film 2020 HDCAM", "hash": "c" * 40, "seeds": 99, "peers": 0, "bytes": 1, "provider": "A"},
        ])
        self.assertEqual(len(res), 2)
        self.assertEqual(res[0]["hash"], "c" * 40)  # sorted by seeds
        film = res[1]
        self.assertEqual(film["seeds"], 50)
        self.assertEqual(film["providers"], ["A", "B"])
        self.assertEqual(film["file_idx"], 3)
        self.assertTrue(film["exact"] and film["hevc"])
        self.assertEqual(film["quality"], "1080p")
        self.assertEqual(film["size"], "2.00 GB")
        self.assertTrue(res[0]["cam"])

    def test_mp4_and_4k(self):
        r = sources.finalize([{"title": "Movie (2001) [2160p] [BluRay] MP4", "hash": "d" * 40, "seeds": 1, "peers": 0,
                               "bytes": 1, "provider": "Feed"}])[0]
        self.assertTrue(r["mp4"])
        self.assertEqual(r["quality"], "4K")

    def test_merge_preserves_file_idx_zero(self):
        h = "f" * 40
        res = sources.finalize([
            {"title": "Show S01E01 1080p", "hash": h, "seeds": 10, "peers": 0, "bytes": 100, "provider": "Torznab"},
            {"title": "Show S01E01 1080p", "hash": h, "seeds": 5, "peers": 0, "bytes": 100, "provider": "Addon", "file_idx": 0},
        ])
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].get("file_idx"), 0)


class Episodes(unittest.TestCase):
    def test_episode_match(self):
        self.assertTrue(catalog.episode_match("Show.S02E05.1080p.mkv", 2, 5))
        self.assertTrue(catalog.episode_match("Show 2x05", 2, 5))
        self.assertFalse(catalog.episode_match("Show.S02E15.mkv", 2, 5))
        self.assertFalse(catalog.episode_match("Show.S12E05.mkv", 2, 5))

    def test_anime_episode_match(self):
        self.assertTrue(catalog.anime_episode_match("[Group] Show - 05 (1080p).mkv", 5))
        self.assertTrue(catalog.anime_episode_match("[Group] Show - 05v2 [1080p].mkv", 5))
        self.assertTrue(catalog.anime_episode_match("Show 05 [1080p].mkv", 5))
        self.assertFalse(catalog.anime_episode_match("[Group] Show - 105 (1080p).mkv", 5))
        self.assertFalse(catalog.anime_episode_match("Show 2023 1080p.mkv", 5))

    def test_pick_episode(self):
        names = ["Pack/Show.S01E01.mkv", "Pack/Show.S01E02.mkv", "Pack/[G] Show - 03.mkv"]
        self.assertEqual(catalog.pick_episode(names, {"season": 1, "episode": 2}), 1)
        self.assertEqual(catalog.pick_episode(names, {"ep": 3}), 2)
        self.assertIsNone(catalog.pick_episode(names, {"ep": 9}))


class State(unittest.TestCase):
    def test_settings_validation(self):
        s = state.save_settings({"prefs": {"quality": "720p", "max_movie_gb": "999", "min_seeds": -4,
                                           "allow_4k": "yes", "bogus": 1},
                                 "sources": {"myplugin": False, "Bad Id!": False},
                                 "cleanup": {"idle_hours": 0, "max_gb": 10}})
        self.assertEqual(s["prefs"]["quality"], "720p")
        self.assertEqual(s["prefs"]["max_movie_gb"], 200)   # clamped
        self.assertEqual(s["prefs"]["min_seeds"], 0)        # clamped
        self.assertFalse(s["prefs"]["allow_4k"])            # non-bool ignored
        self.assertNotIn("bogus", s["prefs"])
        self.assertFalse(s["sources"]["myplugin"])
        self.assertNotIn("Bad Id!", s["sources"])
        self.assertEqual(s["cleanup"]["idle_hours"], 0.25)  # clamped
        state.save_settings({"prefs": {"quality": "1080p"}, "sources": {"myplugin": True}})

    def test_progress_keys_and_watched(self):
        self.assertEqual(state.progress_key({"type": "series", "id": "tt1", "season": 2, "episode": 5}),
                         "series:tt1:2:5")
        self.assertEqual(state.progress_key({"type": "anime", "id": "kitsu:9", "ep": 3}), "anime:kitsu:9:3")
        self.assertEqual(state.progress_key({"type": "movie", "id": "tt2"}), "movie:tt2")
        p = state.set_progress("u-test", {"type": "movie", "id": "tt2", "name": "X"}, 950, 1000)
        self.assertTrue(p["watched"])
        self.assertEqual(state.progress("u-test")[0]["key"], "movie:tt2")
        state.remove_progress("u-test", "movie:tt2")
        self.assertEqual(state.progress("u-test"), [])
        with self.assertRaises(ValueError):
            state.set_progress("u-test", {}, 1, 2)

    def test_watchlist(self):
        wl = state.set_watchlist("u-test", {"type": "movie", "id": "tt3", "name": "Y"}, True)
        self.assertEqual(wl[0]["key"], "movie:tt3")
        self.assertEqual(state.set_watchlist("u-test", {"type": "movie", "id": "tt3"}, False), [])


TORZNAB_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>
<item><title>Some.Film.2020.1080p.WEB.x264</title><size>1500000000</size>
  <link>https://indexer.example/dl/1.torrent</link>
  <torznab:attr name="seeders" value="42"/><torznab:attr name="peers" value="50"/>
  <torznab:attr name="infohash" value="ABCDEF0123456789ABCDEF0123456789ABCDEF01"/>
  <torznab:attr name="magneturl" value="magnet:?xt=urn:btih:ABCDEF0123456789ABCDEF0123456789ABCDEF01&amp;dn=x"/></item>
<item><title>Other.Film.2019.720p</title><enclosure url="https://indexer.example/dl/2.torrent" length="700000000" type="application/x-bittorrent"/>
  <torznab:attr name="seeders" value="7"/></item>
<item><title></title><link>ftp://nope</link></item>
</channel></rss>"""


class Torznab(unittest.TestCase):
    def test_parse(self):
        res = sources.parse_torznab(TORZNAB_FEED, "Feed")
        self.assertEqual(len(res), 2)
        a, b = res
        self.assertEqual(a["hash"], "abcdef0123456789abcdef0123456789abcdef01")
        self.assertTrue(a["magnet"].startswith("magnet:?"))
        self.assertEqual((a["seeds"], a["peers"], a["bytes"]), (42, 50, 1500000000))
        self.assertEqual(b["hash"], "")                                   # .torrent link only
        self.assertEqual(b["magnet"], "https://indexer.example/dl/2.torrent")
        self.assertEqual(b["bytes"], 700000000)
        merged = sources.finalize(res + res)                               # dedup by hash or link
        self.assertEqual(len(merged), 2)

    def test_error_feed(self):
        with self.assertRaises(RuntimeError):
            sources.parse_torznab(b'<error code="100" description="Invalid API Key"/>', "Feed")

    def test_no_sources(self):
        with self.assertRaises(sources.NoSources):
            sources.text_search("x", {"torznab": [], "sources": {}})

    def test_plugin_loading(self):
        path = os.path.join(_tmp, "plugin.py")
        with open(path, "w") as f:
            f.write("PROVIDERS=[{'id':'demo','label':'Demo','text_search':lambda q,kind=None:"
                    "[{'title':'Demo '+q+' 1080p','hash':'e'*40,'magnet':'','seeds':3,'peers':0,'bytes':10,'provider':'Demo'}]}]\n")
        old = sources.PLUGIN_PATH
        try:
            sources.PLUGIN_PATH = path
            sources._plugin_cache.clear()
            res, failed = sources.text_search("x", {"torznab": [], "sources": {}})
            self.assertEqual((len(res), failed, res[0]["quality"]), (1, [], "1080p"))
            self.assertTrue(res[0]["magnet"].startswith("magnet:?xt=urn:btih:" + "e" * 40))
            with self.assertRaises(sources.NoSources):                      # switched off in settings
                sources.text_search("x", {"torznab": [], "sources": {"demo": False}})
        finally:
            sources.PLUGIN_PATH = old
            sources._plugin_cache.clear()

    def test_torznab_settings_hide_and_keep_key(self):
        s = state.save_settings({"torznab": [{"name": "Prowlarr", "url": "http://prowlarr:9696/1/api", "apikey": "SECRET"}]})
        t = s["torznab"][0]
        self.assertNotIn("apikey", t)                                      # never sent back to the browser
        self.assertTrue(t["apikey_set"] and t["id"].startswith("tz-"))
        state.save_settings({"torznab": [{"id": t["id"], "name": "Renamed", "url": t["url"]}]})  # no key: keep it
        full = state.settings(reveal=True)["torznab"][0]
        self.assertEqual((full["name"], full["apikey"]), ("Renamed", "SECRET"))
        with self.assertRaises(ValueError):
            state.save_settings({"torznab": [{"url": "ftp://x"}]})
        state.save_settings({"torznab": []})


class Users(unittest.TestCase):
    def setUp(self):
        with state._lock:
            d = state._load()
            d["users"], d["user_data"], d["torrents"] = [], {}, {}
            d["watchlist"] = [{"key": "movie:tt9", "type": "movie", "id": "tt9", "name": "Old"}]   # pre-profile data
            d["progress"] = {"movie:tt9": {"pos": 1, "dur": 2, "pct": 50, "watched": False, "updated": 1, "ctx": {}}}
            d["torrents"]["a" * 40] = {"added": 1}

    def test_first_profile_is_admin_and_adopts_old_data(self):
        a = state.create_user("  Dad  ")
        self.assertEqual((a["name"], a["role"]), ("Dad", "admin"))
        self.assertEqual(state.watchlist(a["id"])[0]["id"], "tt9")
        self.assertEqual(state.progress(a["id"])[0]["key"], "movie:tt9")
        self.assertEqual(state.torrent_info("a" * 40)["owners"], [a["id"]])
        b = state.create_user("Kid", "admin")          # later profiles take the asked role
        self.assertEqual(b["role"], "admin")
        with self.assertRaises(ValueError):
            state.create_user("dad")                   # names are unique, case-insensitive
        with self.assertRaises(ValueError):
            state.create_user("<script>")

    def test_private_per_user(self):
        a, b = state.create_user("A"), state.create_user("B")
        state.set_recent(a["id"], ["alien 1979", "Alien 1979", " dune "])
        state.set_watchlist(a["id"], {"type": "movie", "id": "tt1", "name": "M"}, True)
        state.set_progress(a["id"], {"type": "movie", "id": "tt1"}, 10, 100)
        self.assertEqual(state.recent(a["id"]), ["alien 1979", "dune"])
        self.assertEqual((state.recent(b["id"]), state.watchlist(b["id"]), state.progress(b["id"])), ([], [], []))

    def test_admin_rules_and_delete(self):
        a, b = state.create_user("A"), state.create_user("B")
        with self.assertRaises(ValueError):
            state.update_user(a["id"], role="member")  # keep at least one admin
        state.update_user(b["id"], name="Bee", role="admin")
        state.update_user(a["id"], role="member")
        state.touch_torrent("b" * 40, owner=b["id"])
        state.touch_torrent("c" * 40, owner=b["id"])
        state.touch_torrent("c" * 40, owner=a["id"])   # shared download
        orphans = state.delete_user(a["id"])
        self.assertEqual(orphans, ["a" * 40])          # A (first profile) adopted the old download, now ownerless
        self.assertNotIn(a["id"], state.torrent_info("c" * 40)["owners"])
        self.assertIsNone(state.get_user(a["id"]))
        with self.assertRaises(ValueError):
            state.delete_user(b["id"])                 # last admin

    def test_stop_for_shared_and_foreign(self):
        import server
        a, b = state.create_user("A"), state.create_user("B")
        state.touch_torrent("d" * 40, owner=a["id"])
        state.touch_torrent("d" * 40, owner=b["id"])
        stopped = []
        old_stop = server.stop
        server.stop = lambda ih: stopped.append(ih) or {"ok": True}
        try:
            self.assertTrue(server.stop_for(state.get_user(b["id"]), "d" * 40).get("kept"))  # B leaves, A keeps it
            self.assertEqual(stopped, [])
            state.update_user(b["id"], role="member")
            with self.assertRaises(server.Forbidden):
                server.stop_for(state.get_user(b["id"]), "d" * 40)                       # not B's any more
            server.stop_for(state.get_user(a["id"]), "d" * 40)                           # last owner: deleted
            self.assertEqual(stopped, ["d" * 40])
        finally:
            server.stop = old_stop


class ServerHelpers(unittest.TestCase):
    def test_best_video(self):
        import server
        files = [{"idx": 0, "name": "x/sample.mkv", "size": 9e9, "included": True},
                 {"idx": 1, "name": "x/Show.S01E01.mkv", "size": 1e9, "included": True},
                 {"idx": 2, "name": "x/Show.S01E02.mkv", "size": 2e9, "included": True},
                 {"idx": 3, "name": "x/info.nfo", "size": 1, "included": True}]
        self.assertEqual(server.best_video(files)["idx"], 2)                       # largest, not sample
        self.assertEqual(server.best_video(files, {"season": 1, "episode": 1})["idx"], 1)
        self.assertIsNone(server.best_video([files[3]]))

    def test_pick_video_trusted_vs_sorted(self):
        import server
        # Sorted 1-based list (like TorrServer): Ep01 is id=1, Ep02 is id=2, Ep10 is id=3
        ts_files = [{"idx": 1, "name": "Pack/Show.S01E01.mkv", "size": 1e9, "included": True},
                    {"idx": 2, "name": "Pack/Show.S01E02.mkv", "size": 2e9, "included": True},
                    {"idx": 3, "name": "Pack/Show.S01E10.mkv", "size": 1e9, "included": True}]
        # Untrusted idx: raw file_idx=0 must NOT win over filename match
        picked = server.pick_video(ts_files, hint={"season": 1, "episode": 1},
                                   file_idx=0, file_name="Show.S01E10.mkv", trusted_idx=False)
        self.assertEqual(picked["idx"], 3)
        # Untrusted idx without filename falls back to episode hint
        picked2 = server.pick_video(ts_files, hint={"season": 1, "episode": 1},
                                    file_idx=2, file_name=None, trusted_idx=False)
        self.assertEqual(picked2["idx"], 1)
        # Trusted idx (rqbit): direct 0-based index wins
        rq_files = [{"idx": 0, "name": "Pack/Show.S01E10.mkv", "size": 1e9, "included": True},
                    {"idx": 1, "name": "Pack/Show.S01E01.mkv", "size": 2e9, "included": True}]
        picked3 = server.pick_video(rq_files, file_idx=0, trusted_idx=True)
        self.assertEqual(picked3["idx"], 0)

    def test_links_scheme_for_reverse_proxy(self):
        import server
        f = {"idx": 2, "name": "dir/Film.mp4", "size": 100}
        http_l = server.links("example.com", "a" * 40, f)
        https_l = server.links("example.com", "a" * 40, f, scheme="https")
        self.assertTrue(http_l["url"].startswith("http://example.com/stream/"))
        self.assertTrue(https_l["url"].startswith("https://example.com/stream/"))
        self.assertIn("https%3A%2F%2Fexample.com", https_l["vlc"])

    def test_post_requires_json_content_type(self):
        import io
        import server
        sent = []
        h = server.Handler.__new__(server.Handler)
        h.path = "/api/session"
        h.headers = {"Content-Type": "text/plain", "Content-Length": "2"}
        h.rfile = io.BytesIO(b"{}")
        h.send = lambda code, body, **kw: sent.append((code, body))
        h.do_POST()
        self.assertEqual(sent[0][0], 415)


class UpNextAndHlsSeek(unittest.TestCase):
    def test_next_episode_series_and_anime(self):
        meta = {
            "id": "tt12345", "type": "series", "name": "Demo Show", "poster": "", "background": "",
            "seasons": [
                {"season": 1, "episodes": [
                    {"s": 1, "e": 1, "name": "Pilot", "released": "2024-01-01"},
                    {"s": 1, "e": 2, "name": "Second", "released": "2024-01-08"},
                ]},
                {"season": 2, "episodes": [
                    {"s": 2, "e": 1, "name": "Return", "released": "2025-01-01"},
                    {"s": 2, "e": 2, "name": "Future", "released": "2099-01-01"},
                ]},
                {"season": 0, "episodes": [{"s": 0, "e": 1, "name": "Special", "released": "2024-06-01"}]},
            ],
        }
        # Same season
        n1 = catalog.next_episode(meta, {"type": "series", "season": 1, "episode": 1}, today="2026-01-01")
        self.assertEqual((n1["season"], n1["episode"], n1["short"]), (1, 2, "S01E02"))
        # Crosses into season 2 (skips specials)
        n2 = catalog.next_episode(meta, {"type": "series", "season": 1, "episode": 2}, today="2026-01-01")
        self.assertEqual((n2["season"], n2["episode"], n2["short"]), (2, 1, "S02E01"))
        # Unreleased future episode skipped
        self.assertIsNone(catalog.next_episode(meta, {"type": "series", "season": 2, "episode": 1}, today="2026-01-01"))
        # Anime with abs + imdb hints
        ameta = {
            "id": "kitsu:42", "type": "anime", "name": "Demo Anime", "poster": "", "background": "",
            "seasons": [{"season": 1, "episodes": [
                {"s": 1, "e": 1, "name": "Ep 1", "released": "2025-01-01"},
                {"s": 1, "e": 2, "name": "Ep 2", "released": "2025-01-08", "abs": 14, "imdbS": 2, "imdbE": 2},
            ]}],
        }
        na = catalog.next_episode(ameta, {"type": "anime", "ep": 1}, today="2026-01-01")
        self.assertEqual((na["ep"], na["short"]), (2, "Ep 2"))
        self.assertEqual(na["hint"], {"ep": 2, "abs": 14, "season": 2, "episode": 2})

    def test_up_next_for_auto_advance(self):
        import server
        uid = "u-upnext"
        with state._lock:
            state._load()["user_data"][uid] = {"watchlist": [], "progress": {}, "recent": []}
        # Watched S01E01 -> should promote to S01E02
        state.set_progress(uid, {"type": "series", "id": "tt11111", "name": "Show", "season": 1, "episode": 1}, 950, 1000)
        # In-progress movie -> stays as-is (up_next=False)
        state.set_progress(uid, {"type": "movie", "id": "tt22222", "name": "Film"}, 300, 1000)
        # Watched movie -> excluded
        state.set_progress(uid, {"type": "movie", "id": "tt33333", "name": "Done Film"}, 980, 1000)

        old_meta = catalog.meta
        catalog.meta = lambda k, mid, **kw: {
            "id": mid, "type": "series", "name": "Show", "poster": "", "background": "",
            "seasons": [{"season": 1, "episodes": [
                {"s": 1, "e": 1, "name": "One", "released": "2024-01-01"},
                {"s": 1, "e": 2, "name": "Two", "released": "2024-01-08"},
            ]}],
        }
        try:
            items = server.up_next_for(uid)
            by_id = {x["ctx"]["id"]: x for x in items}
            self.assertNotIn("tt33333", by_id)
            self.assertFalse(by_id["tt22222"]["up_next"])
            self.assertTrue(by_id["tt11111"]["up_next"])
            self.assertEqual((by_id["tt11111"]["ctx"]["season"], by_id["tt11111"]["ctx"]["episode"]), (1, 2))
        finally:
            catalog.meta = old_meta

    def test_hls_session_start_offset_and_supersede(self):
        import hls
        cmds = []
        stopped = []

        class FakeProc:
            pid = 99999
            stderr = None
            def poll(self):
                return None
            def wait(self):
                return 0

        old_avail, old_ff, old_probe, old_popen = hls.AVAILABLE, hls.FFMPEG, hls._probe, hls.subprocess.Popen
        try:
            hls.AVAILABLE = True
            hls.FFMPEG = "ffmpeg"
            hls._probe = lambda u: ("h264", "aac", None, 1800.0)
            def fake_popen(cmd, **kw):
                cmds.append(cmd)
                # Write init.mp4 in the target dir so get_file returns immediately without waiting
                out_dir = os.path.dirname(cmd[-1])
                if out_dir and os.path.isdir(out_dir):
                    with open(os.path.join(out_dir, "init.mp4"), "wb") as f:
                        f.write(b"fake-init")
                return FakeProc()
            hls.subprocess.Popen = fake_popen
            s1 = hls.Session("abc_1", "http://eng/play/abc/1", subs=False, start_sec=0)
            s1.start()
            self.assertNotIn("-ss", cmds[-1])
            s2 = hls.Session("abc_1_at1200", "http://eng/play/abc/1", subs=False, start_sec=1200)
            s2.start()
            # -ss must come BEFORE -i for fast HTTP Range input seeking
            self.assertLess(cmds[-1].index("-ss"), cmds[-1].index("-i"))
            self.assertEqual(cmds[-1][cmds[-1].index("-ss") + 1], "1200")
            # Supersede check: older session for same base_key is stopped
            s1.stop = lambda: stopped.append("s1")
            with hls._lock:
                hls._sessions.clear()
                hls._sessions["abc_1"] = s1
            try:
                data, ctype = hls.get_file("abc_1", "http://eng/play/abc/1", "init.mp4", start_sec=1200)
                self.assertEqual((data, ctype), (b"fake-init", "video/mp4"))
            finally:
                with hls._lock:
                    hls._sessions.clear()
            self.assertEqual(stopped, ["s1"])
            # Remux command: EAC3 -> AAC stereo, HEVC -> hvc1, fragmented MP4 to stdout
            hls._probe = lambda u: ("hevc", "eac3", None, 3100.5)
            rcmd = hls.remux_cmd("http://eng/play/abc/1", start_sec=600)
            self.assertLess(rcmd.index("-ss"), rcmd.index("-i"))
            self.assertIn("hvc1", rcmd)
            self.assertIn("aac", rcmd)
            self.assertEqual(rcmd[-1], "pipe:1")
        finally:
            hls.AVAILABLE, hls.FFMPEG, hls._probe, hls.subprocess.Popen = old_avail, old_ff, old_probe, old_popen


class EngineBackends(unittest.TestCase):
    def test_from_env_selection(self):
        import engine
        saved = {k: os.environ.get(k) for k in ("ENGINE", "ENGINE_URL", "RQBIT_URL", "TORRSERVER_URL", "TORRSERVER_CACHE_MB")}
        try:
            for k in saved:
                os.environ.pop(k, None)
            # Default: torrserver
            e = engine.from_env()
            self.assertEqual((e.name, e.mode, e.url), ("torrserver", "memory", "http://127.0.0.1:8090"))
            # Backwards compatibility: only RQBIT_URL set -> rqbit
            os.environ["RQBIT_URL"] = "http://127.0.0.1:3039"
            e2 = engine.from_env()
            self.assertEqual((e2.name, e2.mode, e2.url), ("rqbit", "disk", "http://127.0.0.1:3039"))
            # Explicit ENGINE overrides RQBIT_URL
            os.environ["ENGINE"] = "torrserver"
            os.environ["TORRSERVER_CACHE_MB"] = "96"
            e3 = engine.from_env()
            self.assertEqual((e3.name, e3.cache_mb), ("torrserver", 96))
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_torrserver_configure_add_list_delete(self):
        import engine
        import server
        import urllib.parse

        calls = []
        ih = "f" * 40
        eng = engine.TorrServerEngine("http://ts:8090", cache_mb=64, rate_kb=2000, peers=40, listen_port=4240)

        def fake_req(path, payload=None, timeout=20):
            calls.append((path, payload))
            if path == "/settings" and payload["action"] == "get":
                return {"CacheSize": 33554432, "UseDisk": True, "EnableDLNA": True}
            if path == "/settings" and payload["action"] == "set":
                return None
            if path == "/torrents" and payload["action"] == "list":
                if any(p.startswith("/stream?") for p, _ in calls):
                    return [{"hash": ih, "title": "Show", "stat": 5, "download_speed": 0,
                             "connected_seeders": 0, "preloaded_bytes": 0}]  # TorrentInDB (paused)
                return []
            if path.startswith("/stream?"):
                return {
                    "hash": ih.upper(),
                    "name": "Show Pack",
                    "file_stats": [
                        {"id": 1, "path": "Show/Show.S01E01.mkv", "length": 1_000_000_000},
                        {"id": 2, "path": "Show/Show.S01E02.mkv", "length": 1_200_000_000},
                    ],
                }
            if path == "/torrents" and payload["action"] == "rem":
                return None
            raise AssertionError(f"Unexpected call: {path} {payload}")

        eng._req = fake_req
        magnet = f"magnet:?xt=urn:btih:{ih}&dn=Show+Pack&tr=udp%3A%2F%2Ftracker%3A1337"
        res = eng.add(magnet, lambda fl, trusted: server.pick_video(fl, {"season": 1, "episode": 2},
                                                                    file_idx=0, trusted_idx=trusted))
        self.assertEqual(res["id"], ih)
        self.assertEqual(res["file"]["idx"], 2)
        self.assertEqual(eng.stream_url(ih, 2), f"http://ts:8090/play/{ih}/2")
        self.assertEqual(eng.disk_usage(), {"mode": "memory", "cache_mb": 64})

        # Verify BTSets forced RAM-only and rate/peer caps
        set_call = next(p for path, p in calls if path == "/settings" and p["action"] == "set")["sets"]
        self.assertFalse(set_call["UseDisk"])
        self.assertEqual(set_call["CacheSize"], 64 * 1024 * 1024)
        self.assertEqual(set_call["DownloadRateLimit"], 2000)
        self.assertEqual(set_call["ConnectionsLimit"], 40)
        self.assertEqual(set_call["PeersListenPort"], 4240)
        self.assertFalse(set_call["EnableDLNA"])

        # Verify double-unescape protection on /stream?link=...
        stream_path = next(path for path, _ in calls if path.startswith("/stream?"))
        raw_link = urllib.parse.parse_qs(urllib.parse.urlparse(stream_path).query)["link"][0]
        self.assertEqual(urllib.parse.unquote_plus(raw_link), magnet)

        # Verify list_active uses stored file when TorrServer evicted torrent to DB (stat == 5)
        tracked = {ih: {"file": res["file"], "owners": ["u-1"]}}
        active = eng.list_active(tracked, lambda fl, _: server.best_video(fl))
        self.assertEqual(len(active), 1)
        self.assertFalse(active[0]["active"])
        self.assertEqual(active[0]["file_obj"]["idx"], 2)

        # Delete sends action=rem
        eng.delete(ih)
        self.assertTrue(any(path == "/torrents" and p == {"action": "rem", "hash": ih} for path, p in calls))

        # Already-matching settings must NOT send action=set (avoids TorrServer BT reconnect)
        eng2 = engine.TorrServerEngine("http://ts:8090", cache_mb=64, rate_kb=2000, peers=40, listen_port=4240)
        set_calls = []
        eng2._req = lambda p, pl=None, timeout=20: (
            set_calls.append(pl) if (p == "/settings" and pl["action"] == "set")
            else (dict(set_call) if p == "/settings" else [])
        )
        eng2.list_ids()
        self.assertEqual(set_calls, [])

    def test_torrserver_list_files_db_fallback_and_switch(self):
        import json
        import engine
        import server

        ih = "9" * 40
        eng = engine.TorrServerEngine("http://ts:8090")
        db_data = json.dumps({"TorrServer": {"Files": [
            {"id": 1, "path": "Pack/Show.S01E01.mkv", "length": 1_000_000_000},
            {"id": 2, "path": "Pack/Show.S01E02.mkv", "length": 1_100_000_000},
            {"id": 3, "path": "Pack/readme.txt", "length": 500},
        ]}})
        eng._configured = True
        eng._req = lambda p, pl=None, timeout=20: {"hash": ih, "stat": 5, "data": db_data}

        a = state.create_user("PackUser")
        b = state.create_user("OtherUser", "member")
        state.touch_torrent(ih, owner=a["id"], file={"idx": 1, "name": "Pack/Show.S01E01.mkv", "size": 1_000_000_000})
        old_eng = server.ENG
        server.ENG = eng
        try:
            # Lists only video files (filters readme.txt) even when paused in DB
            fl = server.torrent_files(a, ih)
            self.assertEqual([f["idx"] for f in fl["files"]], [1, 2])
            self.assertEqual(fl["active"], 1)
            # Foreign member cannot inspect or switch
            with self.assertRaises(server.Forbidden):
                server.torrent_files(b, ih)
            # Switch by episode hint finds S01E02 inside the same pack
            sw = server.switch_file(a, ih, "localhost:8772", hint={"season": 1, "episode": 2})
            self.assertTrue(sw["matched"])
            self.assertEqual(sw["file"], "Show.S01E02.mkv")
            self.assertEqual(state.torrent_info(ih)["file"]["idx"], 2)
            # Non-existent episode returns matched=False
            miss = server.switch_file(a, ih, "localhost:8772", hint={"season": 2, "episode": 1})
            self.assertFalse(miss["matched"])
        finally:
            server.ENG = old_eng

    def test_progressive_search_and_cache(self):
        import time
        sources.clear_cache()
        calls = {"fast": 0, "slow": 0}

        def fast(q, kind=None):
            calls["fast"] += 1
            return [{"title": "Film 1080p", "hash": "1" * 40, "magnet": "", "seeds": 20, "peers": 0, "bytes": 100, "provider": "Fast"}]

        def slow(q, kind=None):
            calls["slow"] += 1
            time.sleep(0.05)
            return [{"title": "Film 720p", "hash": "2" * 40, "magnet": "", "seeds": 5, "peers": 0, "bytes": 50, "provider": "Slow"}]

        old_provs = sources.providers
        sources.providers = lambda s: [
            {"id": "fast", "label": "Fast", "text_search": fast},
            {"id": "slow", "label": "Slow", "text_search": slow},
        ]
        try:
            updates = list(sources.iter_text_search("film", {"torznab": [], "sources": {}}))
            self.assertEqual(len(updates), 2)
            self.assertEqual((updates[0][0], updates[0][1], len(updates[0][2])), (1, 2, 1))
            self.assertEqual((updates[1][0], updates[1][1], len(updates[1][2])), (2, 2, 2))
            # Second identical search hits cache (single immediate yield, zero extra provider calls)
            cached = list(sources.iter_text_search("Film ", {"torznab": [], "sources": {}}))
            self.assertEqual(len(cached), 1)
            self.assertEqual(len(cached[0][2]), 2)
            self.assertEqual((calls["fast"], calls["slow"]), (1, 1))
        finally:
            sources.providers = old_provs
            sources.clear_cache()

    def test_cleanup_memory_mode_ignores_max_gb(self):
        import engine
        import server
        eng = engine.TorrServerEngine("http://ts:8090")
        ih_old, ih_fresh = "1" * 40, "2" * 40
        deleted = []
        eng.list_ids = lambda: [ih_old, ih_fresh]
        eng.delete = lambda ih: deleted.append(ih)
        old_eng = server.ENG
        server.ENG = eng
        try:
            state.save_settings({"cleanup": {"enabled": True, "idle_hours": 1, "max_gb": 1}})
            with state._lock:
                d = state._load()
                d["torrents"] = {
                    ih_old: {"added": 100, "last_access": 100, "owners": ["u-1"]},
                    ih_fresh: {"added": 10000, "last_access": 10000, "owners": ["u-1"]},
                }
            removed = server.cleanup_once(now=10000 + 60)
            self.assertEqual(removed, [(ih_old, "idle")])
            self.assertEqual(deleted, [ih_old])
        finally:
            server.ENG = old_eng


class TmdbCatalog(unittest.TestCase):
    def test_tmdb_settings_hide_keep_and_clear(self):
        s = state.save_settings({"tmdb": {"enabled": True, "apikey": "MY_TMDB_KEY"}})
        self.assertNotIn("apikey", s["tmdb"])
        self.assertTrue(s["tmdb"]["enabled"] and s["tmdb"]["apikey_set"])
        # Empty key keeps the stored secret
        state.save_settings({"tmdb": {"enabled": False, "apikey": ""}})
        full = state.settings(reveal=True)["tmdb"]
        self.assertEqual((full["enabled"], full["apikey"]), (False, "MY_TMDB_KEY"))
        # clear_key removes it
        s2 = state.save_settings({"tmdb": {"clear_key": True}})
        self.assertFalse(s2["tmdb"]["apikey_set"])
        self.assertEqual(state.settings(reveal=True)["tmdb"]["apikey"], "")

    def test_maturity_mapping(self):
        self.assertEqual(catalog.maturity_of("G"), "kids")
        self.assertEqual(catalog.maturity_of("TV-PG"), "kids")
        self.assertEqual(catalog.maturity_of("PG-13"), "teen")
        self.assertEqual(catalog.maturity_of("TV-14"), "teen")
        self.assertEqual(catalog.maturity_of("R"), "adult")
        self.assertEqual(catalog.maturity_of("TV-MA"), "adult")
        self.assertEqual(catalog.maturity_of(""), "")

    def test_tmdb_movie_and_series_meta(self):
        old_get = catalog._tmdb_get
        def fake_get(path, key, params=None, ttl=1800):
            if path == "/movie/693134":
                return {
                    "id": 693134, "title": "Dune: Part Two", "release_date": "2024-02-27",
                    "overview": "Paul Atreides unites...", "vote_average": 8.3, "runtime": 166,
                    "poster_path": "/p.jpg", "backdrop_path": "/b.jpg", "genres": [{"id": 878, "name": "Sci-Fi"}],
                    "external_ids": {"imdb_id": "tt15239678"},
                    "credits": {"cast": [{"name": "Timothee"}], "crew": [{"job": "Director", "name": "Denis"}]},
                    "videos": {"results": [{"site": "YouTube", "type": "Trailer", "key": "Way9Dexny3w"}]},
                    "release_dates": {"results": [{"iso_3166_1": "US", "release_dates": [{"certification": "PG-13"}]}]},
                }
            if path == "/find/tt33043892":
                return {"tv_results": [{"id": 259909}]}
            if path == "/tv/259909":
                return {
                    "id": 259909, "name": "Demo Show", "first_air_date": "2025-07-11",
                    "overview": "Plot", "vote_average": 8.5, "episode_run_time": [50],
                    "external_ids": {"imdb_id": "tt33043892"},
                    "content_ratings": {"results": [{"iso_3166_1": "US", "rating": "TV-MA"}]},
                    "seasons": [{"season_number": 1, "episode_count": 2}],
                }
            if path == "/tv/259909/season/1":
                return {"episodes": [
                    {"episode_number": 1, "name": "Ep 1", "air_date": "2025-07-11", "overview": "First"},
                    {"episode_number": 2, "name": "Ep 2", "air_date": "2025-07-18", "overview": "Second"},
                ]}
            raise AssertionError(f"Unexpected TMDB call: {path}")

        catalog._tmdb_get = fake_get
        try:
            tmdb_cfg = {"enabled": True, "apikey": "KEY"}
            mv = catalog.meta("movie", "tmdb:693134", tmdb=tmdb_cfg)
            self.assertEqual((mv["id"], mv["imdb_id"], mv["cert"], mv["maturity"]), ("tt15239678", "tt15239678", "PG-13", "teen"))
            self.assertEqual((mv["director"], mv["trailer"], mv["runtime"]), (["Denis"], "Way9Dexny3w", "166 min"))
            tv = catalog.meta("series", "tt33043892", tmdb=tmdb_cfg)
            self.assertEqual((tv["cert"], tv["maturity"]), ("TV-MA", "adult"))
            self.assertEqual(len(tv["seasons"][0]["episodes"]), 2)
        finally:
            catalog._tmdb_get = old_get


class HouseholdProfiles(unittest.TestCase):
    def test_profile_pin_and_cookie_invalidation(self):
        # Ensure at least one admin exists so we can create a PIN-locked member
        if not state.users():
            state.create_user("HouseholdAdmin")
        with self.assertRaises(ValueError):
            state.create_user("BadPin", "member", pin="12")
        with self.assertRaises(ValueError):
            state.create_user("BadPin2", "member", pin="abcd")

        u = state.create_user("PinUser", "member", maturity="teen", pin="2468")
        self.assertTrue(u["has_pin"])
        self.assertEqual(u["maturity"], "teen")
        self.assertNotIn("pin_hash", u)
        self.assertNotIn("pin_ver", u)
        self.assertNotIn("pin_hash", state.get_user(u["id"]))

        # Missing or wrong PIN rejected
        with self.assertRaises(PermissionError):
            state.session_token(u["id"])
        with self.assertRaises(PermissionError):
            state.session_token(u["id"], "0000")

        # Correct PIN yields versioned cookie token; bare uid cookie rejected
        prof, tok = state.session_token(u["id"], "2468")
        self.assertEqual(prof["id"], u["id"])
        self.assertIn(".", tok)
        self.assertIsNone(state.get_user_by_cookie(u["id"]))
        self.assertIsNone(state.get_user_by_cookie(u["id"] + ".wrong"))
        self.assertEqual(state.get_user_by_cookie(tok)["id"], u["id"])

        # Changing PIN invalidates the old cookie token
        state.update_user(u["id"], pin="1357")
        self.assertIsNone(state.get_user_by_cookie(tok))
        _, tok2 = state.session_token(u["id"], "1357")
        self.assertEqual(state.get_user_by_cookie(tok2)["id"], u["id"])

        # Clearing PIN removes lock and allows bare uid cookie again
        u2 = state.update_user(u["id"], clear_pin=True)
        self.assertFalse(u2["has_pin"])
        self.assertEqual(state.get_user_by_cookie(u["id"])["id"], u["id"])

    def test_per_profile_prefs_isolation(self):
        import server
        if not state.users():
            state.create_user("PrefsAdmin")
        m1 = state.create_user("PrefMember1", "member")
        m2 = state.create_user("PrefMember2", "member")
        # Member 1 saves custom prefs; Member 2 still inherits global defaults
        saved = state.save_user_prefs(m1["id"], {"quality": "720p", "allow_4k": True, "max_movie_gb": 4})
        self.assertEqual((saved["quality"], saved["allow_4k"], saved["max_movie_gb"]), ("720p", True, 4.0))
        v1 = server.settings_view(m1)
        v2 = server.settings_view(m2)
        self.assertEqual(set(v1.keys()), {"prefs"})
        self.assertEqual(v1["prefs"]["quality"], "720p")
        self.assertNotEqual(v2["prefs"]["quality"], "720p")

    def test_maturity_filtering_and_guards(self):
        import server
        self.assertTrue(catalog.maturity_allowed("kids", "kids", ["Animation", "Family"]))
        self.assertFalse(catalog.maturity_allowed("teen", "kids", ["Action"]))
        self.assertFalse(catalog.maturity_allowed("", "kids", ["Horror"]))
        self.assertTrue(catalog.maturity_allowed("teen", "teen", ["Action"]))
        self.assertFalse(catalog.maturity_allowed("adult", "teen", ["Drama"]))
        self.assertFalse(catalog.maturity_allowed("", "teen", ["Ecchi"]))
        self.assertTrue(catalog.maturity_allowed("adult", "all", ["Horror"]))

        kid = {"id": "u-kid", "role": "member", "maturity": "kids"}
        teen = {"id": "u-teen", "role": "member", "maturity": "teen"}
        adult = {"id": "u-adult", "role": "admin", "maturity": "all"}

        old_meta = catalog.meta
        try:
            catalog.meta = lambda k, mid, **kw: {"id": mid, "name": "Dark Show", "cert": "TV-MA",
                                                  "maturity": "adult", "genres": ["Crime"]}
            with self.assertRaises(server.Forbidden):
                server.meta_for(kid, "series", "tt1111111")
            with self.assertRaises(server.Forbidden):
                server.meta_for(teen, "series", "tt1111111")
            self.assertEqual(server.meta_for(adult, "series", "tt1111111")["name"], "Dark Show")

            catalog.meta = lambda k, mid, **kw: {"id": mid, "name": "Family Film", "cert": "PG",
                                                  "maturity": "kids", "genres": ["Animation"]}
            self.assertEqual(server.meta_for(kid, "movie", "tt2222222")["name"], "Family Film")
        finally:
            catalog.meta = old_meta

        with self.assertRaises(server.Forbidden):
            server._check_search_allowed(kid)
        server._check_search_allowed(teen)
        server._check_search_allowed(adult)


class TracksAndSubtitles(unittest.TestCase):
    def test_parse_probe_tracks_and_remux_selection(self):
        import hls
        doc = {
            "format": {"duration": "2400.5"},
            "streams": [
                {"index": 0, "codec_type": "video", "codec_name": "hevc"},
                {"index": 1, "codec_type": "audio", "codec_name": "eac3", "channels": 6,
                 "tags": {"language": "eng", "title": "English 5.1"}},
                {"index": 2, "codec_type": "audio", "codec_name": "aac", "channels": 2,
                 "tags": {"language": "jpn"}},
                {"index": 3, "codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle",
                 "tags": {"language": "eng"}},  # bitmap: skipped
                {"index": 4, "codec_type": "subtitle", "codec_name": "subrip",
                 "tags": {"language": "eng", "title": "Full"}},
                {"index": 5, "codec_type": "subtitle", "codec_name": "ass",
                 "tags": {"language": "jpn"}},
            ],
        }
        vcodec, acodec, def_sub, dur, audios, subs = hls._parse_probe(doc)
        self.assertEqual((vcodec, acodec, dur), ("hevc", "eac3", 2400.5))
        self.assertEqual(len(audios), 2)
        self.assertEqual(audios[0]["label"], "English 5.1 (EAC3 5.1)")
        self.assertEqual(audios[1]["label"], "Japanese (AAC 2.0)")
        # Subtitle idx preserves 0:s:<idx> (index 0 was bitmap PGS, so text subs are idx 1 and 2)
        self.assertEqual([s["idx"] for s in subs], [1, 2])
        self.assertEqual(subs[0]["label"], "English · Full")
        self.assertEqual(def_sub["rel"], 1)

        # Verify remux_cmd selects requested audio track (AAC copy) + sidecar VTT output
        old_avail, old_ff, old_probe = hls.AVAILABLE, hls.FFMPEG, hls._probe
        url = "http://eng/play/deadbeef/1"
        try:
            hls.AVAILABLE, hls.FFMPEG = True, "ffmpeg"
            hls._probe = lambda u: (vcodec, acodec, def_sub, dur)
            with hls._probe_lock:
                hls._tracks_cache[url] = (1e12, audios, subs)
            cmd = hls.remux_cmd(url, start_sec=120, audio_idx=1, sub_idx=1, sub_out="/tmp/s.vtt")
            self.assertIn("0:a:1?", cmd)
            # Track 1 is AAC, so it copies audio without re-encoding
            self.assertEqual(cmd[cmd.index("-c:a") + 1], "copy")
            self.assertIn("0:s:1?", cmd)
            self.assertEqual(cmd[-1], "/tmp/s.vtt")
        finally:
            hls.AVAILABLE, hls.FFMPEG, hls._probe = old_avail, old_ff, old_probe
            with hls._probe_lock:
                hls._tracks_cache.pop(url, None)

    def test_remux_sub_incremental_read(self):
        import hls
        sid = "a1b2c3d4e5f60708"
        path = hls.remux_sub_open(sid)
        try:
            r0 = hls.remux_sub_read(sid, 0)
            self.assertEqual((r0["text"], r0["offset"], r0["done"]), ("", 0, False))
            with open(path, "wb") as f:
                f.write("WEBVTT\n\n00:00.500 --> 00:02.000\nCafé\n\n".encode("utf-8"))
            r1 = hls.remux_sub_read(sid, 0)
            self.assertIn("Café", r1["text"])
            self.assertFalse(r1["done"])
            # Second read from new offset returns empty until more arrives
            r2 = hls.remux_sub_read(sid, r1["offset"])
            self.assertEqual((r2["text"], r2["offset"]), ("", r1["offset"]))
            hls.remux_sub_done(sid)
            r3 = hls.remux_sub_read(sid, r1["offset"])
            self.assertTrue(r3["done"])
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

    def test_profile_avatar_create_update_and_validate(self):
        if not state.users():
            state.create_user("AvatarAdmin")
        a = state.create_user("AvatarAlex", "member", avatar="Fox")
        self.assertEqual(a["avatar"], "fox")
        self.assertEqual(state.get_user(a["id"])["avatar"], "fox")
        b = state.update_user(a["id"], avatar="robot")
        self.assertEqual(b["avatar"], "robot")
        c = state.update_user(a["id"], avatar="")
        self.assertEqual(c["avatar"], "")
        with self.assertRaises(ValueError):
            state.update_user(a["id"], avatar="<script>")
        with self.assertRaises(ValueError):
            state.create_user("AvatarBad", "member", avatar="x" * 30)
        state.delete_user(a["id"])


class StremioAddons(unittest.TestCase):
    def test_base_url_and_masking(self):
        self.assertEqual(sources.stremio_base_url("https://addon.example/manifest.json"), "https://addon.example")
        self.assertEqual(sources.stremio_base_url("https://addon.example/configure"), "https://addon.example")
        self.assertEqual(sources.stremio_base_url("stremio://addon.example/cfg=1/MANIFEST.JSON"),
                         "https://addon.example/cfg=1")
        self.assertEqual(sources.stremio_base_url("https://addon.example/sub/"), "https://addon.example/sub")
        with self.assertRaises(ValueError):
            sources.stremio_base_url("ftp://addon.example/manifest.json")

        # Plain manifest URL has no secret path; configured or authenticated URLs are masked
        self.assertEqual(state.mask_addon_url("https://addon.example/manifest.json"),
                         "https://addon.example/manifest.json")
        self.assertEqual(state.mask_addon_url("stremio://addon.example/secret-token/manifest.json"),
                         "https://addon.example/…/manifest.json")
        self.assertEqual(state.mask_addon_url("https://user:pass@addon.example:8443/manifest.json?k=v"),
                         "https://addon.example:8443/…/manifest.json")

    def test_manifest_caps(self):
        self.assertEqual(
            sources._manifest_stream_caps({"id": "a", "name": "A", "resources": ["stream"],
                                           "types": ["movie", "series"], "idPrefixes": ["tt"]}),
            {"types": ["movie", "series"], "id_prefixes": ["tt"]},
        )
        self.assertEqual(
            sources._manifest_stream_caps({"id": "b", "name": "B", "types": ["movie"],
                                           "resources": [{"name": "stream", "types": ["series"], "idPrefixes": ["kitsu"]}]}),
            {"types": ["series"], "id_prefixes": ["kitsu"]},
        )
        self.assertIsNone(sources._manifest_stream_caps({"id": "c", "name": "C", "resources": ["catalog"]}))
        old_get = sources.get_json
        try:
            sources.get_json = lambda url, data=None, headers=None: {
                "id": "org.example.subs", "name": "Subs", "resources": ["subtitles"],
            }
            with self.assertRaises(RuntimeError) as cm:
                sources.stremio_manifest("https://subs.example/configure")
            self.assertEqual(str(cm.exception), "Addon provides subtitles only (no streams or catalogs)")
        finally:
            sources.get_json = old_get

    def test_parse_streams(self):
        h1, h2 = "1" * 40, "2" * 40
        payload = {
            "streams": [
                {
                    "name": "Demo\n1080p",
                    "title": "Show.S01E02.WEB-DL.x265\n👤 85 💾 1.45 GB ⚙️ FeedOne\n🇬🇧 / 🇯🇵",
                    "infoHash": h1.upper(),
                    "fileIdx": 4,
                    "sources": ["tracker:udp://tracker.example:1337/announce", "dht:" + h1],
                    "behaviorHints": {"filename": "Show.S01E02.mkv", "videoSize": 1_550_000_000},
                },
                {
                    "name": "MagnetOnly",
                    "description": "Movie.2024.4K.mp4\nSeeds: 12  2.5 GB",
                    "url": f"magnet:?xt=urn:btih:{h2}&dn=Movie",
                },
                {
                    "name": "DirectHttp",
                    "title": "Not a torrent stream",
                    "url": "https://cdn.example/video.mp4",
                },
            ]
        }
        res = sources.parse_stremio_streams(payload, "MyAddon")
        self.assertEqual(len(res), 2)
        a, b = res
        self.assertEqual(a["hash"], h1)
        self.assertEqual((a["seeds"], a["bytes"], a["file_idx"]), (85, 1_550_000_000, 4))
        self.assertEqual(a["file"], "Show.S01E02.mkv")
        self.assertEqual(a["provider"], "MyAddon · FeedOne")
        self.assertIn("tracker.example", a["magnet"])
        self.assertIn("🇬🇧", a["langs"])
        self.assertTrue(a["exact"])
        self.assertEqual((b["hash"], b["seeds"], b["bytes"]), (h2, 12, 2_500_000_000))
        fin = sources.finalize(res)
        self.assertEqual(fin[0]["quality"], "1080p")  # inherited from stream name
        self.assertTrue(fin[0]["hevc"])
        self.assertEqual(fin[1]["quality"], "4K")
        self.assertTrue(fin[1]["mp4"])

    def test_addon_settings_hide_and_keep_url(self):
        secret_url = "stremio://addon.example/token=supersecret/manifest.json"
        s = state.save_settings({"addons": [{"name": "My Addon", "url": secret_url}]})
        a = s["addons"][0]
        self.assertNotIn("url", a)                                         # raw URL never sent back
        self.assertTrue(a["url_set"] and a["id"].startswith("st-"))
        self.assertEqual(a["url_masked"], "https://addon.example/…/manifest.json")
        # Re-saving without url keeps the stored secret URL
        state.save_settings({"addons": [{"id": a["id"], "name": "Renamed", "enabled": True}]})
        full = state.settings(reveal=True)["addons"][0]
        self.assertEqual((full["name"], full["url"]), ("Renamed", "https://addon.example/token=supersecret/manifest.json"))
        with self.assertRaises(ValueError):
            state.save_settings({"addons": [{"name": "Bad", "url": "ftp://nope"}]})
        with self.assertRaises(ValueError):
            state.save_settings({"addons": [{"name": "Empty", "url": ""}]})
        state.save_settings({"addons": []})

    def test_stremio_provider_routing_and_id_only_search(self):
        h = "f" * 40
        calls = []
        old_get = sources.get_json
        def fake_get(url, data=None, headers=None):
            calls.append(url)
            if url.endswith("/manifest.json"):
                return {"id": "org.example.demo", "name": "Demo", "resources": ["stream"],
                        "types": ["movie", "series"], "idPrefixes": ["tt", "kitsu"]}
            return {"streams": [{"title": "Demo.1080p.mp4", "infoHash": h, "behaviorHints": {"videoSize": 500_000_000}}]}
        sources.get_json = fake_get
        sources.clear_cache()
        try:
            cfg = {"torznab": [], "sources": {},
                   "addons": [{"id": "st-1", "name": "Demo", "url": "https://addon.example/cfg/manifest.json", "enabled": True}]}
            # Text search raises IdOnlySources (not NoSources) when only Stremio addons are enabled
            with self.assertRaises(sources.IdOnlySources):
                sources.text_search("matrix", cfg)
            # Movie lookup by IMDb ID
            res, failed = sources.id_search("movie", "tt0133093", None, None, "The Matrix", cfg)
            self.assertEqual((len(res), failed), (1, []))
            self.assertIn("https://addon.example/cfg/stream/movie/tt0133093.json", calls)
            # Series episode lookup
            res, _ = sources.id_search("series", "tt0903747", 1, 2, "Show", cfg)
            self.assertEqual(len(res), 1)
            self.assertIn("https://addon.example/cfg/stream/series/tt0903747:1:2.json", calls)
            # Anime falls back to 'series' stream type when manifest lists 'series' + 'kitsu' prefix
            res, _ = sources.id_search("anime", "kitsu:12", None, 3, "Anime", cfg)
            self.assertEqual(len(res), 1)
            self.assertIn("https://addon.example/cfg/stream/series/kitsu:12:3.json", calls)
            # Unmatched id prefix (tmdb:) is skipped cleanly without requesting stream
            n_before = len(calls)
            res, _ = sources.id_search("movie", "tmdb:999", None, None, "X", cfg)
            self.assertEqual((res, len(calls)), ([], n_before))
            # Disabling addon raises NoSources
            cfg["addons"][0]["enabled"] = False
            with self.assertRaises(sources.NoSources):
                sources.text_search("matrix", cfg)
        finally:
            sources.get_json = old_get
            sources.clear_cache()


class CatalogRegionFilters(unittest.TestCase):
    def test_country_and_language_validation(self):
        self.assertEqual(catalog.normalize_country("ph"), "PH")
        self.assertEqual(catalog.normalize_country(" all "), "")
        self.assertEqual(catalog.normalize_country(""), "")
        self.assertEqual(catalog.normalize_language("TL"), "tl")
        self.assertEqual(catalog.normalize_language("all"), "")
        self.assertEqual(catalog.normalize_language(None), "")
        for bad in ("USA", "12", "p", "P!"):
            with self.assertRaises(ValueError):
                catalog.normalize_country(bad)
        for bad in ("tgl", "12", "e", "e-"):
            with self.assertRaises(ValueError):
                catalog.normalize_language(bad)

    def test_tmdb_discover_params_and_defaults(self):
        calls = []
        old_tmdb = catalog._tmdb_get

        def fake_tmdb(path, key, params=None, ttl=1800):
            calls.append((path, dict(params or {})))
            if path.startswith("/genre/"):
                return {"genres": [{"id": 18, "name": "Drama"}]}
            return {"results": [{"id": 42, "title": "Regional Film", "release_date": "2024-05-01", "genre_ids": [18]}]}

        catalog._tmdb_get = fake_tmdb
        catalog.clear_cache()
        try:
            tmdb = {"enabled": True, "apikey": "testkey", "country": "PH", "language": "tl"}
            # Default settings apply when country/language are omitted
            items = catalog.catalog("movie", "top", tmdb=tmdb)
            self.assertEqual(len(items), 1)
            disc_path, disc_params = calls[-1]
            self.assertEqual(disc_path, "/discover/movie")
            self.assertEqual(disc_params["with_origin_country"], "PH")
            self.assertEqual(disc_params["with_original_language"], "tl")

            # Featured (imdbRating) relaxes vote_count.gte when regional filter is active
            catalog.catalog("movie", "imdbRating", tmdb=tmdb)
            self.assertEqual(calls[-1][1]["vote_count.gte"], "25")

            # Explicit empty strings override defaults back to global browse
            catalog.catalog("movie", "imdbRating", tmdb=tmdb, country="", language="")
            self.assertNotIn("with_origin_country", calls[-1][1])
            self.assertNotIn("with_original_language", calls[-1][1])
            self.assertEqual(calls[-1][1]["vote_count.gte"], "300")

            # Explicit per-request override works on series too
            catalog.catalog("series", "top", tmdb=tmdb, country="KR", language="ko")
            self.assertEqual(calls[-1][0], "/discover/tv")
            self.assertEqual(calls[-1][1]["with_origin_country"], "KR")
            self.assertEqual(calls[-1][1]["with_original_language"], "ko")

            # Title search stays broad (does not drop results via discover-only filters)
            catalog.catalog("movie", "top", search="Hello", tmdb=tmdb)
            self.assertEqual(calls[-1][0], "/search/movie")
            self.assertNotIn("with_origin_country", calls[-1][1])

            # Regional certification_country + certification.lte match the active country
            catalog.catalog("movie", "top", tmdb=tmdb, max_maturity="teen", country="PH", language="tl")
            self.assertEqual(calls[-1][1]["certification_country"], "PH")
            self.assertEqual(calls[-1][1]["certification.lte"], "R-13")
            catalog.catalog("movie", "top", tmdb=tmdb, max_maturity="kids", country="JP", language="ja")
            self.assertEqual(calls[-1][1]["certification_country"], "JP")
            self.assertEqual(calls[-1][1]["certification.lte"], "G")
            catalog.catalog("movie", "top", tmdb=tmdb, max_maturity="teen", country="", language="")
            self.assertEqual(calls[-1][1]["certification_country"], "US")
            self.assertEqual(calls[-1][1]["certification.lte"], "PG-13")
        finally:
            catalog._tmdb_get = old_tmdb
            catalog.clear_cache()

    def test_regional_cert_mapping_and_kids_romance_block(self):
        self.assertEqual(catalog.maturity_of("R-13"), "teen")
        self.assertEqual(catalog.maturity_of("PG12"), "teen")
        self.assertEqual(catalog.maturity_of("R-16"), "adult")
        self.assertEqual(catalog.maturity_of("R-18"), "adult")
        self.assertFalse(catalog.maturity_allowed("", "kids", ["Romance"]))
        self.assertTrue(catalog.maturity_allowed("teen", "teen", ["Romance"]))
        self.assertFalse(catalog.maturity_allowed("adult", "teen", ["Romance"]))
        doc = {"release_dates": {"results": [
            {"iso_3166_1": "US", "release_dates": [{"certification": "PG-13"}]},
            {"iso_3166_1": "PH", "release_dates": [{"certification": "R-18"}]},
        ]}}
        self.assertEqual(catalog._tmdb_cert_movie(doc, "PH"), "R-18")
        self.assertEqual(catalog._tmdb_cert_movie(doc, ""), "PG-13")

    def test_tmdb_region_settings_persistence_and_validation(self):
        saved = state.save_settings({"tmdb": {"enabled": True, "apikey": "secret-k", "country": "ph", "language": "TL"}})
        self.assertEqual(saved["tmdb"]["country"], "PH")
        self.assertEqual(saved["tmdb"]["language"], "tl")
        self.assertTrue(saved["tmdb"]["apikey_set"])
        self.assertNotIn("apikey", saved["tmdb"])
        with self.assertRaises(ValueError):
            state.save_settings({"tmdb": {"country": "INVALID"}})
        with self.assertRaises(ValueError):
            state.save_settings({"tmdb": {"language": "invalid"}})
        # Clean up test settings
        state.save_settings({"tmdb": {"enabled": False, "clear_key": True, "country": "", "language": ""}})


class StremioCatalogsAndMeta(unittest.TestCase):
    def test_catalog_meta_manifest_and_admin_only_gating(self):
        import server
        h = "a" * 40
        old_src_get = sources.get_json
        old_cat_get = catalog._get
        created = []
        admin = state.create_user("AddonAdmin", "admin")
        created.append(admin)
        member = state.create_user("AddonMember", "member")
        created.append(member)

        manifests = {
            "https://cat.example/manifest.json": {
                "id": "org.example.cat",
                "name": "Regional Hub",
                "version": "1.2.0",
                "resources": ["catalog", "meta"],
                "types": ["movie", "tv"],
                "idPrefixes": ["reg:"],
                "catalogs": [
                    {"type": "movie", "id": "featured", "name": "Regional Picks",
                     "extra": [{"name": "genre", "options": ["Drama", "Comedy"]}, {"name": "skip"}]},
                    {"type": "tv", "id": "shows", "name": "Local Series"},
                    {"type": "movie", "id": "search-only", "name": "Search Only",
                     "extra": [{"name": "search", "isRequired": True}]},
                ],
            },
            "https://priv.example/manifest.json": {
                "id": "org.example.priv",
                "name": "Admin Hub",
                "version": "1.0.0",
                "resources": ["catalog", "meta", "stream"],
                "types": ["movie"],
                "idPrefixes": ["priv:"],
                "catalogs": [{"type": "movie", "id": "vault", "name": "Vault"}],
            },
        }

        def fake_src_get(url, data=None, headers=None):
            if url in manifests:
                return manifests[url]
            if url == "https://priv.example/stream/movie/priv:1.json":
                return {"streams": [{"title": "Vault.Film.1080p.mp4", "infoHash": h, "behaviorHints": {"videoSize": 900_000_000}}]}
            raise AssertionError(f"Unexpected sources URL: {url}")

        def fake_cat_get(path, ttl=1800, base=catalog.BASE):
            if base == "https://cat.example" and path == "/catalog/movie/featured/genre=Drama&skip=20.json":
                return {"metas": [
                    {"id": "reg:101", "type": "movie", "name": "Drama Film", "releaseInfo": "2024", "genres": ["Drama"]},
                    {"id": "reg:102", "type": "movie", "name": "Horror Film", "releaseInfo": "2024", "genres": ["Horror"]},
                ]}
            if base == "https://cat.example" and path == "/meta/tv/reg:200.json":
                return {"meta": {
                    "id": "reg:200", "type": "tv", "name": "Local Show", "releaseInfo": "2023",
                    "genres": ["Drama"], "description": "Series desc",
                    "videos": [
                        {"season": 1, "episode": 2, "name": "Ep Two"},
                        {"season": 1, "episode": 1, "name": "Ep One"},
                    ],
                }}
            if base == "https://priv.example" and path == "/catalog/movie/vault.json":
                return {"metas": [{"id": "priv:1", "type": "movie", "name": "Private Film", "releaseInfo": "2025"}]}
            if base == "https://priv.example" and path == "/meta/movie/priv:1.json":
                return {"meta": {"id": "priv:1", "type": "movie", "name": "Private Film", "releaseInfo": "2025"}}
            raise AssertionError(f"Unexpected catalog URL: {base}{path}")

        sources.get_json = fake_src_get
        catalog._get = fake_cat_get
        sources.clear_cache()
        catalog.clear_cache()
        try:
            # Catalog-only addon manifest accepted; search-required catalog skipped; 'tv' normalized to 'series'
            info = sources.stremio_manifest("https://cat.example/manifest.json")
            self.assertEqual(info["resources"], ["catalog", "meta"])
            self.assertFalse(info["has_stream"])
            self.assertTrue(info["has_meta"])
            self.assertEqual([(c["type"], c["id"]) for c in info["catalogs"]], [("movie", "featured"), ("series", "shows")])

            saved = state.save_settings({"addons": [
                {"name": "Regional Hub", "url": "https://cat.example/manifest.json", "enabled": True, "admin_only": False},
                {"name": "Admin Hub", "url": "https://priv.example/manifest.json", "enabled": True, "admin_only": True},
            ]})
            cat_id = saved["addons"][0]["id"]
            priv_id = saved["addons"][1]["id"]
            self.assertFalse(saved["addons"][0]["admin_only"])
            self.assertTrue(saved["addons"][1]["admin_only"])

            # Admin sees both addons' catalogs; member sees only non-admin_only catalogs
            admin_cats = sources.stremio_catalogs(server._visible_settings(admin)["addons"])
            member_cats = sources.stremio_catalogs(server._visible_settings(member)["addons"])
            self.assertEqual({c["addon_id"] for c in admin_cats}, {cat_id, priv_id})
            self.assertEqual({c["addon_id"] for c in member_cats}, {cat_id})

            # Addon catalog fetch applies genre/skip and maturity filtering
            kid = {"id": "u-kid", "role": "member", "maturity": "kids"}
            items_all = server.addon_catalog_for(member, cat_id, "movie", "featured", genre="Drama", skip=20)
            items_kid = server.addon_catalog_for(kid, cat_id, "movie", "featured", genre="Drama", skip=20)
            self.assertEqual([i["id"] for i in items_all], ["reg:101", "reg:102"])
            self.assertEqual([i["id"] for i in items_kid], ["reg:101"])

            # Non-admin blocked from admin_only catalog and meta
            with self.assertRaises(server.Forbidden):
                server.addon_catalog_for(member, priv_id, "movie", "vault")
            with self.assertRaises(server.Forbidden):
                server.meta_for(member, "movie", "priv:1", addon_id=priv_id)
            self.assertEqual(len(server.addon_catalog_for(admin, priv_id, "movie", "vault")), 1)
            self.assertEqual(server.meta_for(admin, "movie", "priv:1")["name"], "Private Film")

            # Custom series ID resolves metadata via addon & sorts episodes
            sm = server.meta_for(member, "series", "reg:200")
            self.assertEqual(sm["name"], "Local Show")
            self.assertEqual([e["e"] for e in sm["seasons"][0]["episodes"]], [1, 2])

            # Streams: catalog-only addon skipped cleanly; admin_only stream addon serves admin but not member
            admin_res = server.streams("movie", "priv:1", None, None, "", user=admin)["results"]
            member_res = server.streams("movie", "priv:1", None, None, "", user=member)["results"]
            self.assertEqual(len(admin_res), 1)
            self.assertEqual(admin_res[0]["hash"], h)
            self.assertEqual(member_res, [])
        finally:
            sources.get_json = old_src_get
            catalog._get = old_cat_get
            sources.clear_cache()
            catalog.clear_cache()
            state.save_settings({"addons": []})
            for u in reversed(created):
                try:
                    state.delete_user(u["id"])
                except ValueError:
                    pass


if __name__ == "__main__":
    unittest.main()

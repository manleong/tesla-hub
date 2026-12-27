import os
from unittest import mock

os.environ["DISABLE_MXM_WARMUP"] = "1"

import sys
sys.path.insert(0, os.path.dirname(__file__))
from hubtest import app, reset, device as _client, FakeTesla, Env, sign_in, vin  # noqa: E402

reset()         # a temp data folder: these tests never touch /data


def main():
    client = _client()

    bad_lrc = "[00:00.00-1] 作词 : Example Writer\n[00:00.00-1] 作曲 : Example Composer\n"
    good_lrc = "\n".join(f"[00:{i:02d}.00]line {i}" for i in range(5))

    def fake_fetch_netease_id(song_id):
        return bad_lrc if song_id == "bad" else good_lrc

    with mock.patch.object(app, "recover_native_meta", lambda title, artist, duration: []), \
         mock.patch.object(app, "search_lrclib", lambda title, artist, duration, limit=5: []), \
         mock.patch.object(app, "search_petitlyrics", lambda title, artist, duration, limit=5: []), \
         mock.patch.object(app, "search_kugou", lambda title, artist, duration, limit=5: []), \
         mock.patch.object(app, "search_netease", lambda title, artist, duration, limit=5: [
             {
                 "id": "netease:bad",
                 "source": "netease",
                 "title": "Example Track",
                 "artist": "Example Artist",
                 "album": "Demo Album",
                 "duration": 240,
                 "score": 82,
             },
             {
                 "id": "netease:good",
                 "source": "netease",
                 "title": "Example Track",
                 "artist": "Example Artist",
                 "album": "Demo Album",
                 "duration": 240,
                 "score": 80,
             },
         ]), \
         mock.patch.object(app, "fetch_netease_id", fake_fetch_netease_id):
        response = client.get("/api/candidates?title=Example+Track&artist=Example+Artist&duration=240")

    assert response.status_code == 200, response.status_code
    data = response.get_json()
    got = [candidate["id"] for candidate in data["candidates"]]
    assert got == ["netease:good"], got

    petit_lrc = "\n".join(f"[00:{i:02d}.00]petit {i}" for i in range(5))
    petit_id = "petitlyrics:test-token"
    with mock.patch.object(app, "recover_native_meta", lambda title, artist, duration: []), \
         mock.patch.object(app, "search_lrclib", lambda title, artist, duration, limit=5: []), \
         mock.patch.object(app, "search_netease", lambda title, artist, duration, limit=5: []), \
         mock.patch.object(app, "search_kugou", lambda title, artist, duration, limit=5: []), \
         mock.patch.object(app, "search_petitlyrics", lambda title, artist, duration, limit=5: [
             {
                 "id": petit_id,
                 "source": "petitlyrics",
                 "title": "Example Track",
                 "artist": "Example Artist",
                 "album": "Demo Album",
                 "duration": 240,
                 "score": 92,
             }
         ]), \
         mock.patch.object(app, "fetch_petitlyrics_id", lambda token: petit_lrc):
        response = client.get("/api/candidates?title=Example+Track&artist=Example+Artist&duration=240")
        data = response.get_json()
        got = [candidate["id"] for candidate in data["candidates"]]
        assert got == [petit_id], got

        response = client.get("/api/lyrics?title=Example+Track&artist=Example+Artist&duration=240&source=" + petit_id)
        data = response.get_json()
        assert data["found"] is True, data
        assert data["source"] == petit_id, data
        assert len(data["lines"]) == 5, data["lines"]

    unrelated_lrc = "\n".join(f"[00:{i:02d}.00]wrong song {i}" for i in range(5))
    with mock.patch.object(app, "recover_native_meta", lambda title, artist, duration: []), \
         mock.patch.object(app, "search_lrclib", lambda title, artist, duration, limit=5: []), \
         mock.patch.object(app, "search_petitlyrics", lambda title, artist, duration, limit=5: []), \
         mock.patch.object(app, "search_kugou", lambda title, artist, duration, limit=5: []), \
         mock.patch.object(app, "search_netease", lambda title, artist, duration, limit=5: [
             {
                 "id": "netease:unrelated",
                 "source": "netease",
                 "title": "Unrelated Track",
                 "artist": "Unrelated Performer",
                 "album": "Other Album",
                 "duration": 180,
                 "score": 80,
             }
         ]), \
         mock.patch.object(app, "fetch_netease_id", lambda song_id: unrelated_lrc):
        response = client.get("/api/candidates?title=Example+Track&artist=Example+Artist&duration=240")
        data = response.get_json()
        assert data["candidates"] == [], data

    # Known title/artist mismatches must fail closed even when duration is close.
    aliases = ["Example Artist"]
    assert app._match_ok(
        "Example Track", "Example Artist", 240,
        "Example Track", "Unrelated Performer", 240, aliases,
    ) is False
    assert app._match_ok(
        "Example Track", "Example Artist", 240,
        "Unrelated Track", "Example Artist", 240, aliases,
    ) is False
    assert app._match_ok(
        "Example Track", "Example Artist", 240,
        "Example Track", "Example Artist", 240, aliases,
    ) is True

    # PetitLyrics can return multiple songs; automatic fetch must skip an
    # unrelated first row instead of accepting its usable lyric body.
    wrong_song = mock.Mock()
    correct_song = mock.Mock()
    correct_song.findtext.return_value = "encoded"
    root = mock.Mock()
    root.findall.return_value = [wrong_song, correct_song]
    wrong_meta = {
        "lyrics_id": "wrong",
        "title": "Example Track",
        "artist": "Unrelated Performer",
        "album": "Other Album",
        "duration": 240,
    }
    correct_meta = {
        "lyrics_id": "correct",
        "title": "Example Track",
        "artist": "Example Artist",
        "album": "Demo Album",
        "duration": 240,
    }
    with mock.patch.object(app, "_petit_call", return_value=root), \
         mock.patch.object(app, "_petit_song_meta", side_effect=[wrong_meta, correct_meta]), \
         mock.patch.object(app, "_petit_decode_lyrics_data", return_value="<wsy/>"), \
         mock.patch.object(app, "_petit_wordxml_to_lrc", return_value=petit_lrc), \
         mock.patch.object(app, "artist_query_aliases", return_value=aliases):
        assert app.fetch_petitlyrics("Example Track", "Example Artist", 240) == petit_lrc
    assert app._PICK["petitlyrics"]["id"] == "correct"

    # The source picker applies the same identity gate before probing lyrics.
    app._candidate_usable_cache.clear()
    with mock.patch.object(app, "recover_native_meta", lambda title, artist, duration: []), \
         mock.patch.object(app, "search_lrclib", lambda title, artist, duration, limit=5: []), \
         mock.patch.object(app, "search_netease", lambda title, artist, duration, limit=5: []), \
         mock.patch.object(app, "search_kugou", lambda title, artist, duration, limit=5: []), \
         mock.patch.object(app, "search_petitlyrics", lambda title, artist, duration, limit=5: [
             {
                 "id": "petitlyrics:unrelated",
                 "source": "petitlyrics",
                 "title": "Unrelated Track",
                 "artist": "Unrelated Performer",
                 "album": "Other Album",
                 "duration": 180,
                 "score": 90,
             }
         ]), \
         mock.patch.object(app, "fetch_petitlyrics_id", return_value=unrelated_lrc) as fetch:
        response = client.get("/api/candidates?title=Example+Track&artist=Example+Artist&duration=240")
    assert response.get_json()["candidates"] == []
    fetch.assert_not_called()

    app._candidate_usable_cache.clear()
    transient = {"id": "lrclib:transient", "source": "lrclib"}
    with mock.patch.object(app, "fetch_lrclib_id", side_effect=TimeoutError("temporary")) as fetch:
        assert app.candidate_has_usable_lyrics(transient) is False
        assert app.candidate_has_usable_lyrics(transient) is False
    assert fetch.call_count == 2
    assert "lrclib:transient" not in app._candidate_usable_cache

    typed_search_uses_every_source(client)
    cjk_titles_ask_netease_first()
    spacer_limits_calls()

    # LYRICS_ENABLE_MUSIXMATCH=false: no Musixmatch request at all, the other sources still run
    with mock.patch.object(app, "ENABLE_MUSIXMATCH", False), \
         mock.patch.object(app, "_mxm_call", side_effect=AssertionError("Musixmatch called")) as mxm:
        assert app.musixmatch_probe("Example Track", "Example Artist", 240) == ("none", None)
        assert app.fetch_musixmatch("Example Track", "Example Artist", 240) is None
    mxm.assert_not_called()
    assert app.LYRICS_USER_AGENT and "lyp04" not in app.LYRICS_USER_AGENT


def typed_search_uses_every_source(client):
    """Song search page, title only (no artist, no duration): every source is asked at once, rows whose title
    matches are kept from all of them, each named by its source. It used to show LRCLIB only, because the
    identity gate wanted an artist or a duration for NetEase/KuGou/PetitLyrics."""
    import time
    good = "\n".join(f"[00:{i:02d}.00]line {i}" for i in range(5))

    def row(src, sid, title="Example Track", artist="Some Singer"):
        return {"id": f"{src}:{sid}", "source": src, "title": title, "artist": artist, "album": "", "duration": 200, "score": 70}

    def slow(rows):
        def fn(title, artist, duration, limit=5):
            time.sleep(1.0)                       # each source takes 1 s: run one after another this is 5 s
            return rows
        return fn

    app._candidate_usable_cache.clear()
    with mock.patch.object(app, "recover_native_meta", lambda title, artist, duration: []), \
         mock.patch.object(app, "search_lrclib", slow([row("lrclib", 1)])), \
         mock.patch.object(app, "search_netease", slow([row("netease", 2), row("netease", 3, title="Other Song")])), \
         mock.patch.object(app, "search_petitlyrics", slow([row("petitlyrics", 4)])), \
         mock.patch.object(app, "search_kugou", slow([row("kugou", 5)])), \
         mock.patch.object(app, "search_musixmatch", slow([row("musixmatch", 6)])), \
         mock.patch.object(app, "fetch_lrclib_id", lambda i: good), \
         mock.patch.object(app, "fetch_netease_id", lambda i: good), \
         mock.patch.object(app, "fetch_petitlyrics_id", lambda i: good), \
         mock.patch.object(app, "fetch_musixmatch_id", lambda i: good):
        t0 = time.monotonic()
        data = client.get("/api/search/candidates?title=Example+Track").get_json()
        took = time.monotonic() - t0
        got = sorted(c["id"] for c in data["candidates"])
        assert got == ["lrclib:1", "musixmatch:6", "netease:2", "petitlyrics:4"], got   # KuGou: Chinese titles only
        assert took < 3.0, f"sources asked one after another ({took:.1f} s)"
        # the car's own picker keeps the strict rule: no artist and no duration -> only LRCLIB rows
        data = client.get("/api/candidates?title=Example+Track").get_json()
        assert [c["id"] for c in data["candidates"]] == ["lrclib:1"], data
        # a picked Musixmatch version loads by its id
        data = client.get("/api/lyrics?title=Example+Track&artist=Some+Singer&duration=200&source=musixmatch:6").get_json()
        assert data["found"] and data["source"] == "musixmatch:6", data


def cjk_titles_ask_netease_first():
    """Gap 1 (docs/LYRICS-SOURCES.md): a CJK/kana/hangul title or artist asks NetEase before LRCLIB."""
    lrc = {"lrclib": "[00:01.00]lrclib a\n[00:02.00]lrclib b\n[00:03.00]lrclib c\n[00:04.00]lrclib d",
           "netease": "[00:01.00]netease a\n[00:02.00]netease b\n[00:03.00]netease c\n[00:04.00]netease d"}
    fake = {name: (lambda n: (lambda t, a, d=None: lrc.get(n)))(name) for name in app.SOURCES}
    with mock.patch.dict(app.SOURCES, fake), \
         mock.patch.object(app, "musixmatch_probe", lambda t, a, d=None: ("none", None)), \
         mock.patch.object(app, "recover_native_meta", lambda *a, **k: []):
        for title, artist, want in (("孤独患者", "陈奕迅", "netease"), ("夜に駆ける", "YOASOBI", "netease"),
                                    ("Lonely Patient", "陈奕迅", "netease"), ("Stay With Me", "Sam Smith", "lrclib")):
            app._auto_cache.clear()
            used, lines = app.get_lyrics(title, artist, 0, "auto")
            assert used == want, (title, used)


def spacer_limits_calls():
    s = app._Spacer(2, 0.3)
    assert s.take(0) and s.take(0) and not s.take(0), "a third call inside the window is refused"
    assert s.take(1.0), "a slot frees up after the window"
    assert app._netease_spacer.n == 5 and app._netease_spacer.window == 10.0


if __name__ == "__main__":
    app.ENABLE_MUSIXMATCH = False      # no real Musixmatch call from a test; the mocks above stand in
    main()

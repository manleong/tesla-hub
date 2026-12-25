"""Japanese / Korean title and artist matching, romanization. No network."""
import importlib.util
import os
from pathlib import Path
from unittest import mock

os.environ["DISABLE_MXM_WARMUP"] = "1"

APP_PATH = Path(__file__).resolve().parents[1] / "app.py"
spec = importlib.util.spec_from_file_location("tesla_hub_lyrics_app_cjk", APP_PATH)
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)


def test_titles_keep_kana_and_hangul():
    # these used to normalize to "" and so never matched anything
    assert app._norm_title("봄날") == "봄날"
    assert app._norm_title("ラーメン") == app._norm_title("らーめん") != ""
    assert app._norm_title("Ｌｅｍｏｎ（ＴＶ）") == "lemontv"
    assert app.title_matches("좋은 날", "좋은날")
    assert not app.title_matches("좋은 날", "밤편지")
    assert app._title_match("봄날 (Spring Day)", "봄날")
    assert app._title_match("紅蓮華", "紅蓮華 (TV size)")


def test_korean_and_japanese_artists_match_across_scripts():
    assert app._artist_match("IVE (아이브)", "IVE", [])
    assert app._artist_match("아이브", "아이브", [])
    assert app.cross_script_match("Hakujitsu", "白日")
    assert app.cross_script_match("Uchiage Hanabi", "打上花火")
    assert app.cross_script_match("Bam Pyeonji", "밤편지")
    assert not app.cross_script_match("Hakujitsu", "怪物")
    assert not app.cross_script_match("Lemon", "Lemon")          # same script: normal path
    # a Japanese query title must not match an unrelated candidate
    assert not app._match_ok("Hakujitsu", "King Gnu", 215, "怪物", "YOASOBI", 215, ["King Gnu"])
    assert app._match_ok("夜に駆ける", "YOASOBI", 261, "夜に駆ける", "YOASOBI", 262, ["YOASOBI"])
    assert app._match_ok("봄날", "방탄소년단", 274, "봄날", "방탄소년단", 274, ["방탄소년단"])
    assert not app._match_ok("봄날", "방탄소년단", 274, "밤편지", "아이유", 274, ["방탄소년단"])


def test_hangul_romanization():
    assert app.hangul_rr("봄날") == "bomnal"
    assert app.hangul_rr("한국어") == "hangugeo"           # liaison
    assert app.hangul_rr("있어") == "isseo"
    assert app.hangul_rr("좋은 날") == "joheun nal"
    assert app.romanize_korean("사랑해 (love)") == "saranghae (love)"


def test_japanese_romaji():
    assert app.romanize_japanese("夜に駆ける") == "yoru ni kakeru"
    assert app.romanize_japanese("君の名は") == "kimi no na wa"            # は read as wa
    assert app.romanize_japanese("きゃりーぱみゅぱみゅ") == "kyarii pa myu pa myu"
    assert app.romanize_japanese("しゃべって行こう") == "shabetteikou"      # っ doubles, ゃ joins
    assert app.kana_to_romaji("ラーメン") == "raamen"
    assert app.kana_to_romaji("ファイト") == "faito"
    assert app.romanize_japanese("Hello 世界") .startswith("Hello ")


def test_romanize_lines_only_for_kana_or_hangul():
    assert app.romanize_lines([(0, "Hello"), (1, "World")]) is None
    assert app.romanize_lines([(0, "你好世界")]) is None
    assert app.romanize_lines([(0, "봄날"), (1, "")]) == ["bomnal", ""]
    out = app.romanize_lines([(0, "夜に駆ける"), (1, "")])
    assert out[0] == "yoru ni kakeru" and out[1] == ""


def test_native_names_are_recovered_from_japanese_and_korean_storefronts():
    def fake(term, country, limit=8, timeout=6):
        if country == "JP":
            return [{"trackName": "Lemon", "artistName": "米津玄師", "trackTimeMillis": 255000},
                    {"trackName": "Unrelated", "artistName": "誰か", "trackTimeMillis": 255000}]
        if country == "KR":
            return [{"trackName": "봄날 (Spring Day)", "artistName": "방탄소년단", "trackTimeMillis": 274000},
                    {"trackName": "다른 노래", "artistName": "다른 가수", "trackTimeMillis": 274000}]
        return []
    with mock.patch.object(app, "_itunes_search", side_effect=fake):
        jp = app.recover_native_meta("Lemon", "Kenshi Yonezu", 255)
        ko = app.recover_native_meta("Spring Day", "BTS", 274)
    assert ("Lemon", "米津玄師") in jp and ("Unrelated", "誰か") not in jp
    # the Korean title is found through the "(Spring Day)" in it; the unrelated same-length track is not taken
    assert ("봄날 (Spring Day)", "방탄소년단") in ko and ("다른 노래", "다른 가수") not in ko


if __name__ == "__main__":
    test_titles_keep_kana_and_hangul()
    test_korean_and_japanese_artists_match_across_scripts()
    test_hangul_romanization()
    test_japanese_romaji()
    test_romanize_lines_only_for_kana_or_hangul()
    test_native_names_are_recovered_from_japanese_and_korean_storefronts()
    print("cjk matching tests passed")

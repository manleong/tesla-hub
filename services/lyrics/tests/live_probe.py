"""Live hit-rate probe (needs network; NOT part of CI).

    python services/lyrics/tests/live_probe.py [path/to/app.py] [out.json]

For about 10 popular songs per language (en, zh, ja, ko) it asks get_lyrics() the way the car
would: once with the native title/artist, once with the romanized names Apple Music or
YouTube Music show. Durations come from the iTunes catalogue (what the car reports).
hit = lyrics lines returned. synced = at least 10 distinct timestamps, the last one no
later than duration+15 s, and (ja/ko/zh) lyric text in the expected script (a wrong-song
guard)."""
import importlib.util
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

os.environ["DISABLE_MXM_WARMUP"] = "1"
APP = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "app.py"
OUT = sys.argv[2] if len(sys.argv) > 2 else None
spec = importlib.util.spec_from_file_location("probe_app", APP)
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)

# (native title, native artist, romanized/English title, romanized/English artist, itunes store)
SONGS = {
    "en": [
        ("Blinding Lights", "The Weeknd"), ("Shape of You", "Ed Sheeran"), ("Someone Like You", "Adele"),
        ("bad guy", "Billie Eilish"), ("Perfect", "Ed Sheeran"), ("Counting Stars", "OneRepublic"),
        ("Uptown Funk", "Mark Ronson"), ("Believer", "Imagine Dragons"), ("Happier", "Marshmello"),
        ("Levitating", "Dua Lipa")],
    "zh": [
        ("晴天", "周杰伦", "Qing Tian", "Jay Chou"), ("告白气球", "周杰伦", "Gao Bai Qi Qiu", "Jay Chou"),
        ("小幸运", "田馥甄", "Xiao Xing Yun", "Hebe Tien"), ("后来", "刘若英", "Hou Lai", "Rene Liu"),
        ("光年之外", "G.E.M. 邓紫棋", "Light Years Away", "G.E.M."), ("演员", "薛之谦", "Actor", "Joker Xue"),
        ("稻香", "周杰伦", "Dao Xiang", "Jay Chou"), ("十年", "陈奕迅", "Shi Nian", "Eason Chan"),
        ("红豆", "王菲", "Hong Dou", "Faye Wong"), ("突然好想你", "五月天", "Tu Ran Hao Xiang Ni", "Mayday")],
    "ja": [
        ("夜に駆ける", "YOASOBI", "Yoru ni Kakeru", "YOASOBI"), ("Lemon", "米津玄師", "Lemon", "Kenshi Yonezu"),
        ("打上花火", "DAOKO × 米津玄師", "Uchiage Hanabi", "DAOKO & Kenshi Yonezu"),
        ("白日", "King Gnu", "Hakujitsu", "King Gnu"), ("Pretender", "Official髭男dism", "Pretender", "Official HIGE DANdism"),
        ("紅蓮華", "LiSA", "Gurenge", "LiSA"), ("残酷な天使のテーゼ", "高橋洋子", "Zankoku na Tenshi no Te-ze", "Yoko Takahashi"),
        ("千本桜", "黒うさP", "Senbonzakura", "Kurousa-P"), ("点描の唄", "Mrs. GREEN APPLE", "Tenbyo no Uta", "Mrs. GREEN APPLE"),
        ("怪物", "YOASOBI", "Kaibutsu", "YOASOBI")],
    "ko": [
        ("봄날", "방탄소년단", "Spring Day", "BTS"), ("좋은 날", "아이유", "Good Day", "IU"),
        ("밤편지", "아이유", "Through the Night", "IU"), ("LOVE DIVE", "IVE (아이브)", "LOVE DIVE", "IVE"),
        ("Hype Boy", "NewJeans", "Hype Boy", "NewJeans"), ("강남스타일", "싸이", "Gangnam Style", "PSY"),
        ("거짓말", "빅뱅", "Lies", "BIGBANG"), ("눈,코,입", "태양", "Eyes, Nose, Lips", "TAEYANG"),
        ("Ditto", "NewJeans", "Ditto", "NewJeans"), ("소주 한 잔", "임창정", "One Shot of Soju", "Im Chang Jung")],
}
STORE = {"en": "US", "zh": "CN", "ja": "JP", "ko": "KR"}
SCRIPT = {"zh": re.compile(r"[\u4e00-\u9fff]"), "ja": re.compile(r"[\u3040-\u30ff]"),
          "ko": re.compile(r"[\uac00-\ud7af]"), "en": re.compile(r"[A-Za-z]")}


def duration_of(lang, terms):
    """Duration in seconds from the iTunes catalogue: first store/term that answers."""
    for country in dict.fromkeys([STORE[lang], "US", "JP", "KR", "HK"]):
        for term in terms:
            p = urllib.parse.urlencode({"term": term, "entity": "song", "country": country, "limit": 3})
            try:
                req = urllib.request.Request("https://itunes.apple.com/search?" + p, headers={"User-Agent": "probe"})
                with urllib.request.urlopen(req, timeout=10) as r:
                    for it in json.load(r).get("results") or []:
                        if it.get("trackTimeMillis"):
                            return it["trackTimeMillis"] / 1000.0
            except Exception:
                pass
    return None


def synced(lines, dur, lang):
    if not lines:
        return False
    ts = sorted({round(l[0], 1) for l in lines})
    text = " ".join(l[1] for l in lines)
    ok = len(ts) >= 10 and (not dur or ts[-1] <= dur + 15)
    return ok and bool(SCRIPT[lang].search(text))


def one(job):
    lang, variant, title, artist, dur = job
    try:
        used, lines = app.get_lyrics(title, artist, dur, "auto")
    except Exception as e:
        used, lines = None, []
        print("ERR", lang, title, type(e).__name__, file=sys.stderr)
    lines = lines or []
    return {"lang": lang, "variant": variant, "title": title, "artist": artist, "dur": dur,
            "used": used, "hit": bool(lines), "synced": synced(lines, dur, lang)}


def main():
    jobs = []
    for lang, rows in SONGS.items():
        for row in rows:
            nt, na = row[0], row[1]
            rt, ra = (row[2], row[3]) if len(row) == 4 else (nt, na)
            dur = duration_of(lang, [f"{nt} {na}", f"{rt} {ra}"])
            jobs.append((lang, "native", nt, na, dur))
            if (rt, ra) != (nt, na):
                jobs.append((lang, "romanized", rt, ra, dur))
    with ThreadPoolExecutor(max_workers=2) as ex:
        res = list(ex.map(one, jobs))
    summary = {}
    for r in res:
        s = summary.setdefault((r["lang"], r["variant"]), [0, 0, 0])
        s[0] += 1
        s[1] += r["hit"]
        s[2] += r["synced"]
    for (lang, var), (n, h, sy) in summary.items():
        print(f"{lang} {var:9} songs={n:2} hit={h:2} synced={sy:2}")
    for r in res:
        if not r["synced"]:
            print("MISS", r["lang"], r["variant"], r["title"], "|", r["artist"], "|", r["dur"], r["used"], "hit" if r["hit"] else "")
    if OUT:
        Path(OUT).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()

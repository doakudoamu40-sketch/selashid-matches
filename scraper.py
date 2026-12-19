#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Yalla Shoot Scraper (yalla-shoot-as.de) — PURE PYTHON, stdlib only.

Mengambil JADWAL pertandingan hari ini dari halaman utama:
  - blok <div class="AY_Match live|not-started|finished">
  - .TM_Name (tim), .MT_Time (jam Cairo), .MT_Result (skor),
    .MT_Stat (status Arab), .MT_Info (… league)

Stream URL sengaja TIDAK diambil (players kosong) — sumber ini jadwal saja.

Output: matches.json skema MatchesLoader, start_time dalam WIB.
Translate nama tim (Arab -> English via Google GTX, ada cache file).
Jalankan:  python3 scraper.py [output.json]
"""
import json
import os
import re
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
import urllib.error
from datetime import datetime, timedelta, timezone
from html import unescape

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_FILE = os.path.join(HERE, "translate_cache.json")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
BASE_URL = "https://yalla-shoot-as.de"
WIB = timezone(timedelta(hours=7))

HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ar,en-US;q=0.9,en;q=0.8",
}

# Nama liga Arab (dari .MT_Info) -> nama standar. Dicocokkan per-fragmen.
LEAGUE_MAP = [
    ("دوري ابطال اوروبا", "UEFA Champions League"),
    ("دوري ابطال افريقيا", "CAF Champions League"),
    ("الدوري الاوروبي", "UEFA Europa League"),
    ("كاس الكونفيدرالية", "CAF Confederation Cup"),
    ("كاس فرنسا", "Coupe de France"),
    ("كاس ملك اسبانيا", "Copa del Rey"),
    ("كاس ايطاليا", "Coppa Italia"),
    ("الدوري الانجليزي", "Premier League"),
    ("الدوري الاسباني", "La Liga"),
    ("الدوري الايطالي", "Serie A"),
    ("الدوري الالماني", "Bundesliga"),
    ("الدوري الفرنسي", "Ligue 1"),
    ("الدوري السعودي", "Saudi Pro League"),
    ("الدوري المصري", "Egyptian Premier League"),
    ("تشامبيونشيب", "EFL Championship"),
]

TEAM_FIX = {
    "Pietro Atlético": "Petro de Luanda",
    "كولن": "1. FC Köln",
    "الإفريقي": "Club Africain",
    "ليفربول": "Liverpool",
    "شاتوبريانت": "Châteaubriant",
}


def fetch(url, timeout=25):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


# ---------- translate (cache permanen, ikut ter-commit di repo) ----------

def load_cache():
    try:
        with open(CACHE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_cache(cache):
    try:
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False)
    except Exception:
        pass


def gtx(text, to="en"):
    u = ("https://translate.googleapis.com/translate_a/single"
         "?client=gtx&sl=auto&tl=%s&dt=t&q=%s" % (to, urllib.parse.quote(text)))
    req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=8) as r:
        data = json.loads(r.read().decode("utf-8"))
    return "".join(p[0] for p in (data[0] or []) if p and p[0])


def mymemory(text):
    u = ("https://api.mymemory.translated.net/get?q=%s&langpair=ar|en"
         % urllib.parse.quote(text))
    req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=8) as r:
        data = json.loads(r.read().decode("utf-8"))
    tr = (data.get("responseData") or {}).get("translatedText") or ""
    return tr.strip()


_cache = load_cache()


def translate(text):
    if not text:
        return text
    if text in TEAM_FIX:
        return TEAM_FIX[text]
    if re.match(r"^[\x00-\x7F]*$", text):
        return text
    key = "en|" + text
    if key in _cache:
        return _cache[key]
    for fn in (mymemory, gtx):
        try:
            tr = fn(text)
            if tr:
                tr = TEAM_FIX.get(tr, tr)
                _cache[key] = tr
                save_cache(_cache)
                time.sleep(0.2)
                return tr
        except Exception:
            continue
    return text


def league_name(raw):
    raw = (raw or "").strip()
    if not raw:
        return ""
    norm = re.sub(r"[أإآ]", "ا", raw)
    for frag, name in LEAGUE_MAP:
        if re.sub(r"[أإآ]", "ا", frag) in norm:
            return name
    return translate(raw)


# ---------- waktu ----------

def cairo_tz_for_date(d):
    """Africa/Cairo: UTC+3 dari Jumat terakhir April s/d Kamis terakhir Oktober, selain itu UTC+2."""
    def last_weekday(year, month, weekday):  # weekday: Mon=0..Sun=6
        if month == 12:
            cur = datetime(year, 12, 31)
        else:
            cur = datetime(year, month + 1, 1) - timedelta(days=1)
        while cur.weekday() != weekday:
            cur -= timedelta(days=1)
        return cur.date()
    dst_start = last_weekday(d.year, 4, 4)   # Jumat terakhir April
    dst_end = last_weekday(d.year, 10, 3)    # Kamis terakhir Oktober
    return timezone(timedelta(hours=3 if dst_start <= d < dst_end else 2))


def kickoff(cairo_date_str, cairo_time_str):
    """(tanggal Cairo 'YYYY-MM-DD', jam Cairo '04:30 PM') -> datetime aware Cairo."""
    m = re.search(r"(\d{1,2}):(\d{2})\s*(AM|PM)?", cairo_time_str or "", re.IGNORECASE)
    if not m:
        return None
    try:
        d = datetime.strptime(cairo_date_str, "%Y-%m-%d").date()
    except Exception:
        d = datetime.now(cairo_tz_for_date(datetime.now().date())).date()
    h = int(m.group(1)); minute = int(m.group(2)); ampm = (m.group(3) or "").upper()
    if ampm == "PM" and h != 12:
        h += 12
    if ampm == "AM" and h == 12:
        h = 0
    return datetime(d.year, d.month, d.day, h, minute, tzinfo=cairo_tz_for_date(d))


# ---------- parse ----------

def _name(block, tmclass):
    m = re.search(r"MT_Team\s+%s.*?<div class=\"TM_Name\">([^<]+)</div>" % tmclass,
                  block, re.DOTALL)
    return unescape(m.group(1)).strip() if m else ""


def _logo(block, tmclass):
    m = re.search(r"MT_Team\s+%s.*?<img[^>]*data-src=\"([^\"]+)\"" % tmclass,
                  block, re.DOTALL)
    return m.group(1) if m else ""


def parse(html):
    matches = []
    blocks = re.findall(
        r'<div class="AY_Match ([^"]*)">(.*?)</a>\s*</div>', html, re.DOTALL)
    for cls, block in blocks:
        if "finished" in cls:
            continue  # loader membuang finished; jangan masukkan
        status = "live" if "live" in cls else "upcoming"

        home_ar = _name(block, "TM1")
        away_ar = _name(block, "TM2")
        if not home_ar or not away_ar:
            continue

        tmatch = re.search(r"MT_Time'>([^<]+)<", block)
        cairo_time = tmatch.group(1).strip() if tmatch else ""
        dmatch = re.search(r"يوم\s+(\d{4}-\d{2}-\d{2})", block)
        cairo_date = dmatch.group(1) if dmatch else datetime.now(
            cairo_tz_for_date(datetime.now().date())).strftime("%Y-%m-%d")
        ko = kickoff(cairo_date, cairo_time)

        smatch = re.search(
            r'RS-goals">(\d+)</span><span>-</span><span class="RS-goals">(\d+)</span>', block)

        infos = re.findall(r"<li><span>([^<]*)</span></li>", block)
        league_ar = infos[-1].strip() if infos else ""

        home = translate(home_ar)
        away = translate(away_ar)
        league = league_name(league_ar)

        title = "%s vs %s" % (home, away)
        if league:
            title = "%s — %s" % (title, league)

        entry = {
            "title": title,
            "url": "",
            "sport_name": league or "Live",
            "status": status,
            "start_timestamp": int(ko.timestamp()) if ko else 0,
            "start_time": ko.astimezone(WIB).strftime("%d/%m/%Y %H:%M") if ko else "",
            "logo": _logo(block, "TM1"),
            "players": [],  # jadwal saja — stream tidak diambil dari situs ini
        }
        if status == "live" and smatch:
            entry["score"] = {"teamA": smatch.group(1), "teamB": smatch.group(2)}
        matches.append(entry)

    matches.sort(key=lambda x: x.get("start_timestamp") or 0)
    return matches


def _ts_of(entry):
    """Timestamp UTC satu entri; fallback ke startTime (WIB -7 jam).

    Sumber berbeda pakai field berbeda (Yalla: start_timestamp, pipeline:
    startTime), jadi merge tidak membuang entri cuma karena field-nya beda.
    """
    ts = entry.get("start_timestamp")
    if ts:
        try:
            ts = int(ts)
            if ts:
                return ts
        except (ValueError, TypeError):
            pass
    raw = (entry.get("eventInfo") or {}).get("startTime") or entry.get("startTime") or ""
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            dt = datetime.strptime(raw, fmt)
            # WIB -> UTC
            utc = dt - timedelta(hours=7)
            return int((utc - datetime(1970, 1, 1)).total_seconds())
        except ValueError:
            continue
    return 0


def _norm_key(title):
    t = (title or "").split("—")[0].lower()
    t = unicodedata.normalize("NFKD", t)
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _playable_players(entry):
    pls = [p for p in (entry.get("players") or []) if p.get("stream_urls")]
    return pls


def merge_preserve(matches, existing):
    """Tempel players dari file lama ke jadwal baru; pertahankan entri playable lama.

    Mencegah update jadwal menimpa/hilangkan stream yang sudah ada di repo.
    Entri lama yang dipertahankan hanya yang kickoff-nya < 4 jam lewat
    (sejalan dengan prune di MatchesLoader).
    """
    if not existing:
        return matches
    now_ts = int(datetime.now(timezone.utc).timestamp())
    players_map = {}
    for e in existing:
        pls = _playable_players(e)
        if pls:
            players_map[_norm_key(e.get("title", ""))] = pls

    yalla_keys = set()
    for m in matches:
        k = _norm_key(m.get("title", ""))
        yalla_keys.add(k)
        if not m.get("players") and k in players_map:
            m["players"] = players_map[k]

    kept, kept_sched = 0, 0
    for e in existing:
        k = _norm_key(e.get("title", ""))
        if k in yalla_keys:
            continue
        # Entri pipeline (punya field 'source') adalah sumber stream utama.
        # Selalu diselamatkan agar penonton tidak kehilangan link nonton,
        # kecuali sudah sangat lama (>48 jam).
        if e.get("source"):
            ts = _ts_of(e)
            if ts and ts < now_ts - 48 * 3600:
                continue
            matches.append(e)
            kept += 1
            continue
        # Entri Yalla lama: simpan kalau masih dalam jendela 24 jam.
        ts = _ts_of(e)
        if ts and now_ts - 24 * 3600 <= ts <= now_ts + 30 * 60:
            matches.append(e)
            kept_sched += 1
    if kept:
        print("Merge: %d entri pipeline lama dipertahankan" % kept)
    if kept_sched:
        print("Merge: %d entri jadwal lama dipertahankan" % kept_sched)
    matches.sort(key=lambda x: x.get("start_timestamp") or 0)
    return matches


def load_existing(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data.get("matches") or []
    except Exception:
        return []


def main():
    out_path = sys.argv[1] if len(sys.argv) > 1 else "matches.json"
    print("Mengambil %s ..." % BASE_URL)
    try:
        html = fetch(BASE_URL)
    except Exception as e:
        print("GAGAL mengambil halaman: %s" % e)
        sys.exit(1)

    matches = parse(html)
    print("Ditemukan %d pertandingan (live+upcoming)" % len(matches))
    if not matches:
        print("GAGAL: tidak ada match terparse — output TIDAK ditimpa (anti file kosong).")
        sys.exit(1)

    # Merge: jangan sampai jadwal baru menghapus stream yang sudah ada di file.
    matches = merge_preserve(matches, load_existing(out_path))

    result = {"title": "Yalla Shoot Live Matches", "matches": matches}
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    if _cache:
        save_cache(_cache)

    live = sum(1 for m in matches if m["status"] == "live")
    print("Disimpan ke %s (%d live, %d upcoming)" % (out_path, live, len(matches) - live))
    for m in matches[:10]:
        st = m.get("start_time") or (m.get("startTime") or "")
        print("  [%s] %s | %s" % (m["status"], m["title"], st))


if __name__ == "__main__":
    main()

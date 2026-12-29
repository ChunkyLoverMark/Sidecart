"""Sidecart 1.4 extras: achievements dashboard, systems grid, Sidecart's own
badges, playtime per system and regional cover comparison.

Every function returns a flat dict the tablet's simple JSON reader can use
(no nesting): numbered keys such as s0_name, s1_name, with a count.
"""
import datetime
import os
import random
import re
import threading
import time

import sidecart_shelves as sh

_lock = threading.Lock()
_cache = {}


def _cached(key, ttl, fn):
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    val = fn()
    with _lock:
        _cache[key] = (now, val)
    return val


def _ascii(s, n=60):
    s = "".join(c if 32 <= ord(c) < 127 and c not in '"\\' else " " for c in str(s or ""))
    return " ".join(s.split())[:n]


def _days_ago(when):
    try:
        d = datetime.datetime.strptime(str(when)[:10], "%Y-%m-%d").date()
    except ValueError:
        return ""
    n = (datetime.date.today() - d).days
    return "today" if n <= 0 else "yesterday" if n == 1 else "%d days ago" % n


# ---------------------------------------------------------------------------
# Achievements dashboard: recent unlocks, a few still to earn (easiest first,
# with a random one mixed in) and whatever the live log shows.
# ---------------------------------------------------------------------------

def radash(gid):
    out = {"status": "ok"}
    try:
        import sidecart_ra as ra
        from ra_status import _load_credentials
        user, key = _load_credentials()
        if not gid or not user:
            out["status"] = "no_game" if user else "no_credentials"
        else:
            earned, locked = ra._get_earned(int(gid), user, key)
            for i, (when, title, badge) in enumerate(earned[:4]):
                out["e%d_title" % i] = _ascii(title, 48)
                out["e%d_badge" % i] = badge
                out["e%d_ago" % i] = _days_ago(when)
            out["e_n"] = min(4, len(earned))
            pick = sorted(locked, key=lambda a: a[2])[:3]
            rest = [a for a in locked if a not in pick]
            if rest:
                pick.append(random.choice(rest))
            for i, (title, desc, pts, badge) in enumerate(pick):
                out["l%d_title" % i] = _ascii(title, 48)
                out["l%d_desc" % i] = _ascii(desc, 110)
                out["l%d_pts" % i] = pts
                out["l%d_badge" % i] = badge
            out["l_n"] = len(pick)
            out["locked_total"] = len(locked)
    except Exception as e:
        out["status"] = "error"
        out["error"] = _ascii(e, 60)
    try:
        import sidecart_live
        for k, v in sidecart_live.live().items():
            if k != "status":
                out["live_" + k] = v
    except Exception:
        pass
    return out


# ---------------------------------------------------------------------------
# Systems grid: the systems Sidecart can start games on, with game counts.
# ---------------------------------------------------------------------------

def _systems():
    res = sh._rpc("systems") or {}
    rows = []
    for s in res.get("systems") or []:
        sid, n = s.get("id", ""), int(s.get("mediaCount") or 0)
        if n <= 0 or sid not in sh.SYSTEMS:
            continue
        rows.append((sh.SYSTEMS[sid][1], sid, n, _ascii(s.get("manufacturer"), 20),
                     (s.get("releaseDate") or "")[:4]))
    rows.sort(key=lambda r: (r[4] or "9999", r[0]))      # oldest first, like a shelf of consoles
    return rows


def systems(page=0, per=12):
    try:
        rows = _cached("systems", 600, _systems)
    except Exception as e:
        return {"status": "zaparoo_unavailable", "error": _ascii(e, 60)}
    page = max(0, int(page or 0))
    pages = max(1, (len(rows) + per - 1) // per)
    page = min(page, pages - 1)
    out = {"status": "ok", "total": len(rows), "page": page, "pages": pages}
    chunk = rows[page * per:(page + 1) * per]
    for i, (name, sid, n, maker, year) in enumerate(chunk):
        out["s%d_name" % i] = _ascii(name, 26)
        out["s%d_id" % i] = sid
        out["s%d_count" % i] = n
        out["s%d_maker" % i] = maker
        out["s%d_year" % i] = year
    out["n"] = len(chunk)
    return out


def system_shelf(sid):
    """Fills the "search" shelf with one system's games, A to Z."""
    if sid not in sh.SYSTEMS:
        return {"status": "unknown_system"}
    items, cursor = [], None
    try:
        for _ in range(6):                               # up to 1200 games
            p = {"query": "", "systems": [sid], "maxResults": 200}
            if cursor:
                p["cursor"] = cursor
            res = sh._rpc("media.search", p)
            for r in res.get("results") or []:
                items.append(sh._entry(r["path"], r.get("name"), sid, r))
            pg = res.get("pagination") or {}
            cursor = pg.get("nextCursor")
            if not pg.get("hasNextPage") or not cursor:
                break
    except Exception as e:
        return {"status": "zaparoo_unavailable", "error": _ascii(e, 60)}
    seen, uniq = set(), []
    for e in items:
        k = e["name"].lower()
        if k not in seen:
            seen.add(k)
            uniq.append(e)
    uniq.sort(key=lambda e: e["name"].lower())
    with sh._lock:
        sh._cache["search"] = (time.time(), uniq)
    sh.SHELF_TITLES["search"] = sh.SYSTEMS[sid][1].upper()[:28]
    return {"status": "ok", "count": len(uniq)}


# ---------------------------------------------------------------------------
# Playtime per system and Sidecart's own badges, from Zaparoo's play history.
# ---------------------------------------------------------------------------

_BADGES = [
    ("FIRST STEPS",   "Play your first game",            lambda s: s["sessions"] >= 1),
    ("REGULAR",       "50 play sessions",                lambda s: s["sessions"] >= 50),
    ("COLLECTOR",     "Play 25 different games",         lambda s: s["games"] >= 25),
    ("EXPLORER",      "Play games on 5 systems",         lambda s: s["systems"] >= 5),
    ("SYSTEM HOPPER", "Play games on 10 systems",        lambda s: s["systems"] >= 10),
    ("TEN HOURS",     "10 hours on the MiSTer",          lambda s: s["hours"] >= 10),
    ("CENTURY",       "100 hours on the MiSTer",         lambda s: s["hours"] >= 100),
    ("DEVOTED",       "10 hours on one game",            lambda s: s["top_game_h"] >= 10),
    ("TIME TRAVELLER", "Games from 3 decades",           lambda s: s["decades"] >= 3),
    ("ON A ROLL",     "Play 7 days in a row",            lambda s: s["best_streak"] >= 7),
    ("MASTER",        "Master a RetroAchievements set",  lambda s: s["mastered"] >= 1),
    ("NIGHT OWL",     "Play after midnight",             lambda s: s["late"] >= 1),
]


def _stats():
    rows = sh._history()
    per_sys, years, late = {}, set(), 0
    total = sessions = top = 0
    for entry, plays, secs, last in rows:
        sid = entry.get("system", "")
        per_sys[sid] = per_sys.get(sid, 0) + secs
        total += secs
        sessions += plays
        top = max(top, secs)
        y = (entry.get("year") or "")[:4]
        if y.isdigit():
            years.add(int(y) // 10)
        if last and last.hour < 5:
            late += 1
    best = 0
    try:
        import sidecart_extras as sx
        best = int(sx.streaks().get("best") or 0)
    except Exception:
        pass
    mastered = 0
    try:
        import sidecart_ra as ra
        from ra_status import _load_credentials
        u, k = _load_credentials()
        if u:
            mastered = sum(1 for g in ra._get_library(u, k) or []
                           if g.get("total") and g.get("earned", 0) >= g.get("total"))
    except Exception:
        pass
    s = {"sessions": sessions, "games": len(rows), "systems": len([v for v in per_sys.values() if v > 0] or per_sys),
         "hours": total / 3600.0, "top_game_h": top / 3600.0, "decades": len(years),
         "best_streak": best, "mastered": mastered, "late": late}
    return s, sorted(per_sys.items(), key=lambda kv: -kv[1])


def stats():
    try:
        s, per_sys = _cached("stats", 300, _stats)
    except Exception as e:
        return {"status": "zaparoo_unavailable", "error": _ascii(e, 60)}
    out = {"status": "ok", "hours": "%.1f" % s["hours"], "sessions": s["sessions"],
           "games": s["games"], "systems": s["systems"]}
    top = [kv for kv in per_sys if kv[1] >= 60][:6]
    for i, (sid, secs) in enumerate(top):
        out["s%d_name" % i] = _ascii(sh.SYSTEMS.get(sid, (sid, sid))[1], 22)
        out["s%d_mins" % i] = secs // 60
    out["sys_n"] = len(top)
    got = 0
    for i, (title, desc, test) in enumerate(_BADGES):
        ok = 1 if test(s) else 0
        got += ok
        out["b%d_title" % i] = title
        out["b%d_desc" % i] = desc
        out["b%d_got" % i] = ok
    out["b_n"] = len(_BADGES)
    out["b_got"] = got
    return out


# ---------------------------------------------------------------------------
# Regional cover comparison: libretro's PAL, NTSC and Japanese box art.
# ---------------------------------------------------------------------------

REGIONS = ("pal", "ntsc", "japan")


def region_paths(system, game):
    import sidecart_art as art
    if system in sh.SYSTEMS:                       # Zaparoo id -> Save Point's system name
        system = sh.SYSTEMS[system][0]
    out = {}
    for r in REGIONS:
        try:
            p = art.find_regional(system, game, "box", region=r)
        except Exception:
            p = None
        out[r] = p if p and os.path.exists(p) else None
    return out


def regions(system, game):
    paths = region_paths(system, game)
    out = {"status": "ok"}
    for r in REGIONS:
        out[r] = 1 if paths[r] else 0
    try:
        import sidecart_art as art
        out["own"] = art.get_game_region(game)
        out["wanted"] = art.wanted_region(game) or ""
    except Exception:
        pass
    return out


# ---------------------------------------------------------------------------
# Every achievement of the running game, easiest first (the share of players
# who have it), as tab-separated lines the tablet can parse cheaply:
#   ok <TAB> total <TAB> earned
#   e|l <TAB> points <TAB> percent <TAB> badge <TAB> title <TAB> description
# ---------------------------------------------------------------------------

def _clean(s, n):
    s = "".join(c if 32 <= ord(c) < 127 else " " for c in str(s or ""))
    return " ".join(s.split())[:n]


def ralist(gid):
    try:
        gid = int(gid or 0)
    except ValueError:
        gid = 0
    if not gid:
        return "no_game\t0\t0\n"

    def fetch():
        import sidecart_ra as ra
        from ra_status import _load_credentials
        user, key = _load_credentials()
        if not user:
            return None
        return ra._api_get("API_GetGameInfoAndUserProgress.php", {"z": user, "y": key, "u": user, "g": gid})

    raw = _cached("ralist%d" % gid, 120, fetch)
    if not isinstance(raw, dict):
        return "unavailable\t0\t0\n"
    players = max(1, int(raw.get("NumDistinctPlayers") or raw.get("NumDistinctPlayersCasual") or 1))
    rows = []
    for a in (raw.get("Achievements") or {}).values():
        earned = bool(a.get("DateEarnedHardcore") or a.get("DateEarned"))
        pct = min(100, int(a.get("NumAwarded") or 0) * 100 // players)
        badge = "/Badge/%s%s.png" % (_clean(a.get("BadgeName"), 16), "" if earned else "_lock")
        rows.append((-pct, int(a.get("Points") or 0), earned, badge,
                     _clean(a.get("Title"), 60).replace("\t", " "),
                     _clean(a.get("Description"), 140).replace("\t", " ")))
    rows.sort(key=lambda r: (r[0], r[1]))          # most unlocked first, then fewest points
    out = ["ok\t%d\t%d" % (len(rows), sum(1 for r in rows if r[2]))]
    for npct, pts, earned, badge, title, desc in rows:
        out.append("%s\t%d\t%d\t%s\t%s\t%s" % ("e" if earned else "l", pts, -npct, badge, title, desc))
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# "What's in the cart?": a Game Boy cart played straight from the cartridge
# has no file, so the tablet asks which game it is. Search is Game Boy and
# Game Boy Color only; pictures come from the Save Point NAS / libretro.
# ---------------------------------------------------------------------------

CART_SYSTEMS = ("Gameboy", "GameboyColor")


def cart_search(q, limit=12):
    r = sh.search(q, CART_SYSTEMS)
    out = {"status": r.get("status", "error"), "n": 0}
    if r.get("status") != "ok":
        return out
    seen, n = set(), 0
    for e in sh._shelf("search"):
        name = e.get("name", "")
        if name.lower() in seen:
            continue
        seen.add(name.lower())
        out["r%d_name" % n] = _ascii(name, 60)
        out["r%d_sys" % n] = e.get("system", "")
        n += 1
        if n >= limit:
            break
    out["n"] = n
    return out


def cart_art(sysid, game, kind="box"):
    if sysid not in CART_SYSTEMS:
        return None
    import sidecart_art as art
    system = sh.SYSTEMS[sysid][0]
    try:
        p = art.find_regional(system, game, kind) or art.find_art(system, game, kind)
    except Exception:
        p = None
    return p if p and os.path.exists(p) else None


def cart_info(sysid, game):
    """Year, genre, players, developer and publisher for a picked cart game,
    from Zaparoo's tags (no ScreenScraper needed). Flat JSON."""
    out = {"status": "not_found"}
    if sysid not in CART_SYSTEMS or not game:
        return out
    try:
        res = sh._rpc("media.search", {"query": game, "systems": [sysid], "maxResults": 10})
    except Exception as e:
        return {"status": "zaparoo_unavailable", "error": _ascii(e, 60)}
    hits = res.get("results") or []
    hit = next((r for r in hits if (r.get("name") or "").lower() == game.lower()), hits[0] if hits else None)
    if not hit:
        return out
    e = sh._entry(hit["path"], hit.get("name"), sysid, hit)
    out = {"status": "ok"}
    for k in ("year", "genre", "players", "developer", "publisher"):
        out[k] = _ascii(e.get(k, ""), 40)
    return out


# ---------------------------------------------------------------------------
# Save-state pictures: saving from the tablet also takes a MiSTer screenshot,
# kept per game and slot, so the tablet can show what each slot holds.
# ---------------------------------------------------------------------------

_STATES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sidecart_states.json")
_SHOTS = "/media/fat/screenshots"


def _load_states():
    try:
        import json
        with open(_STATES, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_states(d):
    import json
    with open(_STATES + ".part", "w", encoding="utf-8") as f:
        json.dump(d, f)
    os.replace(_STATES + ".part", _STATES)


def capture_state(game_key, slot):
    """Called just after a save-state key press: screenshot, remember it."""
    if not game_key:
        return
    tag = "sidecart_slot%d" % int(slot)
    t0 = time.time()
    time.sleep(0.8)                                   # the core shows the frame it saved
    try:
        with open("/dev/MiSTer_cmd", "w") as f:
            f.write("screenshot %s\n" % tag)
    except OSError:
        return
    shot = None
    for _ in range(20):
        time.sleep(0.5)
        try:
            for core in os.listdir(_SHOTS):
                d = os.path.join(_SHOTS, core)
                for n in os.listdir(d):
                    p = os.path.join(d, n)
                    if n.endswith("-%s.png" % tag) and os.path.getmtime(p) >= t0 - 1:
                        shot = p
        except OSError:
            pass
        if shot:
            break
    with _lock:
        d = _load_states()
        g = d.setdefault(game_key, {})
        old = (g.get(str(slot)) or {}).get("shot")
        if old and old != shot and os.path.basename(old).endswith("-%s.png" % tag):
            try:
                os.remove(old)                        # only Sidecart's own slot picture
            except OSError:
                pass
        g[str(slot)] = {"t": int(time.time()), "shot": shot or ""}
        _save_states(d)


def states(game_key):
    d = _load_states().get(game_key or "", {})
    out = {"status": "ok"}
    now = time.time()
    for s in range(1, 5):
        e = d.get(str(s)) or {}
        out["s%d" % s] = 1 if e else 0
        out["s%d_mins" % s] = int((now - e.get("t", now)) // 60) if e else -1
        out["s%d_pic" % s] = 1 if e.get("shot") and os.path.exists(e["shot"]) else 0
        out["s%d_note" % s] = _ascii(e.get("note", ""), 40)
    return out


def state_note(game_key, slot, note):
    """A name for a save-state slot, e.g. "Before final boss"."""
    if not game_key or str(slot) not in ("1", "2", "3", "4"):
        return {"status": "bad_slot"}
    with _lock:
        d = _load_states()
        e = d.get(game_key, {}).get(str(slot))
        if not e:
            return {"status": "empty_slot"}
        e["note"] = _ascii(note or "", 40).strip()
        _save_states(d)
    return {"status": "ok"}


def state_pic(game_key, slot):
    e = (_load_states().get(game_key or "", {}) or {}).get(str(slot)) or {}
    p = e.get("shot")
    return p if p and os.path.exists(p) else None


# ---------------------------------------------------------------------------
# Zaparoo's game list rebuilt once a week (at night, with no game running),
# so games moved on the NAS never turn into "file not found".
# ---------------------------------------------------------------------------

_REINDEX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sidecart_reindex.json")


def _last_reindex():
    try:
        import json
        with open(_REINDEX) as f:
            return float(json.load(f).get("t", 0))
    except (OSError, ValueError):
        return 0.0


def reindex_now():
    import json
    sh._rpc("media.generate", {}, timeout=30)
    with open(_REINDEX, "w") as f:
        json.dump({"t": time.time()}, f)
    return {"status": "ok"}


def _reindex_loop():
    if not _last_reindex():                            # the rebuild done by hand on 2026-12-28 counts
        try:
            import json
            with open(_REINDEX, "w") as f:
                json.dump({"t": time.time()}, f)
        except OSError:
            pass
    while True:
        time.sleep(3600)
        try:
            hour = time.localtime().tm_hour
            idle = not open("/tmp/ACTIVEGAME").read().strip() if os.path.exists("/tmp/ACTIVEGAME") else True
            core = open("/tmp/CORENAME").read().strip() if os.path.exists("/tmp/CORENAME") else ""
            if (time.time() - _last_reindex() > 7 * 86400 and 2 <= hour <= 6
                    and core == "MENU" and idle):
                print("[sidecart] weekly Zaparoo rebuild")
                reindex_now()
        except Exception as e:
            print("[sidecart] reindex: %s" % e)


_bg = False


def start_background():
    global _bg
    if _bg:
        return
    _bg = True
    threading.Thread(target=_reindex_loop, daemon=True, name="sidecart-reindex").start()
    threading.Thread(target=_favs_loop, daemon=True, name="sidecart-favs").start()


def health_extra():
    out = {}
    t = _last_reindex()
    out["reindex_days"] = int((time.time() - t) // 86400) if t else -1
    try:
        names = []
        for n in os.listdir("/sys/class/input"):
            p = os.path.join("/sys/class/input", n, "name")
            if os.path.exists(p):
                names.append(open(p).read().strip())
        out["keys_ready"] = 1 if "Sidecart Keys" in names else 0
    except OSError:
        out["keys_ready"] = 0
    try:
        cfg = open("/media/fat/retroachievements.cfg").read()
        out["ra_debug"] = 1 if re.search(r"^\s*debug\s*=\s*1", cfg, re.M) else 0
    except OSError:
        out["ra_debug"] = 0
    return out


# ---------------------------------------------------------------------------
# Problem report: one folder with the MiSTer's logs, what was running, and the
# tablet's health and a screenshot of its screen, so a problem can be looked
# at afterwards. The last 10 reports are kept.
# ---------------------------------------------------------------------------

_REPORTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "reports")


def problem_report_async(tablet_ip="", note=""):
    """Answers at once: the tablet cannot serve its screenshot while it waits."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    threading.Thread(target=problem_report, args=(tablet_ip, note, stamp), daemon=True).start()
    return {"status": "ok", "report": stamp}


def problem_report(tablet_ip="", note="", stamp=None):
    import shutil, subprocess, urllib.request
    stamp = stamp or time.strftime("%Y%m%d-%H%M%S")
    d = os.path.join(_REPORTS, stamp)
    os.makedirs(d, exist_ok=True)
    saved = []

    def put(name, data):
        mode = "wb" if isinstance(data, bytes) else "w"
        with open(os.path.join(d, name), mode) as f:
            f.write(data)
        saved.append(name)

    put("note.txt", (note or "(no note)") + "\n")
    for src in ("/tmp/mister_monitor.log", "/tmp/sidecart_update_all.log", "/tmp/cifs_mount.log"):
        if os.path.exists(src):
            try:
                with open(src, "rb") as f:
                    f.seek(max(0, os.path.getsize(src) - 400000))
                    raw = f.read()
                    raw = re.sub(rb"(?i)((?:pass(?:word)?|pwd|token|api_?key|devpassword|sspassword)[\"']?\s*[=:]\s*[\"']?)[^\s,&\"']+", rb"\1***", raw)
                    put(os.path.basename(src), raw)
            except OSError:
                pass
    info = []
    for p in ("/tmp/CORENAME", "/tmp/ACTIVEGAME", "/tmp/FULLPATH", "/tmp/CURRENTPATH"):
        try:
            info.append("%s: %s" % (p, open(p).read().strip()))
        except OSError:
            pass
    for cmd in (["uptime"], ["free", "-m"], ["df", "-h", "/media/fat"]):
        try:
            info.append(subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout)
        except Exception:
            pass
    put("mister.txt", "\n".join(info))
    if re.match(r"^[0-9.]{7,15}$", tablet_ip or ""):
        for path, name in (("/sidecart/health.json", "tablet_health.json"), ("/screenshot.bmp", "tablet_screen.bmp")):
            try:
                if path.endswith(".bmp"):
                    time.sleep(1.5)                       # the tablet finishes drawing its answer
                with urllib.request.urlopen("http://%s:8080%s" % (tablet_ip, path), timeout=30) as r:
                    put(name, r.read())
            except Exception:
                pass
    try:                                             # keep the last 10
        for old in sorted(os.listdir(_REPORTS))[:-10]:
            shutil.rmtree(os.path.join(_REPORTS, old), ignore_errors=True)
    except OSError:
        pass
    return {"status": "ok", "report": stamp, "files": len(saved)}


# ---------------------------------------------------------------------------
# Phone page: the running game's details in one call (the game tabs).
# ---------------------------------------------------------------------------

def phone_game(game_path, game, core):
    """Name, system and Zaparoo's details for the running game. Flat JSON."""
    out = {"status": "no_game" if not (game or game_path) else "ok", "game": _ascii(game, 90),
           "core": _ascii(core, 60), "console": "", "year": "", "genre": "", "players": "",
           "developer": "", "publisher": ""}
    if out["status"] != "ok":
        return out
    sid = next((k for k, v in sh.SYSTEMS.items() if v[0].lower() == (core or "").lower() or k.lower() == (core or "").lower()), "")
    out["console"] = sh.SYSTEMS[sid][1] if sid else _ascii(core, 40)

    def look():
        res = sh._rpc("media.search", {"query": game, "systems": [sid] if sid else list(sh.SYSTEMS), "maxResults": 20})
        hits = res.get("results") or []
        hit = next((r for r in hits if game_path and r.get("path") == game_path), None) or \
              next((r for r in hits if (r.get("name") or "").lower() == (game or "").lower()), hits[0] if hits else None)
        return sh._entry(hit["path"], hit.get("name"), hit["system"]["id"], hit) if hit else {}

    try:
        e = _cached("phone|%s|%s" % (game_path, game), 3600, look) or {}
    except Exception:
        e = {}
    for k in ("year", "genre", "players", "developer", "publisher"):
        out[k] = _ascii(e.get(k, ""), 40)
    return out


# ---------------------------------------------------------------------------
# Favourites kept ready: their pictures (converted from the NAS), details and
# manual / guide pages are fetched ahead on the MiSTer, so opening one of them
# on the tablet or the phone is quick. The tablet then copies them to its own
# card (sidecart_favs list). Runs in the background, gently, every few hours
# and soon after a game is starred.
# ---------------------------------------------------------------------------

_fav_kick = threading.Event()


def favourites():
    """[(system name as the tablet knows it, game name, path)] for every favourite."""
    out = []
    for f in sh._load_favs():
        p = f.get("path") or ""
        sid = f.get("system") or ""
        core = sh.SYSTEMS.get(sid, (sid,))[0]
        game = os.path.splitext(os.path.basename(p))[0] or f.get("name") or ""
        if core and game:
            out.append((core, game, p))
    return out


def favs_list():
    """Flat JSON for the tablet: n, f<i>_core, f<i>_game."""
    favs = favourites()[:60]
    out = {"status": "ok", "n": len(favs)}
    for i, (core, game, _) in enumerate(favs):
        out["f%d_core" % i] = core
        out["f%d_game" % i] = game
    return out


def warm_favourites_soon():
    _fav_kick.set()


def _warm_one(core, game):
    try:
        import sidecart_art as art
        for kind in ("box", "cart", "bg", "snap", "title"):
            try:
                art.get_art(core, game, kind)
            except Exception:
                pass
            time.sleep(0.2)
    except ImportError:
        pass
    try:
        import sidecart_manual as man
    except ImportError:
        return
    for kind in ("manual", "guide"):
        try:
            info = man.get_manual_info(core, game, kind, 0)
        except Exception:
            continue
        if info.get("status") != "ok" or info.get("source") != "archive.org":
            continue                                  # PDFs on the card are quick already
        for p in range(min(int(info.get("pages") or 0), 200)):
            try:
                man.get_manual_page(core, game, kind, 0, p)
            except Exception:
                pass
            time.sleep(0.3)


def _favs_loop():
    time.sleep(240)                                   # let start-up settle first
    while True:
        for core, game, _ in favourites():
            _warm_one(core, game)
        _fav_kick.wait(6 * 3600)
        _fav_kick.clear()
        time.sleep(20)                                # a starred game: give the tablet a head start

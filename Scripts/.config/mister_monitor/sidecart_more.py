"""Sidecart 1.4 extras: achievements dashboard, systems grid, Sidecart's own
badges, playtime per system and regional cover comparison.

Every function returns a flat dict the tablet's simple JSON reader can use
(no nesting): numbered keys such as s0_name, s1_name, with a count.
"""
import datetime
import os
import random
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

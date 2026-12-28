# Sidecart (based on MiSTer Monitor)
# Copyright (C) 2025-2026 chipster6502 and Sidecart contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
sidecart_extras.py - the game screen's live extras and some housekeeping.

  presence()            RetroAchievements rich presence ("Racing on Mario
                        Circuit 1") for the signed-in user, every 30 s at most
  leaderboards(gid)     the game's leaderboards with their top entries
  gallery(core, game)   MiSTer screenshots of the running game
  quick(action, ...)    back to the menu / restart the game / play random
  wall(shelf, page)     12 covers at a time for the cover wall
  streaks(goal)         days-in-a-row and this month's achievements
  backups()/restore()   list the NAS backups and put one back
  upstream()            newest MiSTer Monitor release on GitHub (daily)

Every function returns a flat dict, so the display's tiny JSON reader copes.
"""

import datetime
import json
import os
import re
import shutil
import time
import urllib.request

_HERE = os.path.dirname(os.path.abspath(__file__))
_SHOTS = "/media/fat/screenshots"
_BASE_UPSTREAM = "v2.12.0"          # the MiSTer Monitor release Sidecart is built on
_cache = {}


def _cached(key, ttl, fn):
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    val = fn()
    _cache[key] = (now, val)
    return val


def _ra():
    import sidecart_ra
    return sidecart_ra


def _creds():
    try:
        return _ra()._load_credentials()
    except Exception:
        return None, None


# ---------------------------------------------------------------------------
# RetroAchievements: rich presence and leaderboards
# ---------------------------------------------------------------------------

def hardcore_setting():
    """1 when the MiSTer's RetroAchievements build runs in hardcore mode
    (hardcore=1 in /media/fat/retroachievements.cfg), else 0."""
    try:
        with open("/media/fat/retroachievements.cfg", encoding="utf-8", errors="replace") as f:
            for line in f:
                m = re.match(r"\s*hardcore\s*=\s*(\d)", line)
                if m:
                    return int(m.group(1))
    except OSError:
        pass
    return 0


def presence():
    def get():
        user, key = _creds()
        if not user:
            return {"status": "no_credentials"}
        s = _ra()._api_get("API_GetUserSummary.php",
                           {"z": user, "y": key, "u": user, "g": 0, "a": 0})
        if not isinstance(s, dict):
            return {"status": "api_error"}
        return {"status": "ok", "msg": _ra()._ascii(s.get("RichPresenceMsg"), 120),
                "game_id": int(s.get("LastGameID") or 0),
                "online": 0 if (s.get("Status") or "").lower() == "offline" else 1}
    return _cached("presence", 30, get)


def leaderboards(gid):
    try:
        gid = int(gid)
    except (TypeError, ValueError):
        gid = 0
    if gid <= 0:
        return {"status": "no_game", "count": 0}

    def get():
        user, key = _creds()
        if not user:
            return {"status": "no_credentials", "count": 0}
        raw = _ra()._api_get("API_GetGameLeaderboards.php", {"z": user, "y": key, "i": gid, "c": 12})
        if not isinstance(raw, dict):
            return {"status": "api_error", "count": 0}
        mine = {}
        try:   # the user's own entries; this call fails for players with none
            ul = _ra()._api_get("API_GetUserGameLeaderboards.php",
                                {"z": user, "y": key, "i": gid, "u": user, "c": 100})
            for r in (ul or {}).get("Results") or []:
                e = r.get("UserEntry") or {}
                mine[int(r.get("ID") or 0)] = (e.get("FormattedScore") or "", int(e.get("Rank") or 0))
        except Exception:
            pass
        out = {"status": "ok", "total": int(raw.get("Total") or 0)}
        n = 0
        for r in (raw.get("Results") or [])[:12]:
            if (r.get("State") or "active") != "active":
                continue
            top = r.get("TopEntry") or {}
            k = "l%d_" % n
            out[k + "title"] = _ra()._ascii(r.get("Title"), 40)
            out[k + "desc"] = _ra()._ascii(r.get("Description"), 70)
            out[k + "top"] = _ra()._ascii(top.get("User"), 20)
            out[k + "score"] = _ra()._ascii(top.get("FormattedScore"), 16)
            m = mine.get(int(r.get("ID") or 0))
            if m:
                out[k + "mine"], out[k + "rank"] = m[0], m[1]
            n += 1
        out["count"] = n
        return out
    return _cached("lb%d" % gid, 3600, get)


# ---------------------------------------------------------------------------
# Screenshots taken on the MiSTer (/media/fat/screenshots/<core>/...)
# ---------------------------------------------------------------------------

def _norm(s):
    s = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", s or "")
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def _shots_for(core, game):
    want = _norm(os.path.splitext(os.path.basename(game or ""))[0])
    if not want or not os.path.isdir(_SHOTS):
        return []
    found = []
    for root, _dirs, files in os.walk(_SHOTS):
        for f in files:
            if f.lower().endswith((".png", ".jpg", ".bmp")) and want[:24] in _norm(f):
                p = os.path.join(root, f)
                found.append((os.path.getmtime(p), p))
    found.sort(reverse=True)
    return [p for _t, p in found[:30]]


def gallery(core, game):
    shots = _shots_for(core, game)
    out = {"status": "ok", "count": len(shots), "folder": _SHOTS}
    for i, p in enumerate(shots):
        out["s%d" % i] = os.path.basename(p)[:60]
        out["d%d" % i] = datetime.datetime.fromtimestamp(os.path.getmtime(p)).strftime("%d %b %Y %H:%M")
    return out


def gallery_file(core, game, i):
    shots = _shots_for(core, game)
    try:
        return shots[int(i)]
    except (ValueError, IndexError):
        return None


# ---------------------------------------------------------------------------
# Quick actions
# ---------------------------------------------------------------------------

def _update_all_running():
    """True while an update_all script (or the downloader it runs) is going."""
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open("/proc/%s/cmdline" % pid, "rb") as f:
                cmd = f.read().replace(b"\0", b" ")
        except OSError:
            continue
        if b"update_all" in cmd and b"sidecart" not in cmd:
            return True
    return False


def quick(action, game_path=""):
    import sidecart_shelves as sh
    try:
        if action == "menu":
            with open("/dev/MiSTer_cmd", "w") as f:
                f.write("load_core /media/fat/menu.rbf\n")
            return {"status": "ok", "did": "menu"}
        if action == "restart":
            if not game_path:
                return {"status": "no_game"}
            sh._rpc("launch", {"text": game_path}, timeout=30)
            return {"status": "ok", "did": "restart"}
        if action == "update_all":
            # Zaparoo runs the script the way the Scripts menu does, with its
            # output on the TV; leaving a game first is part of that.
            if _update_all_running():
                return {"status": "ok", "did": "update_all", "note": "already running"}
            try:
                sh._rpc("launch", {"text": "**mister.script:update_all.sh"}, timeout=30)
            except Exception:
                # A slow answer can still mean Zaparoo started it: never run two.
                import time as _t0
                _t0.sleep(5)
                if _update_all_running():
                    return {"status": "ok", "did": "update_all"}
                with open("/dev/MiSTer_cmd", "w") as f:
                    f.write("load_core /media/fat/menu.rbf\n")
                import subprocess, time as _t
                _t.sleep(3)
                subprocess.Popen(["/bin/bash", "/media/fat/Scripts/update_all.sh"],
                                 stdout=open("/tmp/sidecart_update_all.log", "w"), stderr=subprocess.STDOUT,
                                 start_new_session=True)
            return {"status": "ok", "did": "update_all"}
        if action == "random":
            import random
            items = sh._shelf("random")
            if not items:
                return {"status": "empty"}
            r = sh.launch_shelf_game("random", random.randrange(len(items)))
            r["did"] = "random"
            return r
    except Exception as e:
        return {"status": "failed", "error": str(e)[:80]}
    return {"status": "unknown_action"}


# ---------------------------------------------------------------------------
# Cover wall: 12 cards' titles (and RA box art paths) per page
# ---------------------------------------------------------------------------

def wall(shelf, page):
    try:
        page = max(0, int(page))
    except (TypeError, ValueError):
        page = 0
    out = {"status": "ok", "shelf": shelf, "page": page}
    if shelf in ("ra", "hunt", "mastered"):
        user, key = _creds()
        games = _ra()._get_library(user, key) if user else None
        if not games:
            return {"status": "empty", "count": 0}
        if shelf == "mastered":
            games = [g for g in games if g["earned"] >= g["total"]]
        if shelf == "hunt":
            games = sorted([g for g in games if 0 < g["earned"] < g["total"]],
                           key=lambda g: (g["total"] - g["earned"], -g["earned"]))
        titles = [(g["title"], g["boxart"] or g["icon"]) for g in games]
    else:
        import sidecart_shelves as sh
        titles = [(e.get("name", ""), "") for e in sh._shelf(shelf)]
    out["count"] = len(titles)
    out["pages"] = (len(titles) + 11) // 12
    for k, (t, img) in enumerate(titles[page * 12: page * 12 + 12]):
        out["w%d_title" % k] = t[:40]
        out["w%d_i" % k] = page * 12 + k
        if img:
            out["w%d_img" % k] = img
    out["n"] = min(12, max(0, len(titles) - page * 12))
    return out


# ---------------------------------------------------------------------------
# Streaks and the monthly achievement goal
# ---------------------------------------------------------------------------

def streaks(goal=20):
    import sidecart_shelves as sh
    days = set()
    try:
        cursor = None
        for _ in range(20):
            params = {"limit": 100}
            if cursor:
                params["cursor"] = cursor
            res = sh._rpc("media.history", params)
            for h in res.get("entries") or []:
                d = (h.get("startedAt") or "")[:10]
                if re.match(r"\d{4}-\d{2}-\d{2}$", d):
                    days.add(datetime.date.fromisoformat(d))
            pg = res.get("pagination") or {}
            cursor = pg.get("nextCursor")
            if not pg.get("hasNextPage"):
                break
    except Exception:
        pass
    today = datetime.date.today()
    cur = 0
    d = today if today in days else today - datetime.timedelta(days=1)
    while d in days:
        cur += 1
        d -= datetime.timedelta(days=1)
    best, run, prev = 0, 0, None
    for d in sorted(days):
        run = run + 1 if prev and (d - prev).days == 1 else 1
        best = max(best, run)
        prev = d
    out = {"status": "ok", "streak": cur, "best": best, "played_today": 1 if today in days else 0,
           "goal": int(goal or 0), "month_ach": -1}
    user, key = _creds()
    if user:
        start = int(time.mktime(today.replace(day=1).timetuple()))
        raw = _cached("month_ach", 600, lambda: _ra()._api_get(
            "API_GetAchievementsEarnedBetween.php",
            {"z": user, "y": key, "u": user, "f": start, "t": int(time.time())}))
        if isinstance(raw, list):
            out["month_ach"] = len(raw)
    return out


# ---------------------------------------------------------------------------
# Restoring backups
# ---------------------------------------------------------------------------

def _backup_root():
    import sidecart_shelves as sh
    return sh._backup_root()


def backups():
    root = _backup_root()
    try:
        days = sorted((d for d in os.listdir(root) if re.match(r"\d{4}-\d{2}-\d{2}$", d)), reverse=True)
    except OSError:
        days = []
    out = {"status": "ok", "count": len(days), "folder": root}
    for i, d in enumerate(days):
        out["b%d" % i] = d
        out["f%d" % i] = ",".join(sorted(os.listdir(os.path.join(root, d))))
    return out


def backup_file(day, name):
    if not re.match(r"\d{4}-\d{2}-\d{2}$", day or "") or name not in (
            "tablet_config.ini", "sidecart_favourites.json", "sidecart_backlog.json", "sidecart_settings.json"):
        return None
    p = os.path.join(_backup_root(), day, name)
    return p if os.path.isfile(p) else None


def restore(day, what):
    """Puts the MiSTer's own files back (favourites, settings). The tablet's
    config.ini is restored by the tablet's settings page, which downloads it
    with backup_file() and saves it through its own upload."""
    done = []
    for name in ("sidecart_favourites.json", "sidecart_backlog.json", "sidecart_settings.json"):
        if what not in ("all", name.split("_")[1].split(".")[0]):
            continue
        src = backup_file(day, name)
        if src:
            shutil.copy2(src, os.path.join(_HERE, name))
            done.append(name)
    try:
        import sidecart_shelves as sh
        sh._cache.pop("favs", None)
        sh._cache.pop("backlog", None)
    except Exception:
        pass
    return {"status": "ok" if done else "nothing", "restored": ",".join(done)}


# ---------------------------------------------------------------------------
# Upstream: is there a newer MiSTer Monitor to merge in?
# ---------------------------------------------------------------------------

def upstream():
    def get():
        try:
            req = urllib.request.Request(
                "https://api.github.com/repos/chipster6502/MiSTer_monitor/releases/latest",
                headers={"User-Agent": "Sidecart", "Accept": "application/vnd.github+json"})
            j = json.loads(urllib.request.urlopen(req, timeout=10).read())
            tag = j.get("tag_name") or ""
        except Exception:
            return {"upstream": "", "upstream_new": 0}

        def v(t):
            return tuple(int(x) for x in re.findall(r"\d+", t)[:3]) or (0,)
        return {"upstream": tag, "upstream_new": 1 if v(tag) > v(_BASE_UPSTREAM) else 0}
    return _cached("upstream", 86400, get)

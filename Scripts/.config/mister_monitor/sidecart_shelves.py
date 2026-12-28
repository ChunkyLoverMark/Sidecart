#!/usr/bin/env python3
# Sidecart — MiSTer-side server additions (based on MiSTer Monitor)
# Copyright (C) 2025-2026 chipster6502 and Sidecart contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as
# published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.

# =============================================================================
# sidecart_shelves.py — shelves of games for the "before a game" carousel
# =============================================================================
# Besides the RetroAchievements library (sidecart_ra.py), the carousel can
# show shelves of any game on the MiSTer, all from Zaparoo's index and play
# history (http://127.0.0.1:7497):
#
#   recent   Recently played      Zaparoo's media.history, newest first
#   favs     Favourites           starred on the tablet; sidecart_favourites.json
#   season   Christmas / Halloween / Summer games, by the time of year
#   dusty    Gathering dust       played before, not in the last 6 months
#   random   Random picks         a fresh handful from the whole index
#
# Each card is flat JSON (the display's parser is a substring matcher), and
# its pictures come from sidecart_art.py (Save Point's NAS, libretro).
#
#   get_shelf_card(shelf, i)   -> dict
#   get_shelf_art(shelf, i, kind) -> JPEG path or None
#   launch_shelf_game(shelf, i) -> dict
#   toggle_favourite(...) / is_favourite(path)
# =============================================================================

import base64
import datetime
import json
import os
import random
import re
import threading
import time
import urllib.request

_HERE = os.path.dirname(os.path.abspath(__file__))
_FAVS = os.path.join(_HERE, "sidecart_favourites.json")
_ZAPAROO_API = "http://127.0.0.1:7497/api/v0.1"
_CACHE_TTL = 3600
_RANDOM_N = 20
_DUSTY_DAYS = 182

SHELF_TITLES = {
    "ra": "RETROACHIEVEMENTS",
    "recent": "RECENTLY PLAYED",
    "favs": "FAVOURITES",
    "season": "",              # set by the season
    "dusty": "GATHERING DUST",
    "random": "RANDOM PICKS",
}
SHELF_ORDER = ["ra", "recent", "favs", "season", "dusty", "random"]

# Zaparoo system id -> (name the display and sidecart_art use, short name)
SYSTEMS = {
    "SNES":          ("Super Nintendo/Super Famicom", "Super Nintendo"),
    "NES":           ("Nintendo NES/Famicom", "NES"),
    "FDS":           ("Famicom Disk System", "Famicom Disk System"),
    "Genesis":       ("Sega Genesis/Mega Drive", "Mega Drive / Genesis"),
    "Nintendo64":    ("Nintendo 64", "Nintendo 64"),
    "Gameboy":       ("Nintendo Game Boy", "Game Boy"),
    "GameboyColor":  ("Nintendo Game Boy Color", "Game Boy Color"),
    "GBA":           ("Nintendo Game Boy Advance", "Game Boy Advance"),
    "MasterSystem":  ("Sega Master System", "Master System"),
    "GameGear":      ("Sega Game Gear", "Game Gear"),
    "SG1000":        ("Sega SG-1000", "SG-1000"),
    "Sega32X":       ("Sega Genesis/Megadrive 32X", "32X"),
    "MegaCD":        ("Sega CD/Mega CD", "Mega-CD"),
    "Saturn":        ("Sega Saturn", "Saturn"),
    "PSX":           ("Sony PlayStation", "PlayStation"),
    "TurboGrafx16":  ("TurboGrafx-16/PC Engine", "PC Engine"),
    "TurboGrafx16CD": ("TurboGrafx-16/PC Engine CD-Rom", "PC Engine CD"),
    "Atari2600":     ("Atari 2600", "Atari 2600"),
    "Atari7800":     ("Atari 7800", "Atari 7800"),
    "AtariLynx":     ("Atari Lynx", "Lynx"),
    "NeoGeo":        ("Neo Geo", "Neo Geo"),
    "VirtualBoy":    ("Nintendo Virtual Boy", "Virtual Boy"),
    "Arcade":        ("Arcade", "Arcade"),
}
# Random and seasonal picks: consoles and handhelds with box art.
_PICK_SYSTEMS = [s for s in SYSTEMS if s != "Arcade"]

_SEASONS = [
    # (months, title, search words)
    ((12, 1), "CHRISTMAS & WINTER", ["christmas", "santa", "xmas", "snow", "winter", "ice", "frost",
                                     "penguin", "yeti", "sleigh"]),
    ((10,), "HALLOWEEN", ["halloween", "ghost", "zombie", "castlevania", "vampire", "dracula", "monster",
                          "haunt", "ghoul", "horror", "spooky", "witch", "pumpkin", "werewolf"]),
    ((6, 7, 8), "SUMMER", ["beach", "summer", "surf", "island", "holiday", "pool", "volleyball",
                           "waterski", "sun"]),
]

_lock = threading.Lock()
_cache = {}


# ---------------------------------------------------------------------------
# Zaparoo
# ---------------------------------------------------------------------------

def _rpc(method, params=None, timeout=15):
    body = {"jsonrpc": "2.0", "id": "1", "method": method}
    if params is not None:
        body["params"] = params
    req = urllib.request.Request(_ZAPAROO_API, json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    resp = json.loads(urllib.request.urlopen(req, timeout=timeout).read())
    if "error" in resp:
        raise RuntimeError(resp["error"].get("message", "error"))
    return resp.get("result") or {}


def _tags(item):
    out = {}
    for t in item.get("tags") or []:
        typ, val = t.get("type"), t.get("label") or t.get("tag")
        if not typ or not val:
            continue
        if typ == "genre" and ":" in str(t.get("tag", "")):
            continue                                   # "action:platformer" -> keep "action"
        out.setdefault(typ, []).append(str(val))
    return out


def _entry(path, name, system, item=None):
    e = {"path": path, "name": name or os.path.splitext(os.path.basename(path))[0], "system": system}
    if item is not None:
        tg = _tags(item)
        e["year"] = (tg.get("year") or [""])[0]
        e["genre"] = " / ".join(g.title() for g in (tg.get("genre") or [])[:2])
        e["players"] = (tg.get("players") or [""])[0] if (tg.get("players") or [""])[0].isdigit() else ""
        e["developer"] = (tg.get("developer") or [""])[0]
        e["publisher"] = (tg.get("publisher") or [""])[0]
    return e


# ---------------------------------------------------------------------------
# Favourites
# ---------------------------------------------------------------------------

def _load_favs():
    try:
        with open(_FAVS, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save_favs(favs):
    with open(_FAVS + ".part", "w", encoding="utf-8") as f:
        json.dump(favs, f, indent=1)
    os.replace(_FAVS + ".part", _FAVS)


def _norm_path(p):
    return (p or "").replace("/media/fat/games/", "").lower()


def is_favourite(path):
    n = _norm_path(path)
    return bool(n) and any(_norm_path(f.get("path")) == n for f in _load_favs())


def toggle_favourite(path, name="", system=""):
    """Stars or unstars a game. Returns the new state."""
    if not path:
        return False
    with _lock:
        favs = _load_favs()
        n = _norm_path(path)
        kept = [f for f in favs if _norm_path(f.get("path")) != n]
        now = len(kept) == len(favs)
        if now:
            kept.insert(0, {"path": path, "name": name, "system": system, "added": int(time.time())})
        _save_favs(kept)
        _cache.pop("favs", None)
    return now


def favourite_current(path, game, core):
    """For the game screen: the running game by its file path. The system is
    found from Zaparoo's index when it can be."""
    system = ""
    try:
        res = _rpc("media.search", {"query": os.path.splitext(os.path.basename(game or path))[0][:60],
                                    "maxResults": 20}).get("results") or []
        for r in res:
            if _norm_path(r.get("path")) == _norm_path(path):
                system = r["system"]["id"]
                break
    except Exception:
        pass
    if not system:
        for zid, (disp, _) in SYSTEMS.items():
            if disp == core:
                system = zid
    name = re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", os.path.splitext(os.path.basename(path))[0]).strip()
    return toggle_favourite(path, name, system)


# ---------------------------------------------------------------------------
# Building the shelves
# ---------------------------------------------------------------------------

def _history():
    """[(entry, plays, seconds, last datetime)] newest first, one per game."""
    seen = {}
    order = []
    cursor = None
    for _ in range(10):                               # up to 1000 sessions
        params = {"limit": 100}
        if cursor:
            params["cursor"] = cursor
        res = _rpc("media.history", params)
        for h in res.get("entries") or []:
            p = h.get("mediaPath") or ""
            if not p:
                continue
            try:
                ended = datetime.datetime.strptime((h.get("endedAt") or h.get("startedAt") or "")[:19],
                                                   "%Y-%m-%dT%H:%M:%S")
            except ValueError:
                ended = None
            if p not in seen:
                seen[p] = [_entry(p, h.get("mediaName"), h.get("systemId"), h), 0, 0, ended]
                order.append(p)
            s = seen[p]
            s[1] += 1
            s[2] += int(h.get("playTime") or 0)
            if ended and (s[3] is None or ended > s[3]):
                s[3] = ended
        pg = res.get("pagination") or {}
        cursor = pg.get("nextCursor")
        if not pg.get("hasNextPage") or not cursor:
            break
    rows = [seen[p] for p in order]
    rows.sort(key=lambda r: r[3] or datetime.datetime.min, reverse=True)
    return rows


def _with_play(entry, row):
    e = dict(entry)
    e["plays"], e["seconds"] = row[1], row[2]
    e["last"] = row[3].strftime("%Y-%m-%d") if row[3] else ""
    return e


def _season():
    month = datetime.date.today().month
    for months, title, words in _SEASONS:
        if month in months:
            return title, words
    return None, []


def _search_entries(words, limit=40):
    out, seen = [], set()
    for w in words:
        try:
            res = _rpc("media.search", {"query": w, "systems": _PICK_SYSTEMS, "maxResults": 25})
        except Exception:
            continue
        for r in res.get("results") or []:
            name = r.get("name") or ""
            if not re.search(r"\b%s" % re.escape(w), name, re.I):
                continue                               # the word must be in the title itself
            key = (r["system"]["id"], name.lower())
            if key in seen:
                continue
            seen.add(key)
            out.append(_entry(r["path"], name, r["system"]["id"], r))
            if len(out) >= limit:
                return out
    return out


def _random_entries(n=_RANDOM_N):
    total = int((_rpc("media").get("database") or {}).get("totalMedia") or 0) or 6000
    out, seen = [], set()
    for _ in range(n * 3):
        last_id = random.randint(0, int(total * 1.1))
        cursor = base64.b64encode(json.dumps({"includeHidden": False, "lastId": last_id},
                                             separators=(",", ":")).encode()).decode()
        try:
            res = _rpc("media.search", {"query": "", "systems": _PICK_SYSTEMS, "maxResults": 1,
                                        "cursor": cursor})
        except Exception:
            continue
        for r in res.get("results") or []:
            name = r.get("name") or ""
            if r["path"] in seen or re.search(r"\b(hack|proto|beta|demo|sample|bios|boot|menu|test)\b",
                                              r["path"], re.I):
                continue
            if not any(t.get("type") == "year" for t in r.get("tags") or []):
                continue                               # unscraped files are rarely real games
            seen.add(r["path"])
            out.append(_entry(r["path"], name, r["system"]["id"], r))
        if len(out) >= n:
            break
    return out


def _build(shelf):
    if shelf == "recent":
        return [_with_play(r[0], r) for r in _history()[:40]]
    if shelf == "dusty":
        cut = datetime.datetime.utcnow() - datetime.timedelta(days=_DUSTY_DAYS)
        return [_with_play(r[0], r) for r in _history() if r[3] and r[3] < cut][:40]
    if shelf == "favs":
        play = {r[0]["path"]: r for r in _safe(_history, [])}
        out = []
        for f in _load_favs():
            e = _entry(f["path"], f.get("name"), f.get("system"))
            row = play.get(f["path"])
            out.append(_with_play(e, row) if row else e)
        return out
    if shelf == "season":
        return _search_entries(_season()[1])
    if shelf == "random":
        return _random_entries()
    return []


def _safe(fn, default):
    try:
        return fn()
    except Exception as e:
        print("[sidecart_shelves] %s: %s" % (getattr(fn, "__name__", fn), e))
        return default


def _shelf(shelf, fresh=False):
    now = time.time()
    with _lock:
        hit = _cache.get(shelf)
        ttl = 60 if shelf in ("recent", "favs") else _CACHE_TTL
        if hit and not fresh and now - hit[0] < ttl:
            return hit[1]
    items = _safe(lambda: _build(shelf), [])
    with _lock:
        _cache[shelf] = (now, items)
    return items


def shelves():
    """Shelves with something on them, in order. 'ra' is always offered; the
    display finds out itself whether the RetroAchievements library is empty."""
    out = ["ra"]
    for s in SHELF_ORDER[1:]:
        if _shelf(s):
            out.append(s)
    return out


def shelf_title(shelf):
    if shelf == "season":
        return _season()[0] or "SEASONAL"
    return SHELF_TITLES.get(shelf, shelf.upper())


# ---------------------------------------------------------------------------
# Public
# ---------------------------------------------------------------------------

def _item(shelf, i):
    items = _shelf(shelf)
    if not items:
        return None, 0, 0
    try:
        i = int(i) % len(items)
    except (TypeError, ValueError):
        i = 0
    return items[i], i, len(items)


def get_shelf_card(shelf, i, fresh=False):
    out = {"status": "ok", "timestamp": int(time.time()), "shelf": shelf,
           "shelf_title": shelf_title(shelf), "shelves": ",".join(shelves())}
    if fresh:
        _shelf(shelf, fresh=True)
    e, idx, n = _item(shelf, i)
    if e is None:
        out["status"] = "empty"
        out["count"] = 0
        return out
    disp, short = SYSTEMS.get(e.get("system"), (e.get("system") or "", e.get("system") or ""))
    out.update({
        "count": n, "index": idx,
        "g_title": e.get("name", ""), "g_console": short, "g_core": disp,
        "g_file": os.path.basename(e["path"]),
        "g_year": e.get("year", ""), "g_genre": e.get("genre", ""), "g_players": e.get("players", ""),
        "g_developer": e.get("developer", ""), "g_publisher": e.get("publisher", ""),
        "g_plays": e.get("plays", 0), "g_seconds": e.get("seconds", 0), "g_last": e.get("last", ""),
        "g_last_days": (datetime.date.today() - datetime.date.fromisoformat(e["last"])).days if e.get("last") else -1,
        "g_fav": 1 if is_favourite(e["path"]) else 0,
    })
    return out


def get_shelf_art(shelf, i, kind, find_art):
    e, _, _ = _item(shelf, i)
    if e is None:
        return None
    disp = SYSTEMS.get(e.get("system"), (e.get("system") or "",))[0]
    return find_art(disp, os.path.basename(e["path"]), kind)


def launch_shelf_game(shelf, i):
    out = {"status": "ok", "timestamp": int(time.time())}
    e, _, _ = _item(shelf, i)
    if e is None:
        out["status"] = "not_found"
        return out
    out["file"] = os.path.basename(e["path"])
    try:
        _rpc("launch", {"text": e["path"]}, timeout=30)
    except Exception as ex:
        print("[sidecart_shelves] launch %s: %s" % (e["path"], ex))
        out["status"] = "launch_failed"
    return out


def toggle_shelf_favourite(shelf, i):
    e, _, _ = _item(shelf, i)
    if e is None:
        return None
    return toggle_favourite(e["path"], e.get("name", ""), e.get("system", ""))


# ---------------------------------------------------------------------------
# Play stats for the game screen
# ---------------------------------------------------------------------------

def play_stats(path):
    """For the running game: this session, all-time play and save states.
    Flat JSON; zeros when unknown."""
    out = {"status": "ok", "session": 0, "total": 0, "plays": 0, "last_days": -1,
           "states": 0, "state_days": -1, "fav": 1 if is_favourite(path) else 0}
    if not path:
        out["status"] = "no_game"
        return out
    n = _norm_path(path)
    try:
        for a in (_rpc("media").get("active") or []):
            if _norm_path(a.get("path") or a.get("mediaPath")) == n and a.get("started"):
                st = datetime.datetime.strptime(a["started"][:19], "%Y-%m-%dT%H:%M:%S")
                out["session"] = max(0, int((datetime.datetime.utcnow() - st).total_seconds()))
    except Exception:
        pass
    try:
        today = datetime.datetime.utcnow()
        for e, plays, secs, last in _history():
            if _norm_path(e["path"]) == n:
                out["plays"], out["total"] = plays, secs
                if last:
                    out["last_days"] = (today.date() - last.date()).days
    except Exception:
        pass
    # Save states: /media/fat/savestates/<games folder>/<rom name>_<n>.ss
    try:
        rel = path.replace("/media/fat/games/", "").split("/")
        folder = os.path.join("/media/fat/savestates", rel[0])
        stem = os.path.splitext(os.path.basename(path))[0]
        newest = 0
        for f in os.listdir(folder):
            if f.startswith(stem) and f.lower().endswith(".ss"):
                out["states"] += 1
                newest = max(newest, os.path.getmtime(os.path.join(folder, f)))
        if newest:
            out["state_days"] = int((time.time() - newest) // 86400)
    except OSError:
        pass
    return out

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
# sidecart_ra.py — the RetroAchievements library for the "before a game" screen
# =============================================================================
# The display shows one game at a time while the MiSTer sits in its menu and
# asks for the next one every few seconds. Everything it needs for a card comes
# from two cached calls:
#
#   /sidecart/ra/library?i=N  one card, flat JSON (the firmware's parser only
#                             handles flat keys): the game, its progress and up
#                             to six of the achievements earned most recently.
#   /sidecart/ra/img?p=PATH   an image from media.retroachievements.org, over
#                             plain HTTP, cached on the MiSTer's card. PATH is
#                             one of the "/Images/..." or "/Badge/..." paths the
#                             library hands out; nothing else is fetched.
#
# Credentials are the ones ra_status.py already reads (ra_credentials.ini),
# so there is nothing new to set up on the MiSTer.
# =============================================================================

import os
import re
import threading
import time
import unicodedata
import urllib.request

from ra_status import _api_get, _load_credentials, _SSL_CTX, _CACHE_DIR

_LIBRARY_TTL  = 5 * 60    # recently-played list
_GAME_TTL     = 10 * 60   # per-game achievement details
_LIBRARY_MAX  = 50        # API_GetUserRecentlyPlayedGames caps a page at 50
_BADGES_MAX   = 6         # earned badges shown on a card (b0_..b5_)
_IMG_MAX      = 400000    # bytes; RA box art is well under this
_IMG_DIR      = os.path.join(_CACHE_DIR, "sidecart_img")
_MEDIA_BASE   = "https://media.retroachievements.org"
_IMG_PATH_OK  = re.compile(r'^/(Images|Badge)/[A-Za-z0-9_\-]+\.png$')

_lock = threading.Lock()
_library = {"t": 0, "user": None, "games": []}
_game_cache = {}   # gid -> (t, earned list)


def _ascii(s, maxlen=64):
    """Flat-JSON safe and ASCII only: the panel's built-in font has no accents,
    and the firmware's parser cannot unescape quotes."""
    s = unicodedata.normalize('NFKD', str(s or ''))
    s = s.encode('ascii', 'ignore').decode('ascii')
    s = re.sub(r'["\\\x00-\x1f]', ' ', s)
    s = re.sub(r'\s+', ' ', s).strip()
    return s[:maxlen]


def _get_library(user, key):
    now = time.time()
    with _lock:
        if (_library["user"] == user and _library["games"]
                and now - _library["t"] < _LIBRARY_TTL):
            return _library["games"]
    raw = _api_get("API_GetUserRecentlyPlayedGames.php",
                   {"z": user, "y": key, "u": user, "c": _LIBRARY_MAX})
    if not isinstance(raw, list):
        with _lock:
            return _library["games"] if _library["user"] == user else None
    games = []
    for g in raw:
        try:
            total = int(g.get("AchievementsTotal") or g.get("NumPossibleAchievements") or 0)
        except (TypeError, ValueError):
            total = 0
        if total <= 0:
            continue   # games without a set have nothing to show here
        games.append({
            "gid":      int(g.get("GameID") or 0),
            "title":    _ascii(g.get("Title")),
            "console":  _ascii(g.get("ConsoleName"), 32),
            "total":    total,
            "earned":   int(g.get("NumAchieved") or 0),
            "earned_hc": int(g.get("NumAchievedHardcore") or 0),
            "points":   int(g.get("ScoreAchieved") or 0),
            "points_total": int(g.get("PossibleScore") or 0),
            "last":     _ascii(g.get("LastPlayed"), 19)[:10],
            "icon":     g.get("ImageIcon") or "",
            "boxart":   g.get("ImageBoxArt") or "",
        })
    with _lock:
        _library.update(t=now, user=user, games=games)
    return games


def _get_earned(gid, user, key):
    """(earned, locked): the most recently earned achievements of one game,
    newest first, and every one still to earn as (title, desc, points, badge)."""
    now = time.time()
    with _lock:
        hit = _game_cache.get(gid)
        if hit and now - hit[0] < _GAME_TTL:
            return hit[1]
    raw = _api_get("API_GetGameInfoAndUserProgress.php",
                   {"z": user, "y": key, "u": user, "g": gid})
    if not isinstance(raw, dict):
        return hit[1] if hit else ([], [])
    earned, locked = [], []
    for a in (raw.get("Achievements") or {}).values():
        when = a.get("DateEarnedHardcore") or a.get("DateEarned")
        badge = _ascii(a.get("BadgeName"), 16)
        if not when:
            locked.append((_ascii(a.get("Title"), 48), _ascii(a.get("Description"), 110),
                           int(a.get("Points") or 0), "/Badge/%s_lock.png" % badge))
            continue
        earned.append((when, _ascii(a.get("Title"), 48), "/Badge/%s.png" % badge))
    earned.sort(reverse=True)
    earned = earned[:_BADGES_MAX]
    with _lock:
        _game_cache[gid] = (now, (earned, locked))
    return earned, locked


_picks = {}   # gid -> (earned rows, still-to-earn rows) chosen ahead, badges already fetched


def _pick(earned, locked):
    """Up to four rows: the two most recent earned, then still-to-earn picked
    at random, so the card suggests something new on every visit."""
    import random
    earned = earned[:2] if locked else earned[:4]
    return earned, random.sample(locked, min(len(locked), 4 - len(earned)))


def _take_pick(gid, earned, locked):
    with _lock:
        p = _picks.pop(gid, None)
    return p if p else _pick(earned, locked)


def _warm_neighbours(games, i, user, key):
    """Get the next and previous cards ready in the background: their
    achievements, the rows they will show, and those rows' badge pictures,
    so the carousel's next card (or a step back) draws at once."""
    want = [games[(i + 1) % len(games)], games[(i - 1) % len(games)]]
    with _lock:
        want = [g for g in want if g["total"] and g["gid"] not in _picks]
    if not want:
        return

    def run():
        for g in want:
            try:
                earned, locked = _get_earned(g["gid"], user, key)
                p = _pick(earned, locked)
                for row in p[0]:
                    get_ra_image(row[2])
                for row in p[1]:
                    get_ra_image(row[3])
                get_ra_image(g["boxart"])
                with _lock:
                    _picks[g["gid"]] = p
            except Exception:
                pass
    threading.Thread(target=run, daemon=True).start()


def _days_ago(day):
    """Whole days since "YYYY-MM-DD[ ...]", or -1."""
    import datetime
    try:
        d = datetime.datetime.strptime(str(day)[:10], "%Y-%m-%d").date()
    except ValueError:
        return -1
    return max(0, (datetime.date.today() - d).days)


def get_library_card(index, order=""):
    """One card of the library, wrapping round. Flat JSON. order="hunt" lists
    only started, unmastered games, closest to mastery first."""
    out = {"status": "ok", "count": 0, "index": 0, "timestamp": int(time.time())}
    user, key = _load_credentials()
    if not user:
        out["status"] = "no_credentials"
        return out
    games = _get_library(user, key)
    if games is None:
        out["status"] = "api_error"
        return out
    if order == "hunt":
        games = sorted([g for g in games if 0 < g["earned"] < g["total"]],
                       key=lambda g: (g["total"] - g["earned"], -g["earned"]))
    elif order == "mastered":
        games = [g for g in games if g["earned"] >= g["total"]]
    if not games:
        out["status"] = "empty"
        return out
    try:
        i = int(index) % len(games)
    except (TypeError, ValueError):
        i = 0
    g = games[i]
    out.update({
        "count": len(games), "index": i, "user": _ascii(user, 32),
        "g_id": g["gid"], "g_title": g["title"], "g_console": g["console"],
        "g_total": g["total"], "g_earned": g["earned"],
        "g_earned_hc": g["earned_hc"], "g_points": g["points"],
        "g_points_total": g["points_total"], "g_last": g["last"],
        "g_icon": g["icon"], "g_boxart": g["boxart"], "g_last_days": _days_ago(g["last"]),
        "g_left": g["total"] - g["earned"],
    })
    earned, locked = _get_earned(g["gid"], user, key) if g["total"] else ([], [])
    _warm_neighbours(games, i, user, key)
    # Up to four rows: two most recent earned, then still-to-earn picked at
    # random each time, so the card suggests something new on every visit.
    earned, todo = _take_pick(g["gid"], earned, locked)
    out["b_count"] = len(earned)
    for n, (_, title, badge) in enumerate(earned):
        out["b%d_title" % n] = title
        out["b%d_img" % n] = badge
    out["t_count"] = len(todo)
    for n, (title, desc, pts, badge) in enumerate(todo):
        out["t%d_title" % n] = title
        out["t%d_desc" % n] = desc
        out["t%d_pts" % n] = pts
        out["t%d_img" % n] = badge
    return out


# --- Launching a game from the library -------------------------------------------
# The MiSTer's games are indexed by Zaparoo, which also launches them. Its API
# only answers on the MiSTer itself, which is where this server runs. A card's
# game is found in that index by the No-Intro file names RetroAchievements
# lists for the game's supported dumps, then by title, always within the
# game's console, and the best match is handed to Zaparoo to launch.

import json
import urllib.parse

_ZAPAROO_API = "http://127.0.0.1:7497/api/v0.1"
_LAUNCH_CACHE = {}   # gid -> path, for this server run

# RA console name (lower case) -> Zaparoo system ids.
_RA_TO_ZAPAROO = {
    "genesis/mega drive": ["Genesis"], "nintendo 64": ["Nintendo64"],
    "snes/super famicom": ["SNES"], "game boy": ["Gameboy"],
    "game boy advance": ["GBA"], "game boy color": ["GameboyColor"],
    "nes/famicom": ["NES", "FDS"], "pc engine/turbografx-16": ["TurboGrafx16", "SuperGrafx"],
    "sega cd": ["MegaCD"], "32x": ["Sega32X"], "master system": ["MasterSystem"],
    "playstation": ["PSX"], "atari lynx": ["AtariLynx"],
    "neo geo pocket": ["NeoGeoPocketColor"], "game gear": ["GameGear"],
    "atari jaguar": ["Jaguar"], "atari jaguar cd": ["JaguarCD"],
    "virtual boy": ["VirtualBoy"], "atari 2600": ["Atari2600"],
    "atari 7800": ["Atari7800"], "atari 5200": ["Atari5200"],
    "saturn": ["Saturn"], "pc engine cd/turbografx-cd": ["TurboGrafx16CD"],
    "sg-1000": ["SG1000"], "colecovision": ["ColecoVision"],
    "intellivision": ["Intellivision"], "vectrex": ["Vectrex"],
    "wonderswan": ["WonderSwan", "WonderSwanColor"], "magnavox odyssey 2": ["Odyssey2"],
    "neo geo cd": ["NeoGeoCD"], "arduboy": ["Arduboy"], "msx": ["MSX"],
    "pokemon mini": ["PokemonMini"], "amstrad cpc": ["Amstrad"], "apple ii": ["AppleII"],
    "fairchild channel f": ["ChannelF"], "mega duck": ["MegaDuck"],
    "watara supervision": ["SuperVision"], "pc-fx": ["PCFX"],
    "3do interactive multiplayer": ["3DO"], "arcadia 2001": ["Arcadia"],
    "interton vc 4000": ["VC4000"], "arcade": ["Arcade", "NeoGeo", "NeoGeoMVS", "CPS1", "CPS2", "CPS3"],
}

# Zaparoo system id -> folders under games/ that hold it. Used when Zaparoo
# has not indexed a game (network shares mounted inside games/ often are not).
_SYSTEM_FOLDERS = {
    "Gameboy": ["GAMEBOY", "GBC"], "GameboyColor": ["GAMEBOY", "GBC"], "GBA": ["GBA"],
    "VirtualBoy": ["VirtualBoy"], "3DO": ["3DO"], "Nintendo64": ["N64"],
    "SNES": ["SNES"], "NES": ["NES"], "FDS": ["NES"], "Genesis": ["MegaDrive", "Genesis"],
    "MasterSystem": ["SMS"], "GameGear": ["GameGear", "SMS"], "SG1000": ["SG1000", "SMS"],
    "PSX": ["PSX"], "MegaCD": ["MegaCD"], "Saturn": ["Saturn"], "Sega32X": ["S32X"],
    "TurboGrafx16": ["TGFX16"], "SuperGrafx": ["TGFX16"], "TurboGrafx16CD": ["TGFX16-CD"],
    "Atari2600": ["Atari2600", "ATARI7800"], "Atari7800": ["ATARI7800"],
    "Atari5200": ["ATARI5200"], "AtariLynx": ["AtariLynx"], "Jaguar": ["Jaguar"],
    "NeoGeoPocketColor": ["NGP"], "WonderSwan": ["WonderSwan"],
    "WonderSwanColor": ["WonderSwan"], "ColecoVision": ["Coleco"],
    "Intellivision": ["Intellivision"], "Vectrex": ["Vectrex"], "Odyssey2": ["ODYSSEY2"],
    "ChannelF": ["ChannelF"], "MegaDuck": ["MegaDuck"], "SuperVision": ["SuperVision"],
    "PokemonMini": ["PokemonMini"], "Arduboy": ["Arduboy"], "MSX": ["MSX"],
}
_GAME_ROOTS = ["/media/fat/games"] + ["/media/usb%d/games" % i for i in range(8)]
_SKIP_EXTS = {".rom", ".sav", ".txt", ".pal", ".gbp", ".png", ".jpg", ".cfg", ".ini", ".xml", ".srm", ".state", ".ss"}
_FOLDER_TTL = 3600
_folder_cache = {}   # folder path -> (t, [file paths])


def _folder_files(systems):
    now = time.time()
    out = []
    for sysid in systems or []:
        for name in _SYSTEM_FOLDERS.get(sysid, []):
            for root in _GAME_ROOTS:
                top = os.path.join(root, name)
                if not os.path.isdir(top):
                    continue
                hit = _folder_cache.get(top)
                if not hit or now - hit[0] > _FOLDER_TTL:
                    files = []
                    for d, _, fs in os.walk(top):
                        for f in fs:
                            if os.path.splitext(f)[1].lower() not in _SKIP_EXTS:
                                files.append(os.path.join(d, f))
                    hit = (now, files)
                    _folder_cache[top] = hit
                out.extend(hit[1])
    return out


_ARTICLES_RE = re.compile(r'^(the|a|an)\s+|,\s*(the|a|an)(?=\s|$)', re.I)


def _zaparoo(method, params=None, timeout=20):
    body = {"jsonrpc": "2.0", "id": "sidecart", "method": method}
    if params is not None:
        body["params"] = params
    req = urllib.request.Request(_ZAPAROO_API, json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        out = json.loads(resp.read().decode('utf-8'))
    if "error" in out:
        raise RuntimeError(out["error"].get("message", "zaparoo error"))
    return out.get("result")


def _norm(s):
    """Comparable form of a game name: no tags, articles or punctuation."""
    s = os.path.splitext(s)[0] if re.search(r'\.[a-z0-9]{1,4}$', s, re.I) else s
    s = re.sub(r'\s*[\(\[][^\)\]]*[\)\]]', '', s)      # (USA) [!] ...
    s = s.replace('&', ' and ')
    s = _ARTICLES_RE.sub(' ', s)
    s = re.sub(r'[^a-z0-9]+', ' ', s.lower())
    return ' '.join(s.split())


def _tokens(s):
    return set(_norm(s).split())


def _queries(title, names):
    """Search strings for Zaparoo, best first. Its search is a substring match
    on the game name, so distinctive fragments find more than full titles."""
    qs = []
    for n in names[:3]:
        stem = re.sub(r'\s*[\(\[].*$', '', os.path.splitext(n)[0]).strip()
        if stem:
            qs.append(stem)
    t = re.sub(r'\s*~[^~]*~\s*', ' ', title).strip()    # ~Hack~ etc.
    qs.append(t)
    for part in re.split(r'\s*[:\-]\s+', t):              # "Zelda: Ocarina of Time"
        part = _ARTICLES_RE.sub(' ', part).strip()
        if len(part) >= 4:
            qs.append(part)
    seen, out = set(), []
    for q in qs:
        k = q.lower()
        if k not in seen:
            seen.add(k)
            out.append(q)
    return out[:6]


_BAD_DUMP_RE = re.compile(r"\((Beta|Proto|Sample|Demo|Pirate|Hack|Unl|Kiosk)[^)]*\)", re.I)


def _score(result, title, name_stems, region_hint):
    base = os.path.basename(result.get("path", ""))
    stem = re.sub(r"^\[[^\]]*\]\s*", "", os.path.splitext(base)[0])   # "[08.1] Name"
    if stem.lower() in name_stems:
        return 100                       # the exact dump RA lists
    a, b = _norm(stem), _norm(title)
    main = _norm(re.split(r"\s*:\s+", title)[0])
    if a and any(a == _norm(n) for n in name_stems):
        score = 90                       # same game as a listed dump, other tags
    elif a == b:
        score = 80
    elif a and a == main:
        score = 70                       # "Gargoyle's Quest" for "Gargoyle's Quest: ..."
    else:
        ta, tb = set(a.split()), set(b.split())
        if not ta or not tb:
            return 0
        score = int(70 * len(ta & tb) / len(ta | tb))
    if region_hint and region_hint in base:
        score += 5
    if _BAD_DUMP_RE.search(base):
        score -= 15                      # a sample or beta is a last resort
    return score


def _find_game(gid, user, key):
    with _lock:
        g = next((x for x in _library["games"] if x["gid"] == gid), None)
    if not g:
        return None, "unknown_game"
    if gid in _LAUNCH_CACHE and os.path.exists(_LAUNCH_CACHE[gid]):
        return _LAUNCH_CACHE[gid], "ok"

    hashes = _api_get("API_GetGameHashes.php", {"z": user, "y": key, "i": gid})
    names = [h.get("Name", "") for h in (hashes or {}).get("Results", [])
             if h.get("Name")]
    # Plain dumps first: patched and translated ones are listed too.
    names.sort(key=lambda n: (bool(re.search(r'\((Hack|Unl|Beta|Proto|[A-Z][a-z])\)|\(v\d|\[T', n)), len(n)))
    name_stems = {os.path.splitext(n)[0].lower() for n in names}
    systems = _RA_TO_ZAPAROO.get(g["console"].lower())
    region_hint = next((r for r in ("(Europe)", "(USA)", "(World)")
                        for n in names if r in n), "")

    best, best_score = None, 0
    for q in _queries(g["title"], names):
        params = {"query": q, "maxResults": 25}
        if systems:
            params["systems"] = systems
        try:
            res = _zaparoo("media.search", params) or {}
        except Exception as e:
            print(f"[Sidecart] zaparoo search failed: {e}")
            return None, "zaparoo_unavailable"
        for r in res.get("results", []):
            s = _score(r, g["title"], name_stems, region_hint)
            if s > best_score:
                best, best_score = r.get("path"), s
        if best_score >= 100:
            break
    if best_score < 100:
        # Not (exactly) in the Zaparoo index: look in the console folders.
        for p in _folder_files(systems):
            s = _score({"path": p}, g["title"], name_stems, region_hint)
            if s > best_score:
                best, best_score = p, s
    if not best or best_score < 60:
        return None, "not_found"
    _LAUNCH_CACHE[gid] = best
    print(f"[Sidecart] game {gid} '{g['title']}' -> {best} (score {best_score})")
    return best, "ok"


def launch_library_game(gid):
    """Finds RA game `gid` on the MiSTer and launches it. Flat JSON."""
    out = {"status": "ok", "timestamp": int(time.time())}
    user, key = _load_credentials()
    if not user:
        out["status"] = "no_credentials"
        return out
    try:
        gid = int(gid)
    except (TypeError, ValueError):
        out["status"] = "bad_request"
        return out
    path, status = _find_game(gid, user, key)
    if not path:
        out["status"] = status
        return out
    out["file"] = _ascii(os.path.basename(path), 96)
    try:
        _zaparoo("launch", {"text": path}, timeout=30)
    except Exception as e:
        print(f"[Sidecart] launch failed: {e}")
        out["status"] = "launch_failed"
    return out


def get_ra_image(path):
    """(bytes, None) for an RA image path, or (None, http_status)."""
    if not path or not _IMG_PATH_OK.match(path):
        return None, 400
    local = os.path.join(_IMG_DIR, path.strip('/').replace('/', '_'))
    try:
        with open(local, 'rb') as f:
            return f.read(), None
    except OSError:
        pass
    try:
        req = urllib.request.Request(_MEDIA_BASE + path,
                                     headers={'User-Agent': 'Sidecart'})
        with urllib.request.urlopen(req, timeout=15, context=_SSL_CTX) as resp:
            data = resp.read(_IMG_MAX + 1)
    except Exception as e:
        print(f"[Sidecart] image fetch failed ({path}): {e}")
        return None, 404
    if len(data) > _IMG_MAX or not data.startswith(b'\x89PNG'):
        return None, 404
    try:
        os.makedirs(_IMG_DIR, exist_ok=True)
        tmp = local + ".tmp"
        with open(tmp, 'wb') as f:
            f.write(data)
        os.replace(tmp, local)
    except OSError:
        pass   # serving still works without the cache
    return data, None


def get_ra_image_jpeg(path):
    """The same image as a JPEG (bytes, None), made once and kept next to the
    PNG: the tablet's chip decodes JPEG in hardware, PNG only in software.
    Falls back to the PNG itself when it cannot be converted."""
    data, err = get_ra_image(path)
    if data is None:
        return None, err
    local = os.path.join(_IMG_DIR, path.strip('/').replace('/', '_')) + ".jpg"
    try:
        with open(local, 'rb') as f:
            return f.read(), None
    except OSError:
        pass
    try:
        import sidecart_art as _art
        if not _art._load_libs():
            return data, None
        dec = _art._png_to_rgb(data)
        jpg = _art._rgb_to_jpeg(*dec) if dec else None
    except Exception as e:
        print(f"[Sidecart] jpeg convert failed ({path}): {e}")
        jpg = None
    if not jpg:
        return data, None
    try:
        tmp = local + ".tmp"
        with open(tmp, 'wb') as f:
            f.write(jpg)
        os.replace(tmp, local)
    except OSError:
        pass
    return jpg, None


# --- This week, for the weekly summary card ------------------------------------

def week_achievements():
    """(count, points, [titles]) earned in the last 7 days, or None."""
    user, key = _load_credentials()
    if not user:
        return None
    now = int(time.time())
    raw = _api_get("API_GetAchievementsEarnedBetween.php",
                   {"z": user, "y": key, "u": user, "f": now - 7 * 86400, "t": now})
    if not isinstance(raw, list):
        return None
    pts = sum(int(a.get("Points") or 0) for a in raw)
    return len(raw), pts, [_ascii(a.get("Title"), 40) for a in raw[:3]]

# Sidecart (based on MiSTer Monitor)
# Copyright (C) 2025-2026 chipster6502 and Sidecart contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
sidecart_mgl.py - Sidecart favourites in the MiSTer's own menu.

Each favourite becomes an .mgl shortcut in /media/fat/_Favourites, which the
MiSTer menu lists like a core: pick it and the game starts. An MGL names the
core (<rbf>) and how the core takes the file (<file type= index= delay=>).
type/index differ per core, so they are not guessed: calibrate() tries the
likely settings on a real game of each system (MiSTer_cmd "load_core x.mgl",
then checks that the game is running) and remembers what worked in
sidecart_mgl.json. Systems that were never confirmed get no shortcuts.

  sync()             rewrite /media/fat/_Favourites from the favourites list
  calibrate(system, path)   find the settings for one system with one game
  status()           what is confirmed, and how many shortcuts were written
"""

import json
import os
import re
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_STORE = os.path.join(_HERE, "sidecart_mgl.json")
_OUT = "/media/fat/_Favourites"
_CMD = "/dev/MiSTer_cmd"

# Zaparoo system id -> core path under /media/fat, and the settings to try,
# most likely first: (type, index, delay). "f" loads a file, "s" mounts a disc.
CORES = {
    "SNES":         ("_Console/SNES",       [("f", 0, 2), ("f", 1, 2)]),
    "NES":          ("_Console/NES",        [("f", 0, 2), ("f", 1, 2)]),
    "Genesis":      ("_Console/MegaDrive",  [("f", 0, 1), ("f", 1, 1)]),
    "MasterSystem": ("_Console/SMS",        [("f", 1, 1), ("f", 0, 1)]),
    "GameGear":     ("_Console/SMS",        [("f", 2, 1), ("f", 1, 1)]),
    "Gameboy":      ("_Console/Gameboy",    [("f", 1, 2), ("f", 0, 2)]),
    "GameboyColor": ("_Console/Gameboy",    [("f", 1, 2), ("f", 0, 2)]),
    "GBA":          ("_Console/GBA",        [("f", 0, 2), ("f", 1, 2)]),
    "Nintendo64":   ("_Console/N64",        [("f", 1, 1), ("f", 0, 1)]),
    "TurboGrafx16": ("_Console/TurboGrafx16", [("f", 0, 1), ("f", 1, 1)]),
    "PSX":          ("_Console/PSX",        [("s", 1, 1), ("s", 0, 1)]),
    "MegaCD":       ("_Console/MegaCD",     [("s", 0, 1), ("s", 1, 1)]),
    "Saturn":       ("_Console/Saturn",     [("s", 0, 1), ("s", 1, 1)]),
    "Atari2600":    ("_Console/Atari7800",  [("f", 1, 1), ("f", 0, 1)]),
    "Atari7800":    ("_Console/Atari7800",  [("f", 1, 1), ("f", 0, 1)]),
}


def _load():
    try:
        with open(_STORE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(d):
    with open(_STORE + ".part", "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1)
    os.replace(_STORE + ".part", _STORE)


def _mgl(rbf, ftype, index, delay, path):
    # Paths climb out of the core's folder to the root, as the MiSTer expects.
    rel = "../../../../.." + path if path.startswith("/") else path
    rel = rel.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")
    return ('<mistergamedescription>\n'
            '    <rbf>%s</rbf>\n'
            '    <file delay="%d" type="%s" index="%d" path="%s"/>\n'
            '</mistergamedescription>\n') % (rbf, delay, ftype, index, rel)


def _running_game():
    for p in ("/tmp/ACTIVEGAME", "/tmp/CURRENTPATH", "/tmp/FULLPATH"):
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                v = f.read().strip()
            if v:
                return v
        except OSError:
            pass
    return ""


def _launch(mgl_text):
    tmp = "/tmp/sidecart_test.mgl"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(mgl_text)
    with open(_CMD, "w") as f:
        f.write("load_core %s\n" % tmp)


def _back_to_menu():
    with open(_CMD, "w") as f:
        f.write("load_core /media/fat/menu.rbf\n")


def calibrate(system, path, wait=14):
    """Tries each likely setting for one system with a real game. Starts the
    game for a few seconds each time and goes back to the menu after."""
    if system not in CORES or not os.path.isfile(path):
        return {"status": "unknown_system_or_file", "system": system}
    rbf, tries = CORES[system]
    stem = re.sub(r"[^a-z0-9]", "", os.path.splitext(os.path.basename(path))[0].lower())[:20]
    result = {"status": "failed", "system": system, "tried": []}
    for ftype, index, delay in tries:
        _launch(_mgl(rbf, ftype, index, delay, path))
        ok = False
        t0 = time.time()
        while time.time() - t0 < wait:
            time.sleep(1)
            g = re.sub(r"[^a-z0-9]", "", _running_game().lower())
            if stem and stem[:12] in g:
                ok = True
                break
        result["tried"].append("%s%d:%s" % (ftype, index, "ok" if ok else "no"))
        _back_to_menu()
        time.sleep(4)
        if ok:
            d = _load()
            d[system] = {"type": ftype, "index": index, "delay": delay, "rbf": rbf,
                         "checked": int(time.time())}
            _save(d)
            result["status"] = "ok"
            result["setting"] = "%s%d" % (ftype, index)
            break
    return result


def _safe_name(name):
    n = re.sub(r'[\\/:*?"<>|]+', " ", name or "").strip()
    return re.sub(r"\s+", " ", n)[:80] or "Game"


def sync():
    """Rewrites /media/fat/_Favourites: one .mgl per favourite whose system is
    confirmed. Only files this function wrote are removed."""
    import sidecart_shelves as sh
    conf = _load()
    os.makedirs(_OUT, exist_ok=True)
    marker = os.path.join(_OUT, ".sidecart")
    mine = set()
    try:
        with open(marker, encoding="utf-8") as f:
            mine = set(json.load(f))
    except (OSError, ValueError):
        pass
    wanted, skipped = {}, 0
    for fav in sh._load_favs():
        sysid, path = fav.get("system", ""), fav.get("path", "")
        c = conf.get(sysid)
        if not c or not path:
            skipped += 1
            continue
        fname = _safe_name(fav.get("name") or os.path.splitext(os.path.basename(path))[0]) + ".mgl"
        wanted[fname] = _mgl(c["rbf"], c["type"], c["index"], c["delay"], path)
    for old in mine - set(wanted):
        try:
            os.remove(os.path.join(_OUT, old))
        except OSError:
            pass
    for fname, text in wanted.items():
        with open(os.path.join(_OUT, fname), "w", encoding="utf-8") as f:
            f.write(text)
    with open(marker, "w", encoding="utf-8") as f:
        json.dump(sorted(wanted), f)
    return {"status": "ok", "written": len(wanted), "skipped": skipped, "folder": _OUT}


def status():
    conf = _load()
    out = {"status": "ok", "confirmed": ",".join(sorted(conf)), "folder": _OUT}
    try:
        out["shortcuts"] = len([f for f in os.listdir(_OUT) if f.endswith(".mgl")])
    except OSError:
        out["shortcuts"] = 0
    return out

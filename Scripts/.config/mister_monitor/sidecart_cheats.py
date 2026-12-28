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
# sidecart_cheats.py — the MiSTer's own cheat codes for the running game
# =============================================================================
# Update All can fill /media/fat/cheats/<system>/ with one zip per game
# ("Super Mario Kart (USA) [CD80DB86].zip", from GameHacking.org). Each file
# in the zip is one code and its name says what it does. The MiSTer turns
# them on from its own menu (Cheats); this only lists them for the tablet.
# =============================================================================

import os
import re
import time
import unicodedata
import zipfile

_ROOT = "/media/fat/cheats"
_FOLDERS = {
    "SNES": ["SNES"], "NES": ["NES"], "N64": ["N64"], "Nintendo64": ["N64"],
    "Genesis": ["MegaDrive", "Genesis"], "MegaDrive": ["MegaDrive"], "MegaCD": ["MegaCD"],
    "SMS": ["SMS"], "GameGear": ["SMS", "GameGear"], "GAMEBOY": ["GameBoy"], "GameBoy": ["GameBoy"],
    "GBC": ["GameBoy"], "GBA": ["GBA"], "PSX": ["PSX"], "AtariLynx": ["AtariLynx"],
    "TGFX16": ["TGFX16", "PCE"], "TurboGrafx16": ["TGFX16", "PCE"],
}
_MAX = 40


def _alnum(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "", s)


def _bare(name):
    name = os.path.splitext(os.path.basename(name))[0]
    return re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", name).strip()


def _tags(name):
    return set(t.strip().lower() for g in re.findall(r"\(([^)]*)\)", name) for t in g.split(","))


def _find_zip(game_path):
    rel = game_path.replace("/media/fat/games/", "").split("/")
    folders = _FOLDERS.get(rel[0], [rel[0]]) if rel else []
    want = _alnum(_bare(game_path))
    wtags = _tags(os.path.basename(game_path))
    best, best_s = None, -1
    for fo in folders:
        d = os.path.join(_ROOT, fo)
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for n in names:
            if not n.lower().endswith(".zip") or _alnum(_bare(n)) != want:
                continue
            s = len(wtags & _tags(n))
            if s > best_s:
                best, best_s = os.path.join(d, n), s
    return best


def get_cheats(game_path):
    out = {"status": "ok", "timestamp": int(time.time()), "count": 0}
    if not game_path:
        out["status"] = "no_game"
        return out
    z = _find_zip(game_path)
    if not z:
        out["status"] = "none"
        return out
    try:
        with zipfile.ZipFile(z) as zf:
            names = [os.path.splitext(os.path.basename(i.filename))[0]
                     for i in zf.infolist() if not i.is_dir()]
    except (OSError, zipfile.BadZipFile):
        out["status"] = "unreadable"
        return out
    names = sorted(set(re.sub(r"(\s*\[[^\]]*\])+\s*$", "", n).strip() for n in names))
    out["count"] = min(len(names), _MAX)
    out["total"] = len(names)
    out["file"] = os.path.basename(z)
    for i, n in enumerate(names[:_MAX]):
        out["c%d" % i] = n[:80]
    return out

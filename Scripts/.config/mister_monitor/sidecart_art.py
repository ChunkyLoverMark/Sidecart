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
# sidecart_art.py — game pictures from the Save Point app's NAS folder
# =============================================================================
# The Save Point app shares the pictures it finds through the NAS, one flat
# folder in the games share:
#
#   <share>/SavePointArt/<SYSTEM>_<title>.webp     box front
#                         ..._d.webp                cartridge / disc
#                         ..._t.webp                title screen
#                         ..._s.webp                in-game screenshot
#
# <title> is the game's title in lower case, letters and digits only
# ("Super Mario Kart" -> SNES_supermariokart). Save Point's own mount script
# puts that share at /tmp/savepoint_nas on every boot; other places can be
# listed in SIDECART_ART_DIRS (colon-separated).
#
# The display cannot decode WebP, so each picture is converted to JPEG once,
# with libwebp (shipped next to this file in lib/, from Debian 11's libwebp6,
# BSD licence) and the MiSTer's own libturbojpeg, both through ctypes. The
# JPEGs are kept on the MiSTer's card.
#
#   find_art(system, game, kind)  -> path of a JPEG, or None
#   get_art(system, game, kind)   -> JPEG bytes, or None
#   kind: box | cart | title | snap | bg (the screenshot, for a backdrop)
# =============================================================================

import ctypes
import glob
import os
import re
import threading
import time
import unicodedata

try:
    from ra_status import _CACHE_DIR
except Exception:
    _CACHE_DIR = "/media/fat/Scripts/.config/mister_monitor/ra_cache"

_HERE    = os.path.dirname(os.path.abspath(__file__))
_JPG_DIR = os.path.join(_CACHE_DIR, "sidecart_art")
_LIST_TTL = 10 * 60
_KIND_SUFFIX = {"box": "", "cart": "_d", "title": "_t", "snap": "_s", "bg": "_s"}

# The display's system names -> Save Point's (Platform enum names), first
# one tried first.
_SYSTEMS = {
    'Nintendo NES/Famicom':            ['NES', 'FDS'],
    'Famicom Disk System':             ['FDS', 'NES'],
    'Super Nintendo/Super Famicom':    ['SNES', 'SATELLAVIEW'],
    'Satellaview':                     ['SATELLAVIEW', 'SNES'],
    'Nintendo 64':                     ['N64', 'N64DD'],
    'Nintendo Game Boy':               ['GB', 'GBC'],
    'Nintendo Super Game Boy':         ['GB', 'GBC'],
    'Nintendo Game Boy Color':         ['GBC', 'GB'],
    'Nintendo Game Boy Advance':       ['GBA'],
    'Nintendo Game Boy Advance 2P':    ['GBA'],
    'Nintendo Virtual Boy':            ['VIRTUALBOY'],
    'Nintendo Game & Watch':           ['GAMEWATCH'],
    'Sega Genesis/Mega Drive':         ['MEGADRIVE'],
    'Sega Genesis/Megadrive 32X':      ['MEGADRIVE'],
    'Paprium (Mega Drive)':            ['MEGADRIVE'],
    'Sega CD/Mega CD':                 ['SEGACD'],
    'Sega Mega-CD':                    ['SEGACD'],
    'Sega Master System':              ['SMS'],
    'Sega SG-1000':                    ['SMS'],
    'Sega Game Gear':                  ['GAMEGEAR'],
    'Sega Saturn':                     ['SATURN'],
    'Sony PlayStation':                ['PS1'],
    'TurboGrafx-16/PC Engine':         ['PCENGINE'],
    'PC Engine SuperGrafx':            ['PCENGINE'],
    'TurboGrafx-16/PC Engine CD-Rom':  ['PCECD', 'PCENGINE'],
    'Atari 2600':                      ['ATARI2600'],
    'Atari 7800':                      ['ATARI7800'],
    'Atari Lynx':                      ['LYNX'],
    'Atari Lynx (2P)':                 ['LYNX'],
    'Atari 8bit':                      ['ATARI8'],
    'Neo Geo':                         ['NEOGEO', 'ARCADE'],
    'Arcade':                          ['ARCADE', 'NEOGEO'],
    '3DO':                             ['THREEDO'],
    'Philips CD-i':                    ['CDI'],
}

_lock = threading.Lock()
_listing = {"t": 0, "dir": None, "names": frozenset()}


# ---------------------------------------------------------------------------
# Finding the folder and the picture
# ---------------------------------------------------------------------------

def _art_dirs():
    dirs = [d for d in os.environ.get("SIDECART_ART_DIRS", "").split(":") if d]
    dirs += ["/tmp/savepoint_nas/SavePointArt"]
    dirs += sorted(glob.glob("/media/fat/cifs/*/SavePointArt")) + sorted(glob.glob("/media/fat/cifs/SavePointArt"))
    dirs += sorted(glob.glob("/media/usb*/SavePointArt"))
    return dirs


def _names():
    """(folder, set of file names), listed at most every few minutes."""
    now = time.time()
    with _lock:
        if _listing["dir"] and now - _listing["t"] < _LIST_TTL:
            return _listing["dir"], _listing["names"]
    for d in _art_dirs():
        try:
            names = frozenset(n for n in os.listdir(d) if n.endswith(".webp"))
        except OSError:
            continue
        if names:
            with _lock:
                _listing.update(t=now, dir=d, names=names)
            return d, names
    with _lock:
        _listing.update(t=now, dir=None, names=frozenset())
    return None, frozenset()


def _alnum(s):
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "", s)


def _title_keys(game):
    """Save Point's possible keys for a ROM name, best first."""
    g = os.path.basename(game or "").strip()
    g = re.sub(r"\.(zip|7z|sfc|smc|nes|fds|gb|gbc|gba|vb|md|gen|smd|32x|bin|sms|sg|gg|n64|z64|v64|pce|sgx|"
               r"a26|a78|lnx|chd|cue|iso|mra|rom)$", "", g, flags=re.I)
    g = re.sub(r"^\[[^\]]*\]\s*", "", g)                       # "[08.1] " pack prefixes
    bare = re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", g).strip()  # no (USA) [!] tags
    keys = [_alnum(bare)]
    # "Legend of Zelda, The - ..." <-> "The Legend of Zelda - ..."
    m = re.match(r"^(.*?),\s*(The|A|An)\b(.*)$", bare, re.I)
    if m:
        keys.append(_alnum(m.group(2) + " " + m.group(1) + m.group(3)))
    m = re.match(r"^(The|A|An)\s+(.*)$", bare, re.I)
    if m:
        keys.append(_alnum(m.group(2)))
    keys.append(_alnum(g))                                    # arcade titles keep their brackets
    seen, out = set(), []
    for k in keys:
        if k and k not in seen:
            seen.add(k)
            out.append(k)
    return out


def _find_webp(system, game, kind):
    folder, names = _names()
    if not folder:
        return None
    suffix = _KIND_SUFFIX.get(kind)
    if suffix is None:
        return None
    for plat in _SYSTEMS.get(system, []):
        for key in _title_keys(game):
            name = ("%s_%s" % (plat, key))[:120] + suffix + ".webp"
            if name in names:
                return os.path.join(folder, name)
    return None


# ---------------------------------------------------------------------------
# WebP -> JPEG
# ---------------------------------------------------------------------------

_libs = {}


def _load_libs():
    if "ok" in _libs:
        return _libs["ok"]
    try:
        webp = None
        for p in (os.path.join(_HERE, "lib", "libwebp.so.6"), "libwebp.so.7", "libwebp.so.6", "libwebp.so"):
            try:
                webp = ctypes.CDLL(p)
                break
            except OSError:
                continue
        tj = ctypes.CDLL("libturbojpeg.so.0")
        if webp is None:
            raise OSError("libwebp not found")
        webp.WebPDecodeRGB.restype = ctypes.POINTER(ctypes.c_uint8)
        webp.WebPDecodeRGB.argtypes = [ctypes.c_char_p, ctypes.c_size_t,
                                       ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]
        webp.WebPFree.argtypes = [ctypes.c_void_p]
        tj.tjInitCompress.restype = ctypes.c_void_p
        tj.tjCompress2.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.POINTER(ctypes.POINTER(ctypes.c_uint8)),
                                   ctypes.POINTER(ctypes.c_ulong), ctypes.c_int, ctypes.c_int, ctypes.c_int]
        tj.tjFree.argtypes = [ctypes.c_void_p]
        tj.tjDestroy.argtypes = [ctypes.c_void_p]
        _libs.update(webp=webp, tj=tj, ok=True)
    except Exception as e:
        print("[sidecart_art] no WebP support: %s" % e)
        _libs["ok"] = False
    return _libs["ok"]


def _webp_to_jpeg(data):
    webp, tj = _libs["webp"], _libs["tj"]
    w, h = ctypes.c_int(), ctypes.c_int()
    px = webp.WebPDecodeRGB(data, len(data), ctypes.byref(w), ctypes.byref(h))
    if not px:
        return None
    try:
        handle = tj.tjInitCompress()
        out, size = ctypes.POINTER(ctypes.c_uint8)(), ctypes.c_ulong(0)
        # TJPF_RGB = 0, TJSAMP_420 = 2: baseline JPEG, which the display decodes.
        rc = tj.tjCompress2(handle, px, w.value, 0, h.value, 0, ctypes.byref(out), ctypes.byref(size), 2, 88, 0)
        jpg = ctypes.string_at(out, size.value) if rc == 0 else None
        if out:
            tj.tjFree(out)
        tj.tjDestroy(handle)
        return jpg
    finally:
        webp.WebPFree(px)


# ---------------------------------------------------------------------------
# Public
# ---------------------------------------------------------------------------

def find_art(system, game, kind):
    """Path of the JPEG for (system, game, kind), converting it the first
    time; None when Save Point has no such picture or WebP is unavailable."""
    src = _find_webp(system, game, kind)
    if not src or not _load_libs():
        return None
    os.makedirs(_JPG_DIR, exist_ok=True)
    out = os.path.join(_JPG_DIR, os.path.basename(src)[:-5] + ".jpg")
    try:
        if os.path.exists(out) and os.path.getmtime(out) >= os.path.getmtime(src):
            return out
        with open(src, "rb") as f:
            jpg = _webp_to_jpeg(f.read())
        if not jpg:
            return None
        with open(out + ".part", "wb") as f:
            f.write(jpg)
        os.replace(out + ".part", out)
        return out
    except OSError as e:
        print("[sidecart_art] %s: %s" % (src, e))
        return None


def get_art(system, game, kind):
    p = find_art(system, game, kind)
    if not p:
        return None
    with open(p, "rb") as f:
        return f.read()


def art_status():
    folder, names = _names()
    return {"folder": folder or "", "pictures": len(names), "webp": bool(_load_libs())}

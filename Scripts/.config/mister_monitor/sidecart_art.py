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
# Region (PAL / NTSC / Japan): the NAS keeps one picture per game, whatever
# region Save Point found. When a region is wanted, the box, title screen and
# screenshot come first from the libretro thumbnails collection
# (thumbnails.libretro.com), which keeps each region's release apart:
# "Super Mario Kart (Europe).png", "(USA)", "(Japan)". Those PNGs become
# JPEGs through the MiSTer's own libpng. The choice is kept in
# sidecart_settings.json: auto (the region of the game file being played),
# pal, ntsc or japan.
#
#   find_art(system, game, kind)  -> path of a JPEG, or None
#   find_regional(system, game, kind) -> libretro JPEG for the wanted region, or None
#   get_art(system, game, kind)   -> JPEG bytes, or None
#   get_region() / set_region(r)  -> the saved choice
#   kind: box | cart | title | snap | bg (the screenshot, for a backdrop)
# =============================================================================

import ctypes
import json
import urllib.parse
import urllib.request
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
    g = re.sub(r"[\s_\-]*\bMSU[\s_\-]?1?\b", "", g, flags=re.I).strip()   # MSU-1 versions: the base game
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
# Region choice
# ---------------------------------------------------------------------------

_SETTINGS = os.path.join(_HERE, "sidecart_settings.json")
REGIONS = ("auto", "pal", "ntsc", "japan")


def _settings():
    try:
        with open(_SETTINGS, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def get_region():
    r = _settings().get("art_region", "auto")
    return r if r in REGIONS else "auto"


def set_region(r):
    r = (r or "").lower()
    if r not in REGIONS:
        return False
    s = _settings()
    s["art_region"] = r
    with open(_SETTINGS + ".part", "w", encoding="utf-8") as f:
        json.dump(s, f)
    os.replace(_SETTINGS + ".part", _SETTINGS)
    return True


_PAL_WORDS = ("europe", "uk", "germany", "france", "spain", "italy", "australia", "netherlands",
              "sweden", "scandinavia", "denmark", "norway", "finland", "portugal", "greece")
_NTSC_WORDS = ("usa", "canada", "brazil")


def _tag_regions(name):
    """Regions named in a No-Intro style name's tags: a set of pal/ntsc/japan/world."""
    out = set()
    for tag in re.findall(r"\(([^)]*)\)", name or ""):
        for w in [p.strip().lower() for p in tag.split(",")]:
            if w in _PAL_WORDS:
                out.add("pal")
            elif w in _NTSC_WORDS:
                out.add("ntsc")
            elif w == "japan":
                out.add("japan")
            elif w == "world":
                out.add("world")
    return out


def _game_key(game):
    return re.sub(r"[^a-z0-9]+", "", os.path.splitext(os.path.basename(game or ""))[0].lower())[:80]


def get_game_region(game):
    """This game's own box art region ("" = follows the main setting)."""
    r = (_settings().get("region_overrides") or {}).get(_game_key(game), "")
    return r if r in ("pal", "ntsc", "japan") else ""


def set_game_region(game, r):
    """pal / ntsc / japan for this game only; anything else clears it."""
    key = _game_key(game)
    if not key:
        return False
    s = _settings()
    ov = s.get("region_overrides") or {}
    r = (r or "").lower()
    if r in ("pal", "ntsc", "japan"):
        ov[key] = r
    else:
        ov.pop(key, None)
    s["region_overrides"] = ov
    with open(_SETTINGS + ".part", "w", encoding="utf-8") as f:
        json.dump(s, f)
    os.replace(_SETTINGS + ".part", _SETTINGS)
    return True


def wanted_region(game):
    """pal / ntsc / japan for this game, or None for no preference."""
    own = get_game_region(game)
    if own:
        return own
    r = get_region()
    if r != "auto":
        return r
    tags = _tag_regions(os.path.basename(game or ""))
    for w in ("pal", "ntsc", "japan"):
        if tags == {w}:
            return w
    # (USA, Europe), (World) or no tag: no single answer, so none.
    return None


# ---------------------------------------------------------------------------
# libretro thumbnails
# ---------------------------------------------------------------------------

_LR_BASE = "https://thumbnails.libretro.com/"
_LR_DIR = os.path.join(_CACHE_DIR, "sidecart_lr")
_LR_TTL = 7 * 24 * 3600
_LR_TYPE = {"box": "Named_Boxarts", "title": "Named_Titles", "snap": "Named_Snaps"}
_LR_SYSTEMS = {
    'NES': 'Nintendo - Nintendo Entertainment System',
    'FDS': 'Nintendo - Family Computer Disk System',
    'SNES': 'Nintendo - Super Nintendo Entertainment System',
    'SATELLAVIEW': 'Nintendo - Satellaview',
    'N64': 'Nintendo - Nintendo 64',
    'GB': 'Nintendo - Game Boy',
    'GBC': 'Nintendo - Game Boy Color',
    'GBA': 'Nintendo - Game Boy Advance',
    'VIRTUALBOY': 'Nintendo - Virtual Boy',
    'MEGADRIVE': 'Sega - Mega Drive - Genesis',
    'SEGACD': 'Sega - Mega-CD - Sega CD',
    'SMS': 'Sega - Master System - Mark III',
    'GAMEGEAR': 'Sega - Game Gear',
    'SATURN': 'Sega - Saturn',
    'PS1': 'Sony - PlayStation',
    'PCENGINE': 'NEC - PC Engine - TurboGrafx 16',
    'PCECD': 'NEC - PC Engine CD - TurboGrafx-CD',
    'ATARI2600': 'Atari - 2600',
    'ATARI7800': 'Atari - 7800',
    'LYNX': 'Atari - Lynx',
    'NEOGEO': 'SNK - Neo Geo',
    'THREEDO': 'The 3DO Company - 3DO',
    'CDI': 'Philips - CD-i',
}
_SYSTEM_EXTRA = {'Sega SG-1000': ['Sega - SG-1000'], 'Sega Genesis/Megadrive 32X': ['Sega - 32X'],
                 'PC Engine SuperGrafx': ['NEC - PC Engine SuperGrafx']}
_lr_lists = {}
_BAD_TAGS = re.compile(r"\((beta|proto|demo|sample|pirate|unl|hack|aftermarket|virtual console|"
                       r"switch online|arcade|kiosk|competition|program|debug)[^)]*\)", re.I)


def _lr_list(sysdir, typ):
    """{title key: [file names]} for one libretro folder, cached a week."""
    key = (sysdir, typ)
    now = time.time()
    with _lock:
        hit = _lr_lists.get(key)
        if hit and now - hit[0] < _LR_TTL:
            return hit[1]
    os.makedirs(_LR_DIR, exist_ok=True)
    path = os.path.join(_LR_DIR, re.sub(r"[^A-Za-z0-9]+", "_", sysdir + "_" + typ) + ".txt")
    names = None
    if os.path.exists(path) and now - os.path.getmtime(path) < _LR_TTL:
        with open(path, encoding="utf-8") as f:
            names = f.read().split("\n")
    if names is None:
        try:
            url = _LR_BASE + urllib.parse.quote(sysdir) + "/" + typ + "/"
            req = urllib.request.Request(url, headers={"User-Agent": "Sidecart"})
            html = urllib.request.urlopen(req, timeout=20).read().decode("utf-8", "replace")
            names = [urllib.parse.unquote(h) for h in re.findall(r'href="([^"?/]+\.png)"', html)]
            with open(path + ".part", "w", encoding="utf-8") as f:
                f.write("\n".join(names))
            os.replace(path + ".part", path)
        except Exception as e:
            print("[sidecart_art] libretro list %s/%s: %s" % (sysdir, typ, e))
            if os.path.exists(path):          # stale beats nothing
                with open(path, encoding="utf-8") as f:
                    names = f.read().split("\n")
            else:
                return {}
    index = {}
    for n in names:
        if not n.endswith(".png"):
            continue
        bare = re.sub(r"\s*\([^)]*\)", "", n[:-4]).strip()
        for k in _title_keys(bare)[:2]:
            index.setdefault(k, []).append(n)
    with _lock:
        _lr_lists[key] = (now, index)
    return index


def _lr_score(name, region):
    if _BAD_TAGS.search(name):
        return -1
    tags = _tag_regions(name)
    if tags == {region}:
        s = 100
    elif region in tags:
        s = 80
    elif "world" in tags:
        s = 60
    else:
        return -1
    s -= 2 * name.count("(")                   # plainest release first
    if re.search(r"\(Rev", name, re.I):
        s -= 1
    return s


def _lr_find(system, game, kind, region):
    typ = _LR_TYPE.get(kind)
    if not typ:
        return None
    dirs = _SYSTEM_EXTRA.get(system, []) + [_LR_SYSTEMS[p] for p in _SYSTEMS.get(system, []) if p in _LR_SYSTEMS]
    keys = _title_keys(game)[:3]
    for d in dict.fromkeys(dirs):
        index = _lr_list(d, typ)
        best, best_s = None, -1
        for k in keys:
            for n in index.get(k, []):
                sc = _lr_score(n, region)
                if sc > best_s:
                    best, best_s = n, sc
            if best:
                break
        if best:
            return d, typ, best
    return None


class _PngImage(ctypes.Structure):
    _fields_ = [("opaque", ctypes.c_void_p), ("version", ctypes.c_uint32), ("width", ctypes.c_uint32),
                ("height", ctypes.c_uint32), ("format", ctypes.c_uint32), ("flags", ctypes.c_uint32),
                ("colormap_entries", ctypes.c_uint32), ("warning_or_error", ctypes.c_uint32),
                ("message", ctypes.c_char * 64)]


def _png_to_rgb(data):
    """(rgb buffer, width, height) through libpng's simplified API."""
    png = _libs.get("png")
    if png is None:
        png = ctypes.CDLL("libpng16.so.16")
        png.png_image_begin_read_from_memory.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
        png.png_image_finish_read.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                              ctypes.c_int32, ctypes.c_void_p]
        png.png_image_free.argtypes = [ctypes.c_void_p]
        _libs["png"] = png
    img = _PngImage()
    img.version = 1                                      # PNG_IMAGE_VERSION
    buf = ctypes.create_string_buffer(data, len(data))
    if not png.png_image_begin_read_from_memory(ctypes.byref(img), buf, len(data)):
        return None
    img.format = 2                                       # PNG_FORMAT_RGB
    w, h = img.width, img.height
    out = ctypes.create_string_buffer(w * h * 3)
    bg = (ctypes.c_uint16 * 4)(0, 0, 0, 0)               # png_color: transparency -> black
    if not png.png_image_finish_read(ctypes.byref(img), bg, out, 0, None):
        png.png_image_free(ctypes.byref(img))
        return None
    return out, w, h


def _rgb_to_jpeg(px, w, h):
    tj = _libs["tj"]
    handle = tj.tjInitCompress()
    out, size = ctypes.POINTER(ctypes.c_uint8)(), ctypes.c_ulong(0)
    rc = tj.tjCompress2(handle, px, w, 0, h, 0, ctypes.byref(out), ctypes.byref(size), 2, 88, 0)
    jpg = ctypes.string_at(out, size.value) if rc == 0 else None
    if out:
        tj.tjFree(out)
    tj.tjDestroy(handle)
    return jpg


def find_regional(system, game, kind, region=None):
    """libretro's picture of this game for the wanted region (or the region
    given), as a JPEG path; None when libretro has none for it."""
    region = region or wanted_region(game)
    if not region or kind not in _LR_TYPE or not _load_libs():
        return None
    hit = _lr_find(system, game, kind, region)
    if not hit:
        return None
    d, typ, name = hit
    out_dir = os.path.join(_JPG_DIR, "lr")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, re.sub(r"[^A-Za-z0-9]+", "_", "%s_%s_%s" % (d, typ, name[:-4]))[:180] + ".jpg")
    if os.path.exists(out):
        return out
    miss = out + ".none"
    if os.path.exists(miss) and time.time() - os.path.getmtime(miss) < _LR_TTL:
        return None
    try:
        # GitHub holds every file; the thumbnails site lists a few it no longer serves.
        urls = ["https://raw.githubusercontent.com/libretro-thumbnails/%s/master/%s/%s"
                % (d.replace(" ", "_"), typ, urllib.parse.quote(name)),
                _LR_BASE + urllib.parse.quote(d) + "/" + typ + "/" + urllib.parse.quote(name)]
        data, err = None, None
        for url in urls:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Sidecart"})
                data = urllib.request.urlopen(req, timeout=20).read()
                break
            except Exception as e:
                err = e
        if data is None:
            raise err
        dec = _png_to_rgb(data)
        jpg = _rgb_to_jpeg(*dec) if dec else None
        if not jpg:
            raise ValueError("could not convert")
        with open(out + ".part", "wb") as f:
            f.write(jpg)
        os.replace(out + ".part", out)
        print("[sidecart_art] libretro %s -> %s" % (name, os.path.basename(out)))
        return out
    except Exception as e:
        print("[sidecart_art] libretro %s: %s" % (name, e))
        open(miss, "w").close()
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
    time; None when Save Point has no such picture or WebP is unavailable.
    With a region wanted, libretro's regional picture comes first."""
    try:
        reg = find_regional(system, game, kind)
    except Exception as e:
        print("[sidecart_art] regional %s: %s" % (game, e))
        reg = None
    if reg:
        return reg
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
    return {"folder": folder or "", "pictures": len(names), "webp": bool(_load_libs()),
            "region": get_region()}

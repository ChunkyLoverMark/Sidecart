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
# sidecart_manual.py — game manuals and guides for the game screen's tabs
# =============================================================================
# Where they come from, first match wins:
#   1. PDFs already on the MiSTer: /media/fat/docs/<system>/... (Update All's
#      "Manuals" databases put them there) and the same folder on USB drives.
#      Anything the user drops in there is found the same way.
#   2. The manuals database itself (github.com/ajgowans/manualsdb-<system>):
#      its index is fetched and, for the game being shown, just that one PDF
#      is downloaded from its Internet Archive link into the very path the
#      Downloader would use. Nothing else is fetched, so there is no
#      gigabyte-sized download of every manual.
#
# The display cannot render PDF. Scanned manuals are one JPEG per page, so a
# page is served as the JPEG it already holds (unwrapped from Flate when it is
# double-encoded). No PDF library is needed on the MiSTer.
#
#   /sidecart/manual/info?core=&game=&kind=manual|guide[&d=N]
#       flat JSON: status, docs (count), d (chosen), title, kind, pages,
#       and d<n>_title / d<n>_kind for each document found.
#   /sidecart/manual/page?core=&game=&kind=&d=N&p=P    the page as JPEG
#
# "manual" is the game's own booklet. "guide" is everything the database
# files under a ![Kind] prefix (Hintbook, Map, Playbook, Chart...), any PDF
# the user put in a "Guides" folder, and then up to three strategy guides
# from the Internet Archive's "strategyguides" collection (see below).
# =============================================================================

import io
import json
import os
import re
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
import zipfile
import zlib

try:
    from ra_status import _SSL_CTX, _CACHE_DIR
except Exception:          # still usable without the RA module
    import ssl
    _SSL_CTX = ssl.create_default_context()
    _CACHE_DIR = "/media/fat/Scripts/.config/mister_monitor/ra_cache"

_DB_DIR     = os.path.join(_CACHE_DIR, "sidecart_manuals")
_DB_TTL     = 7 * 24 * 3600
_ROOTS      = ["/media/fat"] + ["/media/usb%d" % i for i in range(8)]
_PDF_MAX    = 200 * 1024 * 1024
_UA         = "Sidecart (MiSTer)"

# Friendly system name (what the display shows) -> manuals database names.
_SYSTEM_DBS = {
    'Nintendo NES/Famicom':            ['nes'],
    'Famicom Disk System':             ['fds'],
    'Super Nintendo/Super Famicom':    ['snes'],
    'Satellaview':                     ['snes'],
    'Nintendo 64':                     ['n64'],
    'Nintendo Game Boy':               ['gameboy'],
    'Nintendo Super Game Boy':         ['gameboy'],
    'Nintendo Game Boy Color':         ['gbc', 'gameboy'],
    'Nintendo Game Boy Advance':       ['gba'],
    'Nintendo Game Boy Advance 2P':    ['gba'],
    'Nintendo Virtual Boy':            ['virtualboy'],
    'Nintendo Game & Watch':           ['gameandwatch'],
    'Sega Genesis/Mega Drive':         ['megadrive'],
    'Sega Genesis/Megadrive 32X':      ['sega32x'],
    'Sega CD/Mega CD':                 ['segacd'],
    'Sega Mega-CD':                    ['segacd'],
    'Sega Master System':              ['sms'],
    'Sega Game Gear':                  ['gamegear'],
    'Sega SG-1000':                    ['segasg1000'],
    'Sega Saturn':                     ['segasaturn'],
    'Sony PlayStation':                ['psx'],
    'TurboGrafx-16/PC Engine':         ['turbografx16'],
    'PC Engine SuperGrafx':            ['turbografx16'],
    'TurboGrafx-16/PC Engine CD-Rom':  ['turbografxcd'],
    'Atari 2600':                      ['atari2600'],
    'Atari 5200':                      ['atari5200'],
    'Atari 7800':                      ['atari7800'],
    'Atari Lynx':                      ['atarilynx'],
    'Atari Lynx (2P)':                 ['atarilynx'],
    'ColecoVision':                    ['colecovision'],
    'Intellivision':                   ['intellivision'],
    'Vectrex':                         ['vectrex'],
    'Odyssey2':                        ['odyssey2'],
    'Neo Geo':                         ['neogeoaes'],
    'Neo Geo CD':                      ['neogeocd'],
    'Neo Geo Pocket':                  ['ngp'],
    'Neo Geo Pocket Color':            ['ngpc'],
    'WonderSwan Color':                ['wonderswanc'],
    'Atari Jaguar':                    ['jaguar'],
    'Philips CD-i':                    ['cdi'],
    'Fairchild Channel F':             ['channelf'],
    'Bally Astrocade':                 ['ballyastrocade'],
    'Pokemon Mini':                    ['pokemonmini'],
}

_lock = threading.Lock()
_db_mem = {}        # slug -> (t, [entries])
_pdf_mem = {}       # path -> (mtime, [page refs])
_doc_cache = {}     # (core, game, kind) -> (t, [docs])


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------

_KIND_RE = re.compile(r'^!\[([^\]]+)\]\s*')


def _norm(s):
    """Comparable form of a title: no tags, no articles, no punctuation."""
    s = unicodedata.normalize('NFKD', s).encode('ascii', 'ignore').decode()
    s = _KIND_RE.sub('', s)
    s = re.sub(r'^\[[^\]]*\]\s*', '', s)             # "[08.1] " pack prefixes
    s = re.sub(r'[\s_\-]*\bMSU[\s_\-]?1?\b', ' ', s, flags=re.I)   # MSU-1 versions: the base game
    s = re.sub(r'\([^)]*\)|\[[^\]]*\]', ' ', s)      # (USA) [!] ...
    s = s.lower().replace('&', ' and ')
    s = re.sub(r'\bthe\b|\ba\b|\ban\b', ' ', s)
    return re.sub(r'[^a-z0-9]+', '', s)


def _main(s):
    """The part before a subtitle: "Zelda - A Link to the Past" -> "Zelda"."""
    s = _KIND_RE.sub('', s)
    s = re.sub(r'\([^)]*\)|\[[^\]]*\]', ' ', s)
    return _norm(re.split(r'\s+-\s+|:\s', s, 1)[0])


def _tokens(s):
    s = unicodedata.normalize('NFKD', _KIND_RE.sub('', s)).encode('ascii', 'ignore').decode()
    s = re.sub(r'\([^)]*\)|\[[^\]]*\]', ' ', s).lower()
    return {t for t in re.findall(r'[a-z0-9]+', s) if t not in ('the', 'a', 'an', 'of')}


def _score(game, title):
    g, t = _norm(game), _norm(title)
    if not g or not t:
        return 0
    if g == t:
        return 100
    gm, tm = _main(game), _main(title)
    if gm and gm == t:
        return 85            # the ROM has a subtitle the manual leaves out
    if tm and tm == g:
        return 80
    gt, tt = _tokens(game), _tokens(title)
    if gt and tt:
        overlap = len(gt & tt) / max(len(gt), len(tt))
        if overlap >= 0.75:
            return int(overlap * 75)
    return 0


def _ascii(s, maxlen=80):
    s = unicodedata.normalize('NFKD', s or '').encode('ascii', 'ignore').decode()
    s = s.replace('"', "'").replace('\\', '/')
    return s[:maxlen]


def _doc_kind(path):
    name = os.path.basename(path)
    m = _KIND_RE.match(name)
    if m:
        return 'guide', m.group(1)
    if re.search(r'/(guides?|hint ?books?|walkthroughs?|strategy)/', path, re.I):
        return 'guide', 'Guide'
    return 'manual', 'Manual'


def _doc_title(path):
    name = os.path.splitext(os.path.basename(path))[0]
    return _KIND_RE.sub('', name).strip()


# ---------------------------------------------------------------------------
# The manuals database index
# ---------------------------------------------------------------------------

def _fetch(url, timeout=30, limit=None):
    req = urllib.request.Request(url, headers={'User-Agent': _UA})
    with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CTX) as r:
        return r.read(limit) if limit else r.read()


def _db_entries(slug):
    """[(relpath, url, size)] from manualsdb-<slug>, cached for a week."""
    now = time.time()
    with _lock:
        hit = _db_mem.get(slug)
        if hit and now - hit[0] < _DB_TTL:
            return hit[1]
    os.makedirs(_DB_DIR, exist_ok=True)
    cache = os.path.join(_DB_DIR, slug + '.json')
    data = None
    try:
        if not os.path.exists(cache) or now - os.path.getmtime(cache) > _DB_TTL:
            raw = _fetch('https://raw.githubusercontent.com/ajgowans/manualsdb-%s/db/db.json.zip' % slug)
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                data = json.loads(z.read(z.namelist()[0]))
            entries = [(p.lstrip('|'), f.get('url', ''), f.get('size', 0))
                       for p, f in data.get('files', {}).items() if p.lower().endswith('.pdf')]
            with open(cache + '.tmp', 'w') as fh:
                json.dump(entries, fh)
            os.replace(cache + '.tmp', cache)
    except Exception as e:
        print('[sidecart_manual] index %s: %s' % (slug, e))
    try:
        with open(cache) as fh:
            entries = [tuple(x) for x in json.load(fh)]
    except Exception:
        entries = []
    with _lock:
        _db_mem[slug] = (now, entries)
    return entries


# The Save Point app's manuals on the NAS ("<share>/SavePointManuals/SNES/...",
# the same layout as docs/), through Save Point's own mount of the share.
_SP_MANUALS = ['/tmp/savepoint_nas/SavePointManuals']


def _local_pdfs(folders):
    out = []
    bases = [os.path.join(root, 'docs') for root in _ROOTS] + _SP_MANUALS
    for docs in bases:
        for folder in folders:
            base = os.path.join(docs, folder)
            if not os.path.isdir(base):
                continue
            for dp, _dn, fn in os.walk(base):
                for f in fn:
                    if f.lower().endswith('.pdf'):
                        out.append(os.path.join(dp, f))
    return out


# ---------------------------------------------------------------------------
# Finding the documents for a game
# ---------------------------------------------------------------------------

def _find_docs(core, game, kind):
    key = (core, game, kind)
    now = time.time()
    with _lock:
        hit = _doc_cache.get(key)
        if hit and now - hit[0] < 600:
            return hit[1]
    slugs = _SYSTEM_DBS.get(core, [])
    folders = set()
    remote = []
    for slug in slugs:
        for rel, url, size in _db_entries(slug):
            parts = rel.split('/')
            if len(parts) >= 2 and parts[0] == 'docs':
                folders.add(parts[1])
            remote.append((rel, url, size))
    found = {}   # target path -> (score, url)
    for path in _local_pdfs(sorted(folders)):
        k, _ = _doc_kind(path)
        if k != kind:
            continue
        sc = _score(game, _doc_title(path))
        if sc >= 60:
            found[path] = (sc + 1, '')          # a file already here wins a tie
    for rel, url, size in remote:
        k, _ = _doc_kind('/' + rel)
        if k != kind or not url or size > _PDF_MAX:
            continue
        sc = _score(game, _doc_title(rel))
        if sc < 60:
            continue
        target = os.path.join('/media/fat', rel)
        if target not in found:
            found[target] = (sc, url)
    if found:
        best = max(sc for sc, _ in found.values())
        # Keep the best match and anything as good (a game's map and its
        # hint book are both "guide"); drop weaker near-misses.
        docs = [(p, u) for p, (sc, u) in found.items() if sc >= best - 5]
        docs.sort(key=lambda d: (_doc_kind(d[0])[1] != 'Manual', _doc_title(d[0]).lower(),
                                 os.path.basename(d[0])))
    else:
        docs = []
    if kind == 'guide':
        docs += _ia_guides(core, game)
    elif kind == 'manual' and not docs:
        docs += _ia_manual_cached(core, game)
    with _lock:
        _doc_cache[key] = (now, docs)
    return docs


def _ensure_local(path, url):
    if os.path.exists(path):
        return True
    if not url:
        return False
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        data = _fetch(url, timeout=90, limit=_PDF_MAX + 1)
        if not data.startswith(b'%PDF') or len(data) > _PDF_MAX:
            return False
        with open(path + '.part', 'wb') as fh:
            fh.write(data)
        os.replace(path + '.part', path)
        print('[sidecart_manual] downloaded %s (%d bytes)' % (path, len(data)))
        return True
    except Exception as e:
        print('[sidecart_manual] download %s: %s' % (path, e))
        return False


# ---------------------------------------------------------------------------
# PDF: the JPEG on each page, without a PDF library
# ---------------------------------------------------------------------------

_OBJ_RE = re.compile(rb'(\d+)\s+(\d+)\s+obj\b')
_REF_RE = re.compile(rb'(\d+)\s+\d+\s+R')


def _skip_ws(b, i):
    while i < len(b) and b[i] in b' \t\r\n\x0c\x00':
        i += 1
    return i


def _balanced(b, i, open_, close):
    depth, j = 0, i
    while j < len(b):
        if b.startswith(open_, j):
            depth += 1
            j += len(open_)
        elif b.startswith(close, j):
            depth -= 1
            j += len(close)
            if depth == 0:
                return b[i:j], j
        else:
            j += 1
    return b[i:], len(b)


def _value(d, key):
    """The raw value of /key in dictionary text d (bytes), or None."""
    for m in re.finditer(rb'/' + key + rb'(?=[\s/<\[\(\d])', d):
        i = _skip_ws(d, m.end())
        if d.startswith(b'<<', i):
            return _balanced(d, i, b'<<', b'>>')[0]
        if d.startswith(b'[', i):
            return _balanced(d, i, b'[', b']')[0]
        r = re.match(rb'\d+\s+\d+\s+R', d[i:])
        if r:
            return r.group(0)
        t = re.match(rb'/?[^\s/<>\[\]\(\)]+', d[i:])
        return t.group(0) if t else None
    return None


class _Pdf:
    def __init__(self, data):
        self.b = data
        self.objs = {}      # num -> (dict bytes, stream start or -1, stream end)
        self._scan()

    def _scan(self):
        b, i = self.b, 0
        while True:
            m = _OBJ_RE.search(b, i)
            if not m:
                break
            num = int(m.group(1))
            j = _skip_ws(b, m.end())
            if b.startswith(b'<<', j):
                d, k = _balanced(b, j, b'<<', b'>>')
            else:
                end = b.find(b'endobj', j)
                d, k = b[j:end if end > 0 else j], (end if end > 0 else j)
            k2 = _skip_ws(b, k)
            if b.startswith(b'stream', k2):
                s = k2 + 6
                if b.startswith(b'\r\n', s):
                    s += 2
                elif b[s:s + 1] in (b'\n', b'\r'):
                    s += 1
                length = self._length(d)
                e = s + length if length is not None and b.startswith(b'endstream', _skip_ws(b, s + length)) \
                    else b.find(b'endstream', s)
                if e < 0:
                    break
                self.objs[num] = (d, s, e)
                i = e + 9
            else:
                self.objs.setdefault(num, (d, -1, -1))
                i = k if k > m.end() else m.end()
        # Objects packed inside object streams (pages, resources...).
        for num, (d, s, e) in list(self.objs.items()):
            if s < 0 or b'/ObjStm' not in d:
                continue
            try:
                raw = self._decode(d, self.b[s:e])
                n = int(_value(d, b'N'))
                first = int(_value(d, b'First'))
                head = raw[:first].split()
                for k in range(n):
                    onum, off = int(head[2 * k]), int(head[2 * k + 1])
                    nxt = int(head[2 * k + 3]) if k + 1 < n else len(raw) - first
                    body = raw[first + off:first + nxt].strip()
                    if onum not in self.objs:
                        self.objs[onum] = (body, -1, -1)
            except Exception:
                pass

    def _length(self, d):
        v = _value(d, b'Length')
        if v is None:
            return None
        r = _REF_RE.match(v)
        if r:
            o = self.objs.get(int(r.group(1)))
            if o is None:
                # Not scanned yet: read it in place.
                m = re.search(rb'\b' + r.group(1) + rb'\s+0\s+obj\s+(\d+)', self.b)
                return int(m.group(1)) if m else None
            try:
                return int(o[0].strip())
            except Exception:
                return None
        try:
            return int(v)
        except Exception:
            return None

    def _decode(self, d, raw):
        f = _value(d, b'Filter') or b''
        if b'FlateDecode' in f:
            raw = zlib.decompress(raw)
        return raw

    def resolve(self, v):
        if v is None:
            return None
        r = _REF_RE.match(v.strip())
        if r:
            o = self.objs.get(int(r.group(1)))
            return o[0] if o else None
        return v

    def root(self):
        m = None
        for mm in re.finditer(rb'/Root\s+(\d+)\s+\d+\s+R', self.b):
            m = mm                                   # last trailer wins
        if m:
            return self.objs.get(int(m.group(1)), (None,))[0]
        for d, _, _ in self.objs.values():
            if re.search(rb'/Type\s*/Catalog', d):
                return d
        return None

    def pages(self):
        out = []
        root = self.root()
        top = self.resolve(_value(root, b'Pages')) if root else None
        self._walk(top, None, out, 0)
        return out

    def _walk(self, node, inherited, out, depth):
        if node is None or depth > 32:
            return
        res = self.resolve(_value(node, b'Resources')) or inherited
        kids = _value(node, b'Kids')
        if kids is not None and re.search(rb'/Type\s*/Pages', node):
            for r in _REF_RE.finditer(kids):
                kid = self.objs.get(int(r.group(1)))
                if kid:
                    self._walk(kid[0], res, out, depth + 1)
            return
        out.append(self._page_images(node, res, 0))

    def _content(self, node):
        c = _value(node, b'Contents')
        if c is None:
            return b''
        refs = [int(r.group(1)) for r in _REF_RE.finditer(c)]
        data = b''
        for n in refs:
            o = self.objs.get(n)
            if o and o[1] >= 0:
                try:
                    data += self._decode(o[0], self.b[o[1]:o[2]]) + b'\n'
                except Exception:
                    pass
        return data

    def _is_jpeg(self, num):
        o = self.objs.get(num)
        return bool(o and o[1] >= 0 and re.search(rb'/Subtype\s*/Image', o[0])
                    and b'DCTDecode' in (_value(o[0], b'Filter') or b''))

    def _page_images(self, node, res, depth):
        """Every JPEG the page draws, left to right then top to bottom.
        Scans are often two booklet pages side by side on one PDF page."""
        if res is None or depth > 3:
            return []
        xo = self.resolve(_value(res, b'XObject'))
        if xo is None:
            return []
        names = {m.group(1): int(m.group(2))
                 for m in re.finditer(rb'/([^\s/<>\[\]]+)\s+(\d+)\s+\d+\s+R', xo)}
        placed, seen = [], set()
        content = self._content(node)
        num_re = rb'(-?[\d.]+)\s+'
        for m in re.finditer(num_re * 6 + rb'cm\s*/([^\s/]+)\s+Do', content):
            n = names.get(m.group(7))
            if n is None or n in seen:
                continue
            x, y = float(m.group(5)), float(m.group(6))
            if self._is_jpeg(n):
                placed.append((round(-y / 50), x, n))   # rows top-first, then x
                seen.add(n)
            else:
                o = self.objs.get(n)
                if o and re.search(rb'/Subtype\s*/Form', o[0]):
                    for sub in self._page_images(o[0], self.resolve(_value(o[0], b'Resources')), depth + 1):
                        if sub not in seen:
                            placed.append((round(-y / 50), x, sub))
                            seen.add(sub)
        placed.sort()
        out = [n for _, _, n in placed]
        for _name, n in names.items():            # drawn without a cm we could read
            if n not in seen and self._is_jpeg(n):
                out.append(n)
                seen.add(n)
        return out

    def jpeg(self, num):
        d, s, e = self.objs[num]
        raw = self.b[s:e]
        if b'FlateDecode' in (_value(d, b'Filter') or b''):
            raw = zlib.decompress(raw)
        return raw


def _pdf_pages(path):
    mt = os.path.getmtime(path)
    with _lock:
        hit = _pdf_mem.get(path)
        if hit and hit[0] == mt:
            return hit[1], hit[2]
    with open(path, 'rb') as fh:
        pdf = _Pdf(fh.read())
    try:
        spreads = pdf.pages()
    except Exception as e:
        print('[sidecart_manual] page tree %s: %s' % (path, e))
        spreads = []
    # A scanned booklet opens on [back cover | front cover]: show the front
    # cover first and keep the back cover for the end.
    back = None
    if len(spreads) > 1 and len(spreads[0]) == 2:
        back, spreads[0] = spreads[0][0], spreads[0][1:]
    refs = [n for sp in spreads for n in (sp or [None])]
    if back is not None:
        refs.append(back)
    if not refs or all(r is None for r in refs):
        # No readable page tree: every JPEG in file order.
        refs = [n for n, (d, s, _) in sorted(pdf.objs.items())
                if s >= 0 and re.search(rb'/Subtype\s*/Image', d) and b'DCTDecode' in (_value(d, b'Filter') or b'')]
    with _lock:
        _pdf_mem.clear()                 # one open PDF at a time (memory)
        _pdf_mem[path] = (mt, refs, pdf)
    return refs, pdf


def _is_baseline(jpg):
    """The display's decoder handles baseline JPEG only."""
    i = 2
    while i + 4 < len(jpg):
        if jpg[i] != 0xFF:
            return False
        m = jpg[i + 1]
        if m in (0xC0, 0xC1):
            return True
        if m == 0xC2:
            return False
        i += 2 + int.from_bytes(jpg[i + 2:i + 4], 'big')
    return False


# ---------------------------------------------------------------------------
# Strategy guides from the Internet Archive
# ---------------------------------------------------------------------------
# The same way Save Point finds manuals: search the collection by the words
# of the title (all of them, then the main title alone), put the right
# console first, and drop anything for another console. A guide must not add
# words of its own beyond publisher and "guide" words, so "Mario Kart Super
# Circuit" is not offered for "Super Mario Kart".
#
# The Archive's PDFs store pages as JPEG 2000, which the display cannot
# decode, so pages are taken from its page-image service instead
# (/download/<id>/page/n<P>_w400.jpg: baseline JPEG, about 600x760, 80 KB),
# and kept on the MiSTer so a page is fetched from the Archive only once.

_IA_DIR    = os.path.join(_CACHE_DIR, "sidecart_ia")
_IA_TTL    = 7 * 24 * 3600
_IA_MAX    = 3
_IA_KEEP   = 300 * 1024 * 1024      # page cache on the MiSTer's card

_IA_GENERIC = set('''
the of and a an to in for on with
guide guides guidebook strategy strategies official unofficial unauthorized
player players player's nintendo power prima prima's brady bradygames games game
book books volume vol part edition complete ultimate secrets secret hints hint
tips tricks codes walkthrough walkthroughs magazine special issue supplement
pocket handbook manual collection official's
japan usa us europe eu world en ja english japanese version rev
'''.split())

_PLATFORM_PHRASES = {
    'Nintendo NES/Famicom':           ['nes', 'famicom', 'nintendo entertainment system'],
    'Famicom Disk System':            ['famicom disk system', 'fds'],
    'Super Nintendo/Super Famicom':   ['snes', 'super nintendo', 'super famicom', 'sfc', 'super nes'],
    'Nintendo 64':                    ['n64', 'nintendo 64'],
    'Nintendo Game Boy':              ['game boy', 'gameboy'],
    'Nintendo Game Boy Color':        ['game boy color', 'gbc'],
    'Nintendo Game Boy Advance':      ['game boy advance', 'gba'],
    'Nintendo Virtual Boy':           ['virtual boy'],
    'Sega Genesis/Mega Drive':        ['genesis', 'mega drive', 'megadrive'],
    'Sega Genesis/Megadrive 32X':     ['32x'],
    'Sega CD/Mega CD':                ['sega cd', 'mega cd', 'mega-cd'],
    'Sega Master System':             ['master system', 'sms'],
    'Sega Game Gear':                 ['game gear'],
    'Sega Saturn':                    ['saturn'],
    'Sony PlayStation':               ['playstation', 'psx', 'ps1'],
    'TurboGrafx-16/PC Engine':        ['turbografx', 'turbografx-16', 'pc engine'],
    'Atari Lynx':                     ['lynx'],
    'Atari 2600':                     ['atari 2600', '2600'],
    'Atari Jaguar':                   ['jaguar'],
    '_other':                         ['nintendo ds', '3ds', 'gamecube', 'wii', 'switch',
                                       'playstation 2', 'ps2', 'playstation 3', 'ps3', 'ps4',
                                       'xbox', 'dreamcast', 'pc', 'windows', 'dos', 'mac'],
}
_PLATFORM_PHRASES['Nintendo Super Game Boy'] = _PLATFORM_PHRASES['Nintendo Game Boy']
_PLATFORM_PHRASES['Nintendo Game Boy Advance 2P'] = _PLATFORM_PHRASES['Nintendo Game Boy Advance']
_PLATFORM_PHRASES['Satellaview'] = _PLATFORM_PHRASES['Super Nintendo/Super Famicom']
_PLATFORM_PHRASES['Sega Mega-CD'] = _PLATFORM_PHRASES['Sega CD/Mega CD']
_PLATFORM_PHRASES['PC Engine SuperGrafx'] = _PLATFORM_PHRASES['TurboGrafx-16/PC Engine']
_PLATFORM_PHRASES['Atari Lynx (2P)'] = _PLATFORM_PHRASES['Atari Lynx']

# Systems that share a guide: a Game Boy Color guide is fine for a GB game.
_PLATFORM_FRIENDS = {
    'Nintendo Game Boy': {'Nintendo Game Boy Color'},
    'Nintendo Game Boy Color': {'Nintendo Game Boy'},
}


def _platforms_in(title):
    """(systems named in a title, the title with those phrases taken out)."""
    t = ' ' + re.sub(r'[^a-z0-9\- ]+', ' ', title.lower()) + ' '
    found = set()
    phrases = sorted(((p, sysname) for sysname, ps in _PLATFORM_PHRASES.items() for p in ps),
                     key=lambda x: -len(x[0]))
    for p, sysname in phrases:
        pat = ' ' + p + ' '
        if pat in t:
            found.add(sysname)
            t = t.replace(pat, ' ')
    return found, t


def _ia_words(s):
    s = unicodedata.normalize('NFKD', s).encode('ascii', 'ignore').decode().lower()
    s = re.sub(r'\([^)]*\)|\[[^\]]*\]', ' ', s).replace('&', ' and ')
    return [w for w in re.findall(r"[a-z0-9']+", s.replace("'s ", " ")) if w]


def _ia_search(words, kind='guide'):
    if not words:
        return []
    col = 'collection:strategyguides' if kind == 'guide' else '(collection:consolemanuals OR collection:gamemanuals)'
    q = 'title:(%s) AND mediatype:texts AND %s' % (' AND '.join(words), col)
    url = ('https://archive.org/advancedsearch.php?q=' + urllib.parse.quote(q) +
           '&fl%5B%5D=identifier&fl%5B%5D=title&fl%5B%5D=imagecount&fl%5B%5D=collection'
           '&rows=40&output=json')
    data = json.loads(_fetch(url, timeout=30))
    out = []
    for d in data.get('response', {}).get('docs', []):
        cols = d.get('collection') or []
        cols = [cols] if isinstance(cols, str) else cols
        if not d.get('identifier') or 'inlibrary' in cols or 'printdisabled' in cols:
            continue                                  # borrow-only: no pages to show
        if kind == 'guide':
            try:
                if int(d.get('imagecount') or 0) <= 0:
                    continue                          # a PDF with no page images
            except (TypeError, ValueError):
                continue
        t = d.get('title', '')
        out.append((d['identifier'], t if isinstance(t, str) else ' '.join(t), d.get('imagecount')))
    return out


def _ia_accept(core, game_words, hit_title):
    """None to drop the hit, else a sort key (lower is better)."""
    systems, rest = _platforms_in(hit_title)
    ours = {core} | _PLATFORM_FRIENDS.get(core, set())
    if systems and not (systems & ours):
        return None                                   # a guide for another console
    tw = _ia_words(rest)
    gw = set(game_words)
    if not gw.issubset(set(_ia_words(hit_title))):
        return None
    extra = [w for w in tw if w not in gw and w not in _IA_GENERIC and len(w) > 1
             and not (w.isdigit() and (len(w) == 4 or w in ('1', '2')))]
    if extra:
        return None
    return (1 if systems - ours else 0, 0 if systems & ours else 1, len(tw))


_IA_MANUAL_WORDS = {'instruction', 'instructions', 'booklet', 'manuals', 'notice',
                    'spielanleitung', 'anleitung', 'mode', "d'emploi", 'emploi'}
_IA_FOREIGN = {'german', 'french', 'spanish', 'italian', 'dutch', 'portuguese', 'ger',
               'fra', 'ita', 'esp', 'spielanleitung', 'anleitung', 'emploi', "d'emploi"}


_ia_manual_ids = set()      # Archive items found as manuals (for their label)


def _ia_manual_cached(core, game):
    """Manuals found by an earlier Archive search (no network)."""
    key = re.sub(r'[^a-z0-9]+', '_', ('m_' + core + '_' + game).lower())[:120]
    try:
        with open(os.path.join(_IA_DIR, key + '.json')) as fh:
            out = [tuple(x) for x in json.load(fh)]
        _ia_manual_ids.update(p for p, _t in out)
        return out
    except Exception:
        return []


def _ia_guides(core, game, kind='guide'):
    """[('ia:<identifier>', title)] for the game, cached for a week."""
    os.makedirs(_IA_DIR, exist_ok=True)
    key = re.sub(r'[^a-z0-9]+', '_', (('m_' if kind == 'manual' else '') + core + '_' + game).lower())[:120]
    cache = os.path.join(_IA_DIR, key + '.json')
    try:
        if kind == 'guide' and time.time() - os.path.getmtime(cache) < _IA_TTL:
            with open(cache) as fh:
                return [tuple(x) for x in json.load(fh)]
    except Exception:
        pass
    words = [w for w in _ia_words(game) if w not in ('the', 'of', 'and', 'a', 'an', 'in', 'to')]
    main = re.split(r'\s+-\s+|:\s', re.sub(r'\([^)]*\)|\[[^\]]*\]', ' ', game), 1)[0]
    main_words = [w for w in _ia_words(main) if w not in ('the', 'of', 'and', 'a', 'an', 'in', 'to')]
    out = []
    try:
        for ws in ([words, main_words] if main_words != words else [words]):
            hits = _ia_search(ws, kind)
            ranked = []
            for ident, title, _n in hits:
                t2 = title
                if kind == 'manual':
                    tl = set(_ia_words(title))
                    t2 = ' '.join(w for w in re.findall(r"\S+", title)
                                  if _ia_words(w) == [] or _ia_words(w)[0] not in _IA_MANUAL_WORDS | _IA_FOREIGN)
                    t2 = re.sub(r'\[[^\]]*\]', ' ', t2)
                k = _ia_accept(core, words if ws is words else main_words, t2)
                if k is not None:
                    if kind == 'manual':
                        k = (1 if tl & _IA_FOREIGN else 0,) + tuple(k)   # English first
                    ranked.append((k, ident, title))
            ranked.sort()
            out, titles = [], set()
            for _k, ident, title in ranked:
                if title.lower() in titles:
                    continue                          # the same guide uploaded twice
                titles.add(title.lower())
                out.append(('ia:' + ident, title))
                if len(out) >= _IA_MAX:
                    break
            if out:
                break
    except Exception as e:
        print('[sidecart_manual] archive search %s: %s' % (game, e))
        return []                                     # not cached: try again later
    with open(cache + '.tmp', 'w') as fh:
        json.dump(out, fh)
    os.replace(cache + '.tmp', cache)
    return out


_ia_meta = {}


def _ia_pages(ident):
    hit = _ia_meta.get(ident)
    if hit:
        return hit
    m = json.loads(_fetch('https://archive.org/metadata/' + urllib.parse.quote(ident), timeout=30))
    n = int((m.get('metadata') or {}).get('imagecount') or 0)
    if n <= 0:
        # Many manual uploads skip imagecount; their page list still says.
        for fi in m.get('files') or []:
            name = fi.get('name', '')
            if name.endswith('_page_numbers.json'):
                pj = json.loads(_fetch('https://archive.org/download/%s/%s' % (
                    urllib.parse.quote(ident), urllib.parse.quote(name)), timeout=30))
                leaves = [int(x.get('leafNum') or 0) for x in pj.get('pages') or []]
                n = max(leaves) + 1 if leaves else 0
                break
    _ia_meta[ident] = n
    return n


def _ia_prune():
    files = []
    for dp, _dn, fn in os.walk(_IA_DIR):
        for f in fn:
            if f.endswith('.jpg'):
                p = os.path.join(dp, f)
                try:
                    st = os.stat(p)
                    files.append((st.st_mtime, st.st_size, p))
                except OSError:
                    pass
    total = sum(sz for _, sz, _ in files)
    for _, sz, p in sorted(files):
        if total <= _IA_KEEP:
            break
        try:
            os.remove(p)
            total -= sz
        except OSError:
            pass


_ia_ahead = set()          # identifiers with a read-ahead running


def _ia_read_ahead(ident, p):
    """Fetches the next few pages in the background while one is read."""
    n = _ia_meta.get(ident, 0)
    with _lock:
        if ident in _ia_ahead:
            return
        _ia_ahead.add(ident)

    def run():
        try:
            # The big (zoom) version of the page being read first, so a tap or
            # pinch to zoom is instant, then the next few pages.
            try:
                _ia_page(ident, p, ahead=False, zoom=True)
            except Exception:
                pass
            for q in range(p + 1, min(p + 7, n) if n else p + 7):
                try:
                    _ia_page(ident, q, ahead=False)
                except Exception:
                    break
        finally:
            with _lock:
                _ia_ahead.discard(ident)
    threading.Thread(target=run, daemon=True).start()


def _ia_page(ident, p, ahead=True, zoom=False):
    """Page p; zoom asks for the double-size image (about 1200x1500)."""
    d = os.path.join(_IA_DIR, re.sub(r'[^A-Za-z0-9_.\-]', '_', ident))
    path = os.path.join(d, ('%dz.jpg' if zoom else '%d.jpg') % p)
    if ahead and not zoom:
        _ia_read_ahead(ident, p)
    if os.path.exists(path):
        with open(path, 'rb') as fh:
            return fh.read()
    jpg = _fetch('https://archive.org/download/%s/page/n%d_w%d.jpg'
                 % (urllib.parse.quote(ident), p, 800 if zoom else 400),
                 timeout=45, limit=4 * 1024 * 1024)
    if not jpg.startswith(b'\xff\xd8'):
        return None
    os.makedirs(d, exist_ok=True)
    with open(path + '.part', 'wb') as fh:
        fh.write(jpg)
    os.replace(path + '.part', path)
    if p % 20 == 0:
        _ia_prune()
    return jpg


def _label(doc):
    path, extra = doc
    if path.startswith('ia:'):
        if path in _ia_manual_ids:
            return 'Archive Manual'
        t = extra.lower()
        if 'player' in t and 'guide' in t:
            return "Player's Guide"
        if 'prima' in t:
            return 'Prima Guide'
        if 'brady' in t:
            return 'BradyGames'
        return 'Archive Guide'
    return _doc_kind(path)[1]


def _title(doc):
    path, extra = doc
    return extra if path.startswith('ia:') else _doc_title(path)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

def _clean_args(core, game, kind):
    core = (core or '').strip()
    game = os.path.splitext(os.path.basename((game or '').strip()))[0] \
        if re.search(r'\.[A-Za-z0-9]{2,4}$', game or '') else (game or '').strip()
    kind = 'guide' if kind == 'guide' else 'manual'
    return core, game, kind


def get_manual_info(core, game, kind='manual', d=0, ia=0):
    core, game, kind = _clean_args(core, game, kind)
    if str(ia) == '1' and kind == 'manual' and game:
        _ia_guides(core, game, 'manual')              # search the Archive now
        with _lock:
            _doc_cache.pop((core, game, kind), None)
    out = {'status': 'not_found', 'docs': 0, 'd': 0, 'pages': 0, 'kind': kind,
           'timestamp': int(time.time())}
    if not game:
        out['status'] = 'no_game'
        return out
    if core not in _SYSTEM_DBS:
        out['status'] = 'unsupported_system'
    docs = _find_docs(core, game, kind)
    out['docs'] = len(docs)
    for i, doc in enumerate(docs[:8]):
        out['d%d_title' % i] = _ascii(_title(doc))
        out['d%d_kind' % i] = _ascii(_label(doc), 20)
    if not docs:
        return out
    try:
        d = max(0, min(int(d), len(docs) - 1))
    except Exception:
        d = 0
    path, url = docs[d]
    out['d'] = d
    out['title'] = _ascii(_title(docs[d]))
    out['label'] = _ascii(_label(docs[d]), 20)
    if path.startswith('ia:'):
        try:
            out['pages'] = out['readable'] = _ia_pages(path[3:])
            out['source'] = 'archive.org'
            out['status'] = 'ok' if out['pages'] else 'unsupported_format'
        except Exception as e:
            print('[sidecart_manual] archive item %s: %s' % (path, e))
            out['status'] = 'download_failed'
        return out
    if not _ensure_local(path, url):
        out['status'] = 'download_failed'
        return out
    try:
        refs, pdf = _pdf_pages(path)
    except Exception as e:
        print('[sidecart_manual] read %s: %s' % (path, e))
        out['status'] = 'unreadable'
        return out
    out['pages'] = len(refs)
    out['readable'] = sum(1 for r in refs if r is not None)
    out['status'] = 'ok' if out['readable'] else 'unsupported_format'
    return out


def get_manual_page(core, game, kind='manual', d=0, p=0, z=0):
    """(jpeg bytes, None) or (None, http status). z=1: the zoom image (a
    larger one for Archive guides; a PDF's scan is already full size)."""
    core, game, kind = _clean_args(core, game, kind)
    docs = _find_docs(core, game, kind)
    try:
        d, p = int(d), int(p)
    except Exception:
        return None, 400
    if not (0 <= d < len(docs)):
        return None, 404
    path, url = docs[d]
    if path.startswith('ia:'):
        try:
            jpg = _ia_page(path[3:], p, zoom=str(z) == '1')
        except Exception as e:
            print('[sidecart_manual] archive page %s #%s: %s' % (path, p, e))
            return None, 502
        if not jpg or not _is_baseline(jpg):
            return None, 415
        return jpg, None
    if not _ensure_local(path, url):
        return None, 404
    try:
        refs, pdf = _pdf_pages(path)
        if not (0 <= p < len(refs)) or refs[p] is None:
            return None, 404
        jpg = pdf.jpeg(refs[p])
    except Exception as e:
        print('[sidecart_manual] page %s #%s: %s' % (path, p, e))
        return None, 500
    if not jpg.startswith(b'\xff\xd8'):
        return None, 415
    if not _is_baseline(jpg):
        return None, 415
    return jpg, None

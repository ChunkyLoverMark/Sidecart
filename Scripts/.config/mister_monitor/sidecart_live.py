# Sidecart (based on MiSTer Monitor)
# Copyright (C) 2025-2026 chipster6502 and Sidecart contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
sidecart_live.py - live RetroAchievements leaderboards and challenges.

The RetroAchievements build of the MiSTer writes these lines to
/tmp/ra_debug.log when debug=1 is set in /media/fat/retroachievements.cfg:

    RA: LEADERBOARD STARTED: [19] Mario Circuit 1
    RA: LEADERBOARD TRACKER: id=19 value=0:43.21
    RA: LEADERBOARD TRACKER HIDE: id=19
    RA: LEADERBOARD SUBMITTED: [19] Mario Circuit 1 = 0:57.10
    RA: LEADERBOARD FAILED: [19] Mario Circuit 1
    RA: LEADERBOARD SCOREBOARD: id=19 submitted=0:57.10 best=0:55.02 rank=812 entries=4100
    RA: CHALLENGE SHOW: [123] Lap record
    RA: CHALLENGE HIDE: [123] Lap record

A thread follows the file and keeps the current state, so the tablet can
show the timers that would otherwise sit on the TV picture. live() returns
it as flat JSON with a seq number that changes whenever anything does.
The log lives in RAM; past 8 MB it is emptied so it never grows unbounded.
"""

import os
import re
import threading
import time

LOG = "/tmp/ra_debug.log"
_MAX = 8 * 1024 * 1024

_lock = threading.Lock()
_state = {"seq": 0, "boards": {}, "titles": {}, "challenges": {}, "last": None}

_RE = [
    ("start",  re.compile(r"LEADERBOARD STARTED:\s*\[(\d+)\]\s*(.*)$")),
    ("track",  re.compile(r"LEADERBOARD TRACKER:\s*id=(\d+)\s+value=(.*)$")),
    ("hide",   re.compile(r"LEADERBOARD TRACKER HIDE:\s*id=(\d+)")),
    ("submit", re.compile(r"LEADERBOARD SUBMITTED:\s*\[(\d+)\]\s*(.*?)\s*=\s*(.*)$")),
    ("fail",   re.compile(r"LEADERBOARD FAILED:\s*\[(\d+)\]\s*(.*)$")),
    ("board",  re.compile(r"LEADERBOARD SCOREBOARD:\s*id=(\d+)\s+submitted=(\S*)\s+best=(\S*)\s+rank=(\d+)\s+entries=(\d+)")),
    ("cshow",  re.compile(r"CHALLENGE SHOW:\s*\[(\d+)\]\s*(.*)$")),
    ("chide",  re.compile(r"CHALLENGE HIDE:\s*\[(\d+)\]")),
    ("reset",  re.compile(r"Hashing ROM:|GAME LOAD|Unloading game|rc_client_unload_game")),
]


def _apply(line):
    for kind, rx in _RE:
        m = rx.search(line)
        if not m:
            continue
        s = _state
        if kind == "reset":
            s["boards"].clear()
            s["challenges"].clear()
        elif kind == "start":
            s["titles"][m.group(1)] = m.group(2).strip()[:48]
            s["boards"][m.group(1)] = ""
        elif kind == "track":
            s["boards"][m.group(1)] = m.group(2).strip()[:20]
        elif kind == "hide":
            s["boards"].pop(m.group(1), None)
        elif kind in ("submit", "fail"):
            lid = m.group(1)
            s["boards"].pop(lid, None)
            s["titles"][lid] = m.group(2).strip()[:48]
            s["last"] = {"kind": "submitted" if kind == "submit" else "failed", "id": lid,
                         "title": s["titles"][lid], "value": m.group(3).strip()[:20] if kind == "submit" else "",
                         "best": "", "rank": 0, "entries": 0, "t": time.time()}
        elif kind == "board":
            last = s["last"]
            if last and last["id"] == m.group(1):
                last["best"], last["rank"], last["entries"] = m.group(3), int(m.group(4)), int(m.group(5))
        elif kind == "cshow":
            s["challenges"][m.group(1)] = m.group(2).strip()[:48]
        elif kind == "chide":
            s["challenges"].pop(m.group(1), None)
        s["seq"] += 1
        return


def _follow():
    pos, ino = 0, None
    emptied, gave_up = False, False
    while True:
        try:
            st = os.stat(LOG)
            if st.st_ino != ino or st.st_size < pos:     # new or emptied file
                ino, pos = st.st_ino, (st.st_size if ino is None and pos == 0 else 0)
            if st.st_size > _MAX and not gave_up:
                if emptied:
                    # Still large straight after emptying: the MiSTer writes at
                    # its own offset (a sparse file). Stop emptying, keep following.
                    gave_up, pos = True, st.st_size
                    print("[sidecart_live] log keeps its size after emptying - following it as it is")
                else:
                    open(LOG, "w").close()                # keep RAM use bounded
                    emptied, pos = True, 0
                    time.sleep(2)
                    continue
            elif st.st_size <= _MAX:
                emptied = False
            if st.st_size > pos:
                with open(LOG, "rb") as f:
                    f.seek(pos)
                    data = f.read(st.st_size - pos)
                pos = st.st_size
                with _lock:
                    for raw in data.decode("utf-8", "replace").splitlines():
                        if ("LEADERBOARD" in raw or "CHALLENGE" in raw or "Hashing ROM" in raw or "GAME LOAD" in raw
                                or "nloading game" in raw or "unload_game" in raw):
                            _apply(raw)
        except FileNotFoundError:
            ino, pos = None, 0
        except Exception as e:
            print("[sidecart_live] %s" % e)
        time.sleep(0.4)


_started = False


def start():
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_follow, daemon=True, name="sidecart-live").start()


def live():
    with _lock:
        s = _state
        out = {"status": "ok", "seq": s["seq"], "n": len(s["boards"]), "ch_n": len(s["challenges"]),
               "logging": 1 if os.path.exists(LOG) else 0}
        for k, (lid, value) in enumerate(list(s["boards"].items())[:3]):
            out["lb%d_title" % k] = s["titles"].get(lid, "Leaderboard %s" % lid)
            out["lb%d_value" % k] = value
        for k, title in enumerate(list(s["challenges"].values())[:3]):
            out["ch%d" % k] = title
        last = s["last"]
        if last and time.time() - last["t"] < 90:       # results stay up for 90 s
            for key in ("kind", "title", "value", "best", "rank", "entries"):
                out["last_" + key] = last[key]
        return out

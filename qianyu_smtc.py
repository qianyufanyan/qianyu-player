# -*- coding: utf-8 -*-
"""
千羽播放器 → Windows 系统媒体控件（SMTC）发布器。

把「当前放的歌」发布成一条系统媒体会话，这样游戏里的 MuoniumPlayer 打开
「系统播放器镜像」后就能读到它并显示歌词（它自己不出声）。

底层是一个 C# 助手（SmtcPublisher.exe，从 MuoniumPlayer 的 SMTC 助手源码编译出来的
同一份实现），通过 stdin 收命令、stdout 回报状态。助手缺失或起不来时这个类什么也不做，
播放器本身不受影响。
"""

from __future__ import annotations

import json
import subprocess
import threading
from pathlib import Path

EXE_NAME = "SmtcPublisher.exe"


class SmtcPublisher:
    def __init__(self, base_dir: Path) -> None:
        base = Path(base_dir)
        for candidate in (base / EXE_NAME, base / "_internal" / EXE_NAME):
            if candidate.is_file():
                self.exe = candidate
                break
        else:
            self.exe = base / EXE_NAME
        self._process: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._ready = False
        self._last_title = ""
        self._last_artist = ""

    def available(self) -> bool:
        return self.exe.is_file()

    def start(self) -> None:
        if not self.available() or self._process is not None:
            return
        try:
            self._process = subprocess.Popen(
                [str(self.exe)],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:
            self._process = None
            return
        self._send("pub on")
        self._ready = True

    def stop(self) -> None:
        self._ready = False
        process = self._process
        self._process = None
        if process is None:
            return
        try:
            if process.stdin:
                process.stdin.write("quit\n")
                process.stdin.flush()
        except Exception:
            pass
        try:
            process.terminate()
        except Exception:
            pass

    def track_changed(self, title: str, artist: str, album: str = "") -> None:
        if not self._ready:
            return
        self._last_title = title or ""
        self._last_artist = artist or ""
        payload = {
            "title": self._last_title,
            "artist": self._last_artist,
            "album": album or "",
            "albumArtist": self._last_artist,
        }
        self._send("pub meta " + json.dumps(payload, ensure_ascii=False))

    def set_state(self, playing: bool) -> None:
        if not self._ready:
            return
        self._send("pub state " + ("Playing" if playing else "Paused"))

    def set_timeline(self, position_ms: int, duration_ms: int) -> None:
        if not self._ready:
            return
        position = max(0, int(position_ms or 0))
        duration = max(0, int(duration_ms or 0))
        self._send(f"pub tl {position} {duration}")

    def _send(self, line: str) -> None:
        process = self._process
        if process is None or process.stdin is None:
            return
        with self._lock:
            try:
                process.stdin.write(line + "\n")
                process.stdin.flush()
            except Exception:
                self._process = None
                self._ready = False

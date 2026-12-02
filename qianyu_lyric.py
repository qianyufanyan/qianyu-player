# -*- coding: utf-8 -*-
"""
千羽播放器 · 重新搜歌词

自动匹配的歌词对不上时（翻唱、同名不同版本、纯音乐占了同名），
在歌词窗口右键点「重新搜歌词」，换酷狗 / QQ音乐 / 网易云 搜一遍，
挑一条存成同名 .lrc 覆盖在歌曲旁边。
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QPlainTextEdit, QPushButton,
                               QVBoxLayout)

import lyric_display as L
from qianyu_online import (STYLE, SourceDialog, SourceStore, fetch_lrc, search)

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")


def _read(url: str, headers: dict | None = None, timeout: float = 12) -> str:
    h = {"User-Agent": UA}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def _post(url: str, payload: dict, headers: dict | None = None, timeout: float = 12) -> str:
    h = {"User-Agent": UA, "Content-Type": "application/json",
         "Referer": "https://y.qq.com/"}
    if headers:
        h.update(headers)
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=h, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


class NeteaseLyrics:
    """复用「在线搜索」里配好的源（内置就是 GD Studio 的网易云）"""

    label = "网易云"

    def __init__(self, store: SourceStore) -> None:
        self.store = store

    def search(self, keyword: str) -> list[dict]:
        return search(self.store.active_source(), keyword)

    def fetch(self, item: dict) -> str:
        return fetch_lrc(item)


class KugouLyrics:
    """酷狗自己的歌词库，lyric_display 里已经在用来做自动匹配"""

    label = "酷狗"
    _fetcher = None

    def _f(self):
        if KugouLyrics._fetcher is None:
            KugouLyrics._fetcher = L.LyricFetcher()
        return KugouLyrics._fetcher

    def search(self, keyword: str) -> list[dict]:
        cands = self._f()._kugou_lyric_search(keyword) or []
        out = []
        for c in cands:
            dur = c.get("duration") or 0
            try:
                dur = int(dur)
            except (TypeError, ValueError):
                dur = 0
            label = f"{dur // 60000}:{(dur // 1000) % 60:02d}" if dur else ""
            out.append({
                "title": c.get("song") or "",
                "artist": c.get("singer") or "",
                "album": label,
                "_raw": c,
            })
        return out

    def fetch(self, item: dict) -> str:
        return self._f()._kugou_download(item["_raw"]) or ""


class QQMusicLyrics:
    label = "QQ音乐"

    def search(self, keyword: str) -> list[dict]:
        payload = {
            "comm": {"ct": 19, "cv": 1859, "uin": "0"},
            "req": {
                "method": "DoSearchForQQMusicDesktop",
                "module": "music.search.SearchCgiService",
                "param": {"num_per_page": 20, "page_num": 1,
                          "query": keyword, "search_type": 0},
            },
        }
        data = json.loads(_post("https://u.y.qq.com/cgi-bin/musicu.fcg", payload))
        body = ((data.get("req") or {}).get("data") or {}).get("body") or {}
        songs = (body.get("song") or {}).get("list") or []
        out = []
        for s in songs:
            singers = "/".join(x.get("name", "") for x in (s.get("singer") or []))
            album = (s.get("album") or {}).get("name") or ""
            mid = s.get("mid") or ""
            if not mid:
                continue
            out.append({"title": s.get("title") or "", "artist": singers,
                        "album": album, "_mid": mid})
        return out

    def fetch(self, item: dict) -> str:
        mid = item["_mid"]
        url = ("https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg"
               f"?songmid={mid}&format=json&nobase64=1")
        txt = _read(url, {"Referer": "https://y.qq.com/portal/player.html"})
        start = txt.find("{")
        if start < 0:
            return ""
        data = json.loads(txt[start:])
        return data.get("lyric") or ""


class TaskWorker(QThread):
    """把一次同步调用丢到后台线程，结果通过信号回来"""

    ok = Signal(object)
    fail = Signal(str)

    def __init__(self, fn, parent=None) -> None:
        super().__init__(parent)
        self.fn = fn

    def run(self) -> None:
        try:
            self.ok.emit(self.fn())
        except Exception as exc:
            self.fail.emit(f"{type(exc).__name__}: {exc}")


class LyricSearchDialog(QDialog):
    """当前这首歌的歌词对不上时，换源搜一遍，手动挑一条"""

    def __init__(self, store: SourceStore, song: str, artist: str, parent=None) -> None:
        super().__init__(parent)
        self.store = store
        self.backends = {
            "kugou": KugouLyrics(),
            "qq": QQMusicLyrics(),
            "netease": NeteaseLyrics(store),
        }
        self.results: list[dict] = []
        self.chosen = ""
        self.chosen_title = ""
        self.search_worker: TaskWorker | None = None
        self.fetch_worker: TaskWorker | None = None
        self._pending = -1
        self._full_text = ""
        self.setWindowTitle("重新搜歌词")
        self.setStyleSheet(STYLE)
        self.resize(900, 600)
        self._build(song, artist)
        QTimer.singleShot(150, self._start_search)

    def _build(self, song: str, artist: str) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(22, 18, 22, 18)
        outer.setSpacing(12)

        top = QHBoxLayout()
        title = QLabel("重新搜歌词")
        title.setObjectName("Title")
        top.addWidget(title)
        top.addStretch(1)
        self.kind_combo = QComboBox()
        for key, backend in self.backends.items():
            self.kind_combo.addItem(backend.label, key)
        self.kind_combo.setMinimumWidth(110)
        self.kind_combo.currentIndexChanged.connect(lambda _i: self._start_search())
        top.addWidget(self.kind_combo)
        cfg_btn = QPushButton("源设置")
        cfg_btn.setToolTip("配置网易云那一栏用的接口地址")
        cfg_btn.clicked.connect(self._open_sources)
        top.addWidget(cfg_btn)
        outer.addLayout(top)

        row = QHBoxLayout()
        row.setSpacing(10)
        self.keyword = QLineEdit()
        self.keyword.setPlaceholderText("歌名或歌手，回车搜索")
        self.keyword.setText(f"{song} {artist}".strip())
        self.keyword.returnPressed.connect(self._start_search)
        row.addWidget(self.keyword, 1)
        self.search_btn = QPushButton("搜索")
        self.search_btn.setObjectName("Primary")
        self.search_btn.clicked.connect(self._start_search)
        row.addWidget(self.search_btn)
        outer.addLayout(row)

        body = QHBoxLayout()
        body.setSpacing(12)
        self.list = QListWidget()
        self.list.setMinimumWidth(340)
        self.list.currentRowChanged.connect(self._on_pick)
        body.addWidget(self.list, 3)

        right = QVBoxLayout()
        right.setSpacing(6)
        preview_label = QLabel("歌词预览")
        preview_label.setObjectName("Hint")
        right.addWidget(preview_label)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setPlaceholderText("选一条结果，这里会显示它的歌词")
        self.preview.setStyleSheet(
            f"background: #FFFFFF; border: 1px solid {L.BORDER}; border-radius: 10px;"
            f" color: {L.INK}; font-size: 12px; padding: 8px;")
        right.addWidget(self.preview, 1)
        body.addLayout(right, 2)
        outer.addLayout(body, 1)

        self.status = QLabel("搜到结果后选一条，看预览对不对得上")
        self.status.setObjectName("Hint")
        outer.addWidget(self.status)

        foot = QHBoxLayout()
        foot.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        foot.addWidget(cancel)
        self.apply_btn = QPushButton("用这份歌词")
        self.apply_btn.setObjectName("Primary")
        self.apply_btn.setEnabled(False)
        self.apply_btn.clicked.connect(self._apply)
        foot.addWidget(self.apply_btn)
        outer.addLayout(foot)

    def _backend(self):
        return self.backends.get(self.kind_combo.currentData() or "kugou")

    def _open_sources(self) -> None:
        dlg = SourceDialog(self.store, self)
        dlg.exec()
        self.backends["netease"] = NeteaseLyrics(self.store)

    def _start_search(self) -> None:
        kw = self.keyword.text().strip()
        if not kw:
            return
        if self.search_worker and self.search_worker.isRunning():
            return
        self.list.clear()
        self.preview.clear()
        self.results = []
        self.apply_btn.setEnabled(False)
        self.search_btn.setEnabled(False)
        self.search_btn.setText("搜索中…")
        self.status.setText(f"正在{self._backend().label}搜「{kw}」…")
        backend = self._backend()
        self.search_worker = TaskWorker(lambda: backend.search(kw), self)
        self.search_worker.ok.connect(self._on_search_ok)
        self.search_worker.fail.connect(self._on_search_fail)
        self.search_worker.finished.connect(self._reset_search_btn)
        self.search_worker.start()

    def _reset_search_btn(self) -> None:
        self.search_btn.setEnabled(True)
        self.search_btn.setText("搜索")

    def _on_search_ok(self, results) -> None:
        self.results = results or []
        for it in self.results:
            title = it.get("title") or "未知歌曲"
            artist = it.get("artist") or "未知歌手"
            album = it.get("album") or ""
            text = f"{title} — {artist}" + (f"    《{album}》" if album else "")
            self.list.addItem(QListWidgetItem(text))
        self.status.setText(
            f"搜到 {len(self.results)} 条，选一条看预览" if self.results
            else "没搜到。换个关键词或换个源；如果刚搜过几次，可能被限流了，等一会儿再试")
        if self.results:
            self.list.setCurrentRow(0)

    def _on_search_fail(self, msg: str) -> None:
        self.status.setText(f"搜索失败：{msg}")

    def _on_pick(self, row: int) -> None:
        if not (0 <= row < len(self.results)):
            return
        self._pending = row
        self._full_text = ""
        self.apply_btn.setEnabled(False)
        self.preview.setPlainText("正在取歌词…")
        self.status.setText("正在取歌词…")
        backend = self._backend()
        item = self.results[row]
        self.fetch_worker = TaskWorker(lambda: backend.fetch(item), self)
        self.fetch_worker.ok.connect(lambda text, r=row: self._on_lyric_ready(r, text))
        self.fetch_worker.fail.connect(self._on_lyric_fail)
        self.fetch_worker.start()

    def _on_lyric_ready(self, row: int, text: str) -> None:
        if row != self._pending:
            return
        text = text or ""
        if not text.strip():
            self.preview.setPlainText("")
            self.status.setText("这条没有歌词，换一条试试")
            return
        self._full_text = text
        head = [ln for ln in text.splitlines() if ln.strip()][:40]
        self.preview.setPlainText("\n".join(head))
        self.apply_btn.setEnabled(True)
        self.status.setText(f"共 {len(text.splitlines())} 行，对得上就点「用这份歌词」")

    def _on_lyric_fail(self, msg: str) -> None:
        self.preview.setPlainText("")
        self.status.setText(f"取歌词失败：{msg}")

    def _apply(self) -> None:
        row = self.list.currentRow()
        if not (0 <= row < len(self.results)):
            return
        text = self._full_text
        if not text.strip():
            return
        it = self.results[row]
        self.chosen = text
        self.chosen_title = f"{it.get('title', '')} — {it.get('artist', '')}"
        self.accept()


def save_lyric(next_to: Path, text: str) -> Path:
    """把歌词写成歌曲旁边的同名 .lrc"""
    lrc = next_to.with_suffix(".lrc")
    lrc.write_text(text, encoding="utf-8")
    return lrc

# -*- coding: utf-8 -*-
"""
千羽播放器 · 重新搜歌词

自动匹配的歌词对不上时（翻唱、同名不同版本、纯音乐占了同名），
在歌词窗口右键点「重新搜歌词」，手动挑一条，存成同名 .lrc 覆盖在歌曲旁边。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QPlainTextEdit, QPushButton,
                               QVBoxLayout)

import lyric_display as L
from qianyu_online import (STYLE, SearchWorker, SourceDialog, SourceStore,
                           fetch_lrc)


class LyricWorker(QThread):
    """取某条搜索结果的歌词"""

    ok = Signal(str)
    fail = Signal(str)

    def __init__(self, item: dict, parent=None) -> None:
        super().__init__(parent)
        self.item = item

    def run(self) -> None:
        try:
            self.ok.emit(fetch_lrc(self.item))
        except Exception as exc:
            self.fail.emit(f"{type(exc).__name__}: {exc}")


class LyricSearchDialog(QDialog):
    """当前这首歌的歌词对不上时，手动挑一条正确的"""

    def __init__(self, store: SourceStore, song: str, artist: str, parent=None) -> None:
        super().__init__(parent)
        self.store = store
        self.results: list[dict] = []
        self.chosen = ""
        self.chosen_title = ""
        self.search_worker: SearchWorker | None = None
        self.lyric_worker: LyricWorker | None = None
        self._pending = -1
        self.setWindowTitle("重新搜歌词")
        self.setStyleSheet(STYLE)
        self.resize(880, 580)
        self._build(song, artist)
        self._sync_sources()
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
        self.source_combo = QComboBox()
        self.source_combo.setMinimumWidth(140)
        top.addWidget(self.source_combo)
        cfg_btn = QPushButton("源设置")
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
        self.list.setMinimumWidth(320)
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

    def _sync_sources(self) -> None:
        self.source_combo.clear()
        for src in self.store.sources:
            self.source_combo.addItem(src.get("name", "未命名"), src.get("id"))
        idx = self.source_combo.findData(self.store.data.get("active"))
        self.source_combo.setCurrentIndex(max(0, idx))

    def _open_sources(self) -> None:
        dlg = SourceDialog(self.store, self)
        dlg.exec()
        self._sync_sources()

    def _start_search(self) -> None:
        kw = self.keyword.text().strip()
        if not kw:
            return
        if self.search_worker and self.search_worker.isRunning():
            return
        source = self.store.by_id(self.source_combo.currentData() or "")
        if not source:
            QMessageBox.warning(self, "没有源", "先到「源设置」里配一个源")
            return
        self.list.clear()
        self.preview.clear()
        self.results = []
        self.apply_btn.setEnabled(False)
        self.search_btn.setEnabled(False)
        self.search_btn.setText("搜索中…")
        self.status.setText("正在搜索…")
        self.search_worker = SearchWorker(source, kw, self)
        self.search_worker.ok.connect(self._on_search_ok)
        self.search_worker.fail.connect(self._on_search_fail)
        self.search_worker.finished.connect(self._reset_search_btn)
        self.search_worker.start()

    def _reset_search_btn(self) -> None:
        self.search_btn.setEnabled(True)
        self.search_btn.setText("搜索")

    def _on_search_ok(self, results: list) -> None:
        self.results = results
        for it in results:
            title = it.get("title") or "未知歌曲"
            artist = it.get("artist") or "未知歌手"
            album = it.get("album") or ""
            text = f"{title} — {artist}" + (f"    《{album}》" if album else "")
            self.list.addItem(QListWidgetItem(text))
        self.status.setText(
            f"搜到 {len(results)} 条，选一条看预览" if results else "没搜到，换个关键词")
        if results:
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
        self.lyric_worker = LyricWorker(self.results[row], self)
        self.lyric_worker.ok.connect(lambda text, r=row: self._on_lyric_ready(r, text))
        self.lyric_worker.fail.connect(self._on_lyric_fail)
        self.lyric_worker.start()

    def _on_lyric_ready(self, row: int, text: str) -> None:
        if row != self._pending:
            return
        if not text or not text.strip():
            self.preview.setPlainText("")
            self.status.setText("这条没有歌词，换一条试试")
            return
        head = [ln for ln in text.splitlines() if ln.strip()][:40]
        self._full_text = text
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

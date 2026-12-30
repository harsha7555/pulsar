"""Telegram notifier with automatic duplicate-alert deduplication and AUTO-mode button control."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests


@dataclass
class TelegramAction:
    kind: str
    payload: str = ""
    callback_id: str = ""
    user_id: str = ""


class TelegramNotifier:
    """Sends text and PNG alerts to Telegram with short-TTL duplicate suppression."""

    def __init__(self, cfg: Any, dedupe_ttl_sec: float = 30.0) -> None:
        self.cfg = cfg
        self.dedupe_ttl_sec = float(dedupe_ttl_sec)
        self._recent_sends: dict[str, float] = {}

        self.bot_token = str(
            getattr(cfg, "bot_token", None)
            or getattr(cfg, "token", None)
            or ""
        ).strip()
        self.channel_id = str(
            getattr(cfg, "channel_id", None)
            or getattr(cfg, "group_id", None)
            or getattr(cfg, "chat_id", None)
            or ""
        ).strip()
        self.chat_id = str(getattr(cfg, "chat_id", None) or self.channel_id).strip()
        self.auto_mode = True
        self.disable_manual_buttons = True

    def _target_chat_id(self) -> str:
        return self.channel_id or self.chat_id

    def _prune_dedupe(self, now: float) -> None:
        expired = [k for k, ts in self._recent_sends.items() if (now - ts) > self.dedupe_ttl_sec]
        for k in expired:
            self._recent_sends.pop(k, None)

    def _is_duplicate(self, key: str) -> bool:
        if self.dedupe_ttl_sec <= 0:
            return False
        now = time.monotonic()
        self._prune_dedupe(now)
        prev = self._recent_sends.get(key)
        if prev is not None and (now - prev) <= self.dedupe_ttl_sec:
            return True
        self._recent_sends[key] = now
        return False

    @staticmethod
    def _file_sha256(path: Path) -> str:
        try:
            return hashlib.sha256(path.read_bytes()).hexdigest()[:16]
        except Exception:
            return str(path)

    def send_text(
        self,
        text: str,
        reply_markup: dict[str, Any] | None = None,
        dedupe_key: str | None = None,
    ) -> bool:
        target = self._target_chat_id()
        if not self.bot_token or not target:
            return False
        key = dedupe_key or f"txt:{target}:{hashlib.sha256(text.encode('utf-8', 'ignore')).hexdigest()[:16]}"
        if self._is_duplicate(key):
            return False

        payload: dict[str, Any] = {"chat_id": target, "text": text}
        if reply_markup and not (self.auto_mode and self.disable_manual_buttons):
            payload["reply_markup"] = json.dumps(reply_markup)

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        try:
            resp = requests.post(url, json=payload, timeout=15)
            return resp.ok
        except Exception as exc:
            print(f"[Telegram send_text error] {exc}")
            return False

    def send_photo(
        self,
        photo_path: str | Path,
        caption: str = "",
        reply_markup: dict[str, Any] | None = None,
        dedupe_key: str | None = None,
    ) -> bool:
        target = self._target_chat_id()
        path = Path(photo_path)
        if not self.bot_token or not target or not path.exists():
            return False

        digest = self._file_sha256(path)
        cap_hash = hashlib.sha256(caption.encode("utf-8", "ignore")).hexdigest()[:12]
        key = dedupe_key or f"img:{target}:{digest}:{cap_hash}"
        if self._is_duplicate(key):
            return False

        data: dict[str, Any] = {"chat_id": target}
        if caption:
            data["caption"] = caption
        if reply_markup and not (self.auto_mode and self.disable_manual_buttons):
            data["reply_markup"] = json.dumps(reply_markup)

        url = f"https://api.telegram.org/bot{self.bot_token}/sendPhoto"
        try:
            with path.open("rb") as fh:
                resp = requests.post(url, data=data, files={"photo": (path.name, fh, "image/png")}, timeout=25)
            return resp.ok
        except Exception as exc:
            print(f"[Telegram send_photo error] {exc}")
            return False

    def send_png(
        self,
        photo_path: str | Path,
        caption: str = "",
        inline_buttons: Any = None,
        reply_markup: dict[str, Any] | None = None,
        dedupe_key: str | None = None,
        **_kwargs: Any,
    ) -> bool:
        """Compatibility wrapper expected by ExecReporterBot._emit_png."""
        markup = reply_markup
        if markup is None and inline_buttons and not (self.auto_mode and self.disable_manual_buttons):
            if isinstance(inline_buttons, dict):
                markup = inline_buttons
            else:
                markup = {"inline_keyboard": inline_buttons}
        return self.send_photo(
            photo_path=photo_path,
            caption=caption,
            reply_markup=markup,
            dedupe_key=dedupe_key,
        )

    def notify_scheduled(self, start_lbl: str, end_lbl: str) -> None:
        self.send_text(
            f"Pulsar AUTO scheduled: {start_lbl} -> {end_lbl} IST",
            dedupe_key=f"sched:{start_lbl}:{end_lbl}",
        )

    def answer_callback(self, callback_id: str, text: str = "AUTO mode active") -> None:
        if not self.bot_token or not callback_id:
            return
        url = f"https://api.telegram.org/bot{self.bot_token}/answerCallbackQuery"
        try:
            requests.post(url, json={"callback_query_id": callback_id, "text": text}, timeout=10)
        except Exception:
            pass

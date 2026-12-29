"""Telegram channel PNG uploader and interactive approval/command handler."""

from __future__ import annotations

import json
import uuid
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import TelegramConfig


@dataclass(frozen=True)
class TelegramAction:
    kind: str         # "confirm_yes", "confirm_no", "command"
    payload: str
    user_id: str
    callback_id: str = ""


class TelegramNotifier:
    """Zero-dependency Telegram Bot API client."""

    def __init__(self, cfg: TelegramConfig, timeout_sec: float = 10.0) -> None:
        self.cfg = cfg
        self.timeout_sec = timeout_sec
        self._offset = 0

    def _target_chat_ids(self) -> list[str]:
        """Return deduplicated targets across chat_id, group_id, channel_id, and admin_user_id."""
        raw_values = [
            getattr(self.cfg, "chat_id", ""),
            getattr(self.cfg, "group_id", ""),
            getattr(self.cfg, "channel_id", ""),
            getattr(self.cfg, "admin_user_id", ""),
        ]
        targets: list[str] = []
        for raw in raw_values:
            for item in str(raw or "").split(","):
                target = item.strip()
                if target and target not in targets:
                    targets.append(target)
        return targets

    @property
    def active(self) -> bool:
        return bool(self.cfg.enabled and self.cfg.bot_token and self._target_chat_ids())

    def _api_url(self, method: str) -> str:
        return f"https://api.telegram.org/bot{self.cfg.bot_token}/{method}"

    def _post_json(self, method: str, payload: dict[str, Any]) -> dict[str, Any]:
        req = urllib.request.Request(
            self._api_url(method),
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def send_png(
        self,
        png_path: str | Path,
        caption: str = "",
        inline_buttons: list[list[dict[str, str]]] | None = None,
    ) -> bool:
        targets = self._target_chat_ids()
        if not (self.cfg.enabled and self.cfg.bot_token and targets):
            return False

        photo_bytes = Path(png_path).read_bytes()
        filename = Path(png_path).name
        any_ok = False

        for chat_id in targets:
            boundary = f"----PulsarBot{uuid.uuid4().hex}"
            fields: dict[str, str] = {"chat_id": chat_id}
            if caption:
                fields["caption"] = caption[:1024]
            if inline_buttons:
                fields["reply_markup"] = json.dumps({"inline_keyboard": inline_buttons})

            parts: list[bytes] = []
            for k, v in fields.items():
                parts.append(
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode("utf-8")
                )
            parts.append(
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="photo"; filename="{filename}"\r\n'
                f"Content-Type: image/png\r\n\r\n".encode("utf-8")
            )
            parts.append(photo_bytes)
            parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))

            req = urllib.request.Request(
                self._api_url("sendPhoto"),
                data=b"".join(parts),
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                    if bool(json.loads(resp.read().decode("utf-8")).get("ok")):
                        any_ok = True
            except Exception as exc:
                print(f"[Telegram sendPhoto error to {chat_id}] {exc}")

        return any_ok

    def send_text(self, text: str) -> bool:
        targets = self._target_chat_ids()
        if not (self.cfg.enabled and self.cfg.bot_token and targets):
            return False

        any_ok = False
        for chat_id in targets:
            try:
                if bool(self._post_json("sendMessage", {"chat_id": chat_id, "text": text}).get("ok")):
                    any_ok = True
            except Exception as exc:
                print(f"[Telegram sendMessage error to {chat_id}] {exc}")
        return any_ok

    def answer_callback(self, callback_id: str, text: str) -> None:
        if not self.active or not callback_id:
            return
        try:
            self._post_json("answerCallbackQuery", {"callback_query_id": callback_id, "text": text})
        except Exception:
            pass

    def poll_actions(self) -> list[TelegramAction]:
        if not self.active:
            return []
        qs = urllib.parse.urlencode({"offset": self._offset, "timeout": 0, "limit": 20})
        try:
            with urllib.request.urlopen(f"{self._api_url('getUpdates')}?{qs}", timeout=self.timeout_sec) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except Exception:
            return []
        if not data.get("ok"):
            return []

        allowed_chats = set(self._target_chat_ids())
        actions: list[TelegramAction] = []
        for upd in data.get("result", []):
            self._offset = max(self._offset, int(upd["update_id"]) + 1)
            if "callback_query" in upd:
                cb = upd["callback_query"]
                uid = str(cb.get("from", {}).get("id", ""))
                if self.cfg.admin_user_id and uid != str(self.cfg.admin_user_id):
                    continue
                cdata = str(cb.get("data") or "")
                cb_id = str(cb.get("id") or "")
                if cdata.startswith("TAKE:"):
                    actions.append(TelegramAction("confirm_yes", cdata[5:], uid, cb_id))
                elif cdata.startswith("SKIP:"):
                    actions.append(TelegramAction("confirm_no", cdata[5:], uid, cb_id))
                continue

            msg = upd.get("message") or upd.get("channel_post")
            if msg and isinstance(msg.get("text"), str):
                uid = str(msg.get("from", {}).get("id", ""))
                chat_id = str(msg.get("chat", {}).get("id", ""))
                if msg.get("from") and self.cfg.admin_user_id and uid != str(self.cfg.admin_user_id):
                    continue
                if not msg.get("from") and allowed_chats and chat_id not in allowed_chats:
                    continue
                text = msg["text"].strip()
                if text.startswith("/"):
                    actions.append(TelegramAction("command", text, uid))
        return actions

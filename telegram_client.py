"""Telegram mesaj formatı ve konu (topic) bazlı gönderim."""
from __future__ import annotations

import html
import json
import logging
import os
import time
from datetime import date

import requests

from ai_filter import Analiz
from collectors.base import Item

log = logging.getLogger(__name__)

SEND_INTERVAL = 3.5  # saniye

TUR_EMOJI = {"STAJ": "💼", "BURS": "🎓", "YARIŞMA": "🏆", "BOOTCAMP": "🚀", "JUNIOR": "🧑‍💻"}


def _fmt_date(iso: str | None) -> str:
    if not iso:
        return "Belirtilmemiş"
    try:
        return date.fromisoformat(iso).strftime("%d.%m.%Y")
    except ValueError:
        return iso


def format_message(item: Item, a: Analiz) -> str:
    e = lambda s, quote=False: html.escape(s, quote=quote)  # metinde ' kaçışı gereksiz
    lines = [
        f"{TUR_EMOJI.get(a.tur, '📌')} <b>{e(a.tur or '')}</b> · <b>{e(item.title)}</b>",
        "",
        f"🏢 <b>Kaynak:</b> {e(item.source)}",
        f"👥 <b>Uygun sınıf:</b> {e(a.uygun_sinif or 'Belirtilmemiş')}",
        f"⏳ <b>Son tarih:</b> {e(_fmt_date(a.son_tarih))}",
        f"📍 <b>Katılım:</b> {e(a.katilim_sekli or 'Belirtilmemiş')}",
    ]
    if a.ozet:
        lines += ["", e(a.ozet)]
    lines += ["", f'🔗 <a href="{e(item.url, quote=True)}">İlana Git</a>']
    if a.etiketler:
        lines += ["", " ".join(e(t) for t in a.etiketler)]
    return "\n".join(lines)


def load_topic_map() -> dict[str, int]:
    raw = os.environ.get("TOPIC_MAP_JSON", "").strip()
    if not raw:
        return {}
    try:
        return {k: int(v) for k, v in json.loads(raw).items()}
    except (ValueError, AttributeError) as e:
        log.error("TOPIC_MAP_JSON okunamadı (geçerli JSON nesnesi olmalı): %s", e)
        return {}


def resolve_threads(konular: list[str], topic_map: dict[str, int]) -> list[tuple[str, int | None]]:
    """İlanın gideceği 1-2 (konu, message_thread_id) çifti. Eşleşme yoksa 'genel' veya ana sohbet."""
    out = [(k, topic_map[k]) for k in konular if k in topic_map]
    if not out:
        out = [("genel", topic_map.get("genel"))]
    # Aynı thread'e iki kez gönderme
    uniq, seen = [], set()
    for k, tid in out:
        if tid not in seen:
            seen.add(tid)
            uniq.append((k, tid))
    return uniq[:2]


class TelegramClient:
    def __init__(self, token: str, chat_id: str):
        self.url = f"https://api.telegram.org/bot{token}/sendMessage"
        self.chat_id = chat_id
        self._last = 0.0

    def send(self, text: str, thread_id: int | None) -> bool:
        wait = SEND_INTERVAL - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        payload = {"chat_id": self.chat_id, "text": text, "parse_mode": "HTML",
                   "link_preview_options": json.dumps({"is_disabled": True})}
        if thread_id is not None:
            payload["message_thread_id"] = thread_id
        for attempt in range(3):
            try:
                r = requests.post(self.url, data=payload, timeout=20)
            except requests.RequestException as e:
                # İstisna metni bot token'lı URL'yi içerebilir; yalnız türünü yaz.
                log.error("Telegram bağlantı hatası: %s", type(e).__name__)
                time.sleep(3)
                continue
            finally:
                self._last = time.monotonic()
            if r.ok:
                return True
            if r.status_code == 429:
                retry = r.json().get("parameters", {}).get("retry_after", 5)
                time.sleep(retry + 1)
                continue
            log.error("Telegram hatası %s: %s", r.status_code, r.text[:300])
            return False
        return False


def from_env() -> TelegramClient:
    return TelegramClient(os.environ["TELEGRAM_BOT_TOKEN"], os.environ["TELEGRAM_CHAT_ID"])

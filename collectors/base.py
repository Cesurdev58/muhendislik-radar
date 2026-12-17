"""Ortak ilan veri yapısı, URL normalizasyonu ve tarih ayrıştırma."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

TRACKING_PARAMS = {"fbclid", "gclid", "yclid", "mc_cid", "mc_eid", "igshid", "ref_src"}


def normalize_url(url: str) -> str:
    """utm_*, fbclid, gclid vb. takip parametrelerini ve #parçayı atar."""
    url = (url or "").strip()
    parts = urlsplit(url)
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in TRACKING_PARAMS
    ]
    path = parts.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, urlencode(query), ""))


def make_uid(url: str) -> str:
    return hashlib.sha256(normalize_url(url).encode("utf-8")).hexdigest()


@dataclass
class Item:
    source: str
    title: str
    url: str
    content: str = ""
    date: str = ""  # mümkünse ISO (YYYY-MM-DD), değilse ham metin
    uid: str = field(init=False)

    def __post_init__(self) -> None:
        self.title = clean_ws(self.title)
        self.content = clean_ws(self.content)
        self.url = normalize_url(self.url)
        self.uid = make_uid(self.url)

    @property
    def tkey(self) -> str | None:
        """Kaynak + normalize başlık anahtarı (aynı ilanın farklı URL'lerini yakalar).
        Başlık çok kısa/genelse None (yanlış birleştirmeyi önlemek için)."""
        t = normalize_title(self.title)
        if len(t) < 12:
            return None
        return hashlib.sha256(f"{self.source}|{t}".encode("utf-8")).hexdigest()


def normalize_title(title: str) -> str:
    """Küçük harf, Türkçe karakter sadeleştirme, noktalama/boşluk birleştirme."""
    t = (title or "").replace("İ", "i").replace("I", "ı").lower()
    t = t.translate(str.maketrans("çğıöşüâîû", "cgiosuaiu"))
    return " ".join(re.findall(r"[a-z0-9]+", t))


def clean_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


# ---- Tarih ayrıştırma -------------------------------------------------------
_AYLAR = {
    "oca": 1, "şub": 2, "sub": 2, "mar": 3, "nis": 4, "may": 5, "haz": 6,
    "tem": 7, "ağu": 8, "agu": 8, "eyl": 9, "eki": 10, "kas": 11, "ara": 12,
}
_TR_DATE = re.compile(r"(\d{1,2})\s+([A-Za-zÇĞİÖŞÜçğıöşü]{3,})\.?\s+(20\d\d)")
_NUM_DATE = re.compile(r"(\d{1,2})[./](\d{1,2})[./](20\d\d)")
_ISO_DATE = re.compile(r"(20\d\d)-(\d\d)-(\d\d)")


def parse_date(text) -> date | None:
    """'15 Ara 2026', '11 Aralık 2026', '17.12.2026', ISO, RFC822 veya epoch."""
    if text is None or text == "":
        return None
    if isinstance(text, (int, float)):
        return datetime.fromtimestamp(text, tz=timezone.utc).date()
    s = str(text).strip()
    try:
        if m := _ISO_DATE.search(s):
            return date(int(m[1]), int(m[2]), int(m[3]))
        if m := _TR_DATE.search(s):
            ay = _AYLAR.get(m[2][:3].lower().replace("i̇", "i"))
            if ay:
                return date(int(m[3]), ay, int(m[1]))
        if m := _NUM_DATE.search(s):
            return date(int(m[3]), int(m[2]), int(m[1]))
        return parsedate_to_datetime(s).date()
    except (ValueError, TypeError, IndexError):
        return None


def iso_or_raw(text) -> str:
    d = parse_date(text)
    return d.isoformat() if d else clean_ws(str(text or ""))

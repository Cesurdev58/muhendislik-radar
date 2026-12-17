"""9 kaynağın toplayıcıları, detay metni yardımcısı ve kaba ön filtre.

Her toplayıcı list[Item] döndürür. collect_all() bir kaynak hata verse bile
diğerlerini çalıştırmaya devam eder.
"""
from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

from .base import Item, clean_ws, iso_or_raw, parse_date

log = logging.getLogger(__name__)

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
TIMEOUT = 25
DETAIL_TIMEOUT = 8  # detay sayfaları için kısa zaman aşımı

_session = requests.Session()
_session.headers.update({"User-Agent": UA, "Accept-Language": "tr,en;q=0.8"})


def _get(url: str, timeout: float = TIMEOUT) -> requests.Response:
    r = _session.get(url, timeout=timeout)
    r.raise_for_status()
    return r


def _soup(url: str, timeout: float = TIMEOUT) -> tuple[BeautifulSoup, str]:
    r = _get(url, timeout)
    return BeautifulSoup(r.text, "html.parser"), r.url


def _html_to_text(html: str, limit: int = 1500) -> str:
    return clean_ws(BeautifulSoup(html or "", "html.parser").get_text(" "))[:limit]


def _rss_items(source: str, url: str) -> list[Item]:
    root = ET.fromstring(_get(url).content)
    items = []
    for it in root.iter("item"):
        title = it.findtext("title") or ""
        link = it.findtext("link") or ""
        desc = it.findtext("description") or ""
        encoded = it.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") or ""
        if title and link:
            items.append(Item(source, title, link, _html_to_text(desc or encoded),
                              iso_or_raw(it.findtext("pubDate"))))
    return items


# ---- Kaynaklar --------------------------------------------------------------
def collect_ab_ilan() -> list[Item]:
    return _rss_items("AB İlan", "https://ab-ilan.com/feed/")


def collect_tubitak() -> list[Item]:
    soup, base = _soup("https://tubitak.gov.tr/tr/duyuru")
    items = []
    for row in soup.select("div.views-row"):
        a = row.select_one(".views-field-title a[href]")
        if not a:
            continue
        t = row.select_one("time[datetime]")
        items.append(Item("TÜBİTAK", a.get_text(" ", strip=True), urljoin(base, a["href"]),
                          date=iso_or_raw(t["datetime"] if t else "")))
    return items


def collect_sivas() -> list[Item]:
    soup, base = _soup("https://muhendislik.sivas.edu.tr/tum-haberler?tur=duyuru")
    items = []
    for card in soup.select("article.sbtu-archive-card"):
        a = card.select_one(".sbtu-archive-title a[href]") or card.select_one("a[href*='/hdetay/']")
        if not a or "/hdetay/" not in a["href"]:
            continue
        d = card.select_one(".sbtu-archive-date")
        cat = card.select_one(".sbtu-archive-cat")
        items.append(Item("SBTÜ Mühendislik", a.get_text(" ", strip=True), urljoin(base, a["href"]),
                          content=f"Bölüm: {cat.get_text(strip=True)}" if cat else "",
                          date=iso_or_raw(d.get_text(" ", strip=True) if d else "")))
    return items


def collect_etkinkampus() -> list[Item]:
    try:  # Sitenin kendi RSS akışı daha temiz; olmazsa HTML'e düş.
        items = _rss_items("Etkin Kampüs", "https://etkinkampus.com/rss.xml")
        if items:
            return items
    except Exception as e:  # noqa: BLE001
        log.warning("Etkin Kampüs RSS başarısız, HTML deneniyor: %s", e)
    soup, base = _soup("https://etkinkampus.com/topluluk/blog")
    seen, items = set(), []
    for a in soup.select("a[href*='/topluluk/blog/']"):
        href = urljoin(base, a["href"])
        title = a.get_text(" ", strip=True)
        if href in seen or len(title) < 15:
            continue
        seen.add(href)
        items.append(Item("Etkin Kampüs", title, href))
    return items


CODERSPACE_CATEGORIES = {"bootcamp", "hackathon", "hiring-challenge", "meet-up",
                         "yetenek-programi", "web3"}


def collect_coderspace(limit: int = 18) -> list[Item]:
    soup, base = _soup("https://coderspace.io/etkinlikler")
    # Her kartta önce metinsiz görsel linki, sonra başlık linki geliyor: aynı href'in
    # tüm linklerinden en iyi başlığı (heading > link metni > img alt) topla.
    order: list[str] = []
    titles: dict[str, str] = {}
    for a in soup.select("a[href*='/etkinlikler/']"):
        m = re.search(r"/etkinlikler/([^/?#]+)/?$", a["href"])
        if not m or m[1] in CODERSPACE_CATEGORIES:
            continue
        href = urljoin(base, a["href"])
        if href not in titles:
            order.append(href)
            titles[href] = ""
        h = a.find(["h2", "h3", "h4", "h5", "strong"])
        img = a.find("img", alt=True)
        cand = (h.get_text(" ", strip=True) if h else "") or a.get_text(" ", strip=True) \
            or (img["alt"].strip() if img else "") or a.get("title", "")
        if len(cand) > len(titles[href]) and len(cand) < 200:
            titles[href] = cand
    return [Item("Coderspace", titles[h], h) for h in order[:limit]]


def collect_t3vakfi() -> list[Item]:
    soup, base = _soup("https://www.t3vakfi.org/tr/")
    seen, items = set(), []
    for a in soup.select("a[href*='/tr/haberler/']"):
        href = urljoin(base, a["href"].strip())
        text = a.get_text(" ", strip=True)
        d = parse_date(text)
        if href in seen or not d:  # yalnız tarihli haber/duyuru akışı
            continue
        seen.add(href)
        h = a.find(["h2", "h3", "h4", "h5", "h6"])
        title = h.get_text(" ", strip=True) if h else re.sub(
            r"^.*?20\d\d\s+\d\d:\d\d\s*", "", text)
        items.append(Item("T3 Vakfı", title, href, date=d.isoformat()))
    return items


def collect_toptalent() -> list[Item]:
    soup, base = _soup("https://toptalent.co/yetenek-programlari")
    items = []
    for card in soup.select("div.jobitem"):
        text = card.get_text(" ", strip=True)
        if "Yayına Alındığında Haber Ver" in text:
            continue  # başvuruya kapalı program
        a = card.select_one("a.position[href]") or card.select_one("a[href]")
        t = card.select_one(".ff-pnova-b")
        if not a or not t:
            continue
        media = card.select_one(".media-body")
        meta = clean_ws(media.get_text(" ", strip=True).replace(t.get_text(" ", strip=True), "")) if media else ""
        badge = card.select_one("[class*='badge']")
        content = " · ".join(x for x in [meta, badge.get_text(strip=True) if badge else ""] if x)
        items.append(Item("TopTalent", t.get_text(" ", strip=True), urljoin(base, a["href"]), content))
    return items


# --- JSON iş ilanı API'leri --------------------------------------------------
LEVEL_RE = re.compile(r"\b(intern(ship)?s?|junior|students?|trainees?|working student|entry[- ]level|entry)\b", re.I)

_DE_WORDS = {"und", "der", "die", "das", "wir", "für", "mit", "sie", "ihre", "eine", "zur", "bei",
             "auf", "ist", "dich", "deine", "unser", "unsere", "suchen", "aufgaben", "kenntnisse"}
_EN_WORDS = {"and", "the", "you", "we", "our", "with", "for", "your", "will", "are", "team", "experience"}
_TR_CHARS = set("çğışöüÇĞİŞÖÜ")


# Belirgin Fransızca/Hollandaca ilan işaretleri (başlıkta)
FR_NL_RE = re.compile(
    r"^\s*stage\b|\bstage\s*[:\-–]|\balternance\b|\binspecteur\b|\bstagiaire?\b|\bstagiair\b|"
    r"\bafstudeer|\bvacature\b|\bmedewerker\b|\bh/f\b|\bf/h\b|\bm/v/x\b|\bm/v\b|"
    r"\bingénieur|\bdéveloppeur|\bchargé\b|\bassistant\(e\)", re.I)


def _lang_ok(title: str, text: str) -> bool:
    """Kaba dil tespiti: yalnız İngilizce veya Türkçe ilanları kabul et."""
    if re.search(r"\(m/w/d\)|\(w/m/d\)|\(m/f/d\)|\(d/m/w\)", title, re.I):
        return False
    if FR_NL_RE.search(title):
        return False
    words = re.findall(r"[a-zäöüßçğış]+", f"{title} {text}"[:2500].lower())
    de = sum(w in _DE_WORDS for w in words)
    en = sum(w in _EN_WORDS for w in words)
    tr = sum(ch in _TR_CHARS for ch in text[:2500]) > 15
    return tr or en > de * 1.5


NON_ENG_RE = re.compile(
    r"\b(marketing|creator|content|sales|recruit(er|ing|ment)?|social media|copywrit(er|ing)|"
    r"account(ant|ing)|finance|hr|human resources|customer (success|service|support)|"
    r"business development|public relations|pr manager|communications?)\b", re.I)


def collect_arbeitnow() -> list[Item]:
    data = _get("https://www.arbeitnow.com/api/job-board-api").json().get("data", [])
    items = []
    for j in data:
        title = j.get("title", "")
        meta = " ".join([title, *j.get("tags", []), *j.get("job_types", [])])
        if not LEVEL_RE.search(meta) or NON_ENG_RE.search(meta):
            continue
        desc = _html_to_text(j.get("description", ""), 1500)
        if not _lang_ok(title, desc):
            continue
        loc = j.get("location", "")
        remote = "Remote" if j.get("remote") else ""
        content = f"{j.get('company_name', '')} · {loc} {remote} · {desc}"
        items.append(Item("Arbeitnow", title, j.get("url", ""), content, iso_or_raw(j.get("created_at"))))
    return items


def collect_remotive() -> list[Item]:
    data = _get("https://remotive.com/api/remote-jobs?category=software-dev").json().get("jobs", [])
    items = []
    for j in data:
        title = j.get("title", "")
        meta = " ".join([title, j.get("job_type", ""), *j.get("tags", [])])
        if not LEVEL_RE.search(meta):
            continue
        desc = _html_to_text(j.get("description", ""), 1500)
        content = (f"{j.get('company_name', '')} · Konum: {j.get('candidate_required_location', '')}"
                   f" · {j.get('job_type', '')} · {desc}")
        items.append(Item("Remotive", title, j.get("url", ""), content, iso_or_raw(j.get("publication_date"))))
    return items


COLLECTORS = {
    "AB İlan": collect_ab_ilan,
    "TÜBİTAK": collect_tubitak,
    "SBTÜ Mühendislik": collect_sivas,
    "Etkin Kampüs": collect_etkinkampus,
    "Coderspace": collect_coderspace,
    "T3 Vakfı": collect_t3vakfi,
    "TopTalent": collect_toptalent,
    "Arbeitnow": collect_arbeitnow,
    "Remotive": collect_remotive,
}


def collect_all() -> tuple[dict[str, list[Item]], dict[str, str]]:
    """Tüm kaynakları paralel toplar. (sonuçlar, hatalar) döndürür."""
    results: dict[str, list[Item]] = {}
    errors: dict[str, str] = {}

    def run(name):
        try:
            return name, COLLECTORS[name](), None
        except Exception as e:  # noqa: BLE001 — bir kaynak diğerlerini durdurmasın
            return name, [], f"{type(e).__name__}: {e}"[:200]

    with ThreadPoolExecutor(max_workers=6) as ex:
        for name, items, err in ex.map(run, COLLECTORS):
            results[name] = items
            if err:
                errors[name] = err
                log.warning("%s başarısız: %s", name, err)
    return results, errors


# ---- Detay metni ------------------------------------------------------------
def fetch_detail_text(url: str, limit: int = 1500) -> str:
    """Detay sayfasından kısa ana metin çeker (nav/footer/script atılır)."""
    try:
        soup, _ = _soup(url, DETAIL_TIMEOUT)
    except Exception as e:  # noqa: BLE001
        log.info("Detay alınamadı %s: %s", url, e)
        return ""
    for t in soup(["script", "style", "noscript", "nav", "header", "footer", "form", "svg", "iframe"]):
        t.decompose()
    main = soup.find("article") or soup.find("main") or soup.body or soup
    text = clean_ws(main.get_text(" "))
    if len(text) < 200 and main is not soup:  # article çok kısaysa tüm sayfa
        text = clean_ws(soup.get_text(" "))
    return text[:limit]


def enrich_missing_content(items: list[Item], min_len: int = 80, workers: int = 6) -> int:
    """İçeriği boş/çok kısa olan ilanların detay metnini doldurur. Doldurulan sayısını döndürür."""
    targets = [it for it in items if len(it.content) < min_len]

    def fill(it: Item):
        text = fetch_detail_text(it.url)
        if text:
            it.content = clean_ws(f"{it.content} {text}") if it.content else text
            return 1
        return 0

    with ThreadPoolExecutor(max_workers=workers) as ex:
        return sum(ex.map(fill, targets))


# ---- Boş başlık koruması ----------------------------------------------------
_SITE_SUFFIX = re.compile(r"\s*[|–—-]\s*[^|–—-]{2,40}$")


def _meaningful(title: str) -> bool:
    """En az 6 karakter ve en az bir 4+ harfli kelime (tek kelimelik gerçek başlıklar geçer)."""
    return len((title or "").strip()) >= 6 and bool(re.search(r"[A-Za-zÇĞİÖŞÜçğıöşü]{4,}", title))


def _title_from_slug(url: str) -> str:
    slug = [p for p in urlsplit(url).path.split("/") if p]
    if not slug:
        return ""
    words = [w for w in re.split(r"[-_]+", slug[-1]) if w and not re.fullmatch(r"\d{3,}|[0-9a-f]{8,}", w)]
    return " ".join(words).capitalize()


def _title_from_detail(url: str) -> str:
    try:
        soup, _ = _soup(url, DETAIL_TIMEOUT)
    except Exception:  # noqa: BLE001
        return ""
    h1 = soup.find("h1")
    if h1 and _meaningful(h1.get_text(" ", strip=True)):
        return clean_ws(h1.get_text(" ", strip=True))
    og = soup.find("meta", property="og:title")
    if og and og.get("content") and _meaningful(og["content"]):
        return clean_ws(_SITE_SUFFIX.sub("", og["content"]))
    if soup.title and soup.title.string:
        return clean_ws(_SITE_SUFFIX.sub("", soup.title.string))
    return ""


def ensure_titles(items: list[Item]) -> tuple[list[Item], int, int]:
    """Başlığı boş/anlamsız ilanlara detay sayfası (h1/title) veya URL slug'ından başlık üretir.
    Hâlâ anlamlı başlık çıkmayanları atlar. (ilanlar, düzeltilen, atlanan) döndürür."""
    targets = [it for it in items if not _meaningful(it.title)]
    if not targets:
        return items, 0, 0
    with ThreadPoolExecutor(max_workers=6) as ex:
        detail_titles = list(ex.map(lambda it: _title_from_detail(it.url), targets))
    for it, dt in zip(targets, detail_titles):
        it.title = dt if _meaningful(dt) else _title_from_slug(it.url)
    kept = [it for it in items if _meaningful(it.title)]
    fixed = sum(1 for it in targets if _meaningful(it.title))
    return kept, fixed, len(items) - len(kept)


# ---- Kaba ön filtre ---------------------------------------------------------
REJECT_RE = re.compile(
    r"ihale|satın ?alma|kadro|kadrolu|sözleşmeli personel|personel alım|öğretim (üyesi|elemanı) alım|"
    r"akademik personel|norm kadro|\bsenior\b|\bsr\.?\s|\bprincipal\b|\bstaff engineer\b|"
    r"\bhead of\b|\bdirector\b|\bmüdür|\blead\b|team ?lead",
    re.I,
)


def prefilter(items: list[Item], max_age_days: int = 120) -> list[Item]:
    """İhale/kadro/kıdemli ilanları ve yayın tarihi çok eski olanları eler."""
    cutoff = date.today() - timedelta(days=max_age_days)
    out = []
    for it in items:
        if REJECT_RE.search(it.title):
            continue
        d = parse_date(it.date)
        if d and d < cutoff:
            continue
        out.append(it)
    return out

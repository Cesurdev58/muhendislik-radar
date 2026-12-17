"""Geçici: kaynak erişilebilirlik testi (tur 2). Ana bot kodu değildir."""
import json
import re
import sys
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")

SOURCES = [
    ("sivas-duyuru", "https://muhendislik.sivas.edu.tr/tum-haberler?tur=duyuru"),
    ("coderspace-etk", "https://coderspace.io/etkinlikler"),
    ("toptalent", "https://toptalent.co/yetenek-programlari"),
    ("kariyer-tubitak", "https://kariyer.tubitak.gov.tr/"),
    ("bmo", "https://www.bmo.org.tr/"),
    ("t3vakfi", "https://www.t3vakfi.org/"),
]

BLOCK_MARKERS = ["cf-chl", "challenge-platform", "just a moment", "attention required",
                 "cf-browser-verification", "access denied", "ddos-guard"]
JS_MARKERS = ["enable javascript", "you need to enable javascript", "__next_data__",
              'id="__nuxt"', 'id="root"></div>', 'id="app"></div>', "ng-version"]

AYLAR = "ocak|şubat|mart|nisan|mayıs|haziran|temmuz|ağustos|eylül|ekim|kasım|aralık|oca|şub|mar|nis|may|haz|tem|ağu|eyl|eki|kas|ara"
DATE_RE = re.compile(
    rf"\b(\d{{1,2}}[./-]\d{{1,2}}[./-]20\d\d|20\d\d-\d\d-\d\d|\d{{1,2}}\s+(?:{AYLAR})[a-zçğıöşü]*\s+20\d\d|(?:{AYLAR})[a-zçğıöşü]*\s+\d{{1,2}},?\s+20\d\d)",
    re.I)


def fetch(url):
    return requests.get(url, headers={"User-Agent": UA, "Accept-Language": "tr,en;q=0.8"},
                        timeout=25)


def analyze(name, url):
    row = {"kaynak": name}
    try:
        r = fetch(url)
    except Exception as e:  # noqa: BLE001
        row.update(status="HATA", hata=f"{type(e).__name__}: {e}"[:200])
        return row
    low = r.text.lower()
    row.update(
        status=r.status_code,
        final_url=r.url,
        cloudflare="cloudflare" in r.headers.get("server", "").lower() or "cf-ray" in r.headers,
        engel=[m for m in BLOCK_MARKERS if m in low],
        js=[m for m in JS_MARKERS if m in low],
        boyut_kb=len(r.content) // 1024,
    )
    soup = BeautifulSoup(r.text, "html.parser")
    for t in soup(["script", "style", "noscript"]):
        t.decompose()
    row["gorunur_metin_kb"] = len(soup.get_text(" ", strip=True)) // 1024
    links = []
    seen = set()
    for a in soup.find_all("a", href=True):
        txt = a.get_text(" ", strip=True)
        href = urljoin(r.url, a["href"])
        if len(txt) >= 20 and href not in seen:
            seen.add(href)
            # tarih: link metninde veya ebeveyn kartında
            ctx = (a.parent.get_text(" ", strip=True) if a.parent else "") + " " + txt
            d = DATE_RE.findall(ctx)
            links.append({"t": txt[:110], "href": href[:140], "tarih": d[:2]})
    row["link_sayisi"] = len(links)
    row["tum_tarihler"] = sorted(set(DATE_RE.findall(soup.get_text(" ", strip=True))))[:40]
    row["linkler"] = links
    return row


def main():
    only = sys.argv[1:]
    for name, url in SOURCES:
        if only and name not in only:
            continue
        print(json.dumps(analyze(name, url), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()

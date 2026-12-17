"""Gemini ile ilanları 6'şarlı toplu analiz eder; Pydantic şemasıyla JSON döner."""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import date
from typing import Literal, Optional

from google import genai
from google.genai import types
from pydantic import BaseModel, Field, ValidationError

from collectors.base import Item, parse_date

log = logging.getLogger(__name__)

BATCH_SIZE = 8
REQUEST_TIMEOUT_MS = 90_000  # tek Gemini isteği en fazla 90 sn
RATE_LIMIT_WAITS = (15, 30)  # 429/503/504 için en fazla 2 kısa bekleme
RETRY_WAIT_CODES = ("429", "RESOURCE_EXHAUSTED", "503", "UNAVAILABLE", "504", "DEADLINE_EXCEEDED")

Tur = Literal["STAJ", "BURS", "YARIŞMA", "BOOTCAMP", "JUNIOR"]
Konu = Literal["burslar", "yarisma_hackathon", "bilgisayar_yazilim", "elektrik_elektronik",
               "makine_mekatronik", "endustri_isletme", "insaat_diger", "savunma_sanayii"]
KONULAR = set(Konu.__args__)


class Analiz(BaseModel):
    id: int = Field(description="Girdideki ilan numarası")
    uygun: bool
    gerekce: str = Field(description="Uygun/uygun değil kararının tek cümlelik nedeni")
    tur: Optional[Tur] = None
    konular: list[Konu] = Field(default_factory=list, description="1-2 konu anahtarı")
    uygun_sinif: Optional[str] = Field(None, description="Ör. '3. ve 4. sınıf', 'Tüm sınıflar', 'Yeni mezun'")
    son_tarih: Optional[str] = Field(None, description="YYYY-MM-DD; bilinmiyorsa null")
    katilim_sekli: Optional[str] = Field(None, description="'Çevrimiçi', 'Hibrit' veya şehir adı")
    ozet: Optional[str] = Field(None, description="En fazla 2 cümle Türkçe özet")
    etiketler: list[str] = Field(default_factory=list, description="2-4 kısa hashtag, # ile")


class BatchSonuc(BaseModel):
    sonuclar: list[Analiz]


SYSTEM = """Sen Türkiye'deki mühendislik lisans öğrencileri için fırsat seçen bir editörsün.
Bugünün tarihi: {today}.

Her ilan için karar ver: mühendislik/teknoloji öğrencisinin başvurabileceği somut bir
STAJ, BURS, YARIŞMA (hackathon dahil), BOOTCAMP (eğitim/akademi/yetenek programı) veya
JUNIOR/yeni mezun pozisyonu mu?

Kesin kurallar:
- Son başvuru tarihi bugünden önceyse uygun=false.
- Etkinlik/program tarihi tamamen geçmişse uygun=false.
- Haber, etkinlik raporu ("gerçekleşti", "tamamlandı", "ziyaret etti"), anma, genel duyuru,
  akademisyenlere yönelik proje çağrısı, ihale, kadro/personel alımı, kıdemli (senior) pozisyon,
  lise öğrencilerine özel program → uygun=false.
- Mühendislik dışı staj/iş ilanları KESİNLİKLE uygun=false: pazarlama/marketing, içerik üretimi
  (creator, content), sosyal medya, satış/sales, İK/recruiter, muhasebe/finans, hukuk, tasarım-dışı
  idari işler, çağrı merkezi vb. Şirket teknoloji şirketi olsa bile pozisyon mühendislik/yazılım/
  donanım/veri değilse uygun=false.
- Aktif başvuru, açık çağrı veya yaklaşan kayıt tarihi İÇERMEYEN salt haber, basın bülteni,
  röportaj, tanıtım yazısı veya geçmiş etkinlik özeti → uygun=false. Bir haberin uygun olabilmesi
  için metinde öğrencilerin şimdi başvurabileceği/kayıt olabileceği açıkça yazmalı.
- Kurumlara, üniversitelere, akademisyenlere, öğretmenlere, okullara, belediyelere/STK'lara veya
  şirketlere yönelik proje destek/hibe çağrıları KESİNLİKLE uygun=false. Örnek: TÜBİTAK 4004, 4005,
  4006, 4007, 1001, 1003, 1501, 1507, 1505, 1511, 1602, 2232, ERA/Horizon ortaklık çağrıları,
  KOSGEB ve kalkınma ajansı destekleri. Başvuru süresi uzatıldı duyuruları da bu çağrılar için ise false.
- Yalnız doğrudan LİSANS ÖĞRENCİSİNİN kendisinin başvurabileceği fırsatları kabul et: burs ve
  bursiyerlik (ör. TÜBİTAK 2205, 2209-A/B, 2247-C STAR), staj, kış/yaz okulu, eğitim/bootcamp,
  yarışma/hackathon, junior/yeni mezun pozisyonu.
- Bilgi yetersizse ve ilan açıkça başvuru almıyorsa uygun=false.
- Uydurma bilgi yazma; bilinmeyen alanı null bırak.

Uygun ilanlar için:
- tur: STAJ / BURS / YARIŞMA / BOOTCAMP / JUNIOR
- konular: şu anahtarlardan en az 1, en fazla 2: burslar, yarisma_hackathon, bilgisayar_yazilim,
  elektrik_elektronik, makine_mekatronik, endustri_isletme, insaat_diger, savunma_sanayii
- uygun_sinif: kimler başvurabilir (kısa)
- son_tarih: YYYY-MM-DD (metinde yoksa null)
- katilim_sekli: "Çevrimiçi", "Hibrit" veya şehir adı (ör. "İstanbul"); bilinmiyorsa null
- ozet: en fazla 2 cümle, Türkçe, sade
- etiketler: 2-4 kısa Türkçe hashtag (#staj gibi, boşluksuz)
Başvuru metni/taslağı üretme. Her ilan için girdideki id ile tam bir sonuç döndür."""


def _item_payload(i: int, it: Item) -> dict:
    return {"id": i, "kaynak": it.source, "baslik": it.title, "yayin_tarihi": it.date or None,
            "url": it.url, "metin": it.content[:1400]}


class GeminiFilter:
    def __init__(self, api_key: str, model: str):
        self.client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                timeout=REQUEST_TIMEOUT_MS,
                retry_options=types.HttpRetryOptions(attempts=1),  # yeniden denemeyi biz yönetiyoruz
            ),
        )
        self.model = model

    def _call(self, batch: list[Item]) -> BatchSonuc:
        today = date.today()
        prompt = json.dumps([_item_payload(i, it) for i, it in enumerate(batch)], ensure_ascii=False)
        config = types.GenerateContentConfig(
            system_instruction=SYSTEM.format(today=today.strftime("%Y-%m-%d (%A)")),
            response_mime_type="application/json",
            response_json_schema=BatchSonuc.model_json_schema(),
            temperature=0.2,
        )
        last_err = None
        rate_waits = list(RATE_LIMIT_WAITS)
        other_retries = 1
        attempt = 0
        while True:
            attempt += 1
            try:
                resp = self.client.models.generate_content(model=self.model, contents=prompt, config=config)
                return BatchSonuc.model_validate_json(resp.text)
            except ValidationError as e:
                last_err = e
                log.warning("Gemini JSON şemaya uymadı (deneme %d): %s", attempt, str(e)[:200])
                if other_retries <= 0:
                    break
                other_retries -= 1
            except Exception as e:  # noqa: BLE001 — ağ/kota/zaman aşımı
                last_err = e
                msg = str(e)
                if any(k in msg for k in ("API key", "API_KEY", "PERMISSION_DENIED", "NOT_FOUND", "not found")):
                    raise  # yeniden denemek anlamsız
                if any(c in msg for c in RETRY_WAIT_CODES):
                    code = next(c for c in RETRY_WAIT_CODES if c in msg)
                    if not rate_waits:
                        log.warning("Gemini %s: bekleme hakkı bitti, batch geçiliyor", code)
                        break
                    wait = rate_waits.pop(0)
                    log.warning("Gemini %s (deneme %d), %ds bekleniyor", code, attempt, wait)
                    time.sleep(wait)
                    continue
                if other_retries <= 0:
                    break
                other_retries -= 1
                log.warning("Gemini hatası (deneme %d), 4s sonra tekrar: %s: %s",
                            attempt, type(e).__name__, msg[:200])
                time.sleep(4)
        raise RuntimeError(f"Gemini batch başarısız: {last_err}")

    def analyze(self, items: list[Item]) -> tuple[list[tuple[Item, Analiz]], list[Item], list[Item]]:
        """(uygunlar, uygun_değiller, analiz_edilemeyenler) döndürür."""
        today = date.today()
        ok, rejected, failed = [], [], []
        total = (len(items) + BATCH_SIZE - 1) // BATCH_SIZE
        for start in range(0, len(items), BATCH_SIZE):
            batch = items[start:start + BATCH_SIZE]
            no = start // BATCH_SIZE + 1
            print(f"  Gemini batch {no}/{total} ({len(batch)} ilan)...", flush=True)
            t0 = time.monotonic()
            try:
                res = self._call(batch)
                print(f"    tamam ({time.monotonic() - t0:.1f} sn)", flush=True)
            except Exception as e:  # noqa: BLE001
                log.error("Batch %d atlandı: %s", start // BATCH_SIZE + 1, str(e)[:300])
                failed.extend(batch)
                continue
            by_id = {a.id: a for a in res.sonuclar}
            for i, it in enumerate(batch):
                a = by_id.get(i)
                if a is None:
                    failed.append(it)
                    continue
                a = _sanitize(a, today)
                (ok.append((it, a)) if a.uygun else rejected.append(it))
        return ok, rejected, failed


def _sanitize(a: Analiz, today: date) -> Analiz:
    """Modelin çıktısını kod tarafında da güvenceye al."""
    d = parse_date(a.son_tarih) if a.son_tarih else None
    a.son_tarih = d.isoformat() if d else None
    if d and d < today:
        a.uygun = False
        a.gerekce = f"Son tarih geçmiş ({d.isoformat()})"
    konular = [k for k in dict.fromkeys(a.konular) if k in KONULAR][:2]
    if a.uygun and (not konular or not a.tur):
        a.uygun = False
        a.gerekce = "Konu veya tür belirlenemedi"
    a.konular = konular
    tags = []
    for t in a.etiketler:
        t = "#" + "".join(ch for ch in t.lstrip("#") if ch.isalnum() or ch == "_")
        if len(t) > 1 and t not in tags:
            tags.append(t)
    a.etiketler = tags[:4]
    if a.ozet:
        a.ozet = a.ozet.strip()
    return a


def from_env() -> GeminiFilter:
    return GeminiFilter(os.environ["GEMINI_API_KEY"], os.environ["GEMINI_MODEL"])

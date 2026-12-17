"""Mühendislik Radar v1: topla → ön filtre → Gemini → Telegram.

DRY_RUN=true python main.py  → Telegram'a göndermez, seen_items.json'a dokunmaz.
"""
from __future__ import annotations

import json
import logging
import os
import sys
from datetime import datetime
from itertools import zip_longest
from pathlib import Path

from dotenv import load_dotenv

sys.stdout.reconfigure(line_buffering=True)  # print çıktıları anlık görünsün (-u ile aynı etki)

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")  # mevcut ortam değişkenlerini ezmez (DRY_RUN dışarıdan verilebilir)

import ai_filter  # noqa: E402
import telegram_client  # noqa: E402
from collectors.base import Item  # noqa: E402
from collectors.sources import collect_all, enrich_missing_content, ensure_titles, prefilter  # noqa: E402

SEEN_FILE = ROOT / "seen_items.json"
SEEN_LIMIT = 2000

logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
log = logging.getLogger("radar")


def env_bool(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "evet"}


def env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


def load_seen() -> list[dict]:
    if not SEEN_FILE.exists():
        return []
    try:
        data = json.loads(SEEN_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, OSError):
        log.warning("seen_items.json okunamadı, boş kabul ediliyor")
        return []


def save_seen(seen: list[dict], new_items: list[Item]) -> None:
    """Her kayıt: uid (temiz URL özeti), tk (kaynak+başlık özeti, varsa), t (zaman)."""
    now = datetime.now().isoformat(timespec="seconds")
    known = {s["uid"] for s in seen}
    for it in new_items:
        if it.uid in known:
            continue
        known.add(it.uid)
        rec = {"uid": it.uid, "t": now}
        if it.tkey:
            rec["tk"] = it.tkey
        seen.append(rec)
    seen = seen[-SEEN_LIMIT:]
    tmp = SEEN_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(seen, ensure_ascii=False, indent=0), encoding="utf-8")
    tmp.replace(SEEN_FILE)


def round_robin(pairs, key):
    """Kaynakları dengeli dağıtmak için kaynak bazında sırayla seç."""
    groups: dict[str, list] = {}
    for p in pairs:
        groups.setdefault(key(p), []).append(p)
    return [p for row in zip_longest(*groups.values()) for p in row if p is not None]


def main() -> int:
    dry_run = env_bool("DRY_RUN")
    max_posts = env_int("MAX_POSTS_PER_RUN", 12)
    max_age = env_int("MAX_AGE_DAYS", 120)
    max_ai = env_int("MAX_AI_ITEMS", 24)

    required = ["GEMINI_API_KEY", "GEMINI_MODEL"]
    if not dry_run:
        required += ["TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "TOPIC_MAP_JSON"]
    missing = [k for k in required if not os.environ.get(k, "").strip()]

    print(f"== Mühendislik Radar v1 {'(DRY RUN)' if dry_run else ''} ==")

    # 1) Topla
    results, errors = collect_all()
    print("\n[1] Kaynaklardan çekilen ilan sayısı")
    for name, items in results.items():
        print(f"  {name:<18} {len(items):>4}" + (f"   HATA: {errors[name]}" if name in errors else ""))
    collected = [it for items in results.values() for it in items]
    collected, fixed_titles, dropped_titles = ensure_titles(collected)
    # Tekilleştirme: aynı URL veya aynı kaynak + aynı normalize başlık (ör. Arbeitnow şehir kopyaları)
    all_items: dict[str, Item] = {}
    run_tkeys: set[str] = set()
    dup_title = 0
    for it in collected:
        if it.uid in all_items:
            continue
        if it.tkey and it.tkey in run_tkeys:
            dup_title += 1
            continue
        all_items[it.uid] = it
        if it.tkey:
            run_tkeys.add(it.tkey)
    print(f"  {'TOPLAM (tekil)':<18} {len(all_items):>4}   (aynı başlık kopyası: {dup_title},"
          f" başlığı tamamlanan: {fixed_titles}, başlıksız atlanan: {dropped_titles})")

    # 2) Görülenleri çıkar + ön filtre
    seen = load_seen()
    first_run = not seen
    seen_uids = {s["uid"] for s in seen}
    seen_tkeys = {s["tk"] for s in seen if s.get("tk")}
    fresh = [it for it in all_items.values()
             if it.uid not in seen_uids and not (it.tkey and it.tkey in seen_tkeys)]
    candidates = prefilter(fresh, max_age_days=max_age)
    passed = {c.uid for c in candidates}
    prefiltered_out = [it for it in fresh if it.uid not in passed]
    print(f"\n[2] Yeni (görülmemiş): {len(fresh)} → ön filtreden geçen: {len(candidates)}"
          f"  (ihale/kadro/senior + {max_age} günden eski yayınlar elendi)")

    # Gemini'ye gidecek adayları sınırla: kaynaklar arasında dengeli, her kaynakta en yeni önce.
    candidates.sort(key=lambda it: it.date or "", reverse=True)
    candidates = round_robin(candidates, key=lambda it: it.source)[:max_ai]
    print(f"    Bu çalışmada Gemini'ye gidecek: {len(candidates)} (MAX_AI_ITEMS={max_ai}); kalanlar sonraki çalışmaya")

    if missing:
        print(f"\n!! Eksik ortam değişkeni: {', '.join(missing)} — .env dosyasını doldurun. Analiz yapılmadı.")
        return 2

    # 3) Detay metni
    filled = enrich_missing_content(candidates)
    print(f"\n[3] Detay metni çekilen ilan: {filled}")

    # 4) Gemini
    gf = ai_filter.from_env()
    ok, rejected, failed = gf.analyze(candidates)
    print(f"\n[4] Gemini ({os.environ['GEMINI_MODEL']}): uygun {len(ok)}, uygun değil {len(rejected)},"
          f" analiz edilemedi {len(failed)}")
    by_source: dict[str, int] = {}
    for it, _ in ok:
        by_source[it.source] = by_source.get(it.source, 0) + 1
    for s, n in by_source.items():
        print(f"  {s:<18} {n:>3} uygun")

    # 5) Seç ve gönder
    selected = round_robin(ok, key=lambda p: p[0].source)[:max_posts]
    overflow = len(ok) - len(selected)
    topic_map = telegram_client.load_topic_map()
    print(f"\n[5] Gönderilecek: {len(selected)} (üst sınır {max_posts}, taşan {overflow})")

    if dry_run:
        for n, (it, a) in enumerate(selected, 1):
            threads = telegram_client.resolve_threads(a.konular, topic_map)
            hedef = ", ".join(f"{k}→{tid if tid is not None else 'ana sohbet'}" for k, tid in threads)
            print(f"\n----- Mesaj {n} | konular: {', '.join(a.konular)} | hedef: {hedef}")
            print(telegram_client.format_message(it, a))
        print("\nDRY_RUN: Telegram'a gönderilmedi, seen_items.json değişmedi.")
        return 0

    tg = telegram_client.from_env()
    sent_items: list[Item] = []
    for n, (it, a) in enumerate(selected, 1):
        msg = telegram_client.format_message(it, a)
        threads = telegram_client.resolve_threads(a.konular, topic_map)
        print(f"  [{n}/{len(selected)}] {a.tur} · {it.title} ({it.source})")
        results_ = []
        for konu, tid in threads:
            ok_ = tg.send(msg, tid)
            results_.append(ok_)
            print(f"      → {konu} (thread_id={tid if tid is not None else 'ana sohbet'}): "
                  f"{'gönderildi' if ok_ else 'HATA'}")
        if any(results_):
            sent_items.append(it)
    # Görüldü sayılanlar: gönderilenler + uygun olmayanlar. Analiz edilemeyenler sonraki çalışmada tekrar denenir.
    # Taşan uygun ilanlar ilk çalıştırmada eski sayılıp atlanır, sonrakilerde bir sonraki tura kalır.
    sent_uids = {it.uid for it in sent_items}
    mark = sent_items + list(rejected)
    mark += [it for it, _ in ok if it.uid not in sent_uids and first_run]
    mark += prefiltered_out  # ön filtrede elenenler
    save_seen(seen, mark)
    print(f"\nGönderildi: {len(sent_items)} | seen_items.json kayıt: {len(load_seen())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

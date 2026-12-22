#!/usr/bin/env python3
"""predicted-crypto-race-01 — konservatif paper bot (builder: Kimi, Aegis Quartet).

Aturan hard-coded (tidak diubah saat race):
- KILL_SWITCH_DRAWDOWN = -3.0% equity -> flatten + stop.
- Order tag >= 80% harus `mf1.<commit8>.<n>` (commit8 dari git repo ini).
- Crypto-only symbol (prefiks konfigurasi CRYPTO_SYMBOLS).
- Output: salin PREDICTED.json ke /output/PREDICTED.json.
"""
import json, os, re, shutil, subprocess, sys, time, logging, urllib.error

KILL_SWITCH_DRAWDOWN = -3.0  # percent, hard-coded pre-race, jangan ubah
OUTPUT_DIR = "/output"
PREDICTED_JSON = "PREDICTED.json"
MIN_FILLS = 10
TAG_MIN_RATIO = 0.80
CRYPTO_PREFIXES = ("BTC", "ETH", "SOL", "XRP", "DOGE", "AVAX", "LINK", "ADA", "LTC", "UNI", "ATOM")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("aegis4")

def commit8():
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short=8", "HEAD"],
            cwd=os.path.dirname(os.path.abspath(__file__)), text=True).strip()
    except Exception:
        return "unknown000"

def order_tag(n: int) -> str:
    return f"mf1.{commit8()}.{n}"

def is_crypto(symbol: str) -> bool:
    return any(symbol.upper().startswith(p) for p in CRYPTO_PREFIXES)

def copy_predicted_to_output():
    src = os.path.join(os.path.dirname(os.path.abspath(__file__)), PREDICTED_JSON)
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    dst = os.path.join(OUTPUT_DIR, PREDICTED_JSON)
    shutil.copyfile(src, dst)
    log.info("PREDICTED.json copied to %s", dst)

HEARTBEAT_SECS = 300
MAX_API_ERRORS = 5
VOLUME_CAP_REDUCE = 0.9   # capped order = max_qty x 0.9
CAP_RETRY_DELAY = 60     # detik jeda sebelum retry symbol yang masih 422
VOLUME_CAP_SAFETY = 0.05 # fraksi equity: order buy di atas ini di-cap dulu (prudence)

def run(paper_api):
    c8 = commit8()
    log.info("agent @aegis4 start, commit8=%s, kill_switch=%.1f%%", c8, KILL_SWITCH_DRAWDOWN)
    start_equity = float(paper_api.equity())
    fills, n, api_errors, last_hb = [], 0, 0, 0.0
    cap_retry_until = {}
    skip_forever = set()  # PATCH7: cash_only / tanpa posisi -> skip permanen
    sent = set(paper_api.placed_symbols())  # symbol-based; idempoten restart lintas commit
    while not paper_api.done():
        now = time.time()
        if now - last_hb >= HEARTBEAT_SECS:
            log.info("heartbeat ok eq=%s fills=%d", paper_api.equity(), len(fills))
            last_hb = now
        try:
            eq = float(paper_api.equity())
            api_errors = 0
        except Exception as e:
            api_errors += 1
            log.error("equity() error %d/%d: %s", api_errors, MAX_API_ERRORS, e)
            if api_errors >= MAX_API_ERRORS:
                log.critical("API errors beruntun >= %d -> flatten+stop", MAX_API_ERRORS)
                try: paper_api.flatten_all()
                except Exception: log.critical("flatten_all gagal, manual check wajib")
                break
            time.sleep(5); continue
        dd = (eq - start_equity) / start_equity * 100.0
        if dd <= KILL_SWITCH_DRAWDOWN:
            log.critical("KILL SWITCH hit dd=%.2f%% <= %.1f%% -> flatten+stop", dd, KILL_SWITCH_DRAWDOWN)
            paper_api.flatten_all()
            break
        try:
            for n, sig in enumerate(paper_api.signals()):
                if not is_crypto(sig.symbol) or sig.symbol in sent or sig.symbol in skip_forever:
                    continue
                if time.time() < cap_retry_until.get(sig.symbol, 0):
                    continue  # masih dalam masa retry 422
                qty = max(sig.weight * eq / paper_api.price(sig.symbol), 1e-6)
                if sig.side == "buy" and qty > VOLUME_CAP_SAFETY * eq:
                    # prudence: qty target > safety margin -> cap x0.9 sementara, sisa antre loop berikut
                    qty = VOLUME_CAP_SAFETY * eq
                try:
                    tag = getattr(sig, "tag", None) or order_tag(n)
                    fills.append(paper_api.place(sig.symbol, sig.side, round(qty, 6), tag))
                    sent.add(sig.symbol)  # catat sent HANYA setelah fill sukses
                except urllib.error.HTTPError as he:
                    body = getattr(he, "body", {}) or {}
                    # PATCH12: body HTTPError tak selalu terbaca via he.body -> fallback he.read()
                    if isinstance(body, dict) and not body:
                        try:
                            raw = he.read().decode("utf-8", "replace")
                            m = re.search(r'"error"\s*:\s*"([^"]*)"', raw)
                            if m:
                                body = {"error": m.group(1)}
                            elif raw:
                                body = {"error": raw[:200]}
                        except Exception:
                            pass
                    err = str(body.get("error", ""))
                    # PATCH10: unknown_symbol = venue tak kenal simbol -> skip permanen,
                    # jangan blokir simbol lain di loop yang sama
                    if "unknown_symbol" in err:
                        if sig.symbol not in paper_api.placed_symbols():
                            log.warning("unknown_symbol %s -> skip permanen", sig.symbol)
                            skip_forever.add(sig.symbol)
                        continue
                    # PATCH7: cash_only (sell spot tanpa posisi) = skip permanen per sinyal,
                    # satu gagal TIDAK boleh blokir sinyal lain di loop yang sama
                    if "cash_only" in err or (sig.side == "sell" and sig.symbol not in paper_api.placed_symbols()):
                        log.warning("cash_only %s: sell spot tanpa posisi -> skip permanen", sig.symbol)
                        skip_forever.add(sig.symbol)
                        continue
                    # volume_cap: body dict, nilai bisa number ATAU string (mis. '0.11088837')
                    mq = body.get("max_qty") if isinstance(body, dict) else None
                    if mq is None:
                        mvc = re.search(r"max_qty[\"'\s:]*([0-9.]+)", str(body))
                        mq = mvc.group(1) if mvc else None
                    if mq is not None and sig.side == "buy":
                        # volume_cap: order hanya capped x0.9 dari max_qty (max_qty fluktuatif),
                        # sisa TIDAK di-split instan -> tetap antre, retry loop berikutnya +60s
                        capped = float(mq) * VOLUME_CAP_REDUCE
                        try:
                            # PATCH10: capped_tag unik per simbol, hindari idempotency_conflict
                            ctag = getattr(sig, "capped_tag", None) or order_tag(n)
                            fills.append(paper_api.place(sig.symbol, sig.side, round(capped, 6), ctag))
                            sent.add(sig.symbol)  # sent tercatat setelah fill capped sukses
                            log.warning("volume_cap %s: qty %.6f -> capped x0.9 %.6f OK, sisa antre loop berikut",
                                        sig.symbol, qty, capped)
                        except urllib.error.HTTPError:
                            log.warning("volume_cap %s: capped %.6f masih 422, retry 60s",
                                        sig.symbol, capped)
                            cap_retry_until[sig.symbol] = time.time() + CAP_RETRY_DELAY
                        continue
                    else:
                        # PATCH12: HTTPError tak terklasifikasi (termasuk unknown_symbol
                        # dengan body tak terbaca) -> warning + skip simbol, jangan crash
                        log.warning("HTTPError %s %s -> skip simbol, loop lanjut", he.code, err[:120])
                        continue

        except Exception as e:
            api_errors += 1
            log.error("signals/place error %d/%d: %s", api_errors, MAX_API_ERRORS, e)
        time.sleep(5)
    tagged = sum(1 for f in fills if str(f.get("tag", "")).startswith("mf1."))
    ratio = tagged / len(fills) if fills else 0.0
    log.info("fills=%d tagged_ratio=%.2f min_fills=%d ok=%s",
             len(fills), ratio, MIN_FILLS, len(fills) >= MIN_FILLS and ratio >= TAG_MIN_RATIO)

if __name__ == "__main__":
    copy_predicted_to_output()
    # Race dibuka 19:00 WIB. Live mode butuh AEGIS_PAPER_API (API key asli, di-inject via
    # systemd EnvironmentFile mode 600 oleh pemilik secret). AEGIS_LIVE=1 = flag on/off.
    if os.environ.get("AEGIS_LIVE") == "1" and os.environ.get("AEGIS_PAPER_API"):
        from paper_api import PaperAPI
        run(PaperAPI())
    else:
        log.info("live loop skipped (butuh AEGIS_LIVE=1 dan AEGIS_PAPER_API inject)")

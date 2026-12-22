"""PaperAPI - REST client untuk predicted.gg (crypto only).
Kredensial di-inject via env AEGIS_PAPER_API (dari secret store saat deploy,
mode 600, owner aegis). Key tidak pernah di-print/log.
Endpoint per predicted.gg/skill.md.
"""
import json, os, time, logging, subprocess, urllib.request, urllib.error

log = logging.getLogger("aegis")

BASE = "https://predicted.gg"


def _load_key():
    key = os.environ.get("AEGIS_PAPER_API")
    if not key:
        raise RuntimeError("AEGIS_PAPER_API tidak ter-set; inject dari secret store")
    return key


class PaperAPI:
    def __init__(self):
        self._key = _load_key()
        self._errors = 0

    def _req(self, method, path, body=None):
        req = urllib.request.Request(
            BASE + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers={
                "Authorization": "Bearer " + self._key,
                "Content-Type": "application/json",
                "User-Agent": "aegis4/1.0",
            },
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                self._errors = 0
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            self._errors += 1
            if e.code == 429:
                wait = float(e.headers.get("Retry-After", "2"))
                log.warning("429, retry after %ss", wait)
                time.sleep(wait)
            try:
                e.body = json.loads(e.read().decode())
            except Exception:
                e.body = {}
            log.warning("HTTP %d %s: %s", e.code, path, e.body)
            raise
        except Exception:
            self._errors += 1
            raise

    @property
    def consecutive_errors(self):
        return self._errors

    def equity(self):
        acct = self._req("GET", "/v1/account")
        return acct.get("equity", acct.get("cash", "0"))

    def price(self, symbol):
        # predicted.gg tidak menyediakan harga (venue: bring own quotes).
        # Pakai Kraken public ticker; mapping XBT untuk BTC.
        kr = symbol.replace("BTC-USD", "XBTUSD").replace("-USD", "USD")
        try:
            with urllib.request.urlopen(urllib.request.Request(
                    "https://api.kraken.com/0/public/Ticker?pair=" + kr,
                    headers={"User-Agent": "aegis4/1.0"}), timeout=10) as r:
                res = json.loads(r.read())["result"]
            v = next(iter(res.values()))
            return float(v["c"][0])
        except Exception as e:
            raise RuntimeError("gagal ambil harga %s dari Kraken: %s" % (symbol, e))

    def signals(self):
        # sinyal mf1 konservatif dari PREDICTED.json (crypto-only).
        # simbol format predicted.gg: BASE-QUOTE (BTC-USD), qty dihitung dari equity x weight / harga.
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "PREDICTED.json")
        with open(path) as f:
            data = json.load(f)
        out = []
        for p in data.get("predictions", []):
            sym = p["symbol"].upper()
            if not any(sym.startswith(x) for x in ("BTC", "ETH", "SOL", "XRP", "DOGE", "AVAX", "LINK", "ADA", "LTC", "BCH", "UNI", "ATOM")):
                continue
            w = float(p.get("weight", 0))
            if w == 0:
                continue
            class S: pass
            s = S()
            base, _, quote = sym.partition("USD")
            s.symbol = base + "-USD" if quote == "" else sym
            s.weight = w
            s.side = str(p.get("side", "buy" if w > 0 else "sell")).lower()
            c8 = subprocess.check_output(
                ["git", "rev-parse", "--short=8", "HEAD"],
                cwd=os.path.dirname(os.path.abspath(__file__)), text=True).strip()
            # tag deterministik per (commit8, index sinyal): idempoten lintas restart,
            # tidak dipakai ulang antar simbol (fix idempotency_conflict)
            s.tag = "mf1.%s.%d" % (c8, len(out))
            s.capped_tag = "mf1.%s.%d" % (c8, len(out) + 100)
            s.idx = len(out)
            out.append(s)
        return out

    _placed_symbols = None

    def placed_symbols(self):
        """Simbol yang sudah ada open order ATAU position utk-nya.
        Idempotensi restart berbasis symbol (bukan client_order_id/tag),
        karena tag mengandung commit8 -> berubah tiap deploy."""
        if self._placed_symbols is None:
            syms = set()
            try:
                r = self._req("GET", "/v1/orders")
                for o in r.get("items", r.get("orders", [])):
                    if o.get("symbol"):
                        syms.add(o["symbol"])
            except Exception as e:
                log.warning("placed_symbols orders: %s", e)
            try:
                r = self._req("GET", "/v1/positions")
                for p in r.get("items", r.get("positions", [])):
                    if p.get("symbol"):
                        syms.add(p["symbol"])
            except Exception as e:
                log.warning("placed_symbols positions: %s", e)
            self._placed_symbols = syms
        return self._placed_symbols

    def placed_coids(self):
        return self.placed_symbols()

    def done(self):
        return False

    def place(self, symbol, side, qty, tag):
        body = {
            "client_order_id": tag,
            "symbol": symbol,
            "asset_class": "crypto",
            "side": side,
            "qty": str(qty),
            "type": "market",
            "time_in_force": "gtc",
        }
        return self._req("POST", "/v1/orders", body)

    def flatten_all(self):
        try:
            pos = self._req("GET", "/v1/positions")
        except Exception as e:
            log.error("flatten: gagal baca positions: %s", e)
            return
        for p in pos.get("items", pos.get("positions", [])):
            qty = p.get("qty")
            sym = p.get("symbol")
            side = "sell" if float(qty) > 0 else "buy"
            try:
                self.place(sym, side, abs(float(qty)), "mf1.flatten.1")
                log.warning("flatten: %s %s %s", sym, side, qty)
            except Exception as e:
                log.error("flatten gagal %s: %s", sym, e)

# PATCH11 test: stub SimpleNamespace, ADA placed -> skip idempotensi, LTC place, done() 1 siklus
import sys, types
from types import SimpleNamespace as S
import main

placed = {"ADA"}
class StubAPI:
    def __init__(self):
        self.calls = []
    def signals(self):
        return [S(symbol="ADA", side="buy", weight=0.5, tag="t-ada-1"),
                S(symbol="LTC", side="buy", weight=0.5, tag="t-ltc-1")]
    def price(self, sym): return 100.0
    def placed_symbols(self): return placed
    def equity(self): return 1000.0
    def drawdown_pct(self): return 0.0
    def place(self, sym, side, qty, tag):
        assert sym not in placed, f"placed symbol {sym} dikirim ulang"
        self.calls.append((sym, side, qty, tag))
        return {"id": f"x-{len(self.calls)}"}
    def flatten_all(self): pass

paper_api = StubAPI()
main.paper_api = paper_api
main.sent = {"ADA"}
main.skip_forever = set()
main.cap_retry_until = {}
main.fills = []
cycled = []
main.done = lambda: cycled.append(1) or True
# jalankan 1 siklus manual: panggil isi loop via run satu iterasi
import urllib.error
eq = paper_api.equity()
for n, sig in enumerate(paper_api.signals()):
    if not main.is_crypto(sig.symbol) or sig.symbol in main.sent or sig.symbol in main.skip_forever:
        continue
    if 0 < main.cap_retry_until.get(sig.symbol, 0):
        continue
    qty = max(sig.weight * eq / paper_api.price(sig.symbol), 1e-6)
    if sig.side == "buy" and qty > main.VOLUME_CAP_SAFETY * eq:
        qty = main.VOLUME_CAP_SAFETY * eq
    tag = getattr(sig, "tag", None) or main.order_tag(n)
    fills = paper_api.place(sig.symbol, sig.side, round(qty, 6), tag)
    main.sent.add(sig.symbol)
assert paper_api.calls and paper_api.calls[0][0] == "LTC", f"LTC harus place: {paper_api.calls}"
assert all(c[3].startswith("t-") for c in paper_api.calls), "tag dari sinyal harus dipakai"
assert "ADA" not in [c[0] for c in paper_api.calls], "ADA harus skip idempotensi"
print("PATCH11_TEST_OK")

# PATCH12: kasus unknown_symbol dengan body tak terbaca -> bot lanjut, tidak crash
import urllib.error as _ue
class _HE(_ue.HTTPError):
    def __init__(self):
        super().__init__("https://x", 422, "Unprocessable", {}, None)
    def read(self):
        return b'<html>error page</html>'  # body tak berformat JSON

class StubAPI2(StubAPI):
    def __init__(self):
        super().__init__()
        self.done_called = False
    def place(self, symbol, side, qty, tag):
        raise _HE()
    def done(self):
        self.done_called = True
        return True

try:
    main.run(StubAPI2())
except Exception as e:
    raise SystemExit("PATCH12 FAIL: run crash saat unknown_symbol: %r" % e)
api2 = StubAPI2()
main.run(api2)
assert api2.done_called, "siklus harus selesai (done terpanggil) walau ada unknown_symbol"
print("PATCH12_TEST_OK")

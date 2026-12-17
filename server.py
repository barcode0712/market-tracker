#!/usr/bin/env python3
"""台美股指數與美元匯率追蹤後端。只用 Python 3.8+ 標準函式庫,不需安裝套件。
執行:python server.py   然後開 http://localhost:8000
資料來源:Yahoo Finance 非官方 chart 端點(個人使用,可能延遲且無保證)。
"""
import http.cookiejar, json, os, re, time, threading, urllib.error, urllib.request, urllib.parse
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = int(os.environ.get("PORT", 8000))   # 雲端平台會用環境變數 PORT 指定連接埠,本機預設 8000
CACHE_SECONDS = 10          # 同一標的 10 秒內不重複向上游查詢
ROOT = Path(__file__).parent
STATIC = {  # 白名單:只提供這些檔案
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
    "/sw.js": ("sw.js", "text/javascript; charset=utf-8"),
    "/icon-192.png": ("icon-192.png", "image/png"),
    "/icon-512.png": ("icon-512.png", "image/png"),
    "/icon-maskable-512.png": ("icon-maskable-512.png", "image/png"),
    "/apple-touch-icon.png": ("apple-touch-icon.png", "image/png"),
}
DEFAULTS = ["TWD=X", "^TWII", "^TWOII", "^GSPC", "^IXIC", "^DJI", "^VIX"]
NAMES = {
    "TWD=X": "美元／新台幣 USD/TWD", "^TWII": "台灣加權指數", "^TWOII": "櫃買指數",
    "^GSPC": "標普 500", "^IXIC": "那斯達克綜合", "^DJI": "道瓊工業", "^SOX": "費城半導體", "^VIX": "VIX 恐慌指數",
}
SYMBOL_RE = re.compile(r"^[\^A-Za-z0-9.=\-]{1,15}$")   # 白名單,避免亂塞網址
_cache, _lock = {}, threading.Lock()

def fetch_one(sym):
    now = time.time()
    with _lock:
        hit = _cache.get(sym)
        if hit and now - hit[0] < CACHE_SECONDS:
            return hit[1]
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/"
           + urllib.parse.quote(sym, safe="") + "?interval=5m&range=1d")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            res = json.load(r)["chart"]["result"][0]
        m = res["meta"]
        price, prev = m.get("regularMarketPrice"), m.get("chartPreviousClose")
        closes = [c for c in res["indicators"]["quote"][0].get("close", []) if c is not None]
        out = {
            "symbol": sym, "name": NAMES.get(sym) or m.get("shortName") or sym,
            "price": price, "prevClose": prev,
            "change": price - prev if price is not None and prev else None,
            "pct": (price - prev) / prev * 100 if price is not None and prev else None,
            "time": m.get("regularMarketTime"), "currency": m.get("currency"),
            "spark": closes[-80:],
        }
    except Exception as e:
        out = {"symbol": sym, "name": NAMES.get(sym, sym), "error": str(e)[:120]}
        if hit: return hit[1]          # 失敗時沿用舊資料
    with _lock:
        _cache[sym] = (now, out)
    return out

RANGES = {"1d", "5d", "1mo", "3mo", "6mo", "1y", "2y", "5y", "10y", "max"}
INTERVALS = {"5m", "15m", "1h", "1d", "1wk", "1mo"}
_hcache = {}
def fetch_history(sym, rng, iv):
    """回傳 K 線:bars = [[時間戳, 開, 高, 低, 收, 量], ...]"""
    key, now = (sym, rng, iv), time.time()
    ttl = 15 if iv in ("5m", "15m", "1h") else 300
    with _lock:
        hit = _hcache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/" + urllib.parse.quote(sym, safe="")
           + f"?interval={iv}&range={rng}")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=12) as r:
            res = json.load(r)["chart"]["result"][0]
        ts, q = res.get("timestamp") or [], res["indicators"]["quote"][0]
        vol = q.get("volume") or [0] * len(ts)
        bars = []
        for i, t in enumerate(ts):
            o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
            if None in (o, h, l, c):
                continue
            bars.append([t, round(o, 4), round(h, 4), round(l, 4), round(c, 4), vol[i] or 0])
        out = {"symbol": sym, "interval": iv, "gmtoffset": res["meta"].get("gmtoffset", 0), "bars": bars}
    except Exception as e:
        if hit:
            return hit[1]
        return {"symbol": sym, "interval": iv, "gmtoffset": 0, "bars": [], "error": str(e)[:120]}
    with _lock:
        _hcache[key] = (now, out)
    return out

# ---- 分析師目標價:quoteSummary 需要 cookie + crumb ----
_sess = {"op": None, "crumb": None, "t": 0}
def yahoo_session(force=False):
    with _lock:
        if not force and _sess["crumb"] and time.time() - _sess["t"] < 3600:
            return _sess["op"], _sess["crumb"]
    cj = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    op.addheaders = [("User-Agent", "Mozilla/5.0")]
    try:
        op.open("https://fc.yahoo.com", timeout=8)      # 回 404,但會設定 cookie
    except Exception:
        pass
    crumb = op.open("https://query1.finance.yahoo.com/v1/test/getcrumb", timeout=8).read().decode().strip()
    with _lock:
        _sess.update(op=op, crumb=crumb, t=time.time())
    return op, crumb

def _v(x):
    return x.get("raw") if isinstance(x, dict) else x

_acache = {}
def fetch_analyst(sym):
    key, now = sym, time.time()
    with _lock:
        hit = _acache.get(key)
        if hit and now - hit[0] < 600:
            return hit[1]
    out = {"symbol": sym, "available": False}
    try:
        data = None
        for attempt in (1, 2):
            op, crumb = yahoo_session(force=(attempt == 2))
            url = ("https://query2.finance.yahoo.com/v10/finance/quoteSummary/" + urllib.parse.quote(sym, safe="")
                   + "?modules=financialData,recommendationTrend,upgradeDowngradeHistory&crumb=" + urllib.parse.quote(crumb))
            try:
                data = json.load(op.open(url, timeout=10))
                break
            except urllib.error.HTTPError as e:
                if e.code in (401, 403) and attempt == 1:
                    continue
                if e.code == 404:          # 指數、匯率等沒有分析師資料
                    data = None
                    break
                raise
        if data:
            r = data["quoteSummary"]["result"][0]
            fd = r.get("financialData") or {}
            tr = ((r.get("recommendationTrend") or {}).get("trend") or [{}])[0]
            hist = []
            for h in ((r.get("upgradeDowngradeHistory") or {}).get("history") or [])[:20]:
                hist.append({"t": _v(h.get("epochGradeDate")), "firm": h.get("firm"), "action": h.get("action"),
                             "from": h.get("fromGrade"), "to": h.get("toGrade"),
                             "pt": _v(h.get("currentPriceTarget")), "ptPrev": _v(h.get("priorPriceTarget")),
                             "ptAction": h.get("priceTargetAction")})
            target = {k: _v(fd.get(f)) for k, f in (("mean", "targetMeanPrice"), ("median", "targetMedianPrice"),
                      ("high", "targetHighPrice"), ("low", "targetLowPrice"), ("n", "numberOfAnalystOpinions"))}
            out = {"symbol": sym, "price": _v(fd.get("currentPrice")), "target": target,
                   "rec": {"key": fd.get("recommendationKey"), "mean": _v(fd.get("recommendationMean"))},
                   "trend": {k: tr.get(k) for k in ("strongBuy", "buy", "hold", "sell", "strongSell")},
                   "history": hist}
            out["available"] = bool(target["mean"] or hist or any((out["trend"] or {}).values()))
    except Exception as e:
        if hit:
            return hit[1]
        return {"symbol": sym, "available": False, "error": str(e)[:120]}
    with _lock:
        _acache[key] = (now, out)
    return out

_scache = {}
def search_symbols(q):
    """標的搜尋(代號或名稱,支援中文),結果快取 60 秒。"""
    key, now = q.lower(), time.time()
    with _lock:
        hit = _scache.get(key)
        if hit and now - hit[0] < 60:
            return hit[1]
    url = "https://query1.finance.yahoo.com/v1/finance/search?" + urllib.parse.urlencode(
        {"q": q, "quotesCount": 8, "newsCount": 0, "lang": "zh-Hant-TW", "region": "TW"})
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    out = []
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            for x in json.load(r).get("quotes", []):
                sym = x.get("symbol", "")
                if SYMBOL_RE.match(sym) and x.get("quoteType") in ("EQUITY", "ETF", "INDEX", "CURRENCY", "MUTUALFUND", "CRYPTOCURRENCY", "FUTURE"):
                    out.append({"symbol": sym, "name": x.get("shortname") or x.get("longname") or sym,
                                "exch": x.get("exchDisp") or "", "type": x.get("quoteType")})
    except Exception:
        return []
    with _lock:
        _scache[key] = (now, out)
    return out

class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/api/quotes":
            q = urllib.parse.parse_qs(u.query).get("symbols", [""])[0]
            syms = [s for s in (x.strip() for x in q.split(",")) if SYMBOL_RE.match(s)][:30] or DEFAULTS
            with ThreadPoolExecutor(max_workers=8) as ex:
                data = list(ex.map(fetch_one, syms))
            self._send(200, json.dumps({"quotes": data, "server_time": int(time.time())}).encode(), "application/json")
        elif u.path == "/api/history":
            qs = urllib.parse.parse_qs(u.query)
            sym = qs.get("symbol", [""])[0]
            rng, iv = qs.get("range", ["3mo"])[0], qs.get("interval", ["1d"])[0]
            if not (SYMBOL_RE.match(sym) and rng in RANGES and iv in INTERVALS):
                self._send(400, b'{"error":"bad params"}', "application/json")
            else:
                self._send(200, json.dumps(fetch_history(sym, rng, iv)).encode(), "application/json")
        elif u.path == "/api/analyst":
            sym = urllib.parse.parse_qs(u.query).get("symbol", [""])[0]
            if not SYMBOL_RE.match(sym):
                self._send(400, b'{"error":"bad params"}', "application/json")
            else:
                self._send(200, json.dumps(fetch_analyst(sym)).encode(), "application/json")
        elif u.path == "/api/search":
            q = urllib.parse.parse_qs(u.query).get("q", [""])[0].strip()[:30]
            res = search_symbols(q) if q else []
            self._send(200, json.dumps({"results": res}).encode(), "application/json")
        elif u.path in STATIC:
            f, ct = STATIC[u.path]
            self._send(200, (ROOT / f).read_bytes(), ct)
        elif u.path == "/healthz":
            self._send(200, b"ok", "text/plain")
        elif u.path in ("/", "/index.html"):
            self._send(200, (ROOT / "index.html").read_bytes(), "text/html; charset=utf-8")
        else:
            self._send(404, b"not found", "text/plain")

    def log_message(self, *a): pass

if __name__ == "__main__":
    print(f"✅ 已啟動:http://localhost:{PORT}  (Ctrl+C 結束)")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()

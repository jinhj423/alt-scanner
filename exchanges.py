"""
거래소 어댑터 (공개 시세 API만 사용, API 키 불필요)

지원: OKX, Bybit
새 거래소를 추가하려면 BaseExchange를 상속해서
tickers / klines / funding / oi_history / symbol_for 5개만 구현하면 됩니다.
"""
import math
import threading
import time

import pandas as pd
import requests

TF_MS = {"15m": 15 * 60_000, "1h": 60 * 60_000, "4h": 4 * 60 * 60_000, "1d": 24 * 60 * 60_000}


class ExchangeError(Exception):
    pass


def _f(x):
    """문자열/None을 float로 (실패 시 NaN)"""
    try:
        if x is None or x == "":
            return math.nan
        return float(x)
    except (TypeError, ValueError):
        return math.nan


class RateLimiter:
    """초당 요청 수 제한 (스레드 안전)"""

    def __init__(self, per_sec):
        self.interval = 1.0 / per_sec
        self.lock = threading.Lock()
        self.next_at = 0.0

    def wait(self):
        with self.lock:
            now = time.monotonic()
            if self.next_at > now:
                time.sleep(self.next_at - now)
                now = self.next_at
            self.next_at = now + self.interval


def _finish_klines(df, tf):
    """타입 변환, 오름차순 정렬, 아직 마감 안 된 캔들 제거"""
    for c in ["open", "high", "low", "close", "volume", "turnover"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["ts"] = pd.to_numeric(df["ts"]).astype("int64")
    df = df.drop_duplicates("ts").sort_values("ts")
    now_ms = int(time.time() * 1000)
    df = df[df["ts"] + TF_MS[tf] <= now_ms]  # 마감된 봉만 사용 (재도색 방지)
    df.index = pd.to_datetime(df["ts"], unit="ms", utc=True)
    return df[["open", "high", "low", "close", "volume", "turnover"]]


class BaseExchange:
    name = "base"
    per_sec = 8

    def __init__(self, timeout=10):
        self.s = requests.Session()
        self.s.headers["User-Agent"] = "alt-scanner/1.0"
        self.timeout = timeout
        self.limiter = RateLimiter(self.per_sec)

    def _get(self, url, params=None, limiter=None, retries=4):
        last = None
        for i in range(retries):
            self.limiter.wait()
            if limiter:
                limiter.wait()
            try:
                r = self.s.get(url, params=params, timeout=self.timeout)
                if r.status_code == 429:
                    last = "HTTP 429 (요청 과다)"
                    time.sleep(1.5 * (i + 1))
                    continue
                r.raise_for_status()
                return r.json()
            except (requests.RequestException, ValueError) as e:
                last = e
                time.sleep(1.0 * (i + 1))
        raise ExchangeError(f"{url} 요청 실패: {last}")

    # --- 구현해야 하는 인터페이스 ---
    def symbol_for(self, base):  # "SOL" -> 거래소 심볼
        raise NotImplementedError

    def tickers(self):  # DataFrame[symbol, base, last, turnover24h, funding, change24h]
        raise NotImplementedError

    def klines(self, symbol, tf, limit):  # 마감된 봉, 오름차순
        raise NotImplementedError

    def funding(self, symbol):  # 현재 펀딩비 (소수, 0.0001 = 0.01%)
        raise NotImplementedError

    def oi_history(self, symbol, limit=48):  # 1시간 간격 미결제약정(코인 수량), 오름차순 Series
        raise NotImplementedError


# ---------------------------------------------------------------- Bybit
class Bybit(BaseExchange):
    name = "bybit"
    per_sec = 15
    BASE = "https://api.bybit.com"
    TF = {"15m": "15", "1h": "60", "4h": "240", "1d": "D"}

    def __init__(self, timeout=10):
        super().__init__(timeout)
        self._funding_cache = {}

    def _req(self, path, params):
        j = self._get(self.BASE + path, params)
        if j.get("retCode") != 0:
            raise ExchangeError(f"Bybit {path}: {j.get('retMsg')}")
        return j["result"]

    def symbol_for(self, base):
        return f"{base}USDT"

    def tickers(self):
        res = self._req("/v5/market/tickers", {"category": "linear"})
        rows = []
        for t in res.get("list", []):
            sym = t["symbol"]
            if not sym.endswith("USDT"):  # USDC 무기한·분기물 제외
                continue
            fr = _f(t.get("fundingRate"))
            self._funding_cache[sym] = fr
            rows.append(dict(
                symbol=sym,
                base=sym[:-4],
                last=_f(t.get("lastPrice")),
                turnover24h=_f(t.get("turnover24h")),
                funding=fr,
                change24h=_f(t.get("price24hPcnt")) * 100,
            ))
        return pd.DataFrame(rows)

    def klines(self, symbol, tf, limit):
        res = self._req("/v5/market/kline", {
            "category": "linear", "symbol": symbol,
            "interval": self.TF[tf], "limit": min(limit, 1000),
        })
        df = pd.DataFrame(res.get("list", []),
                          columns=["ts", "open", "high", "low", "close", "volume", "turnover"])
        return _finish_klines(df, tf)

    def funding(self, symbol):
        return self._funding_cache.get(symbol, math.nan)

    def oi_history(self, symbol, limit=48):
        res = self._req("/v5/market/open-interest", {
            "category": "linear", "symbol": symbol,
            "intervalTime": "1h", "limit": min(limit, 200),
        })
        data = {int(x["timestamp"]): _f(x["openInterest"]) for x in res.get("list", [])}
        return pd.Series(data, dtype="float64").sort_index()


# ---------------------------------------------------------------- OKX
class OKX(BaseExchange):
    name = "okx"
    per_sec = 10
    BASE = "https://www.okx.com"
    TF = {"15m": "15m", "1h": "1H", "4h": "4H", "1d": "1Dutc"}
    PAGE = 300  # /market/candles 1회 최대

    def __init__(self, timeout=10):
        super().__init__(timeout)
        # 펀딩비·OI 통계 엔드포인트는 한도가 더 낮아서 별도 제한
        self.slow = RateLimiter(4)
        self._oi_warned = False

    def _req(self, path, params, limiter=None):
        for i in range(3):
            j = self._get(self.BASE + path, params, limiter=limiter)
            code = str(j.get("code"))
            if code == "0":
                return j.get("data", [])
            if code == "50011":  # 요청 과다
                time.sleep(1.5 * (i + 1))
                continue
            raise ExchangeError(f"OKX {path}: [{code}] {j.get('msg')}")
        raise ExchangeError(f"OKX {path}: 요청 과다 지속")

    def symbol_for(self, base):
        return f"{base}-USDT-SWAP"

    def _crypto_only(self):
        """
        OKX 무기한에는 주식·원자재 등 코인이 아닌 상품도 섞여 있음.
        종목 정보(instruments)에 분류 필드가 있으면 BTC와 같은 분류만 남김.
        반환: 남길 instId 집합 (분류 필드가 없으면 None = 전부 허용)
        """
        try:
            inst = self._req("/api/v5/public/instruments", {"instType": "SWAP"})
        except ExchangeError as e:
            print(f"[경고] OKX 종목 정보 조회 실패 → 코인 외 상품 필터 생략: {e}")
            return None
        cat = {i["instId"]: i.get("instCategory") for i in inst}
        btc_cat = cat.get("BTC-USDT-SWAP")
        if not btc_cat:
            return None
        keep = {k for k, v in cat.items() if v == btc_cat}
        others = sorted(k.split("-")[0] for k, v in cat.items()
                        if v != btc_cat and k.endswith("-USDT-SWAP"))
        if others:
            print(f"[정보] 코인 외 상품 {len(others)}개 제외 (분류 {btc_cat} 외): "
                  + ", ".join(others[:15]) + (" ..." if len(others) > 15 else ""))
        return keep

    def tickers(self):
        data = self._req("/api/v5/market/tickers", {"instType": "SWAP"})
        keep = self._crypto_only()
        rows = []
        for t in data:
            if keep is not None and t["instId"] not in keep:
                continue
            inst = t["instId"]
            if not inst.endswith("-USDT-SWAP"):
                continue
            last = _f(t.get("last"))
            vol_ccy = _f(t.get("volCcy24h"))  # 무기한: 기초자산 수량
            open24 = _f(t.get("open24h"))
            rows.append(dict(
                symbol=inst,
                base=inst.split("-")[0],
                last=last,
                turnover24h=vol_ccy * last,
                funding=math.nan,  # 종목별로 따로 조회
                change24h=(last / open24 - 1) * 100 if open24 > 0 else math.nan,  # NaN 비교는 False
            ))
        return pd.DataFrame(rows)

    def klines(self, symbol, tf, limit):
        rows, after = [], None
        while len(rows) < limit:
            params = {"instId": symbol, "bar": self.TF[tf], "limit": self.PAGE}
            if after:
                params["after"] = after
            data = self._req("/api/v5/market/candles", params)
            if not data:
                break
            rows.extend(data)
            after = data[-1][0]  # 최신→과거 순이라 마지막이 가장 오래된 봉
            if len(data) < self.PAGE:
                break
        # [ts, o, h, l, c, vol(계약), volCcy(코인), volCcyQuote(USDT), confirm]
        df = pd.DataFrame([[r[0], r[1], r[2], r[3], r[4], r[6], r[7]] for r in rows],
                          columns=["ts", "open", "high", "low", "close", "volume", "turnover"])
        return _finish_klines(df, tf).iloc[-limit:]

    def funding(self, symbol):
        data = self._req("/api/v5/public/funding-rate", {"instId": symbol}, limiter=self.slow)
        return _f(data[0].get("fundingRate")) if data else math.nan

    def oi_history(self, symbol, limit=48):
        try:
            data = self._req("/api/v5/rubik/stat/contracts/open-interest-history",
                             {"instId": symbol, "period": "1H", "limit": min(limit, 100)},
                             limiter=self.slow)
        except ExchangeError as e:
            if not self._oi_warned:
                print(f"[경고] OKX OI 히스토리 조회 실패 → OI 점수 제외하고 진행: {e}")
                self._oi_warned = True
            return pd.Series(dtype="float64")
        # [ts, oi(계약), oiCcy(코인), oiUsd]
        s = {int(r[0]): _f(r[2]) for r in data}
        return pd.Series(s, dtype="float64").sort_index()


EXCHANGES = {"okx": OKX, "bybit": Bybit}


def make_exchange(name):
    key = name.lower().strip()
    if key not in EXCHANGES:
        raise ValueError(f"지원하지 않는 거래소: {name} (가능: {', '.join(EXCHANGES)})")
    return EXCHANGES[key]()

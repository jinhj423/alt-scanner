"""
타점선(15m EMA200 · EMA50 · HMA233)을 바이낸스 차트 기준으로 계산하기 위한 15분봉 수집

바이낸스는 미국 서버(GitHub Actions)에서의 접속을 막는 경우가 많아서 아래 순서로 시도합니다.
  1) 바이낸스 무기한 선물 (fapi.binance.com)          → 출처 "BINANCE"
  2) 바이낸스 현물 공개 데이터 (data-api.binance.vision) → 출처 "BINANCE_SPOT"
     (무기한과 현물은 가격 차이가 보통 0.0x% 수준. 거리는 비율이라 1000PEPE/PEPE 단위 차이는 무관)
  3) 둘 다 안 되면 None → 스캐너가 OKX 차트 기준으로 계산 (출처 "OKX")

한 번 막힌 경로는 그 실행 동안 다시 시도하지 않습니다.
"""
import threading

import pandas as pd
import requests

from exchanges import RateLimiter, _finish_klines

UA = {"User-Agent": "alt-scanner/1.0"}
ROUTES = [
    # (출처, URL, 최대 개수)
    ("BINANCE", "https://fapi.binance.com/fapi/v1/klines", 1500),
    ("BINANCE_SPOT", "https://data-api.binance.vision/api/v3/klines", 1000),
]
BLOCK_CODES = {403, 418, 451}


class BinanceKlines:
    def __init__(self, timeout=10):
        self.s = requests.Session()
        self.s.headers.update(UA)
        self.timeout = timeout
        self.limiter = RateLimiter(8)
        self.blocked = set()       # 막힌 경로 출처
        self.lock = threading.Lock()
        self.stats = {}            # 출처별 성공 수 (로그용)

    def _fetch(self, url, symbol, limit):
        self.limiter.wait()
        r = self.s.get(url, params={"symbol": symbol, "interval": "15m", "limit": limit},
                       timeout=self.timeout)
        return r

    def get(self, binance_symbol, base, bars=900):
        """
        binance_symbol: 바이낸스 무기한 심볼 (예: 1000PEPEUSDT)
        base: OKX 코인 이름 (예: PEPE) → 현물 심볼 PEPEUSDT
        반환 (df15, 출처) 또는 (None, None)
        """
        for src, url, cap in ROUTES:
            if src in self.blocked:
                continue
            sym = binance_symbol if src == "BINANCE" else f"{base.upper()}USDT"
            try:
                r = self._fetch(url, sym, min(bars + 1, cap))
            except requests.RequestException as e:
                print(f"[정보] 바이낸스 15분봉 {src} 연결 실패 → 이번 실행에서 제외: {str(e)[:100]}")
                with self.lock:
                    self.blocked.add(src)
                continue
            if r.status_code in BLOCK_CODES:
                with self.lock:
                    if src not in self.blocked:
                        print(f"[정보] 바이낸스 15분봉 {src} 접속 차단({r.status_code}) → 이번 실행에서 제외")
                    self.blocked.add(src)
                continue
            if r.status_code == 400:   # 이 경로에 없는 심볼 (현물 미상장 등) → 다음 경로
                continue
            if not r.ok:
                continue
            try:
                rows = r.json()
            except ValueError:
                continue
            if not rows:
                continue
            df = pd.DataFrame([[x[0], x[1], x[2], x[3], x[4], x[5], x[7]] for x in rows],
                              columns=["ts", "open", "high", "low", "close", "volume", "turnover"])
            df = _finish_klines(df, "15m")
            if len(df) < 300:
                continue
            with self.lock:
                self.stats[src] = self.stats.get(src, 0) + 1
            return df, src
        return None, None

    def summary(self):
        ok = ", ".join(f"{k} {v}개" for k, v in self.stats.items()) or "없음"
        blk = ", ".join(sorted(self.blocked)) or "없음"
        return f"바이낸스 타점선 계산: {ok} / 차단된 경로: {blk}"


BINANCE_KLINES = BinanceKlines()

"""
지표 계산 (TradingView 정의에 맞춤)
"""
import math

import numpy as np
import pandas as pd


def ema(s, n):
    return s.ewm(span=n, adjust=False).mean()


def wma(s, n):
    w = np.arange(1, n + 1, dtype=float)
    return s.rolling(n).apply(lambda x: np.dot(x, w) / w.sum(), raw=True)


def hma(s, n):
    """ta.hma: wma(2*wma(n/2) - wma(n), round(sqrt(n)))"""
    half = wma(s, n // 2)
    full = wma(s, n)
    return wma(2 * half - full, int(round(math.sqrt(n))))


def vwma(close, volume, n):
    return (close * volume).rolling(n).sum() / volume.rolling(n).sum()


def linreg(s, n):
    """ta.linreg(src, n, 0): 회귀선의 마지막 봉 값"""
    x = np.arange(n, dtype=float)
    xm = x.mean()
    den = ((x - xm) ** 2).sum()

    def f(y):
        ym = y.mean()
        b = ((x - xm) * (y - ym)).sum() / den
        return ym + b * (n - 1 - xm)

    return s.rolling(n).apply(f, raw=True)


def zlsma(s, n):
    l1 = linreg(s, n)
    l2 = linreg(l1, n)
    return l1 + (l1 - l2)


def ret(close, bars):
    """bars 봉 전 대비 수익률"""
    if len(close) <= bars:
        return math.nan
    return close.iloc[-1] / close.iloc[-1 - bars] - 1


def mtf_trend(c15, c1h, c4h, ema_len=200, rising_lookback=5):
    """
    멀티 타임프레임 EMA200 배열 판정
      정배열: 15m EMA200 > 1h EMA200 > 4h EMA200 이고 15m EMA200이 5봉 전보다 상승
      역배열: 반대
      그 외: 혼조
    """
    e15 = ema(c15, ema_len)
    e1h = ema(c1h, ema_len).iloc[-1]
    e4h = ema(c4h, ema_len).iloc[-1]
    now, before = e15.iloc[-1], e15.iloc[-1 - rising_lookback]
    if now > e1h > e4h and now > before:
        return "정배열"
    if now < e1h < e4h and now < before:
        return "역배열"
    return "혼조"


def slope_alignment(df15):
    """
    HMA233 · VWMA100 · ZLSMA89 기울기(직전 봉 대비) 중 상승 개수 / 하락 개수
    """
    c, v = df15["close"], df15["volume"]
    lines = [hma(c, 233), vwma(c, v, 100), zlsma(c, 89)]
    up = down = 0
    for s in lines:
        d = s.iloc[-1] - s.iloc[-2]
        if d > 0:
            up += 1
        elif d < 0:
            down += 1
    return up, down


def volume_ratio(turnover_1h, recent=4, base=120):
    """최근 4시간 거래대금 / 직전 120시간의 4시간 평균"""
    t = turnover_1h.dropna()
    if len(t) < recent + 24:
        return math.nan
    hist = t.iloc[-(recent + base):-recent]
    avg = hist.mean() * recent
    return t.iloc[-recent:].sum() / avg if avg > 0 else math.nan


def pct_rank(s):
    """0~1 백분위 순위 (NaN은 중립 0.5)"""
    return s.rank(pct=True).fillna(0.5)

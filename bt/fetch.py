"""백테스트용 바이낸스 무기한(USDT-M) 과거 데이터 수집 — GitHub Actions에서 1회 실행.
# 2026-12-22 재수집 (전날까지, 흡수 롱 손절 이익 잠금 비교)

data.binance.vision 공개 파일만 사용 (API 키 불필요).
출력 (out/):
  h1.parquet       전 종목 1h 봉 (sym, ts, o, h, l, c, qv, tbqv)   2021-01~
  m15.parquet      유니버스 종목 15m 봉 (sym, ts, o, h, l, c, qv)  2022-01~
  funding.parquet  유니버스 종목 펀딩 (sym, ts, rate)
  universe.json    한 번이라도 24h 거래대금 상위 60 + 2천만 USDT 이상이었던 종목
"""
import io
import json
import os
import re
import sys
import time
import zipfile
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import numpy as np
import pandas as pd
import requests

S3 = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
DL = "https://data.binance.vision/"
NS = {"s": "http://s3.amazonaws.com/doc/2006-03-01/"}
OUT = "out"
H1_FROM = "2021-01"
M15_FROM = "2022-01"
TODAY = date.today()
STABLE = {"USDC", "FDUSD", "TUSD", "BUSD", "DAI", "USDE", "USDP", "PAXG", "XAUT", "EUR", "BTCDOM", "DEFI",
          "FOOTBALL", "BLUEBIRD", "USDS", "AEUR"}

sess = requests.Session()
sess.mount("https://", requests.adapters.HTTPAdapter(pool_connections=64, pool_maxsize=64))


def get(url, params=None, tries=5):
    for i in range(tries):
        try:
            r = sess.get(url, params=params, timeout=30)
            if r.status_code == 404:
                return None
            r.raise_for_status()
            return r
        except Exception as e:
            if i == tries - 1:
                print("FAIL", url, e, file=sys.stderr)
                return None
            time.sleep(1.5 * (i + 1))


def s3_list(prefix, delimiter="/"):
    """(prefixes, keys) 전체 페이지"""
    prefixes, keys, marker = [], [], ""
    while True:
        r = get(S3, {"delimiter": delimiter, "prefix": prefix, "marker": marker})
        if r is None:
            break
        root = ET.fromstring(r.content)
        p = [e.text for e in root.findall("s:CommonPrefixes/s:Prefix", NS)]
        k = [e.text for e in root.findall("s:Contents/s:Key", NS)]
        prefixes += p
        keys += k
        trunc = root.findtext("s:IsTruncated", default="false", namespaces=NS) == "true"
        if not trunc or not (p or k):
            break
        marker = root.findtext("s:NextMarker", default="", namespaces=NS) or max(p + k)
    return prefixes, keys


def read_zip_csv(content, ncol):
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        raw = z.read(z.namelist()[0])
    first = raw.split(b"\n", 1)[0]
    header = 0 if re.search(rb"[a-zA-Z]", first) else None
    df = pd.read_csv(io.BytesIO(raw), header=header)
    return df.iloc[:, :ncol]


def kline_frame(content):
    df = read_zip_csv(content, 11)
    df.columns = ["ts", "o", "h", "l", "c", "v", "ct", "qv", "n", "tbv", "tbqv"]
    ts = df["ts"].astype("int64")
    ts = np.where(ts > 10**14, ts // 1000, ts)  # 마이크로초 → 밀리초
    out = pd.DataFrame({"ts": ts})
    for k in ["o", "h", "l", "c", "qv", "tbqv"]:
        out[k] = df[k].astype("float64")
    return out


def month_keys(keys, start):
    ks = [k for k in keys if k.endswith(".zip")]
    return sorted(k for k in ks if re.search(r"(\d{4}-\d{2})\.zip$", k).group(1) >= start)


def fetch_klines(sym, tf, start):
    _, keys = s3_list(f"data/futures/um/monthly/klines/{sym}/{tf}/")
    mk = month_keys(keys, start)
    frames = []
    for k in mk:
        r = get(DL + k)
        if r is not None:
            frames.append(kline_frame(r.content))
    # 이번 달(월 파일 아직 없음)은 일 파일로
    last = re.search(r"(\d{4}-\d{2})\.zip$", mk[-1]).group(1) if mk else None
    cur = TODAY.replace(day=1)
    prev = (cur - timedelta(days=1)).strftime("%Y-%m")
    if last is not None and last == prev:  # 지금도 거래 중인 종목만 (상장폐지 종목은 건너뜀)
        d = date.fromisoformat(f"{last}-01")
        d = (d + timedelta(days=32)).replace(day=1)
        while d < TODAY:
            r = get(f"{DL}data/futures/um/daily/klines/{sym}/{tf}/{sym}-{tf}-{d.isoformat()}.zip")
            if r is not None:
                frames.append(kline_frame(r.content))
            d += timedelta(days=1)
    if not frames:
        return None
    df = pd.concat(frames).drop_duplicates("ts").sort_values("ts")
    df.insert(0, "sym", sym)
    return df


def fetch_funding(sym):
    _, keys = s3_list(f"data/futures/um/monthly/fundingRate/{sym}/")
    frames = []
    for k in month_keys(keys, H1_FROM):
        r = get(DL + k)
        if r is None:
            continue
        df = read_zip_csv(r.content, 3)
        df.columns = ["ts", "hours", "rate"]
        frames.append(df[["ts", "rate"]])
    if not frames:
        return None
    df = pd.concat(frames).drop_duplicates("ts").sort_values("ts")
    df.insert(0, "sym", sym)
    return df


def to_f32(df, cols):
    for k in cols:
        df[k] = df[k].astype("float32")
    return df


def main():
    os.makedirs(OUT, exist_ok=True)
    t0 = time.time()
    prefixes, _ = s3_list("data/futures/um/monthly/klines/")
    syms = [p.rstrip("/").split("/")[-1] for p in prefixes]
    syms = [s for s in syms if s.endswith("USDT") and "_" not in s and s[:-4] not in STABLE]
    print(f"symbols {len(syms)}  ({time.time()-t0:.0f}s)", flush=True)

    with ThreadPoolExecutor(32) as pool:
        h1 = [d for d in pool.map(lambda s: fetch_klines(s, "1h", H1_FROM), syms) if d is not None]
    h1 = pd.concat(h1, ignore_index=True)
    h1["sym"] = h1["sym"].astype("category")
    print(f"h1 rows {len(h1):,}  syms {h1['sym'].nunique()}  ({time.time()-t0:.0f}s)", flush=True)

    # 유니버스: 매시 24h 거래대금 상위 60 & 2천만 이상에 든 적이 있는 종목 (+BTC, ETH)
    piv = h1.pivot_table(index="ts", columns="sym", values="qv", observed=True).sort_index()
    q24 = piv.rolling(24, min_periods=24).sum()
    q24 = q24.drop(columns=[c for c in ["BTCUSDT", "ETHUSDT"] if c in q24.columns])
    rank = q24.rank(axis=1, ascending=False)
    ok = (rank <= 60) & (q24 >= 2e7)
    hours_in = ok.sum()
    uni = sorted(set(hours_in[hours_in >= 24].index) | {"BTCUSDT", "ETHUSDT"})
    print(f"universe {len(uni)}", flush=True)
    with open(f"{OUT}/universe.json", "w") as f:
        json.dump({"symbols": uni, "hours_in_top60": {k: int(v) for k, v in hours_in.items() if v > 0},
                   "all": syms}, f)

    to_f32(h1, ["o", "h", "l", "c", "qv", "tbqv"]).to_parquet(f"{OUT}/h1.parquet", compression="zstd")
    del piv, q24, rank, ok

    with ThreadPoolExecutor(32) as pool:
        m15 = [d for d in pool.map(lambda s: fetch_klines(s, "15m", M15_FROM), uni) if d is not None]
    m15 = pd.concat(m15, ignore_index=True)
    m15["sym"] = m15["sym"].astype("category")
    m15 = to_f32(m15.drop(columns=["tbqv"]), ["o", "h", "l", "c", "qv"])
    m15.to_parquet(f"{OUT}/m15.parquet", compression="zstd")
    print(f"m15 rows {len(m15):,}  ({time.time()-t0:.0f}s)", flush=True)

    with ThreadPoolExecutor(32) as pool:
        fu = [d for d in pool.map(fetch_funding, uni) if d is not None]
    fu = pd.concat(fu, ignore_index=True)
    fu["sym"] = fu["sym"].astype("category")
    fu.to_parquet(f"{OUT}/funding.parquet", compression="zstd")
    print(f"funding rows {len(fu):,}  ({time.time()-t0:.0f}s)", flush=True)
    for fn in os.listdir(OUT):
        print(fn, os.path.getsize(f"{OUT}/{fn}") // 1024, "KB")


if __name__ == "__main__":
    main()

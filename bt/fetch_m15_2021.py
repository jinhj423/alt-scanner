"""2021-07~12 15분봉 1회 수집 → out/m15_2021.parquet (근 5년 백테스트 보강용)"""
import sys, os, re, time
from concurrent.futures import ThreadPoolExecutor
import pandas as pd
sys.path.insert(0, "bt")
import fetch as F

MONTHS = [f"2021-{m:02d}" for m in range(7, 13)]


def one(sym):
    _, keys = F.s3_list(f"data/futures/um/monthly/klines/{sym}/15m/")
    want = [k for k in keys if k.endswith(".zip") and re.search(r"(\d{4}-\d{2})\.zip$", k).group(1) in MONTHS]
    frames = []
    for k in sorted(want):
        r = F.get(F.DL + k)
        if r is not None:
            frames.append(F.kline_frame(r.content))
    if not frames:
        return None
    d = pd.concat(frames).drop_duplicates("ts").sort_values("ts")
    d.insert(0, "sym", sym)
    return d


def main():
    syms = [s.strip() for s in open("bt/syms_2021.txt") if s.strip()]
    t0 = time.time()
    with ThreadPoolExecutor(32) as pool:
        parts = [p for p in pool.map(one, syms) if p is not None]
    df = pd.concat(parts, ignore_index=True)
    df["sym"] = df["sym"].astype("category")
    df = F.to_f32(df.drop(columns=["tbqv"]), ["o", "h", "l", "c", "qv"])
    os.makedirs("out", exist_ok=True)
    df.to_parquet("out/m15_2021.parquet", compression="zstd")
    print(f"syms {len(parts)} rows {len(df):,} ({time.time()-t0:.0f}s)", os.path.getsize("out/m15_2021.parquet") // 1024, "KB")


if __name__ == "__main__":
    main()

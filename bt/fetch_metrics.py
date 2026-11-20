"""바이낸스 무기한 일별 metrics(5분 OI·롱숏 비율·테이커 비율) → 시간 단위로 묶어 저장. GitHub Actions에서 1회 실행.
사용: python bt/fetch_metrics.py <shard> <nshards>
"""
import io, sys, time, zipfile
from concurrent.futures import ThreadPoolExecutor
import pandas as pd, requests

DL = "https://data.binance.vision/data/futures/um/daily/metrics/{s}/{s}-metrics-{d}.zip"
COLS = ["create_time", "symbol", "oi", "oiv", "top_acct", "top_pos", "ls_acct", "taker"]
sess = requests.Session()
sess.mount("https://", requests.adapters.HTTPAdapter(pool_connections=96, pool_maxsize=96))


def get(url, tries=4):
    for i in range(tries):
        try:
            r = sess.get(url, timeout=30)
            if r.status_code == 404:
                return None
            r.raise_for_status()
            return r.content
        except Exception:
            time.sleep(1 + i)
    return None


def parse(content):
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        raw = z.read(z.namelist()[0])
    df = pd.read_csv(io.BytesIO(raw))
    df = df.iloc[:, :8]
    df.columns = COLS
    t = pd.to_datetime(df.create_time)
    df["hour"] = t.dt.floor("h")
    snap = df[t.dt.minute == 0].groupby("hour")[["oi", "oiv"]].last()          # 정시 스냅샷
    mean = df.groupby("hour")[["top_acct", "top_pos", "ls_acct", "taker"]].mean()  # 그 시간 평균
    out = snap.join(mean, how="outer").reset_index()
    return out


def one(row):
    s, d = row
    c = get(DL.format(s=s, d=d))
    if c is None:
        return None
    try:
        o = parse(c)
    except Exception:
        return None
    o.insert(0, "sym", s)
    return o


def main():
    k, n = int(sys.argv[1]), int(sys.argv[2])
    need = pd.read_csv("bt/need_metrics.csv")
    syms = sorted(need.sym.unique())
    mine = set(syms[k::n])
    need = need[need.sym.isin(mine)]
    t0 = time.time()
    with ThreadPoolExecutor(64) as pool:
        parts = [p for p in pool.map(one, zip(need.sym, need.d)) if p is not None]
    print(f"shard {k}: files {len(need)} ok {len(parts)} ({time.time()-t0:.0f}s)", flush=True)
    df = pd.concat(parts, ignore_index=True)
    df["ts"] = df.hour.astype("datetime64[ms]").astype("int64")
    df = df.drop(columns=["hour"]).drop_duplicates(["sym", "ts"]).sort_values(["sym", "ts"])
    for c in ["oi", "oiv", "top_acct", "top_pos", "ls_acct", "taker"]:
        df[c] = pd.to_numeric(df[c], errors="coerce").astype("float32")
    df["sym"] = df["sym"].astype("category")
    df.to_parquet(f"out/metrics_{k}.parquet", compression="zstd")
    print("rows", len(df))


if __name__ == "__main__":
    import os
    os.makedirs("out", exist_ok=True)
    main()

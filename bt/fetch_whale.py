"""고래 추종 검증용 1회 수집 (bt-data 브랜치 전용). GitHub Actions에서 실행.
# 2026-12-13 1차
출력 out/:
  binance_metrics_btceth.parquet  BTC·ETH 5분 OI·상위 트레이더/전체 계정 롱숏 비율·테이커 비율 (2021-12~어제)
  cot.json                        CFTC Traders in Financial Futures: CME 비트코인·이더 (주간)
  hl_leaderboard.json             하이퍼리퀴드 리더보드(지금 시점)
  hl_fills.parquet                리더보드 상위 지갑들의 BTC·ETH 체결 기록(지갑당 최근 최대 1만 건)
  hl_state.json                   그 지갑들의 지금 포지션
"""
import io, json, os, time, zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import pandas as pd, requests

os.makedirs("out", exist_ok=True)
S = requests.Session()
S.mount("https://", requests.adapters.HTTPAdapter(pool_connections=64, pool_maxsize=64))

# 1) Binance metrics BTC/ETH
def met(arg):
    s, d = arg
    url = f"https://data.binance.vision/data/futures/um/daily/metrics/{s}/{s}-metrics-{d}.zip"
    for i in range(4):
        try:
            r = S.get(url, timeout=30)
            if r.status_code == 404: return None
            r.raise_for_status()
            with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                df = pd.read_csv(io.BytesIO(z.read(z.namelist()[0])))
            df = df.iloc[:, :8]; df.columns = ["t", "sym", "oi", "oiv", "top_acct", "top_pos", "ls_acct", "taker"]
            return df
        except Exception:
            time.sleep(1 + i)
    return None
jobs = []
d = date(2021, 12, 1)
while d < date.today():
    for s in ("BTCUSDT", "ETHUSDT"): jobs.append((s, d.isoformat()))
    d += timedelta(days=1)
with ThreadPoolExecutor(48) as ex:
    parts = [p for p in ex.map(met, jobs) if p is not None]
m = pd.concat(parts); m["t"] = pd.to_datetime(m.t); m.to_parquet("out/binance_metrics_btceth.parquet")
print("metrics", len(m), m.t.min(), m.t.max(), flush=True)

# 2) CFTC COT (TFF futures only)
rows = []
for kw in ("BITCOIN", "ETHER"):
    url = "https://publicreporting.cftc.gov/resource/gpe5-46if.json"
    r = S.get(url, params={"$where": f"upper(market_and_exchange_names) like '%{kw}%'", "$limit": 50000}, timeout=60)
    print("cot", kw, r.status_code, len(r.text), flush=True)
    if r.ok: rows += r.json()
json.dump(rows, open("out/cot.json", "w"))

# 3) Hyperliquid
API = "https://api.hyperliquid.xyz/info"
def post(body, tries=6):
    for i in range(tries):
        try:
            r = S.post(API, json=body, timeout=30)
            if r.status_code == 429: time.sleep(5 + 5 * i); continue
            r.raise_for_status(); return r.json()
        except Exception as e:
            time.sleep(2 + 2 * i)
    return None
lb = None
for i in range(4):
    try:
        lb = S.get("https://stats-data.hyperliquid.xyz/Mainnet/leaderboard", timeout=60).json(); break
    except Exception as e:
        print("lb err", e, flush=True); time.sleep(5)
json.dump(lb, open("out/hl_leaderboard.json", "w"))
rowsL = lb["leaderboardRows"] if lb else []
def perf(row, w):
    for k, v in row.get("windowPerformances", []):
        if k == w: return float(v.get("pnl") or 0)
    return 0.0
top = sorted(rowsL, key=lambda r: -perf(r, "allTime"))[:300]
top += sorted(rowsL, key=lambda r: -perf(r, "month"))[:100]
addrs = list(dict.fromkeys(r["ethAddress"] for r in top))
print("leaderboard rows", len(rowsL), "wallets", len(addrs), flush=True)
fills, states = [], {}
now = int(time.time() * 1000)
for n, a in enumerate(addrs):
    end = now; got = 0
    while got < 10000:
        res = post({"type": "userFillsByTime", "user": a, "startTime": 0, "endTime": end, "aggregateByTime": True})
        if not res: break
        for f in res:
            if f.get("coin") in ("BTC", "ETH"):
                fills.append({"user": a, "coin": f["coin"], "t": f["time"], "px": float(f["px"]), "sz": float(f["sz"]), "side": f["side"],
                              "start": float(f.get("startPosition") or 0), "dir": f.get("dir"), "pnl": float(f.get("closedPnl") or 0), "fee": float(f.get("fee") or 0)})
        got += len(res)
        if len(res) < 2000: break
        end = min(f["time"] for f in res) - 1
        time.sleep(1.2)
    st = post({"type": "clearinghouseState", "user": a})
    if st: states[a] = st
    time.sleep(1.2)
    if n % 25 == 0: print("wallet", n, len(fills), flush=True)
pd.DataFrame(fills).to_parquet("out/hl_fills.parquet")
json.dump(states, open("out/hl_state.json", "w"))
print("done fills", len(fills), flush=True)

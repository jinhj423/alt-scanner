"""BTC·ETH 15m/1h/4h + 펀딩 (2021~현재) 수집 → out/*.json.gz (okxbot 숏 검토용, 1회성)"""
import gzip, json, os, time, requests
S = requests.Session()
def kl(sym, tf, t, ms):
    out = []; now = time.time()*1000
    while t < now:
        r = S.get("https://fapi.binance.com/fapi/v1/klines", params={"symbol": sym, "interval": tf, "startTime": t, "limit": 1500}, timeout=20).json()
        if not isinstance(r, list) or not r: break
        out += [[int(x[0]), float(x[1]), float(x[2]), float(x[3]), float(x[4])] for x in r if int(x[6]) < now]
        t = int(r[-1][0]) + ms; time.sleep(0.1)
    return out
def fund(sym, t):
    m = {}
    while True:
        r = S.get("https://fapi.binance.com/fapi/v1/fundingRate", params={"symbol": sym, "startTime": t, "limit": 1000}, timeout=20).json()
        if not r: break
        for x in r: m[int(x["fundingTime"])] = float(x["fundingRate"])
        t = int(r[-1]["fundingTime"]) + 1
        if len(r) < 1000: break
    return m
os.makedirs("out", exist_ok=True)
T0 = {"15m": (1625097600000, 900_000), "1h": (1609459200000, 3_600_000), "4h": (1609459200000, 14_400_000)}
for s in ("BTCUSDT", "ETHUSDT"):
    d = {tf: kl(s, tf, a, b) for tf, (a, b) in T0.items()}
    d["fund"] = fund(s, 1625097600000)
    with gzip.open(f"out/{s}.json.gz", "wt") as f: json.dump(d, f)
    print(s, {k: len(v) for k, v in d.items()})

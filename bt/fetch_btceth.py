# 2026-12-08 재수집 (+ BTC 5m/15m 거래량·테이커 매수량 확장 파일)
"""BTC·ETH 15m/1h/4h + 펀딩 (2021-07~어제) — data.binance.vision 공개 파일 → out/*.json.gz (okxbot 숏 검토용, 1회성)"""
import gzip, io, json, os, zipfile, requests
from datetime import date, timedelta
S = requests.Session(); B = "https://data.binance.vision/data/futures/um"
def z(url):
    r = S.get(url, timeout=60)
    if r.status_code != 200: return []
    with zipfile.ZipFile(io.BytesIO(r.content)) as f:
        rows = f.read(f.namelist()[0]).decode().splitlines()
    return [x.split(",") for x in rows if x and x[0].isdigit()]
def months(a):
    y, m = a; t = date.today()
    while (y, m) < (t.year, t.month):
        yield y, m; y, m = (y + 1, 1) if m == 12 else (y, m + 1)
def kl(sym, tf, ext=False):
    out = {}
    for y, m in months((2021, 1)):
        for x in z(f"{B}/monthly/klines/{sym}/{tf}/{sym}-{tf}-{y}-{m:02d}.zip"): out[int(x[0])] = [int(x[0])] + [float(v) for v in (x[1:6] + [x[9]] if ext else x[1:5])]
    d = date.today().replace(day=1)
    while d < date.today():
        for x in z(f"{B}/daily/klines/{sym}/{tf}/{sym}-{tf}-{d}.zip"): out[int(x[0])] = [int(x[0])] + [float(v) for v in (x[1:6] + [x[9]] if ext else x[1:5])]
        d += timedelta(days=1)
    return [out[k] for k in sorted(out)]
def fund(sym):
    m = {}
    for y, mo in months((2021, 7)):
        for x in z(f"{B}/monthly/fundingRate/{sym}/{sym}-fundingRate-{y}-{mo:02d}.zip"): m[int(x[0])] = float(x[2])
    return m
os.makedirs("out", exist_ok=True)
for s in ("BTCUSDT", "ETHUSDT"):
    d = {tf: kl(s, tf) for tf in ("15m", "1h", "4h")}
    d["fund"] = fund(s)
    with gzip.open(f"out/{s}.json.gz", "wt") as f: json.dump(d, f)
    print(s, {k: len(v) for k, v in d.items()}, d["15m"][-1][0])
d = {tf: kl("BTCUSDT", tf, True) for tf in ("5m", "15m")}
with gzip.open("out/BTCUSDT_ext.json.gz", "wt") as f: json.dump(d, f)
print("ext", {k: len(v) for k, v in d.items()}, d["5m"][-1][0])

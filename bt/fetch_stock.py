"""주식 무기한 매수 신호 백테스트용 1회 수집 (bt-data 브랜치 전용)
1) 거래소 무기한 목록(OKX/Binance/Bitget/Bybit) 원본 저장
2) 기초 주식·ETF 일봉 전체 이력(Yahoo, yfinance)
3) OKX 주식 무기한의 일봉·펀딩 이력
"""
import json, os, time, io
import pandas as pd, requests, yfinance as yf

os.makedirs("out", exist_ok=True)
S = requests.Session(); S.headers["User-Agent"] = "Mozilla/5.0"

def save(name, url):
    try:
        r = S.get(url, timeout=60); open(f"out/{name}.json", "w").write(r.text)
        print(name, r.status_code, len(r.text)); return r.json()
    except Exception as e:
        print(name, "ERR", e); return None

okx = save("okx_swap", "https://www.okx.com/api/v5/public/instruments?instType=SWAP")
save("binance_fapi", "https://fapi.binance.com/fapi/v1/exchangeInfo")
save("bitget_usdt", "https://api.bitget.com/api/v2/mix/market/contracts?productType=USDT-FUTURES")
save("bybit_linear", "https://api.bybit.com/v5/market/instruments-info?category=linear&limit=1000")
save("okx_tickers", "https://www.okx.com/api/v5/market/tickers?instType=SWAP")

# 유니버스: S&P500 + 나스닥100 + 주요 ETF + 인기 종목
def wiki(url, col):
    try:
        h = S.get(url, timeout=60).text
        for t in pd.read_html(io.StringIO(h)):
            if col in t.columns: return [str(x).replace(".", "-") for x in t[col]]
    except Exception as e: print("wiki ERR", url, e)
    return []
spx = wiki("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies", "Symbol")
ndx = wiki("https://en.wikipedia.org/wiki/Nasdaq-100", "Ticker")
etf = "SPY QQQ IWM DIA SMH SOXX XLK XLF XLE XLV XLY XLI XLU XLB XLP XLRE XLC GLD SLV USO TLT HYG ARKK SOXL TQQQ SQQQ UVXY EWJ EWY EWT EWZ FXI KWEB INDA IBIT ETHA GDX URA TAN".split()
pop = "COIN MSTR HOOD PLTR CRCL SNOW SHOP RBLX SQ XYZ RDDT ARM TSM ASML BABA PDD JD NIO BIDU SE MELI NU SOFI UPST AFRM RIVN LCID MARA RIOT CLSK HUT IREN CORZ CIFR WULF BITF GME AMC SMCI IONQ RGTI QBTS OKLO SMR NNE HIMS CVNA DKNG UBER ABNB DASH NET CRWD ZS DDOG MDB TEAM U PATH AI SOUN BBAI APP ALAB CRWV NBIS GLXY BMNR SBET BLSH GEMI FIG KLAR OPEN APLD ASTS RKLB LUNR JOBY ACHR SPOT TTD ROKU PINS SNAP".split()
okx_bases = []
if okx and okx.get("data"):
    for d in okx["data"]:
        b = (d.get("instFamily") or d["instId"]).split("-")[0]
        okx_bases.append(b)
uni = sorted(set(spx + ndx + etf + pop + okx_bases))
print("universe", len(uni))

frames = []
for i in range(0, len(uni), 100):
    chunk = uni[i:i+100]
    for k in range(3):
        try:
            df = yf.download(chunk, period="max", interval="1d", auto_adjust=False, group_by="ticker", threads=True, progress=False)
            break
        except Exception as e: print("yf ERR", e); time.sleep(10)
    for t in chunk:
        try:
            x = df[t].dropna(how="all")
            if len(x) < 50: continue
            x = x.reset_index(); x["sym"] = t; frames.append(x)
        except Exception: pass
    print("yf", i, len(frames))
for t in ["^VIX", "^GSPC", "^NDX", "^SOX"]:
    x = yf.download(t, period="max", interval="1d", auto_adjust=False, progress=False)
    if isinstance(x.columns, pd.MultiIndex): x.columns = x.columns.get_level_values(0)
    x = x.reset_index(); x["sym"] = t; frames.append(x)
D = pd.concat(frames, ignore_index=True)
D.columns = [str(c) for c in D.columns]
D.to_parquet("out/stocks_daily.parquet"); print("daily rows", len(D), D.sym.nunique(), D.Date.max())

# 1시간봉(최근 730일) — 거래소 상장 주식만, 아래에서 OKX 목록 확정 후
# OKX 주식 무기한 식별: 기초자산이 위 유니버스 티커인 SWAP (코인과 이름 겹침은 나중에 수동 확인)
eq = []
if okx and okx.get("data"):
    cand = set(spx + ndx + etf + pop)
    for d in okx["data"]:
        b = (d.get("instFamily") or d["instId"]).split("-")[0]
        if b in cand or d.get("instCategory") not in (None, "", "1"):
            eq.append(d["instId"])
print("okx equity-like", len(eq), eq)
rows = []; fund = []
for inst in eq:
    after = ""
    for _ in range(20):
        r = S.get("https://www.okx.com/api/v5/market/history-candles", params={"instId": inst, "bar": "1H", "limit": 100, "after": after}, timeout=30).json()
        d = r.get("data") or []
        if not d: break
        for c in d: rows.append([inst] + c[:8])
        after = d[-1][0]; time.sleep(0.12)
    after = ""
    for _ in range(10):
        r = S.get("https://www.okx.com/api/v5/public/funding-rate-history", params={"instId": inst, "limit": 100, "after": after}, timeout=30).json()
        d = r.get("data") or []
        if not d: break
        for c in d: fund.append([inst, c["fundingTime"], c.get("realizedRate") or c["fundingRate"]])
        after = d[-1]["fundingTime"]; time.sleep(0.12)
pd.DataFrame(rows, columns=["inst","ts","o","h","l","c","vol","volccy","volquote"]).to_csv("out/okx_eq_1h.csv", index=False)
pd.DataFrame(fund, columns=["inst","ts","rate"]).to_csv("out/okx_eq_funding.csv", index=False)
# 상장 주식 1시간봉(Yahoo 730일)
hs = []
for t in sorted(set(b.split("-")[0] for b in eq) | set("SPY QQQ NVDA TSLA".split())):
    try:
        x = yf.download(t, period="730d", interval="1h", auto_adjust=False, progress=False)
        if isinstance(x.columns, pd.MultiIndex): x.columns = x.columns.get_level_values(0)
        x = x.reset_index(); x["sym"] = t; hs.append(x)
    except Exception as e: print("1h ERR", t, e)
if hs:
    H = pd.concat(hs, ignore_index=True); H.columns = [str(c) for c in H.columns]; H.to_parquet("out/stocks_1h.parquet")
print("done")

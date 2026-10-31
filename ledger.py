"""
신호 성과 원장 (Signal Ledger)

스캔 기록(data/scans/*.csv)에 남은 모든 시점·모든 종목에 대해
"그 뒤 실제로 어떻게 움직였나"를 OKX 15분봉으로 채워 넣고,
  - 상위 신호가 나머지 종목보다 나았는지
  - 어떤 셋업·배열·흐름에서 잘 맞았는지
  - 점수의 어떤 요소가 실제로 수익률을 예측했는지
를 성적표(텔레그램 + data/ledger/REPORT.md)로 만듭니다.

사용법
  python ledger.py                     # 설정된 시각(run_hours)일 때만 갱신, report_hour면 성적표 전송
  python ledger.py --force             # 시각과 상관없이 지금 갱신 + 성적표 전송
  python ledger.py --force --no-send   # 갱신 + REPORT.md만 (텔레그램 전송 안 함)

기록 형식 (data/ledger/날짜.csv, 날짜 = 스캔 날짜)
  scan_time, base          스캔 기록과 연결하는 키
  ret_Nh                   스캔 가격 대비 N시간 뒤 종가 수익률
  xbtc_Nh                  같은 구간 BTC 수익률을 뺀 값 (BTC 대비 초과수익)
  mfe, mae                 path_hours 동안 최대 유리폭(고가) / 최대 불리폭(저가)
  stop_hit, stop_hrs       스캔 당시 손절선(12h 저점)에 닿았는지 / 몇 시간 만에
  tgt_hit, tgt_hrs, tgt_ret  아래 타점선까지 눌림이 왔는지 / 몇 시간 만에 / 그 가격에 샀다면 구간 끝 수익률
  sim_r                    스캔 가격 진입 · 손절 12h 저점 · 목표 손절폭 x rr 로 매매했을 때 결과(R, 수수료 차감)
  done                     모든 구간이 끝나 더 이상 갱신하지 않는 행
"""
import argparse
import glob
import math
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from exchanges import make_exchange
from scanner import KST, load_config, log, send_telegram

BAR = pd.Timedelta(minutes=15)
DEFAULTS = {
    "enabled": True,
    "dir": "data/ledger",
    "horizons": [1, 4, 24, 72],
    "path_hours": 24,
    "rr": 2.0,
    "fee_pct": 0.1,
    "min_stop_pct": 0.3,
    "run_hours": [3, 9, 15, 21],
    "report_hour": 9,
    "report_days": 7,
    "report_to": "channel",
    "max_age_days": 10,
}
SCAN_COLS = ["scan_time", "rank", "base", "symbol", "score", "passed", "price", "rs_4h", "rs_24h",
             "oi_24h", "funding", "vol_ratio", "near_high", "trend", "align_up", "setup", "flow",
             "tgt_line", "tgt_dist", "rsi_1h", "ext_atr", "stop_pct"]


def ledger_cfg(cfg):
    return {**DEFAULTS, **(cfg.get("ledger") or {})}


def out_cols(lc):
    hs = lc["horizons"]
    return (["scan_time", "base"] + [f"ret_{h}h" for h in hs] + [f"xbtc_{h}h" for h in hs]
            + ["mfe", "mae", "stop_hit", "stop_hrs", "tgt_hit", "tgt_hrs", "tgt_ret", "sim_r", "done"])


# ------------------------------------------------------------------ 입출력
def load_scans(path_tpl):
    """모든 스캔 기록. 옛 파일에 없는 열은 빈 값으로 채움"""
    pattern = path_tpl.replace("%Y", "*").replace("%m", "*").replace("%d", "*")
    frames = []
    for p in sorted(glob.glob(pattern)):
        try:
            frames.append(pd.read_csv(p, encoding="utf-8-sig"))
        except Exception as e:
            log(f"스캔 기록을 읽지 못함 ({p}): {e}")
    if not frames:
        return pd.DataFrame(columns=SCAN_COLS)
    df = pd.concat(frames, ignore_index=True).reindex(columns=SCAN_COLS)
    df["passed"] = df["passed"].astype(str).str.lower() == "true"
    df = df.dropna(subset=["scan_time", "base"]).drop_duplicates(["scan_time", "base"], keep="last")
    return df.sort_values(["scan_time", "rank"]).reset_index(drop=True)


def load_ledger(d, lc):
    frames = []
    for p in sorted(glob.glob(os.path.join(d, "*.csv"))):
        try:
            frames.append(pd.read_csv(p, encoding="utf-8-sig"))
        except Exception as e:
            log(f"원장을 읽지 못함 ({p}): {e}")
    cols = out_cols(lc)
    if not frames:
        return pd.DataFrame(columns=cols)
    df = pd.concat(frames, ignore_index=True).reindex(columns=cols)
    df["done"] = df["done"].astype(str).str.lower() == "true"
    for c in ("stop_hit", "tgt_hit"):
        df[c] = df[c].map(lambda v: v if isinstance(v, bool) else
                          {"true": True, "false": False}.get(str(v).lower(), np.nan))
    return df.drop_duplicates(["scan_time", "base"], keep="last")


def save_ledger(d, df, days):
    """바뀐 날짜 파일만 다시 씀 (지난 날짜 파일은 건드리지 않아 기록이 가벼움)"""
    os.makedirs(d, exist_ok=True)
    df = df.copy()
    df["_day"] = df["scan_time"].str[:10]
    for day in sorted(days):
        part = df[df["_day"] == day].drop(columns="_day").sort_values(["scan_time", "base"])
        if part.empty:
            continue
        part.to_csv(os.path.join(d, f"{day}.csv"), index=False, encoding="utf-8-sig",
                    float_format="%.5g")


# ------------------------------------------------------------------ 사후 성과 계산
def t0_of(scan_time):
    """스캔 가격 = 이 시각에 마감된 15분봉 종가. 이후 구간은 이 시각부터 시작"""
    return pd.Timestamp(scan_time).tz_localize(KST).floor("15min").tz_convert("UTC")


def outcome(row, bars, btc, lc):
    """
    bars: 15분봉 (index = 봉 시작 시각 UTC, 마감된 봉만)
    btc:  BTC 15분봉 (같은 형식)
    """
    price = row["price"]
    t0 = t0_of(row["scan_time"])
    res = {"scan_time": row["scan_time"], "base": row["base"]}
    if bars is None or bars.empty or not price or price != price or price <= 0:
        res["done"] = False
        return res
    last_close = bars.index[-1] + BAR  # 데이터가 있는 마지막 시각
    btc_close_end = (btc.index[-1] + BAR) if btc is not None and not btc.empty else None
    btc0 = None
    if btc is not None and not btc.empty:
        prev = btc[btc.index < t0]
        btc0 = prev["close"].iloc[-1] if not prev.empty else None

    def close_at(df, end):
        """end 시각까지 마감된 마지막 종가 (end 직전 봉)"""
        w = df[df.index < end]
        return w["close"].iloc[-1] if not w.empty else math.nan

    all_done = True
    for h in lc["horizons"]:
        end = t0 + pd.Timedelta(hours=h)
        if last_close >= end:
            r = close_at(bars, end) / price - 1
            res[f"ret_{h}h"] = r
            if btc0 and btc_close_end is not None and btc_close_end >= end:
                res[f"xbtc_{h}h"] = r - (close_at(btc, end) / btc0 - 1)
            else:
                all_done = False  # BTC 캔들이 아직 없으면 다음에 다시
        else:
            all_done = False

    ph = lc["path_hours"]
    end = t0 + pd.Timedelta(hours=ph)
    path_done = last_close >= end
    w = bars[(bars.index >= t0) & (bars.index < end)]
    if path_done and not w.empty:
        hi, lo = w["high"].to_numpy(), w["low"].to_numpy()
        hrs = (w.index - t0).total_seconds().to_numpy() / 3600 + 0.25  # 그 봉이 끝난 시점
        res["mfe"] = hi.max() / price - 1
        res["mae"] = lo.min() / price - 1
        end_close = w["close"].iloc[-1]

        sp = row.get("stop_pct")
        if sp == sp and sp is not None and sp * 100 >= lc["min_stop_pct"]:
            stop = price * (1 - sp)
            hit = np.nonzero(lo <= stop)[0]
            res["stop_hit"] = bool(len(hit))
            res["stop_hrs"] = hrs[hit[0]] if len(hit) else math.nan
            # 2R 시뮬: 같은 봉에서 손절·목표가 모두 닿으면 손절로 간주 (보수적)
            target = price * (1 + lc["rr"] * sp)
            up = np.nonzero(hi >= target)[0]
            first_stop = hit[0] if len(hit) else 10 ** 9
            first_up = up[0] if len(up) else 10 ** 9
            if first_stop <= first_up and len(hit):
                r = -1.0
            elif len(up):
                r = float(lc["rr"])
            else:
                r = (end_close / price - 1) / sp
            res["sim_r"] = r - (lc["fee_pct"] / 100) / sp

        td = row.get("tgt_dist")
        if td == td and td is not None and td < 0:  # 아래에 있는 타점선까지 눌림이 왔나
            tgt = price * (1 + td)
            hit = np.nonzero(lo <= tgt)[0]
            res["tgt_hit"] = bool(len(hit))
            res["tgt_hrs"] = hrs[hit[0]] if len(hit) else math.nan
            res["tgt_ret"] = end_close / tgt - 1 if len(hit) else math.nan
    elif not path_done:
        all_done = False

    res["done"] = all_done
    return res


def fetch_bars(ex, symbol, since):
    now = pd.Timestamp.now(tz="UTC")
    n = int((now - since) / BAR) + 4
    return ex.klines(symbol, "15m", min(max(n, 10), 1440))


def update(cfg, lc, now):
    scans = load_scans(cfg.get("log_csv") or "data/scans/%Y-%m-%d.csv")
    if scans.empty:
        log("스캔 기록이 없어 원장 갱신을 건너뜁니다")
        return load_ledger(lc["dir"], lc)
    led = load_ledger(lc["dir"], lc)
    done_keys = set(zip(led.loc[led["done"], "scan_time"], led.loc[led["done"], "base"]))
    pend = scans[[k not in done_keys for k in zip(scans["scan_time"], scans["base"])]].copy()

    cutoff = (now - timedelta(days=lc["max_age_days"])).strftime("%Y-%m-%d %H:%M")
    stale = pend[pend["scan_time"] < cutoff]
    pend = pend[pend["scan_time"] >= cutoff]
    log(f"원장: 전체 {len(scans)}행 · 완료 {len(done_keys)} · 갱신 대상 {len(pend)} · 포기 {len(stale)}")

    rows = []
    if not stale.empty:  # 너무 오래돼 캔들을 못 받는 행은 있는 그대로 완료 처리
        old = led.set_index(["scan_time", "base"])
        for k in zip(stale["scan_time"], stale["base"]):
            r = old.loc[k].to_dict() if k in old.index else {}
            rows.append({**r, "scan_time": k[0], "base": k[1], "done": True})

    if not pend.empty:
        ex = make_exchange(cfg["exchange"])
        pend["t0"] = pend["scan_time"].map(t0_of)
        since_of = pend.groupby("symbol")["t0"].min() - pd.Timedelta(minutes=30)
        try:
            btc = fetch_bars(ex, ex.symbol_for("BTC"), since_of.min())
        except Exception as e:
            log(f"BTC 캔들 조회 실패 → 이번 원장 갱신 건너뜀: {e}")
            return led
        bars_of, errors = {}, []
        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = {pool.submit(fetch_bars, ex, s, t): s for s, t in since_of.items()}
            for f in as_completed(futs):
                s = futs[f]
                try:
                    bars_of[s] = f.result()
                except Exception as e:
                    errors.append(f"{s}: {e}")
        if errors:
            log(f"캔들 조회 실패 {len(errors)}개 (다음에 다시 시도): " + "; ".join(errors[:3]))
        for _, r in pend.iterrows():
            bars = bars_of.get(r["symbol"])
            if bars is None:  # 조회 실패 → 기존 기록 유지, 다음에 다시
                continue
            rows.append(outcome(r, bars, btc, lc))

    if rows:
        new = pd.DataFrame(rows).reindex(columns=out_cols(lc))
        new["done"] = new["done"].fillna(False).astype(bool)
        led = pd.concat([led, new], ignore_index=True).drop_duplicates(["scan_time", "base"], keep="last")
        save_ledger(lc["dir"], led, set(new["scan_time"].str[:10]))
        log(f"원장 저장: {len(new)}행 갱신 (완료 {int(new['done'].sum())})")
    return led


# ------------------------------------------------------------------ 집계
def mark_picks(scans, top_k):
    """각 스캔에서 텔레그램으로 나간 상위 top_k(조건 통과 종목 중 순위순)와 신규 진입 표시"""
    s = scans.copy()
    s["pick_rank"] = np.nan
    ok = s["passed"]
    s.loc[ok, "pick_rank"] = s[ok].groupby("scan_time").cumcount() + 1
    s["pick"] = s["pick_rank"] <= top_k
    times = sorted(s["scan_time"].unique())
    prev_t = dict(zip(times[1:], times[:-1]))
    picks = s[s["pick"]].groupby("scan_time")["base"].apply(set).to_dict()
    new = []
    for t, b, p in zip(s["scan_time"], s["base"], s["pick"]):
        if not p:
            new.append(False)
            continue
        pt = prev_t.get(t)
        gap_ok = pt is not None and (pd.Timestamp(t) - pd.Timestamp(pt)) <= pd.Timedelta(minutes=90)
        new.append(not (gap_ok and b in picks.get(pt, set())))
    s["new_pick"] = new
    return s


def stats(g, h=24):
    x = g[f"xbtc_{h}h"].dropna()
    r = g[f"ret_{h}h"].dropna()
    sim = g["sim_r"].dropna()
    return dict(n=len(r), ret=r.mean() if len(r) else math.nan,
                med=x.median() if len(x) else math.nan,
                xbtc=x.mean() if len(x) else math.nan,
                up=(r > 0).mean() if len(r) else math.nan,
                beat=(x > 0).mean() if len(x) else math.nan,
                simr=sim.mean() if len(sim) else math.nan, simn=len(sim))


def rank_ic(df, col, target):
    """스캔 시점별 순위상관(점수 순위 vs 이후 수익 순위)의 평균"""
    vals = []
    for _, g in df[["scan_time", col, target]].dropna().groupby("scan_time"):
        if len(g) >= 8 and g[col].nunique() > 1:
            vals.append(g[col].rank().corr(g[target].rank()))
    return (float(np.mean(vals)), len(vals)) if vals else (math.nan, 0)


FACTORS = [("score", "종합 점수"), ("rs_24h", "BTC대비 24h"), ("rs_4h", "BTC대비 4h"),
           ("oi_24h", "OI 24h"), ("vol_ratio", "거래량"), ("near_high", "7일 고점 근접"),
           ("funding", "펀딩비"), ("rsi_1h", "RSI 1h"), ("ext_atr", "EMA20 이격")]


def p(x, d=1):
    return "-" if x is None or x != x else f"{x * 100:+.{d}f}%"


def pr(x, d=0):
    return "-" if x is None or x != x else f"{x * 100:.{d}f}%"


def rr_(x):
    return "-" if x is None or x != x else f"{x:+.2f}R"


def build_report(scans, led, cfg, lc, now):
    top_k = cfg["scan"]["top_k"]
    s = mark_picks(scans, top_k)
    df = s.merge(led, on=["scan_time", "base"], how="inner")
    df = df[df["ret_24h"].notna()]
    since = (now - timedelta(days=lc["report_days"])).strftime("%Y-%m-%d %H:%M")
    periods = [(f"최근 {lc['report_days']}일", df[df["scan_time"] >= since]), ("전체 기간", df)]
    return df, periods, top_k


def groups(d, top_k):
    picks = d[d["pick"]]
    out = {
        "basic": [(f"상위 {top_k}", d[d["pick"]]), ("나머지", d[~d["pick"]]), ("전 종목", d)],
        "rank": [("1~3위", picks[picks["pick_rank"] <= 3]),
                 (f"4~{top_k}위", picks[picks["pick_rank"] > 3])],
        "setup": [(k, picks[picks["setup"] == k]) for k in ["타점 근접", "눌림 대기", "과열", "추세선 아래"]],
        "trend": [(k, picks[picks["trend"] == k]) for k in ["정배열", "혼조", "역배열"]],
        "align": [(f"{k}/3", picks[picks["align_up"] == k]) for k in [3, 2, 1, 0]],
        "flow": [(k, picks[picks["flow"] == k]) for k in ["신규 롱", "숏 청산", "신규 숏", "롱 청산"]]
                + [("흐름 표시 없음", picks[picks["flow"].isna() | (picks["flow"] == "")])],
        "new": [("🆕 신규 진입", picks[picks["new_pick"]]), ("연속 상위", picks[~picks["new_pick"]])],
    }
    return out


def md_table(rows):
    lines = ["| 구분 | 건수 | 24h 평균 | BTC대비 평균 | BTC대비 중앙값 | 상승 확률 | BTC 이긴 확률 | 2R 시뮬 기대값 |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for name, g in rows:
        st = stats(g)
        if st["n"] == 0:
            continue
        flag = " ⚠️" if st["n"] < 30 else ""
        lines.append(f"| {name}{flag} | {st['n']} | {p(st['ret'])} | {p(st['xbtc'])} | {p(st['med'])} | "
                     f"{pr(st['up'])} | {pr(st['beat'])} | {rr_(st['simr'])} |")
    return "\n".join(lines)


def write_md(path, df, periods, top_k, lc, now):
    L = ["# 스캐너 성적표",
         "",
         f"갱신: {now:%Y-%m-%d %H:%M} KST · 24시간이 지난 신호만 집계 · "
         f"2R 시뮬은 왕복 수수료 {lc['fee_pct']}% 차감 · ⚠️ = 30건 미만(참고만)",
         ""]
    titles = {"basic": "상위 신호 vs 나머지", "rank": "순위별 (상위 신호)", "setup": "셋업 태그별 (상위 신호)",
              "trend": "EMA200 배열별 (상위 신호)", "align": "상승 기울기 개수별 (상위 신호)",
              "flow": "가격·OI 흐름별 (상위 신호)", "new": "신규 진입 vs 연속 상위"}
    for pname, d in periods:
        if d.empty:
            continue
        L += [f"## {pname} ({d['scan_time'].min()} ~ {d['scan_time'].max()}, 스캔 {d['scan_time'].nunique()}회)", ""]
        g = groups(d, top_k)
        for k, t in titles.items():
            L += [f"### {t}", "", md_table(g[k]), ""]

        picks = d[d["pick"]]
        L += ["### 시간대별 수익 (상위 신호, BTC대비 평균)", "",
              "| 구간 | 상위 | 나머지 |", "|---|---:|---:|"]
        for h in lc["horizons"]:
            c = f"xbtc_{h}h"
            if c in d and d[c].notna().any():
                L.append(f"| {h}시간 | {p(picks[c].mean(), 2)} | {p(d[~d['pick']][c].mean(), 2)} |")
        L.append("")

        L += ["### 경로 (상위 신호, 24시간 안)", "", "| 셋업 | 건수 | 최대 유리폭 | 최대 불리폭 | 12h저점 손절 도달 | 타점 눌림 도달 | 타점에서 샀다면 |",
              "|---|---:|---:|---:|---:|---:|---:|"]
        for name, g2 in [("전체", picks)] + groups(d, top_k)["setup"]:
            g2 = g2[g2["mfe"].notna()]
            if g2.empty:
                continue
            th = g2["tgt_hit"].dropna().astype(bool) if "tgt_hit" in g2 else pd.Series(dtype=bool)
            sh = g2["stop_hit"].dropna().astype(bool)
            L.append(f"| {name} | {len(g2)} | {p(g2['mfe'].median())} | {p(g2['mae'].median())} | "
                     f"{pr(sh.mean()) if len(sh) else '-'} | {pr(th.mean()) if len(th) else '-'} | "
                     f"{p(g2['tgt_ret'].mean())} |")
        L += ["", "유리폭·불리폭은 중앙값. '타점에서 샀다면' = 아래 타점선까지 눌림이 왔을 때 그 가격 진입 → 24h 뒤 종가 수익 평균.", ""]

        L += ["### 요소별 예측력 (전 종목, 순위상관 IC)", "",
              "스캔 시점마다 '그 값의 순위'와 '이후 BTC대비 수익 순위'의 상관을 구해 평균. "
              "0보다 크면 높을수록 이후 수익이 좋았다는 뜻, 음수면 반대. 보통 ±0.03 이상이면 눈여겨볼 만함.", "",
              "| 요소 | 4h IC | 24h IC | 스캔 수 |", "|---|---:|---:|---:|"]
        for col, name in FACTORS:
            ic4, _ = rank_ic(d, col, "xbtc_4h")
            ic24, n = rank_ic(d, col, "xbtc_24h")
            L.append(f"| {name} | {fmt_ic(ic4)} | {fmt_ic(ic24)} | {n} |")
        L.append("")
    if len(L) <= 4:
        L.append("아직 24시간이 지난 신호가 없습니다.")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")


def fmt_ic(x):
    return "-" if x != x else f"{x:+.3f}"


SETUP_ICON = {"타점 근접": "🎯", "눌림 대기": "⏳", "과열": "⚠️", "추세선 아래": "📉"}
TREND_ICON = {"정배열": "🟢", "혼조": "🟡", "역배열": "🔴"}


MIN_PICKS = 30      # 상위 신호가 이보다 적으면 판정·시사점 보류
MIN_IC_SCANS = 10   # 지표 예측력은 스캔 이 횟수 이상일 때만 표시


def ic_word(x):
    """순위상관(IC)을 말로"""
    if x != x:
        return "-"
    a = abs(x)
    if a < 0.03:
        return "거의 무관"
    side = "맞음" if x > 0 else "반대로 감"
    return ("약하게 " if a < 0.08 else "꽤 ") + side


def verdict(diff):
    """상위 vs 나머지 BTC대비 차이(비율) → 한 줄 판정"""
    if diff != diff:
        return "판단할 데이터 부족"
    if diff >= 0.003:
        return f"✅ 상위가 나머지보다 {abs(diff) * 100:.1f}%p 더 올랐어요"
    if diff <= -0.003:
        return f"❌ 상위가 나머지보다 {abs(diff) * 100:.1f}%p 덜 올랐어요"
    return "➖ 상위와 나머지 차이가 거의 없어요"


def takeaways(g, d, top_k, min_n=30):
    """데이터에서 자동으로 뽑는 시사점 (최대 4개)"""
    out = []
    a, b = stats(g["basic"][0][1]), stats(g["basic"][1][1])
    diff = a["xbtc"] - b["xbtc"] if a["n"] and b["n"] else math.nan
    if diff == diff and diff <= -0.003:
        out.append("점수 순위만 믿으면 손해였어요")
    elif diff == diff and diff >= 0.003:
        out.append("점수 상위 위주로 보는 게 유효했어요")

    setups = [(k, stats(gg)) for k, gg in g["setup"]]
    setups = [(k, st) for k, st in setups if st["n"] >= min_n and st["xbtc"] == st["xbtc"]]
    if setups:
        best = max(setups, key=lambda x: x[1]["xbtc"])
        worst = min(setups, key=lambda x: x[1]["xbtc"])
        if worst[1]["xbtc"] <= -0.02:
            out.append(f"{SETUP_ICON[worst[0]]}{worst[0]}은 추격 금지 ({p(worst[1]['xbtc'])})")
        if best[0] != worst[0] and best[1]["xbtc"] > 0:
            out.append(f"{SETUP_ICON[best[0]]}{best[0]}가 가장 좋았어요 ({p(best[1]['xbtc'])})")

    ics = [(col, name, *rank_ic(d, col, "xbtc_24h")) for col, name in FACTORS[1:]]
    ics = [(c, n, v) for c, n, v, k in ics if v == v and k >= MIN_IC_SCANS]
    neg = sorted([x for x in ics if x[2] <= -0.05], key=lambda x: x[2])
    pos = sorted([x for x in ics if x[2] >= 0.05], key=lambda x: -x[2])
    if neg:
        col, name, v = neg[0]
        hint = "\n  → 과열 기준 낮추기 검토" if col in ("rsi_1h", "ext_atr") else ""
        out.append(f"{name} 높을수록 성과 나빴어요{hint}")
    if pos and len(out) < 4:
        out.append(f"{pos[0][1]} 높을수록 성과 좋았어요")
    return out[:4]


def telegram_report(df, periods, top_k, lc, now):
    """
    휴대폰에서 읽기 쉽게: 결론(한 줄 요약·시사점) → 근거 숫자 → 용어 설명 순서.
    한 줄은 짧게 끊음.
    """
    pname, d = periods[0]
    if d.empty:
        return None
    btc = (d["ret_24h"] - d["xbtc_24h"]).groupby(d["scan_time"]).first().mean()
    g = groups(d, top_k)
    a, b = stats(g["basic"][0][1]), stats(g["basic"][1][1])
    diff = a["xbtc"] - b["xbtc"] if a["n"] and b["n"] else math.nan
    ic, ic_n = rank_ic(d, "score", "xbtc_24h")
    if ic_n < MIN_IC_SCANS:
        ic = math.nan
    t0, t1 = pd.Timestamp(d["scan_time"].min()), pd.Timestamp(d["scan_time"].max())
    days = max(1, (t1 - t0).days + 1)

    L = [f"<b>📒 스캐너 성적표 · {now:%m/%d}</b>",
         f"{t0:%m/%d}~{t1:%m/%d} 신호 {a['n']}건 · 24시간 뒤 결과",
         f"같은 기간 BTC 평균 {p(btc)}"]
    if days < 7:
        L.append(f"<i>아직 {days}일치라 참고만 하세요</i>")

    if a["n"] < MIN_PICKS:
        L += ["", "<b>📌 한 줄 요약</b>", f"⏳ 상위 신호가 아직 {a['n']}건이라 판단 보류"]
        tk = []
    else:
        L += ["", "<b>📌 한 줄 요약</b>", verdict(diff)]
        tk = takeaways(g, d, top_k)
    if tk:
        L += ["", "<b>💡 시사점</b>"] + [f"· {x}" for x in tk]

    L += ["", f"<b>1️⃣ 상위 {top_k}개 성적</b>",
          f"상위: 평균 {p(a['ret'])} · 오른 비율 {pr(a['up'])}",
          f"나머지: 평균 {p(b['ret'])} · 오른 비율 {pr(b['up'])}",
          f"점수↔수익 관계: {ic_word(ic)}"]

    rows = []
    for k, gg in g["setup"]:
        st = stats(gg)
        if st["n"]:
            rows.append((k, st))
    if rows:
        rows.sort(key=lambda x: -(x[1]["xbtc"] if x[1]["xbtc"] == x[1]["xbtc"] else -9))
        L += ["", "<b>2️⃣ 셋업별 (좋은 순)</b>"]
        for k, st in rows:
            mark = " ✅" if st["xbtc"] > 0 and st["n"] >= 30 else (" ❌" if st["xbtc"] <= -0.02 and st["n"] >= 30 else "")
            small = " (적음)" if st["n"] < 30 else ""
            L.append(f"{SETUP_ICON[k]}{k.replace(' ', '')} {p(st['xbtc'])} · {rr_(st['simr'])} · {st['n']}건{small}{mark}")

    tr = [(k, stats(gg)) for k, gg in g["trend"]]
    tr = [f"{TREND_ICON[k]}{k} {p(st['xbtc'])}" for k, st in tr if st["n"]]
    nw, ct = stats(g["new"][0][1]), stats(g["new"][1][1])
    L += ["", "<b>3️⃣ 배열·진입 시점</b>"] + tr
    L.append(f"🆕처음 진입 {p(nw['xbtc'])} · 연속 {p(ct['xbtc'])}")
    wait = g["setup"][1][1]
    th = wait["tgt_hit"].dropna().astype(bool)
    if len(th):
        L.append(f"⏳눌림대기 {pr(th.mean())}가 타점까지 내려옴")
        L.append(f"   거기서 샀다면 평균 {p(wait['tgt_ret'].mean())}")

    ics = [(name, v if k >= MIN_IC_SCANS else math.nan)
           for (col, name) in FACTORS[1:] for v, k in [rank_ic(d, col, "xbtc_24h")]]
    good = [n for n, v in sorted(ics, key=lambda x: -x[1] if x[1] == x[1] else 9) if v == v and v >= 0.03][:3]
    bad = [n for n, v in sorted(ics, key=lambda x: x[1] if x[1] == x[1] else 9) if v == v and v <= -0.03][:3]
    if good or bad:
        L += ["", "<b>4️⃣ 이후 수익을 맞힌 지표</b>"]
        if good:
            L += ["👍 높을수록 좋았음", "   " + ", ".join(good)]
        if bad:
            L += ["👎 높을수록 나빴음", "   " + ", ".join(bad)]

    L += ["", "<i>2️⃣~4️⃣의 %는 BTC 수익을 뺀 값",
          "R = 손절폭 기준 손익 (+1R = 손절폭만큼 이익)",
          "  12h 저점 손절 · 손절폭 2배 익절 가정",
          f"수수료 {lc['fee_pct']}% 반영 · 30건 미만은 참고만",
          "자세한 표: data/ledger/REPORT.md</i>"]
    return "\n".join(L)


# ------------------------------------------------------------------ 실행
def main():
    ap = argparse.ArgumentParser(description="스캐너 신호 성과 원장")
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--force", action="store_true", help="설정 시각과 상관없이 지금 갱신·전송")
    ap.add_argument("--no-send", action="store_true", help="텔레그램 전송 안 함")
    args = ap.parse_args()

    cfg = load_config(args.config)
    lc = ledger_cfg(cfg)
    now = datetime.now(KST)
    if not lc["enabled"]:
        log("원장 꺼짐 (config.yaml ledger.enabled)")
        return
    if not args.force and now.hour not in (lc["run_hours"] or []):
        log(f"원장 갱신 시각 아님 ({now:%H}시, 설정 {lc['run_hours']}) → 건너뜀")
        return

    led = update(cfg, lc, now)
    scans = load_scans(cfg.get("log_csv") or "data/scans/%Y-%m-%d.csv")
    df, periods, top_k = build_report(scans, led, cfg, lc, now)
    write_md(os.path.join(lc["dir"], "REPORT.md"), df, periods, top_k, lc, now)
    log(f"성적표 작성: 24h 완료 신호 {len(df)}행")

    send = args.force or (lc["report_hour"] is not None and now.hour == lc["report_hour"])
    if args.no_send or not send or not cfg["telegram"].get("enabled"):
        return
    text = telegram_report(df, periods, top_k, lc, now)
    if not text:
        log("성적표에 쓸 완료 신호가 아직 없어 전송 생략")
        return
    print(text)
    chat = cfg["telegram"].get("error_chat_id") if lc["report_to"] == "personal" else None
    if not send_telegram(cfg, text, chat_id=chat or None):
        raise RuntimeError("성적표 텔레그램 전송 실패")
    log("성적표 전송 완료")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as e:
        log(f"원장 실패: {e}")
        try:
            from scanner import notify_error
            notify_error(load_config("config.yaml"), f"[성적표] {e}")
        except Exception:
            pass
        sys.exit(1)

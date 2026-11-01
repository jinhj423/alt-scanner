"""
알트코인 상승 후보 스캐너 (선물, 공개 데이터 전용 / 주문 기능 없음)

사용법
  python scanner.py --once            # 한 번 스캔 + 알림 후 종료 (GitHub Actions가 쓰는 방식)
  python scanner.py                   # PC에서 계속 켜두고 주기적으로 스캔
  python scanner.py --test-telegram   # 텔레그램 연결 테스트
  python scanner.py --config my.yaml  # 다른 설정 파일 사용

직전 상위 목록은 state 파일(기본 data/state.json)에 저장되어
1회 실행을 반복해도 '신규 진입' 비교가 이어집니다.
"""
import argparse
import csv
import html
import json
import math
import os
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests
import yaml

import indicators as ind
from binance_lines import BINANCE_KLINES
from binance_symbols import BINANCE
from exchanges import ExchangeError, make_exchange

KST = timezone(timedelta(hours=9))
BARS = 500  # 1h·4h 캔들 수 (EMA200 워밍업 포함)
BARS_15M = 900  # 15m는 타점선(EMA200)이 TradingView 값과 맞도록 더 길게
CHART_INTERVAL = 15  # 차트 링크를 열 때 시간봉(분). config telegram.chart_interval로 변경
LINE_SOURCE = "okx"  # 타점선 계산 기준: binance(가능하면 바이낸스 차트) / okx. config scan.line_source
STOP_LOOKBACK = 12  # 손절 기준 = 최근 12시간(1h봉) 최저가

try:  # 윈도우 콘솔 한글 깨짐 방지
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def log(msg):
    print(f"[{datetime.now(KST):%m-%d %H:%M:%S}] {msg}", flush=True)


def load_config(path):
    with open(path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    tg = cfg.setdefault("telegram", {})
    tg["bot_token"] = os.environ.get("TELEGRAM_BOT_TOKEN") or tg.get("bot_token") or ""
    tg["chat_id"] = os.environ.get("TELEGRAM_CHAT_ID") or tg.get("chat_id") or ""
    tg["error_chat_id"] = os.environ.get("TELEGRAM_ERROR_CHAT_ID") or tg.get("error_chat_id") or ""
    return cfg


def load_state(path):
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        log(f"상태 파일을 읽지 못해 새로 시작합니다: {e}")
        return None


def save_state(path, exchange, top):
    if not path:
        return
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"exchange": exchange, "top": top,
                   "updated": datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST")},
                  f, ensure_ascii=False, indent=2)


# ------------------------------------------------------------------ 종목 분석
def analyze(ex, symbol, with_extras=True):
    df15 = ex.klines(symbol, "15m", BARS_15M)
    df1h = ex.klines(symbol, "1h", BARS)
    df4h = ex.klines(symbol, "4h", BARS)
    if len(df15) < 300 or len(df1h) < 210 or len(df4h) < 210:
        raise ExchangeError(f"캔들 부족 (신규 상장 등): 15m={len(df15)} 1h={len(df1h)} 4h={len(df4h)}")

    c1h = df1h["close"]
    up, down = ind.slope_alignment(df15)
    hi7d = df4h["high"].iloc[-42:].max()
    p1h = c1h.iloc[-1]          # 과열·손절은 1시간봉 기준으로 일관되게
    atr1h = ind.atr(df1h).iloc[-1]
    tgt_line, tgt_dist, tgt_src = *ind.entry_distance(df15), "OKX"
    if LINE_SOURCE == "binance":
        base = symbol.split("-")[0] if "-" in symbol else symbol[:-4]
        bsym = BINANCE.resolve(base)
        if bsym:
            bdf, src = BINANCE_KLINES.get(bsym, base, BARS_15M)
            if bdf is not None:
                tgt_line, tgt_dist = ind.entry_distance(bdf)
                tgt_src = src
    swing_low = df1h["low"].iloc[-STOP_LOOKBACK:].min()
    r = dict(
        symbol=symbol,
        price=df15["close"].iloc[-1],
        ret_4h=ind.ret(c1h, 4),
        ret_24h=ind.ret(c1h, 24),
        trend=ind.mtf_trend(df15["close"], c1h, df4h["close"]),
        align_up=up,
        align_down=down,
        vol_ratio=ind.volume_ratio(df1h["turnover"]),
        near_high=df15["close"].iloc[-1] / hi7d - 1 if hi7d > 0 else math.nan,
        oi_4h=math.nan,
        oi_24h=math.nan,
        funding=math.nan,
        rsi_1h=ind.rsi(c1h).iloc[-1],
        ext_atr=(p1h - ind.ema(c1h, 20).iloc[-1]) / atr1h if atr1h > 0 else math.nan,
        atr_pct=atr1h / p1h if p1h > 0 else math.nan,
        stop_pct=max(0.0, 1 - swing_low / p1h) if p1h > 0 else math.nan,
        tgt_line=tgt_line,
        tgt_dist=tgt_dist,
        tgt_src=tgt_src,
    )
    if with_extras:
        oi = ex.oi_history(symbol, 48)
        if len(oi) >= 25:
            r["oi_4h"] = oi.iloc[-1] / oi.iloc[-5] - 1
            r["oi_24h"] = oi.iloc[-1] / oi.iloc[-25] - 1
        r["funding"] = ex.funding(symbol)
    return r


def flow_tag(ret, oi, th):
    """가격·OI 24h 변화로 움직임의 성격 판단"""
    if ret != ret or oi != oi:
        return ""
    if oi >= th:
        return "신규 롱" if ret > 0 else "신규 숏"
    if oi <= -th:
        return "숏 청산" if ret > 0 else "롱 청산"
    return ""


def setup_tag(r, st):
    """셋업 상태: 과열 > 추세선 아래 > 타점 근접 > 눌림 대기"""
    if (r["rsi_1h"] >= st["rsi_hot"]) or (r["ext_atr"] == r["ext_atr"] and r["ext_atr"] >= st["ext_atr_hot"]):
        return "과열"
    d = r["tgt_dist"]
    if d != d:
        return ""
    if d > 0:
        return "추세선 아래"
    if -d <= st["near_pct"] / 100:
        return "타점 근접"
    return "눌림 대기"


SETUP_DEFAULT = {"near_pct": 0.5, "rsi_hot": 75, "ext_atr_hot": 3.0, "oi_flow_pct": 2.0}
SETUP_ICON = {"타점 근접": "🎯", "눌림 대기": "⏳", "과열": "⚠️", "추세선 아래": "📉"}


def score(df, cfg):
    w = cfg["weights"]
    sc = cfg["scan"]
    s = (
        w["rs_24h"] * ind.pct_rank(df["rs_24h"])
        + w["rs_4h"] * ind.pct_rank(df["rs_4h"])
        + w["oi_24h"] * ind.pct_rank(df["oi_24h"])
        + w["volume"] * ind.pct_rank(df["vol_ratio"])
        + w["near_high"] * ind.pct_rank(df["near_high"])
    )
    total_w = sum(w.values())
    s = s / total_w * 100

    hot = sc["funding_hot"]
    adj = pd.Series(0.0, index=df.index)
    adj[df["funding"] >= hot] -= sc.get("funding_hot_penalty", 15)  # 롱 과밀
    squeeze = (df["funding"] <= 0) & (df["ret_24h"] > 0)
    adj[squeeze] += sc.get("squeeze_bonus", 5)  # 숏 연료 + 가격 상승

    # 추세·기울기는 '거르는 조건'이 아니라 점수 가감 (조건이 틀릴 수도 있으니)
    tb = sc.get("trend_bonus", {"정배열": 10, "혼조": 0, "역배열": -10})
    adj += df["trend"].map(tb).fillna(0)
    adj += df["align_up"] * sc.get("align_bonus", 3)
    # 가점까지 모두 받은 최댓값이 100점이 되도록 환산 (동점 100점이 몰리지 않게)
    max_total = 100 + max(tb.values(), default=0) + 3 * sc.get("align_bonus", 3) \
        + sc.get("squeeze_bonus", 5)
    return ((s + adj).clip(lower=0) * 100 / max_total).round(1)


def run_scan(ex, cfg):
    t0 = time.time()
    u = cfg["universe"]
    tk = ex.tickers()
    excl = set(x.upper() for x in u.get("exclude", []))
    tk = tk[~tk["base"].str.upper().isin(excl | {"BTC"})]
    tk = tk[tk["turnover24h"] >= u["min_turnover_usdt"]]
    tk = tk.nlargest(u["top_n"], "turnover24h")
    base_of = dict(zip(tk["symbol"], tk["base"]))

    btc = analyze(ex, ex.symbol_for("BTC"), with_extras=False)

    rows, errors = [], []
    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = {pool.submit(analyze, ex, sym): sym for sym in tk["symbol"]}
        for f in as_completed(futs):
            sym = futs[f]
            try:
                rows.append(f.result())
            except Exception as e:
                errors.append(f"{base_of.get(sym, sym)}: {e}")

    if not rows:
        raise ExchangeError("분석된 종목이 없습니다. 네트워크나 거래소 상태를 확인하세요.")
    if LINE_SOURCE == "binance":
        log(BINANCE_KLINES.summary())

    df = pd.DataFrame(rows)
    df["base"] = df["symbol"].map(base_of)
    df["turnover24h"] = df["symbol"].map(dict(zip(tk["symbol"], tk["turnover24h"])))
    df["rs_4h"] = df["ret_4h"] - btc["ret_4h"]
    df["rs_24h"] = df["ret_24h"] - btc["ret_24h"]
    df["score"] = score(df, cfg)

    sc = cfg["scan"]
    passed = pd.Series(True, index=df.index)
    if sc.get("require_trend", False):
        passed &= df["trend"] == "정배열"
    passed &= df["align_up"] >= sc.get("min_alignment", 0)
    df["passed"] = passed
    st = {**SETUP_DEFAULT, **(sc.get("setup") or {})}
    df["flow"] = [flow_tag(a, b, st["oi_flow_pct"] / 100) for a, b in zip(df["ret_24h"], df["oi_24h"])]
    df["setup"] = [setup_tag(r, st) for _, r in df.iterrows()]
    df = df.sort_values("score", ascending=False).reset_index(drop=True)

    return dict(df=df, btc=btc, errors=errors, elapsed=time.time() - t0,
                time=datetime.now(KST), exchange=ex.name.upper())


# ------------------------------------------------------------------ 출력
def fmt_pct(x, digits=1, sign=True):
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "-"
    return f"{x * 100:+.{digits}f}%" if sign else f"{x * 100:.{digits}f}%"


def fmt_x(x):
    return "-" if x is None or math.isnan(x) else f"x{x:.1f}"


def console_report(res, top_k):
    df = res["df"]
    btc = res["btc"]
    print()
    print(f"=== {res['exchange']} 알트 스캔 {res['time']:%Y-%m-%d %H:%M} KST "
          f"({len(df)}종목, {res['elapsed']:.0f}초) ===")
    print(f"BTC 24h {fmt_pct(btc['ret_24h'])} | 4h {fmt_pct(btc['ret_4h'])} | 배열 {btc['trend']}")
    show = df[df["passed"]].head(top_k)
    if show.empty:
        print("\n조건(정배열·기울기 일치)을 통과한 종목이 없습니다. 점수 상위 5개만 참고로 표시합니다.")
        show = df.head(5)
    table = pd.DataFrame({
        "#": range(1, len(show) + 1),
        "coin": show["base"].values,
        "score": show["score"].values,
        "RS24h": [fmt_pct(x) for x in show["rs_24h"]],
        "RS4h": [fmt_pct(x) for x in show["rs_4h"]],
        "OI24h": [fmt_pct(x, 0) for x in show["oi_24h"]],
        "fund": [fmt_pct(x, 3) for x in show["funding"]],
        "vol": [fmt_x(x) for x in show["vol_ratio"]],
        "7dHigh": [fmt_pct(x) for x in show["near_high"]],
        "trend": ["UP" if t == "정배열" else "DOWN" if t == "역배열" else "MIX" for t in show["trend"]],
        "align": [f"{u}/3" for u in show["align_up"]],
    })
    print(table.to_string(index=False))
    if res["errors"]:
        print(f"\n건너뛴 종목 {len(res['errors'])}개: " + "; ".join(res["errors"][:5])
              + (" ..." if len(res["errors"]) > 5 else ""))
    print()


TREND_ICON = {"정배열": "🟢", "혼조": "🟡", "역배열": "🔴"}


def chart_link(exchange, symbol, base, target="binance"):
    """
    코인 이름에 걸 링크. (url, 표시용 꼬리표) 반환
      binance:     TradingView 바이낸스 무기한 선물 차트 (예: BINANCE:1000PEPEUSDT.P)
                   바이낸스에 없는 코인은 거래 중인 거래소 차트로 대체
      tradingview: TradingView 거래 중인 거래소 무기한 선물 차트 (예: OKX:SOLUSDT.P)
      exchange:    거래소 선물 거래 화면
    """
    ex = exchange.lower()
    tv = "https://www.tradingview.com/chart/?symbol={}%3A{}.P&interval=" + str(CHART_INTERVAL)
    tv_ex = {"okx": "OKX", "bybit": "BYBIT"}.get(ex)
    if target == "binance":
        bsym = BINANCE.resolve(base)
        if bsym:
            return tv.format("BINANCE", bsym), ""
        target = "tradingview"
        tag = f" ({exchange.upper()})"
    else:
        tag = ""
    if target == "tradingview" and tv_ex:
        return tv.format(tv_ex, f"{base}USDT"), tag
    if ex == "okx":
        return f"https://www.okx.com/trade-swap/{symbol.lower()}", tag
    if ex == "bybit":
        return f"https://www.bybit.com/trade/usdt/{symbol}", tag
    return "", ""


def fmt_dist(x):
    """타점 거리: 1% 미만은 소수 둘째 자리까지"""
    if x != x:
        return "-"
    return fmt_pct(x, 2 if abs(x) < 0.01 else 1)


def telegram_text(res, top_k, new_set, funding_hot=0.0005, link_target="binance", prev_rank=None,
                  streak=None):
    """
    휴대폰에서 줄이 밀리지 않도록 한 줄을 짧게(한글 기준 약 16자 이내) 끊어서 구성
    """
    df = res["df"]
    btc = res["btc"]
    picks = df[df["passed"]].head(top_k)
    tc = df["trend"].value_counts()
    head = (f"<b>📡 {res['exchange']} · {res['time']:%m/%d %H:%M}</b>\n"
            f"BTC 24h {fmt_pct(btc['ret_24h'])} · 4h {fmt_pct(btc['ret_4h'])}"
            f" · {TREND_ICON.get(btc['trend'], '')}{btc['trend']}\n"
            f"시장 {len(df)}종목 🟢{tc.get('정배열', 0)} 🟡{tc.get('혼조', 0)} 🔴{tc.get('역배열', 0)}")
    if picks.empty:
        return head + "\n\n조건을 통과한 종목이 없습니다."
    sc = picks["setup"].value_counts()
    head += "\n셋업 " + "  ".join(f"{SETUP_ICON[k]}{sc[k]}" for k in SETUP_ICON if sc.get(k))

    blocks = []
    for i, r in enumerate(picks.itertuples(), 1):
        name = html.escape(r.base)
        url, tag = chart_link(res["exchange"], r.symbol, r.base, link_target)
        name = (f'<a href="{html.escape(url)}">{name}</a>' if url else name) + html.escape(tag)

        prev = (prev_rank or {}).get(r.base)
        if r.base in new_set:
            move = " 🆕"
        elif prev and prev != i:
            move = f" ▲{prev - i}" if prev > i else f" ▼{i - prev}"
        else:
            move = ""
        hrs = (streak or {}).get(r.base, 1)
        cont = f" · {hrs}h째" if hrs >= 2 else ""

        setup = f"{SETUP_ICON.get(r.setup, '')}{r.setup}" if r.setup else ""
        rsi = "-" if r.rsi_1h != r.rsi_1h else f"{r.rsi_1h:.0f}"
        vol = "-" if r.vol_ratio != r.vol_ratio else f"{r.vol_ratio:.1f}배"
        flow = f" {r.flow.replace(' ', '')}" if r.flow else ""
        fund = fmt_pct(r.funding, 3)
        if r.funding == r.funding and r.funding >= funding_hot:
            fund += "🔥"
        tgt = f"{r.tgt_line} {fmt_dist(r.tgt_dist)}" if r.tgt_line else "-"
        chart_src = "BINANCE" if (link_target == "binance" and not tag) else res["exchange"].upper()
        src_mark = {"BINANCE_SPOT": "(B현물)", "OKX": "(OKX)", "BYBIT": "(BYBIT)", "BINANCE": "(B)"}
        src = getattr(r, "tgt_src", "") or ""
        show_src = LINE_SOURCE == "binance" and src and src != chart_src
        tgt_label = "타점" + (src_mark.get(src, "") if show_src else "")

        blocks.append("\n".join([x for x in [
            f"<b>{i}. {name}</b>  {r.score:.0f}점{move}{cont}",
            f"<b>{setup}</b>" if setup else "",
            f"{TREND_ICON.get(r.trend, '')}{r.trend} {r.align_up}/3 · RSI {rsi}",
            f"BTC대비 {fmt_pct(r.rs_24h)} · 거래량 {vol}",
            f"OI {fmt_pct(r.oi_24h, 0)}{flow} · 펀딩 {fund}",
            f"{tgt_label} {tgt} · 손절 {fmt_pct(r.stop_pct, 1, sign=False)}",
        ] if x]))
    foot = ("\n\n<i>🎯타점근접 ⏳눌림대기 ⚠️과열 📉선아래\n"
            "타점: 15m EMA200·EMA50·HMA233\n"
            "손절: 12h 저점 · n/3: 상승 기울기\n"
            "Nh째: 연속 상위 · ▲▼: 1시간 전 대비</i>")
    return head + "\n\n" + "\n\n".join(blocks) + foot


TG_HINTS = {
    "chat not found": "채팅 ID가 틀렸거나 봇이 그 채널/그룹에 없음 (비공개 채널은 -100으로 시작하는 숫자)",
    "not a member": "봇이 채널에 추가되지 않음 → 채널 관리자로 봇 추가",
    "not enough rights": "봇에 메시지 게시 권한이 없음 → 채널 관리자 권한에서 '메시지 게시' 켜기",
    "unauthorized": "봇 토큰이 틀림 → TELEGRAM_BOT_TOKEN 시크릿 확인",
    "can't parse entities": "메시지 형식 오류 (스캐너 버그) → 로그를 Claude에게 전달",
}
LAST_TG_ERROR = ""


def send_telegram(cfg, text, chat_id=None):
    global LAST_TG_ERROR
    tg = cfg["telegram"]
    chat = chat_id or tg.get("chat_id")
    if not tg.get("bot_token") or not chat:
        LAST_TG_ERROR = ("봇 토큰 또는 채팅 ID가 비어 있음 → GitHub Secrets의 "
                         "TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID 이름과 값 확인")
        log("텔레그램 전송 안 함: " + LAST_TG_ERROR)
        return False
    payload = {"chat_id": chat, "text": text, "parse_mode": "HTML",
               "disable_web_page_preview": True}
    if tg.get("thread_id") and not chat_id:
        payload["message_thread_id"] = int(tg["thread_id"])
    try:
        r = requests.post(f"https://api.telegram.org/bot{tg['bot_token']}/sendMessage",
                          json=payload, timeout=10)
        if r.ok:
            return True
        try:
            desc = r.json().get("description", r.text[:200])
        except ValueError:
            desc = r.text[:200]
        hint = next((h for k, h in TG_HINTS.items() if k in desc.lower()), "")
        LAST_TG_ERROR = f"{r.status_code} {desc}" + (f" | 원인: {hint}" if hint else "")
    except requests.RequestException as e:
        LAST_TG_ERROR = f"네트워크 오류: {e}"
    log("텔레그램 전송 실패: " + LAST_TG_ERROR)
    return False


def notify_error(cfg, err):
    """오류는 채널이 아니라 개인 채팅(error_chat_id)으로만 보냄"""
    tg = cfg["telegram"]
    if tg.get("error_chat_id"):
        msg = (f"<b>알트 스캐너 오류</b>\n{datetime.now(KST):%m/%d %H:%M}\n"
               f"{html.escape(str(err)[:500])}")
        send_telegram(cfg, msg, chat_id=tg["error_chat_id"])


def append_csv(path_tpl, res):
    """path_tpl에 %Y-%m-%d 같은 날짜 형식을 쓰면 날짜별로 파일이 나뉨"""
    if not path_tpl:
        return
    path = res["time"].strftime(path_tpl)
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    df = res["df"]
    cols = ["base", "symbol", "score", "passed", "price", "rs_4h", "rs_24h", "oi_4h", "oi_24h",
            "funding", "vol_ratio", "near_high", "trend", "align_up", "align_down", "turnover24h",
            "setup", "flow", "tgt_line", "tgt_dist", "tgt_src", "rsi_1h", "ext_atr", "atr_pct", "stop_pct"]
    out = df[cols].copy()
    out.insert(0, "rank", range(1, len(out) + 1))
    out.insert(0, "exchange", res["exchange"])
    out.insert(0, "scan_time", res["time"].strftime("%Y-%m-%d %H:%M"))
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig") as f:
            old_cols = f.readline().strip().split(",")
        if old_cols != list(out.columns):  # 열이 추가된 경우 기존 파일과 합쳐서 다시 씀
            merged = pd.concat([pd.read_csv(path), out], ignore_index=True)
            merged.to_csv(path, index=False, encoding="utf-8-sig", quoting=csv.QUOTE_MINIMAL)
            return
        out.to_csv(path, mode="a", header=False, index=False, encoding="utf-8-sig",
                   quoting=csv.QUOTE_MINIMAL)
    else:
        out.to_csv(path, index=False, encoding="utf-8-sig", quoting=csv.QUOTE_MINIMAL)


# ------------------------------------------------------------------ 실행
def seconds_until_next(interval_min, delay_s):
    now = time.time()
    step = interval_min * 60
    nxt = (now // step + 1) * step + delay_s
    return max(1, nxt - now)


def hourly_tops(path_tpl, now, top_k, days=2):
    """스캔 기록에서 시간대별(정시 단위) 상위 목록. {"YYYY-MM-DD HH": set(...)}"""
    out = {}
    if not path_tpl:
        return out
    for i in range(days):
        path = (now - timedelta(days=i)).strftime(path_tpl)
        if not os.path.exists(path):
            continue
        try:
            df = pd.read_csv(path)
        except Exception as e:
            log(f"스캔 기록을 읽지 못함 ({path}): {e}")
            continue
        if "passed" in df:
            df = df[df["passed"].astype(str).str.lower() == "true"]
        for t, g in df.groupby("scan_time"):
            hour = str(t)[:13]
            top = set(g.sort_values("rank")["base"].head(top_k))
            if hour not in out or str(t) > out[hour][0]:
                out[hour] = (str(t), top)
    return {h: v[1] for h, v in out.items()}


def streak_hours(hist, now, coins):
    """이번 포함, 정시마다 연속으로 상위권에 있었던 시간 수"""
    res = {}
    base = now.replace(minute=0, second=0, microsecond=0)
    for c in coins:
        n, h = 1, base - timedelta(hours=1)
        while hist.get(h.strftime("%Y-%m-%d %H"), set()) and c in hist[h.strftime("%Y-%m-%d %H")]:
            n += 1
            h -= timedelta(hours=1)
        res[c] = n
    return res


def prev_from_log(path_tpl, now, top_k):
    """직전 기록(state)이 없을 때 스캔 기록 CSV에서 마지막 스캔의 상위 순위를 복원"""
    if not path_tpl:
        return None
    for d in (now, now - timedelta(days=1)):
        path = d.strftime(path_tpl)
        if not os.path.exists(path):
            continue
        try:
            df = pd.read_csv(path)
            last = df[df["scan_time"] == df["scan_time"].max()]
            if "passed" in last:
                last = last[last["passed"].astype(str).str.lower() == "true"]
            top = list(last.sort_values("rank")["base"].head(top_k))
            if top:
                log(f"직전 기록 없음 → 스캔 기록({df['scan_time'].max()})의 순위로 비교")
                return top
        except Exception as e:
            log(f"스캔 기록에서 직전 순위를 읽지 못함: {e}")
    return None


def scan_and_notify(ex, cfg, prev_list):
    """스캔 1회 + 기록 + 알림. 이번 상위 목록(순위 순서 리스트)을 돌려줌"""
    sc, tg = cfg["scan"], cfg["telegram"]
    top_k = sc["top_k"]
    log(f"{ex.name.upper()} 스캔 시작...")
    res = run_scan(ex, cfg)
    console_report(res, top_k)
    if prev_list is None:  # 기록이 지워졌어도 직전 스캔과 비교할 수 있게
        prev_list = prev_from_log(cfg.get("log_csv"), res["time"], top_k)
    top_now = list(res["df"][res["df"]["passed"]].head(top_k)["base"])
    streak = streak_hours(hourly_tops(cfg.get("log_csv"), res["time"], top_k), res["time"], top_now)
    append_csv(cfg.get("log_csv"), res)

    cur_list = list(res["df"][res["df"]["passed"]].head(top_k)["base"])
    cur_set = set(cur_list)
    first = prev_list is None
    prev_rank = {} if first else {b: i for i, b in enumerate(prev_list, 1)}
    new_set = set() if first else cur_set - set(prev_list)
    if first:
        log(f"직전 기록 없음 → 현재 목록을 기준으로 저장 ({len(cur_set)}개)")
    else:
        log(f"신규 진입: {', '.join(sorted(new_set)) or '없음'}")

    if tg.get("enabled"):
        mode = tg.get("mode", "changes")
        if mode == "always" or first or new_set:
            if not send_telegram(cfg, telegram_text(res, top_k, new_set, sc.get("funding_hot", 0.0005),
                                               tg.get("link", "binance"), prev_rank, streak)):
                # 실패를 숨기지 않고 실행 자체를 실패로 표시 (상태도 저장 안 해서 다음 실행에 재전송)
                raise RuntimeError("텔레그램 전송 실패: " + LAST_TG_ERROR)
            log("텔레그램 전송 완료")
        else:
            log("상위 목록 변동 없음 → 알림 생략 (mode: changes)")
    return cur_list, res["exchange"]


def main():
    ap = argparse.ArgumentParser(description="알트코인 상승 후보 스캐너")
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--once", action="store_true", help="한 번 스캔하고 종료")
    ap.add_argument("--state", default=None, help="직전 상위 목록 저장 파일 (기본: 설정의 state_file)")
    ap.add_argument("--test-telegram", action="store_true", help="텔레그램 테스트 메시지 전송")
    args = ap.parse_args()

    cfg = load_config(args.config)
    if args.test_telegram:
        ok = send_telegram(cfg, "알트 스캐너 연결 테스트입니다.")
        log("텔레그램 테스트 " + ("성공" if ok else "실패"))
        sys.exit(0 if ok else 1)

    global CHART_INTERVAL
    CHART_INTERVAL = cfg["telegram"].get("chart_interval") or CHART_INTERVAL
    global LINE_SOURCE
    LINE_SOURCE = (cfg["scan"].get("line_source") or LINE_SOURCE).lower()
    ex = make_exchange(cfg["exchange"])
    state_path = args.state or cfg.get("state_file")
    state = load_state(state_path)
    prev_list = None
    if state and state.get("exchange", "").lower() == ex.name:  # 거래소를 바꾸면 기준 초기화
        prev_list = list(state.get("top", []))

    while True:
        try:
            cur_list, exch = scan_and_notify(ex, cfg, prev_list)
            save_state(state_path, exch, cur_list)
            prev_list = cur_list
        except KeyboardInterrupt:
            raise
        except Exception as e:
            log(f"스캔 실패: {e}")
            if os.environ.get("SCANNER_DEBUG"):
                traceback.print_exc()
            notify_error(cfg, e)
            if args.once:
                sys.exit(1)  # GitHub Actions에서 실패로 표시

        if args.once:
            break
        sc = cfg["scan"]
        wait = seconds_until_next(sc["interval_minutes"], sc["delay_seconds"])
        nxt = datetime.now(KST) + timedelta(seconds=wait)
        log(f"다음 스캔 {nxt:%H:%M:%S} (Ctrl+C로 종료)")
        try:
            time.sleep(wait)
        except KeyboardInterrupt:
            break


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("종료합니다.")

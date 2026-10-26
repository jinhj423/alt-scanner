"""
바이낸스 USDT 무기한 선물 상장 목록 (차트 링크용)

OKX 코인을 바이낸스 차트로 연결할 때
  1) 바이낸스에 상장돼 있는지
  2) 바이낸스 심볼 이름이 다른지 (OKX PEPE → 바이낸스 1000PEPE)
를 확인하기 위해 사용합니다. 계산에는 쓰지 않습니다.

목록 가져오는 순서
  1) 바이낸스 선물 API (한국 등에서 실행할 때)
  2) 바이낸스 공개 데이터 저장소 목록 (미국 서버 = GitHub Actions에서도 접근 가능)
  3) 둘 다 실패하면 이름 규칙으로 추정
"""
import xml.etree.ElementTree as ET

import requests

UA = {"User-Agent": "alt-scanner/1.0"}
FAPI = "https://fapi.binance.com/fapi/v1/exchangeInfo"
S3 = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
S3_PREFIX = "data/futures/um/daily/klines/"

# 목록을 못 가져왔을 때 쓰는 추정 규칙 (바이낸스에서 단위가 다른 대표 코인)
KNOWN_MULT = {
    "PEPE": "1000PEPE", "SHIB": "1000SHIB", "BONK": "1000BONK", "FLOKI": "1000FLOKI",
    "LUNC": "1000LUNC", "XEC": "1000XEC", "SATS": "1000SATS", "RATS": "1000RATS",
    "CAT": "1000CAT", "CHEEMS": "1000CHEEMS", "WHY": "1000WHY", "X": "1000X",
    "MOG": "1000000MOG", "BABYDOGE": "1MBABYDOGE",
}
PREFIXES = ("", "1000", "1000000", "1M")


class BinanceSymbols:
    def __init__(self, timeout=10):
        self.timeout = timeout
        self.symbols = None   # 상장 심볼 집합 (None = 목록 없음)
        self.source = "none"
        self._loaded = False

    def _from_fapi(self):
        r = requests.get(FAPI, headers=UA, timeout=self.timeout)
        r.raise_for_status()
        return {s["symbol"] for s in r.json()["symbols"]
                if s.get("contractType") == "PERPETUAL" and s.get("quoteAsset") == "USDT"
                and s.get("status") == "TRADING"}

    def _from_s3(self):
        out, marker = set(), ""
        ns = "{http://s3.amazonaws.com/doc/2006-03-01/}"
        for _ in range(10):  # 페이지당 최대 1000개
            params = {"delimiter": "/", "prefix": S3_PREFIX}
            if marker:
                params["marker"] = marker
            r = requests.get(S3, params=params, headers=UA, timeout=self.timeout)
            r.raise_for_status()
            root = ET.fromstring(r.content)
            prefixes = [p.text for p in root.iter(f"{ns}Prefix") if p.text and p.text != S3_PREFIX]
            for p in prefixes:
                sym = p[len(S3_PREFIX):].strip("/")
                if sym.endswith("USDT"):
                    out.add(sym)
            truncated = (root.findtext(f"{ns}IsTruncated") or "").lower() == "true"
            if not truncated or not prefixes:
                break
            marker = root.findtext(f"{ns}NextMarker") or prefixes[-1]
        if len(out) < 100:  # 비정상 응답 방지
            raise ValueError(f"목록이 너무 적음 ({len(out)}개)")
        return out

    def load(self):
        if self._loaded:
            return
        self._loaded = True
        for name, fn in (("binance-api", self._from_fapi), ("binance-data", self._from_s3)):
            try:
                self.symbols = fn()
                self.source = name
                print(f"[정보] 바이낸스 선물 목록 {len(self.symbols)}개 ({name})")
                return
            except Exception as e:
                print(f"[정보] 바이낸스 목록 조회 실패 ({name}): {str(e)[:120]}")
        print("[경고] 바이낸스 목록을 못 가져와 이름 규칙으로 추정합니다")

    def resolve(self, base):
        """OKX 코인 이름 → 바이낸스 심볼 (예: PEPE → 1000PEPEUSDT). 없으면 None"""
        self.load()
        base = base.upper()
        if self.symbols is None:
            return f"{KNOWN_MULT.get(base, base)}USDT"
        for p in PREFIXES:
            cand = f"{p}{base}USDT"
            if cand in self.symbols:
                return cand
        return None


BINANCE = BinanceSymbols()

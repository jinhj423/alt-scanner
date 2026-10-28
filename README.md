# 알트코인 상승 후보 스캐너 (GitHub Actions + cron-job.org)

OKX USDT 무기한 선물에서 **BTC보다 강하고 돈이 들어오는 알트**를 매시간 골라 텔레그램 채널로 보내는 스캐너입니다.
공개 시세 데이터만 쓰므로 **거래소 API 키가 필요 없고 주문 기능도 없습니다.**

```
cron-job.org (매시 01분)
   └─▶ GitHub API 호출 (workflow_dispatch)
          └─▶ GitHub Actions: 스캔 → 텔레그램 채널 전송 → data/ 커밋
```

---

## 1. GitHub 저장소 만들기

1. GitHub에서 새 저장소 생성 (비공개 추천. 1시간 주기면 무료 한도 월 2,000분 안에 들어갑니다)
2. 이 폴더의 파일을 전부 올립니다. `.github` 폴더(숨김 폴더)도 반드시 포함해야 합니다.
   - 웹에서 올릴 때: 저장소 → **Add file → Upload files** → 폴더 내용 전체를 드래그
   - 업로드 후 `.github/workflows/scan.yml` 이 보이는지 확인
3. **Settings → Actions → General → Workflow permissions** 에서
   **Read and write permissions** 선택 후 저장 (스캔 기록 커밋에 필요)

## 2. 텔레그램 채널 준비

1. 텔레그램 **@BotFather** → `/newbot` → 봇 토큰 받기
2. 알림 받을 **채널을 만들고, 봇을 채널 관리자로 추가** (메시지 게시 권한)
3. 채널 ID 확인
   - 공개 채널: `@채널주소` 그대로 사용 가능
   - 비공개 채널: 채널에 아무 글이나 올린 뒤 브라우저에서
     `https://api.telegram.org/bot<봇토큰>/getUpdates` 열기 →
     `"channel_post":{"chat":{"id":-100...` 의 숫자가 채널 ID
4. (선택) 오류 알림용 개인 채팅 ID
   봇에게 개인 메시지로 `/start` 를 보낸 뒤 같은 getUpdates 주소에서 `"message":{"chat":{"id":...` 숫자.
   스캔이 실패하면 채널이 아니라 여기로만 오류가 옵니다.

## 3. GitHub Secrets 등록

저장소 → **Settings → Secrets and variables → Actions → New repository secret**

| 이름 | 값 |
|---|---|
| `TELEGRAM_BOT_TOKEN` | 봇 토큰 |
| `TELEGRAM_CHAT_ID` | 채널 ID (`@채널주소` 또는 `-100...`) |
| `TELEGRAM_ERROR_CHAT_ID` | (선택) 개인 채팅 ID |

> 토큰은 config.yaml에 적지 마세요. Secrets에 넣으면 저장소가 공개여도 노출되지 않습니다.

## 4. 수동으로 첫 실행 테스트 (중요)

저장소 → **Actions** 탭 → 왼쪽 **alt-scan** → **Run workflow**

1~2분 뒤 초록 체크가 뜨고 채널에 첫 메시지가 오면 성공입니다.
첫 실행은 비교할 직전 목록이 없어서 현재 상위 목록을 그대로 보냅니다.

빨간 X가 뜨면 실행 기록 → **Scan** 단계 로그를 확인하세요.
특히 `403`, `Access denied`, `PUBLIC_ENDPOINT_BLOCKED` 같은 메시지는 거래소가 GitHub 서버 IP를 막은 경우입니다. 로그를 그대로 가져오면 대응 방법을 찾을 수 있습니다.

## 5. GitHub 토큰 만들기 (cron-job.org용)

GitHub 프로필 → **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**

- **Repository access**: Only select repositories → 이 저장소만
- **Permissions → Repository permissions → Actions**: **Read and write**
- 나머지 권한은 건드리지 않기
- 만료일을 정하고, 만료 전에 새 토큰으로 교체 (달력에 적어두세요)

> 이 토큰은 "이 저장소의 workflow 실행" 외에는 아무것도 못 하도록 최소 권한으로 만듭니다.

## 6. cron-job.org 설정

cron-job.org 가입 → **Create cronjob**

**Common 탭**
- Title: `alt-scan`
- URL:
  ```
  https://api.github.com/repos/<깃허브아이디>/<저장소이름>/actions/workflows/scan.yml/dispatches
  ```
- Schedule: **Every hour**, 분(minute)은 **1** (매시 01분 → 1시간봉 마감 직후)

**Advanced 탭**
- Request method: **POST**
- Headers (4개 추가):

  | Key | Value |
  |---|---|
  | `Accept` | `application/vnd.github+json` |
  | `Authorization` | `Bearer <5번에서 만든 토큰>` |
  | `X-GitHub-Api-Version` | `2022-11-28` |
  | `Content-Type` | `application/json` |

- Request body:
  ```json
  {"ref":"main"}
  ```
  (기본 브랜치 이름이 master면 `"master"`)

저장 후 **Test run** → 응답이 **204** 면 성공입니다. GitHub Actions 탭에 새 실행이 생겼는지 확인하세요.
- 401: 토큰이 틀렸거나 만료됨
- 403: 토큰에 Actions 쓰기 권한이 없음
- 404: URL의 아이디/저장소/파일 이름이 틀렸거나, 토큰이 이 저장소에 접근 못 함
- 422: body의 브랜치 이름이 틀림

cron-job.org의 **Notifications** 에서 실행 실패 시 이메일 알림을 켜두면 토큰 만료도 바로 알 수 있습니다.

---

## 알림 메시지 읽는 법

```
📡 OKX · 10/27 22:01
BTC 24h -0.8% · 4h +0.2% · 🟡혼조
시장 45종목 🟢6 🟡30 🔴9
셋업 🎯2  ⏳3  ⚠️2

1. SOL  82점 ▲2 · 6h째
🎯타점 근접 · 🟢정배열 3/3 · RSI 61
BTC대비 +7.3% · 거래량 2.1배
OI +16% 신규롱 · 펀딩 -0.010%
타점 EMA50 -0.31% · 손절 2.1%
```

**1~2줄 — 지금 볼 만한가**
- **셋업 태그** (점수와 별개, 차트를 열지 판단하는 용도)
  - 🎯 **타점 근접**: 가장 가까운 타점선까지 0.5% 이내 → 차트 확인 1순위
  - ⏳ **눌림 대기**: 타점선 위로 떠 있음 → 알림 걸어두고 대기
  - ⚠️ **과열**: 1시간 RSI 75 이상 또는 1h EMA20에서 ATR 3배 이상 이격 → 추격 금지
  - 📉 **추세선 아래**: 현재가가 세 타점선 모두 아래 → 롱 셋업 아님
- 🆕 새로 진입 / ▲▼ 1시간 전 대비 순위 변동

**2~4줄 — 강세의 질**
- 🟢정배열 / 🟡혼조 / 🔴역배열 = 15m·1h·4h EMA200 배열, **n/3** = HMA233·VWMA100·ZLSMA89 상승 기울기 개수
- **BTC대비**: 24시간 수익률 − BTC 24시간 수익률
- **OI + 성격** (24시간 가격·OI 변화 기준, OI ±2% 이상일 때만 표시)
  - 신규 롱 = 가격↑ OI↑ (돈이 새로 들어오는 상승, 지속력 ↑)
  - 숏 청산 = 가격↑ OI↓ (숏이 털리며 오른 상승, 금방 식기 쉬움)
  - 신규 숏 / 롱 청산 = 하락 쪽
- **펀딩**: 🔥 = 0.05% 이상(롱 과밀)

**5줄 — 진입 판단**
- **타점**: 가장 가까운 15m EMA200·EMA50·HMA233까지 거리. `-0.31%` = 0.31% 내려오면 터치. `+`면 현재가가 그 선 아래
  - **바이낸스 15분봉 기준**으로 계산합니다 (링크로 여는 바이낸스 차트와 같은 선).
  - GitHub 서버(미국)에서 바이낸스 선물 접속이 막히면 바이낸스 현물 → OKX 순으로 대신 계산하고, 그때는 `타점(B현물)`·`타점(OKX)`처럼 표시합니다.
  - OKX 기준으로 바꾸려면 config.yaml `scan.line_source: okx`
- **RSI**: 1시간 RSI(14)
- **손절**: 최근 12시간(1h봉) 최저가까지 거리. 레버리지·포지션 크기 정할 때 참고
- **거래량**: 최근 4시간 거래대금이 평소의 몇 배인지
- **Nh째**: 몇 시간 연속으로 상위권에 있었는지 (1시간째는 표시 안 함)

**링크**: 코인 이름을 누르면 **TradingView 바이낸스 무기한 선물 차트**(예: `BINANCE:SOLUSDT.P`)가 열립니다. 바이낸스에서 단위가 다른 코인은 자동 변환(OKX `PEPE` → 바이낸스 `1000PEPE`)하고, 바이낸스에 없는 코인은 이름 옆에 `(OKX)`가 붙고 OKX 차트로 열립니다. 계산은 모두 OKX 데이터입니다. 링크 대상 변경: config.yaml `link:` → `tradingview`(OKX 차트) / `exchange`(OKX 거래 화면)

셋업 기준값(0.5%, RSI 75, ATR 3배, OI 2%)은 config.yaml의 `scan.setup`에서 바꿀 수 있습니다.

`mode: always`(기본)는 매 실행(매시간)마다 보내고, 종목 옆에 1시간 전 대비 순위 변동(▲▼)을 표시합니다. 새 종목이 들어올 때만 받고 싶으면 config.yaml에서 `mode: changes`.

## 스캔 로직

**대상**: 24h 거래대금 상위 50개 (2천만 USDT 이상), 스테이블·금 토큰과 주식 등 코인 외 상품 제외, BTC는 기준으로만 사용

**기본 점수 (종목 간 상대 순위)**

| 항목 | 가중치 | 계산 |
|---|---|---|
| RS 24h | 30 | 24시간 수익률 − BTC 24시간 수익률 |
| RS 4h | 20 | 4시간 수익률 − BTC 4시간 수익률 |
| OI 24h | 20 | 미결제약정(코인 수량) 24시간 증가율 |
| 거래량 | 20 | 최근 4시간 거래대금 ÷ 직전 5일 평균 4시간 거래대금 |
| 7일 고점 근접 | 10 | 현재가 ÷ 7일 최고가 − 1 |

**가감점** (추세 조건은 종목을 걸러내지 않고 점수에만 반영)
- EMA200 배열: 정배열 +10 · 혼조 0 · 역배열 −10
- 상승 기울기 1개당 +3 (최대 +9)
- 펀딩비 0.05% 이상 −15 (롱 과밀) / 펀딩 0 이하인데 24h 상승 중 +5 (숏스퀴즈 연료)

가점을 모두 받았을 때가 100점이 되도록 환산합니다. 모든 계산은 **마감된 봉만** 사용합니다 (재도색 없음).

**엄격 모드**: config.yaml에서 `require_trend: true`, `min_alignment: 2` 로 바꾸면 정배열 + 기울기 2개 이상인 종목만 후보로 남습니다.

## 데이터 기록

- `data/state.json`: 직전 상위 목록 (신규 진입 비교용)
- `data/scans/날짜.csv`: 매 스캔의 전 종목 점수·지표·셋업 태그 (연속 상위권 계산에도 사용)

- `data/ledger/날짜.csv`: 위 스캔 기록의 모든 신호에 대한 **사후 성과** (아래 성적표 참고)
- `data/ledger/REPORT.md`: 성적표 상세 표 (GitHub에서 바로 열람)

## 신호 성과 원장 · 성적표

스캐너가 정말 돈 되는 종목을 고르는지, 어떤 조건에서 잘 맞는지를 **숫자로** 확인하는 기능입니다.
스캔 기록의 모든 시점·모든 종목(상위권이 아닌 종목 포함)에 대해 OKX 15분봉으로 이후 움직임을 채워 넣습니다.

**기록하는 것** (신호 = 스캔 시점 가격 기준)
- 1·4·24·72시간 뒤 수익률, 그리고 같은 구간 **BTC 대비 초과수익**
- 24시간 안 최대 유리폭 / 최대 불리폭
- 알림에 나온 **손절(12h 저점)에 닿았는지**, 몇 시간 만에
- 아래 **타점선까지 눌림이 왔는지**, 왔다면 그 가격에 샀을 때 24h 뒤 수익
- **2R 시뮬**: 스캔 가격 진입 · 12h 저점 손절 · 손절폭 2배 익절로 매매했다면 몇 R이었나 (같은 봉에서 둘 다 닿으면 손절 처리, 수수료 0.1% 차감)

**성적표** (매일 09시 텔레그램, `config.yaml`의 `ledger.report_hour`)
```
📒 스캐너 성적표 · 10/30 09:01
최근 7일 · 신호 24h 뒤 기준
상위 7  280건
 평균 +1.2% · BTC대비 +0.8%
 상승 56% · 2R시뮬 +0.15R
나머지  1055건 ...
점수 예측력 IC +0.041
셋업별 / 배열별 / 🆕신규 vs 연속 / 요소별 예측력
```
- **상위 vs 나머지**: 상위 7이 나머지보다 꾸준히 좋아야 스캐너에 우위가 있는 것
- **점수 예측력 IC**: 스캔마다 '점수 순위'와 '이후 수익 순위'의 상관 평균. 0보다 크면 점수가 맞고 있다는 뜻 (±0.03 이상이면 눈여겨볼 만함)
- **셋업별**: 🎯타점 근접 / ⏳눌림 대기 / ⚠️과열 중 실제로 어느 쪽이 좋았는지 → 진입 규칙에 반영
- **요소별 예측력**: RS·OI·거래량·고점 근접·펀딩 등 각각의 IC → **가중치(`weights`)를 올리거나 내릴 근거**
- ⚠️ 표시는 30건 미만이라 아직 믿기 이른 숫자입니다. 최소 2~4주는 쌓인 뒤에 판단하세요.

**운영 방식**: 별도 설정 없이 기존 매시간 실행에 붙어 돌아갑니다. Actions 무료 시간을 아끼려고 원장 갱신은 3·9·15·21시 스캔 때만 하고, 나머지 시간은 바로 건너뜁니다. 원장이 실패해도 스캔 알림에는 영향이 없고, 오류는 개인 채팅(`TELEGRAM_ERROR_CHAT_ID`)으로 옵니다.

**지금 바로 성적표 보기**: Actions → alt-scan → Run workflow → task에서
- `ledger`: 지금 갱신하고 텔레그램으로 전송
- `ledger-dry`: 갱신하고 `REPORT.md`만 업데이트 (전송 안 함)

## 설정 바꾸기

`config.yaml` 을 GitHub 웹에서 직접 수정(연필 아이콘)하면 다음 실행부터 반영됩니다.
가중치, 필터 조건, 상위 몇 개를 보낼지(`top_k`), 알림 방식(`mode`) 등을 바꿀 수 있습니다.

## PC에서 테스트하고 싶을 때

```
pip install -r requirements.txt
python scanner.py --once          # 1회 실행 (텔레그램은 환경변수 설정 시에만 전송)
python scanner.py --test-telegram # 텔레그램 연결만 확인
python ledger.py --force --no-send # 성적표 갱신 (REPORT.md만, 전송 안 함)
```

## 알아둘 점

- 스캐너는 **어디를 볼지** 좁혀주는 도구입니다. 진입 타점과 손절은 차트에서 직접 확인하세요.
- 알트는 BTC보다 변동성이 2~3배라 같은 레버리지면 청산가가 훨씬 가깝습니다.
- OKX OI 히스토리 조회가 실패하면 경고만 남기고 OI 점수를 뺀 채 계속 동작합니다.
- 투자 판단과 책임은 본인에게 있습니다.

## 파일 구성

```
.github/workflows/scan.yml  GitHub Actions 실행 설정
scanner.py                  실행 파일 (스캔·점수·알림·기록)
ledger.py                   신호 성과 원장·성적표
exchanges.py                거래소 어댑터 (OKX, Bybit)
binance_symbols.py          바이낸스 상장 목록 (차트 링크 변환용)
binance_lines.py            바이낸스 15분봉 수집 (타점선 계산용)
indicators.py               지표 (EMA, HMA, VWMA, ZLSMA 등)
config.yaml                 설정
data/                       실행 결과 (Actions가 자동 커밋)
```

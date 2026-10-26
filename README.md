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
📡 알트 스캐너 · OKX · 10/26 23:01
BTC 24h +1.2% · 4h -0.3% · 🟡혼조
시장 45종목: 🟢정배열 6 · 🟡혼조 30 · 🔴역배열 9

1. SOL  82점 · 🟢정배열 · 기울기 3/3 🆕
    BTC대비 +7.3% · OI +16% · 거래량 2.1배 · 펀딩 -0.010%

2. ARB  77점 · 🟡혼조 · 기울기 2/3
    BTC대비 +4.4% · OI +11% · 거래량 1.4배 · 펀딩 +0.061%🔥
```

- 코인 이름을 누르면 **TradingView 바이낸스 무기한 선물 차트**(예: `BINANCE:SOLUSDT.P`)가 열립니다. 바이낸스에서 단위가 다른 코인은 자동 변환(OKX `PEPE` → 바이낸스 `1000PEPE`)하고, 바이낸스에 없는 코인은 이름 옆에 `(OKX)`가 붙고 OKX 차트로 열립니다.
  - 계산(점수·OI·펀딩)은 모두 OKX 데이터이고, 바이낸스는 차트 링크에만 씁니다.
  - 링크 대상 변경: config.yaml의 `link:` → `tradingview`(OKX 차트) / `exchange`(OKX 거래 화면)
- **시장 줄**: 스캔한 전체 종목의 EMA200 배열 분포. 정배열이 적으면 알트 전반이 약한 장입니다.
- **🟢정배열 / 🟡혼조 / 🔴역배열**: 15m·1h·4h EMA200 배열 상태
- **기울기 n/3**: HMA233·VWMA100·ZLSMA89 중 상승 중인 개수
- **BTC대비**: 24시간 수익률 − BTC 24시간 수익률
- **OI**: 미결제약정 24시간 변화
- **거래량**: 최근 4시간 거래대금이 평소의 몇 배인지
- **🆕**: 새로 상위권 진입 / **▲▼**: 1시간 전 대비 순위 변동 / **🔥**: 펀딩비 0.05% 이상(롱 과밀)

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
- `data/scans/날짜.csv`: 매 스캔의 전 종목 점수·지표

며칠 쌓인 뒤 "상위 10위 종목의 이후 수익률이 나머지보다 좋았나?"를 확인하면 가중치를 근거 있게 조정할 수 있습니다.

## 설정 바꾸기

`config.yaml` 을 GitHub 웹에서 직접 수정(연필 아이콘)하면 다음 실행부터 반영됩니다.
가중치, 필터 조건, 상위 몇 개를 보낼지(`top_k`), 알림 방식(`mode`) 등을 바꿀 수 있습니다.

## PC에서 테스트하고 싶을 때

```
pip install -r requirements.txt
python scanner.py --once          # 1회 실행 (텔레그램은 환경변수 설정 시에만 전송)
python scanner.py --test-telegram # 텔레그램 연결만 확인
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
exchanges.py                거래소 어댑터 (OKX, Bybit)
binance_symbols.py          바이낸스 상장 목록 (차트 링크 변환용)
indicators.py               지표 (EMA, HMA, VWMA, ZLSMA 등)
config.yaml                 설정
data/                       실행 결과 (Actions가 자동 커밋)
```

# TQQQ Value Averaging AutoTrader

**Python · Toss Securities Open API · Docker · Raspberry Pi**

Value Averaging 규칙을 바탕으로 TQQQ/SGOV의 리밸런싱을 계산하고, 주문 실행 전후의 상태를 관리하는 개인 자동화 프로젝트입니다. 목표는 수익률을 홍보하는 것이 아니라 **외부 API의 불확실한 응답과 중복 실행 가능성을 고려한 안전한 주문 처리 흐름**을 구현하는 것입니다.

## 프로젝트 핵심 요약

| 문제 | 구현한 대응 |
| --- | --- |
| 주문이 접수됐지만 응답이 유실될 수 있음 | 주문 전 `SUBMITTING` 상태를 먼저 저장, 결과 불명 시 `UNRESOLVED`로 표시하고 신규 주문 차단 |
| 여러 프로세스가 동시에 주문할 수 있음 | 배타적 잠금 파일로 실행 중복 차단 |
| 상태 저장 중 종료될 수 있음 | 임시 JSON 파일 작성 후 `os.replace()`로 원자적 교체 |
| 첫 번째 주문의 체결 수량·금액이 예상과 다를 수 있음 | 주문 종료 상태 확인 후 잔고·시세·매수 가능 금액을 다시 반영해 다음 주문 계산 |
| API 연결 없이 동작 검증 필요 | `status`, `dry-run`, Mock 기반 테스트를 분리 |
| 상시 가동이 부담스러움 | Raspberry Pi, Docker, systemd timer로 정해진 시각에 실행하도록 구성 |

**기술 스택:** Python, HTTP API, JSON, pytest, Docker Compose, Raspberry Pi OS, systemd

### 주문 처리 흐름

```text
주문 가능 여부 확인
  → 실행 잠금 획득
  → 기존 미해결 실행 확인
  → 주문 제출 전 상태 저장(SUBMITTING)
  → 주문 API 요청
  → 주문 조회·체결 또는 취소 결과 확인
  → 필요한 경우 다음 주문 재계산
  → 완료 상태 저장 및 잠금 해제
```

타임아웃 후 취소 요청을 보냈더라도 실제 주문 결과를 확인하지 못하면 신규 주문을 차단합니다. 이는 외부 증권사 API 전체에 걸쳐 정확히 한 번 실행을 보장하는 방식이 아니라, **불확실한 상태에서 재주문하지 않도록 하는 fail-closed 설계**입니다.

### 주요 코드

- [`execution/engine.py`](execution/engine.py): 주문 처리, 종료 상태 조회, 불확실한 실행 차단
- [`persistence/state.py`](persistence/state.py): 실행 상태 영속화 및 잠금 파일 관리
- [`va/calculator.py`](va/calculator.py): 리밸런싱 계산
- [`main.py`](main.py): 상태 조회·계산·주문 실행 명령

> **주의:** 실제 거래를 발생시킬 수 있는 코드입니다. `dry-run`은 주문하지 않으며, `run`은 `DRY_RUN=false`가 설정된 경우에만 실행됩니다. 본 문서는 투자 조언이나 실거래 안전성을 보증하지 않습니다.

---

## 사용 및 운영 설명

## Setup

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
Copy-Item .env.example .env
```

`.env`에 `TOSS_CLIENT_ID`, `TOSS_CLIENT_SECRET`을 입력하세요. 계좌가 여러 개라면
`TOSS_ACCOUNT_SEQ`도 지정할 수 있습니다. 호출 PC의 공인 IP는 Toss WTS의 Open API
허용 IP 목록에 등록되어 있어야 합니다.

기본 VA 경로는 `data/va_path.csv`입니다. 다른 파일을 사용하려면 `.env`의
`VA_PATH_FILE`을 변경하세요. 날짜는 한국시간 기준 `YYYY-MM-DD`, 금액은 `$`와
`₩`, 천 단위 쉼표가 없는 원화(KRW) 숫자로 입력합니다.

## VA 경로 CSV 유지보수

앞으로 정기적으로 갱신해야 하는 파일은 기본적으로 `data/va_path.csv`입니다.
현재 데이터의 마지막 날짜가 지나기 전에 다음 달 경로를 추가합니다. 자동 실행은
한국시간 화~토요일 새벽 1시입니다. 수동 실행 시에도 날짜가 비지 않도록 CSV에는
주말과 휴장일을 포함한 달력의 모든 날짜를 넣는 것을 권장합니다.

첫 줄과 열 순서는 다음 형식을 그대로 유지합니다.

```csv
date,target_value_krw,lower_band_krw,upper_band_krw
YYYY-MM-DD,목표가,밴드하단,밴드상단
```

두 번째 줄은 형식 설명용이며 실제 파일에는 엑셀에서 확인한 숫자를 입력합니다.

- `date`: 한국시간 기준 날짜, `YYYY-MM-DD`
- `target_value_krw`: 해당 날짜의 원화 목표 가치
- `lower_band_krw`: 매수 판단에 사용하는 원화 밴드 하단
- `upper_band_krw`: 매도 판단에 사용하는 원화 밴드 상단
- 각 날짜는 한 번만 입력하며 `0 < lower_band_krw < target_value_krw < upper_band_krw`를 만족해야 함

엑셀 `Sheet3`에서 복사할 때는 계산된 원화 값을 소수점 둘째 자리까지
입력합니다. 기존 마지막 행 아래에 날짜순으로 추가하고 헤더를 다시 붙이지 않습니다.
갱신 후 Windows 개발 PC에서 다음 명령으로 변경 내용과 테스트를 확인합니다.

```powershell
git diff -- data/va_path.csv
python -m pytest
```

문제가 없으면 CSV만 커밋하고 GitHub에 올립니다.

```powershell
git add data/va_path.csv
git commit -m "data: add October VA path"
git push origin main
```

실전 운용 중인 Raspberry Pi에서는 갱신 도중 한 사이클이 시작되지 않도록 타이머를
잠시 멈추고 적용합니다.

```powershell
ssh jyb@192.168.0.102
```

접속한 Raspberry Pi에서 다음 명령을 실행합니다.

```sh
sudo systemctl stop tqqq-va-autotrader.timer
cd ~/tqqq-va-autotrader
git pull
tail data/va_path.csv
sudo systemctl start tqqq-va-autotrader.timer
systemctl list-timers --no-pager tqqq-va-autotrader.timer
```

`data/` 디렉터리는 컨테이너에 bind mount되어 있으므로 CSV만 변경했을 때는 Docker
이미지를 다시 빌드하거나 systemd 서비스를 다시 설치할 필요가 없습니다. 코드나
의존성, `Dockerfile`이 변경된 경우에만 별도로 이미지를 다시 빌드합니다.

달러 경로에서 원화 경로로 처음 전환할 때는 새 코드와 CSV를 함께 받아야 합니다.
타이머를 멈춘 상태에서 `git pull`한 뒤 `docker compose build trader`로 이미지를
다시 빌드하고 타이머를 시작하세요. 사용자 지정 `VA_PATH_FILE`도 위 원화 형식을
사용해야 합니다. 기존 달러 형식의 CSV는 오류로 중단됩니다.

## Status

```powershell
python main.py status
```

OAuth 인증 후 계좌, 미국장 세션, TQQQ 현재가/호가/보유량, USD 매수가능금액,
TQQQ 미체결 주문을 조회합니다. API 오류에는 상태 코드, 오류 코드와 requestId를
표시하지만 client secret, access token, Authorization 헤더는 출력하지 않습니다.

## Dry run

```powershell
python main.py dry-run
```

토스증권의 USD/KRW 매매기준율(`midRate`, 달러당 원화)로 당일 원화 목표값과
밴드를 나눠 달러로 환산한 뒤, TQQQ의 달러 평가액과 비교합니다. `dry-run`에는
사용한 환율과 원화·달러 기준을 함께 표시합니다. 환율만 변해도 매매 판단이 달라질 수 있습니다.

오늘 TQQQ 가치가 밴드 안이면 `HOLD`입니다. 하단 밖이면 밴드에 진입할 TQQQ
수량을 올림 계산하고, USD 현금이 부족하면 필요한 SGOV 매도 수량을 먼저
계획합니다. 상단 밖이면 TQQQ 매도 수량을 올림 계산한 뒤 예상 매도대금으로
매수 가능한 정수 SGOV 수량을 보여줍니다.

두 주문이 필요한 경우 두 번째 수량은 첫 주문 체결 후 반드시 보유량,
매수가능금액 및 시세를 다시 조회하여 재계산해야 합니다. 매도가능수량이 밴드
진입에 부족하거나 TQQQ/SGOV 미체결 주문이 있으면 fail closed로 중단합니다.
`dry-run` 자체는 조회와 계산만 하며 주문 생성 API를 호출하지 않습니다.

## Live execution

라이브 주문은 먼저 `dry-run` 결과를 확인한 뒤 `.env`에서 `DRY_RUN=false`로
변경해야 합니다. 환경 스위치와 별개로 `run` 명령을 직접 실행해야 주문이 시작됩니다.

```env
DRY_RUN=false
MAX_ORDER_AMOUNT_USD=5000
ORDER_FILL_TIMEOUT_SECONDS=60
ORDER_POLL_INTERVAL_SECONDS=2
```

```powershell
python main.py run
```

엔진은 달러 가격의 정수 수량 지정가 주문을 사용합니다. 한 번에 주문 하나만 제출하고, 첫 주문이
terminal 상태가 된 뒤 계좌와 시세를 다시 조회해 두 번째 주문을 계산합니다.
타임아웃이면 주문을 취소하고 원주문 상태가 확정될 때까지 신규 주문을 차단합니다.

실행 상태는 `data/execution_state.json`에 원자적으로 저장됩니다. 동시에 실행된 다른
프로세스는 lock 파일에 의해 차단됩니다. 상태가 `UNRESOLVED`이거나 lock 파일이
비정상 종료 후 남아 있다면 Toss 주문 목록과 주문 상세를 직접 확인하기 전에는
상태 또는 lock 파일을 삭제하면 안 됩니다.

`run`은 다음 조건에서 주문하지 않습니다.

- 미국장이 닫혀 있음
- TQQQ 또는 SGOV 미체결 주문이 이미 있음
- CSV에 오늘 날짜가 없거나 밴드가 잘못됨
- 토스 USD/KRW 매매기준율을 확인할 수 없거나 환율 유효기간이 지남
- 밴드 진입에 필요한 매도가능수량이 부족함
- 개별 주문 예상금액이 `MAX_ORDER_AMOUNT_USD`를 초과함
- 이전 실행 상태가 불명확하거나 다른 실행 프로세스가 존재함

## Tests

```powershell
python -m pytest
```

테스트는 mock 응답만 사용하므로 Toss credential이나 네트워크가 필요하지 않습니다.

부팅 직후 LAN은 연결됐지만 DNS가 아직 준비되지 않은 경우를 위해 systemd 서비스는
`openapi.tossinvest.com` 이름 해석을 최대 5분간 기다린 후 컨테이너를 시작합니다.
preflight가 실패하면 애플리케이션이나 주문 API를 실행하지 않고 종료합니다.

## Raspberry Pi deployment

Raspberry Pi OS 64-bit와 Docker Engine + Docker Compose 플러그인을 권장합니다.
저장소를 Pi에 clone한 뒤 `.env`를 별도로 생성하고, Toss WTS 허용 IP에 Pi가
사용하는 공인 IP를 등록하세요. `.env`는 GitHub에 올리지 않습니다.

```sh
git clone https://github.com/yongbeom-jeong/tqqq-va-autotrader.git
cd tqqq-va-autotrader
cp .env.example .env
nano .env
```

먼저 이미지를 빌드하고 조회·dry-run을 검증합니다.

```sh
docker compose build trader
sh deploy/pi-check.sh
```

기본 권장 배포는 한국시간 화~토요일 새벽 1시에 하루 한 번 실행되는 shadow
모드입니다. 라이브 모드도 같은 실행 일정을 사용합니다.

```sh
sudo sh deploy/install-systemd.sh dry-run
TZ=Asia/Seoul systemctl list-timers --no-pager tqqq-va-autotrader.timer
journalctl -u tqqq-va-autotrader.service -n 100 --no-pager
```

타이머는 `OnCalendar=Tue..Sat *-*-* 01:00:00 Asia/Seoul`을 사용하므로 Pi의
시간대 설정이나 미국 서머타임과 관계없이 한국시간 새벽 1시에 실행하도록 예약합니다.
미국 동부시간으로는 전날 오전 11시, 서머타임에는 낮 12시에 해당하며, 오후 1시에
조기 폐장하는 날에도 각각 2시간과 1시간의 여유가 있습니다. 휴장일 등 미국장이
닫혀 있으면 라이브 `run`은 주문하지 않습니다. `dry-run`은 조회와 계획 계산을
수행할 수 있습니다.

`Persistent=false`이므로 Pi가 꺼져 있어 실행을 놓치면 부팅 직후 보충 실행하지
않고 다음 예약을 기다립니다. 새벽 1시는 실행 예정 시각이며, 네트워크 준비 대기로
실제 조회나 주문 시작은 늦어질 수 있습니다.

이미 Pi의 `/etc/systemd/system/tqqq-va-autotrader.timer.d/99-daily.conf`에 같은
일간 설정을 적용했다면 이번 타이머 변경만을 위해 `git pull`하거나 재설치할 필요는
없습니다. 이 추가 설정 파일은 기본 타이머보다 우선하며 설치 스크립트도 이를
수정하지 않습니다. 이후 CSV를 갱신할 때는 평소처럼 최신 변경을 받아야 합니다.

즉시 한 사이클만 수동 실행하려면 다음 명령을 사용합니다.

```sh
sudo systemctl start tqqq-va-autotrader.service
journalctl -u tqqq-va-autotrader.service -n 100 --no-pager
```

며칠간 shadow 로그를 확인한 뒤 라이브로 전환할 때만 `.env`의 `DRY_RUN=false`를
설정하고 서비스를 다시 설치합니다.

```sh
sudo sh deploy/install-systemd.sh run
```

다시 shadow 모드로 잠그려면 `DRY_RUN=true`로 되돌린 후
`sudo sh deploy/install-systemd.sh dry-run`을 실행합니다. systemd 서비스는 Docker
컨테이너를 매번 새로 시작하지만 `data/`를 bind mount하므로 실행 상태와 CSV는
호스트에 유지됩니다.

## 로그 확인 및 저장

프로그램은 실행 결과를 표준 출력으로, 오류를 표준 오류로 출력합니다. 별도의 로그 파일은
자동 생성하지 않으며, Raspberry Pi의 systemd로 실행하면 출력이 journal에 기록됩니다.

Windows에서 Pi에 접속한 뒤 아래 명령으로 로그를 확인합니다.

```powershell
ssh jyb@192.168.0.102
```

```sh
# 최근 100줄 확인
sudo journalctl -u tqqq-va-autotrader.service -n 100 --no-pager

# 최근 로그와 이후 새로 나오는 로그를 실시간 확인 (Ctrl+C로 종료)
sudo journalctl -u tqqq-va-autotrader.service -n 100 -f

# 오늘 로그 전체 확인 (Pi에 설정된 시간대 기준)
sudo journalctl -u tqqq-va-autotrader.service --since today --no-pager

# 이번 부팅 이후 로그 확인 (네트워크 준비 실패 등 포함)
sudo journalctl -u tqqq-va-autotrader.service -b --no-pager

# 오늘 로그를 현재 디렉터리의 파일로 저장
sudo journalctl -u tqqq-va-autotrader.service --since today --no-pager > trader-today.log
```

`-f`는 로그를 보는 명령이며 새 실행을 시작하지 않습니다. 타이머는 한국시간 화~토요일
새벽 1시에 하루 한 번 실행됩니다. 프로그램의 결과는 한 사이클이 끝난 뒤 출력되므로
실행 중에는 새 로그가 없을 수 있습니다.
서비스는 `docker compose run --rm`으로 컨테이너를 실행하므로 지난 자동 실행 기록은
`journalctl`로 확인합니다.

직접 실행한 명령의 결과를 화면과 파일에 함께 남기려면 저장소 디렉터리에서 실행합니다.
`2>&1`은 오류 출력도 함께 저장하며, 아래 명령은 기존 파일에 이어 씁니다.

```powershell
# Windows PowerShell
python -u main.py status 2>&1 | Tee-Object -FilePath status.log -Append
```

```sh
# Raspberry Pi에서 Docker로 직접 조회
docker compose run --rm trader python -u main.py status 2>&1 | tee -a status.log
```

계획을 기록하려면 위 명령의 `status`를 `dry-run`으로 바꾸고 `.env`의
`DRY_RUN=true`를 설정합니다. `data/execution_state.json`은 주문 실행 상태 파일이며
로그 파일이 아닙니다.

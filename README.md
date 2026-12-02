# python-kasi-api

![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)
![GPL-3.0-or-later 라이선스](https://img.shields.io/badge/License-GPL--3.0--or--later-blue.svg)
![Ruff](https://img.shields.io/badge/code%20style-ruff-000000.svg)

`python-kasi-api`는 공공데이터포털(data.go.kr)의 한국천문연구원(KASI) OpenAPI를 위한 비공식
Python 클라이언트입니다. Python 코드에서는 `kasi` 이름으로 import하며, `httpx.AsyncClient` 기반 비동기 전용
클라이언트와 타입화된 Pydantic 응답 모델을 제공합니다. 좌표와 지역명 입력은 별도 주소 모델 없이
API wire 값에 가까운 문자열·숫자 값으로 받습니다.

현재 상태와 변경 이력은 [CHANGELOG.md](CHANGELOG.md)의 `[Unreleased]`를 참고하세요.

## 제공 표면

| 표면 | 진입점 | 설명 |
|---|---|---|
| 비동기 클라이언트 | `KasiClient` | 특일/음양력/출몰시각/태양고도/월령/천문현상 API를 await로 호출, async context manager 지원 |
| 월 단위 공휴일(엄격) | `KasiClient.holiday_month()` → `tuple[Holiday, ...]` | 한 달 `getRestDeInfo`를 끝까지 받아 완전성·행 형식을 검증, 어긋나면 `KasiParseError` |
| API 카탈로그 | `api_catalog()`, `api_catalog_rows()` | 함수별 데이터셋명, data.go.kr 활용신청 링크, 파라미터 metadata 조회 |
| 디버그 실행과 fixture | `KasiClient.debug_*()`, `save_fixture()` | 요청/응답/파싱 결과를 캡처하고 JSON fixture로 저장·재생 검증 |
| 디버그 웹 UI (optional) | `examples/streamlit_debug_ui.py` (`pip install -e ".[debug-ui]"`) | Streamlit 기반 API 탐색기, 라이브러리 본체와 분리된 별도 실행 진입점 |

## 먼저 읽을 문서

| 필요한 정보 | 문서 |
|---|---|
| 에이전트 작업 규칙, 모듈 소유권, 반복 실수 방지 | [AGENTS.md](AGENTS.md) |
| 구조적 설계 결정과 근거 | [docs/decisions.md](docs/decisions.md) |
| 사용자 가시적 변경 이력 | [CHANGELOG.md](CHANGELOG.md) |
| 라이선스 전문 | [LICENSE](LICENSE) |

## 설치

```bash
pip install -e ".[dev]"
```

## 인증

data.go.kr decoding 서비스 키를 사용합니다.

```powershell
$env:DATA_GO_KR_SERVICE_KEY="your_decoding_key"
```

`KasiClient()`와 `KasiClient.from_env()`는 `DATA_GO_KR_SERVICE_KEY` 환경변수를 확인합니다.
실제 환경변수가 없으면 현재 작업 디렉터리의 `.env`, `.env.local`도 같은 이름으로 확인합니다.
복사/붙여넣기 과정에서 서비스키 앞뒤나 중간에 들어간 공백, 탭, 줄바꿈은 자동으로 제거합니다.

```dotenv
DATA_GO_KR_SERVICE_KEY=your_decoding_key
```

data.go.kr 활용승인은 API별로 분리되어 있습니다. 한 키가 일부 KASI 서비스는 호출하지만 다른
서비스에서 HTTP 403을 반환할 수 있습니다. 이 경우 해당 API를 data.go.kr에서 추가 활용신청하거나
이미 승인된 키를 사용해야 합니다. 클라이언트는 이 응답을 `KasiAuthError`로 매핑하며, 응답
context에는 인증키를 노출하지 않습니다.

## 예제

```python
from kasi import KasiClient

async with KasiClient(max_rps=5) as client:
    holidays = await client.holidays(sol_year=2026, sol_month=5)
    for day in holidays:
        print(day.locdate, day.date_name, day.is_holiday)
```

이 예제는 `holidays`(특일 조회) 하나만 다룹니다. 나머지 API 진입점은 위 "제공 표면" 표를
참고하세요.

## 사용법 상세

`python-krheritage-api`와 같은 형태로 명시 키를 넘길 때는 `api_key=`를 사용합니다. 기존
`service_key=`도 계속 지원합니다.

목록형 응답은 모두 `Page[T]`를 반환합니다.

```python
page.items
page.first
page.total_count
page.context.request_params  # 인증 파라미터는 제거됨
```

`total_count`는 제공기관이 명시한 0~2⁶³−1 범위의 정수만 반영한다. 누락·잘못된 숫자는
`None`으로 남기며 현재 페이지의 행 수로 추정하지 않는다. 명시적인 `0`도 보존한다.
실시간 조회와 fixture replay에 같은 규칙을 적용한다. 한 달의 공휴일을 전부 받았다고
판단하려면 소비자가 `total_count is not None`과 실제 누적 항목 수의 일치를 확인해야 한다.
미확인 총건수·누락된 페이지를 공휴일 없는 달로 해석하지 않는다.

한 달의 공휴일을 "이것이 전부"라고 믿고 써야 한다면(평일/휴일 판정, 운행 달력 등)
`holiday_month()`를 쓴다. 이 helper가 위 완전성 확인을 대신하고 행도 엄격하게 검증한다.

```python
async with KasiClient.from_env() as client:
    may = await client.holiday_month(sol_year=2026, sol_month=5)

for day in may:  # tuple[Holiday, ...]
    print(day.solar_date, day.name, day.is_holiday)  # datetime.date, str, bool
```

- 모든 페이지를 받아 누적 행 수가 `totalCount`와 정확히 같을 때만 반환한다. 공휴일 없는
  달은 명시적 `totalCount 0`일 때만 `()`이다.
- 총건수 누락·비정수, 페이지 사이 총건수 변화, 응답 `pageNo`와 요청 불일치(2페이지부터는
  `pageNo` 누락도), 한 페이지가 `num_of_rows`보다 많은 행, `ceil(totalCount / num_of_rows)`
  페이지까지 받고도 모자란 행 수는 `KasiParseError(failure_kind="incomplete")`.
- `items.item`에 객체가 아닌 항목, 빈/잘못된 `dateName`·`isHoliday`(`Y`/`N`만)·`locdate`
  (8자리 ASCII 숫자, 실재 날짜, 요청 연월 안)는 `KasiParseError(failure_kind="parse")`.
  잘못된 행을 조용히 버리지 않는다.
- JSON(`locdate`가 숫자)과 XML(문자열) 응답이 같은 결과를 낸다. `isHoliday == "N"` 행도
  포함하므로 공휴일만 필요하면 소비자가 거른다. 인증·한도·서버 오류는 `holidays()`와 같은
  예외로 전파된다.

아래 예제는 async 함수 안에서 실행합니다. 공개 조회·디버그는 await, 페이지 순회는
async for, 종료는 `await client.aclose()`를 사용합니다. 공통 버킷의 기본 `max_rps`는 5이며
설정과 공유 방법은 [docs/async-tps.md](docs/async-tps.md)에 있습니다.

```python
from kasi import KasiClient

async with KasiClient.from_env() as client:
    page = await client.holidays(sol_year=2026, sol_month=5)
    print(page.first)
```

기존 `AsyncKasiClient`/`KasiClient.aio()`는 제거하고 `KasiClient`로 통합했습니다.

### 디버그 실행과 Fixture Replay

`KasiClient`는 Web UI나 로컬 디버그 도구가 바로 사용할 수 있는 `DebugRun`을 반환합니다.
라이브러리 본체는 Streamlit에 의존하지 않고, UI는 wheel 또는 editable install된 `kasi`를
import해서 아래 결과만 표시하거나 저장하면 됩니다(설계 근거:
[D-001](docs/decisions.md#d-001-라이브러리-본체는-streamlit에-의존하지-않고-디버그-ui는-optional-extra로-분리한다)).

```python
from kasi import KasiClient

async with KasiClient.from_env() as client:
    run = await client.debug_holidays(sol_year=2026, sol_month=5)

run.input      # 사용자가 넣은 입력값
run.request    # 인증키가 제거된 요청 method/url/query
run.response   # status_code, headers, 정규화된 response body
run.parsed     # Page[SpecialDay] 같은 Pydantic 결과
run.processed  # fixture snapshot 비교용 안정 결과
run.error      # 실패 시 type/message/traceback/metadata
```

의미 있는 실행 결과는 JSON fixture로 저장할 수 있습니다. `save_fixture()`는 `serviceKey`,
`Authorization`, `api_key`, `access_token` 같은 민감 key를 저장 전에 마스킹하고, 같은 파일명은
기본적으로 덮어쓰지 않습니다.

```python
from kasi import save_fixture

save_fixture(
    base_dir="tests/fixtures",
    function_name=run.function,
    case_name="children_day_2026",
    description="2026년 5월 어린이날 정상 응답",
    input_data=run.input,
    request_data=run.request,
    response_data=run.response,
    parsed_result=run.parsed,
    processed_result=run.processed,
)
```

저장된 fixture는 `tests/test_generated_fixtures.py`에서 자동으로 읽어 replay 방식으로
검증합니다. 이 테스트는 외부 API를 호출하지 않고, fixture의 `response.body`를
`kasi.parser.parse_function_response()`로 다시 파싱한 뒤
`kasi.processor.process_function_result()` 결과를 fixture의 `processed`와 비교합니다.

지원 assertion mode는 `snapshot`, `schema_only`, `required_fields`이며, `count`는 간단한 결과
개수 비교용으로 사용할 수 있습니다.

### 형식 변경 감지(schema drift)

원천이 필드 이름을 바꾸면 `row.get()`으로 읽는 값이 오류 없이 모두 `None`이 된다(2026-12 data.go.kr
휴게소 표준데이터 사고). 그래서 모델을 돌려주는 16개 operation은 응답(페이지)마다
`src/kasi/_schema.py`의 "모델 필드 → 원천 alias" 표로 검사한다. 행이 1개 이상인데 원천이 늘 보내던
필드의 alias가 **모든 행에서 키째로** 없으면 `KasiSchemaDriftError`(`KasiParseError` 하위,
`failure_kind="parse"`, `retryable=False`)를 낸다. 값이 빈 것·일부 행에만 없는 희소 필드·새 키 추가는
실패가 아니다(새 키는 예외 메시지에 이름만 싣는다). 기본은 실패이며 꼭 필요하면
`KasiClient(..., schema_drift="warn")`로 `KasiSchemaDriftWarning` 경고만 받을 수 있다. 저장 원문
replay(`parse_function_response`)도 같은 검사를 거친다. `raw_endpoint()`/`request()`는 검사하지 않는다.
검증된 operation은 한 행이라도 못 읽거나 객체가 아닌 행이 섞이면 나머지 행만 돌려주지 않고
`KasiParseError`다. 미검증 operation은 파서가 원천 형식을 모를 수 있어 못 읽는 행을 건너뛰고 경고·로그를
남긴다(모든 행이 실패하면 실패). `parse_function_response(..., schema_drift="warn")`으로 replay도 경고만 받을
수 있다. 형식 변경은 모드와 무관하게 매번 `logging.getLogger("kasi")`에 WARNING으로도 남는다(값 없는 같은
메시지). 파이썬 기본 경고 필터는 같은 위치의 경고를 한 번만 보여 주므로 장기 수집기는 이 logger를 수집해야 한다.

표의 필드는 **검증**(2026-12-02 실제 응답 표본으로 확인, 11개 operation)과 **미검증**(`verified=False`,
이 저장소의 키로 403이라 파서 alias로만 아는 태양고도 2·월령·천문현상·요일 5개 operation)으로 나뉜다.
미검증 필드만 사라지면 모드와 무관하게 경고만 내고, 검증된 필드가 사라지면 기본 설정에서 실패한다.
미검증을 검증으로 올리는 절차는 `src/kasi/_schema.py` 머리말에 있다.

### API 카탈로그와 디버그 UI

`api_catalog()`는 지원 API의 함수명, 사람이 읽기 좋은 데이터셋명, data.go.kr 데이터셋 ID,
서비스키 활용신청 링크, 서비스명, operation, 파라미터 metadata를 반환합니다.

```python
from kasi import api_catalog

for entry in api_catalog():
    print(entry.dataset_name, entry.function_name, entry.service_key_url)
```

Streamlit 디버그 UI는 라이브러리 본체와 분리된 `examples/streamlit_debug_ui.py`에 있습니다.
선택한 API의 Debug Trace 탭에는 카탈로그 항목과 서비스키 신청 링크가 함께 표시됩니다.

```bash
pip install -e ".[debug-ui]"
streamlit run examples/streamlit_debug_ui.py
```

### Live Test

live test는 기본적으로 비활성화되어 있습니다.

```powershell
$env:KASI_LIVE="1"
python -m pytest -m live -vv
```

테스트는 `DATA_GO_KR_SERVICE_KEY` 환경변수를 사용합니다.

## 검증

```bash
python -m pytest -q -m "not live"
python -m ruff check .
python -m mypy src/kasi
```

## 데이터·API 출처

- 공공데이터포털(data.go.kr) 검색 결과 기준 한국천문연구원(KASI) OpenAPI 묶음입니다.
- 기본 서버는 `https://apis.data.go.kr/B090041/openapi/service`입니다.
- API별 data.go.kr 활용신청 페이지는 `api_catalog()`가 반환하는 `service_key_url`로
  조회할 수 있습니다.

## 디렉터리 개요

| 경로 | 설명 |
|---|---|
| `src/kasi/` | 라이브러리 소스 — `client.py`, `catalog.py`, `_http.py`, `models.py`, `debug.py`, `parser.py`, `processor.py` |
| `tests/` | 네트워크 없는 단위 테스트, `tests/fixtures/**/*.json` replay test, opt-in live test |
| `examples/` | Streamlit 기반 디버그 웹 UI (optional, 라이브러리 본체와 분리) |
| `docs/` | 설계 결정 기록(`decisions.md`) |

## 문서와 기여 규칙

- 프로젝트 문서는 한글로 작성합니다. 코드 식별자, API 파라미터 이름, URL처럼 원문 표기가
  의미 있는 값만 예외입니다.
- 문서에서 파일 위치를 언급할 때는 `src/kasi/client.py`, `tests/test_live.py`처럼 프로젝트
  루트 기준 상대 경로로 씁니다. 저장소 문서에 로컬 절대 경로를 남기지 않습니다.
- 에이전트와 기여자는 작업 전에 [AGENTS.md](AGENTS.md)를 먼저 확인합니다.
- 구조적 설계 결정을 새로 내리면 [docs/decisions.md](docs/decisions.md)에 항목을 추가합니다.

## 법적 고지

이 저장소의 라이선스(GPL-3.0-or-later, [LICENSE](LICENSE) 참고)는 이 저장소의 코드에만
적용됩니다. 이 라이브러리가 감싸는 공공데이터포털·한국천문연구원의 데이터와 OpenAPI 이용은
각 제공기관의 이용약관과 데이터 이용 조건을 따르며, 이 프로젝트는 해당 데이터의 정확성이나
API의 가용성에 대해 법적 효력을 갖는 어떠한 보증도 하지 않습니다.

# Changelog

## 2026-12-02 — 형식 변경 감지

- 모델을 돌려주는 16개 operation이 응답마다 "모델 필드 → 원천 alias" 표로 형식 변경을 검사한다. 원천이 보내던 필드가 모든 행에서 키째로 사라지면 조용히 `None`을 채우지 않고 `KasiSchemaDriftError`(`KasiParseError` 하위, `retryable=False`)를 낸다. 값이 빈 것·희소 필드·새 키 추가는 실패가 아니다. `KasiClient(schema_drift="raise"|"warn")`(기본 raise).
- 검증된 operation은 한 행이라도 파싱에 실패하거나 객체가 아닌 행이 섞이면 나머지 행만 돌려주던 동작을 `KasiParseError`로 바꾼다. 미검증 operation은 못 읽는 행을 건너뛰고 경고·로그를 남긴다.
- `parse_function_response(..., schema_drift="raise"|"warn")`. 형식 변경은 매번 `logging.getLogger("kasi")` WARNING으로도 남는다(값 없음).
- 2026-12-02 실제 응답 표본(11개 operation)을 `tests/data/`에 남겼다. 표본이 없는 5개 operation(태양고도 2·월령·천문현상·요일)은 `verified=False`(미검증)로 표시해 필드가 사라져도 경고만 낸다. 표본을 얻으면 검증으로 올린다(`src/kasi/_schema.py` 머리말).

## 미배포 — 비동기/TPS 전환

- KasiClient를 비동기 전용으로 통합하고 동기 facade/실행 스레드를 제거했다.
- debug와 페이지 순회를 await/async for로 이식하고 UI 사용 경계를 갱신했다.
- 공통 AsyncTokenBucket과 공유 rate_limiter를 추가해 재시도·redirect도 과금한다.

이 프로젝트의 사용자 가시적 변경 사항을 기록합니다. 형식은
[Keep a Changelog](https://keepachangelog.com/ko/1.1.0/)를 따릅니다.

## [Unreleased]

- Python 기준을 3.12로 올렸다(`requires-python >=3.12`). 쓰는 앱이 모두 3.12다. CI도 3.12 하나로 돌린다. 공개 API와 해석 결과는 그대로다.

### Added

- `KasiClient.holiday_month()`와 `Holiday` 모델. `getRestDeInfo` 한 달을 모든 페이지까지
  받아 누적 행 수가 `totalCount`와 같을 때만 `tuple[Holiday, ...]`를 반환한다. `Holiday`의
  공개 필드: `solar_date: date`, `name: str`, `is_holiday: bool`, `date_kind: str | None`,
  `seq: int | None`, `raw`(원천 행 mapping). 총건수 미확인·불일치, 페이지 사이 총건수 변화,
  응답 `pageNo` 불일치·2페이지부터 누락, 한 페이지가 `num_of_rows`보다 많은 행,
  `ceil(totalCount / num_of_rows)` 페이지를 넘어서야 할 만큼 모자란 행은
  `KasiParseError(failure_kind="incomplete")`, 비었거나 형식이 어긋난 행·요청 연월 밖
  날짜·객체가 아닌 항목은 `KasiParseError(failure_kind="parse")`로 실패해 빈 달이나 일부
  행으로 오인되지 않는다. kor-travel-transport가 자체 파서로 하던 검증을 옮긴 것이다.
- 2026-12-02 실제 `getRestDeInfo` 응답 원문(JSON/XML, 공휴일 0·1·다건 달, 페이지 분할,
  미등록 키 403)을 `tests/recorded/rest_de_info/`에, 그중 4건을 replay fixture로 추가했다.

### Changed

- **동작 변경(breaking)**: 특일 공통 파서(`SpecialDay.is_holiday` — `holidays()`·
  `national_holidays()` 등 특일 5종과 fixture replay 포함)가 `isHoliday`의 `Y`/`N`(대소문자·
  공백 무시) 밖의 값(`"unknown"`, `True`, `1` 등)을 `None`으로 뭉개지 않고 `ValueError`
  (→ `KasiParseError`)로 실패한다. 예전에 그런 행을 `is_holiday=None`으로 받던 소비자는
  이제 그 페이지 전체가 예외다. 값이 없거나 빈 문자열이면 지금처럼 `None`이다.
- 저장소 문서 구성을 다른 `python-*-api` 형제 저장소와 동일한 규격으로 정리했습니다
  (README 구조, `AGENTS.md` 헤더, `docs/decisions.md` 도입, `LICENSE` 전문 추가).

### Fixed

- 공휴일 등의 총건수에 정수만 허용하고 누락·불명확한 응답은 `None`으로 유지한다.
  fixture replay가 0이나 누락 총건수를 현재 행 수로 덮어쓰던 차이를 제거한다.

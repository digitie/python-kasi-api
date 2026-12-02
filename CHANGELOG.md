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

### Fixed

- 공휴일 등의 총건수에 정수만 허용하고 누락·불명확한 응답은 `None`으로 유지한다.
  fixture replay가 0이나 누락 총건수를 현재 행 수로 덮어쓰던 차이를 제거한다.

### Changed

- 저장소 문서 구성을 다른 `python-*-api` 형제 저장소와 동일한 규격으로 정리했습니다
  (README 구조, `AGENTS.md` 헤더, `docs/decisions.md` 도입, `LICENSE` 전문 추가).

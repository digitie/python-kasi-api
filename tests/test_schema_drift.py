"""원천 응답 형식 변경(schema drift) 감지 회귀 테스트."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest

from kasi import KasiClient, KasiParseError, KasiSchemaDriftError, KasiSchemaDriftWarning
from kasi._schema import (
    ENDPOINT_SCHEMAS,
    EndpointSchema,
    check_schema_drift,
    find_missing_fields,
)
from kasi.parser import PARSERS, parse_function_response
from tests.conftest import FakeResponse, FakeSession, kasi_payload

LIVE_SAMPLES = Path(__file__).parent / "data" / "live_samples_2026-12-02.json"
SAMPLES: dict[str, Any] = json.loads(LIVE_SAMPLES.read_text(encoding="utf-8"))["endpoints"]
FUNCTION_BY_ENDPOINT = {spec.endpoint: name for name, spec in PARSERS.items()}


def _client(*payloads: dict[str, Any], mode: str = "raise") -> KasiClient:
    session = FakeSession(*(FakeResponse(payload) for payload in payloads))
    return KasiClient("TEST_KEY", session=session, retries=0, schema_drift=mode)  # type: ignore[arg-type]


def _body(rows: list[dict[str, Any]]) -> dict[str, Any]:
    body: dict[str, Any] = kasi_payload(rows)["response"]["body"]
    return body


#: live 표본이 없어(이 키로 403) ``verified=False``인 operation. 표본을 남기고 검증으로
#: 올리면 여기서도 뺀다(_schema.py 머리말의 승격 절차).
UNVERIFIED_OPERATIONS = frozenset(
    {
        "getAreaSrAltudeInfo",
        "getLCSrAltudeInfo",
        "getLunPhInfo",
        "getAstroEventInfo",
        "getWeekInfo_v2",
    }
)


def test_verified_flag_matches_live_samples() -> None:
    for operation, schema in ENDPOINT_SCHEMAS.items():
        verified = all(schema.is_verified(name) for name in schema.expected)
        assert verified == (operation not in UNVERIFIED_OPERATIONS), operation
        assert verified == (operation in SAMPLES), operation


async def test_unverified_field_missing_only_warns_even_in_raise_mode() -> None:
    row = {"solYear": "2026", "solMonth": "12", "solDay": "02", "moonAge": "12.3"}
    client = _client(kasi_payload([row]))
    with pytest.warns(KasiSchemaDriftWarning, match=r"lun_age\(lunAge\)\[미검증\]"):
        page = await client.moon_phase(sol_year=2026, sol_month=12, sol_day=2)
    assert page.items[0].lun_age is None


def test_verified_and_unverified_missing_together_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    schema = EndpointSchema(expected={"a": ("a",), "b": ("b",)}, unverified=frozenset({"b"}))
    monkeypatch.setitem(ENDPOINT_SCHEMAS, "testOp", schema)
    with pytest.raises(KasiSchemaDriftError) as caught:
        check_schema_drift([{"c": "1"}], "testOp")
    assert caught.value.unverified_fields == ("b",)
    assert "b(b)[미검증]" in str(caught.value)
    assert "a(a)[" not in str(caught.value)


def test_every_typed_operation_has_a_schema() -> None:
    assert set(FUNCTION_BY_ENDPOINT) == set(ENDPOINT_SCHEMAS)


@pytest.mark.parametrize("endpoint", sorted(SAMPLES))
def test_live_key_sets_match_current_schema(endpoint: str) -> None:
    """2026-12-02 실제 응답 키 집합이 표와 어긋나지 않는다(krex 같은 진행형 사고 탐지)."""

    rows = [dict.fromkeys(SAMPLES[endpoint]["key_counts"], "1")]
    assert find_missing_fields(rows, ENDPOINT_SCHEMAS[endpoint].expected) == ()


@pytest.mark.parametrize("endpoint", sorted(SAMPLES))
def test_live_sample_rows_replay_without_drift(endpoint: str) -> None:
    page = parse_function_response(
        FUNCTION_BY_ENDPOINT[endpoint], _body([dict(SAMPLES[endpoint]["sample_row"])])
    )
    assert len(page) == 1


async def test_renamed_field_raises_instead_of_silent_none() -> None:
    """krex 사고 재현: 원천이 키 이름을 바꾸면 조용히 None이 아니라 실패한다."""

    row = dict(SAMPLES["getRestDeInfo"]["sample_row"])
    row["holidayYn"] = row.pop("isHoliday")
    client = _client(kasi_payload([row, dict(row)]))
    with pytest.raises(KasiSchemaDriftError) as caught:
        await client.holidays(sol_year=2026, sol_month=5)
    error = caught.value
    assert isinstance(error, KasiParseError)
    assert error.retryable is False
    assert error.failure_kind == "parse"
    assert error.endpoint == "getRestDeInfo"
    assert error.missing_fields == (("is_holiday", ("isHoliday",)),)
    assert error.unexpected_keys == ("holidayYn",)
    assert error.response is None
    assert str(row["dateName"]) not in str(error)


async def test_empty_value_and_sparse_rows_are_not_drift() -> None:
    row = dict(SAMPLES["getAreaRiseSetInfo"]["sample_row"])
    blank = {**row, "moonrise": "", "moonset": None}
    sparse = {key: value for key, value in row.items() if key != "moontransit"}
    page = await _client(kasi_payload([blank, sparse])).area_rise_set(
        locdate="20261202", location="서울"
    )
    assert page.items[0].moonrise is None


async def test_warn_mode_returns_rows_and_warns() -> None:
    row = dict(SAMPLES["getLunCalInfo"]["sample_row"])
    row.pop("lunIljin")
    client = _client(kasi_payload([row]), mode="warn")
    with pytest.warns(KasiSchemaDriftWarning, match="lunIljin"):
        page = await client.solar_to_lunar(sol_year=2026, sol_month=5, sol_day=5)
    assert page.items[0].lun_iljin is None


async def test_raw_endpoint_is_not_checked() -> None:
    client = _client(kasi_payload([{"unknownKey": "1"}]))
    page = await client.raw_endpoint("SpcdeInfoService", "getRestDeInfo", {"solYear": "2026"})
    assert page.items[0]["unknownKey"] == "1"


def test_replay_parser_applies_the_same_check() -> None:
    with pytest.raises(KasiSchemaDriftError, match="dateKind"):
        parse_function_response("holidays", _body([{"locdate": "20260505", "seq": "1"}]))


def test_invalid_mode_is_rejected() -> None:
    with pytest.raises(ValueError, match="schema_drift"):
        KasiClient("TEST_KEY", session=FakeSession(), schema_drift="off")  # type: ignore[arg-type]


async def test_non_object_row_is_not_silently_dropped() -> None:
    row = dict(SAMPLES["getRestDeInfo"]["sample_row"])
    payload = kasi_payload([row])
    payload["response"]["body"]["items"]["item"] = [row, "garbage"]
    with pytest.raises(KasiParseError, match="not an object or list"):
        await _client(payload).holidays(sol_year=2026, sol_month=5)


def _failing_for(bad_marker: str, real: Any) -> Any:
    def parser(row: Any) -> Any:
        if row.get("marker") == bad_marker:
            raise ValueError("bad row")
        return real(row)

    return parser


async def test_unverified_operation_drops_bad_row_with_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import kasi.client as client_module

    monkeypatch.setattr(
        client_module, "moon_phase_from_row",
        _failing_for("bad", client_module.moon_phase_from_row),
    )
    good = {"solYear": "2026", "solMonth": "12", "solDay": "02", "lunAge": "12.3"}
    rows = [good, {**good, "marker": "bad"}]
    with pytest.warns(KasiSchemaDriftWarning, match="1개를 건너뜀"):
        page = await _client(kasi_payload(rows)).moon_phase(sol_year=2026, sol_month=12)
    assert len(page) == 1


async def test_verified_operation_fails_on_any_bad_row(monkeypatch: pytest.MonkeyPatch) -> None:
    import kasi.client as client_module

    monkeypatch.setattr(
        client_module, "special_day_from_row",
        _failing_for("bad", client_module.special_day_from_row),
    )
    good = dict(SAMPLES["getRestDeInfo"]["sample_row"])
    rows = [good, {**good, "marker": "bad"}]
    with pytest.raises(KasiParseError, match="failed to parse item"):
        await _client(kasi_payload(rows)).holidays(sol_year=2026, sol_month=5)


def test_replay_parser_passes_schema_drift_mode() -> None:
    body = _body([{"locdate": "20260505", "seq": "1"}])
    with pytest.warns(KasiSchemaDriftWarning, match="dateKind"):
        page = parse_function_response("holidays", body, schema_drift="warn")
    assert page.items[0].date_kind is None


async def test_every_drift_is_logged_in_both_modes(caplog: pytest.LogCaptureFixture) -> None:
    row = dict(SAMPLES["getRestDeInfo"]["sample_row"])
    row.pop("dateKind")
    caplog.set_level(logging.WARNING, logger="kasi")
    with pytest.raises(KasiSchemaDriftError):
        await _client(kasi_payload([row])).holidays(sol_year=2026, sol_month=5)
    for _ in range(2):
        with pytest.warns(KasiSchemaDriftWarning):
            await _client(kasi_payload([row]), mode="warn").holidays(sol_year=2026, sol_month=5)
    records = [r for r in caplog.records if r.name == "kasi" and "dateKind" in r.message]
    assert len(records) == 3
    assert all(str(row["dateName"]) not in r.message for r in records)


def test_location_rise_set_sample_is_its_own_recording() -> None:
    """getLCRiseSetInfo 표본은 지역 조회 표본의 복사본이 아니라 별도 좌표로 뜬 것이다."""

    lc = SAMPLES["getLCRiseSetInfo"]
    area = SAMPLES["getAreaRiseSetInfo"]
    assert lc["request_params"]["dnYn"] == "Y"
    assert lc["sample_row"] != area["sample_row"]

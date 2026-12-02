"""`holiday_month()` 엄격 월 단위 공휴일 조회 검증.

`tests/recorded/rest_de_info/`는 2026-12-02에 data.go.kr `getRestDeInfo`를 실제로 호출해
받은 응답 원문(JSON/XML, 서비스키 없음)이다. 행 형식 오류 사례는 kor-travel-transport가
자체 파서로 막던 사례를 그대로 옮겼다.
"""

from __future__ import annotations

import copy
import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from kasi import Holiday, KasiAuthError, KasiClient, KasiParseError

from .conftest import FakeResponse, FakeSession, kasi_payload

RECORDED = Path(__file__).parent / "recorded" / "rest_de_info"


def _recorded(name: str, *, status_code: int = 200) -> FakeResponse:
    text = (RECORDED / name).read_text(encoding="utf-8")
    payload = json.loads(text) if name.endswith(".json") else None
    return FakeResponse(payload, text=text, status_code=status_code)


def _json(payload: dict[str, Any]) -> FakeResponse:
    return FakeResponse(payload, text=json.dumps(payload, ensure_ascii=False))


def _client(*responses: FakeResponse) -> tuple[KasiClient, FakeSession]:
    session = FakeSession(*responses)
    return KasiClient("fake-test-key", session=session, retries=0), session


def _summary(holidays: tuple[Holiday, ...]) -> list[tuple[date, str, bool]]:
    return [(item.solar_date, item.name, item.is_holiday) for item in holidays]


MAY_2026 = [
    (date(2026, 5, 1), "노동절", True),
    (date(2026, 5, 5), "어린이날", True),
    (date(2026, 5, 24), "부처님오신날", True),
    (date(2026, 5, 25), "대체공휴일(부처님오신날)", True),
]


@pytest.mark.parametrize(
    "name,year,month,expected",
    [
        ("202605.json", 2026, 5, MAY_2026),
        ("202605.xml", 2026, 5, MAY_2026),
        ("202604.json", 2026, 4, []),
        ("202604.xml", 2026, 4, []),
        ("202512.json", 2025, 12, [(date(2025, 12, 25), "기독탄신일", True)]),
        ("202612.xml", 2026, 12, [(date(2026, 12, 25), "기독탄신일", True)]),
        (
            "202510.json",
            2025,
            10,
            [
                (date(2025, 10, 3), "개천절", True),
                (date(2025, 10, 5), "추석", True),
                (date(2025, 10, 6), "추석", True),
                (date(2025, 10, 7), "추석", True),
                (date(2025, 10, 8), "대체공휴일", True),
                (date(2025, 10, 9), "한글날", True),
            ],
        ),
        (
            "202606.json",
            2026,
            6,
            [(date(2026, 6, 3), "전국동시지방선거", True), (date(2026, 6, 6), "현충일", True)],
        ),
    ],
)
async def test_recorded_months_parse_identically_from_json_and_xml(
    name: str, year: int, month: int, expected: list[tuple[date, str, bool]]
) -> None:
    fmt = name.rsplit(".", 1)[1]
    client, session = _client(_recorded(name))
    async with client:
        holidays = await client.holiday_month(
            sol_year=year, sol_month=month, response_format=fmt
        )

    assert _summary(holidays) == expected
    assert session.calls[0]["url"].endswith("/SpcdeInfoService/getRestDeInfo")
    assert session.calls[0]["params"]["solMonth"] == f"{month:02d}"
    assert session.calls[0]["params"]["numOfRows"] == 50
    assert all(item.date_kind == "01" for item in holidays)
    assert all(isinstance(item.seq, int) for item in holidays)


async def test_recorded_json_and_xml_rows_agree_field_by_field() -> None:
    json_client, _ = _client(_recorded("202605.json"))
    xml_client, _ = _client(_recorded("202605.xml"))
    async with json_client, xml_client:
        from_json = await json_client.holiday_month(sol_year=2026, sol_month=5)
        from_xml = await xml_client.holiday_month(
            sol_year=2026, sol_month=5, response_format="xml"
        )

    strip = [item.model_dump(exclude={"raw"}) for item in from_json]
    assert strip == [item.model_dump(exclude={"raw"}) for item in from_xml]
    assert from_json[0].raw["locdate"] == 20260501  # JSON은 숫자
    assert from_xml[0].raw["locdate"] == "20260501"  # XML은 문자열


async def test_paginates_until_total_count_with_recorded_page() -> None:
    full = json.loads((RECORDED / "202602.json").read_text(encoding="utf-8"))
    rows = full["response"]["body"]["items"]["item"]

    def page(row: dict[str, Any], page_no: int) -> dict[str, Any]:
        payload = copy.deepcopy(full)
        payload["response"]["body"].update(
            {"items": {"item": row}, "pageNo": page_no, "numOfRows": 1, "totalCount": 3}
        )
        return payload

    client, session = _client(
        _json(page(rows[0], 1)), _recorded("202602.page2of3.json"), _json(page(rows[2], 3))
    )
    async with client:
        holidays = await client.holiday_month(sol_year=2026, sol_month=2, num_of_rows=1)

    assert [item.solar_date for item in holidays] == [
        date(2026, 2, 16),
        date(2026, 2, 17),
        date(2026, 2, 18),
    ]
    assert [call["params"]["pageNo"] for call in session.calls] == [1, 2, 3]


@pytest.mark.parametrize("name", ["badkey.json", "badkey.xml"])
async def test_recorded_unregistered_key_raises_auth_error(name: str) -> None:
    client, _ = _client(_recorded(name, status_code=403))
    async with client:
        with pytest.raises(KasiAuthError):
            await client.holiday_month(sol_year=2026, sol_month=5)


ROW = {"dateKind": "01", "dateName": "휴일", "isHoliday": "Y", "locdate": 20260928, "seq": 1}


def _payload(items: Any, total: Any) -> dict[str, Any]:
    payload = kasi_payload(None, num_of_rows=50)
    body = payload["response"]["body"]
    body["items"] = items
    if total is None:
        body.pop("totalCount")
    else:
        body["totalCount"] = total
    return payload


@pytest.mark.parametrize(
    "items,total",
    [
        ("", None),  # 총건수 누락
        ({"item": ROW}, None),
        ({"item": ROW}, "bad"),
        ({"item": ROW}, 0),  # 0건이라면서 1행
        ({"item": [ROW, {**ROW, "locdate": 20260929}]}, 1),
    ],
)
async def test_unverifiable_count_is_incomplete_not_empty(items: Any, total: Any) -> None:
    client, _ = _client(_json(_payload(items, total)))
    async with client:
        with pytest.raises(KasiParseError) as info:
            await client.holiday_month(sol_year=2026, sol_month=9)
    assert info.value.failure_kind == "incomplete"


async def test_short_month_with_empty_next_page_is_incomplete() -> None:
    first = _payload({"item": ROW}, 2)
    second = _payload("", 2)
    second["response"]["body"]["pageNo"] = 2
    client, _ = _client(_json(first), _json(second))
    async with client:
        with pytest.raises(KasiParseError, match="received 1 rows but totalCount is 2"):
            await client.holiday_month(sol_year=2026, sol_month=9, num_of_rows=1)


async def test_total_count_drift_between_pages_is_incomplete() -> None:
    first = _payload({"item": ROW}, 2)
    second = _payload({"item": {**ROW, "locdate": 20260929}}, 3)
    second["response"]["body"]["pageNo"] = 2
    client, _ = _client(_json(first), _json(second))
    async with client:
        with pytest.raises(KasiParseError, match="totalCount changed") as info:
            await client.holiday_month(sol_year=2026, sol_month=9, num_of_rows=1)
    assert info.value.failure_kind == "incomplete"


async def test_server_ignoring_page_no_is_incomplete_not_duplicated() -> None:
    first = _payload({"item": ROW}, 2)
    client, _ = _client(_json(first), _json(first))  # 2페이지 요청에 1페이지를 다시 줌
    async with client:
        with pytest.raises(KasiParseError, match="pageNo") as info:
            await client.holiday_month(sol_year=2026, sol_month=9, num_of_rows=1)
    assert info.value.failure_kind == "incomplete"


def _row(day: int) -> dict[str, Any]:
    return {**ROW, "locdate": 20260900 + day}


async def test_page_with_more_rows_than_requested_is_incomplete() -> None:
    client, _ = _client(_json(_payload({"item": [_row(1), _row(2), _row(3)]}, 3)))
    async with client:
        with pytest.raises(KasiParseError, match="> numOfRows 2") as info:
            await client.holiday_month(sol_year=2026, sol_month=9, num_of_rows=2)
    assert info.value.failure_kind == "incomplete"


async def test_short_pages_do_not_request_beyond_last_page() -> None:
    # totalCount 3, numOfRows 2 → 마지막 페이지는 2.
    # 두 페이지가 1행씩만 주면 3페이지를 부르지 않는다.
    first = _payload({"item": _row(1)}, 3)
    second = _payload({"item": _row(2)}, 3)
    second["response"]["body"]["pageNo"] = 2
    client, session = _client(_json(first), _json(second))
    async with client:
        with pytest.raises(KasiParseError, match="exceeds ceil") as info:
            await client.holiday_month(sol_year=2026, sol_month=9, num_of_rows=2)
    assert info.value.failure_kind == "incomplete"
    assert [call["params"]["pageNo"] for call in session.calls] == [1, 2]


async def test_later_page_without_page_no_is_incomplete() -> None:
    first = _payload({"item": _row(1)}, 2)
    second = _payload({"item": _row(2)}, 2)
    second["response"]["body"].pop("pageNo")
    client, _ = _client(_json(first), _json(second))
    async with client:
        with pytest.raises(KasiParseError, match="no pageNo for page 2") as info:
            await client.holiday_month(sol_year=2026, sol_month=9, num_of_rows=1)
    assert info.value.failure_kind == "incomplete"


async def test_first_page_without_page_no_is_accepted() -> None:
    only = _payload({"item": _row(1)}, 1)
    only["response"]["body"].pop("pageNo")
    client, _ = _client(_json(only))
    async with client:
        holidays = await client.holiday_month(sol_year=2026, sol_month=9)
    assert [item.solar_date for item in holidays] == [date(2026, 9, 1)]


@pytest.mark.parametrize(
    "row",
    [
        {"locdate": "20260928", "isHoliday": "Y"},  # dateName 누락
        {"locdate": "20260928", "dateName": "  ", "isHoliday": "Y"},
        {"locdate": "20260928", "dateName": 1, "isHoliday": "Y"},
        {"locdate": "20260928", "dateName": "휴일"},  # isHoliday 누락
        {"locdate": "20260928", "dateName": "휴일", "isHoliday": "unknown"},
        {"locdate": "20260928", "dateName": "휴일", "isHoliday": True},
        {"locdate": "20260999", "dateName": "휴일", "isHoliday": "Y"},  # 없는 날짜
        {"locdate": "2026-09-28", "dateName": "휴일", "isHoliday": "Y"},
        {"locdate": "２０２６０９２８", "dateName": "휴일", "isHoliday": "Y"},
        {"locdate": True, "dateName": "휴일", "isHoliday": "Y"},
        {"locdate": None, "dateName": "휴일", "isHoliday": "Y"},
        {"locdate": 20261001, "dateName": "휴일", "isHoliday": "Y"},  # 요청 월 밖
    ],
)
async def test_malformed_row_is_parse_error_not_dropped(row: dict[str, Any]) -> None:
    client, _ = _client(_json(_payload({"item": [ROW, row]}, 2)))
    async with client:
        with pytest.raises(KasiParseError) as info:
            await client.holiday_month(sol_year=2026, sol_month=9)
    assert info.value.failure_kind == "parse"
    assert info.value.endpoint == "getRestDeInfo"


@pytest.mark.parametrize("missing", ["dateName", "isHoliday", "locdate"])
async def test_key_missing_from_every_row_is_drift_even_in_warn_mode(missing: str) -> None:
    from kasi.exceptions import KasiSchemaDriftError, KasiSchemaDriftWarning

    row = {key: value for key, value in ROW.items() if key != missing}
    client, _ = _client(_json(_payload({"item": [row]}, 1)))
    async with client:
        with pytest.raises(KasiSchemaDriftError):
            await client.holiday_month(sol_year=2026, sol_month=9)

    # warn 모드는 drift를 경고로만 알리지만, holiday_month의 행 검증이 여전히 그 달을 거부한다.
    session = FakeSession(_json(_payload({"item": [row]}, 1)))
    async with KasiClient(
        "fake-test-key", session=session, retries=0, schema_drift="warn"
    ) as warn_client:
        with pytest.warns(KasiSchemaDriftWarning), pytest.raises(KasiParseError) as info:
            await warn_client.holiday_month(sol_year=2026, sol_month=9)
    assert info.value.failure_kind == "parse"


@pytest.mark.parametrize("total", [1, 2])
async def test_non_object_item_entry_is_parse_error(total: int) -> None:
    client, _ = _client(_json(_payload({"item": [ROW, "junk"]}, total)))
    async with client:
        with pytest.raises(KasiParseError) as info:
            await client.holiday_month(sol_year=2026, sol_month=9)
    assert info.value.failure_kind == "parse"


async def test_non_holiday_rows_are_kept_and_flag_is_case_insensitive() -> None:
    # 키는 모두 있되 dateKind/seq 값이 빈 행(정상 결측). 키 자체를 빼면 schema-drift 검사 대상이다.
    blank = {"dateKind": "", "seq": ""}
    rows = [
        {**blank, "dateName": "어린이날", "isHoliday": "y", "locdate": "20260505"},
        {**blank, "dateName": "기념일", "isHoliday": " N ", "locdate": "20260509"},
    ]
    client, _ = _client(_json(_payload({"item": rows}, 2)))
    async with client:
        holidays = await client.holiday_month(sol_year=2026, sol_month=5)

    assert _summary(holidays) == [
        (date(2026, 5, 5), "어린이날", True),
        (date(2026, 5, 9), "기념일", False),
    ]
    assert holidays[0].seq is None and holidays[0].date_kind is None


async def test_nodata_result_code_needs_explicit_zero_count() -> None:
    nodata = _payload("", None)
    nodata["response"]["header"] = {"resultCode": "03", "resultMsg": "NODATA_ERROR"}
    zero = copy.deepcopy(nodata)
    zero["response"]["body"]["totalCount"] = 0
    client, _ = _client(_json(nodata), _json(zero))
    async with client:
        with pytest.raises(KasiParseError):
            await client.holiday_month(sol_year=2026, sol_month=4)
        assert await client.holiday_month(sol_year=2026, sol_month=4) == ()


@pytest.mark.parametrize("flag", ["unknown", "YES", "1", True, 1])
async def test_special_day_rejects_unknown_is_holiday_value(flag: Any) -> None:
    # holidays()/replay 공통 파서도 Y/N 밖의 값을 None으로 뭉개지 않는다.
    from kasi.models import special_day_from_row
    from kasi.parser import parse_function_response

    row = {**ROW, "isHoliday": flag}
    with pytest.raises(ValueError, match="'Y' or 'N'"):
        special_day_from_row(row)
    with pytest.raises(KasiParseError):
        parse_function_response("holidays", _payload({"item": row}, 1)["response"]["body"])
    client, _ = _client(_json(_payload({"item": row}, 1)))
    async with client:
        with pytest.raises(KasiParseError):
            await client.holidays(sol_year=2026, sol_month=9)


@pytest.mark.parametrize("flag,expected", [("Y", True), ("n", False), (" Y ", True), ("", None)])
async def test_special_day_keeps_y_n_and_empty_value(flag: str, expected: bool | None) -> None:
    from kasi.models import special_day_from_row

    assert special_day_from_row({**ROW, "isHoliday": flag}).is_holiday is expected
    without_flag = {key: value for key, value in ROW.items() if key != "isHoliday"}
    assert special_day_from_row(without_flag).is_holiday is None


@pytest.mark.parametrize("month", [0, 13, "1a"])
async def test_invalid_month_is_rejected_before_request(month: Any) -> None:
    client, session = _client()
    async with client:
        with pytest.raises(ValueError):
            await client.holiday_month(sol_year=2026, sol_month=month)
    assert session.calls == []

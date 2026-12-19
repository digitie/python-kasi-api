"""Adversarial review 회귀 테스트 (보안, HTTP 안정성, 페이지네이션, 파싱 계약)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from email.utils import format_datetime
from typing import Any

import httpx
import pytest

import kasi._http as http_module
from kasi import (
    KasiAuthError,
    KasiClient,
    KasiParseError,
    KasiRequestError,
    KasiSchemaDriftWarning,
    WeekInfo,
)
from kasi._convert import to_day, to_month, to_year, to_yyyymmdd
from kasi._http import MAX_RETRY_AFTER_SECONDS, KasiHttp, _retry_after_seconds
from kasi.catalog import get_api_catalog_entry
from kasi.debug import build_error
from kasi.models import rise_set_from_row, solar_altitude_from_row
from kasi.parser import parse_function_response

from .conftest import FakeResponse, FakeSession


def test_kasi_config_repr_hides_api_key() -> None:
    secret = "SUPER_SECRET_KEY_VALUE_999"
    client = KasiClient(secret, session=FakeSession())

    assert secret not in repr(client.config)
    assert secret not in str(client.config)
    assert client.config.api_key == secret


def test_kasi_auth_error_from_init_and_from_env_sets_metadata(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.delenv("DATA_GO_KR_SERVICE_KEY", raising=False)
    monkeypatch.chdir(tmp_path)

    with pytest.raises(KasiAuthError) as init_exc:
        KasiClient()
    assert init_exc.value.failure_kind == "auth"
    assert init_exc.value.retryable is False

    with pytest.raises(KasiAuthError) as env_exc:
        KasiClient.from_env()
    assert env_exc.value.failure_kind == "auth"
    assert env_exc.value.retryable is False


async def test_parse_payload_redacts_secret_on_non_object_json_and_xml_error() -> None:
    secret = "MY_TOP_SECRET_KEY_ABC"
    json_session = FakeSession(
        FakeResponse([f"leaked {secret}"], text=f'["leaked {secret}"]')
    )
    http = KasiHttp(secret, session=json_session, retries=0)
    with pytest.raises(KasiParseError) as json_exc:
        await http.get("SpcdeInfoService", "getRestDeInfo")
    assert secret not in str(json_exc.value)
    assert secret not in repr(json_exc.value.response)
    assert json_exc.value.response == ["leaked [redacted]"]

    xml_session = FakeSession(FakeResponse(text=f"<broken>{secret}"))
    http_xml = KasiHttp(secret, session=xml_session, retries=0)
    with pytest.raises(KasiParseError) as xml_exc:
        await http_xml.get("SpcdeInfoService", "getRestDeInfo")
    assert secret not in str(xml_exc.value)
    assert xml_exc.value.__cause__ is None


async def test_debug_build_error_scrubs_secrets_in_message_and_traceback() -> None:
    secret = "RAW_SECRET_TOKEN_XYZ"
    try:
        raise RuntimeError(f"boom https://apis.data.go.kr/x?serviceKey={secret}&foo=1")
    except RuntimeError as exc:
        err = build_error(exc, secret=secret)

    assert secret not in err["message"]
    assert secret not in err["traceback"]
    assert "[redacted]" in err["message"]

    # Even without explicit secret, query-string serviceKey is scrubbed.
    try:
        raise RuntimeError("url=https://apis.data.go.kr/x?serviceKey=INLINE_KEY_123&a=1")
    except RuntimeError as exc:
        err_no_secret = build_error(exc)

    assert "INLINE_KEY_123" not in err_no_secret["message"]
    assert "INLINE_KEY_123" not in err_no_secret["traceback"]


@pytest.mark.parametrize(
    "location",
    [
        "http://apis.data.go.kr/B090041/openapi/service/SpcdeInfoService/getRestDeInfo",
        "https://evil.example.invalid/steal?serviceKey=leak",
    ],
)
async def test_httpx_refuses_unsafe_redirect(location: str) -> None:
    calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(302, headers={"location": location})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), follow_redirects=True
    ) as session:
        http = KasiHttp("SECRET_KEY", session=session, retries=0)
        with pytest.raises(KasiRequestError, match="Refused unsafe redirect"):
            await http.get("SpcdeInfoService", "getRestDeInfo")

    assert len(calls) == 1


def test_retry_after_seconds_caps_and_rejects_non_finite_and_parses_http_date() -> None:
    inf_resp = FakeResponse(headers={"Retry-After": "inf"}, status_code=429)
    nan_resp = FakeResponse(headers={"Retry-After": "nan"}, status_code=429)
    huge_resp = FakeResponse(headers={"Retry-After": "86400"}, status_code=429)
    future = datetime.now(timezone.utc) + timedelta(seconds=120)
    date_resp = FakeResponse(headers={"Retry-After": format_datetime(future)}, status_code=429)

    assert _retry_after_seconds(inf_resp) is None
    assert _retry_after_seconds(nan_resp) is None
    assert _retry_after_seconds(huge_resp) == MAX_RETRY_AFTER_SECONDS
    parsed_date = _retry_after_seconds(date_resp)
    assert parsed_date is not None
    assert parsed_date == MAX_RETRY_AFTER_SECONDS


async def test_max_response_bytes_enforced_for_chunked_and_headerless_responses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(http_module, "MAX_RESPONSE_BYTES", 64)

    class ChunkedStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"a" * 40
            yield b"b" * 40

        async def aclose(self) -> None:
            return None

    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=ChunkedStream())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as session:
        http = KasiHttp("KEY", session=session, retries=0)
        with pytest.raises(KasiParseError, match="too large"):
            await http.get("SpcdeInfoService", "getRestDeInfo")

    fake_session = FakeSession(FakeResponse(text="x" * 100))
    http_fake = KasiHttp("KEY", session=fake_session, retries=0)
    with pytest.raises(KasiParseError, match="too large"):
        await http_fake.get("SpcdeInfoService", "getRestDeInfo")


@pytest.mark.parametrize(
    ("service_name", "operation"),
    [
        ("", "getRestDeInfo"),
        ("SpcdeInfoService", ""),
        ("..", "getRestDeInfo"),
        ("SpcdeInfoService", "../other"),
        ("SpcdeInfoService", "getRestDeInfo?foo=1"),
        ("SpcdeInfoService", "getRestDeInfo#frag"),
        ("Spcde Info", "getRestDeInfo"),
    ],
)
async def test_path_segment_validation_rejects_traversal_and_injection(
    service_name: str, operation: str
) -> None:
    http = KasiHttp("KEY", session=FakeSession(), retries=0)
    with pytest.raises(ValueError, match="URL path segment"):
        await http.get(service_name, operation)


async def test_iter_pages_stops_at_total_count_without_extra_request(
    fake_client_factory: Any,
) -> None:
    client, session = fake_client_factory(
        FakeResponse(
            {
                "response": {
                    "header": {"resultCode": "00", "resultMsg": "OK"},
                    "body": {
                        "items": {"item": [{"id": "1"}, {"id": "2"}]},
                        "pageNo": 1,
                        "numOfRows": 2,
                        "totalCount": 3,
                    },
                }
            }
        ),
        FakeResponse(
            {
                "response": {
                    "header": {"resultCode": "00", "resultMsg": "OK"},
                    "body": {
                        "items": {"item": [{"id": "3"}]},
                        "pageNo": 2,
                        "numOfRows": 2,
                        "totalCount": 3,
                    },
                }
            }
        ),
    )

    pages = [
        p
        async for p in client.iter_pages(
            client.raw_endpoint, "S", "O", num_of_rows=2
        )
    ]

    assert len(pages) == 2
    assert len(session.calls) == 2


async def test_iter_pages_stops_if_server_repeats_page_no(fake_client_factory: Any) -> None:
    repeated = {
        "response": {
            "header": {"resultCode": "00", "resultMsg": "OK"},
            "body": {
                "items": {"item": [{"id": "1"}]},
                "pageNo": 1,
                "numOfRows": 1,
                "totalCount": 10,
            },
        }
    }
    client, session = fake_client_factory(
        FakeResponse(repeated),
        FakeResponse(repeated),
        FakeResponse(repeated),
    )

    pages = [p async for p in client.iter_pages(client.raw_endpoint, "S", "O", num_of_rows=1)]

    assert len(pages) == 2
    assert len(session.calls) == 2


async def test_get_page_prefers_server_clamped_num_of_rows(fake_client_factory: Any) -> None:
    client, _session = fake_client_factory(
        FakeResponse(
            {
                "response": {
                    "header": {"resultCode": "00", "resultMsg": "OK"},
                    "body": {
                        "items": {"item": [{"id": "1"}]},
                        "pageNo": 1,
                        "numOfRows": 100,
                        "totalCount": 250,
                    },
                }
            }
        )
    )

    page = await client.raw_endpoint("S", "O", page_no=1, num_of_rows=1000)

    assert page.num_of_rows == 100
    assert page.has_next_page is True


async def test_null_result_code_raises_parse_error_not_none_string() -> None:
    session = FakeSession(
        FakeResponse(
            {
                "response": {
                    "header": {"resultCode": None, "resultMsg": None},
                    "body": {},
                }
            }
        )
    )
    http = KasiHttp("KEY", session=session, retries=0)

    with pytest.raises(KasiParseError, match="resultCode"):
        await http.get("S", "O")


def test_falsy_zero_values_preserved_in_rise_set_and_solar_altitude() -> None:
    rise_set = rise_set_from_row({"longitudeNum": 0.0, "latitudeNum": 0})
    assert rise_set.longitude_num == 0.0
    assert rise_set.latitude_num == 0.0

    altitude = solar_altitude_from_row(
        {
            "longitude_num": 0.0,
            "latitude_num": 0,
            "azimuth_09": 0,
            "altitude_09": 0.0,
            "altitude_meridian": 0,
        }
    )
    assert altitude.longitude_num == 0.0
    assert altitude.latitude_num == 0.0
    assert altitude.azimuth_09 == "0"
    assert altitude.altitude_09 == "0.0"
    assert altitude.altitude_meridian == "0"


def test_week_info_unpadded_month_and_day() -> None:
    info = WeekInfo(year="2026", month="1", day="12", week="월", raw={})
    assert info.locdate == "20260112"
    assert info.date == date(2026, 1, 12)


def test_input_validators_reject_bool_unicode_digits_and_invalid_dates() -> None:
    with pytest.raises(ValueError):
        to_year(True)
    with pytest.raises(ValueError):
        to_month(True)
    with pytest.raises(ValueError):
        to_day(False)
    with pytest.raises(ValueError):
        to_yyyymmdd(True)
    with pytest.raises(ValueError):
        to_year("２０２６")
    with pytest.raises(ValueError):
        to_month("0５")
    with pytest.raises(ValueError):
        to_yyyymmdd("20260231")


def test_replay_parser_matches_live_unverified_row_handling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import kasi.parser as parser_module

    real = parser_module.PARSERS["moon_phase"].row_parser

    def flaky(row: Any) -> Any:
        if row.get("bad"):
            raise ValueError("bad row")
        return real(row)

    spec = parser_module.PARSERS["moon_phase"]
    monkeypatch.setitem(
        parser_module.PARSERS,
        "moon_phase",
        parser_module.ResponseParser(spec.function_name, spec.service_name, spec.endpoint, flaky),
    )

    good = {"solYear": "2026", "solMonth": "12", "solDay": "02", "lunAge": "12.3"}
    body = {"items": {"item": [good, {**good, "bad": True}]}, "totalCount": 2}
    with pytest.warns(KasiSchemaDriftWarning, match="1개를 건너뜀"):
        page = parse_function_response("moon_phase", body)
    assert len(page) == 1


def test_catalog_sundays_matches_client_pagination_contract() -> None:
    entry = get_api_catalog_entry("sundays")
    assert entry.supports_pagination is True
    opt_names = {p.name for p in entry.optional_params}
    assert {"page_no", "num_of_rows"} <= opt_names

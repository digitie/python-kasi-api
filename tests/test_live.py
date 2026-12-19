from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from typing import TypeVar

import pytest

from kasi import KasiAuthError, KasiClient

LIVE_KEY_ENV_NAMES = ("DATA_GO_KR_SERVICE_KEY",)
T = TypeVar("T")


def _live_client() -> KasiClient:
    if os.getenv("KASI_LIVE") != "1":
        pytest.skip("set KASI_LIVE=1 to run live KASI data.go.kr tests")
    try:
        return KasiClient.from_env(timeout=15, retries=1)
    except KasiAuthError as exc:
        names = ", ".join(LIVE_KEY_ENV_NAMES)
        pytest.skip(f"{names} is not set in environment or local .env: {exc}")


async def _call_or_skip_unapproved(call: Callable[[], Awaitable[T]], *, label: str) -> T:
    try:
        return await call()
    except KasiAuthError as exc:
        if exc.status_code == 403 or exc.result_code in {"20", "30", "31", "32"}:
            pytest.skip(f"{label} service not approved for current key (status={exc.status_code})")
        raise


@pytest.mark.live
async def test_live_holidays_from_env_key() -> None:
    async with _live_client() as client:
        page = await client.holidays(sol_year=2026, sol_month=5, num_of_rows=20)

        assert page.total_count is not None
        assert page.raw
        assert all(item.locdate for item in page.items)
        assert any(item.date_name for item in page.items)
        assert "serviceKey" not in page.context.request_params


@pytest.mark.live
async def test_live_holidays_xml_format() -> None:
    async with _live_client() as client:
        page = await client.holidays(
            sol_year=2026, sol_month=5, num_of_rows=20, response_format="xml"
        )

        assert page.total_count is not None
        assert page.items
        assert all(item.locdate for item in page.items)
        assert "serviceKey" not in page.context.request_params


@pytest.mark.live
async def test_live_holiday_month_is_complete_and_strict() -> None:
    async with _live_client() as client:
        may = await client.holiday_month(sol_year=2026, sol_month=5)
        april = await client.holiday_month(sol_year=2026, sol_month=4)

        assert may
        assert all(item.solar_date.year == 2026 and item.solar_date.month == 5 for item in may)
        assert all(item.name for item in may)
        assert april == ()


@pytest.mark.live
async def test_live_iter_pages_holidays() -> None:
    async with _live_client() as client:
        pages = [
            page
            async for page in client.iter_pages(
                client.holidays,
                sol_year=2026,
                num_of_rows=2,
                max_pages=2,
            )
        ]

        assert len(pages) == 2
        assert [p.page_no for p in pages] == [1, 2]
        assert all(len(p.items) <= 2 for p in pages)


@pytest.mark.live
async def test_live_special_days_all_operations() -> None:
    async with _live_client() as client:
        nat = await client.national_holidays(sol_year=2026, sol_month=5, num_of_rows=20)
        anniv = await client.anniversaries(sol_year=2026, sol_month=5, num_of_rows=20)
        terms = await client.solar_terms_24(sol_year=2026, sol_month=5, num_of_rows=20)
        sundry = await client.sundry_days(sol_year=2026, sol_month=5, num_of_rows=20)

        assert nat.items
        assert anniv.items
        assert terms.items
        assert sundry.total_count is not None


@pytest.mark.live
async def test_live_solar_to_lunar() -> None:
    async with _live_client() as client:
        page = await client.solar_to_lunar(sol_year=2026, sol_month=5, sol_day=7)

        assert page.items
        first = page.items[0]
        assert first.sol_year == "2026"
        assert first.sol_month == "05"
        assert first.sol_day == "07"
        assert first.lun_month is not None


@pytest.mark.live
async def test_live_calendar_other_operations() -> None:
    async with _live_client() as client:
        l2s = await client.lunar_to_solar(lun_year=2026, lun_month=3, lun_day=21)
        spec = await client.specific_lunar(
            from_sol_year=2026,
            to_sol_year=2026,
            lun_month=1,
            lun_day=1,
            leap_month=False,
        )
        jd = await client.julian_day(2461168)

        assert l2s.items
        assert spec.items
        assert jd.items


@pytest.mark.live
async def test_live_area_and_location_rise_set() -> None:
    async with _live_client() as client:
        area = await client.area_rise_set(locdate="20260507", location="서울")
        loc = await client.location_rise_set(
            locdate="20260507", longitude=126.98, latitude=37.56, dn_yn="Y"
        )

        assert area.items
        assert area.items[0].location == "서울"
        assert area.items[0].sunrise
        assert area.items[0].sunset
        assert loc.items
        assert loc.items[0].sunrise


@pytest.mark.live
async def test_live_unverified_services_when_approved() -> None:
    async with _live_client() as client:
        page = await _call_or_skip_unapproved(
            lambda: client.area_solar_altitude(locdate="20260507", location="서울"),
            label="SrAltudeInfoService/getAreaSrAltudeInfo",
        )
        assert page.raw


@pytest.mark.live
async def test_live_invalid_key_raises_auth_error_without_secret_leak() -> None:
    if os.getenv("KASI_LIVE") != "1":
        pytest.skip("set KASI_LIVE=1 to run live KASI data.go.kr tests")
    dummy_key = "INVALID_DUMMY_TEST_KEY_FOR_REDACTION_CHECK"
    async with KasiClient(dummy_key, timeout=15, retries=0) as client:
        with pytest.raises(KasiAuthError) as caught:
            await client.holidays(sol_year=2026, sol_month=5)

    assert dummy_key not in str(caught.value)
    assert dummy_key not in repr(caught.value.response)

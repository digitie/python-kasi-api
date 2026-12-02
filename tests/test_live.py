from __future__ import annotations

import os

import pytest

from kasi import KasiAuthError, KasiClient

LIVE_KEY_ENV_NAMES = ("DATA_GO_KR_SERVICE_KEY",)


def _live_client() -> KasiClient:
    if os.getenv("KASI_LIVE") != "1":
        pytest.skip("set KASI_LIVE=1 to run live KASI data.go.kr tests")
    try:
        return KasiClient.from_env(timeout=15, retries=1)
    except KasiAuthError as exc:
        names = ", ".join(LIVE_KEY_ENV_NAMES)
        pytest.skip(f"{names} is not set in environment or local .env: {exc}")


def _async_live_client() -> KasiClient:
    if os.getenv("KASI_LIVE") != "1":
        pytest.skip("set KASI_LIVE=1 to run live KASI data.go.kr tests")
    try:
        return KasiClient.from_env(timeout=15, retries=1)
    except KasiAuthError as exc:
        names = ", ".join(LIVE_KEY_ENV_NAMES)
        pytest.skip(f"{names} is not set in environment or local .env: {exc}")


@pytest.mark.live
async def test_live_holidays_from_env_key() -> None:
    async with _live_client() as client:

        page = (await client.holidays(sol_year=2026, sol_month=5, num_of_rows=20))

        assert page.total_count is not None
        assert page.raw
        assert all(item.locdate for item in page.items)
        assert any(item.date_name for item in page.items)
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
async def test_live_solar_to_lunar() -> None:
    async with _live_client() as client:

        page = (await client.solar_to_lunar(sol_year=2026, sol_month=5, sol_day=7))

        assert page.items
        first = page.items[0]
        assert first.sol_year == "2026"
        assert first.sol_month == "05"
        assert first.sol_day == "07"
        assert first.lun_month is not None


@pytest.mark.live
async def test_live_area_rise_set() -> None:
    async with _live_client() as client:

        page = (await client.area_rise_set(locdate="20260507", location="서울"))

        assert page.items
        first = page.items[0]
        assert first.location == "서울"
        assert first.sunrise
        assert first.sunset


@pytest.mark.live
@pytest.mark.asyncio
async def test_live_async_holidays_from_env_key() -> None:
    async with _async_live_client() as client:
        page = await client.holidays(sol_year=2026, sol_month=5, num_of_rows=20)

    assert page.total_count is not None
    assert page.raw
    assert all(item.locdate for item in page.items)
    assert "serviceKey" not in page.context.request_params

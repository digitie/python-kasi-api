"""한국천문연구원 OpenAPI용 고수준 클라이언트."""

from __future__ import annotations

import os
import warnings
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, TypeVar

from ._convert import (
    dn_yn_value,
    leap_month_value,
    normalize_service_key,
    to_day,
    to_int_or_none,
    to_month,
    to_year,
    to_yyyymmdd,
    total_count_or_none,
    without_none,
)
from ._http import DEFAULT_BASE_URL, KasiHttp, SessionLike, public_request_params
from ._ratelimit import AsyncTokenBucket
from ._schema import (
    SchemaDriftMode,
    check_schema_drift,
    is_verified_operation,
    logger,
    validate_schema_drift_mode,
)
from .debug import DebugRun, build_debug_run
from .exceptions import KasiParseError, KasiSchemaDriftWarning
from .models import (
    AstroEvent,
    Holiday,
    KasiCallContext,
    LunarSolarDate,
    MoonPhase,
    Page,
    RawRecord,
    RiseSet,
    SolarAltitude,
    SpecialDay,
    WeekInfo,
    astro_event_from_row,
    collected_now,
    holiday_from_row,
    lunar_solar_from_row,
    moon_phase_from_row,
    rise_set_from_row,
    solar_altitude_from_row,
    special_day_from_row,
    week_info_from_row,
)

DEFAULT_ENV_NAMES = (
    "DATA_GO_KR_SERVICE_KEY",
)
DEFAULT_DOTENV_NAMES = (".env", ".env.local")

SPCDE_SERVICE = "SpcdeInfoService"
LRSR_CLD_SERVICE = "LrsrCldInfoService"
RISE_SET_SERVICE = "RiseSetInfoService"
SR_ALTITUDE_SERVICE = "SrAltudeInfoService"
LUN_PHASE_SERVICE = "LunPhInfoService"
ASTRO_EVENT_SERVICE = "AstroEventInfoService"
WEEK_INFO_SERVICE = "SolcWeekInfoService_v2"

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class KasiConfig:
    """KASI 클라이언트 실행 설정."""

    api_key: str = field(repr=False)
    base_url: str = DEFAULT_BASE_URL
    service_key_param: str = "serviceKey"
    timeout: float = 10.0
    retries: int = 3
    max_rps: float = 5.0
    response_format: str | None = "json"




class KasiClient:
    """asyncio 환경에서 사용하는 data.go.kr KASI 공공 API 클라이언트."""

    def __init__(
        self,
        service_key: str | None = None,
        *,
        api_key: str | None = None,
        base_url: str = DEFAULT_BASE_URL,
        service_key_param: str = "serviceKey",
        timeout: float = 10.0,
        retries: int = 3,
        max_rps: float = 5.0,
        rate_limiter: AsyncTokenBucket | None = None,
        session: SessionLike | None = None,
        response_format: str | None = "json",
        dotenv_path: str | os.PathLike[str] | None = None,
        schema_drift: SchemaDriftMode = "raise",
    ) -> None:
        key = _explicit_service_key(api_key=api_key, service_key=service_key) or _first_env(
            DEFAULT_ENV_NAMES,
            dotenv_path=dotenv_path,
        )
        if not key:
            names = ", ".join(DEFAULT_ENV_NAMES)
            from .exceptions import KasiAuthError

            raise KasiAuthError(
                f"service_key is required. Set one of: {names}",
                failure_kind="auth",
                retryable=False,
            )
        self.service_key = key
        self.api_key = key
        self.base_url = base_url.rstrip("/")
        self.service_key_param = service_key_param
        self.response_format = response_format
        self.schema_drift: SchemaDriftMode = validate_schema_drift_mode(schema_drift)
        self.config = KasiConfig(
            api_key=key,
            base_url=self.base_url,
            service_key_param=service_key_param,
            timeout=timeout,
            retries=retries,
            max_rps=max_rps,
            response_format=response_format,
        )
        self._http = KasiHttp(
            key,
            base_url=self.base_url,
            service_key_param=service_key_param,
            session=session,
            timeout=timeout,
            retries=retries,
            max_rps=max_rps,
            rate_limiter=rate_limiter,
        )
        self.rate_limiter = self._http._bucket
        self.special_days = SpecialDaysNamespace(self)
        self.calendar = CalendarNamespace(self)
        self.rise_set = RiseSetNamespace(self)
        self.solar_altitude = SolarAltitudeNamespace(self)
        self.closed = False

    async def __aenter__(self) -> KasiClient:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: object | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """내부 httpx.AsyncClient를 닫습니다."""

        await self._http.aclose()
        self.closed = True

    @classmethod
    def from_env(
        cls,
        name: str = "DATA_GO_KR_SERVICE_KEY",
        *,
        api_key: str | None = None,
        service_key: str | None = None,
        fallback_names: tuple[str, ...] = (),
        dotenv_path: str | os.PathLike[str] | None = None,
        **kwargs: Any,
    ) -> KasiClient:
        from .exceptions import KasiAuthError

        resolved_key = _explicit_service_key(
            api_key=api_key,
            service_key=service_key,
        ) or _first_env(
            (name, *fallback_names),
            dotenv_path=dotenv_path,
        )
        if not resolved_key:
            names = ", ".join((name, *fallback_names))
            env_files = ", ".join(DEFAULT_DOTENV_NAMES)
            raise KasiAuthError(
                f"none of these environment variables are set: {names}; "
                f"also checked local {env_files}",
                failure_kind="auth",
                retryable=False,
            )
        return cls(api_key=resolved_key, **kwargs)

    async def request(
        self,
        service_name: str,
        operation: str,
        params: Mapping[str, Any] | None = None,
        *,
        response_format: str | None = None,
    ) -> Mapping[str, Any]:
        """KASI operation을 비동기로 호출하고 정규화된 응답 body를 반환합니다."""

        return await self._http.get(
            service_name,
            operation,
            without_none(dict(params or {})),
            response_format=self._resolve_format(response_format),
        )

    async def raw_endpoint(
        self,
        service_name: str,
        operation: str,
        params: Mapping[str, Any] | None = None,
        *,
        page_no: int | None = 1,
        num_of_rows: int | None = 10,
        response_format: str | None = None,
    ) -> Page[RawRecord]:
        """서비스 operation을 비동기로 호출하고 원본 item mapping을 Page로 반환합니다."""

        request_params = dict(params or {})
        request_params.update(_page_params(page_no=page_no, num_of_rows=num_of_rows))
        return await self._get_page(
            service_name,
            operation,
            request_params,
            lambda row: row,
            response_format=response_format,
            check_drift=False,
        )

    async def holidays(
        self,
        *,
        sol_year: str | int,
        sol_month: str | int | None = None,
        page_no: int | None = 1,
        num_of_rows: int | None = 10,
        response_format: str | None = None,
    ) -> Page[SpecialDay]:
        return await self.special_days.holidays(
            sol_year=sol_year,
            sol_month=sol_month,
            page_no=page_no,
            num_of_rows=num_of_rows,
            response_format=response_format,
        )

    async def holiday_month(
        self,
        *,
        sol_year: str | int,
        sol_month: str | int,
        num_of_rows: int = 50,
        response_format: str | None = None,
    ) -> tuple[Holiday, ...]:
        return await self.special_days.holiday_month(
            sol_year=sol_year,
            sol_month=sol_month,
            num_of_rows=num_of_rows,
            response_format=response_format,
        )

    async def national_holidays(
        self,
        *,
        sol_year: str | int,
        sol_month: str | int | None = None,
        page_no: int | None = 1,
        num_of_rows: int | None = 10,
        response_format: str | None = None,
    ) -> Page[SpecialDay]:
        return await self.special_days.national_holidays(
            sol_year=sol_year,
            sol_month=sol_month,
            page_no=page_no,
            num_of_rows=num_of_rows,
            response_format=response_format,
        )

    async def anniversaries(
        self,
        *,
        sol_year: str | int,
        sol_month: str | int | None = None,
        page_no: int | None = 1,
        num_of_rows: int | None = 10,
        response_format: str | None = None,
    ) -> Page[SpecialDay]:
        return await self.special_days.anniversaries(
            sol_year=sol_year,
            sol_month=sol_month,
            page_no=page_no,
            num_of_rows=num_of_rows,
            response_format=response_format,
        )

    async def solar_terms_24(
        self,
        *,
        sol_year: str | int,
        sol_month: str | int | None = None,
        page_no: int | None = 1,
        num_of_rows: int | None = 10,
        response_format: str | None = None,
    ) -> Page[SpecialDay]:
        return await self.special_days.solar_terms_24(
            sol_year=sol_year,
            sol_month=sol_month,
            page_no=page_no,
            num_of_rows=num_of_rows,
            response_format=response_format,
        )

    async def sundry_days(
        self,
        *,
        sol_year: str | int,
        sol_month: str | int | None = None,
        page_no: int | None = 1,
        num_of_rows: int | None = 10,
        response_format: str | None = None,
    ) -> Page[SpecialDay]:
        return await self.special_days.sundry_days(
            sol_year=sol_year,
            sol_month=sol_month,
            page_no=page_no,
            num_of_rows=num_of_rows,
            response_format=response_format,
        )

    async def solar_to_lunar(
        self,
        *,
        sol_year: str | int,
        sol_month: str | int,
        sol_day: str | int | None = None,
        page_no: int | None = 1,
        num_of_rows: int | None = 10,
        response_format: str | None = None,
    ) -> Page[LunarSolarDate]:
        return await self.calendar.solar_to_lunar(
            sol_year=sol_year,
            sol_month=sol_month,
            sol_day=sol_day,
            page_no=page_no,
            num_of_rows=num_of_rows,
            response_format=response_format,
        )

    async def lunar_to_solar(
        self,
        *,
        lun_year: str | int,
        lun_month: str | int,
        lun_day: str | int | None = None,
        page_no: int | None = 1,
        num_of_rows: int | None = 10,
        response_format: str | None = None,
    ) -> Page[LunarSolarDate]:
        return await self.calendar.lunar_to_solar(
            lun_year=lun_year,
            lun_month=lun_month,
            lun_day=lun_day,
            page_no=page_no,
            num_of_rows=num_of_rows,
            response_format=response_format,
        )

    async def specific_lunar(
        self,
        *,
        from_sol_year: str | int,
        to_sol_year: str | int,
        lun_month: str | int,
        lun_day: str | int,
        leap_month: bool | str,
        page_no: int | None = 1,
        num_of_rows: int | None = 10,
        response_format: str | None = None,
    ) -> Page[LunarSolarDate]:
        return await self.calendar.specific_lunar(
            from_sol_year=from_sol_year,
            to_sol_year=to_sol_year,
            lun_month=lun_month,
            lun_day=lun_day,
            leap_month=leap_month,
            page_no=page_no,
            num_of_rows=num_of_rows,
            response_format=response_format,
        )

    async def julian_day(
        self,
        sol_jd: str | int,
        *,
        response_format: str | None = None,
    ) -> Page[LunarSolarDate]:
        return await self.calendar.julian_day(sol_jd, response_format=response_format)

    async def area_rise_set(
        self,
        *,
        locdate: str | int | date | datetime,
        location: str,
        response_format: str | None = None,
    ) -> Page[RiseSet]:
        return await self.rise_set.area(
            locdate=locdate,
            location=location,
            response_format=response_format,
        )

    async def location_rise_set(
        self,
        *,
        locdate: str | int | date | datetime,
        longitude: str | int | float,
        latitude: str | int | float,
        dn_yn: bool | str | None = None,
        response_format: str | None = None,
    ) -> Page[RiseSet]:
        return await self.rise_set.location(
            locdate=locdate,
            longitude=longitude,
            latitude=latitude,
            dn_yn=dn_yn,
            response_format=response_format,
        )

    async def area_solar_altitude(
        self,
        *,
        locdate: str | int | date | datetime,
        location: str,
        response_format: str | None = None,
    ) -> Page[SolarAltitude]:
        return await self.solar_altitude.area(
            locdate=locdate,
            location=location,
            response_format=response_format,
        )

    async def location_solar_altitude(
        self,
        *,
        locdate: str | int | date | datetime,
        longitude: str | int | float,
        latitude: str | int | float,
        dn_yn: bool | str | None = None,
        response_format: str | None = None,
    ) -> Page[SolarAltitude]:
        return await self.solar_altitude.location(
            locdate=locdate,
            longitude=longitude,
            latitude=latitude,
            dn_yn=dn_yn,
            response_format=response_format,
        )

    async def moon_phase(
        self,
        *,
        sol_year: str | int,
        sol_month: str | int,
        sol_day: str | int | None = None,
        page_no: int | None = 1,
        num_of_rows: int | None = 10,
        response_format: str | None = None,
    ) -> Page[MoonPhase]:
        params = _solar_params(
            sol_year=sol_year,
            sol_month=sol_month,
            sol_day=sol_day,
            page_no=page_no,
            num_of_rows=num_of_rows,
        )
        return await self._get_page(
            LUN_PHASE_SERVICE,
            "getLunPhInfo",
            params,
            moon_phase_from_row,
            response_format=response_format,
        )

    async def astro_events(
        self,
        *,
        sol_year: str | int,
        sol_month: str | int,
        page_no: int | None = 1,
        num_of_rows: int | None = 10,
        response_format: str | None = None,
    ) -> Page[AstroEvent]:
        params: dict[str, Any] = {
            "solYear": to_year(sol_year, field="sol_year"),
            "solMonth": to_month(sol_month, field="sol_month"),
        }
        params.update(_page_params(page_no=page_no, num_of_rows=num_of_rows))
        return await self._get_page(
            ASTRO_EVENT_SERVICE,
            "getAstroEventInfo",
            params,
            astro_event_from_row,
            response_format=response_format,
        )

    async def sundays(
        self,
        *,
        sol_year: str | int,
        sol_month: str | int | None = None,
        page_no: int | None = 1,
        num_of_rows: int | None = 10,
        response_format: str | None = None,
    ) -> Page[WeekInfo]:
        params: dict[str, Any] = {
            "solYear": to_year(sol_year, field="sol_year"),
            "solMonth": to_month(sol_month, field="sol_month"),
        }
        params.update(_page_params(page_no=page_no, num_of_rows=num_of_rows))
        return await self._get_page(
            WEEK_INFO_SERVICE,
            "getWeekInfo_v2",
            params,
            week_info_from_row,
            response_format=response_format,
        )

    async def _get_page(
        self,
        service_name: str,
        operation: str,
        params: Mapping[str, Any],
        parser: Callable[[RawRecord], T],
        *,
        response_format: str | None = None,
        check_drift: bool = True,
    ) -> Page[T]:
        fmt = self._resolve_format(response_format)
        http_result = await self._http.get_result(
            service_name,
            operation,
            params,
            response_format=fmt,
        )
        body = http_result.body
        rows = _extract_items(body, operation, service_name=service_name)
        if check_drift:
            check_schema_drift(
                rows, operation, service_name=service_name, mode=self.schema_drift
            )
        parsed = _parse_rows(rows, parser, operation, service_name=service_name)
        public_params = public_request_params(
            params=params,
            response_format=fmt,
            extra_sensitive_keys=(self.service_key_param,),
        )
        return Page(
            items=parsed,
            page_no=to_int_or_none(body.get("pageNo")) or to_int_or_none(params.get("pageNo")),
            num_of_rows=(
                to_int_or_none(body.get("numOfRows")) or to_int_or_none(params.get("numOfRows"))
            ),
            total_count=total_count_or_none(body.get("totalCount")),
            raw=body,
            context=KasiCallContext(
                service_name=service_name,
                endpoint=operation,
                request_method=_text_or_none(http_result.request.get("method")),
                request_url=_text_or_none(http_result.request.get("url")),
                request_params=public_params,
                response_status_code=to_int_or_none(http_result.response.get("status_code")),
                response_headers=_mapping_or_empty(http_result.response.get("headers")),
                collected_at=collected_now(),
            ),
        )

    def _resolve_format(self, response_format: str | None) -> str | None:
        return self.response_format if response_format is None else response_format

    async def debug(self, function_name: str, /, *args: Any, **kwargs: Any) -> DebugRun:
        """public helper를 실행하고 fixture 저장용 DebugRun을 반환합니다."""

        return (await build_debug_run(self, function_name=function_name, args=args, kwargs=kwargs))


    async def debug_holidays(self, *args: Any, **kwargs: Any) -> DebugRun:
        return (await self.debug("holidays", *args, **kwargs))


    async def debug_national_holidays(self, *args: Any, **kwargs: Any) -> DebugRun:
        return (await self.debug("national_holidays", *args, **kwargs))


    async def debug_anniversaries(self, *args: Any, **kwargs: Any) -> DebugRun:
        return (await self.debug("anniversaries", *args, **kwargs))


    async def debug_solar_terms_24(self, *args: Any, **kwargs: Any) -> DebugRun:
        return (await self.debug("solar_terms_24", *args, **kwargs))


    async def debug_sundry_days(self, *args: Any, **kwargs: Any) -> DebugRun:
        return (await self.debug("sundry_days", *args, **kwargs))


    async def debug_solar_to_lunar(self, *args: Any, **kwargs: Any) -> DebugRun:
        return (await self.debug("solar_to_lunar", *args, **kwargs))


    async def debug_lunar_to_solar(self, *args: Any, **kwargs: Any) -> DebugRun:
        return (await self.debug("lunar_to_solar", *args, **kwargs))


    async def debug_specific_lunar(self, *args: Any, **kwargs: Any) -> DebugRun:
        return (await self.debug("specific_lunar", *args, **kwargs))


    async def debug_julian_day(self, *args: Any, **kwargs: Any) -> DebugRun:
        return (await self.debug("julian_day", *args, **kwargs))


    async def debug_area_rise_set(self, *args: Any, **kwargs: Any) -> DebugRun:
        return (await self.debug("area_rise_set", *args, **kwargs))


    async def debug_location_rise_set(self, *args: Any, **kwargs: Any) -> DebugRun:
        return (await self.debug("location_rise_set", *args, **kwargs))


    async def debug_area_solar_altitude(self, *args: Any, **kwargs: Any) -> DebugRun:
        return (await self.debug("area_solar_altitude", *args, **kwargs))


    async def debug_location_solar_altitude(self, *args: Any, **kwargs: Any) -> DebugRun:
        return (await self.debug("location_solar_altitude", *args, **kwargs))


    async def debug_moon_phase(self, *args: Any, **kwargs: Any) -> DebugRun:
        return (await self.debug("moon_phase", *args, **kwargs))


    async def debug_astro_events(self, *args: Any, **kwargs: Any) -> DebugRun:
        return (await self.debug("astro_events", *args, **kwargs))


    async def debug_sundays(self, *args: Any, **kwargs: Any) -> DebugRun:
        return (await self.debug("sundays", *args, **kwargs))


    async def iter_pages(
        self,
        fetch_page: Callable[..., Awaitable[Page[T]]],
        *args: Any,
        page_no: int = 1,
        num_of_rows: int = 10,
        max_pages: int | None = None,
        max_items: int | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[Page[T]]:
        """응답 pagination metadata를 사용해 Page 반환 메서드를 순회합니다."""

        _page_params(page_no=page_no, num_of_rows=num_of_rows)
        next_page = page_no
        yielded_pages = 0
        yielded_items = 0
        while True:
            page = await fetch_page(
                *args,
                page_no=next_page,
                num_of_rows=num_of_rows,
                **kwargs,
            )
            if not page.items:
                break
            yield page
            yielded_pages += 1
            yielded_items += len(page.items)
            if max_pages is not None and yielded_pages >= max_pages:
                break
            if max_items is not None and yielded_items >= max_items:
                break
            if page.total_count is not None and not page.has_next_page:
                break
            if page.page_no is not None and page.page_no != next_page:
                break
            next_page += 1












@dataclass(frozen=True, slots=True)
class SpecialDaysNamespace:
    _client: KasiClient

    async def anniversaries(
        self,
        *,
        sol_year: str | int,
        sol_month: str | int | None = None,
        page_no: int | None = 1,
        num_of_rows: int | None = 10,
        response_format: str | None = None,
    ) -> Page[SpecialDay]:
        return await self._special_day(
            "getAnniversaryInfo",
            sol_year=sol_year,
            sol_month=sol_month,
            page_no=page_no,
            num_of_rows=num_of_rows,
            response_format=response_format,
        )

    async def holidays(
        self,
        *,
        sol_year: str | int,
        sol_month: str | int | None = None,
        page_no: int | None = 1,
        num_of_rows: int | None = 10,
        response_format: str | None = None,
    ) -> Page[SpecialDay]:
        return await self._special_day(
            "getRestDeInfo",
            sol_year=sol_year,
            sol_month=sol_month,
            page_no=page_no,
            num_of_rows=num_of_rows,
            response_format=response_format,
        )

    async def holiday_month(
        self,
        *,
        sol_year: str | int,
        sol_month: str | int,
        num_of_rows: int = 50,
        response_format: str | None = None,
    ) -> tuple[Holiday, ...]:
        """한 달의 `getRestDeInfo` 공휴일을 빠짐없이 받아 엄격 검증한 결과를 반환합니다.

        `holidays()`는 한 페이지를 관대하게 정규화하지만, 이 메서드는 "이 달의 공휴일은
        정확히 이것뿐"이라고 단정해도 되는 결과만 돌려줍니다. 다음 경우 `KasiParseError`를
        던지며 빈 달로 해석하지 않습니다.

        - `failure_kind="incomplete"`: `totalCount`가 없거나 정수가 아님, 페이지 사이에
          `totalCount`가 달라짐, 응답 `pageNo`가 요청과 다르거나 2페이지부터 없음, 한 페이지가
          `num_of_rows`보다 많은 행을 줌, `ceil(totalCount / num_of_rows)` 페이지를 넘어서야
          할 만큼 행이 모자람, 누적 행 수가 `totalCount`와 다름
        - `failure_kind="parse"`: `items.item`에 객체가 아닌 항목이 섞임, 행의 `locdate`/
          `dateName`/`isHoliday`가 비었거나 형식이 어긋남, 요청 연월 밖의 날짜

        인증·한도·서버 오류는 `holidays()`와 같은 예외(`KasiAuthError` 등)로 전파됩니다.
        `isHoliday == "N"` 행도 그대로 포함하므로 필요하면 소비자가 거릅니다.
        """

        year = to_year(sol_year, field="sol_year")
        month = to_month(sol_month, field="sol_month")
        if month is None:
            raise ValueError("sol_month must be MM")
        holidays: list[Holiday] = []
        expected: int | None = None
        page_no = 1
        while expected is None or len(holidays) < expected:
            params: dict[str, Any] = {"solYear": year, "solMonth": month}
            params.update(_page_params(page_no=page_no, num_of_rows=num_of_rows))
            page: Page[RawRecord] = await self._client._get_page(
                SPCDE_SERVICE,
                "getRestDeInfo",
                params,
                lambda row: row,
                response_format=response_format,
            )
            if page.total_count is None:
                raise _holiday_month_error("totalCount is missing or not an integer", page)
            if expected is None:
                expected = page.total_count
            elif page.total_count != expected:
                raise _holiday_month_error(
                    f"totalCount changed between pages ({expected} -> {page.total_count})",
                    page,
                )
            body_page_no = page.raw.get("pageNo")
            if body_page_no is None and page_no >= 2:
                # 2페이지부터는 서버가 pageNo를 무시했는지 확인할 근거가 있어야 한다.
                raise _holiday_month_error(f"response has no pageNo for page {page_no}", page)
            if body_page_no is not None and to_int_or_none(body_page_no) != page_no:
                raise _holiday_month_error(
                    f"response pageNo {body_page_no!r} != requested {page_no}", page
                )
            if len(page.items) > num_of_rows:
                raise _holiday_month_error(
                    f"page {page_no} returned {len(page.items)} rows (> numOfRows {num_of_rows})",
                    page,
                )
            # 객체가 아닌 item·키가 통째로 빠진 행은 `_get_page`(`_extract_items`·schema-drift
            # 검사)가 이미 KasiParseError로 막는다.
            if not page.items:
                break
            for row in page.items:
                try:
                    holidays.append(holiday_from_row(row, sol_year=year, sol_month=month))
                except ValueError as exc:
                    raise _holiday_month_error(str(exc), page, failure_kind="parse") from exc
            page_no += 1
            if len(holidays) < expected and page_no > -(-expected // num_of_rows):
                # 마지막 페이지까지 받고도 모자라다. 존재하지 않을 페이지는 요청하지 않는다.
                raise _holiday_month_error(
                    f"page {page_no} exceeds ceil(totalCount {expected} / numOfRows "
                    f"{num_of_rows}) with only {len(holidays)} rows received",
                    page,
                )
        if len(holidays) != expected:
            raise _holiday_month_error(
                f"received {len(holidays)} rows but totalCount is {expected}", page
            )
        return tuple(holidays)

    async def national_holidays(
        self,
        *,
        sol_year: str | int,
        sol_month: str | int | None = None,
        page_no: int | None = 1,
        num_of_rows: int | None = 10,
        response_format: str | None = None,
    ) -> Page[SpecialDay]:
        return await self._special_day(
            "getHoliDeInfo",
            sol_year=sol_year,
            sol_month=sol_month,
            page_no=page_no,
            num_of_rows=num_of_rows,
            response_format=response_format,
        )

    async def solar_terms_24(
        self,
        *,
        sol_year: str | int,
        sol_month: str | int | None = None,
        page_no: int | None = 1,
        num_of_rows: int | None = 10,
        response_format: str | None = None,
    ) -> Page[SpecialDay]:
        return await self._special_day(
            "get24DivisionsInfo",
            sol_year=sol_year,
            sol_month=sol_month,
            page_no=page_no,
            num_of_rows=num_of_rows,
            response_format=response_format,
        )

    async def sundry_days(
        self,
        *,
        sol_year: str | int,
        sol_month: str | int | None = None,
        page_no: int | None = 1,
        num_of_rows: int | None = 10,
        response_format: str | None = None,
    ) -> Page[SpecialDay]:
        return await self._special_day(
            "getSundryDayInfo",
            sol_year=sol_year,
            sol_month=sol_month,
            page_no=page_no,
            num_of_rows=num_of_rows,
            response_format=response_format,
        )

    async def _special_day(
        self,
        operation: str,
        *,
        sol_year: str | int,
        sol_month: str | int | None = None,
        page_no: int | None = 1,
        num_of_rows: int | None = 10,
        response_format: str | None = None,
    ) -> Page[SpecialDay]:
        params: dict[str, Any] = {
            "solYear": to_year(sol_year, field="sol_year"),
            "solMonth": to_month(sol_month, field="sol_month"),
        }
        params.update(_page_params(page_no=page_no, num_of_rows=num_of_rows))
        return await self._client._get_page(
            SPCDE_SERVICE,
            operation,
            params,
            special_day_from_row,
            response_format=response_format,
        )


@dataclass(frozen=True, slots=True)
class CalendarNamespace:
    _client: KasiClient

    async def solar_to_lunar(
        self,
        *,
        sol_year: str | int,
        sol_month: str | int,
        sol_day: str | int | None = None,
        page_no: int | None = 1,
        num_of_rows: int | None = 10,
        response_format: str | None = None,
    ) -> Page[LunarSolarDate]:
        return await self._client._get_page(
            LRSR_CLD_SERVICE,
            "getLunCalInfo",
            _solar_params(
                sol_year=sol_year,
                sol_month=sol_month,
                sol_day=sol_day,
                page_no=page_no,
                num_of_rows=num_of_rows,
            ),
            lunar_solar_from_row,
            response_format=response_format,
        )

    async def lunar_to_solar(
        self,
        *,
        lun_year: str | int,
        lun_month: str | int,
        lun_day: str | int | None = None,
        page_no: int | None = 1,
        num_of_rows: int | None = 10,
        response_format: str | None = None,
    ) -> Page[LunarSolarDate]:
        params: dict[str, Any] = {
            "lunYear": to_year(lun_year, field="lun_year"),
            "lunMonth": to_month(lun_month, field="lun_month"),
            "lunDay": to_day(lun_day, field="lun_day"),
        }
        params.update(_page_params(page_no=page_no, num_of_rows=num_of_rows))
        return await self._client._get_page(
            LRSR_CLD_SERVICE,
            "getSolCalInfo",
            params,
            lunar_solar_from_row,
            response_format=response_format,
        )

    async def specific_lunar(
        self,
        *,
        from_sol_year: str | int,
        to_sol_year: str | int,
        lun_month: str | int,
        lun_day: str | int,
        leap_month: bool | str,
        page_no: int | None = 1,
        num_of_rows: int | None = 10,
        response_format: str | None = None,
    ) -> Page[LunarSolarDate]:
        params: dict[str, Any] = {
            "fromSolYear": to_year(from_sol_year, field="from_sol_year"),
            "toSolYear": to_year(to_sol_year, field="to_sol_year"),
            "lunMonth": to_month(lun_month, field="lun_month"),
            "lunDay": to_day(lun_day, field="lun_day"),
            "leapMonth": leap_month_value(leap_month),
        }
        params.update(_page_params(page_no=page_no, num_of_rows=num_of_rows))
        return await self._client._get_page(
            LRSR_CLD_SERVICE,
            "getSpcifyLunCalInfo",
            params,
            lunar_solar_from_row,
            response_format=response_format,
        )

    async def julian_day(
        self,
        sol_jd: str | int,
        *,
        response_format: str | None = None,
    ) -> Page[LunarSolarDate]:
        return await self._client._get_page(
            LRSR_CLD_SERVICE,
            "getJulDayInfo",
            {"solJd": str(sol_jd).strip()},
            lunar_solar_from_row,
            response_format=response_format,
        )


@dataclass(frozen=True, slots=True)
class RiseSetNamespace:
    _client: KasiClient

    async def area(
        self,
        *,
        locdate: str | int | date | datetime,
        location: str,
        response_format: str | None = None,
    ) -> Page[RiseSet]:
        return await self._client._get_page(
            RISE_SET_SERVICE,
            "getAreaRiseSetInfo",
            {"locdate": to_yyyymmdd(locdate, field="locdate"), "location": location},
            rise_set_from_row,
            response_format=response_format,
        )

    async def location(
        self,
        *,
        locdate: str | int | date | datetime,
        longitude: str | int | float,
        latitude: str | int | float,
        dn_yn: bool | str | None = None,
        response_format: str | None = None,
    ) -> Page[RiseSet]:
        return await self._client._get_page(
            RISE_SET_SERVICE,
            "getLCRiseSetInfo",
            {
                "locdate": to_yyyymmdd(locdate, field="locdate"),
                "longitude": longitude,
                "latitude": latitude,
                "dnYn": dn_yn_value(dn_yn, longitude=longitude, latitude=latitude),
            },
            rise_set_from_row,
            response_format=response_format,
        )


@dataclass(frozen=True, slots=True)
class SolarAltitudeNamespace:
    _client: KasiClient

    async def area(
        self,
        *,
        locdate: str | int | date | datetime,
        location: str,
        response_format: str | None = None,
    ) -> Page[SolarAltitude]:
        return await self._client._get_page(
            SR_ALTITUDE_SERVICE,
            "getAreaSrAltudeInfo",
            {"locdate": to_yyyymmdd(locdate, field="locdate"), "location": location},
            solar_altitude_from_row,
            response_format=response_format,
        )

    async def location(
        self,
        *,
        locdate: str | int | date | datetime,
        longitude: str | int | float,
        latitude: str | int | float,
        dn_yn: bool | str | None = None,
        response_format: str | None = None,
    ) -> Page[SolarAltitude]:
        return await self._client._get_page(
            SR_ALTITUDE_SERVICE,
            "getLCSrAltudeInfo",
            {
                "locdate": to_yyyymmdd(locdate, field="locdate"),
                "longitude": longitude,
                "latitude": latitude,
                "dnYn": dn_yn_value(dn_yn, longitude=longitude, latitude=latitude),
            },
            solar_altitude_from_row,
            response_format=response_format,
        )


def _explicit_service_key(
    *,
    api_key: str | None,
    service_key: str | None,
) -> str | None:
    return normalize_service_key(api_key if api_key is not None else service_key)


def _first_env(
    names: tuple[str, ...],
    *,
    dotenv_path: str | os.PathLike[str] | None = None,
) -> str | None:
    for name in names:
        value = normalize_service_key(os.getenv(name))
        if value:
            return value
    dotenv_values = _read_dotenv(dotenv_path)
    for name in names:
        value = normalize_service_key(dotenv_values.get(name))
        if value:
            return value
    return None


def _read_dotenv(dotenv_path: str | os.PathLike[str] | None) -> dict[str, str]:
    paths = (
        (Path(dotenv_path),)
        if dotenv_path is not None
        else tuple(Path.cwd() / name for name in DEFAULT_DOTENV_NAMES)
    )
    values: dict[str, str] = {}
    for path in paths:
        if not path.is_file():
            continue
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            parsed = _parse_dotenv_line(raw_line)
            if parsed is None:
                continue
            key, value = parsed
            values[key] = value
    return values


def _parse_dotenv_line(line: str) -> tuple[str, str] | None:
    text = line.strip()
    if not text or text.startswith("#") or "=" not in text:
        return None
    key, value = text.split("=", 1)
    key = key.strip()
    if key.startswith("export "):
        key = key[7:].strip()
    if not key:
        return None
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        value = value[1:-1]
    return key, value


def _page_params(*, page_no: int | None, num_of_rows: int | None) -> dict[str, int]:
    if isinstance(page_no, bool) or (page_no is not None and page_no < 1):
        raise ValueError("page_no must be >= 1")
    if isinstance(num_of_rows, bool) or (num_of_rows is not None and num_of_rows < 1):
        raise ValueError("num_of_rows must be >= 1")
    params: dict[str, int] = {}
    if page_no is not None:
        params["pageNo"] = page_no
    if num_of_rows is not None:
        params["numOfRows"] = num_of_rows
    return params


def _solar_params(
    *,
    sol_year: str | int,
    sol_month: str | int,
    sol_day: str | int | None,
    page_no: int | None,
    num_of_rows: int | None,
) -> dict[str, Any]:
    params: dict[str, Any] = {
        "solYear": to_year(sol_year, field="sol_year"),
        "solMonth": to_month(sol_month, field="sol_month"),
        "solDay": to_day(sol_day, field="sol_day"),
    }
    params.update(_page_params(page_no=page_no, num_of_rows=num_of_rows))
    return params


def _extract_items(
    body: Mapping[str, Any],
    endpoint: str,
    *,
    service_name: str | None = None,
) -> tuple[RawRecord, ...]:
    items = body.get("items")
    if items in (None, "", []):
        return ()
    item_data: Any
    if isinstance(items, Mapping):
        item_data = items.get("item")
    else:
        item_data = items
    if item_data in (None, "", []):
        return ()
    if isinstance(item_data, Mapping):
        return (item_data,)
    # 객체가 아닌 행이 섞이면 조용히 걸러 내지 않고 실패한다.
    if isinstance(item_data, list) and all(isinstance(item, Mapping) for item in item_data):
        return tuple(item_data)
    raise KasiParseError(
        f"{endpoint}: response.body.items.item was not an object or list",
        endpoint=endpoint,
        service_name=service_name,
        failure_kind="parse",
        response=body,
    )


def _parse_rows(
    rows: tuple[RawRecord, ...],
    parser: Callable[[RawRecord], T],
    operation: str,
    *,
    service_name: str | None,
) -> tuple[T, ...]:
    """행을 파싱한다. 검증된 operation은 한 행이라도 실패하면 실패한다.

    live 표본으로 확인하지 못한(미검증) operation은 파서가 원천 형식을 모를 수 있으므로
    예전처럼 못 읽는 행을 버리고 경고·로그를 남긴다. 모든 행이 실패하면 그때는 실패다.
    """

    strict = is_verified_operation(operation)
    parsed: list[T] = []
    first_error: Exception | None = None
    for row in rows:
        try:
            parsed.append(parser(row))
        except (TypeError, ValueError) as exc:
            if strict:
                raise KasiParseError(
                    f"{operation}: failed to parse item: {exc}",
                    service_name=service_name,
                    endpoint=operation,
                    failure_kind="parse",
                    response=rows,
                ) from exc
            first_error = first_error or exc
    if rows and not parsed:
        raise KasiParseError(
            f"{operation}: failed to parse item: {first_error}",
            service_name=service_name,
            endpoint=operation,
            failure_kind="parse",
            response=rows,
        ) from first_error
    if len(parsed) != len(rows):
        message = f"KASI {operation}: 파싱하지 못한 행 {len(rows) - len(parsed)}개를 건너뜀(미검증)"
        logger.warning(message)
        warnings.warn(message, KasiSchemaDriftWarning, stacklevel=4)
    return tuple(parsed)


def _holiday_month_error(
    message: str,
    page: Page[RawRecord],
    *,
    failure_kind: str = "incomplete",
) -> KasiParseError:
    return KasiParseError(
        f"getRestDeInfo: {message}",
        service_name=SPCDE_SERVICE,
        endpoint="getRestDeInfo",
        failure_kind=failure_kind,
        response=page.raw,
        params=dict(page.context.request_params),
    )


def _text_or_none(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _mapping_or_empty(value: Any) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    return {}

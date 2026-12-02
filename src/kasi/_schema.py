"""원천 응답 형식 변경(schema drift) 감지 표와 검사 헬퍼.

row parser(``models.*_from_row``)는 ``row.get(key)``로 읽고 값이 없으면 ``None``을
넣는다. 원천이 필드 이름을 바꾸면 오류 없이 모든 행이 ``None``이 되므로,
operation마다 "모델 필드 → 원천 alias" 표를 두고 응답(페이지) 단위로 검사한다.

- 값이 빈 것(``""``, null)은 정상 결측이다. 키 자체가 없을 때만 본다.
- 일부 행에서만 없는 것은 희소 필드로 정상이다. 행이 1개 이상인데 모든 행에서
  alias가 하나도 없을 때만 형식 변경으로 본다.
- 알려진 alias 밖의 새 키는 실패 사유가 아니다. 실패할 때 메시지에만 싣는다.

근거: 2026-12-02 live 응답 표본(tests/data/live_samples_2026-12-02.json)으로 확인한
operation은 "검증", 이 저장소의 키로 403이라 표본이 없는 operation은 "미검증"이다.
미검증 operation은 파서 alias를 그대로 기대값으로 둔다.
"""

from __future__ import annotations

import warnings
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from .exceptions import KasiSchemaDriftError, KasiSchemaDriftWarning

SchemaDriftMode = Literal["raise", "warn"]
SCHEMA_DRIFT_MODES: tuple[SchemaDriftMode, ...] = ("raise", "warn")

FieldAliases = Mapping[str, tuple[str, ...]]

_MAX_UNEXPECTED_KEYS = 10


@dataclass(frozen=True)
class EndpointSchema:
    """operation 하나의 필드 표.

    ``expected``는 원천이 늘 보내는 필드(검사 대상), ``optional``은 파서가 읽지만
    원천이 통째로 안 보낼 수 있는 필드(검사 제외, 알려진 키로만 쓴다).
    """

    expected: FieldAliases
    optional: FieldAliases = field(default_factory=dict)

    def known_keys(self) -> frozenset[str]:
        keys: set[str] = set()
        for aliases in (*self.expected.values(), *self.optional.values()):
            keys.update(aliases)
        return frozenset(keys)


def validate_schema_drift_mode(mode: str) -> SchemaDriftMode:
    if mode == "raise":
        return "raise"
    if mode == "warn":
        return "warn"
    raise ValueError(f"schema_drift must be one of {SCHEMA_DRIFT_MODES}, got {mode!r}")


def find_missing_fields(
    rows: Iterable[Mapping[str, Any]],
    expected: FieldAliases,
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """모든 행에서 alias 키가 하나도 없는 필드를 반환한다(행이 없으면 빈 tuple)."""

    present: set[str] = set()
    seen_row = False
    for row in rows:
        seen_row = True
        present.update(str(key) for key in row)
    if not seen_row:
        return ()
    return tuple(
        (name, aliases)
        for name, aliases in expected.items()
        if not any(alias in present for alias in aliases)
    )


def check_schema_drift(
    rows: Iterable[Mapping[str, Any]],
    operation: str,
    *,
    service_name: str | None = None,
    mode: SchemaDriftMode = "raise",
) -> None:
    """응답 행 묶음에서 형식 변경을 찾으면 예외(기본) 또는 경고를 낸다.

    표에 없는 operation(raw 호출)은 검사하지 않는다.
    """

    schema = ENDPOINT_SCHEMAS.get(operation)
    if schema is None:
        return
    materialized = list(rows)
    missing = find_missing_fields(materialized, schema.expected)
    if not missing:
        return
    unexpected = sorted({str(key) for row in materialized for key in row} - schema.known_keys())
    error = KasiSchemaDriftError(
        operation,
        missing,
        tuple(unexpected[:_MAX_UNEXPECTED_KEYS]),
        service_name=service_name,
    )
    if mode == "warn":
        warnings.warn(str(error), KasiSchemaDriftWarning, stacklevel=3)
        return
    raise error


# 특일 5종은 같은 parser(special_day_from_row)를 쓴다. 검증: 5종 모두 같은 5개 키.
_SPECIAL_DAY = EndpointSchema(
    expected={
        "locdate": ("locdate",),
        "seq": ("seq",),
        "date_kind": ("dateKind",),
        "is_holiday": ("isHoliday",),
        "date_name": ("dateName",),
    },
)
# 음양력 4종은 같은 parser(lunar_solar_from_row)를 쓴다. 검증: 4종 모두 같은 14개 키.
_LUNAR_SOLAR = EndpointSchema(
    expected={
        "sol_year": ("solYear",),
        "sol_month": ("solMonth",),
        "sol_day": ("solDay",),
        "sol_week": ("solWeek",),
        "sol_leapyear": ("solLeapyear",),
        "sol_jd": ("solJd",),
        "lun_year": ("lunYear",),
        "lun_month": ("lunMonth",),
        "lun_day": ("lunDay",),
        "lun_leapmonth": ("lunLeapmonth",),
        "lun_nday": ("lunNday",),
        "lun_secha": ("lunSecha",),
        "lun_wolgeon": ("lunWolgeon",),
        "lun_iljin": ("lunIljin",),
    },
)
# 검증: 지역·위치 출몰시각.
_RISE_SET = EndpointSchema(
    expected={
        "locdate": ("locdate",),
        "location": ("location", "locatiaon"),
        "longitude": ("longitude",),
        "latitude": ("latitude",),
        "longitude_num": ("longitudeNum", "longitude_num"),
        "latitude_num": ("latitudeNum", "latitude_num"),
        "sunrise": ("sunrise",),
        "suntransit": ("suntransit",),
        "sunset": ("sunset",),
        "moonrise": ("moonrise",),
        "moontransit": ("moontransit",),
        "moonset": ("moonset",),
        "civilm": ("civilm",),
        "civile": ("civile",),
        "nautm": ("nautm",),
        "naute": ("naute",),
        "astm": ("astm",),
        "aste": ("aste",),
    },
)
# 미검증: 태양 고도.
_SOLAR_ALTITUDE = EndpointSchema(
    expected={
        "locdate": ("locdate",),
        "location": ("location",),
        "longitude": ("longitude",),
        "latitude": ("latitude",),
        "azimuth_09": ("azimuth_09", "azimuth09"),
        "altitude_09": ("altitude_09", "altitude09"),
        "azimuth_12": ("azimuth_12", "azimuth12"),
        "altitude_12": ("altitude_12", "altitude12"),
        "azimuth_15": ("azimuth_15", "azimuth15"),
        "altitude_15": ("altitude_15", "altitude15"),
        "azimuth_18": ("azimuth_18", "azimuth18"),
        "altitude_18": ("altitude_18", "altitude18"),
        "altitude_meridian": ("altitude_meridian", "altitudeMeridian"),
    },
    optional={
        "longitude_num": ("longitude_num", "longitudeNum"),
        "latitude_num": ("latitude_num", "latitudeNum"),
    },
)

ENDPOINT_SCHEMAS: dict[str, EndpointSchema] = {
    "getRestDeInfo": _SPECIAL_DAY,
    "getHoliDeInfo": _SPECIAL_DAY,
    "getAnniversaryInfo": _SPECIAL_DAY,
    "get24DivisionsInfo": EndpointSchema(
        expected=_SPECIAL_DAY.expected,
        # 절입 시각 kst는 모델이 아직 읽지 않는다(raw에 보존).
        optional={"raw.kst": ("kst",)},
    ),
    "getSundryDayInfo": _SPECIAL_DAY,
    "getLunCalInfo": _LUNAR_SOLAR,
    "getSolCalInfo": _LUNAR_SOLAR,
    "getSpcifyLunCalInfo": _LUNAR_SOLAR,
    "getJulDayInfo": _LUNAR_SOLAR,
    "getAreaRiseSetInfo": _RISE_SET,
    "getLCRiseSetInfo": _RISE_SET,
    "getAreaSrAltudeInfo": _SOLAR_ALTITUDE,
    "getLCSrAltudeInfo": _SOLAR_ALTITUDE,
    # 미검증: 월령.
    "getLunPhInfo": EndpointSchema(
        expected={
            "sol_year": ("solYear",),
            "sol_month": ("solMonth",),
            "sol_day": ("solDay",),
            "lun_age": ("lunAge",),
        },
    ),
    # 미검증: 천문현상. 비고(remarks)는 비어 있거나 없을 수 있다.
    "getAstroEventInfo": EndpointSchema(
        expected={
            "locdate": ("locdate",),
            "astro_title": ("astroTitle",),
            "astro_event": ("astroEvent",),
        },
        optional={
            "seq": ("seq",),
            "astro_time": ("astroTime",),
            "remarks": ("remarks",),
        },
    ),
    # 미검증: 요일 정보.
    "getWeekInfo_v2": EndpointSchema(
        expected={
            "year": ("yyyy", "year"),
            "month": ("mm", "month"),
            "day": ("dd", "day"),
            "week": ("week",),
        },
    ),
}

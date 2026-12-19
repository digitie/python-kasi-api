"""KASI API 요청 파라미터와 응답 값을 변환하는 작은 helper."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def normalize_service_key(value: Any) -> str | None:
    """복사/붙여넣기로 섞인 공백 문자를 제거한 서비스 키를 반환합니다."""

    if value is None:
        return None
    text = str(value).replace("\\r", "").replace("\\n", "").replace("\\t", "")
    normalized = "".join(text.split())
    return normalized or None


def strip_or_none(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def to_int_or_none(value: Any) -> int | None:
    text = strip_or_none(value)
    if text is None:
        return None
    try:
        return int(float(text))
    except (ValueError, OverflowError):
        return None


def total_count_or_none(value: Any) -> int | None:
    """응답 총건수는 보정하지 않는다. 누락·비정수·음수는 미확인으로 남긴다."""
    if type(value) is int:
        return value if 0 <= value <= 2**63 - 1 else None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > 19 or not text.isascii() or not text.isdecimal():
        return None
    try:
        count = int(text)
        return count if count <= 2**63 - 1 else None
    except ValueError:
        return None


def to_float_or_none(value: Any) -> float | None:
    text = strip_or_none(value)
    if text is None:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def to_bool_yn(value: Any) -> bool | None:
    """`Y`/`N`(대소문자·앞뒤 공백 무시)을 bool로 바꾼다.

    값이 없거나 빈 문자열이면 정상 결측으로 `None`이다. 그 밖의 값(`"unknown"`, `True`,
    `1` 등)은 원천 형식이 바뀐 것이므로 `None`으로 뭉개지 않고 `ValueError`를 던진다.
    """

    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"expected 'Y' or 'N' (got {value!r})")
    upper = value.strip().upper()
    if not upper:
        return None
    if upper == "Y":
        return True
    if upper == "N":
        return False
    raise ValueError(f"expected 'Y' or 'N' (got {value!r})")


def without_none(params: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in params.items() if value is not None}


def _seoul_timezone() -> tzinfo:
    try:
        return ZoneInfo("Asia/Seoul")
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=9))


def to_yyyymmdd(value: str | int | date | datetime, *, field: str = "date") -> str:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be YYYYMMDD")
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(_seoul_timezone())
        return value.strftime("%Y%m%d")
    if isinstance(value, date):
        return value.strftime("%Y%m%d")
    text = str(value).strip()
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        text = text.replace("-", "")
    if len(text) != 8 or not text.isascii() or not text.isdecimal():
        raise ValueError(f"{field} must be YYYYMMDD")
    try:
        date(int(text[:4]), int(text[4:6]), int(text[6:8]))
    except ValueError as exc:
        raise ValueError(f"{field} must be a valid calendar date YYYYMMDD") from exc
    return text


def to_year(value: str | int, *, field: str = "year") -> str:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be a 4-digit year")
    text = str(value).strip()
    if len(text) != 4 or not text.isascii() or not text.isdecimal():
        raise ValueError(f"{field} must be a 4-digit year")
    return text


def to_month(value: str | int | None, *, field: str = "month") -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field} must be MM")
    if isinstance(value, int):
        text = f"{value:02d}"
    else:
        text = str(value).strip()
        if len(text) == 1 and text.isascii() and text.isdecimal():
            text = f"0{text}"
    if len(text) != 2 or not text.isascii() or not text.isdecimal() or not 1 <= int(text) <= 12:
        raise ValueError(f"{field} must be MM")
    return text


def to_day(value: str | int | None, *, field: str = "day") -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field} must be DD")
    if isinstance(value, int):
        text = f"{value:02d}"
    else:
        text = str(value).strip()
        if len(text) == 1 and text.isascii() and text.isdecimal():
            text = f"0{text}"
    if len(text) != 2 or not text.isascii() or not text.isdecimal() or not 1 <= int(text) <= 31:
        raise ValueError(f"{field} must be DD")
    return text


def leap_month_value(value: bool | str) -> str:
    if isinstance(value, bool):
        return "윤" if value else "평"
    text = str(value).strip()
    if text in {"평", "윤"}:
        return text
    upper = text.upper()
    if upper in {"N", "NORMAL", "FALSE", "0"}:
        return "평"
    if upper in {"Y", "LEAP", "TRUE", "1"}:
        return "윤"
    raise ValueError("leap_month must be bool, '평', or '윤'")


def _decimal_degrees_flag(value: str | int | float) -> bool | None:
    if isinstance(value, float):
        return True
    if isinstance(value, int):
        return None
    return "." in str(value)


def dn_yn_value(
    dn_yn: bool | str | None,
    *,
    longitude: str | int | float,
    latitude: str | int | float,
) -> str:
    if dn_yn is None:
        lon_decimal = _decimal_degrees_flag(longitude)
        lat_decimal = _decimal_degrees_flag(latitude)
        if lon_decimal is None or lat_decimal is None or lon_decimal != lat_decimal:
            raise ValueError(
                "dn_yn must be specified explicitly for whole-number longitude/latitude "
                "(the decimal-degree vs degree-minute format cannot be inferred)"
            )
        return "Y" if lon_decimal else "N"
    if isinstance(dn_yn, bool):
        return "Y" if dn_yn else "N"
    upper = str(dn_yn).strip().upper()
    if upper in {"Y", "N"}:
        return upper
    raise ValueError("dn_yn must be 'Y', 'N', True, or False")


def sanitize_request_params(
    params: Mapping[str, Any],
    *,
    extra_sensitive_keys: Iterable[str] = (),
) -> dict[str, Any]:
    """모델 context에 노출해도 안전한 요청 파라미터를 반환합니다."""

    sensitive_keys = {"servicekey"} | {
        str(key).replace("_", "").lower() for key in extra_sensitive_keys
    }
    return {
        key: value
        for key, value in without_none(params).items()
        if str(key).replace("_", "").lower() not in sensitive_keys
    }

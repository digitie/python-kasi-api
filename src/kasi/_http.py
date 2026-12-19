"""KASI data.go.kr API의 httpx 기반 비동기 transport와 응답 envelope 처리."""

from __future__ import annotations

import asyncio
import inspect
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Protocol, cast
from urllib.parse import quote, urlsplit
from xml.etree import ElementTree

import httpx

from ._convert import normalize_service_key, sanitize_request_params, without_none
from ._httpx import send_after_token
from ._ratelimit import AsyncTokenBucket
from .exceptions import (
    KasiAuthError,
    KasiError,
    KasiParseError,
    KasiRateLimitError,
    KasiRequestError,
    KasiServerError,
)

DEFAULT_BASE_URL = "https://apis.data.go.kr/B090041/openapi/service"
DEFAULT_USER_AGENT = "python-kasi-api/0.1 (+https://github.com/digitie/python-kasi-api)"
TRANSIENT_STATUSES = {429, 500, 502, 503, 504}
ALLOWED_BASE_URL_HOSTS = {"apis.data.go.kr"}
MAX_RESPONSE_BYTES = 10 * 1024 * 1024
MAX_RETRY_AFTER_SECONDS = 60.0


@dataclass(frozen=True, slots=True)
class KasiHttpResult:
    """정규화된 응답 body와 디버그용 HTTP metadata."""

    body: Mapping[str, Any]
    request: dict[str, Any]
    response: dict[str, Any]




class ResponseLike(Protocol):
    status_code: int
    text: str

    def json(self) -> Any: ...


class SessionLike(Protocol):
    async def get(
        self,
        url: str,
        *,
        params: Mapping[str, Any],
        timeout: float,
    ) -> ResponseLike: ...


def _validate_base_url(base_url: str) -> str:
    normalized = base_url.rstrip("/")
    parsed = urlsplit(normalized)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_BASE_URL_HOSTS:
        raise ValueError(
            f"base_url must be https://{next(iter(ALLOWED_BASE_URL_HOSTS))} (got {base_url!r})"
        )
    return normalized


def _validate_path_segment(value: str, *, field: str) -> str:
    segment = value.strip("/")
    if (
        not segment
        or segment in {".", ".."}
        or any(ch in segment for ch in ("/", "\\", "?", "#", "%"))
        or any(ch.isspace() or ord(ch) < 32 for ch in segment)
    ):
        raise ValueError(f"{field} must be a single valid URL path segment (got {value!r})")
    return segment


def _validate_redirect_request(request: httpx.Request) -> None:
    if request.url.scheme != "https" or request.url.host not in ALLOWED_BASE_URL_HOSTS:
        raise KasiRequestError(
            f"Refused unsafe redirect to {request.url.scheme}://{request.url.host}",
            failure_kind="request",
            retryable=False,
        )


def build_session(timeout: float = 10.0) -> SessionLike:
    """KASI 호출에 사용할 기본 httpx.AsyncClient를 만듭니다."""

    return cast(
        SessionLike,
        httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=True,
            headers={
                "User-Agent": DEFAULT_USER_AGENT,
                "Accept": "application/json, application/xml;q=0.9, text/xml;q=0.9, */*;q=0.8",
            },
        ),
    )


class KasiHttp:
    """KASI 서비스를 호출하는 비동기 data.go.kr transport."""

    def __init__(
        self,
        service_key: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        service_key_param: str = "serviceKey",
        session: SessionLike | None = None,
        timeout: float = 10.0,
        retries: int = 3,
        max_rps: float = 5.0,
        rate_limiter: AsyncTokenBucket | None = None,
    ) -> None:
        normalized_key = normalize_service_key(service_key)
        if not normalized_key:
            raise KasiAuthError("service_key is required", failure_kind="auth")
        if not service_key_param:
            raise ValueError("service_key_param must not be empty")
        self.service_key = normalized_key
        self.base_url = _validate_base_url(base_url)
        self.service_key_param = service_key_param
        self._bucket = rate_limiter if rate_limiter is not None else AsyncTokenBucket(max_rps)
        if session is not None and not inspect.iscoroutinefunction(session.get):
            raise TypeError("session.get must be async")
        self.session = session if session is not None else build_session(timeout=timeout)
        self._closed = False
        self._owns_session = session is None
        self.timeout = timeout
        self.retries = max(0, retries)

    async def __aenter__(self) -> KasiHttp:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: object | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        close = getattr(self.session, "aclose", None)
        if self._owns_session and callable(close):
            await close()
        self._closed = True

    async def get(
        self,
        service_name: str,
        operation: str,
        params: Mapping[str, Any] | None = None,
        *,
        response_format: str | None = "json",
    ) -> Mapping[str, Any]:
        """KASI operation을 호출하고 정규화된 body만 반환합니다."""

        return (
            await self.get_result(
                service_name,
                operation,
                params,
                response_format=response_format,
            )
        ).body

    async def get_result(
        self,
        service_name: str,
        operation: str,
        params: Mapping[str, Any] | None = None,
        *,
        response_format: str | None = "json",
    ) -> KasiHttpResult:
        """KASI operation을 호출하고 replay fixture에 필요한 metadata를 함께 반환합니다."""

        if self._closed:
            raise RuntimeError("KasiClient is closed")
        service_path = _validate_path_segment(service_name, field="service_name")
        operation_path = _validate_path_segment(operation, field="operation")
        endpoint = f"{service_path}/{operation_path}"
        url = f"{self.base_url}/{endpoint}"
        request_params = kasi_request_params(
            service_key=self.service_key,
            service_key_param=self.service_key_param,
            params=params,
            response_format=response_format,
        )
        public_params = sanitize_request_params(
            request_params, extra_sensitive_keys={self.service_key_param}
        )
        response = await self._request_with_retry(
            url,
            request_params=without_none(request_params),
            service_name=service_path,
            endpoint=operation_path,
            service_key=self.service_key,
            public_params=public_params,
        )
        _check_response_size(
            response,
            service_name=service_path,
            endpoint=operation_path,
            params=public_params,
        )
        _raise_for_status(
            response,
            service_name=service_path,
            endpoint=operation_path,
            service_key=self.service_key,
            params=public_params,
        )
        try:
            payload = _parse_payload(
                response,
                service_name=service_path,
                endpoint=operation_path,
                service_key=self.service_key,
                params=public_params,
            )
            body = _extract_body(
                payload,
                service_name=service_path,
                endpoint=operation_path,
                status_code=response.status_code,
                params=public_params,
            )
        except KasiError as exc:
            # 원문으로 분류한 뒤 외부에 반환할 오류 메시지와 본문만 마스킹한다.
            exc.args = (_redact_secret(str(exc), self.service_key),)
            exc.response = _redact_response(exc.response, self.service_key)
            raise
        return KasiHttpResult(
            body=body,
            request={
                "method": "GET",
                "url": url,
                "query": public_params,
            },
            response={
                "status_code": response.status_code,
                "headers": _response_headers(response),
                "body": body,
            },
        )

    async def _request_with_retry(
        self,
        url: str,
        *,
        request_params: Mapping[str, Any],
        service_name: str,
        endpoint: str,
        service_key: str,
        public_params: dict[str, Any],
    ) -> ResponseLike:
        for attempt in range(self.retries + 1):
            await self._bucket.acquire()
            try:
                if isinstance(self.session, httpx.AsyncClient):
                    request = self.session.build_request(
                        "GET", url, params=request_params, timeout=self.timeout
                    )
                    streamed = await send_after_token(
                        self.session,
                        request,
                        self._bucket,
                        stream=True,
                        validate_redirect=_validate_redirect_request,
                    )
                    if int(streamed.status_code) in TRANSIENT_STATUSES and attempt < self.retries:
                        delay = _retry_delay_seconds(streamed, attempt)
                        await streamed.aclose()
                        await asyncio.sleep(delay)
                        continue
                    return await _read_httpx_response_bounded(
                        streamed,
                        service_name=service_name,
                        endpoint=endpoint,
                        params=public_params,
                    )
                response = await self.session.get(
                    url, params=request_params, timeout=self.timeout
                )
            except httpx.TimeoutException:
                if attempt < self.retries:
                    await asyncio.sleep(_backoff_seconds(attempt))
                    continue
                raise KasiRequestError(
                    "KASI request timed out",
                    service_name=service_name,
                    endpoint=endpoint,
                    failure_kind="timeout",
                    retryable=True,
                    params=public_params,
                ) from None
            except httpx.ConnectError:
                if attempt < self.retries:
                    await asyncio.sleep(_backoff_seconds(attempt))
                    continue
                raise KasiRequestError(
                    "KASI request failed to connect",
                    service_name=service_name,
                    endpoint=endpoint,
                    failure_kind="network",
                    retryable=True,
                    params=public_params,
                ) from None
            except httpx.HTTPError as exc:
                if attempt < self.retries:
                    await asyncio.sleep(_backoff_seconds(attempt))
                    continue
                raise KasiRequestError(
                    f"KASI request failed: {_redact_secret(str(exc), service_key)}",
                    service_name=service_name,
                    endpoint=endpoint,
                    failure_kind="network",
                    retryable=True,
                    params=public_params,
                ) from None

            if int(response.status_code) in TRANSIENT_STATUSES and attempt < self.retries:
                await asyncio.sleep(_retry_delay_seconds(response, attempt))
                continue
            return response
        raise AssertionError("unreachable")




def kasi_request_params(
    *,
    service_key: str,
    service_key_param: str = "serviceKey",
    params: Mapping[str, Any] | None = None,
    response_format: str | None = "json",
) -> dict[str, Any]:
    normalized_key = normalize_service_key(service_key)
    if not normalized_key:
        raise KasiAuthError("service_key is required", failure_kind="auth")
    request_params: dict[str, Any] = {service_key_param: normalized_key}
    if response_format:
        fmt = response_format.lower()
        if fmt not in {"json", "xml"}:
            raise ValueError("response_format must be 'json', 'xml', or None")
        request_params["_type"] = fmt
    if params:
        request_params.update(dict(params))
    return request_params


def public_request_params(
    *,
    params: Mapping[str, Any] | None = None,
    response_format: str | None = "json",
    extra_sensitive_keys: Iterable[str] = (),
) -> dict[str, Any]:
    request_params: dict[str, Any] = {}
    if response_format:
        request_params["_type"] = response_format.lower()
    if params:
        request_params.update(dict(params))
    return sanitize_request_params(request_params, extra_sensitive_keys=extra_sensitive_keys)


def _raise_for_status(
    response: ResponseLike,
    *,
    service_name: str,
    endpoint: str,
    service_key: str,
    params: dict[str, Any],
) -> None:
    status = int(response.status_code)
    if status < 400:
        return
    text = _redact_secret(response.text, service_key)[:300]
    if status in {401, 403}:
        raise KasiAuthError(
            f"HTTP {status}: {text}",
            status_code=status,
            service_name=service_name,
            endpoint=endpoint,
            failure_kind="auth",
            retryable=False,
            params=params,
        )
    if status == 429:
        raise KasiRateLimitError(
            f"HTTP {status}: {text}",
            status_code=status,
            service_name=service_name,
            endpoint=endpoint,
            failure_kind="rate_limit",
            retryable=True,
            params=params,
        )
    if 400 <= status < 500:
        raise KasiRequestError(
            f"HTTP {status}: {text}",
            status_code=status,
            service_name=service_name,
            endpoint=endpoint,
            failure_kind="request",
            retryable=False,
            params=params,
        )
    if 500 <= status < 600:
        raise KasiServerError(
            f"HTTP {status}: {text}",
            status_code=status,
            service_name=service_name,
            endpoint=endpoint,
            failure_kind="server",
            retryable=True,
            params=params,
        )


def _parse_payload(
    response: ResponseLike,
    *,
    service_name: str,
    endpoint: str,
    service_key: str,
    params: dict[str, Any],
) -> Mapping[str, Any]:
    text = response.text.strip()
    if text.startswith("{") or text.startswith("["):
        try:
            payload = response.json()
        except ValueError as exc:
            raise KasiParseError(
                f"KASI JSON response could not be parsed: {_redact_secret(str(exc), service_key)}",
                status_code=response.status_code,
                service_name=service_name,
                endpoint=endpoint,
                failure_kind="parse",
                retryable=False,
                params=params,
            ) from None
        if not isinstance(payload, Mapping):
            raise KasiParseError(
                "KASI JSON root was not an object",
                status_code=response.status_code,
                service_name=service_name,
                endpoint=endpoint,
                failure_kind="parse",
                retryable=False,
                response=payload,
                params=params,
            )
        return payload

    if text.startswith("<"):
        return _parse_xml_payload(
            text,
            status_code=response.status_code,
            service_name=service_name,
            endpoint=endpoint,
            service_key=service_key,
            params=params,
        )

    try:
        payload = response.json()
    except ValueError:
        raise KasiParseError(
            f"KASI response was neither JSON nor XML: {_redact_secret(text[:200], service_key)}",
            status_code=response.status_code,
            service_name=service_name,
            endpoint=endpoint,
            failure_kind="parse",
            retryable=False,
            params=params,
        ) from None
    if not isinstance(payload, Mapping):
        raise KasiParseError(
            "KASI JSON root was not an object",
            status_code=response.status_code,
            service_name=service_name,
            endpoint=endpoint,
            failure_kind="parse",
            retryable=False,
            response=payload,
            params=params,
        )
    return payload


def _parse_xml_payload(
    text: str,
    *,
    status_code: int,
    service_name: str,
    endpoint: str,
    service_key: str = "",
    params: dict[str, Any],
) -> Mapping[str, Any]:
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as exc:
        raise KasiParseError(
            f"KASI XML response could not be parsed: {_redact_secret(str(exc), service_key)}",
            status_code=status_code,
            service_name=service_name,
            endpoint=endpoint,
            failure_kind="parse",
            retryable=False,
            params=params,
        ) from None
    tag = _local_name(root.tag)
    return {tag: _element_to_obj(root)}


def _element_to_obj(element: ElementTree.Element) -> Any:
    children = list(element)
    text = (element.text or "").strip()
    if not children:
        return text
    result: dict[str, Any] = {}
    for child in children:
        tag = _local_name(child.tag)
        value = _element_to_obj(child)
        if tag in result:
            current = result[tag]
            if isinstance(current, list):
                current.append(value)
            else:
                result[tag] = [current, value]
        else:
            result[tag] = value
    return result


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _response_headers(response: ResponseLike | httpx.Response) -> dict[str, str]:
    headers = getattr(response, "headers", {})
    if not isinstance(headers, Mapping):
        return {}
    return {str(key): str(value) for key, value in headers.items()}


async def _read_httpx_response_bounded(
    response: httpx.Response,
    *,
    service_name: str,
    endpoint: str,
    params: dict[str, Any],
) -> httpx.Response:
    try:
        _check_content_length(
            response,
            service_name=service_name,
            endpoint=endpoint,
            params=params,
        )
        chunks: list[bytes] = []
        total = 0
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total > MAX_RESPONSE_BYTES:
                raise KasiParseError(
                    f"KASI response too large (>{MAX_RESPONSE_BYTES} bytes)",
                    status_code=response.status_code,
                    service_name=service_name,
                    endpoint=endpoint,
                    failure_kind="parse",
                    retryable=False,
                    params=params,
                )
            chunks.append(chunk)
        buffered = httpx.Response(
            status_code=response.status_code,
            headers=response.headers,
            content=b"".join(chunks),
            request=response.request,
        )
        buffered.history = list(response.history)
        return buffered
    finally:
        await response.aclose()


def _check_content_length(
    response: ResponseLike | httpx.Response,
    *,
    service_name: str,
    endpoint: str,
    params: dict[str, Any],
) -> None:
    headers = _response_headers(response)
    content_length = next(
        (value for key, value in headers.items() if key.lower() == "content-length"), None
    )
    if content_length is None:
        return
    try:
        length = int(content_length)
    except ValueError:
        return
    if length > MAX_RESPONSE_BYTES:
        raise KasiParseError(
            f"KASI response too large ({length} bytes)",
            status_code=response.status_code,
            service_name=service_name,
            endpoint=endpoint,
            failure_kind="parse",
            retryable=False,
            params=params,
        )


def _check_response_size(
    response: ResponseLike,
    *,
    service_name: str,
    endpoint: str,
    params: dict[str, Any],
) -> None:
    _check_content_length(
        response,
        service_name=service_name,
        endpoint=endpoint,
        params=params,
    )
    raw_content = getattr(response, "content", None)
    if isinstance(raw_content, (bytes, bytearray)):
        actual_size = len(raw_content)
    else:
        actual_size = len(response.text.encode("utf-8"))
    if actual_size > MAX_RESPONSE_BYTES:
        raise KasiParseError(
            f"KASI response too large ({actual_size} bytes)",
            status_code=response.status_code,
            service_name=service_name,
            endpoint=endpoint,
            failure_kind="parse",
            retryable=False,
            params=params,
        )


def _extract_body(
    payload: Mapping[str, Any],
    *,
    service_name: str,
    endpoint: str,
    status_code: int,
    params: dict[str, Any],
) -> Mapping[str, Any]:
    if "OpenAPI_ServiceResponse" in payload:
        _raise_openapi_service_error(
            payload["OpenAPI_ServiceResponse"],
            service_name=service_name,
            endpoint=endpoint,
            params=params,
        )

    try:
        response = payload["response"]
        header = response["header"]
    except (KeyError, TypeError) as exc:
        raise KasiParseError(
            "KASI response did not contain response.header",
            status_code=status_code,
            service_name=service_name,
            endpoint=endpoint,
            failure_kind="parse",
            response=payload,
            params=params,
        ) from exc
    if not isinstance(response, Mapping) or not isinstance(header, Mapping):
        raise KasiParseError(
            "KASI response/header was not an object",
            status_code=status_code,
            service_name=service_name,
            endpoint=endpoint,
            failure_kind="parse",
            response=payload,
            params=params,
        )

    raw_code = header.get("resultCode")
    code = "" if raw_code is None else str(raw_code).strip()
    raw_message = header.get("resultMsg")
    message = "" if raw_message is None else str(raw_message).strip()
    body = response.get("body", {})
    if not code:
        raise KasiParseError(
            "KASI response.header did not contain resultCode",
            status_code=status_code,
            service_name=service_name,
            endpoint=endpoint,
            failure_kind="parse",
            response=payload,
            params=params,
        )
    if code in {"00", "0000", "0", "NORMAL_CODE"}:
        if isinstance(body, Mapping):
            return body
        raise KasiParseError(
            "KASI response.body was not an object",
            status_code=status_code,
            service_name=service_name,
            endpoint=endpoint,
            failure_kind="parse",
            response=payload,
            params=params,
        )
    if code == "03":
        return body if isinstance(body, Mapping) else {}
    _raise_result_code(
        code,
        message,
        service_name=service_name,
        endpoint=endpoint,
        response=payload,
        params=params,
    )
    raise AssertionError("unreachable")


def _raise_openapi_service_error(
    data: Any,
    *,
    service_name: str,
    endpoint: str,
    params: dict[str, Any],
) -> None:
    if not isinstance(data, Mapping):
        raise KasiParseError(
            "OpenAPI_ServiceResponse was not an object",
            service_name=service_name,
            endpoint=endpoint,
            failure_kind="parse",
            response=data,
            params=params,
        )
    header = data.get("cmmMsgHeader", data)
    if not isinstance(header, Mapping):
        raise KasiParseError(
            "OpenAPI_ServiceResponse header was not an object",
            service_name=service_name,
            endpoint=endpoint,
            failure_kind="parse",
            response=data,
            params=params,
        )
    raw_code = header.get("returnReasonCode")
    code = "" if raw_code is None else str(raw_code).strip()
    message = str(
        header.get("returnAuthMsg")
        or header.get("errMsg")
        or header.get("resultMsg")
        or "KASI service error"
    )
    _raise_result_code(
        code,
        message,
        service_name=service_name,
        endpoint=endpoint,
        response=data,
        params=params,
    )


def _raise_result_code(
    code: str,
    message: str,
    *,
    service_name: str,
    endpoint: str,
    response: Any | None,
    params: dict[str, Any],
) -> None:
    text = f"KASI API returned {code}: {message}" if code else message
    upper = text.upper()
    kwargs: dict[str, Any] = {
        "result_code": code or None,
        "service_name": service_name,
        "endpoint": endpoint,
        "response": response,
        "params": params,
    }
    if code in {"20", "21", "30", "31", "32", "33"} or "SERVICE_KEY" in upper:
        raise KasiAuthError(text, failure_kind="auth", retryable=False, **kwargs)
    if code == "22" or "LIMIT" in upper or "TRAFFIC" in upper or "QUOTA" in upper:
        raise KasiRateLimitError(text, failure_kind="rate_limit", retryable=True, **kwargs)
    if code in {"01", "02", "04", "05", "99"} or code.startswith("5"):
        raise KasiServerError(text, failure_kind="server", retryable=True, **kwargs)
    raise KasiRequestError(text, failure_kind="request", retryable=False, **kwargs)


def _backoff_seconds(attempt: int) -> float:
    return float(min(0.3 * (2**attempt), 8.0))


def _retry_delay_seconds(response: ResponseLike, attempt: int) -> float:
    if int(response.status_code) == 429:
        retry_after = _retry_after_seconds(response)
        if retry_after is not None:
            return retry_after
    return _backoff_seconds(attempt)


def _retry_after_seconds(response: ResponseLike) -> float | None:
    headers = getattr(response, "headers", {})
    if not isinstance(headers, Mapping):
        return None
    value = next((v for k, v in headers.items() if str(k).lower() == "retry-after"), None)
    if value is None:
        return None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        try:
            retry_at = parsedate_to_datetime(str(value).strip())
        except (TypeError, ValueError):
            return None
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=timezone.utc)
        seconds = (retry_at - datetime.now(timezone.utc)).total_seconds()
    if not math.isfinite(seconds):
        return None
    return min(max(0.0, seconds), MAX_RETRY_AFTER_SECONDS)




def _redact_response(value: Any, secret: str) -> Any:
    if isinstance(value, str):
        return _redact_secret(value, secret)
    if isinstance(value, Mapping):
        return {_redact_secret(str(key), secret): _redact_response(item, secret)
                for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_response(item, secret) for item in value]
    return value


def _redact_secret(text: str, secret: str | None) -> str:
    if not secret:
        return text
    redacted = text.replace(secret, "[redacted]")
    encoded = quote(secret, safe="")
    if encoded != secret:
        redacted = redacted.replace(encoded, "[redacted]")
    return redacted

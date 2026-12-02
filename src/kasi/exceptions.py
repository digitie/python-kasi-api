"""kasi 예외 계층."""

from __future__ import annotations

from typing import Any


class KasiError(Exception):
    """모든 kasi 예외의 기반 클래스."""

    def __init__(
        self,
        message: str = "",
        *,
        status_code: int | None = None,
        result_code: str | None = None,
        service_name: str | None = None,
        endpoint: str | None = None,
        failure_kind: str | None = None,
        retryable: bool | None = None,
        response: Any | None = None,
        params: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.result_code = result_code
        self.service_name = service_name
        self.endpoint = endpoint
        self.failure_kind = failure_kind
        self.retryable = retryable
        self.response = response
        self.params = params

    @property
    def metadata(self) -> dict[str, Any]:
        """비어 있지 않은 구조화 오류 metadata를 반환합니다."""

        values: dict[str, Any | None] = {
            "status_code": self.status_code,
            "result_code": self.result_code,
            "service_name": self.service_name,
            "endpoint": self.endpoint,
            "failure_kind": self.failure_kind,
            "retryable": self.retryable,
            "params": self.params,
        }
        return {key: value for key, value in values.items() if value is not None}


class KasiAuthError(KasiError):
    """data.go.kr 서비스 키가 없거나, 잘못됐거나, 승인되지 않았을 때 발생합니다."""


class KasiRateLimitError(KasiError):
    """data.go.kr 할당량 또는 트래픽 제한을 초과했을 때 발생합니다."""


class KasiRequestError(KasiError):
    """API가 잘못된 요청을 거부했을 때 발생합니다."""


class KasiServerError(KasiError):
    """상위 서비스의 서버 측 실패에 대해 발생합니다."""


class KasiParseError(KasiError):
    """KASI 응답을 기대한 형태로 파싱할 수 없을 때 발생합니다."""


class KasiNoDataError(KasiError):
    """strict helper에서 데이터 없음 응답을 실패로 취급할 때 발생합니다."""


class KasiSchemaDriftError(KasiParseError):
    """원천이 보내던 필드가 응답의 모든 행에서 통째로 사라졌을 때 발생합니다(형식 변경).

    값이 빈 것(``""``/null)은 정상 결측이고, 키 자체가 한 행에도 없을 때만 형식
    변경으로 본다. 메시지·속성에는 키 이름만 담고 값은 담지 않는다(``response``도
    비워 둔다). 재시도해도 같은 결과이므로 ``retryable=False``다.
    """

    def __init__(
        self,
        endpoint: str,
        missing_fields: tuple[tuple[str, tuple[str, ...]], ...],
        unexpected_keys: tuple[str, ...] = (),
        *,
        service_name: str | None = None,
        unverified_fields: tuple[str, ...] = (),
    ) -> None:
        missing = ", ".join(
            f"{field}({'|'.join(aliases)})" + ("[미검증]" if field in unverified_fields else "")
            for field, aliases in missing_fields
        )
        message = f"KASI {endpoint} 응답 형식 변경 의심: 모든 행에 키 없음 — {missing}"
        if unexpected_keys:
            message += f"; 처음 보는 키: {', '.join(unexpected_keys)}"
        super().__init__(
            message,
            service_name=service_name,
            endpoint=endpoint,
            failure_kind="parse",
            retryable=False,
        )
        self.missing_fields = missing_fields
        self.unexpected_keys = unexpected_keys
        #: live 표본으로 확인하지 못한 필드(표가 틀렸을 수 있음). 이것만 사라지면 경고다.
        self.unverified_fields = unverified_fields


class KasiSchemaDriftWarning(UserWarning):
    """``schema_drift="warn"``일 때 형식 변경을 예외 대신 경고로 알립니다."""

"""Exception hierarchy for the ingestion module.

The hierarchy lets the orchestrator distinguish between:

* fatal problems that must stop the run (configuration, authentication, authorization),
* budget/quota exhaustion that should stop the run but preserve resumable work,
* per-game problems that should be recorded while the run continues.
"""

from __future__ import annotations


class IngestionError(Exception):
    """Base class for all ingestion errors."""


class ConfigurationError(IngestionError):
    """Configuration is missing or invalid. Fatal."""


class ApiError(IngestionError):
    """An error returned by, or while talking to, the BBS API."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        endpoint: str | None = None,
        request_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.endpoint = endpoint
        self.request_id = request_id


class ApiBadRequestError(ApiError):
    """HTTP 400. The request itself is wrong; never retried."""


class ApiAuthenticationError(ApiError):
    """HTTP 401. Credentials are missing or invalid. Fatal for the run."""


class ApiForbiddenError(ApiError):
    """HTTP 403. The key is not permitted to access the resource. Fatal for the run."""


class ApiNotFoundError(ApiError):
    """HTTP 404. The resource does not exist (yet). Recorded; not retried immediately."""


class ApiClientError(ApiError):
    """Any other non-retryable HTTP status."""


class ApiResponseError(ApiError):
    """The response could not be parsed or does not have the expected envelope."""


class RetryableApiError(ApiError):
    """Transient failure (timeouts, 408, 429, 5xx). Used internally by the retry loop."""

    def __init__(self, message: str, *, retry_after: float | None = None, **kwargs: object) -> None:
        super().__init__(message, **kwargs)  # type: ignore[arg-type]
        self.retry_after = retry_after


class ApiRetryExhaustedError(ApiError):
    """A transient failure persisted after all configured retries."""


class QuotaExhaustedError(ApiError):
    """The server reported an exhausted quota (or demanded an excessive wait).

    The run stops making requests; pending work is preserved for the next execution.
    """


class BudgetExhaustedError(IngestionError):
    """The application-level daily request budget has been consumed."""


class PaginationError(IngestionError):
    """Discovery pagination behaved unexpectedly; discovery cannot be declared complete."""


class GameNotFoundError(IngestionError):
    """A requested game could not be located in stored metadata or discovery."""


class StorageError(IngestionError):
    """A storage write/read failed or an immutable object failed an integrity check."""


class MetadataError(IngestionError):
    """The metadata store is in an unexpected state."""


class ConcurrentRunError(IngestionError):
    """Another ingestion run currently holds the run lock."""


FATAL_API_ERRORS: tuple[type[ApiError], ...] = (ApiAuthenticationError, ApiForbiddenError)
BUDGET_ERRORS: tuple[type[Exception], ...] = (BudgetExhaustedError, QuotaExhaustedError)

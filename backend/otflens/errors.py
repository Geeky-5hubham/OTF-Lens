"""Centralized exception hierarchy. Every error carries an actionable hint and a stable code."""

from __future__ import annotations


class OtfLensError(Exception):
    status_code = 500
    code = "internal_error"

    def __init__(self, message: str, *, hint: str | None = None, details: dict | None = None):
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.details = details or {}


class ValidationFailed(OtfLensError):
    status_code = 422
    code = "validation_failed"


class NotFound(OtfLensError):
    status_code = 404
    code = "not_found"


class Conflict(OtfLensError):
    status_code = 409
    code = "conflict"


class AuthenticationFailed(OtfLensError):
    status_code = 401
    code = "authentication_failed"


class PermissionDenied(OtfLensError):
    status_code = 403
    code = "permission_denied"


class RateLimited(OtfLensError):
    status_code = 429
    code = "rate_limited"


class PathNotAuthorized(PermissionDenied):
    code = "path_not_authorized"


class SsrfBlocked(PermissionDenied):
    code = "endpoint_blocked"


class SizeLimitExceeded(OtfLensError):
    status_code = 413
    code = "size_limit_exceeded"


class StorageError(OtfLensError):
    status_code = 502
    code = "storage_error"


class StorageAuthError(StorageError):
    code = "storage_auth_failed"


class StoragePermissionError(StorageError):
    code = "storage_permission_denied"


class ObjectMissing(StorageError):
    status_code = 404
    code = "object_missing"


class CatalogError(OtfLensError):
    status_code = 502
    code = "catalog_error"


class CatalogAuthError(CatalogError):
    code = "catalog_auth_failed"


class MetadataError(OtfLensError):
    status_code = 422
    code = "metadata_error"


class UnsupportedFeature(OtfLensError):
    status_code = 422
    code = "unsupported_feature"


class MalformedFile(OtfLensError):
    status_code = 422
    code = "malformed_file"


class JobCancelled(OtfLensError):
    status_code = 499
    code = "job_cancelled"

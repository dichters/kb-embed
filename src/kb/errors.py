"""Error types shared by CLI / MCP / Web API."""

from __future__ import annotations


class KBError(Exception):
    """Base error with a machine-readable code."""

    code = "KB_ERROR"

    def __init__(self, message: str, code: str | None = None):
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message}


class KBValidationError(KBError):
    code = "INVALID"


class UnsupportedFileError(KBValidationError):
    code = "UNSUPPORTED_FILE"


class NotFoundError(KBError):
    code = "NOT_FOUND"


class StateError(KBError):
    """Operation not allowed in the current KB state (e.g. querying a non-ready KB)."""

    code = "KB_NOT_READY"


class ExtractionError(KBError):
    code = "EXTRACTION_FAILED"


class EmbeddingError(KBError):
    code = "EMBEDDING_FAILED"

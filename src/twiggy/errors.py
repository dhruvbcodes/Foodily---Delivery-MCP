class TwiggyError(Exception):
    """A domain error with a stable machine-readable code.

    The same codes surface in the REST API (as JSON) and in MCP tool errors, so agents
    can react to them (e.g. ALLERGEN_CONFLICT -> suggest an alternative).
    """

    status_code = 400

    def __init__(self, code: str, message: str, status_code: int | None = None, **details):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details
        if status_code is not None:
            self.status_code = status_code

    def to_dict(self) -> dict:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                **({"details": self.details} if self.details else {}),
            }
        }


class NotFound(TwiggyError):
    status_code = 404


class Unauthorized(TwiggyError):
    status_code = 401


class Conflict(TwiggyError):
    status_code = 409

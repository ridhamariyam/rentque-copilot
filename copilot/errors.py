"""Domain errors that tools raise and the agent relays to the user.

Each one carries a message written for the model to pass on to staff, so a
refused or ambiguous request turns into a clear answer, not a stack trace.
"""

from __future__ import annotations


class CopilotError(Exception):
    """Base class: an expected, user-explainable failure."""

    kind: str = "error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class ForbiddenError(CopilotError):
    """The signed-in user is not allowed to see what they asked for."""

    kind = "forbidden"


class NotFoundError(CopilotError):
    """A named branch/item does not exist in this business."""

    kind = "not_found"


class AmbiguousError(CopilotError):
    """A name matched more than one thing; the user must pick one."""

    kind = "ambiguous"

    def __init__(self, message: str, options: list[str]) -> None:
        super().__init__(message)
        self.options = options


class InvalidRequestError(CopilotError):
    """The arguments do not make sense (e.g. a return date before the pickup date)."""

    kind = "invalid_request"

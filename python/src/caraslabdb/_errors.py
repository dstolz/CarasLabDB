"""Errors and warnings of the CarasLabDB Python client.

Every error this client raises by itself is a CarasLabDBError whose
`identifier` is the name the MATLAB class uses for the same condition
("eventNotFound" for MATLAB's CarasLabDB:eventNotFound), so a script written
against one client reads the same in the other. An error the *database*
raises (a constraint, a trigger, a missing privilege) is not wrapped: it
reaches the caller as the psycopg error, with the database's own message.
"""

from __future__ import annotations

import sys
import warnings


class CarasLabDBError(Exception):
    """An error raised by this client before or instead of a database error.

    identifier: the condition, e.g. "eventNotFound", "invalidValue",
    "idConflict" (the part after "CarasLabDB:" of the MATLAB identifier).
    """

    def __init__(self, identifier: str, message: str):
        super().__init__(message)
        self.identifier = identifier

    def __str__(self) -> str:
        return f"CarasLabDB:{self.identifier}: {super().__str__()}"


class CarasLabDBWarning(UserWarning):
    """A warning of this client. `identifier` names the condition."""

    def __init__(self, identifier: str, message: str):
        super().__init__(f"CarasLabDB:{identifier}: {message}")
        self.identifier = identifier


def warn(identifier: str, message: str) -> None:
    """Issue a CarasLabDBWarning attributed to the code that called the client."""
    level = 2
    frame = sys._getframe(1)
    while frame is not None and frame.f_globals.get("__name__", "").startswith(__package__ + "."):
        frame = frame.f_back
        level += 1
    warnings.warn(CarasLabDBWarning(identifier, message), stacklevel=level)

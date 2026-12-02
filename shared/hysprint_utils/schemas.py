"""
schemas.py
Shared Pydantic base models used across HySPRINT apps.
App-specific models live in each app's data_manager.py and inherit from these.
"""

from collections.abc import Mapping
from typing import Annotated

from pydantic import BaseModel, BeforeValidator


def coerce_to_list(value):
    """Before-validator for an array field (a spectrum, a time axis): None stays None, a list
    stays as it is, any other iterable (numpy array, tuple) becomes a list.

    Anything else raises ValueError, which pydantic turns into a ValidationError, so the app
    skips that row and logs it (#299). A str, bytes or mapping is refused as well: list() of
    it would give characters or keys, not numbers. (The per-app copies called list() and let
    its TypeError through, which pydantic does not catch: one bad entry stopped the load.)
    """
    if value is None or isinstance(value, list):
        return value
    if isinstance(value, (str, bytes, Mapping)):
        raise ValueError(f"expected a list of numbers, got {type(value).__name__}")
    try:
        return list(value)
    except TypeError as exc:
        raise ValueError(f"expected a list of numbers, got {type(value).__name__}") from exc


# An optional array of floats, coerced with coerce_to_list: `wavelength: FloatList = None`
FloatList = Annotated[list[float] | None, BeforeValidator(coerce_to_list)]


class SampleMeta(BaseModel):
    """Metadata common to every sample across all measurement types."""

    sample_id: str
    variation: str = ""
    name: str = ""


class BatchInfo(BaseModel):
    """Basic batch identity fields."""

    lab_id: str
    upload_id: str | None = None

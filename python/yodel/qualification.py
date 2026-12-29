"""Read deployment evidence published by an independent review service."""

from dataclasses import dataclass
from pathlib import Path
import re

from . import Data, decode, digest
from .runner import utcnow, moment


@dataclass(frozen=True)
class Registry:
    """The publisher owns this mount. Neither application nor worker may write it."""

    directory: Path

    def __call__(self, pin: str, control: Data) -> bool:
        key = digest(control)
        if not re.fullmatch("[0-9a-f]{64}", pin):
            return False
        try:
            row = decode((self.directory / pin / (key + ".json")).read_bytes())
            return bool(
                isinstance(row, dict)
                and row.get("pin") == pin
                and row.get("control") == key
                and row.get("passed") is True
                and re.fullmatch("[0-9a-f]{64}", row["report"])
                and moment(row["issued"]) <= utcnow() < moment(row["expires"])
            )
        except (ValueError, TypeError, KeyError, OSError):
            return False

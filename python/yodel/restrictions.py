"""Restrictions come from the deployment owner, outside the goal directory."""

from dataclasses import dataclass

from . import Data, digest


@dataclass(frozen=True)
class Restrictions:
    """Pin the complete set of files together with the trusted package schema."""

    files: dict[str, str]
    pin: str

    def checked(self, found: Data) -> dict[str, str]:
        files = self.files.copy()
        if not files or self.pin != digest([found["exports"], files]):
            raise ValueError("RESTRICTIONS_MISMATCH")
        for key, source in files.items():
            if not key or not isinstance(source, str) or not source.strip():
                raise ValueError("RESTRICTIONS_MISSING")
            if key == found["file"] or key in found.get("includes", {}):
                raise ValueError("RESTRICTION_FILE")
        return files

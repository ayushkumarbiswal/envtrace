from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class EnvRead:
    """One place where code reads an environment variable."""

    name: str  # literal name, or a pattern such as "*_API_KEY" when built at run time
    file: str
    line: int
    scope: str  # enclosing Class.function, or "<module>"
    how: str  # getenv | environ.get | environ[] | setdefault | in | helper | candidate
    has_default: bool = False
    cast: str | None = None  # int | float | bool when the code converts the value
    is_pattern: bool = False
    dynamic: bool = False  # name could not be resolved at all
    branch: bool = False  # read inside an if/match/except branch: only needed on that path

    @property
    def required(self) -> bool:
        return not self.has_default and self.how not in {"in", "candidate"}

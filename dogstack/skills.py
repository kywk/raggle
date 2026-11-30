"""Resolve immutable Dogstack skills from the IDs in a Corgi assignment."""

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class SkillPin:
    skill_id: str
    content_digest: str


@dataclass(frozen=True)
class SkillRelease:
    name: str
    version: int
    instructions: str

    def __post_init__(self) -> None:
        if type(self.version) is not int or self.version < 1:
            raise ValueError("skill version must be a positive integer")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", self.skill_id):
            raise ValueError("skill release must have a valid Corgi ID")
        if not self.instructions.strip():
            raise ValueError("skill instructions must be nonempty")

    @property
    def skill_id(self) -> str:
        return f"{self.name}.v{self.version}"

    @property
    def pin(self) -> SkillPin:
        digest = hashlib.sha256(self.instructions.encode("utf-8")).hexdigest()
        return SkillPin(self.skill_id, f"sha256:{digest}")


class SkillCatalog:
    """Local artifacts available to the product and its Worker."""

    def __init__(self, releases: Iterable[SkillRelease]):
        self._releases: dict[str, SkillRelease] = {}
        for release in releases:
            if release.skill_id in self._releases:
                raise ValueError("skill release IDs must be unique")
            self._releases[release.skill_id] = release

    def assigned(
        self, name: str, skill_ids: Iterable[str], *, expected: SkillPin | None = None
    ) -> SkillRelease:
        """Load the exact applied version and optionally verify the persisted pin."""
        candidates = [skill_id for skill_id in skill_ids if skill_id.rpartition(".v")[0] == name]
        if len(candidates) != 1 or candidates[0] not in self._releases:
            raise ValueError("assignment must select exactly one installed version of the skill")
        release = self._releases[candidates[0]]
        if expected is not None and release.pin != expected:
            raise ValueError("assigned skill does not match the persisted release pin")
        return release

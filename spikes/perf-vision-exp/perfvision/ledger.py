from __future__ import annotations

from dataclasses import dataclass

from .facts import detail_facts, overview_facts
from .model import Recording


@dataclass(frozen=True)
class LedgerCheck:
    scope: str
    ok: bool
    missing: tuple[str, ...]
    extra: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "scope": self.scope,
            "ok": self.ok,
            "missing": list(self.missing),
            "extra": list(self.extra),
        }


def expected_ids(rec: Recording, scope: str) -> set[str]:
    if scope == "overview":
        return {fact.id for fact in overview_facts(rec)}
    if scope.startswith("detail:"):
        token = scope.split(":", 1)[1]
        return {fact.id for fact in detail_facts(rec, token)}
    raise ValueError(f"unknown scope: {scope}")


def all_scopes(rec: Recording) -> list[str]:
    return ["overview"] + [f"detail:{task.token}" for task in rec.walk_tasks()]


def check_scope(rec: Recording, scope: str, shown: set[str]) -> LedgerCheck:
    expected = expected_ids(rec, scope)
    missing = tuple(sorted(expected - shown))
    extra = tuple(sorted(shown - expected))
    return LedgerCheck(scope=scope, ok=not missing and not extra, missing=missing, extra=extra)


def check_all(rec: Recording, arm_scopes: dict[tuple[str, str], set[str]]) -> list[LedgerCheck]:
    checks: list[LedgerCheck] = []
    for (arm, scope), shown in sorted(arm_scopes.items()):
        check = check_scope(rec, scope, shown)
        if not check.ok:
            checks.append(
                LedgerCheck(
                    scope=f"{arm}:{scope}",
                    ok=False,
                    missing=check.missing,
                    extra=check.extra,
                )
            )
    return checks

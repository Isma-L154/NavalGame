"""Pywrangler ignores uv.lock: what `pyproject.toml` does not pin is resolved on every deploy."""

import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).parent.parent
# Pywrangler publishes it with every Worker, whether or not the project asks for it.
SDK = "workers-runtime-sdk"


def _toml(name: str) -> dict[str, Any]:
    return tomllib.loads((ROOT / name).read_text(encoding="utf-8"))


def test_every_published_package_is_pinned_to_the_version_ci_tests() -> None:
    requirements = _toml("pyproject.toml")["project"]["dependencies"]
    pins = {name: version for name, _, version in (r.partition("==") for r in requirements)}
    locked = {package["name"]: package for package in _toml("uv.lock")["package"]}

    published: set[str] = set()
    pending = {SDK, *pins}
    while pending:
        name = pending.pop()
        published.add(name)
        needs = {dependency["name"] for dependency in locked[name].get("dependencies", [])}
        pending |= needs - published

    assert pins == {name: locked[name]["version"] for name in published}

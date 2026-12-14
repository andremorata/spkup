"""A frozen entry point without freeze_support() starts itself over and over (see docs/testing.md).

These tests read the source only. They never build or run a frozen app.
"""

import ast
import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "src" / "spkup" / "__main__.py"
SMOKE = ROOT / "scripts" / "smoke_frozen.py"
LIGHT_IMPORTS = {"os", "sys", "pathlib"}


def entrypoint_problems(source: str) -> list[str]:
    """Say why a script is not safe as the entry point of a frozen app."""
    *body, guard = ast.parse(source).body
    problems = []
    for node in body:
        if isinstance(node, ast.Import):
            names = {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            names = {node.module}
        elif isinstance(node, ast.FunctionDef) and not node.decorator_list:
            continue
        elif isinstance(node, (ast.Assign, ast.Expr)) and isinstance(node.value, ast.Constant):
            continue
        else:
            problems.append(f"line {node.lineno}: runs at module level")
            continue
        if not names <= LIGHT_IMPORTS:
            problems.append(f"line {node.lineno}: imports {sorted(names)} at module level")
    expected = ["import multiprocessing", "multiprocessing.freeze_support()", "sys.exit(main())"]
    if not (
        isinstance(guard, ast.If)
        and ast.unparse(guard.test) == "__name__ == '__main__'"
        and [ast.unparse(node) for node in guard.body] == expected
    ):
        problems.append(f"the file must end with the __main__ guard running only {expected}")
    return problems


@pytest.mark.parametrize("path", [APP, SMOKE], ids=lambda path: path.name)
def test_entry_points_call_freeze_support_first(path) -> None:
    assert entrypoint_problems(path.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("    multiprocessing.freeze_support()\n", ""),
        ("    multiprocessing.freeze_support()\n    sys.exit(main())", "    sys.exit(main())\n    multiprocessing.freeze_support()"),
        ("import sys\n", "import sys\nimport numpy\n"),
        ('if __name__ == "__main__":', 'print("loaded")\nif __name__ == "__main__":'),
    ],
    ids=["removed", "too late", "heavy import", "module-level code"],
)
def test_the_check_notices_a_lost_protection(old, new) -> None:
    source = SMOKE.read_text(encoding="utf-8")
    assert source.count(old) == 1

    assert entrypoint_problems(source.replace(old, new))


def test_specs_freeze_only_checked_entry_points() -> None:
    for spec in ROOT.glob("*.spec"):
        scripts = set(re.findall(r'"(\w+\.py)"', spec.read_text(encoding="utf-8")))
        assert scripts <= {
            APP.name, SMOKE.name, "rthook_mlx.py", "rthook_numba.py", "rthook_audio.py"
        }, spec.name


def test_smoke_stops_before_any_check_when_unlimited_or_inside_itself(monkeypatch) -> None:
    spec = importlib.util.spec_from_file_location("smoke_frozen", SMOKE)
    smoke = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(smoke)
    for name in [name for name in vars(smoke) if name.startswith("check_")]:
        monkeypatch.setattr(smoke, name, lambda: pytest.fail("a check ran"))

    monkeypatch.delenv(smoke.LIMITED_RUN, raising=False)
    assert smoke.main() == 2
    monkeypatch.setenv(smoke.LIMITED_RUN, "0" * 32)
    monkeypatch.setenv(smoke.ALREADY_RUNNING, "1")
    assert smoke.main() == 3

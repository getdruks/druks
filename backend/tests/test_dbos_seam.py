import ast
from pathlib import Path

import druks

ROOT = Path(druks.__file__).parent
# ``druks.testing`` makes the DBOS schema of a test database.
SEAM = {ROOT / "durable" / "engine.py", ROOT / "testing.py"}
CALLERS = {"DBOS", "DBOSClient", "DebouncerClient", "Debouncer", "Queue"}


def test_only_the_seam_calls_dbos():
    """A module that calls DBOS itself works in the worker and fails in ``web``, which never
    launches it. The types and the errors of DBOS do nothing, so any module can import them."""
    found = []
    for path in sorted(ROOT.rglob("*.py")):
        if path in SEAM or "migrations" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                # ``import dbos`` gives every name of it.
                names = {alias.name for alias in node.names if alias.name.split(".")[0] == "dbos"}
            elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "dbos":
                names = {alias.name for alias in node.names} & CALLERS
            else:
                continue
            found += [f"{path.relative_to(ROOT)}:{node.lineno} {name}" for name in sorted(names)]
    assert found == []

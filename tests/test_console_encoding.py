# Copyright 2026 Naotsun. Licensed under the MIT License.

"""The plugin's command-line tools must not crash on a console that cannot
encode what they print.

The tools print text that comes from the editor, its logs, its artifacts and
the file system, which can hold any character, while a console's default
codepage may not: cp932, the default on a Japanese-locale Windows machine,
cannot encode an em dash. exec.py was observed crashing on exactly that after
the editor had already reported success, so a successful run exited as a
failure and the remaining artifacts were never fetched.

pytest's capsys replaces the streams with UTF-8 ones, which hides the bug, so
the behavioural tests start real processes with PYTHONIOENCODING=cp932 and
inspect their raw output bytes.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "src" / "uaip" / "scripts"

# Every script a skill runs as a program. Each one prints foreign text.
_ENTRY_POINTS = ("exec.py", "diag.py", "launch_editor.py", "uaip_watchdog.py")

# Not encodable in cp932, and plausible in a Windows folder name.
_NON_CP932_TEXT = "project — draft"


def _print_through_exec_output_under_cp932(switch_first: bool) -> subprocess.CompletedProcess:
    """Print a non-cp932 line to stdout through exec.py's own Output.line(), the
    path the crash went through, in a child process whose console is cp932.

    stdout is the stream that matters: Python's stderr already uses
    'backslashreplace', so an error message never crashed - an artifact or
    response body printed to stdout did."""
    snippet = (
        "import sys\n"
        f"sys.path.insert(0, {str(_SCRIPTS_DIR)!r})\n"
        "import exec as exec_module\n"
        "import uaip_validation\n"
        + ("uaip_validation.use_utf8_console_streams()\n" if switch_first else "")
        + f"exec_module.Output(None).line({_NON_CP932_TEXT!r})\n"
    )
    environment = dict(os.environ)
    environment["PYTHONIOENCODING"] = "cp932"
    environment.pop("PYTHONUTF8", None)
    return subprocess.run(
        [sys.executable, "-c", snippet],
        env=environment,
        capture_output=True,
        timeout=60,
    )


def test_output_survives_a_non_cp932_character_once_the_console_is_switched() -> None:
    result = _print_through_exec_output_under_cp932(switch_first=True)

    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert b"UnicodeEncodeError" not in result.stderr
    # The line reaches stdout intact in UTF-8, em dash included.
    assert _NON_CP932_TEXT.encode("utf-8") in result.stdout


def test_output_crashes_on_a_cp932_console_without_the_switch() -> None:
    """Control: without the switch the same print is the observed crash, so the
    test above is measuring the switch and not an environment that never fails."""
    result = _print_through_exec_output_under_cp932(switch_first=False)

    assert result.returncode != 0
    assert b"UnicodeEncodeError" in result.stderr


def _first_statement_of_main(script: str) -> ast.stmt:
    tree = ast.parse((_SCRIPTS_DIR / script).read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "main":
            return node.body[0]
    raise AssertionError(f"{script} has no top-level main()")


@pytest.mark.parametrize("script", _ENTRY_POINTS)
def test_every_entry_point_switches_its_console_to_utf8_before_anything_else(script: str) -> None:
    """Anything printed before the switch - an argparse error, a validation
    message - would still crash, so the call has to be main()'s first statement."""
    statement = _first_statement_of_main(script)

    assert isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call), ast.dump(statement)
    function = statement.value.func
    assert isinstance(function, ast.Attribute), ast.dump(function)
    assert isinstance(function.value, ast.Name) and function.value.id == "uaip_validation"
    assert function.attr == "use_utf8_console_streams"


def test_the_first_statement_check_catches_a_main_that_skips_the_switch(tmp_path: Path, monkeypatch) -> None:
    """Control for the structural check above: a main() whose first statement is
    something else must be reported."""
    fake_dir = tmp_path / "scripts"
    fake_dir.mkdir()
    (fake_dir / "fake.py").write_text("def main():\n    print('hi')\n", encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "_SCRIPTS_DIR", fake_dir)

    with pytest.raises(AssertionError):
        test_every_entry_point_switches_its_console_to_utf8_before_anything_else("fake.py")

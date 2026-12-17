"""Compose the agent plugins from the shared source.

`src/uaip/` holds what every agent app shares and `harnesses/<app>/uaip/` holds
what differs. This script combines them into the plugin folders that are
installed, which are committed so that an app can install them straight from
the repository.

    python tools/build.py           write the composed files
    python tools/build.py --check   report differences and exit with status 1

Never edit a composed file by hand: the next build overwrites it.
Source syntax (see docs/en/development.md):

    {{name}}          a section of harnesses/<app>/uaip/snippets.md
    {{call:exec}}     the way this app calls another skill
    {{arguments}}     the text the user gave to the skill
    /uaip:exec        the way a person names a skill in this app
    ```uaip-command   lines of "<script>.py <arguments>", one command each
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent

# A file that two plugins need but no composition changes: source -> copy.
VERBATIM_COPIES = {
    "plugins/uaip-result-view/hooks/helpers/summary.ts": "paseo/shared/vendored/summary.ts",
}

TOKEN_PATTERN = re.compile(r"( ?)\{\{([a-z][a-z:-]*)\}\}")
COMMAND_BLOCK_PATTERN = re.compile(
    r"^(?P<indent> *)```uaip-command\n(?P<body>.*?)^ *```$", re.MULTILINE | re.DOTALL
)
COMMAND_LINE_PATTERN = re.compile(r"^(?P<script>\w+\.py)(?P<arguments>.*)$")
JSON_ARGUMENT_PATTERN = re.compile(r" '(?P<json>\{.*\})'")
FRONTMATTER_PATTERN = re.compile(r"\A---\n(?P<fields>.*?)^---\n", re.MULTILINE | re.DOTALL)


class BuildError(Exception):
    """The source cannot be composed."""


def read_text(path: Path) -> str:
    """Read a UTF-8 file with line feeds, whatever the checkout wrote."""
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


# ---------------------------------------------------------------------------
# Claude Code
# ---------------------------------------------------------------------------


def claude_frontmatter(name: str, fields: str) -> str:
    # The folder name is the skill name, and every shared field is Claude's own.
    return fields


def claude_commands(commands: list[tuple[str, str]], indent: str) -> str:
    lines = [f"{indent}```bash"]
    for script, arguments in commands:
        lines.append(
            f'{indent}python "${{CLAUDE_PLUGIN_ROOT}}/scripts/{script}"{arguments}'
        )
    lines.append(f"{indent}```")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Codex
# ---------------------------------------------------------------------------


def codex_frontmatter(name: str, fields: str) -> str:
    # Codex reads `name` and `description`. The other fields are Claude's.
    description = re.search(
        r"^description:.*\n(?:[ ]+.*\n)*", fields, re.MULTILINE
    )
    if description is None:
        raise BuildError(f"{name}: the frontmatter has no description")
    return f"name: {name}\n{description.group(0)}"


def request_file_name(arguments: str) -> str:
    """Name a request file after the command, e.g. ListCommands -> list-commands."""
    command = re.match(r' "([\w.]+)"', arguments)
    if command is None:
        raise BuildError(f"a JSON argument needs a command name before it:{arguments}")
    last_segment = command.group(1).rsplit(".", 1)[-1]
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", last_segment).lower()


def codex_commands(commands: list[tuple[str, str]], indent: str) -> str:
    """Render for PowerShell.

    Windows PowerShell 5.1 strips the double quotes from a JSON argument, so
    JSON always goes through a request file. `powershell -Command` also turns
    every failure into exit code 1 unless the command ends with `exit`.
    """
    blocks = []
    for script, arguments in commands:
        json_argument = JSON_ARGUMENT_PATTERN.search(arguments)
        if json_argument is not None:
            body = json_argument.group("json")
            json.loads(body)
            path = f"Saved/UAIP/Requests/{request_file_name(arguments)}.json"
            arguments = JSON_ARGUMENT_PATTERN.sub(
                lambda _: f" --params-file {path}", arguments
            )
            blocks.append(
                f"{indent}Write this to `{path}`:\n\n"
                f"{indent}```json\n{indent}{body}\n{indent}```\n\n"
                f"{indent}Then run:"
            )
        elif " '" in arguments:
            raise BuildError(f"PowerShell cannot pass this argument:{arguments}")
        blocks.append(
            f"{indent}```powershell\n"
            f'{indent}python "<plugin-dir>/scripts/{script}"{arguments}; '
            f"exit $LASTEXITCODE\n{indent}```"
        )
    return "\n\n".join(blocks)


@dataclass(frozen=True)
class Harness:
    """What one agent app does differently."""

    name: str
    output: str
    person_prefix: str
    call_format: str
    arguments: str
    frontmatter: Callable[[str, str], str]
    commands: Callable[[list[tuple[str, str]], str], str]


HARNESSES = (
    Harness(
        name="claude",
        output="plugins/uaip",
        person_prefix="/uaip",
        call_format="`Skill(uaip:{0})`",
        arguments="`$ARGUMENTS`",
        frontmatter=claude_frontmatter,
        commands=claude_commands,
    ),
    Harness(
        name="codex",
        output="codex/uaip",
        person_prefix="$uaip",
        call_format="the `$uaip:{0}` skill",
        arguments="the user's request",
        frontmatter=codex_frontmatter,
        commands=codex_commands,
    ),
)


# ---------------------------------------------------------------------------
# Composition
# ---------------------------------------------------------------------------


def parse_snippets(text: str) -> dict[str, str]:
    """Split a snippet file into its `## name` sections."""
    parts = re.split(r"^## ([a-z-]+)\n", text, flags=re.MULTILINE)
    return {name: body.strip("\n") for name, body in zip(parts[1::2], parts[2::2])}


def rename_skills(text: str, harness: Harness) -> str:
    """Write `/uaip:exec` and a bare `/uaip` the way this app spells them."""
    if harness.person_prefix == "/uaip":
        return text
    return re.sub(r'(?<![\w/])/uaip(?=:|")', lambda _: harness.person_prefix, text)


def expand(text: str, harness: Harness, snippets: dict[str, str], used: set[str]) -> str:
    def replace(match: re.Match[str]) -> str:
        space, token = match.groups()
        if token == "arguments":
            return space + harness.arguments
        if token.startswith("call:"):
            return space + harness.call_format.format(token.removeprefix("call:"))
        if token not in snippets:
            raise BuildError(f"{harness.name}: no snippet named '{token}'")
        used.add(token)
        # An empty snippet also takes the space before it.
        snippet = TOKEN_PATTERN.sub(replace, snippets[token])
        return space + snippet if snippet else ""

    def render_block(match: re.Match[str]) -> str:
        commands = []
        for line in match["body"].splitlines():
            command = COMMAND_LINE_PATTERN.match(line.strip())
            if command is None:
                raise BuildError(f"not a command line: {line}")
            commands.append((command["script"], command["arguments"]))
        return harness.commands(commands, match["indent"])

    text = TOKEN_PATTERN.sub(replace, text)
    return COMMAND_BLOCK_PATTERN.sub(render_block, text)


def compose_skill(
    name: str, source: str, harness: Harness, snippets: dict[str, str], used: set[str]
) -> str:
    frontmatter = FRONTMATTER_PATTERN.match(source)
    if frontmatter is None:
        raise BuildError(f"{name}: no frontmatter")
    fields = harness.frontmatter(name, frontmatter["fields"])
    body = expand(source[frontmatter.end() :], harness, snippets, used)
    return rename_skills(f"---\n{fields}---\n{body}", harness)


def is_source(path: Path) -> bool:
    return path.is_file() and "__pycache__" not in path.parts


def compose_harness(root: Path, harness: Harness) -> dict[str, bytes]:
    """Return every file of one composed plugin, by repository path."""
    shared = root / "src" / "uaip"
    overlay = root / "harnesses" / harness.name / "uaip"
    snippets = parse_snippets(read_text(overlay / "snippets.md"))
    used: set[str] = set()
    files: dict[str, bytes] = {}

    for path in sorted((shared / "skills").glob("*.md")):
        skill = compose_skill(path.stem, read_text(path), harness, snippets, used)
        files[f"{harness.output}/skills/{path.stem}/SKILL.md"] = skill.encode("utf-8")

    for path in sorted(filter(is_source, (shared / "scripts").rglob("*"))):
        script = rename_skills(read_text(path), harness)
        relative = path.relative_to(shared).as_posix()
        files[f"{harness.output}/{relative}"] = script.encode("utf-8")

    for path in sorted(filter(is_source, overlay.rglob("*"))):
        relative = path.relative_to(overlay).as_posix()
        if relative != "snippets.md":
            files[f"{harness.output}/{relative}"] = read_text(path).encode("utf-8")

    unused = snippets.keys() - used
    if unused:
        raise BuildError(f"{harness.name}: unused snippets: {', '.join(sorted(unused))}")
    return files


def compose(root: Path) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for harness in HARNESSES:
        files.update(compose_harness(root, harness))
    for source, copy in VERBATIM_COPIES.items():
        files[copy] = read_text(root / source).encode("utf-8")
    return files


def find_stale(root: Path, files: dict[str, bytes]) -> list[str]:
    """Find files in the composed folders that no source produces."""
    stale = []
    for harness in HARNESSES:
        for path in sorted(filter(is_source, (root / harness.output).rglob("*"))):
            relative = path.relative_to(root).as_posix()
            if relative not in files:
                stale.append(relative)
    return stale


def find_changed(root: Path, files: dict[str, bytes]) -> list[str]:
    changed = []
    for relative, content in files.items():
        path = root / relative
        if not path.is_file() or read_text(path).encode("utf-8") != content:
            changed.append(relative)
    return changed


def main(argv: list[str] | None = None, root: Path = REPOSITORY_ROOT) -> int:
    parser = argparse.ArgumentParser(description="Compose the agent plugins.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="write nothing; exit with status 1 when a composed file is out of date",
    )
    options = parser.parse_args(argv)

    try:
        files = compose(root)
    except (BuildError, OSError, ValueError) as error:
        print(f"ERROR: {error}")
        return 2
    changed = find_changed(root, files)
    stale = find_stale(root, files)

    if options.check:
        for relative in changed:
            print(f"out of date: {relative}")
        for relative in stale:
            print(f"has no source: {relative}")
        if changed or stale:
            print("Edit src/ or harnesses/, then run: python tools/build.py")
            return 1
        print(f"{len(files)} composed files are up to date.")
        return 0

    for relative in changed:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(files[relative])
        print(f"wrote {relative}")
    # Not deleted: a file here may be someone's unsaved work.
    for relative in stale:
        print(f"WARNING: no source produces {relative}. Delete it.")
    print(f"{len(files)} composed files, {len(changed)} written.")
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main())

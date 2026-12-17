"""Tests for tools/build.py and for the files it composes."""

from __future__ import annotations

import contextlib
import io
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import build  # noqa: E402

CLAUDE, CODEX = build.HARNESSES


def expand(text: str, harness: build.Harness, snippets: dict[str, str] | None = None) -> str:
    return build.expand(text, harness, snippets or {}, set())


class ExpandTests(unittest.TestCase):
    def test_json_argument_stays_inline_for_claude(self) -> None:
        source = "```uaip-command\nexec.py \"A.B.ListAll\" '{\"Limit\": 1}' --timeout 9\n```"
        self.assertEqual(
            expand(source, CLAUDE),
            '```bash\npython "${CLAUDE_PLUGIN_ROOT}/scripts/exec.py" "A.B.ListAll" '
            "'{\"Limit\": 1}' --timeout 9\n```",
        )

    def test_json_argument_becomes_a_request_file_for_codex(self) -> None:
        source = "```uaip-command\nexec.py \"A.B.ListAll\" '{\"Limit\": 1}' --timeout 9\n```"
        result = expand(source, CODEX)
        self.assertIn('```json\n{"Limit": 1}\n```', result)
        self.assertIn(
            '"A.B.ListAll" --params-file Saved/UAIP/Requests/list-all.json '
            "--timeout 9; exit $LASTEXITCODE",
            result,
        )

    def test_codex_refuses_an_argument_powershell_would_break(self) -> None:
        with self.assertRaises(build.BuildError):
            expand("```uaip-command\nexec.py \"A\" '<json>'\n```", CODEX)

    def test_unknown_snippet_is_refused(self) -> None:
        with self.assertRaises(build.BuildError):
            expand("{{missing}}", CLAUDE)

    def test_empty_snippet_takes_its_space(self) -> None:
        self.assertEqual(expand("Read it {{how}} now", CODEX, {"how": ""}), "Read it now")

    def test_skill_names_change_but_url_paths_do_not(self) -> None:
        text = 'GET "/uaip/health", then /uaip:launch or "/uaip"'
        self.assertEqual(
            build.rename_skills(text, CODEX),
            'GET "/uaip/health", then $uaip:launch or "$uaip"',
        )
        self.assertEqual(build.rename_skills(text, CLAUDE), text)


class RepositoryTests(unittest.TestCase):
    def test_composed_files_are_up_to_date(self) -> None:
        files = build.compose(ROOT)
        self.assertEqual(build.find_changed(ROOT, files), [])
        self.assertEqual(build.find_stale(ROOT, files), [])

    def test_codex_files_carry_nothing_of_claude_code(self) -> None:
        pattern = re.compile(
            r"Claude Code|CLAUDE_|\$ARGUMENTS|Bash tool|Skill\(|/uaip:|allowed-tools"
        )
        for path, content in build.compose_harness(ROOT, CODEX).items():
            if not path.endswith("README.md"):
                self.assertIsNone(pattern.search(content.decode("utf-8")), path)

    def test_no_source_syntax_is_left(self) -> None:
        for path, content in build.compose(ROOT).items():
            if path.endswith(".md"):
                self.assertNotRegex(content.decode("utf-8"), r"\{\{[a-z]|uaip-command", path)

    def test_marketplaces_and_manifests_agree(self) -> None:
        claude = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text("utf-8"))
        codex = json.loads((ROOT / ".agents/plugins/marketplace.json").read_text("utf-8"))
        self.assertEqual(claude["name"], codex["name"])
        manifests = [
            (entry["source"], ".claude-plugin", entry["name"]) for entry in claude["plugins"]
        ] + [
            (entry["source"]["path"], ".codex-plugin", entry["name"])
            for entry in codex["plugins"]
        ]
        versions: dict[str, set[str]] = {}
        for folder, manifest_folder, name in manifests:
            path = ROOT / folder / manifest_folder / "plugin.json"
            manifest = json.loads(path.read_text("utf-8"))
            self.assertEqual(manifest["name"], name)
            versions.setdefault(name, set()).add(manifest["version"])
        for name, found in versions.items():
            self.assertEqual(len(found), 1, f"{name}: {found}")


class CommandLineTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for name in ("src", "harnesses", "plugins", "codex"):
            shutil.copytree(ROOT / name, self.root / name)
        shutil.copytree(ROOT / "paseo/shared", self.root / "paseo/shared")

    def run_build(self, *arguments: str) -> int:
        with contextlib.redirect_stdout(io.StringIO()):
            return build.main(list(arguments), self.root)

    def test_check_passes_on_a_clean_copy(self) -> None:
        self.assertEqual(self.run_build("--check"), 0)

    def test_check_catches_an_edited_file_and_build_restores_it(self) -> None:
        skill = self.root / "codex/uaip/skills/exec/SKILL.md"
        original = skill.read_bytes()
        skill.write_bytes(original + b"edited\n")
        self.assertEqual(self.run_build("--check"), 1)
        self.assertEqual(self.run_build(), 0)
        self.assertEqual(
            skill.read_bytes().replace(b"\r\n", b"\n"), original.replace(b"\r\n", b"\n")
        )

    def test_check_catches_a_missing_file(self) -> None:
        (self.root / "paseo/shared/vendored/summary.ts").unlink()
        self.assertEqual(self.run_build("--check"), 1)

    def test_a_file_without_source_is_reported_and_kept(self) -> None:
        extra = self.root / "plugins/uaip/extra.md"
        extra.write_text("extra", "utf-8")
        self.assertEqual(self.run_build("--check"), 1)
        self.assertEqual(self.run_build(), 1)
        self.assertTrue(extra.is_file())


if __name__ == "__main__":
    unittest.main()

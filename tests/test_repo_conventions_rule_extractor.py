"""Unit tests for repo_conventions_rule_extractor."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from repo_conventions_rule_extractor import (
    RuleExtractionError,
    extract_repo_rules,
    scan_repo_directory,
)
from repo_conventions_rule_extractor.cli import main


class TestRepoConventionsRuleExtractor(unittest.TestCase):
    def test_extracts_evidence_backed_rules_and_drift(self) -> None:
        files = {
            "pyproject.toml": (
                '[project]\nrequires-python = ">=3.11"\n'
                '[tool.ruff]\nline-length = 100\n'
                '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n'
            ),
            "package.json": json.dumps(
                {"engines": {"node": ">=20"}, "scripts": {"test": "vitest run", "lint": "eslint ."}}
            ),
            ".eslintrc.json": json.dumps({"extends": ["eslint:recommended"]}),
            "Makefile": "build:\n\tpython -m build\n",
            ".github/workflows/ci.yml": "python-version: '3.9'\nnode-version: '18'\n- run: pytest\n",
        }
        draft = extract_repo_rules(files)
        self.assertGreaterEqual(len(draft.rules), 6)
        self.assertEqual(len(draft.conflicts), 2)
        self.assertIn("# AGENTS.md", draft.agents_md)
        self.assertIn("`pyproject.toml`", draft.agents_md)
        self.assertIn("WARNING", draft.agents_md)

    def test_scan_repo_directory_and_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Makefile").write_text("test:\n\tpython -m unittest\n", encoding="utf-8")
            wf = root / ".github" / "workflows"
            wf.mkdir(parents=True)
            (wf / "test.yml").write_text("- run: make test\n", encoding="utf-8")
            draft = scan_repo_directory(tmp)
            self.assertIn("Makefile", draft.scanned_files)
            self.assertIn(".github/workflows/test.yml", draft.scanned_files)
            self.assertEqual(draft.conflicts, ())

        with self.assertRaises(RuleExtractionError):
            extract_repo_rules({})
        with self.assertRaises(RuleExtractionError):
            scan_repo_directory("non_existent_repo_dir_9999")

    def test_cli_demo_and_error(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["--demo"])
        self.assertEqual(code, 0)
        data = json.loads(out.getvalue())
        self.assertEqual(data["status"], "ok")
        self.assertIn("ruff check .", data["draft"]["agents_md"])

        err = io.StringIO()
        with redirect_stderr(err):
            fail_code = main(["--repo-dir", "non_existent_repo_dir_9999"])
        self.assertEqual(fail_code, 1)


if __name__ == "__main__":
    unittest.main()

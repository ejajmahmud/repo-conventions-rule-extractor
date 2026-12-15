"""CLI entrypoint for repo-conventions-rule-extractor."""
import argparse
import json
import sys
from pathlib import Path
from typing import Dict, List, Optional

from .core import RuleExtractionError, extract_repo_rules, scan_repo_directory


DEMO_REPO_FILES: Dict[str, str] = {
    "pyproject.toml": (
        '[project]\n'
        'name = "demo-service"\n'
        'requires-python = ">=3.11"\n\n'
        '[tool.ruff]\n'
        'line-length = 100\n\n'
        '[tool.mypy]\n'
        'strict = true\n\n'
        '[tool.pytest.ini_options]\n'
        'testpaths = ["tests"]\n'
    ),
    "Makefile": "test:\n\tpytest -q\nlint:\n\truff check .\n",
    ".github/workflows/ci.yml": (
        "on: [push]\n"
        "jobs:\n"
        "  test:\n"
        "    steps:\n"
        "      - uses: actions/setup-python@v5\n"
        "        with:\n"
        "          python-version: '3.11'\n"
        "      - run: make lint\n"
        "      - run: make test\n"
    ),
}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="repo-conventions-rule-extractor",
        description="Scan repository config files and synthesize an evidence-backed AGENTS.md draft.",
    )
    parser.add_argument("--repo-dir", default=None, help="Path to repository root directory")
    parser.add_argument("--format", choices=("json", "markdown"), default="json", help="Output format")
    parser.add_argument("--out-file", default=None, help="Optional file path to write AGENTS.md output")
    parser.add_argument("--demo", action="store_true", help="Run built-in repository rule extraction demo")
    args = parser.parse_args(argv)

    try:
        draft = scan_repo_directory(args.repo_dir) if args.repo_dir else extract_repo_rules(DEMO_REPO_FILES)
        if args.out_file:
            Path(args.out_file).write_text(draft.agents_md, encoding="utf-8")
        if args.format == "markdown":
            print(draft.agents_md, end="")
        else:
            print(json.dumps({"status": "ok", "draft": draft.to_dict()}, indent=2))
        return 0
    except (RuleExtractionError, OSError) as exc:
        code = getattr(exc, "code", "CLI_ERROR")
        print(json.dumps({"status": "error", "code": code, "message": str(exc)}, indent=2), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

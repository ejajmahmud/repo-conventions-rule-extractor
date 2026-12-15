"""Core stdlib multi-config parser, drift detector, and evidence-backed AGENTS.md generator."""
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


class RuleExtractionError(Exception):
    """Raised when repository files cannot be scanned or contain invalid config."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class EvidenceRef:
    """Source file and snippet backing an extracted convention rule."""

    source_file: str
    key_or_section: str
    snippet: str

    def to_dict(self) -> Dict[str, str]:
        return {
            "source_file": self.source_file,
            "key_or_section": self.key_or_section,
            "snippet": self.snippet,
        }


@dataclass(frozen=True)
class ExtractedRule:
    """Single convention or guardrail backed by repository evidence."""

    category: str  # runtime | test | lint | format | typecheck | build | ci
    rule_text: str
    commands: Tuple[str, ...]
    evidence: Tuple[EvidenceRef, ...]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "category": self.category,
            "rule_text": self.rule_text,
            "commands": list(self.commands),
            "evidence": [e.to_dict() for e in self.evidence],
        }


@dataclass(frozen=True)
class RulebookDraft:
    """Complete synthesized AGENTS.md draft with rules and cross-config drift warnings."""

    rules: Tuple[ExtractedRule, ...]
    conflicts: Tuple[str, ...]
    scanned_files: Tuple[str, ...]
    agents_md: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "rules": [r.to_dict() for r in self.rules],
            "conflicts": list(self.conflicts),
            "scanned_files": list(self.scanned_files),
            "agents_md": self.agents_md,
        }


def _parse_simple_toml(text: str) -> Dict[str, Dict[str, Any]]:
    """Pure-Python minimal TOML section/key-value parser compatible with Python >=3.9."""
    try:
        import tomllib  # type: ignore[import-not-found]

        parsed = tomllib.loads(text)
        # Flatten nested tables into dotted section names for uniform lookup
        flat: Dict[str, Dict[str, Any]] = {}

        def flatten(tbl: Dict[str, Any], prefix: str) -> None:
            scalars: Dict[str, Any] = {}
            for k, v in tbl.items():
                if isinstance(v, dict):
                    flatten(v, f"{prefix}.{k}" if prefix else k)
                else:
                    scalars[k] = v
            if scalars or prefix:
                flat[prefix] = scalars

        flatten(parsed, "")
        return flat
    except ImportError:
        pass

    sections: Dict[str, Dict[str, Any]] = {"": {}}
    current = ""
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1].strip()
            sections.setdefault(current, {})
            continue
        if "=" in line:
            k, v = [p.strip() for p in line.split("=", 1)]
            if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
                sections[current][k] = v[1:-1]
            elif v.lower() in ("true", "false"):
                sections[current][k] = v.lower() == "true"
            elif v.isdigit():
                sections[current][k] = int(v)
            elif v.startswith("[") and v.endswith("]"):
                items = [x.strip().strip("\"'") for x in v[1:-1].split(",") if x.strip()]
                sections[current][k] = items
            else:
                sections[current][k] = v
    return sections


def _parse_makefile_targets(text: str) -> Dict[str, List[str]]:
    targets: Dict[str, List[str]] = {}
    current: Optional[str] = None
    for raw in text.splitlines():
        if raw.startswith("\t") and current is not None:
            cmd = raw.strip()
            if cmd and not cmd.startswith("#"):
                targets[current].append(cmd.lstrip("@- "))
        else:
            m = re.match(r"^([A-Za-z0-9_.-]+)\s*:", raw)
            if m and not raw.startswith("."):
                current = m.group(1)
                targets.setdefault(current, [])
            elif raw.strip() == "":
                current = None
    return targets


def _extract_from_pyproject(path: str, text: str) -> Tuple[List[ExtractedRule], Optional[str]]:
    rules: List[ExtractedRule] = []
    py_ver: Optional[str] = None
    data = _parse_simple_toml(text)

    proj = data.get("project", {})
    if "requires-python" in proj:
        py_ver = str(proj["requires-python"])
        rules.append(
            ExtractedRule(
                category="runtime",
                rule_text=f"Target Python version constraint `{py_ver}`.",
                commands=(),
                evidence=(EvidenceRef(path, "[project].requires-python", f'requires-python = "{py_ver}"'),),
            )
        )

    ruff = data.get("tool.ruff", {}) or data.get("tool.ruff.lint", {})
    if ruff:
        line_len = data.get("tool.ruff", {}).get("line-length")
        detail = f" (line-length {line_len})" if line_len else ""
        rules.append(
            ExtractedRule(
                category="lint",
                rule_text=f"Run Ruff linter/formatter before finalizing Python changes{detail}.",
                commands=("ruff check .",),
                evidence=(EvidenceRef(path, "[tool.ruff]", f"keys: {', '.join(sorted(ruff.keys()))}"),),
            )
        )

    mypy = data.get("tool.mypy", {})
    if mypy:
        strict_flag = " --strict" if mypy.get("strict") else ""
        rules.append(
            ExtractedRule(
                category="typecheck",
                rule_text="Enforce static type checks with mypy.",
                commands=(f"mypy .{strict_flag}".strip(),),
                evidence=(EvidenceRef(path, "[tool.mypy]", f"strict={mypy.get('strict', False)}"),),
            )
        )

    pytest_cfg = data.get("tool.pytest.ini_options", {})
    if pytest_cfg:
        testpaths = pytest_cfg.get("testpaths", ["tests"])
        tp = " ".join(testpaths) if isinstance(testpaths, list) else str(testpaths)
        rules.append(
            ExtractedRule(
                category="test",
                rule_text=f"Run pytest suite covering `{tp}`.",
                commands=(f"pytest {tp}".strip(),),
                evidence=(EvidenceRef(path, "[tool.pytest.ini_options]", f"testpaths={testpaths}"),),
            )
        )

    return rules, py_ver


def _extract_from_package_json(path: str, text: str) -> Tuple[List[ExtractedRule], Optional[str]]:
    rules: List[ExtractedRule] = []
    try:
        pkg = json.loads(text)
    except ValueError as exc:
        raise RuleExtractionError("INVALID_PACKAGE_JSON", f"Failed to parse {path}: {exc}") from exc

    engines = pkg.get("engines", {})
    node_ver = str(engines["node"]) if isinstance(engines, dict) and "node" in engines else None
    if node_ver:
        rules.append(
            ExtractedRule(
                category="runtime",
                rule_text=f"Target Node.js runtime `{node_ver}`.",
                commands=(),
                evidence=(EvidenceRef(path, "engines.node", node_ver),),
            )
        )

    scripts = pkg.get("scripts", {})
    if isinstance(scripts, dict):
        script_map = {
            "test": ("test", "Run project JavaScript/TypeScript tests."),
            "lint": ("lint", "Run JS/TS lint checks."),
            "typecheck": ("typecheck", "Run TypeScript typecheck."),
            "build": ("build", "Verify production build succeeds."),
            "format": ("format", "Check or apply code formatting."),
        }
        for key, (cat, desc) in script_map.items():
            if key in scripts:
                rules.append(
                    ExtractedRule(
                        category=cat,
                        rule_text=f"{desc} (`npm run {key}` -> `{scripts[key]}`).",
                        commands=(f"npm run {key}",),
                        evidence=(EvidenceRef(path, f"scripts.{key}", str(scripts[key])),),
                    )
                )
    return rules, node_ver


def _extract_from_eslint(path: str, text: str) -> List[ExtractedRule]:
    if path.endswith(".json") or text.lstrip().startswith("{"):
        try:
            cfg = json.loads(text)
        except ValueError:
            cfg = {}
        extends = cfg.get("extends", [])
        ext_str = ", ".join(extends) if isinstance(extends, list) else str(extends)
        snippet = f"extends={ext_str}" if ext_str else "ESLint JSON config present"
    else:
        snippet = "ESLint config file present"
    return [
        ExtractedRule(
            category="lint",
            rule_text=f"Follow ESLint rules configured in `{path}`.",
            commands=("npx eslint .",),
            evidence=(EvidenceRef(path, "eslint", snippet),),
        )
    ]


def _extract_from_ci_yaml(path: str, text: str) -> Tuple[List[ExtractedRule], List[str], List[str]]:
    rules: List[ExtractedRule] = []
    ci_py_versions: List[str] = []
    ci_node_versions: List[str] = []
    run_cmds: List[str] = []

    for raw in text.splitlines():
        s = raw.strip()
        m_py = re.search(r"python-version\s*:\s*['\"]?([0-9]+\.[0-9]+)['\"]?", s)
        if m_py:
            ci_py_versions.append(m_py.group(1))
        m_node = re.search(r"node-version\s*:\s*['\"]?([0-9]+(?:\.[0-9]+)?)['\"]?", s)
        if m_node:
            ci_node_versions.append(m_node.group(1))
        m_run = re.match(r"^(?:-\s*)?run\s*:\s*(.+)$", s)
        if m_run:
            cmd = m_run.group(1).strip().strip("\"'")
            if cmd and not cmd.startswith("|"):
                run_cmds.append(cmd)

    if run_cmds:
        rules.append(
            ExtractedRule(
                category="ci",
                rule_text=f"Match CI workflow checks defined in `{path}`.",
                commands=tuple(dict.fromkeys(run_cmds)),
                evidence=(EvidenceRef(path, "jobs.*.steps.run", "; ".join(run_cmds[:4])),),
            )
        )
    return rules, ci_py_versions, ci_node_versions


def _render_agents_md(rules: List[ExtractedRule], conflicts: List[str]) -> str:
    sections_order = [
        ("runtime", "Toolchain & Runtime"),
        ("build", "Build Commands"),
        ("test", "Testing Requirements"),
        ("lint", "Linting & Formatting"),
        ("typecheck", "Type Checking"),
        ("ci", "CI Workflow Guardrails"),
    ]
    lines: List[str] = [
        "# AGENTS.md",
        "",
        "> Auto-synthesized, evidence-backed repository conventions. Every rule cites its source file.",
        "",
    ]
    by_cat: Dict[str, List[ExtractedRule]] = {}
    for r in rules:
        key = "lint" if r.category == "format" else r.category
        by_cat.setdefault(key, []).append(r)

    for cat_key, heading in sections_order:
        items = by_cat.get(cat_key, [])
        if not items:
            continue
        lines.append(f"## {heading}")
        for item in items:
            cites = ", ".join(f"`{e.source_file}` ({e.key_or_section})" for e in item.evidence)
            lines.append(f"- {item.rule_text} _Evidence: {cites}_")
            for cmd in item.commands:
                lines.append(f"  - Command: `{cmd}`")
        lines.append("")

    if conflicts:
        lines.append("## Detected Config Drift & Warnings")
        for c in conflicts:
            lines.append(f"- **WARNING:** {c}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def extract_repo_rules(files: Dict[str, str]) -> RulebookDraft:
    """Scan an in-memory map of repo relative path -> file text and synthesize an AGENTS.md draft."""
    if not files:
        raise RuleExtractionError("NO_FILES_PROVIDED", "At least one repository config file must be provided.")

    all_rules: List[ExtractedRule] = []
    conflicts: List[str] = []
    scanned: List[str] = []

    py_constraint: Optional[str] = None
    node_constraint: Optional[str] = None
    ci_py_versions: List[str] = []
    ci_node_versions: List[str] = []

    for rel_path in sorted(files.keys()):
        norm = re.sub(r"^(?:\./)+", "", rel_path.replace("\\", "/"))
        base = norm.rsplit("/", 1)[-1]
        content = files[rel_path]
        scanned.append(norm)

        if base == "pyproject.toml":
            r_list, py_v = _extract_from_pyproject(norm, content)
            all_rules.extend(r_list)
            if py_v:
                py_constraint = py_v
        elif base == "package.json":
            r_list, node_v = _extract_from_package_json(norm, content)
            all_rules.extend(r_list)
            if node_v:
                node_constraint = node_v
        elif base.startswith(".eslintrc"):
            all_rules.extend(_extract_from_eslint(norm, content))
        elif base == "Makefile":
            targets = _parse_makefile_targets(content)
            for tgt, cmds in sorted(targets.items()):
                cat = "test" if "test" in tgt else ("lint" if "lint" in tgt or "fmt" in tgt else "build")
                if cmds:
                    all_rules.append(
                        ExtractedRule(
                            category=cat,
                            rule_text=f"Use Makefile target `make {tgt}` ({'; '.join(cmds)}).",
                            commands=(f"make {tgt}",),
                            evidence=(EvidenceRef(norm, f"target:{tgt}", "; ".join(cmds)),),
                        )
                    )
        elif norm.startswith(".github/workflows/") and (norm.endswith(".yml") or norm.endswith(".yaml")):
            r_list, c_py, c_node = _extract_from_ci_yaml(norm, content)
            all_rules.extend(r_list)
            ci_py_versions.extend(c_py)
            ci_node_versions.extend(c_node)

    # Detect cross-config version drift
    if py_constraint and ci_py_versions:
        m = re.search(r"(\d+\.\d+)", py_constraint)
        if m:
            min_ver = tuple(int(p) for p in m.group(1).split("."))
            for cv in sorted(set(ci_py_versions)):
                cv_t = tuple(int(p) for p in cv.split("."))
                if cv_t < min_ver:
                    conflicts.append(
                        f"CI workflow Python {cv} is older than pyproject.toml requires-python '{py_constraint}'."
                    )

    if node_constraint and ci_node_versions:
        m = re.search(r"(\d+)", node_constraint)
        if m:
            min_major = int(m.group(1))
            for nv in sorted(set(ci_node_versions)):
                nv_major = int(nv.split(".")[0])
                if nv_major < min_major:
                    conflicts.append(
                        f"CI workflow Node {nv} is older than package.json engines.node '{node_constraint}'."
                    )

    if not any(r.category == "test" for r in all_rules):
        conflicts.append("No explicit test runner command found in scanned config files.")

    agents_md = _render_agents_md(all_rules, conflicts)
    return RulebookDraft(
        rules=tuple(all_rules),
        conflicts=tuple(conflicts),
        scanned_files=tuple(scanned),
        agents_md=agents_md,
    )


def scan_repo_directory(repo_dir: str) -> RulebookDraft:
    """Scan recognized config files inside a repository directory on disk."""
    root = Path(repo_dir)
    if not root.is_dir():
        raise RuleExtractionError("INVALID_REPO_DIR", f"Repository directory '{repo_dir}' does not exist.")

    files: Dict[str, str] = {}
    candidates = ["pyproject.toml", "package.json", "Makefile", ".eslintrc.json", ".eslintrc.js", ".eslintrc.yml"]
    for name in candidates:
        p = root / name
        if p.is_file():
            files[name] = p.read_text(encoding="utf-8")

    wf_dir = root / ".github" / "workflows"
    if wf_dir.is_dir():
        for wf in sorted(wf_dir.iterdir()):
            if wf.is_file() and wf.suffix in (".yml", ".yaml"):
                files[f".github/workflows/{wf.name}"] = wf.read_text(encoding="utf-8")

    return extract_repo_rules(files)

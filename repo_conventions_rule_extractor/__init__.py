"""Repo Conventions Rule Extractor: evidence-backed AGENTS.md synthesizer from repo configs."""
from .core import (
    EvidenceRef,
    ExtractedRule,
    RuleExtractionError,
    RulebookDraft,
    extract_repo_rules,
    scan_repo_directory,
)

__version__ = "0.1.0"
__all__ = [
    "EvidenceRef",
    "ExtractedRule",
    "RuleExtractionError",
    "RulebookDraft",
    "extract_repo_rules",
    "scan_repo_directory",
]

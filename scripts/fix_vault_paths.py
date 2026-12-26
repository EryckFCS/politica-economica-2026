"""Fix legacy Linux absolute paths and missing metadata references in Quarto files."""

from __future__ import annotations

import argparse
import os
import re
from pathlib import Path

from loguru import logger

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCS_DIR = REPO_ROOT / "docs"
QUARTO_CONFIG = REPO_ROOT / "_quarto.yml"

LEGACY_LIBS_REPORTING_PREFIX = (
    "/home/erick-fcs/Capital_Workstation/capital-workstation-libs/src/ecs_quantitative/reporting/"
)
LEGACY_REPO_PATTERN = re.compile(
    r"(?:file://)?/home/erick-fcs/Documentos/universidad/07_Ciclo/septimo_ciclo/[^/\s\"'\)\]}]+/([^\s\"'\)\]}]+)"
)
LIBS_PATH_PATTERN = re.compile(
    rf"{re.escape(LEGACY_LIBS_REPORTING_PREFIX)}([^\s\"'\)\]}}]+)"
)
METADATA_BLOCK_PATTERN = re.compile(
    r"\n?metadata-files:\s*\n\s*-\s*style/custom\.yml\s*\n?",
    re.MULTILINE,
)

TARGET_EXTENSIONS = {".qmd", ".tex", ".yml", ".yaml"}
EXCLUDED_PARTS = {".venv", ".git", "node_modules"}


def find_reporting_dir() -> Path | None:
    """Locate ecs_quantitative/reporting dynamically."""
    try:
        import ecs_quantitative  # type: ignore[import-not-found]

        candidate = Path(ecs_quantitative.__file__).resolve().parent / "reporting"
        if candidate.is_dir():
            return candidate
    except Exception as exc:
        logger.warning(f"Could not import ecs_quantitative dynamically: {exc}")

    for base in (REPO_ROOT.parent, REPO_ROOT.parent.parent, *REPO_ROOT.parents):
        candidate = (
            base
            / "01_Quant"
            / "Capital_Workstation"
            / "capital-workstation-libs"
            / "src"
            / "ecs_quantitative"
            / "reporting"
        )
        if candidate.is_dir():
            return candidate
        direct = base / "capital-workstation-libs" / "src" / "ecs_quantitative" / "reporting"
        if direct.is_dir():
            return direct

    return None


def rel_posix(target: Path, base_dir: Path) -> str:
    """Return a POSIX-style relative path from base_dir to target."""
    return os.path.relpath(target, base_dir).replace("\\", "/")


def format_target_path(target: Path, file_path: Path) -> str:
    """Return relative POSIX path if target is inside REPO_ROOT, else absolute POSIX."""
    try:
        target.resolve().relative_to(REPO_ROOT.resolve())
        return rel_posix(target.resolve(), file_path.parent.resolve())
    except ValueError:
        return target.resolve().as_posix()


def resolve_repo_target(suffix: str, reporting_dir: Path | None) -> Path | None:
    """Resolve a legacy in-repo suffix to an existing local Path."""
    clean = suffix.rstrip(",.;:")
    candidates: list[Path] = [
        REPO_ROOT / Path(clean),
        REPO_ROOT / "docs" / Path(clean),
    ]
    if clean == "references.bib":
        candidates.append(REPO_ROOT / "bibliography" / "references.bib")
        candidates.append(REPO_ROOT / "docs" / "writing" / "references.bib")
        if reporting_dir is not None:
            candidates.append(reporting_dir / "assets" / "references.bib")
    if clean.endswith("academic_task.tex") and reporting_dir is not None:
        candidates.append(reporting_dir / "templates" / "academic_task.tex")
    if (
        clean.endswith("template_fixed.docx") or clean.endswith("template.docx")
    ) and reporting_dir is not None:
        candidates.append(reporting_dir / "assets" / "template.docx")

    for candidate in candidates:
        if candidate.exists():
            return candidate
    return None


def iter_target_files() -> list[Path]:
    """Yield _quarto.yml and all .qmd/.yml/.yaml/.tex files under docs/."""
    files: list[Path] = []
    if QUARTO_CONFIG.is_file():
        files.append(QUARTO_CONFIG)
    if DOCS_DIR.is_dir():
        for path in sorted(DOCS_DIR.rglob("*")):
            if not path.is_file():
                continue
            if any(part in EXCLUDED_PARTS for part in path.parts):
                continue
            if path.suffix.lower() in TARGET_EXTENSIONS:
                files.append(path)
    return files


def process_file(
    file_path: Path, reporting_dir: Path | None, dry_run: bool
) -> tuple[int, int, bool]:
    """Rewrite legacy paths in a single file. Returns (replacements, errors, changed)."""
    original = file_path.read_text(encoding="utf-8", errors="replace")
    updated = original
    replacements = 0
    errors = 0

    def replace_repo_match(match: re.Match[str]) -> str:
        nonlocal replacements, errors
        raw_match = match.group(0)
        suffix = match.group(1)
        target = resolve_repo_target(suffix, reporting_dir)
        if target is None:
            logger.error(f"Unresolved repo target in {file_path}: {raw_match}")
            errors += 1
            return raw_match
        new_path = format_target_path(target, file_path)
        logger.info(
            f"[{'DRY-RUN' if dry_run else 'FIX'}] {file_path.relative_to(REPO_ROOT).as_posix()}: "
            f"{raw_match} -> {new_path}"
        )
        replacements += 1
        return new_path

    def replace_libs_match(match: re.Match[str]) -> str:
        nonlocal replacements, errors
        raw_match = match.group(0)
        suffix = match.group(1)
        if reporting_dir is None:
            logger.error(f"Cannot locate capital-workstation-libs for {file_path}: {raw_match}")
            errors += 1
            return raw_match
        target = reporting_dir / Path(suffix)
        if not target.exists():
            logger.error(f"Missing libs target in {file_path}: {target}")
            errors += 1
            return raw_match
        new_path = target.resolve().as_posix()
        logger.info(
            f"[{'DRY-RUN' if dry_run else 'FIX'}] {file_path.relative_to(REPO_ROOT).as_posix()}: "
            f"{raw_match} -> {new_path}"
        )
        replacements += 1
        return new_path

    updated = LEGACY_REPO_PATTERN.sub(replace_repo_match, updated)
    updated = LIBS_PATH_PATTERN.sub(replace_libs_match, updated)

    if file_path.resolve() == QUARTO_CONFIG.resolve():
        custom_yml = REPO_ROOT / "style" / "custom.yml"
        if not custom_yml.exists() and METADATA_BLOCK_PATTERN.search(updated):
            updated = METADATA_BLOCK_PATTERN.sub("\n", updated).rstrip() + "\n"
            logger.info(
                f"[{'DRY-RUN' if dry_run else 'FIX'}] _quarto.yml: "
                "removed missing metadata-files entry for style/custom.yml"
            )
            replacements += 1

    changed = updated != original
    if changed and not dry_run:
        file_path.write_text(updated, encoding="utf-8")

    return replacements, errors, changed


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Fix legacy Linux absolute paths and missing metadata references."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report planned replacements without modifying any files.",
    )
    args = parser.parse_args()

    reporting_dir = find_reporting_dir()
    if reporting_dir is not None:
        logger.info(f"Resolved ecs_quantitative reporting dir: {reporting_dir.as_posix()}")
    else:
        logger.warning("ecs_quantitative reporting dir could not be located.")

    total_replacements = 0
    total_errors = 0
    modified_files: list[str] = []

    for file_path in iter_target_files():
        rep, err, changed = process_file(file_path, reporting_dir, dry_run=args.dry_run)
        total_replacements += rep
        total_errors += err
        if changed:
            modified_files.append(file_path.relative_to(REPO_ROOT).as_posix())

    logger.info(
        f"Summary ({'DRY-RUN' if args.dry_run else 'APPLIED'}): "
        f"{total_replacements} replacement(s) across {len(modified_files)} file(s), "
        f"{total_errors} error(s)."
    )
    for item in modified_files:
        logger.info(f"  [MODIFIED] {item}")

    return 1 if total_errors > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())

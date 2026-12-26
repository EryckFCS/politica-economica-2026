"""Render PDFs for all Quarto vaults and sub-vaults into each vault's root directory."""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
from pathlib import Path

import yaml
from loguru import logger

REPO_ROOT = Path(__file__).resolve().parents[1]
VAULTS_DIR = REPO_ROOT / "docs" / "vaults"
ROOT_QUARTO_CONFIG = REPO_ROOT / "_quarto.yml"

FRONTMATTER_RE = re.compile(r"\A---\s*\r?\n(.*?)\r?\n---(?:\s*\r?\n|\Z)", re.DOTALL)
OUTPUT_CREATED_RE = re.compile(r"Output created:\s*(.+)")

SKIP_DIRS = {
    "chapters",
    "drafts",
    "notes",
    "assets",
    "data",
    "logs",
    "scripts",
    "evidencia",
    "templates",
    "plantilla_temporal",
    "dist",
    ".git",
    ".quarto",
}
SKIP_PREFIXES = ("_files", "_cache")


def is_non_empty_qmd(path: Path) -> bool:
    """Return True if path is a non-empty .qmd file."""
    return path.is_file() and path.suffix.lower() == ".qmd" and bool(
        path.read_text(encoding="utf-8", errors="replace").strip()
    )


def parse_pdf_output_name(qmd_path: Path) -> str:
    """Return format.pdf.output-file from YAML frontmatter, or <stem>.pdf."""
    text = qmd_path.read_text(encoding="utf-8", errors="replace")
    match = FRONTMATTER_RE.match(text)
    if match:
        try:
            data = yaml.safe_load(match.group(1))
            if isinstance(data, dict):
                fmt = data.get("format")
                if isinstance(fmt, dict):
                    pdf_cfg = fmt.get("pdf")
                    if isinstance(pdf_cfg, dict):
                        out_file = pdf_cfg.get("output-file")
                        if isinstance(out_file, str) and out_file.strip():
                            return out_file.strip()
        except yaml.YAMLError as exc:
            logger.warning(f"Could not parse YAML frontmatter in {qmd_path}: {exc}")
    return f"{qmd_path.stem}.pdf"


def should_skip_dir(name: str) -> bool:
    if name in SKIP_DIRS or name.startswith("."):
        return True
    return any(name.endswith(sfx) for sfx in SKIP_PREFIXES)


def discover_targets(vault_filter: str | None = None) -> list[tuple[Path, Path]]:
    """Discover (vault_dir, qmd_path) targets across docs/vaults."""
    targets: list[tuple[Path, Path]] = []
    seen: set[Path] = set()

    def add_target(vault_dir: Path, qmd_path: Path) -> None:
        resolved = qmd_path.resolve()
        if resolved not in seen and is_non_empty_qmd(qmd_path):
            seen.add(resolved)
            targets.append((vault_dir, qmd_path))

    if not VAULTS_DIR.is_dir():
        return targets

    for vault_dir in sorted(VAULTS_DIR.iterdir()):
        if not vault_dir.is_dir() or vault_dir.name.startswith("."):
            continue
        if vault_filter and vault_dir.name != vault_filter:
            continue

        # 1. Direct .qmd files in vault root
        for qmd in sorted(vault_dir.glob("*.qmd")):
            add_target(vault_dir, qmd)

        # 2. Standalone sub-vault directories (exclude fragment/asset dirs)
        for child in sorted(vault_dir.iterdir()):
            if not child.is_dir() or should_skip_dir(child.name):
                continue
            for qmd in sorted(child.rglob("*.qmd")):
                rel_parts = qmd.relative_to(child).parts[:-1]
                if any(should_skip_dir(part) for part in rel_parts):
                    continue
                add_target(vault_dir, qmd)

        # 3. Special standalone deliverables inside u1-aa-01-policy-formulation/chapters
        policy_chapters = vault_dir / "chapters"
        if vault_dir.name == "u1-aa-01-policy-formulation" and policy_chapters.is_dir():
            for sub in (
                "00-readings",
                "01-class-workshop",
                "02-autonomous-learning",
            ):
                sub_dir = policy_chapters / sub
                if sub_dir.is_dir():
                    for qmd in sorted(sub_dir.glob("*.qmd")):
                        add_target(vault_dir, qmd)
            app_idx = policy_chapters / "03-conceptual-framework-application" / "index.qmd"
            if app_idx.is_file():
                add_target(vault_dir, app_idx)

    return targets


def destination_pdf_path(vault_dir: Path, qmd_path: Path, pdf_name: str, used: set[Path]) -> Path:
    """Compute a collision-free destination path in vault_dir."""
    is_nested_index = qmd_path.parent.resolve() != vault_dir.resolve() and pdf_name == "index.pdf"
    if is_nested_index:
        candidate_name = f"{qmd_path.parent.name}_{pdf_name}"
    else:
        candidate_name = pdf_name

    dest = vault_dir / candidate_name
    if dest.resolve() in used:
        prefix = qmd_path.parent.name
        dest = vault_dir / f"{prefix}_{candidate_name}"
    used.add(dest.resolve())
    return dest


def locate_output_pdf(
    qmd_path: Path, qmd_rel: Path, pdf_name: str, combined_output: str
) -> Path | None:
    """Locate the PDF produced by Quarto."""
    candidates = [
        REPO_ROOT / "reports" / "site" / qmd_rel.parent / pdf_name,
        REPO_ROOT / "_site" / qmd_rel.parent / pdf_name,
        qmd_path.parent / pdf_name,
        REPO_ROOT / "dist" / pdf_name,
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate

    for line in reversed(combined_output.splitlines()):
        match = OUTPUT_CREATED_RE.search(line)
        if match:
            raw_path = match.group(1).strip()
            c1 = Path(raw_path)
            if c1.is_absolute() and c1.is_file():
                return c1
            for base in (REPO_ROOT, qmd_path.parent):
                c2 = (base / raw_path).resolve()
                if c2.is_file():
                    return c2

    return None


def render_target(vault_dir: Path, qmd_path: Path, dest_pdf: Path) -> tuple[bool, str]:
    """Render a single QMD file to PDF and move it to dest_pdf."""
    qmd_rel = qmd_path.relative_to(REPO_ROOT)
    pdf_name = parse_pdf_output_name(qmd_path)

    if ROOT_QUARTO_CONFIG.is_file():
        cmd = ["quarto", "render", qmd_rel.as_posix(), "--to", "pdf"]
        cwd = REPO_ROOT
    else:
        cmd = ["quarto", "render", qmd_path.name, "--to", "pdf"]
        cwd = qmd_path.parent

    logger.info(
        f"Rendering {qmd_rel.as_posix()} -> {dest_pdf.relative_to(REPO_ROOT).as_posix()}"
    )
    proc = subprocess.run(
        cmd,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    combined = f"{proc.stdout}\n{proc.stderr}"
    if proc.returncode != 0:
        tail = "\n".join(combined.strip().splitlines()[-20:])
        logger.error(f"FAILED {qmd_rel.as_posix()} (exit {proc.returncode}):\n{tail}")
        return False, f"exit {proc.returncode}"

    produced = locate_output_pdf(qmd_path, qmd_rel, pdf_name, combined)
    if produced is None:
        logger.error(f"FAILED {qmd_rel.as_posix()}: output PDF not found ({pdf_name})")
        return False, "output PDF not found"

    if produced.resolve() != dest_pdf.resolve():
        dest_pdf.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(produced), str(dest_pdf))

    size_kb = dest_pdf.stat().st_size / 1024
    logger.info(f"OK {dest_pdf.relative_to(REPO_ROOT).as_posix()} ({size_kb:.1f} KB)")
    return True, f"{size_kb:.1f} KB"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Render PDFs for all Quarto vaults and sub-vaults into each vault root."
    )
    parser.add_argument(
        "--vault",
        default=None,
        help="Optional vault directory name to render only that vault.",
    )
    args = parser.parse_args()

    targets = discover_targets(vault_filter=args.vault)
    if not targets:
        logger.warning("No rendering targets found.")
        return 1

    logger.info(f"Discovered {len(targets)} PDF target(s).")
    used_destinations: set[Path] = set()
    succeeded: list[str] = []
    failed: list[str] = []

    for vault_dir, qmd_path in targets:
        pdf_name = parse_pdf_output_name(qmd_path)
        dest_pdf = destination_pdf_path(vault_dir, qmd_path, pdf_name, used_destinations)
        rel_str = qmd_path.relative_to(REPO_ROOT).as_posix()
        ok, detail = render_target(vault_dir, qmd_path, dest_pdf)
        if ok:
            succeeded.append(f"{rel_str} -> {dest_pdf.name} ({detail})")
        else:
            failed.append(f"{rel_str} ({detail})")

    logger.info(f"Summary: {len(succeeded)} succeeded, {len(failed)} failed.")
    for item in succeeded:
        logger.info(f"  [OK] {item}")
    for item in failed:
        logger.error(f"  [FAIL] {item}")

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""batch_process.py — 批量 PDF→Skills 处理器 (v7.5)

功能:
  - 递归遍历 PDF 源目录，镜像输出目录结构
  - Mode A (默认): 跳过已完成的 PDF (_COMPLETED.json 存在)
  - Mode B: 强制清除旧输出并重新生成
  - 自动判断 full.md 时间戳决定是否跳过 MinerU

用法:
  python batch_process.py                  # Mode A, 使用 config.json 中的路径
  python batch_process.py --mode B         # Mode B, 强制重建
  python batch_process.py --pdf-dir <dir>  # 覆盖 PDF 源目录
  python batch_process.py --output-dir <dir> # 覆盖输出目录
  python batch_process.py --dry-run        # 只列出会处理的文件, 不执行
"""
import argparse, json, shutil, subprocess, sys, time
from datetime import datetime
from pathlib import Path
from pdf2skills.client import reset_provider


def load_config():
    """加载 config.json (从脚本所在目录或父目录查找)。"""
    for base in [Path(__file__).resolve().parent, Path.cwd()]:
        cf = base / "config.json"
        if cf.exists():
            return json.loads(cf.read_text(encoding="utf-8"))
    raise FileNotFoundError("config.json not found")


def check_completed(output_dir: Path, translate_only: bool = False) -> bool:
    """检查 _COMPLETED.json 是否存在且 status=completed。
    translate_only=True → 检查 full_cn.md 是否存在。
    其他模式 → 若 mode=="translate" 则不跳过 (技能仍需提取)。"""
    marker = output_dir / "_COMPLETED.json"
    if not marker.exists():
        return False
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
        if data.get("status") != "completed":
            return False
        if translate_only:
            return True  # translate-only 模式：有标记即跳过
        # 非 translate-only 模式：mode=="translate" 表示技能未提取，不跳过
        if data.get("mode") == "translate":
            return False
        return True
    except Exception:
        return False


def should_skip_mineru(pdf_path: Path, output_dir: Path) -> bool:
    """判断是否可以跳过 MinerU: full.md 存在且比 PDF 新。"""
    full_md = output_dir / "full.md"
    if not full_md.exists():
        return False
    try:
        pdf_mtime = pdf_path.stat().st_mtime
        md_mtime = full_md.stat().st_mtime
        return md_mtime > pdf_mtime
    except OSError:
        return False


def clear_skills_output(output_dir: Path):
    """清除旧输出 (Mode B 使用)。"""
    for sub in ["chunks", "skus", "generated_skills"]:
        sp = output_dir / sub
        if sp.exists():
            shutil.rmtree(sp)
            print(f"    Cleared: {sub}/")
    marker = output_dir / "_COMPLETED.json"
    if marker.exists():
        marker.unlink()
        print(f"    Cleared: _COMPLETED.json")


def run_pipeline(pdf_path: Path, output_dir: Path, skip_mineru: bool,
                  translate_only: bool = False, skills_only: bool = False):
    """调用 pdf2skills.pipeline 处理单个 PDF。"""
    output_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        sys.executable, "-m", "pdf2skills.pipeline",
        str(pdf_path),
        "--output", str(output_dir),
    ]
    if skip_mineru:
        cmd.append("--skip-mineru")
    if translate_only:
        cmd.append("--translate-only")
    if skills_only:
        cmd.append("--skills-only")

    mode_str = "translate-only" if translate_only else ("skills-only" if skills_only else "full")
    print(f"  [{datetime.now().strftime('%H:%M:%S')}] Processing ({mode_str}): {pdf_path.name}")
    if skip_mineru:
        print(f"    (skipping MinerU — full.md is newer than PDF)")

    result = subprocess.run(cmd, cwd=str(Path(__file__).resolve().parent))
    if result.returncode == 0:
        print(f"    [OK]")
    else:
        print(f"    [FAILED] exit code: {result.returncode}")


def check_translated(output_dir: Path) -> bool:
    """检查 full_cn.md 是否存在且比 full.md 新 (translate-only 完成标记)。"""
    full_cn = output_dir / "full_cn.md"
    full_md = output_dir / "full.md"
    if not full_cn.exists():
        return False
    if not full_md.exists():
        return True  # 有译文, 原文可能被删了
    return full_cn.stat().st_mtime > full_md.stat().st_mtime


def walk_and_process(pdf_root: Path, output_root: Path, mode: str, dry_run: bool = False,
                     translate_only: bool = False, skills_only: bool = False):
    """递归遍历 PDF 源目录，处理每个 PDF。"""
    pdf_files = sorted(pdf_root.rglob("*.pdf"))
    total = len(pdf_files)
    skipped = 0
    processed = 0
    failed = 0

    mode_label = "translate-only" if translate_only else ("skills-only" if skills_only else mode)
    print(f"PDF source: {pdf_root}")
    print(f"Output dir: {output_root}")
    print(f"Mode: {mode_label}")
    print(f"Found {total} PDF(s)")
    print()

    for i, pdf_file in enumerate(pdf_files):
        rel_path = pdf_file.relative_to(pdf_root)
        output_dir = output_root / rel_path.parent / pdf_file.stem

        # #6: 每个 PDF 前重置 provider 状态 (允许重试 primary)
        reset_provider()

        print(f"[{i+1}/{total}] {rel_path}")

        # 完成检查: translate-only 看 full_cn.md, 其他看 _COMPLETED.json
        if mode == "A":
            is_done = check_translated(output_dir) if translate_only else check_completed(output_dir, translate_only=translate_only)
            if is_done:
                print(f"  SKIP (already {'translated' if translate_only else 'completed'})")
                skipped += 1
                continue

        # Mode B: 清除旧输出
        if mode == "B":
            clear_skills_output(output_dir)

        if dry_run:
            skip_m = should_skip_mineru(pdf_file, output_dir)
            print(f"  [DRY RUN] would process (skip_mineru={skip_m}, {mode_label})")
            processed += 1
            continue

        skip_mineru = should_skip_mineru(pdf_file, output_dir)

        t0 = time.time()
        run_pipeline(pdf_file, output_dir, skip_mineru,
                     translate_only=translate_only, skills_only=skills_only)
        elapsed = time.time() - t0

        is_done = check_translated(output_dir) if translate_only else check_completed(output_dir, translate_only=translate_only)
        if is_done:
            processed += 1
            print(f"  Completed in {elapsed:.0f}s")
        else:
            failed += 1
            print(f"  Pipeline incomplete — may have failed")

    # Summary
    print()
    print(f"{'='*50}")
    print(f"Done. Total: {total} | Processed: {processed} | Skipped: {skipped} | Failed: {failed}")


def main():
    cfg = load_config()
    paths = cfg.get("paths", {})

    pdf_default = paths.get("pdf_source_dir", str(Path.cwd()))
    output_default = paths.get("skills_output_dir", str(Path.cwd() / "skills_output"))

    p = argparse.ArgumentParser(description="pdf2skills v7.5 — Batch PDF→Skills + Translation")
    p.add_argument("--mode", choices=["A", "B"], default="A",
                   help="A=skip completed (default), B=force rebuild")
    p.add_argument("--pdf-dir", default=pdf_default,
                   help=f"PDF source directory (default: {pdf_default})")
    p.add_argument("--output-dir", default=output_default,
                   help=f"Skills output directory (default: {output_default})")
    p.add_argument("--dry-run", action="store_true",
                   help="List files that would be processed, don't execute")
    p.add_argument("--translate-only", action="store_true",
                   help="Only MinerU + Translate, skip skill extraction")
    p.add_argument("--skills-only", action="store_true",
                   help="Only skill extraction from existing full.md")
    a = p.parse_args()

    pdf_root = Path(a.pdf_dir).resolve()
    output_root = Path(a.output_dir).resolve()

    if not pdf_root.exists():
        print(f"ERROR: PDF source directory not found: {pdf_root}")
        sys.exit(1)

    walk_and_process(pdf_root, output_root, a.mode, a.dry_run,
                     translate_only=a.translate_only, skills_only=a.skills_only)


if __name__ == "__main__":
    main()

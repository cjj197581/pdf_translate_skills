# CLAUDE.md — pdf2skills v7.5

## Overview

pdf2skills v7.5 — LLM-powered PDF→Skills pipeline with multi-provider LLM support, Chinese translation, and batch processing.

- **Root:** `E:\AI\Test\Test_PDF2Skills\python\`
- **Config:** `config.json` (LLM providers, MinerU, paths, pipeline params)
- **Venv:** `.venv/` (Python 3.14, openai, mineru-open-sdk, numpy, scikit-learn, markdown-it-py)
- **Memory:** `C:\Users\CJJ_X2\.claude\projects\E--AI-Test-Test-PDF2Skills\memory\` (18 entries)
- **Original (archived):** `E:\AI\Test\Test_PDF2Skills\Github下载的程序\pdf2skills-main\`

## Quick Start

```bash
cd "E:\AI\Test\Test_PDF2Skills\python"
.venv\Scripts\activate

# Translate only (PDF → Chinese MD + DOCX)
python -m pdf2skills.pipeline "paper.pdf" --translate-only

# Skills only (from existing full.md)
python -m pdf2skills.pipeline "paper.pdf" --skills-only --skip-mineru

# Full pipeline (Translate + Skills + DOCX)
python -m pdf2skills.pipeline "paper.pdf"

# Batch translate all PDFs
python batch_process.py --translate-only

# Batch skills
python batch_process.py

# Preview (no execution)
python batch_process.py --dry-run
```

## Architecture

```
pdf2skills/           # 13 modules
├── pipeline.py       # 9-stage orchestrator + 3 modes (translate/skills/full)
├── mineru.py         # PDF→MD (MinerU API, 100pp batches, resume)
├── translator.py     # ★ S2: Two-Phase LLM translation (glossary + chunks)
├── llm_extract.py    # LLM SKU extraction (few-shot, parallel, JSON repair, LaTeX)
├── skill_gen.py      # Skill grouping + SKILL.md generation
├── review.py         # LLM quality review + auto-fix
├── summary.py        # ★ S8: Chinese summary report generation
├── html_export.py    # ★ Summary → HTML with sidebar TOC + KaTeX
├── md2docx.py        # ★ MD→DOCX (Pandoc + 11-step post-processing)
├── fix_headings.py   # ★ Fix flat heading hierarchy
├── verify_headings.py# ★ Verify heading structure
├── density.py        # NLP density scoring + LLM calibration
├── fusion.py         # Knowledge fusion (similarity + tag normalization)
├── client.py         # Multi-provider LLM with auto-fallback
├── config.py         # JSON config loader (env > config.json > defaults)
src/                  # CLI subprocess dependencies
├── cli.py            # density, calibrate, similarity subcommands
└── nlp/density.py    # NLP density analyzer (3-dimension)
```

## Pipeline Flow (v7.5)

```
S1 MinerU → S2 Translate → S3 Chunk → S4 Density → S5 SKU
→ S6 Fusion → S7 Skill → S8 Review → S9 Summary → _COMPLETED.json
```

## Three Modes

| Mode | CLI | Stages | Output |
|------|-----|--------|--------|
| Translate | `--translate-only` | S1→S2 | full.md + full_cn.md |
| Skills | `--skills-only` | S3→S9 | skills + summary |
| Full | (default) | S1→S9 | everything |

## LLM Providers

| Provider | Model | URL | Parallel | Config Key |
|----------|-------|-----|----------|-----------|
| qwen (default) | qwen3.5-35b-mxfp4-moe | http://hmb.dsmynas.com:8082/v1 | 1 | `llm.providers.qwen` |
| deepseek (fallback) | deepseek-v4-pro | https://api.deepseek.com | 2 | `llm.providers.deepseek` |

Switch: change `llm.provider` in config.json. Auto-fallback on failure.

## Key Config

```json
{
  "paths": {
    "pdf_source_dir": "E:/AI/Test/Test_PDF2Skills/pdf",
    "skills_output_dir": "E:/AI/Test/Test_PDF2Skills/skills_output"
  },
  "pipeline": {
    "density_adaptive": true,
    "quality_threshold": 0.5,
    "batch_pages": 100
  }
}
```

## Known Issues

| Issue | Status | Workaround |
|-------|--------|-----------|
| Density LLM calibration empty | Open | NLP fallback works; per-chunk scoring may help |
| Tag normalization empty | Open | 3 retries; non-blocking |
| Qwen JSON error ~36% | Open | All recovered by repair_json retry |
| CJK path overflow | Mitigated | `/e/tmp_md` short path |
| spaCy model unavailable | Mitigated | Graceful degrade, logged warning |

## Performance Benchmarks (Zhang 2017, 300pp)

| Metric | DeepSeek | Qwen |
|--------|----------|------|
| Chunks→SKUs→Skills | 107→42→19 | 107→127→37 |
| Time | 72 min | 80 min |
| Tokens | 556K | 1360K |
| Review Score | 7.2 | 6.2 |
| JSON Errors | 5 (12%) | 39 (36%) |

## Batch Processing Modes

| Mode | Trigger | Action |
|------|---------|--------|
| A (default) | `_COMPLETED.json` exists | Skip |
| B (force) | `_COMPLETED.json` exists | Clear + rebuild |
| Auto | full.md missing | Full pipeline |
| Auto | full.md newer than PDF | Skip MinerU |

## Key Design Decisions

- `_COMPLETED.json` marker > folder existence check (prevents partial-state false positives)
- Output dir naming = PDF filename stem (no `_output` suffix)
- Directory structure mirrored from source to output
- `</think>` prefix stripped in `call_llm_with_retry` (all LLM calls)
- Formula detection: 30+ LaTeX patterns + plain-text fallback (0.6 weight)
- Density: 0.6 × mean threshold (adaptive, prevents over-filtering)

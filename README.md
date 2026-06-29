# pdf2skills v7.5 — LLM-Powered PDF → AI Skills + Chinese Translation Pipeline

**pdf2skills** converts academic PDFs (weather radar, remote sensing, engineering) into **structured AI Skills** (SKILL.md format for Claude Code) and **professional Chinese translations** (Word/HTML/Markdown).

> Built on the original [pxb988/pdf2skills](https://github.com/pxb988/pdf2skills) framework. Extended through 7 major versions with 80+ bug fixes, 14 modules, 9 pipeline stages, and 3 operating modes.

## Table of Contents

- [Features](#features)
- [Quick Start](#quick-start)
- [Installation](#installation)
- [Configuration](#configuration)
- [Usage Guide](#usage-guide)
- [Pipeline Architecture](#pipeline-architecture)
- [DOCX Post-Processing](#docx-post-processing)
- [LLM Architecture](#llm-architecture)
- [Batch Processing](#batch-processing)
- [Output Structure](#output-structure)
- [Troubleshooting](#troubleshooting)
- [Design Decisions & Lessons](#design-decisions--lessons)
- [Performance Benchmarks](#performance-benchmarks)
- [License](#license)

## Features

| Feature | Implementation |
|---------|---------------|
| **PDF→Markdown** | MinerU Precision Extract API, 100-page batches, resume support |
| **Two-Phase Translation** | Glossary extraction → term-constrained LLM translation (DeepSeek V4 Flash) |
| **Knowledge Extraction** | LLM few-shot SKU extraction with JSON repair, parallel processing (DeepSeek V4 Pro) |
| **Skill Generation** | Semantic clustering → SKILL.md files |
| **Quality Review** | LLM scoring + missed-topic detection + auto-fix |
| **DOCX Generation** | Pandoc + 12-step post-processing (heading dedup, table centering, image auto-shrink, keyboard shortcuts) |
| **3 Pipeline Modes** | Translate-only / Skills-only / Full pipeline |
| **Batch Processing** | Directory mirroring, `_COMPLETED.json` markers, resume on failure |
| **Multi-LLM** | DeepSeek + Qwen dual provider, auto-fallback, 7 task-specific model assignments |

## Quick Start

```bash
# 1. Install
git clone https://github.com/YOUR_USERNAME/pdf2skills.git
cd pdf2skills
pip install -r requirements.txt

# 2. Configure — edit config.json with your API keys
cp config.json config.local.json  # override with your keys

# 3. Translate a PDF
python -m pdf2skills.pipeline "paper.pdf" --translate-only

# 4. Extract skills from an already-translated PDF
python -m pdf2skills.pipeline "paper.pdf" --skills-only --skip-mineru

# 5. Run full pipeline (translate + skills)
python -m pdf2skills.pipeline "paper.pdf"
```

## Installation

### Prerequisites

- **Python** 3.12+
- **Pandoc** 3.x — download from [pandoc.org](https://pandoc.org/installing.html)
  - Required for MD→DOCX conversion with LaTeX formula rendering
  - Verify: `pandoc --version`
- **MinerU API token** — register at [mineru.net](https://mineru.net)
- **DeepSeek API key** — register at [platform.deepseek.com](https://platform.deepseek.com)

### Setup

```bash
# Clone the repository
git clone https://github.com/YOUR_USERNAME/pdf2skills.git
cd pdf2skills

# Create virtual environment
python -m venv .venv

# Activate (Windows)
.venv\Scripts\activate

# Activate (macOS/Linux)
source .venv/bin/activate

# Install dependencies
pip install -r requirements.txt
```

### Dependencies

```
openai>=1.0                    # OpenAI-compatible LLM client
mineru-open-sdk>=0.2.5         # MinerU PDF extraction
numpy, scikit-learn             # NLP density analysis
markdown-it-py>=4.2.0           # Markdown→HTML conversion
spacy>=3.7 (optional)           # NLP tokenization (graceful fallback if missing)
python-docx                     # DOCX read/write
lxml                            # DOCX XML manipulation
```

## Configuration

All settings are in `config.json` (~80 options across 10 sections). Create a `config.local.json` to override values without modifying the template.

### config.json Structure

```json
{
  "paths": {
    "pdf_source_dir": "E:/path/to/your/pdfs",
    "skills_output_dir": "E:/path/to/output"
  },

  "api": {
    "mineru": {
      "token": "your-mineru-api-token",
      "base_url": "https://mineru.net/api/v4"
    }
  },

  "llm": {
    "provider": "deepseek",
    "auto_fallback": true,

    "providers": {
      "deepseek": {
        "api_key": "sk-your-deepseek-key",
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-v4-pro",
        "max_concurrent_api_calls": 2
      },
      "qwen": {
        "api_key": "your-qwen-key",
        "base_url": "http://your-server:8082/v1",
        "model": "qwen3.5-35b-mxfp4-moe",
        "max_concurrent_api_calls": 1,
        "is_thinking_model": true
      }
    },

    "task_model": {
      "translation": "deepseek-v4-flash",
      "glossary": "deepseek-v4-flash",
      "density": "deepseek-v4-flash",
      "fusion": "deepseek-v4-flash",
      "skill_group": "deepseek-v4-flash",
      "review": "deepseek-v4-flash",
      "extraction": "deepseek-v4-pro",
      "summary": "deepseek-v4-pro"
    }
  },

  "pipeline": {
    "batch_pages": 100,
    "max_chunk_chars": 25000,
    "quality_threshold": 0.5,
    "density_adaptive": true,
    "density_skip_below": 20,
    "sku_target": {
      "small": [15, 25],
      "medium": [30, 60],
      "large": [50, 90],
      "xlarge": [80, 140]
    }
  },

  "chunking": {
    "min_heading_length": 3,
    "para_min_chars": 80,
    "lv2_split_threshold": 2000,
    "heading_chunk_min_chars": 100,
    "split_search_range": 20,
    "sub_chunk_min_chars": 80,
    "token_estimation_factor": 2,
    "heading_threshold": 3
  }
}
```

### Key Config Sections

| Section | Purpose |
|---------|---------|
| `paths` | Source PDF directory and output root |
| `api.mineru` | MinerU PDF extraction token |
| `llm.providers` | LLM API keys and endpoints |
| `llm.task_model` | Model assignment per task (Flash for cheap tasks, Pro for quality) |
| `pipeline` | Batch sizes, quality thresholds, SKU targets by document size |
| `chunking` | Heading detection, split thresholds, min/max chunk sizes |

### Environment Variables

You can also set API keys via environment variables (overrides config.json):

```bash
set DEEPSEEK_API_KEY=sk-xxx        # Windows
export DEEPSEEK_API_KEY=sk-xxx     # macOS/Linux
```

## Usage Guide

### CLI Modes

```bash
# Translate only (S1 MinerU → S2 Translation → DOCX)
python -m pdf2skills.pipeline "paper.pdf" --translate-only

# Skills only (S3→S9 from existing full.md)
python -m pdf2skills.pipeline "paper.pdf" --skills-only --skip-mineru

# Full pipeline (S1→S9: Translate + Skills)
python -m pdf2skills.pipeline "paper.pdf"

# Skip translation (use existing English full.md for skills)
python -m pdf2skills.pipeline "paper.pdf" --skip-translate

# Skip certain stages
python -m pdf2skills.pipeline "paper.pdf" --skip-density --skip-fusion

# Disable parallel LLM calls
python -m pdf2skills.pipeline "paper.pdf" --no-parallel

# Dry run (estimate cost and time)
python -m pdf2skills.pipeline "paper.pdf" --dry-run

# Auto-fix after review
python -m pdf2skills.pipeline "paper.pdf" --auto-fix

# Specify output directory
python -m pdf2skills.pipeline "paper.pdf" --output "path/to/output"
```

### Batch Processing

```bash
# Mode A (default): skip already-completed PDFs
python batch_process.py --translate-only

# Mode B: force rebuild all
python batch_process.py --translate-only --mode B

# Dry run: preview without execution
python batch_process.py --dry-run

# Skills-only batch
python batch_process.py --skills-only
```

### Convenience Scripts (Windows)

```
run_对PDF目录下的文件进行中文翻译.bat              # Batch translate all PDFs
run_对PDF目录下的文件进行中文翻译+自动技能提取.bat  # Full pipeline on all PDFs
```

## Pipeline Architecture

### 9-Stage Flow

```
S1  MinerU API          → full.md              (PDF→Markdown, 100pp batches)
S1.5 Heading Fix        → full.md updated      (fix flat heading hierarchy)
S2  Translate (Flash)   → full_cn.md            (Two-Phase LLM translation)
S3  Chunk               → chunks/               (heading-based splitting)
S4  Density (Flash)     → density_scores.json   (NLP scoring + LLM calibration)
S5  SKU (Pro)           → skus/                 (LLM knowledge extraction)
S6  Fusion (Flash)      → fused SKUs            (similarity + tag normalization)
S7  Skill (Flash)       → generated_skills/     (semantic clustering → SKILL.md)
S8  Review (Flash)      → review_*.md           (quality scoring + missed topics)
S9  Summary (Pro)       → summary_*.md + .html  (Chinese report + HTML TOC)
    _COMPLETED.json      → completion marker     (prevents partial-state re-runs)
```

### Module Map

| Module | Responsibility | Key Algorithm |
|--------|---------------|---------------|
| `pipeline.py` | Orchestration, mode control, state management | `_COMPLETED.json` marker |
| `mineru.py` | PDF→MD via MinerU API + heading-based chunking | 100pp batches, H1/H2/H3 splitting |
| `translator.py` | Two-Phase LLM translation | Glossary extraction → term-constrained translate |
| `llm_extract.py` | LLM SKU extraction | Few-shot prompt, 3-layer JSON repair, parallel |
| `density.py` | NLP density scoring | 3-dimension (logic/entity/structure) + LLM calibration |
| `fusion.py` | Knowledge fusion | Similarity bucketing + tag normalization |
| `skill_gen.py` | Skill grouping | LLM semantic clustering → SKILL.md |
| `review.py` | Quality review | Scoring rubric + missed-topic detection + auto-fix |
| `summary.py` | Chinese report generation | Structured summary in Markdown |
| `html_export.py` | HTML report | Sidebar TOC + KaTeX formulas + warm-brown theme |
| `md2docx.py` | DOCX generation | Pandoc + 12-step post-processing |
| `fix_headings.py` | Heading hierarchy fix | Numbered→level assignment, unnumbered→classification |
| `verify_headings.py` | Heading validation | Structure checks, HTML report |
| `client.py` | LLM client | Multi-provider, auto-fallback, rate limiting |

### Translation Engine

The Two-Phase translation pipeline:

1. **Phase 1 — Glossary Extraction**: Samples 8 chunks across the document, extracts professional terminology with Chinese translations. Output: `{英文术语: 中文翻译(英文缩写)}`.

2. **Phase 2 — Term-Constrained Translation**: Each chunk is translated with the glossary as system prompt context. Only matching terms (present in the chunk) are injected to keep prompts lean.

Key rules enforced in the system prompt:
- Preserve all Markdown formatting
- Don't translate code blocks (only comments)
- Keep formulas `$...$` / `$$...$$` intact
- Keep names, institutions, references in English
- Translate tables cell-by-cell
- Don't add English-in-parentheses for common terms

### Quality Safeguards

Each translated chunk goes through:
- **API retry** (3 attempts, exponential backoff)
- **"Too short" detection**: output < 25% of input → retry
- **"Repetition" detection**: output > 2.5× input → retry
- **Temperature annealing**: 0.2 → 0.35 → 0.5 across retries
- **Failure fallback**: keep original English (no content loss)

Post-translation verification:
- Line count comparison (warn if >5% difference)
- LaTeX integrity ($$ pairing, brace balance, \begin/\end matching)
- Chinese-in-math detection

## DOCX Post-Processing

The MD→DOCX pipeline uses Pandoc with a reference template, followed by 12 post-processing steps:

### Preprocessing (before Pandoc)

- **Heading number dedup**: Strip manual numbers (1., 2.1, I., II.) that would duplicate Word auto-numbering. Letter-numbered headings (a., b., A.) are preserved. Unnumbered headings (Abstract, TOC) don't participate in the counter.

### 12 Post-Processing Steps

| # | Step | Detail |
|---|------|--------|
| 1 | English title insertion | 18pt centered bold, style 125 |
| 2 | Chinese title formatting | Same format as English title |
| 3 | Inter-title style cleanup | Paragraphs between titles → style 125 |
| 4 | Abstract → H1 | Promotes "摘要" / "ABSTRACT" paragraph |
| 5 | Heading promotion | H2→H1, H3→H2, H4→H3, H5→H4 |
| 6 | Spacing before headings | H1=2 blank lines, H2=1, H3=1 (style 125) |
| 7 | Spacing after images | 2 blank paragraphs after each image |
| 8 | **Image auto-shrink** | Images >85% available width → scaled to 85% (15% reduction) |
| 9 | Soft break → paragraph | `<w:br/>` → `</w:p><w:p>` with deep copy |
| 10 | **Table formatting** | Centered + header bold + gray borders (no zebra striping) |
| 11 | Body text style | All non-heading paragraphs → style 125 (Ctrl+Alt+`) |
| 12 | Shortcut injection | customizations.xml triple registration |

### Template & Shortcuts

The included `20260501_文件模版.docx` provides:
- Heading styles (H1-H5) with auto-numbering
- Style 125 = Ctrl+Alt+` (body text + 1.25× line spacing)
- customizations.xml registered in Content_Types + .rels

> **Lesson learned**: `python-docx save()` strips customizations.xml. It must be injected as the **final** step via raw ZIP manipulation, with triple registration (file + Content_Types + .rels reference).

### Translation Output Organization

After DOCX generation, the pipeline automatically:
1. Creates a `翻译/` subfolder
2. Moves DOCX → `翻译/<PDF-name>（中文版）.docx`
3. Copies the original PDF → `翻译/<PDF-name>.pdf`

> On Windows, paths exceeding 260 characters use `\\?\` extended-length prefix.

## LLM Architecture

### Provider Configuration

| Provider | Model | Typical Use | Concurrency |
|----------|-------|-------------|-------------|
| **deepseek** | deepseek-v4-pro | SKU extraction, summaries | 2 |
| **deepseek** | deepseek-v4-flash | Translation, density, fusion, skills, review | 2 |
| **qwen** (fallback) | qwen3.5-35b-mxfp4-moe | Auto-fallback if DeepSeek unavailable | 1 |

### Task-Model Assignment

| Task | Model | Rationale |
|------|-------|-----------|
| Translation | Flash | High volume, cost-sensitive (~60% cheaper than Pro) |
| Glossary extraction | Flash | Small prompts, simple JSON output |
| Density calibration | Flash | Small calibration samples |
| Knowledge fusion | Flash | Tag normalization, few tokens |
| Skill grouping | Flash | Semantic clustering, moderate tokens |
| Quality review | Flash | Scoring + missed topics |
| SKU extraction | **Pro** | Requires deep reasoning about document content |
| Summary report | **Pro** | Needs high-quality Chinese writing |

### Auto-Fallback

When the primary provider fails verification (lightweight API probe):
1. Primary provider is marked as failed
2. All subsequent calls route to the fallback provider
3. `reset_provider()` is called before each PDF in batch mode (allows retry)

### Thinking Model Handling

Qwen's thinking models prefix output with `<｜end▁of▁thinking｜>

<｜｜DSML｜｜tool_calls>
<｜｜DSML｜｜invoke name="Write">
<｜｜DSML｜｜parameter name="content" string="true"># pdf2skills v7.5 — LLM 驱动的 PDF → AI Skills + 中文翻译 工业化流水线

**pdf2skills** 可将学术 PDF（气象雷达、遥感、工程技术等）自动转化为 **结构化 AI 技能**（SKILL.md 格式，Claude Code 直接可用）和 **专业中文译文**（Word / HTML / Markdown 三种格式输出）。

> 基于 [pxb988/pdf2skills](https://github.com/pxb988/pdf2skills) 框架深度扩展。历经 7 个大版本迭代、80+ 项问题修复、14 个核心模块、9 阶段流水线、3 种运行模式。

## 目录

- [功能概览](#功能概览)
- [快速开始](#快速开始)
- [安装说明](#安装说明)
- [配置详解](#配置详解)
- [使用指南](#使用指南)
- [流水线架构](#流水线架构)
- [DOCX 后处理](#docx-后处理)
- [LLM 架构](#llm-架构)
- [批量处理](#批量处理)
- [输出结构](#输出结构)
- [常见问题](#常见问题)
- [设计决策与经验教训](#设计决策与经验教训)
- [性能基准](#性能基准)
- [许可证](#许可证)

## 功能概览

| 功能 | 实现方式 |
|------|---------|
| **PDF→Markdown** | MinerU 高精度提取 API，100 页分批，支持断点续传 |
| **Two-Phase 翻译** | 先提取全局术语表，再带术语约束进行精准 LLM 翻译 |
| **知识提取** | LLM Few-shot SKU 提取，3 层 JSON 修复，并行处理 |
| **技能生成** | 语义聚类 → SKILL.md 文件输出 |
| **质量审查** | LLM 综合评分 + 遗漏主题检测 + 自动修复 |
| **Word 文档** | Pandoc + 12 步后处理（编号去重、表格居中、图片缩小、快捷键注入） |
| **3 种模式** | 仅翻译 / 仅技能提取 / 完整流水线 |
| **批量处理** | 目录结构镜像 + `_COMPLETED.json` 完成标记 + 断点续传 |
| **多 LLM** | DeepSeek + Qwen 双 Provider，自动回退，7 个任务专属模型 |

## 快速开始

```bash
# 1. 克隆项目
git clone https://github.com/YOUR_USERNAME/pdf2skills.git
cd pdf2skills

# 2. 创建虚拟环境
python -m venv .venv
.venv\Scripts\activate          # Windows
source .venv/bin/activate       # macOS/Linux

# 3. 安装依赖
pip install -r requirements.txt

# 4. 配置 — 编辑 config.json，填入你的 API 密钥

# 5. 运行
python -m pdf2skills.pipeline "你的论文.pdf" --translate-only
```

## 安装说明

### 环境要求

| 组件 | 版本 | 说明 |
|------|------|------|
| Python | 3.12+ | 运行环境 |
| Pandoc | 3.x | MD→DOCX 转换（公式渲染 OMML） |
| MinerU Token | — | PDF 高精度提取，从 [mineru.net](https://mineru.net) 获取 |
| DeepSeek API Key | — | LLM 调用，从 [platform.deepseek.com](https://platform.deepseek.com) 获取 |

### 安装 Pandoc

```bash
# Windows: 下载安装包 https://pandoc.org/installing.html
# macOS:   brew install pandoc
# Linux:   sudo apt install pandoc

# 验证安装
pandoc --version
```

### 安装 Python 依赖

```bash
pip install -r requirements.txt
```

核心依赖：

```
openai>=1.0              # OpenAI 兼容的 LLM 客户端
mineru-open-sdk>=0.2.5   # MinerU PDF 提取 API
numpy, scikit-learn       # NLP 密度分析
markdown-it-py            # Markdown→HTML 转换
spacy (可选)              # NLP 分词（缺失时自动降级）
python-docx               # Word 文档读写
lxml                      # DOCX 底层 XML 操作
```

## 配置详解

所有配置集中在 `config.json` 文件中（约 80 项，10 个配置段）。建议创建 `config.local.json` 覆盖敏感信息。

### 完整配置示例

```json
{
  "paths": {
    "pdf_source_dir": "E:/你的路径/pdf",
    "skills_output_dir": "E:/你的路径/skills_output"
  },

  "api": {
    "mineru": {
      "token": "你的-mineru-token",
      "base_url": "https://mineru.net/api/v4"
    }
  },

  "llm": {
    "provider": "deepseek",
    "auto_fallback": true,

    "providers": {
      "deepseek": {
        "api_key": "sk-你的-deepseek-key",
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-v4-pro",
        "max_concurrent_api_calls": 2
      },
      "qwen": {
        "api_key": "你的-qwen-key",
        "base_url": "http://你的服务器:8082/v1",
        "model": "qwen3.5-35b-mxfp4-moe",
        "max_concurrent_api_calls": 1,
        "is_thinking_model": true
      }
    },

    "task_model": {
      "translation": "deepseek-v4-flash",
      "glossary": "deepseek-v4-flash",
      "density": "deepseek-v4-flash",
      "fusion": "deepseek-v4-flash",
      "skill_group": "deepseek-v4-flash",
      "review": "deepseek-v4-flash",
      "extraction": "deepseek-v4-pro",
      "summary": "deepseek-v4-pro"
    }
  },

  "pipeline": {
    "batch_pages": 100,
    "max_chunk_chars": 25000,
    "quality_threshold": 0.5,
    "density_adaptive": true,
    "density_skip_below": 20,
    "sku_target": {
      "small": [15, 25],
      "medium": [30, 60],
      "large": [50, 90],
      "xlarge": [80, 140]
    }
  }
}
```

### 配置段说明

| 配置段 | 用途 | 关键参数 |
|--------|------|----------|
| `paths` | PDF 源目录和输出根目录 | `pdf_source_dir`, `skills_output_dir` |
| `api.mineru` | MinerU API 认证 | `token` |
| `llm.providers` | LLM 连接参数 | `api_key`, `base_url`, `model`, `max_concurrent_api_calls` |
| `llm.task_model` | 每个任务的模型分配 | Flash 用于翻译等轻任务，Pro 用于提取/报告 |
| `llm.provider` | 首选 Provider | `"deepseek"` 或 `"qwen"` |
| `llm.auto_fallback` | 连接失败时是否自动切换 | `true`/`false` |
| `pipeline` | 流水线参数 | 批处理大小、质量阈值、SKU 目标范围 |
| `chunking` | 分块参数 | 标题检测、分割阈值、最小/最大 chunk 大小 |

### SKU 目标（按文档大小）

| 文档规模 | 页数 | 目标 SKU 数 |
|----------|------|------------|
| 小论文 | <40 页 | 15–25 |
| 中论文 | <200 页 | 30–60 |
| 大论文 | <400 页 | 50–90 |
| 巨著 | 400+ 页 | 80–140 |

### 环境变量

也可以用环境变量设置 API 密钥（优先级高于 config.json）：

```bash
# Windows
set DEEPSEEK_API_KEY=sk-xxx
set MINERU_TOKEN=xxx

# macOS/Linux
export DEEPSEEK_API_KEY=sk-xxx
export MINERU_TOKEN=xxx
```

## 使用指南

### 流水线模式

```bash
# 仅翻译：PDF → 中文 MD + Word 文档
python -m pdf2skills.pipeline "论文.pdf" --translate-only
# 输出: full.md, full_cn.md, 翻译/论文（中文版）.docx, 翻译/论文.pdf

# 仅技能提取：已有 full.md → SKILL.md
python -m pdf2skills.pipeline "论文.pdf" --skills-only --skip-mineru
# 输出: skills/, summary_*.md, summary_*.html

# 完整流水线：翻译 + 技能提取
python -m pdf2skills.pipeline "论文.pdf"

# 跳过翻译（使用已有英文 full.md 提取技能）
python -m pdf2skills.pipeline "论文.pdf" --skip-translate
```

### 全部 CLI 参数

| 参数 | 说明 |
|------|------|
| `pdf` | PDF 文件路径（必需） |
| `--output`, `-o` | 输出目录（默认：PDF 同名子目录） |
| `--translate-only` | 仅翻译模式 |
| `--skills-only` | 仅技能提取模式 |
| `--skip-translate` | 跳过翻译步骤 |
| `--skip-mineru` | 跳过 MinerU PDF 转换 |
| `--skip-density` | 跳过密度分析 |
| `--skip-fusion` | 跳过知识融合 |
| `--no-parallel` | 禁用并行 LLM 调用 |
| `--auto-fix` | 审查后自动修复 |
| `--quality 0.7` | 质量阈值（0–1） |
| `--dry-run` | 预估模式（不实际调用 API） |
| `--lang en` | 文档语言（en/zh） |
| `--title` | 自定义文档标题 |

### 批量处理

```bash
# 模式 A（默认）：跳过已完成的 PDF
python batch_process.py --translate-only

# 模式 B：强制全部重建
python batch_process.py --translate-only --mode B

# 预览（不执行）
python batch_process.py --dry-run

# 仅技能提取
python batch_process.py --skills-only
```

### Windows 批处理脚本

项目提供了两个 `.bat` 批处理文件：

- `run_对PDF目录下的文件进行中文翻译.bat` — 批量翻译 PDF 目录下所有文件
- `run_对PDF目录下的文件进行中文翻译+自动技能提取.bat` — 完整流水线

## 流水线架构

### 9 阶段详解

```
S1   MinerU API          → full.md               (PDF→Markdown, 100页/批, 断点续传)
S1.5 标题修复            → full.md (更新)         (修复扁平标题层级, 保留 full_mineru.md)
S2   翻译 (Flash)        → full_cn.md             (Two-Phase: 术语提取 + 术语约束翻译)
S3   分块                → chunks/                (按 H1/H2/H3 标题边界切分)
S4   密度分析 (Flash)    → density_scores.json    (NLP 三维评分 + LLM 金标校准)
S5   SKU 提取 (Pro)      → skus/                  (Few-shot LLM 知识提取, 3层 JSON 修复)
S6   知识融合 (Flash)    → 融合后 SKU             (相似度分桶 + 标签归一化)
S7   技能分组 (Flash)    → generated_skills/      (LLM 语义聚类 → SKILL.md)
S8   审查 (Flash)        → review_*.md            (综合评分 + 遗漏主题 + 自动修复)
S9   中文小结 (Pro)      → summary_*.md + .html   (结构化中文报告 + HTML 侧边栏 TOC)
     _COMPLETED.json      → 完成标记               (防止部分完成被误判为完成)
```

### 模块详解

| 模块 | 职能 | 核心算法 |
|------|------|----------|
| `pipeline.py` | 编排调度、模式控制、状态管理 | `_COMPLETED.json` 标记机制 |
| `mineru.py` | PDF→MD + 文档分块 | 100页分批, H1/H2/H3 三级切分 |
| `translator.py` | Two-Phase 翻译引擎 | 术语提取→术语约束翻译, 多层质量守护 |
| `llm_extract.py` | SKU 知识提取 | Few-shot prompt, 3层JSON修复, 并行处理 |
| `density.py` | 密度评分 | 逻辑密度/实体密度/结构密度三维 NLP 评分 |
| `fusion.py` | 知识融合 | 相似度分桶 + LLM 标签归一化 |
| `skill_gen.py` | 技能生成 | LLM 语义聚类 → SKILL.md |
| `review.py` | 质量审查 | MMLU 风格评分 + 遗漏主题检测 |
| `summary.py` | 中文报告 | 结构化的中文技术小结 |
| `html_export.py` | HTML 导出 | 侧边栏 TOC + KaTeX 公式 + 暖棕配色 |
| `md2docx.py` | DOCX 生成 | Pandoc 转换 + 12 步后处理 |
| `fix_headings.py` | 标题修复 | 有编号→按编号层级赋值, 无编号→分类处理 |
| `verify_headings.py` | 标题验证 | 结构完整性检查, HTML 报告 |
| `client.py` | LLM 客户端 | 多 Provider + 自动回退 + 速率限制 |

### 翻译引擎详解

Two-Phase 翻译流程：

**Phase 1 — 术语提取**：从全文均匀采样 8 个 chunk（各 8000 字符），用 LLM 提取专业术语并给出精准中文翻译。格式：`{"英文术语": "中文翻译 (英文缩写)"}`。全局去重合并。

**Phase 2 — 术语约束翻译**：每个 chunk 翻译时，动态匹配 chunk 中出现的术语，注入系统提示词。只注入当前 chunk 实际出现的术语（避免 prompt 过长）。

翻译系统提示词包含 13 条规则：
1. 保持 Markdown 格式完全不变
2. 代码块不翻译，仅酌情翻译注释
3. 公式 `$...$` / `$$...$$` 原样保留
4. 人名、机构、参考文献保留英文原文
5. 克制使用中英对照（仅极生僻术语）
6. 直接输出译文，不输出寒暄解释
7. （略）
8. API/缩写/命令行不译
9. 表格逐格翻译
10. 图注紧跟图片
11. 目录/索引保留原样

### 翻译质量守护

每个 chunk 翻译后经过多层检测：

- **API 重试**：最多 3 次，指数退避（3s → 6s → 12s）
- **过短检测**：输出 < 输入 25% → 判定为内容丢失 → 重试
- **复读检测**：输出 > 输入 250% → 判定为 LLM 陷入重复循环 → 重试
- **温度退火**：重试时逐步升高 temperature（0.2 → 0.35 → 0.5）
- **最终回退**：所有重试耗尽后，保留英文原文，绝不丢弃内容

翻译后全文档验证：
- 行数比对（差异 >5% 警告）
- LaTeX 完整性（$$ 配对、大括号平衡、\begin/\end 匹配）
- 中文字符混入数学模式检测

## DOCX 后处理

### MD 预处理（Pandoc 之前）

**去除重复标题编号**：检测手动编号（1. / 2.1 / I. / II.）与 Word 自动编号的一致性。匹配则删除手动编号；不匹配则保留（宁可双重编号也不错删）。字母编号（a. / b. / A. / B.）因可能与附录编号冲突，保留不删。无编号标题（摘要/前言/目录）不参与计数器。

### 12 步后处理（Pandoc 之后）

| 步骤 | 操作 | 细节 |
|------|------|------|
| 1 | 英文标题插入 | 从 full.md 提取标题行，18pt 居中加粗 |
| 2 | 中文标题格式化 | 与英文标题同样式（style 125） |
| 3 | 标题间样式清除 | 标题之间的段落 → style 125 |
| 4 | 摘要提升 | 含"摘要"/"ABSTRACT"段落提升为 H1 |
| 5 | 标题提升 | H2→H1, H3→H2, H4→H3, H5→H4 |
| 6 | 标题前空行 | H1 前 2 行, H2/H3 前 1 行（style 125） |
| 7 | 图片后空行 | 每张图片后插入 2 个空行 |
| 8 | **图片自动缩小** | 超过可用宽度 85% → 等比缩至 85%（≈缩小 15%） |
| 9 | 软换行→段落 | `<w:br/>` → 新段落（深拷贝保留格式） |
| 10 | **表格格式化** | 居中 + 表头加粗 + 灰色边框（无斑马纹） |
| 11 | 正文样式 | 所有非标题段落 → style 125（Ctrl+Alt+`） |
| 12 | 快捷键注入 | customizations.xml 三重注册 |

### 关于快捷键（Ctrl+Alt+`）

模板文件 `20260501_文件模版.docx` 内置了自定义快捷键：
- **Style 125**：正文格式 + 多倍行距 1.25，快捷键 Ctrl+Alt+`
- `customizations.xml` 需要三重注册：文件本体 + `[Content_Types].xml` + `word/_rels/document.xml.rels`

> **教训**：`python-docx` 的 `save()` 方法会丢弃 `customizations.xml`。因此快捷键注入必须作为最后一步，通过原始 ZIP 操作完成，三重注册缺一不可。此结论经过 6 次迭代失败才得出。

### 图片缩小

图片尺寸从原始 6.8 英寸缩小 15% 至 5.8 英寸（= 可用宽度 × 0.85）。阈值经过 3 次迭代确定（98%→80%→85%）。采用 lxml 直接操作 `document.xml` 中的 `wp:extent` 和 `a:ext` 元素实现等比缩放。

### 翻译输出整理

DOCX 生成后自动执行：
1. 在输出目录下创建 `翻译/` 子文件夹
2. DOCX 移动并改名：`翻译/<PDF文件名>（中文版）.docx`
3. 原始 PDF 复制到 `翻译/` 子文件夹（不影响原文件）

> Windows 长路径（>260 字符）使用 `\\?\` 扩展路径前缀。PDF 长名称论文（如 117 字符英文标题）可触发此限制。

## LLM 架构

### Provider 配置

| Provider | 模型 | 典型用途 | 并发数 |
|----------|------|----------|--------|
| **deepseek** | deepseek-v4-pro | SKU 提取、中文小结 | 2 |
| **deepseek** | deepseek-v4-flash | 翻译、密度、融合、分组、审查 | 2 |
| **qwen**（回退） | qwen3.5-35b-mxfp4-moe | 自动回退备用 | 1 |

### 任务模型分配逻辑

| 任务 | 模型 | 原因 |
|------|------|------|
| 翻译 | Flash | 数据量大、成本敏感（比 Pro 便宜 ~60%） |
| 术语提取 | Flash | Prompt 短，简单 JSON 输出 |
| 密度校准 | Flash | 少量校准样本 |
| 知识融合 | Flash | 标签归一化，token 消耗少 |
| 技能分组 | Flash | 语义聚类，中等 token |
| 审查 | Flash | 评分+遗漏检测 |
| SKU 提取 | **Pro** | 需要深度理解文档内容 |
| 小结报告 | **Pro** | 需要高质量中文写作 |

### 自动回退机制

1. 首次连接尝试 primary provider，发送轻量探测请求（`"hi"` → 5 token）
2. 验证失败 + `auto_fallback=true` → 切换到 fallback provider
3. 每次批量处理新 PDF 前调用 `reset_provider()` 重新尝试 primary
4. Qwen thinking model 的输出前缀 `<｜end▁of▁thinking｜>

<｜｜DSML｜｜tool_calls>
<｜｜DSML｜｜invoke name="Write">
<｜｜DSML｜｜parameter name="content" string="true"># pdf2skills v7.5 — LLM-Powered PDF → AI Skills + Chinese Translation Pipeline

**pdf2skills** converts academic PDFs into **structured AI Skills** (SKILL.md for Claude Code) and **professional Chinese translations** (Word/HTML/Markdown).

> Extended from [pxb988/pdf2skills](https://github.com/pxb988/pdf2skills). 7 major versions, 80+ fixes, 14 modules, 9 pipeline stages, 3 modes.

## Quick Start

```bash
# Install
git clone https://github.com/YOUR_USERNAME/pdf2skills.git
cd pdf2skills
python -m venv .venv
.venv\Scripts\activate        # Windows (source .venv/bin/activate for macOS/Linux)
pip install -r requirements.txt

# Configure — edit config.json with your API keys
# Then run:
python -m pdf2skills.pipeline "paper.pdf" --translate-only      # Translate only
python -m pdf2skills.pipeline "paper.pdf" --skills-only --skip-mineru  # Skills only
python batch_process.py --translate-only                         # Batch mode
```

## Prerequisites

- **Python 3.12+** | **Pandoc 3.x** ([install](https://pandoc.org/installing.html)) | **MinerU API token** ([mineru.net](https://mineru.net)) | **DeepSeek API key** ([platform.deepseek.com](https://platform.deepseek.com))

## Features

| Feature | Implementation |
|---------|---------------|
| PDF→Markdown | MinerU API, 100-page batches, resume support |
| Two-Phase Translation | Glossary extraction → term-constrained LLM translation |
| Knowledge Extraction | LLM few-shot SKU extraction, 3-layer JSON repair, parallel |
| Skill Generation | Semantic clustering → SKILL.md |
| Quality Review | Scoring + missed-topic detection + auto-fix |
| DOCX Generation | Pandoc + 12-step post-processing |
| 3 Modes | Translate-only / Skills-only / Full pipeline |
| Batch Processing | Directory mirroring + `_COMPLETED.json` markers + resume |
| Multi-LLM | DeepSeek + Qwen, auto-fallback, 7 task-specific models |

## Pipeline Flow

```
S1 MinerU → S1.5 Heading Fix → S2 Translate(Flash) → S3 Chunk
→ S4 Density(Flash) → S5 SKU(Pro) → S6 Fusion(Flash)
→ S7 Skill(Flash) → S8 Review(Flash) → S9 Summary(Pro)
→ _COMPLETED.json
```

## Configuration

All settings in `config.json` (~80 options). Key sections:

```json
{
  "paths": {"pdf_source_dir": "...", "skills_output_dir": "..."},
  "api": {"mineru": {"token": "your-token"}},
  "llm": {
    "provider": "deepseek",
    "providers": {
      "deepseek": {"api_key": "sk-xxx", "base_url": "https://api.deepseek.com", "model": "deepseek-v4-pro"}
    },
    "task_model": {
      "translation": "deepseek-v4-flash",
      "extraction": "deepseek-v4-pro",
      "summary": "deepseek-v4-pro"
    }
  },
  "pipeline": {"batch_pages": 100, "quality_threshold": 0.5, "density_skip_below": 20}
}
```

## CLI Reference

```bash
python -m pdf2skills.pipeline PDF [options]

Options:
  --translate-only     Translate only (S1→S2→DOCX)
  --skills-only        Skills only (S3→S9, needs existing full.md)
  --skip-translate     Skip translation step
  --skip-mineru        Skip PDF→MD conversion
  --skip-density       Skip density analysis
  --skip-fusion        Skip knowledge fusion
  --auto-fix           Auto-fix after review
  --no-parallel        Disable parallel LLM calls
  --quality FLOAT      Quality threshold (default: 0.5)
  --output, -o PATH    Output directory
  --dry-run            Estimate cost/time without API calls
```

## Batch Processing

```bash
python batch_process.py --translate-only        # Mode A: skip completed
python batch_process.py --translate-only --mode B  # Mode B: force rebuild
python batch_process.py --dry-run               # Preview only
```

## Project Structure

```
pdf2skills/              # 14 core modules
├── pipeline.py          # Orchestrator + 3 modes
├── mineru.py            # PDF→MD + heading-based chunking (H1/H2/H3)
├── translator.py        # Two-Phase LLM translation + quality safeguards
├── llm_extract.py       # SKU extraction (few-shot, parallel, JSON repair)
├── density.py           # NLP density scoring (3-dimension)
├── fusion.py            # Knowledge fusion (similarity + tags)
├── skill_gen.py         # Skill grouping → SKILL.md
├── review.py            # Quality review + auto-fix
├── summary.py           # Chinese summary report
├── html_export.py       # Summary → HTML (sidebar TOC + KaTeX)
├── md2docx.py           # MD→DOCX (Pandoc + 12-step post-processing)
├── fix_headings.py      # Heading hierarchy fixer
├── verify_headings.py   # Heading structure validator
├── client.py            # Multi-provider LLM + auto-fallback
└── config.py            # Configuration loader

src/                     # Subprocess dependencies
├── cli.py               # CLI for density/calibrate/similarity
└── nlp/                 # NLP analyzers

batch_process.py         # Batch processor (Mode A/B, directory mirroring)
config.json              # Unified configuration (~80 options)
20260501_文件模版.docx   # Word template with styles + keyboard shortcuts
```

## DOCX Post-Processing (12 Steps)

### Preprocessing (before Pandoc)

- **Heading number dedup**: Strips manual numbers (1., 2.1, I., II.) that duplicate Word auto-numbering. Letter-numbered headings (a., b., A.) preserved. Unnumbered headings (Abstract, TOC) excluded from counter.

### Post-Processing

| # | Step | Detail |
|---|------|--------|
| 1 | English title | 18pt centered bold |
| 2 | Chinese title | Same format |
| 3 | Inter-title cleanup | Style 125 |
| 4 | Abstract→H1 | Promote 摘要/ABSTRACT paragraph |
| 5 | Heading promotion | H2→H1, H3→H2, etc. |
| 6 | Spacing before headings | H1=2, H2=1, H3=1 blank lines |
| 7 | Spacing after images | 2 blank paragraphs |
| 8 | **Image auto-shrink** | >85% width → scaled 15% smaller |
| 9 | Soft break→paragraph | `<w:br/>` → new paragraph |
| 10 | **Table format** | Centered + header bold + gray borders |
| 11 | Body text style | Style 125 (Ctrl+Alt+`) |
| 12 | Shortcut injection | customizations.xml triple registration |

### Output Organization

After DOCX generation: creates `翻译/` subfolder, moves DOCX as `xxx（中文版）.docx`, copies original PDF.

## Translation Quality Safeguards

Each chunk goes through multi-layer validation:
- **API retry**: 3 attempts, exponential backoff (3s→6s→12s)
- **Too-short detection**: output < 25% input → retry
- **Repetition detection**: output > 2.5× input → retry
- **Temperature annealing**: 0.2 → 0.35 → 0.5 across retries
- **Fallback**: keep original English text on total failure

Post-translation: line count comparison (>5% warns), LaTeX integrity checks ($$ pairing, brace balance, \begin/\end matching).

## LLM Architecture

| Task | Model | Why |
|------|-------|-----|
| Translation, Glossary, Density, Fusion, Skills, Review | deepseek-v4-**flash** | Cost-sensitive, high volume |
| SKU Extraction, Summary | deepseek-v4-**pro** | Requires deep reasoning |

Auto-fallback: primary verification fails → switches to fallback provider. `reset_provider()` called per-PDF in batch mode.

## Key Design Decisions

- `_COMPLETED.json` marker prevents partial-state false positives
- Output directory mirrors PDF source directory structure
- `</think>` prefix stripped from all LLM calls (Qwen thinking model)
- Image shrink threshold: 0.85× available width (determined via 0.98→0.80→0.85 iteration)
- Failed translations preserve original English (no content loss)
- Chunker splits on H1/H2/H3 (not just H1/H2) for robust handling of theses
- `python-docx save()` strips customizations.xml → must inject as final ZIP step
- Formula detection: 30+ LaTeX patterns + plain-text fallback

## Performance (Zhang 2017, 300pp textbook)

| Metric | DeepSeek | Qwen |
|--------|----------|------|
| Time | 72 min | 80 min |
| Tokens | 556K | 1360K |
| Chunks→SKUs→Skills | 107→42→19 | 107→127→37 |
| Review Score | 7.2 | 6.2 |
| JSON Errors | 5 (12%) | 39 (36%) |

## Troubleshooting

| Issue | Cause | Solution |
|-------|-------|----------|
| "No SKUs extracted" | Document body uses H3+ only (no H2) | Already fixed in v7.5 chunker |
| Translation missing pages | Chunk failed without retry | Fixed: preserves English on failure |
| DOCX missing shortcuts | `python-docx save()` strips XML | Fixed: inject as final ZIP step |
| CJK path errors | Paths >260 chars on Windows | Use `--output` with short paths |
| MinerU 401 error | Token missing/invalid in config | Check `api.mineru.token` |
| Density returns empty | Small document (<20 chunks) | Auto-skipped; use NLP fallback |

## License

MIT License — see [LICENSE](LICENSE).

## Acknowledgments

- [MinerU](https://github.com/opendatalab/MinerU) — PDF extraction
- [DeepSeek](https://deepseek.com) — LLM API
- [Pandoc](https://pandoc.org) — Document conversion
- Original framework from [pxb988/pdf2skills](https://github.com/pxb988/pdf2skills)

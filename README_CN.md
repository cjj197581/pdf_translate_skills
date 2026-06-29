# pdf2skills v7.5 — LLM 驱动的 PDF → AI 技能 + 中文翻译 工业化流水线

**pdf2skills** 可将学术 PDF（气象雷达、遥感、工程技术等）自动转化为 **结构化 AI 技能**（SKILL.md，Claude Code 可用）和 **专业中文译文**（Word/HTML/Markdown 三格式输出）。

> 基于 [pxb988/pdf2skills](https://github.com/pxb988/pdf2skills) 深度扩展。7 大版本、80+ 修复、14 模块、9 阶段、3 模式。

## 目录

- [功能概览](#功能概览)
- [快速开始](#快速开始)
- [安装说明](#安装说明)
- [配置详解](#配置详解)
- [使用指南](#使用指南)
- [流水线架构](#流水线架构)
- [DOCX 后处理](#docx-后处理)
- [LLM 架构](#llm-架构)
- [批量处理与输出结构](#批量处理与输出结构)
- [常见问题](#常见问题)
- [设计决策与经验教训](#设计决策与经验教训)
- [性能基准](#性能基准)

## 功能概览

| 功能 | 实现方式 |
|------|---------|
| **PDF→Markdown** | MinerU 高精度提取 API，100 页分批，断点续传 |
| **Two-Phase 翻译** | 先提取全局术语表，再带术语约束进行精准 LLM 翻译 |
| **知识提取** | Few-shot SKU 提取，3 层 JSON 修复，并行处理 |
| **技能生成** | 语义聚类 → SKILL.md |
| **质量审查** | LLM 评分 + 遗漏检测 + 自动修复 |
| **Word 文档** | Pandoc + 12 步后处理（编号去重/表格居中/图片缩小/快捷键） |
| **3 种模式** | 仅翻译 / 仅技能 / 完整流水线 |
| **批量处理** | 目录镜像 + `_COMPLETED.json` 标记 + 断点续传 |
| **多 LLM** | DeepSeek + Qwen 双 Provider，自动回退，7 任务模型分配 |

## 快速开始

```bash
git clone https://github.com/YOUR_USERNAME/pdf2skills.git
cd pdf2skills
python -m venv .venv
.venv\Scripts\activate          # Windows
source .venv/bin/activate       # macOS/Linux
pip install -r requirements.txt

# 配置 config.json，填入 MinerU Token 和 DeepSeek Key

# 仅翻译
python -m pdf2skills.pipeline "论文.pdf" --translate-only

# 完整流水线
python -m pdf2skills.pipeline "论文.pdf"
```

## 安装说明

### 环境要求

| 组件 | 版本 | 用途 |
|------|------|------|
| Python | 3.12+ | 运行环境 |
| Pandoc | 3.x | MD→DOCX 转换（OMML 公式渲染） |
| MinerU Token | — | PDF→MD 高精度提取(公式/表格/图片) |
| DeepSeek Key | — | LLM 翻译与知识提取 |

### 核心依赖

| 包 | 用途 |
|----|------|
| `openai>=1.0` | OpenAI 兼容 LLM 客户端 |
| `mineru-open-sdk>=0.2.5` | MinerU PDF 提取 API |
| `numpy`, `scikit-learn` | NLP 密度分析 |
| `markdown-it-py` | MD→HTML |
| `spacy`(可选) | NLP 分词(缺失自动降级) |
| `python-docx` | Word 读写 |
| `lxml` | DOCX XML 操作 |

## 配置详解

所有配置在 `config.json`（约80项，10个配置段）。建议创建 `config.local.json` 覆盖敏感信息。

### 配置段说明

| 配置段 | 用途 | 关键参数 |
|--------|------|----------|
| `paths` | 源/输出目录 | `pdf_source_dir`, `skills_output_dir` |
| `api.mineru` | MinerU 认证 | `token` |
| `llm.providers` | LLM 连接 | `api_key`, `base_url`, `model` |
| `llm.task_model` | 任务模型分配 | Flash→翻译等, Pro→提取/报告 |
| `llm.auto_fallback` | 自动回退 | `true`/`false` |
| `pipeline` | 流水线参数 | `batch_pages`, `quality_threshold` |
| `chunking` | 分块参数 | `lv2_split_threshold`, 最小/最大 chunk |

### SKU 目标（按文档页数）

| 规模 | 页数 | 目标 SKU |
|------|------|----------|
| 小论文 | <40 | 15–25 |
| 中型 | 40–199 | 30–60 |
| 大型 | 200–399 | 50–90 |
| 巨著 | 400+ | 80–140 |

### 环境变量

```bash
set DEEPSEEK_API_KEY=sk-xxx       # Windows
export DEEPSEEK_API_KEY=sk-xxx    # macOS/Linux
```

## 使用指南

### 三种模式

```bash
# 模式1: 仅翻译 → full.md + full_cn.md + DOCX
python -m pdf2skills.pipeline "论文.pdf" --translate-only

# 模式2: 仅技能提取 → skills/ + summary HTML
python -m pdf2skills.pipeline "论文.pdf" --skills-only --skip-mineru

# 模式3: 完整流水线
python -m pdf2skills.pipeline "论文.pdf"
```

### 全部 CLI 参数

| 参数 | 说明 |
|------|------|
| `--translate-only` | 仅翻译 S1→S2→DOCX |
| `--skills-only` | 仅技能 S3→S9(需full.md) |
| `--skip-translate` | 跳过翻译 |
| `--skip-mineru` | 跳过PDF→MD |
| `--skip-density` | 跳过密度分析 |
| `--skip-fusion` | 跳过知识融合 |
| `--auto-fix` | 审查后自动修复 |
| `--no-parallel` | 禁用并行LLM |
| `--quality 0.7` | 质量阈值(0–1) |
| `--dry-run` | 预估模式(不调API) |
| `--output`/`-o` | 指定输出目录 |
| `--title` | 自定义标题 |

### 使用示例

```bash
# 只想要中文译文
python -m pdf2skills.pipeline "论文.pdf" --translate-only

# 已有英文MD，只提取技能
python -m pdf2skills.pipeline "论文.pdf" --skills-only --skip-mineru --skip-translate

# 预估大文件费用
python -m pdf2skills.pipeline "巨著.pdf" --dry-run

# 完整+自动修复
python -m pdf2skills.pipeline "论文.pdf" --auto-fix
```

### 批量处理

```bash
python batch_process.py --translate-only         # 模式A: 跳过已完成
python batch_process.py --translate-only --mode B # 模式B: 强制重建
python batch_process.py --dry-run                # 预览
```

Windows 批处理脚本：`run_对PDF目录下的文件进行中文翻译.bat` / `run_对PDF目录下的文件进行中文翻译+自动技能提取.bat`

## 流水线架构

### 9 阶段流程

```
S1   MinerU API          → full.md               (PDF→MD, 100页/批, 续传)
S1.5 标题修复            → full.md (更新)         (修复扁平层级, 保留备份)
S2   翻译 (Flash)        → full_cn.md             (术语提取+术语约束翻译+质量守护)
S3   分块                → chunks/                (H1/H2/H3 边界切分, 公式块保护)
S4   密度 (Flash)        → density_scores.json    (逻辑+实体+结构三维评分)
S5   SKU (Pro)           → skus/                  (Few-shot+3层JSON修复+并行)
S6   融合 (Flash)        → 融合SKU                (相似度分桶+标签归一化)
S7   技能 (Flash)        → generated_skills/      (语义聚类→SKILL.md)
S8   审查 (Flash)        → review_*.md            (评分+遗漏+auto-fix)
S9   小结 (Pro)          → summary_*.md+.html     (中文报告+HTML TOC)
     _COMPLETED.json      → 完成标记
```

### 14 模块

| 模块 | 职能 | 核心技术 |
|------|------|----------|
| `pipeline.py` | 总编排 | `_COMPLETED.json` 标记; 3执行路径 |
| `mineru.py` | PDF→MD+分块 | MinerU分批; H1/H2/H3三级切分 |
| `translator.py` | 翻译引擎 | Two-Phase; 多层质量守护 |
| `llm_extract.py` | SKU提取 | Few-shot; 3层JSON修复; 并行 |
| `density.py` | 密度评分 | NLP三维; LLM校准 |
| `fusion.py` | 知识融合 | 相似度分桶; 标签归一化 |
| `skill_gen.py` | 技能分组 | 语义聚类→SKILL.md |
| `review.py` | 质量审查 | MMLU评分; 遗漏检测; auto-fix |
| `summary.py` | 中文小结 | 结构化中文报告 |
| `html_export.py` | HTML报告 | 侧边栏TOC+KaTeX公式 |
| `md2docx.py` | Word文档 | Pandoc+12步后处理 |
| `fix_headings.py` | 标题修复 | 编号→层级; 无编号分类 |
| `verify_headings.py` | 标题验证 | 结构检查; HTML报告 |
| `client.py` | LLM客户端 | 多Provider; 自动回退 |

### 翻译质量守护

| 检测层 | 条件 | 动作 |
|--------|------|------|
| API异常 | 网络/超时 | 重试3次(指数退避3s→6s→12s) |
| 过短 | 译文<原文25% | 内容丢失→重试 |
| 复读 | 译文>原文2.5倍 | 陷入重复→重试 |
| 退火 | 每次重试 | temp升高(0.2→0.35→0.5) |
| **回退** | 耗尽 | **保留英文原文** |

译后验证：行数比对(>5%警告) + LaTeX完整性(配对/大括号/begin-end匹配)。

## DOCX 后处理

### 预处理（Pandoc前）

**去除重复标题编号**：删除与Word自动编号重复的手动编号(1./2.1/I./II.)。字母编号保留。无编号标题不参与计数器。

### 12 步后处理

| # | 操作 | 技术细节 |
|---|------|----------|
| 1 | 英文标题 | 18pt居中加粗 |
| 2 | 中文标题 | 同格式 |
| 3 | 标题间清除 | style 125 |
| 4 | 摘要→H1 | 提升 |
| 5 | 标题提升 | H2→H1, H3→H2... |
| 6 | 标题前空行 | H1=2, H2=1, H3=1 |
| 7 | 图片后空行 | 2空段落 |
| 8 | **图片缩小** | >85%可用宽→缩15% |
| 9 | 软换行→段落 | copy.deepcopy |
| 10 | **表格格式** | 居中+表头加粗+边框 |
| 11 | 正文样式 | style 125(Ctrl+Alt+`) |
| 12 | 快捷键注入 | 三重注册 |

### 图表迭代

| 迭代 | 阈值 | 效果 | 反馈 |
|------|------|------|------|
| 1 | 98% | 6.76→6.63in | 看不出变化 |
| 2 | 80% | 6.76→5.41in | 太小了 |
| 3 ✅ | **85%** | **6.76→5.75in** | 刚好 |

### 快捷键

模板内置 **Ctrl+Alt+`** = style 125（正文+1.25倍行距）。`customizations.xml` 需**三重注册**(文件+Content_Types+.rels)，python-docx `save()` 会丢弃此文件 → 必须最后ZIP注入。

### 翻译输出整理

DOCX后：创建`翻译/`目录 → DOCX改名`xxx（中文版）.docx` → 复制原始PDF。长路径(>260字符)使用`\\?\`前缀。

## LLM 架构

| 任务 | 模型 | 原因 |
|------|------|------|
| 翻译/术语/密度/融合/分组/审查 | deepseek-v4-**flash** | 量大便宜(~60%成本) |
| SKU提取/小结 | deepseek-v4-**pro** | 需深度推理 |

自动回退：primary验证失败→fallback。批量每PDF前reset_provider()重试。

## 批量处理与输出结构

### 输出目录

```
skills_output/
├── 论文/信号处理/Polarimetric.../
│   ├── full.md, full_cn.md, full_mineru.md
│   ├── images/, chunks/, skus/
│   ├── generated_skills/, summary_*.md, summary_*.html
│   ├── _COMPLETED.json
│   └── 翻译/
│       ├── Polarimetric...（中文版）.docx
│       └── Polarimetric...pdf
└── 书籍/...
```

## 常见问题

| 问题 | 原因 | 方案 |
|------|------|------|
| 0 SKU | 正文全用H3+(无H2) | v7.5已修复chunker |
| 翻译缺页 | Chunk失败被跳过 | 已修复:保留英文原文 |
| DOCX无快捷键 | save()丢弃XML | 已修复:最后ZIP注入 |
| CJK路径错 | >260字符 | 用--output短路径 |
| MinerU 401 | Token缺失 | 检查api.mineru.token |
| 密度返回空 | <20 chunks | 自动跳过 |

## 设计决策与经验教训

### 核心决策

1. **`_COMPLETED.json` 标记防止部分状态误判**
2. **翻译先于技能提取**（用户先看中文译文再决定是否投入Pro）
3. **Flash大规模使用，Pro精准投放**（成本优化~60%）
4. **分块器 H1/H2/H3 三级切分**（博士论文正文可能无H2）
5. **翻译失败保留英文原文**（内容不丢）

### 关键教训

| # | 教训 | 详情 |
|---|------|------|
| 1 | MD→DOCX 6次迭代 | 手工OMML→latex2mathml→模板→Pandoc，每步有新问题 |
| 2 | 三重注册缺一不可 | 文件+Content_Types+.rels |
| 3 | python-docx有副作用 | save()丢弃非标准XML |
| 4 | 状态追踪需解耦 | 失败≠完成 |
| 5 | LLM输出双向验证 | 过长和过短都是异常 |
| 6 | 图片阈值需迭代 | 98%→80%→85% |
| 7 | Windows长路径 | CJK+长英文→260限制 |

## 性能基准（Zhang 2017, 300页）

| 指标 | DeepSeek | Qwen |
|------|----------|------|
| 时间 | 72 min | 80 min |
| Token | 556K | 1360K |
| Chunks→SKUs→Skills | 107→42→19 | 107→127→37 |
| 评分 | 7.2 | 6.2 |
| JSON错误率 | 12% | 36% |

## 许可证

MIT License — 详见 [LICENSE](LICENSE)。

## 致谢

- [MinerU](https://github.com/opendatalab/MinerU) · [DeepSeek](https://deepseek.com) · [Pandoc](https://pandoc.org) · [pxb988/pdf2skills](https://github.com/pxb988/pdf2skills)

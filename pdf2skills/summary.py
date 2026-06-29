"""S9: 生成单个 PDF 的技能中文小结报告 (v7.4)。

将 skus/ 和 generated_skills/ 下的全部内容传给 LLM，
生成一份详尽的中文 Markdown 报告。超过 200K tokens 则分批。
"""
import json, logging, re, textwrap
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

SUMMARY_SYSTEM = textwrap.dedent("""\
你是一位雷达领域的技术文档专家，精通中英双语。
你的任务：仔细阅读某 PDF 文档全部提取出的技能(Skills)和知识单元(SKUs)的完整内容，
生成一份详尽、专业的中文小结报告。

报告要求：
1. 每个技能给出 3-5 句中文详细说明（知识领域、核心方法、应用场景）
2. 每个知识单元给出 1-2 句中文描述，并在括号内标注其 UUID 和源 Chunk ID，
   格式如 "(UUID: sku_0014_00, Chunk: chunk_015)"
3. 触发条件翻译为中文"当...时，则..."格式
4. 技能间关联关系（前置/后续）
5. 覆盖的技术主题归纳 + 可能缺失的主题
6. 质量简短评价

输出纯 Markdown（不要用代码块包裹）：
""")

REPORT_TEMPLATE = """# {title} — 技能提取小结报告

> 生成时间: {timestamp} | 总技能: {n_skills} | 总知识单元: {n_skus} | 审查评分: {review_score}/10

## 总体概览

{overview}

## 技能详细说明

{skill_details}

## 技能关联图

{relations}

## 主题覆盖分析

### 已覆盖主题
{covered}

### 可能缺失或薄弱的主题
{missing}

## 质量评价

{quality}

---

*本报告由 pdf2skills v7.4 自动生成*
"""


def _estimate_tokens(text: str) -> int:
    """粗略估算 token 数 (chars / 2)。"""
    return len(text) // 2


def _load_all_data(output_dir: Path) -> tuple:
    """加载 skus/ 和 generated_skills/ 下的全部内容。
    返回: (skus_text, skills_text, total_skus, skill_names, review_score)
    """
    skus_text = ""
    skills_text = ""
    skill_names = []
    total_skus = 0
    review_score = "N/A"

    # 加载所有 SKU JSON
    skus_dir = output_dir / "skus" / "skus"
    if skus_dir.exists():
        for sf in sorted(skus_dir.glob("*.json")):
            try:
                data = json.loads(sf.read_text(encoding="utf-8"))
                total_skus += 1
                # 提取关键字段
                m = data.get("metadata", {})
                trig = data.get("trigger", {}).get("condition_logic", "")
                core = data.get("core_logic", {})
                tags = data.get("custom_attributes", {}).get("domain_tags", [])
                q = data.get("_quality", {}).get("total", 0)
                skus_text += (
                    f"SKU: {m.get('name', '?')}\n"
                    f"  UUID: {m.get('uuid', '?')} | Chunk: {m.get('source_ref', {}).get('chunk_id', '?')}\n"
                    f"  Type: {core.get('logic_type', '?')} | Quality: {q:.2f} | Tags: {', '.join(tags[:8])}\n"
                    f"  Trigger: {trig[:300]}\n"
                    f"  Body: {core.get('execution_body', '')[:600]}\n"
                    f"  Output: {data.get('output', {}).get('result_template', '')[:200]}\n\n"
                )
            except Exception:
                pass

    # 加载所有 SKILL.md
    skills_dir = output_dir / "generated_skills"
    if skills_dir.exists():
        for sf in sorted(skills_dir.rglob("SKILL.md")):
            try:
                content = sf.read_text(encoding="utf-8")
                skill_name = sf.parent.name
                skill_names.append(skill_name)
                skills_text += f"\n=== SKILL: {skill_name} ===\n{content[:3000]}\n"
            except Exception:
                pass

    # 读取 review 评分
    review_files = sorted(output_dir.glob("review_*.md"))
    if review_files:
        try:
            review_content = review_files[-1].read_text(encoding="utf-8")
            m = re.search(r'Overall Score:\*\*\s*([\d.]+)/10', review_content)
            if m:
                review_score = m.group(1)
        except Exception:
            pass

    return skus_text, skills_text, total_skus, skill_names, review_score


def _call_llm_for_summary(client, model: str, prompt: str) -> str:
    """调用 LLM 生成中文小结。"""
    try:
        response = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": SUMMARY_SYSTEM},
                {"role": "user", "content": prompt},
            ],
            temperature=0.3, max_tokens=16384, timeout=180,
        )
        raw = response.choices[0].message.content.strip()
        # strip </think> prefix if present
        if raw.startswith("</think>"):
            raw = raw.split("\n", 1)[-1].strip()
        return raw
    except Exception as e:
        logger.warning(f"Summary LLM call failed: {e}")
        return f"（LLM 调用失败: {e}）"


def generate_skill_summary(output_dir: Path, skus: dict, groups: dict,
                           pdf_title: str, client, model: str) -> Path:
    """生成单 PDF 的技能中文小结报告。

    返回报告文件路径。
    """
    logger.info("[Summary] Generating Chinese summary report...")

    skus_text, skills_text, total_skus, skill_names, review_score = _load_all_data(output_dir)
    all_data = f"=== SKU DATA ===\n{skus_text}\n\n=== SKILL DATA ===\n{skills_text}"
    est_tokens = _estimate_tokens(all_data)

    if est_tokens < 180000:
        # 一次调用
        prompt = f"""PDF 书名: {pdf_title}
技能列表: {', '.join(skill_names)}
审查评分: {review_score}/10

以下是完整的技能和知识单元数据（注意：每个 SKU 都包含 UUID 和 Chunk ID，请在报告中引用）:

{all_data}

请根据以上全部内容，生成中文小结报告。每个知识单元需标注其 UUID 和 Chunk ID。直接输出 Markdown，不要用代码块包裹。"""
        result = _call_llm_for_summary(client, model, prompt)
    else:
        # 分批：按 skill 分组
        logger.info(f"  Data too large ({est_tokens} est. tokens), splitting by skill...")
        parts = []
        current_batch = ""
        current_tokens = 0
        batch_idx = 0

        for sf in sorted((output_dir / "generated_skills").rglob("SKILL.md")):
            try:
                content = sf.read_text(encoding="utf-8")
                batch_tokens = _estimate_tokens(content)
                if current_tokens + batch_tokens > 160000 and current_batch:
                    # 发送当前批次
                    batch_idx += 1
                    prompt = f"""PDF: {pdf_title} | 批次 {batch_idx}
技能数据（每个 SKU 含 UUID 和 Chunk ID，请在输出中引用）:
{current_batch}

请为以上技能生成中文详细说明（包含：中文说明、知识单元描述含UUID+Chunk ID、触发条件翻译、关联关系）。
直接输出 Markdown 片段。"""
                    part = _call_llm_for_summary(client, model, prompt)
                    parts.append(part)
                    current_batch = content
                    current_tokens = batch_tokens
                else:
                    current_batch += "\n" + content
                    current_tokens += batch_tokens
            except Exception:
                pass

        # 最后一批
        if current_batch:
            batch_idx += 1
            prompt = f"""PDF: {pdf_title} | 批次 {batch_idx} (最后一批)
技能数据（每个 SKU 含 UUID 和 Chunk ID，请在输出中引用）:
{current_batch}

请为以上技能生成中文详细说明，每个知识单元标注UUID和Chunk ID。直接输出 Markdown 片段。"""
            part = _call_llm_for_summary(client, model, prompt)
            parts.append(part)

        # 汇总
        merged = "\n\n".join(parts)
        result = merged

    # 写入最终报告
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    report_path = output_dir / f"summary_{ts}.md"

    header = (
        f"# {pdf_title} — 技能提取小结报告\n\n"
        f"> 生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M')}"
        f" | 总技能: {len(groups)} | 总知识单元: {total_skus}"
        f" | 审查评分: {review_score}/10\n\n"
    )

    # LLM 输出已足够丰富 → 只用 header + 原文（不套模板）
    has_rich_content = len(result) > 500 and result.count("##") >= 2
    if has_rich_content:
        # 删除 LLM 输出中可能已有的重复大标题
        result_clean = re.sub(r'^# .+\n\n', '', result.strip())
        final = header + result_clean
    else:
        # LLM 输出太短/空 → 用最简 fallback
        final = header + result + f"\n\n> 审查评分: {review_score}/10\n"

    report_path.write_text(final, encoding="utf-8")
    logger.info(f"  Summary report: {report_path.name}")
    return report_path

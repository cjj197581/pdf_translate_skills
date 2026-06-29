"""LLM quality review — post-generation audit + improvement report."""
import json, logging, re, textwrap
from datetime import datetime
from pathlib import Path
from .client import get_llm_client

logger = logging.getLogger(__name__)

REVIEW_SYSTEM = textwrap.dedent("""\
You are a senior radar scientist doing quality assurance on AI-extracted
knowledge units (SKUs) from a radar/remote-sensing document.

Review the following:
1. SKU quality: is each SKU scientifically accurate and complete?
2. Coverage: are there major topics in the document that have NO SKUs?
3. Skill grouping: are the skills logically organized?

===== SCORING RUBRIC =====
SKU quality (per skill):
  9-10: Excellent — all SKUs are accurate, complete, with proper variables and triggers.
  7-8:  Good — mostly correct, minor issues (missing units, weak trigger).
  5-6:  Fair — some useful content but several issues (short body, generic tags).
  3-4:  Poor — significant errors, missing critical information.
  1-2:  Very poor — mostly noise or irrelevant content.

For each issue found, provide a SPECIFIC, ACTIONABLE improvement suggestion.

Return ONLY a JSON object (no markdown fences, no explanations):
{
  "overall_score": 7.5,
  "skill_reviews": {
    "skill_name": {"score": 8, "issues": ["..."], "suggestions": ["..."]}
  },
  "missing_topics": ["topic1"],
  "low_quality_skus": [
    {"sku_name": "...", "reason": "...", "fix": "..."}
  ],
  "grouping_issues": ["..."],
  "summary": "Overall assessment in 2-3 sentences"
}
""")

def _repair_review_json(raw: str) -> dict:
    """多层 JSON 修复，专用于 review 响应。"""
    raw = raw.strip()
    # 去 markdown fences
    if raw.startswith("```"):
        raw = re.sub(r'^```\w*\s*', '', raw)
        raw = re.sub(r'\s*```$', '', raw)
    # 去 BOM 和不可见字符
    raw = raw.lstrip('﻿')

    # Layer 1: 直接解析
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass

    # Layer 2: 提取第一个完整的 {...} 对象
    depth = 0; start = -1
    for i, ch in enumerate(raw):
        if ch == '{':
            if depth == 0: start = i
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0 and start >= 0:
                try:
                    return json.loads(raw[start:i+1])
                except json.JSONDecodeError:
                    pass
    # 补尾括号
    for suffix in ["}", "}]}", "}}"]:
        try:
            return json.loads(raw + suffix)
        except json.JSONDecodeError:
            pass

    raise ValueError(f"Could not repair JSON: {raw[:200]}...")


def run_review(skus: dict, groups: dict, full_md_path: Path, client, model: str) -> dict:
    """LLM 全面审查 skills。"""
    # 构建审查输入
    sku_summary = []
    for uid, s in skus.items():
        sku_summary.append({
            "name": s["metadata"]["name"],
            "tags": s["custom_attributes"]["domain_tags"][:4],
            "type": s["core_logic"]["logic_type"],
            "quality": s.get("_quality", {}).get("total", 0),
            "body_len": len(s["core_logic"]["execution_body"]),
        })

    group_summary = {t: len(sl) for t, sl in groups.items()}

    # 取全文 TOC (前 2000 字符) 供遗漏检测
    toc_snippet = ""
    if full_md_path.exists():
        toc_snippet = full_md_path.read_text(encoding="utf-8")[:2000]

    prompt = f"""Review this extraction:

Document TOC snippet:
{toc_snippet}

SKUs ({len(skus)} total):
{json.dumps(sku_summary, ensure_ascii=False, indent=2)[:3000]}

Skill groups ({len(groups)} total):
{json.dumps(group_summary, ensure_ascii=False)}

Return ONLY a JSON object. No markdown fences. No explanations."""

    for attempt in range(3):
        try:
            response = client.chat.completions.create(
                model=model,
                messages=[{"role": "system", "content": REVIEW_SYSTEM},
                          {"role": "user", "content": prompt}],
                temperature=0.1 if attempt == 0 else 0.2,
                max_tokens=65536,
            )
            raw = response.choices[0].message.content.strip()
            if raw.startswith("</think>"): raw = raw.split("\n", 1)[-1].strip()
            result = _repair_review_json(raw)
            if isinstance(result, dict) and "overall_score" in result:
                logger.info(f"  Review parsed OK (attempt {attempt+1})")
                return result
        except Exception as e:
            logger.warning(f"  Review JSON parse attempt {attempt+1}: {str(e)[:80]}")

    # 最终 fallback: 返回一个基本可用的结构
    logger.warning("  Review: using fallback (LLM returned unparseable JSON)")
    return {
        "overall_score": 5.0,
        "skill_reviews": {},
        "missing_topics": [],
        "low_quality_skus": [],
        "grouping_issues": [],
        "summary": "Automated review could not parse LLM response. Manual review recommended."
    }


def generate_report(output_dir: Path, review: dict, skus: dict, groups: dict,
                    book_title: str) -> Path:
    """将审查结果写入 Markdown 文件。"""
    now = datetime.now()
    ts = now.strftime("%Y%m%d_%H%M%S")
    report_path = output_dir / f"review_{ts}.md"

    lines = [
        f"# Skills Quality Review — {book_title}",
        f"**Date:** {now.strftime('%Y-%m-%d %H:%M')}",
        f"**Overall Score:** {review.get('overall_score', 'N/A')}/10",
        "",
        f"**Summary:** {review.get('summary', 'N/A')}",
        "",
    ]

    # Skill reviews
    skill_reviews = review.get("skill_reviews", {})
    if skill_reviews:
        lines.append("## Skill Reviews")
        lines.append("")
        lines.append("| Skill | Score | SKUs | Issues |")
        lines.append("|-------|-------|------|--------|")
        for sn, sr in skill_reviews.items():
            nsku = groups.get(sn, [])
            nsku = len(nsku) if isinstance(nsku, list) else "?"
            issues = "; ".join(sr.get("issues", [])[:2])
            lines.append(f"| {sn} | {sr.get('score','?')} | {nsku} | {issues} |")

    # Missing topics
    missing = review.get("missing_topics", [])
    if missing:
        lines.append("")
        lines.append("## Missing Topics")
        for t in missing: lines.append(f"- {t}")

    # Low quality SKUs
    low = review.get("low_quality_skus", [])
    if low:
        lines.append("")
        lines.append("## Low Quality SKUs (need improvement)")
        lines.append("")
        for lq in low[:20]:
            lines.append(f"### {lq.get('sku_name', '?')}")
            lines.append(f"- **Reason:** {lq.get('reason', '')}")
            lines.append(f"- **Fix:** {lq.get('fix', '')}")
            lines.append("")

    # Grouping issues
    gi = review.get("grouping_issues", [])
    if gi:
        lines.append("## Grouping Issues")
        for g in gi: lines.append(f"- {g}")

    report_path.write_text("\n".join(lines), encoding="utf-8")
    return report_path


def apply_review_fixes(output_dir: Path, review: dict, skus: dict,
                       client, model: str) -> dict:
    """根据审查报告中的改进建议，重新提取低质量 SKU。"""
    low_skus = review.get("low_quality_skus", [])
    if not low_skus:
        print("  No low-quality SKUs to fix")
        return skus

    fixed = 0
    for lq in low_skus:
        sku_name = lq.get("sku_name", "")
        # F2: 结构化 fix
        fix_data = lq.get("fix", "")
        fix_hint = fix_data.get("instruction", str(fix_data)) if isinstance(fix_data, dict) else str(fix_data)

        # 找到对应的 SKU
        target_uid = None
        for uid, s in skus.items():
            if s["metadata"]["name"] == sku_name:
                target_uid = uid
                break
        if not target_uid: continue

        # 找到对应的 chunk
        chunk_id = skus[target_uid]["metadata"]["source_ref"]["chunk_id"]
        chunk_file = output_dir / "chunks" / f"{chunk_id}.md"
        if not chunk_file.exists(): continue

        chunk_text = chunk_file.read_text(encoding="utf-8")
        # 提取正文 (跳过 frontmatter)
        parts = chunk_text.split("---\n", 2)
        chunk_content = parts[-1] if len(parts) >= 2 else chunk_text

        # 重新提取 (带改进指引)
        from .llm_extract import SKU_EXTRACTION_SYSTEM, call_llm_with_retry, repair_json

        fix_prompt = f"""Re-extract the SKU "{sku_name}" from this content.
Previous issue: {fix_hint}
Please provide a corrected version.

Content:
{chunk_content[:6000]}

Return a JSON list with ONE improved SKU object."""

        raw = call_llm_with_retry(
            client, model,
            [{"role": "system", "content": SKU_EXTRACTION_SYSTEM},
             {"role": "user", "content": fix_prompt}],
        )
        if not raw: continue

        improved = repair_json(raw)
        if not improved or len(improved) == 0: continue

        # 更新 SKU
        new = improved[0]
        s = skus[target_uid]
        if new.get("execution_body"): s["core_logic"]["execution_body"] = new["execution_body"]
        if new.get("variables"): s["core_logic"]["variables"] = new["variables"]
        if new.get("trigger"): s["trigger"]["condition_logic"] = new["trigger"]
        if new.get("constraints"): s["context"]["constraints"] = new["constraints"]
        # 重新评分
        from .skill_gen import score_sku
        s["_quality"] = score_sku(
            s["core_logic"]["execution_body"],
            s["custom_attributes"]["domain_tags"],
            s["core_logic"]["variables"],
            len(s["context"]["constraints"]),
        )
        fixed += 1
        print(f"    Fixed: {sku_name[:60]}")

    print(f"  Fixed {fixed}/{len(low_skus)} low-quality SKUs")
    return skus

"""Phase B: 知识融合 — 相似度分桶 + LLM 标签归一化。"""
import json, logging, subprocess, sys
from pathlib import Path

logger = logging.getLogger(__name__)


def run_knowledge_fusion(output_dir: Path, client, model: str) -> dict:
    """
    Step B1: 相似度分桶 (调用 src/cli.py similarity)。
    Step B2: LLM 标签归一化。
    返回: buckets 数据
    """
    project_root = Path(__file__).parent.parent
    skus_dir = output_dir / "skus"

    # B1: 相似度分桶
    from .client import log_subprocess_error
    logger.info("[Fusion] Similarity bucketing...")
    try:
        result = subprocess.run(
            [sys.executable, "-m", "src.cli", "similarity",
             str(skus_dir), "-t", "0.5"],
            cwd=str(project_root), capture_output=True, text=True, timeout=60,
        )
    except subprocess.TimeoutExpired:
        logger.warning("Similarity CLI timed out after 60s")
        return {}
    if result.returncode != 0:
        log_subprocess_error(result, output_dir, "similarity")
        return {}

    buckets_file = skus_dir / "buckets.json"
    if not buckets_file.exists():
        return {}
    buckets = json.loads(buckets_file.read_text(encoding="utf-8"))
    logger.info(f"  {buckets.get('total_buckets', '?')} buckets formed")

    # B2: LLM 标签归一化 (可选)
    skus_data = _load_sku_summaries(output_dir)
    if skus_data and len(skus_data) > 3:
        logger.info("[Fusion] LLM tag normalization...")
        _normalize_tags(output_dir, skus_data, client, model)

    return buckets


def _load_sku_summaries(output_dir: Path) -> list:
    """加载 SKU 摘要供标签归一化。减少数量避免 prompt 过大。"""
    idx_file = output_dir / "skus" / "skus_index.json"
    if not idx_file.exists():
        return []
    idx = json.loads(idx_file.read_text(encoding="utf-8"))
    summaries = []
    for entry in idx[:15]:  # 50 → 15: 减少发送量
        sf = output_dir / "skus" / "skus" / f"{entry['uuid']}.json"
        if sf.exists():
            s = json.loads(sf.read_text(encoding="utf-8"))
            summaries.append({
                "uuid": entry["uuid"],
                "name": s["metadata"]["name"],
                "tags": s["custom_attributes"]["domain_tags"][:5],
                "objects": s["context"]["applicable_objects"][:3],
            })
    return summaries


def _normalize_tags(output_dir: Path, skus_data: list, client, model: str):
    """LLM 统一标签词汇 (带 JSON 修复 + thinking strip)。"""
    from .client import is_thinking_model

    prompt = f"""Normalize domain tags for these {len(skus_data)} SKUs using consistent terminology.
Return JSON: {{"sku_uuid": {{"tags": [...], "objects": [...]}}, ...}}

SKUs:
{json.dumps(skus_data, ensure_ascii=False)[:3000]}"""

    for attempt in range(3):
        try:
            response = client.chat.completions.create(
                model=model,
                messages=[{"role": "system", "content": "Normalize technical tags. Return ONLY valid JSON. No markdown."},
                          {"role": "user", "content": prompt}],
                temperature=0.2 if attempt > 0 else 0.1, max_tokens=2048, timeout=90,
            )
            raw = response.choices[0].message.content.strip()
            if is_thinking_model():
                raw = re.sub(r'</think>\s*', '', raw).strip()
            if not raw:
                logger.warning(f"  Tag norm attempt {attempt+1}: empty response")
                continue
            # 多层 JSON 修复
            if raw.startswith("```"):
                raw = raw.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
            # 尝试直接解析
            try:
                mapping = json.loads(raw)
            except json.JSONDecodeError:
                # 提取第一个 {...} 对象
                depth = 0; start = -1
                for i, ch in enumerate(raw):
                    if ch == '{':
                        if depth == 0: start = i
                        depth += 1
                    elif ch == '}':
                        depth -= 1
                        if depth == 0 and start >= 0:
                            try:
                                mapping = json.loads(raw[start:i+1])
                                break
                            except json.JSONDecodeError:
                                pass
                else:
                    mapping = None

            if isinstance(mapping, dict) and mapping:
                updated = 0
                for uuid, new_data in mapping.items():
                    sf = output_dir / "skus" / "skus" / f"{uuid}.json"
                    if sf.exists() and isinstance(new_data, dict):
                        s = json.loads(sf.read_text(encoding="utf-8"))
                        if "tags" in new_data: s["custom_attributes"]["domain_tags"] = new_data["tags"]
                        if "objects" in new_data: s["context"]["applicable_objects"] = new_data["objects"]
                        sf.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
                        updated += 1
                logger.info(f"  {updated} SKU tags normalized (attempt {attempt+1})")
                return
        except Exception as e:
            logger.warning(f"  Tag norm attempt {attempt+1}: {str(e)[:80]}")

    logger.warning("  Tag normalization: all attempts failed")

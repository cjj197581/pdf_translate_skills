"""Phase A: 密度分析 — NLP 评分 + LLM 校准，过滤低价值 chunk。"""
import json, logging, subprocess, sys
from pathlib import Path
from .client import DENSITY_TOP_FRACTION, DENSITY_ADAPTIVE, DENSITY_MIN_CHUNKS

logger = logging.getLogger(__name__)


def run_density_analysis(output_dir: Path, client, model: str,
                         calibration_samples: int = 20) -> tuple:
    """
    Step A1: 运行 NLP 密度评分 (调用 src/cli.py density)。
    Step A2: LLM 金标校准 (批量评分 calibration samples)。
    Step A3: 应用校准权重 (调用 src/cli.py calibrate)。
    返回: (高密度 chunk IDs 列表, 密度数据)
    """
    from .client import log_subprocess_error
    from .config import DENSITY_CLI_TIMEOUT
    project_root = Path(__file__).parent.parent
    chunks_dir = output_dir / "chunks"
    density_file = output_dir / "density_scores.json"
    gold_file = output_dir / "gold_scores.json"

    # A1: NLP 密度评分
    logger.info("[Density] NLP scoring...")
    result = subprocess.run(
        [sys.executable, "-m", "src.cli", "density",
         str(chunks_dir), "-o", str(density_file), "-n", str(calibration_samples)],
        cwd=str(project_root), capture_output=True, text=True, timeout=DENSITY_CLI_TIMEOUT,
    )
    if result.returncode != 0:
        log_subprocess_error(result, output_dir, "density")
        return None, None

    density = json.loads(density_file.read_text(encoding="utf-8"))
    calib_ids = density.get("calibration_samples", density.get("calibration_sample_ids", []))
    logger.info(f"  {density['metadata']['total_chunks']} chunks scored, "
                f"{len(calib_ids)} samples for calibration")

    if not calib_ids or len(calib_ids) < 3:
        # #6: Fallback — LLM 校准失败时直接用 NLP 均匀权重分数过滤
        logger.info("  Calibration unavailable; using raw NLP scores for filtering")
        return _select_top_chunks(density, density.get("chunks", [])), density

    # A2: LLM 金标校准
    logger.info("[Density] LLM calibration...")
    gold_scores = _llm_calibrate(output_dir, calib_ids, client, model)
    if gold_scores:
        gold_file.write_text(json.dumps(gold_scores, ensure_ascii=False, indent=2), encoding="utf-8")

        # A3: 应用权重
        result = subprocess.run(
            [sys.executable, "-m", "src.cli", "calibrate",
             str(density_file), str(gold_file)],
            cwd=str(project_root), capture_output=True, text=True, timeout=30,
        )
        if result.returncode == 0:
            density = json.loads(density_file.read_text(encoding="utf-8"))
    else:
        # #6: LLM 校准失败 — 直接用 NLP 分数 (均匀权重)
        logger.info("  Calibration unavailable; using raw NLP scores for filtering")
        for c in density.get("chunks", []):
            c["final_score"] = (c.get("s_logic", 0) + c.get("s_entity", 0) + c.get("s_struct", 0)) / 3

    return _select_top_chunks(density, density.get("chunks", [])), density


def _select_top_chunks(density: dict, chunks: list) -> list:
    """从密度分数中选择 top chunk IDs (自适应或固定比例)。"""
    if not chunks:
        return []

    ranked = sorted(chunks, key=lambda x: x.get("final_score", 0), reverse=True)

    if DENSITY_ADAPTIVE:
        scores = [c.get("final_score", 0) for c in ranked]
        if len(scores) > 10:
            mean_score = sum(scores) / len(scores)
            # 使用 0.6 × mean 作为更宽松的阈值 (而非 mean)
            threshold = mean_score * 0.6
            above_mean = [c for c in ranked if c.get("final_score", 0) >= threshold]
            if len(above_mean) >= DENSITY_MIN_CHUNKS:
                top_ids = [c["chunk_id"] for c in above_mean]
                top_n = len(top_ids)
            else:
                diffs = [scores[i] - scores[i+1] for i in range(len(scores)-1)]
                if diffs:
                    knee_idx = diffs.index(max(diffs)) + 1
                    top_n = max(knee_idx + 1, DENSITY_MIN_CHUNKS)
                else:
                    top_n = max(len(ranked) // 2, DENSITY_MIN_CHUNKS)
                top_ids = [c["chunk_id"] for c in ranked[:top_n]]
        else:
            top_n = len(ranked)
            top_ids = [c["chunk_id"] for c in ranked]
    else:
        top_n = max(int(len(ranked) * DENSITY_TOP_FRACTION), DENSITY_MIN_CHUNKS)
        top_ids = [c["chunk_id"] for c in ranked[:top_n]]

    logger.info(f"  Top {top_n}/{len(chunks)} chunks selected (score range: "
                f"{ranked[0].get('final_score',0):.1f} - {ranked[top_n-1].get('final_score',0):.1f})")
    return top_ids


def _llm_calibrate(output_dir: Path, calib_ids: list, client, model: str) -> dict:
    """LLM 为 calibration samples 评分 (0-100)。改为每个 chunk 单独评分 (更可靠)。"""
    from .client import is_thinking_model
    chunks_dir = output_dir / "chunks"
    scores = {}
    scoring_system = "You score technical document chunks for knowledge density. Return ONLY a number 0-100."

    for cid in calib_ids[:10]:  # 减少到 10 个
        cf = chunks_dir / f"{cid}.md"
        if not cf.exists():
            continue
        text = cf.read_text(encoding="utf-8")
        parts = text.split("---\n", 2)
        content = parts[-1][:2000] if len(parts) >= 2 else text[:2000]

        prompt = f"""Score this chunk for knowledge density (0-100):
80-100 = highly actionable (formulas, algorithms, step-by-step procedures)
60-79 = good technical depth
40-59 = moderate
20-39 = mostly descriptive
0-19 = minimal knowledge value

Chunk:
{content}

Return ONLY the number."""

        try:
            response = client.chat.completions.create(
                model=model,
                messages=[{"role": "system", "content": scoring_system},
                          {"role": "user", "content": prompt}],
                temperature=0.2, max_tokens=10, timeout=60,
            )
            raw = response.choices[0].message.content.strip()
            if is_thinking_model():
                raw = __import__('re').sub(r'</think>\s*', '', raw).strip()
            # 提取数字
            num_match = __import__('re').search(r'\d+', raw)
            if num_match:
                score = int(num_match.group())
                scores[cid] = min(100, max(0, score))
        except Exception as e:
            logger.warning(f"Calibration for {cid}: {str(e)[:60]}")

    logger.info(f"  LLM calibration: {len(scores)}/{len(calib_ids[:10])} scored")
    return scores

"""LLM SKU extraction — prompt engineering, retry, JSON repair, caching, parallel."""
import json, logging, re, time, textwrap
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Optional
from .client import rate_limit, MAX_RETRIES, LLM_MAX_TOKENS, PARALLEL_WORKERS, PARALLEL_THRESHOLD
from .config import CHUNK_CONTENT_MAX, PREV_CHUNK_CONTEXT

_logger = logging.getLogger(__name__)

# ═══════════════ 优化后的 System Prompt (few-shot + 雷达领域) ═══════════════
SKU_EXTRACTION_SYSTEM = textwrap.dedent("""\
You are a world-class knowledge engineer specializing in radar meteorology,
atmospheric remote sensing, and signal processing.

Your task: Read a document chunk and extract 0-3 Standardized Knowledge Units (SKUs).
You may receive PREVIOUS sections for context — use them to avoid duplicating
already-covered knowledge, but extract SKUs only from the CURRENT section.

===== WHEN TO EXTRACT =====
Extract ONLY if the CURRENT section contains genuinely actionable knowledge:
- Formulas with defined variables
- Step-by-step procedures or algorithms
- Decision trees with clear conditions
- Quantitative measurement or estimation methods
- Calibration or quality control procedures

===== WHEN TO SKIP (return []) =====
- Introductions, prefaces, table of contents
- Literature reviews, historical background
- Purely descriptive text without formulas or procedures
- Acknowledgments, references, indexes
- Content that merely repeats what was already covered in PREVIOUS sections

===== POSITIVE EXAMPLE (extract) =====
  Chunk: "The equivalent reflectivity factor Z_e is converted to dBZ using
  Z_dBZ = 10 log10(Z_e). Typical values range from -20 dBZ (cloud droplets)
  to >70 dBZ (large hail)."
  Output: [{
    "name": "Convert Equivalent Reflectivity Factor to dBZ",
    "objects": ["Weather Radar", "Reflectivity"],
    "prerequisites": ["Z_e in linear units (mm^6/m^3)"],
    "constraints": ["Rayleigh scattering assumed"],
    "trigger": "IF Z_e is estimated in linear units THEN convert to dBZ",
    "logic_type": "Formula",
    "execution_body": "$Z_{dBZ} = 10 \\log_{10}(Z_e)$ where $Z_e$ is in $\\mathrm{mm}^6 \\, \\mathrm{m}^{-3}$. Typical values: $-20$ dBZ (cloud droplets), $0-20$ dBZ (light rain), $20-50$ dBZ (moderate-to-heavy rain), $50-70$ dBZ (large hail).",
    "variables": [
      {"name": "Z_e", "type": "float", "description": "Equivalent reflectivity factor (mm^6 m^-3)"},
      {"name": "Z_{dBZ}", "type": "float", "description": "Logarithmic reflectivity (dBZ)"}
    ],
    "output_type": "Value", "result_template": "$Z$ in dBZ",
    "tags": ["reflectivity", "dBZ", "radar-equation"]
  }]

===== NEGATIVE EXAMPLE (skip) =====
  Chunk: "Weather radar has been used for precipitation estimation since
  the 1970s. Many countries have deployed operational radar networks."
  Output: []

===== ANOTHER NEGATIVE EXAMPLE (bad extraction — DO NOT DO THIS) =====
  Chunk: "The radar receiver measures voltage proportional to the scattered field."
  BAD output: [{"name": "Radar Receiver", "execution_body": "The radar receiver measures voltage.", "variables": [], "tags": ["radar"]}]
  WHY BAD: No formula, no procedure, no specific numbers. execution_body too short (< 200 chars). Tags too generic.
  Correct: []

===== OUTPUT FORMAT =====
Return ONLY a JSON list of 0-3 SKU objects. Each SKU:
{
  "name": "Clear descriptive name (5-15 words)",
  "objects": ["Target domain object 1", "Target domain object 2"],
  "prerequisites": ["What you need before applying this knowledge"],
  "constraints": ["Limitations or when NOT to use"],
  "trigger": "IF (specific condition) THEN (specific action)",
  "logic_type": "Formula|Process|Decision_Tree|Reference",
  "execution_body": "Complete self-contained description with ALL formulas and key numbers. At least 200 characters.",
  "variables": [
    {"name": "var_name", "type": "float|int|complex|vector|matrix|string",
     "description": "Physical meaning WITH UNITS (e.g. 'radial velocity (m/s)', 'reflectivity (dBZ)')"}
  ],
  "output_type": "Value|Classification|Detection|Correction|Design|Reference",
  "result_template": "What the output looks like",
  "tags": ["specific_term1", "specific_term2"]  (e.g. "Zdr", "Kdp", "DSD", "Rayleigh", "bright-band")
}

===== FORMULA FORMATTING (CRITICAL) =====
ALL mathematical expressions in execution_body MUST use proper LaTeX format:
- Inline math: $Z_{dBZ} = 10 \\log_{10}(Z_e)$
- Display math: $$\\int_{0}^{T} f(t) dt$$
- Fractions: $\\frac{numerator}{denominator}$ (NEVER use a/b for complex fractions)
- Subscripts/superscripts: $Z_{DR}$, $10^{3}$, $R_{hh}$
- Greek letters: $\\alpha$, $\\beta$, $\\gamma$, $\\theta$, $\\lambda$, $\\sigma$, $\\phi$, $\\rho$
- Sums/integrals: $\\sum_{i=1}^{N} x_i$, $\\int_{0}^{T} f(t) dt$
- Brackets: $\\left( \\frac{a}{b} \\right)$
- Functions: $\\log_{10}$, $\\exp$, $\\sin$, $\\cos$, $\\tan$

WRONG (plain-text): Z_dBZ = 10 * log10(Z_e)   -- ambiguous, no subscript clarity
CORRECT (LaTeX):   $Z_{dBZ} = 10 \\log_{10}(Z_e)$  -- clear, professional

WRONG:   P_r = P_t * G^2 * lambda^2 / ((4*pi)^3 * r^4)
CORRECT: $P_r = \\frac{P_t G^2 \\lambda^2}{(4\\pi)^3 r^4}$

===== CRITICAL RULES =====
1. execution_body MUST be >= 200 characters and self-contained.
2. Every variable MUST have a type AND units in description.
3. trigger MUST use IF/THEN pattern with specific conditions.
4. tags MUST be specific domain terms, not generic ("Zdr" not "radar", "Kdp" not "phase").
5. All formulas in execution_body MUST be wrapped in $...$ (inline) or $$...$$ (display).
6. Before returning, SELF-CHECK: (a) every variable has type+units, (b) body >= 200 chars, (c) trigger is IF/THEN, (d) ALL formulas use LaTeX.
7. Return ONLY valid JSON. No markdown fences, no explanations.
""")


def build_user_prompt(chunk_title: str, chunk_content: str,
                      prev_chunks: list = None) -> str:
    """构建用户提示词，可选包含前 2 块的完整内容作为上下文。"""
    parts = []

    if prev_chunks:
        parts.append("Previous sections (for context only — extract SKUs from CURRENT section):\n")
        for i, pc in enumerate(prev_chunks):
            label = f"PREVIOUS [{i+1}]: {pc['title']}"
            parts.append(f"## {label}\n{pc['content'][:CHUNK_CONTENT_MAX]}\n")

    parts.append(f"## CURRENT: {chunk_title}\n{chunk_content[:CHUNK_CONTENT_MAX]}")
    parts.append("\nExtract 0-3 actionable knowledge units from the CURRENT section. Return ONLY a JSON list.")

    return "\n".join(parts)


# ═══════════════ JSON 修复 ═══════════════
def _extract_json_objects(raw: str) -> list:
    """用括号计数法提取所有顶层 JSON 对象 (支持嵌套, Issue #9)。"""
    objects = []
    depth = 0; start = -1
    for i, ch in enumerate(raw):
        if ch == '{':
            if depth == 0: start = i
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0 and start >= 0:
                try:
                    objects.append(json.loads(raw[start:i+1]))
                except json.JSONDecodeError:
                    pass
                start = -1
    return objects


def repair_json(raw: str) -> Optional[list]:
    """三层修复策略 (Layer 3 使用括号计数支持嵌套)。"""
    raw = raw.strip()
    # 去 markdown fences
    if raw.startswith("```"):
        raw = re.sub(r'^```\w*\s*', '', raw)
        raw = re.sub(r'\s*```$', '', raw)

    # Layer 1: 直接解析
    try:
        result = json.loads(raw)
        if isinstance(result, dict): result = [result]
        return result
    except json.JSONDecodeError:
        pass

    # Layer 2: 补尾括号
    for suffix in ["]", "}]", "}]\n]", "]}]"]:
        try:
            result = json.loads(raw + suffix)
            if isinstance(result, dict): result = [result]
            return result
        except json.JSONDecodeError:
            pass

    # Layer 3: 括号计数提取 (支持嵌套对象, Issue #9)
    objects = _extract_json_objects(raw)
    if objects:
        return objects

    return None


# ═══════════════ LaTeX 验证 (Issue #20b) ═══════════════
def validate_latex_formulas(extracted: list) -> tuple:
    """检查提取的 SKU 是否使用了 LaTeX 公式格式。
    返回 (fixed_list, num_warnings)。"""
    warnings = 0
    for sku in extracted:
        if not isinstance(sku, dict):
            continue
        body = sku.get("execution_body", "")
        if not body:
            continue

        # 检测是否有 $...$ 包裹的 LaTeX
        has_latex_inline = bool(re.search(r'\$[^$]+\$', body))
        has_latex_display = '$$' in body

        # 检测是否有纯文本数学内容
        has_plain_math = bool(re.search(r'[=+\-*/^∫∑∏√∂∇]', body))
        has_plain_greek = bool(re.search(r'[α-ωΑ-Ω]', body))
        has_numbers = bool(re.search(r'\d+(?:\.\d+)?\s*(?:dBZ|dBm|mW|kHz|MHz|GHz|mm|cm|km|m/s|kg|dB)', body))

        if (has_plain_math or has_plain_greek or has_numbers) and not has_latex_inline and not has_latex_display:
            sku['_latex_warning'] = 'execution_body contains math but no LaTeX $...$ delimiters'
            warnings += 1

    return extracted, warnings


# ═══════════════ LLM 调用 (带重试) ═══════════════
# ═══════════════ Token 追踪 (#4) ═══════════════
_token_usage = {"prompt": 0, "completion": 0, "total": 0}
_token_lock = __import__('threading').Lock()  # B3: 线程安全


def get_token_usage() -> dict:
    """返回累计 token 使用量 (线程安全)。"""
    with _token_lock:
        return dict(_token_usage)


def _track_tokens(response):
    """从 API response 中提取并累计 token 使用量 (线程安全)。"""
    try:
        usage = response.usage
        with _token_lock:
            _token_usage["prompt"] += usage.prompt_tokens
            _token_usage["completion"] += usage.completion_tokens
            _token_usage["total"] += usage.total_tokens
    except Exception:
        pass


def _strip_thinking_prefix(raw: str) -> str:
    """Strip Qwen/thinking model 的 </think> 前缀。"""
    if not raw:
        return raw
    # 格式1: "</think>\n\n{content}"
    if raw.startswith("</think>"):
        parts = raw.split("\n", 1)
        return parts[1].strip() if len(parts) > 1 else raw
    # 格式2: "...\n</think>\n{content}"
    if "\n</think>" in raw:
        return raw.split("</think>", 1)[-1].strip()
    return raw


def call_llm_with_retry(client, model: str, messages: list,
                        max_retries: int = MAX_RETRIES,
                        temperature: float = 0.1) -> Optional[str]:
    """带指数退避重试 + 信号量速率限制 + 超时 + thinking strip 的 LLM 调用。"""
    from .client import rate_limit, rate_limit_release, LLM_BACKOFF_BASE, is_thinking_model
    for attempt in range(max_retries):
        try:
            rate_limit()  # 获取并发槽位
            response = client.chat.completions.create(
                model=model, messages=messages,
                temperature=temperature, max_tokens=LLM_MAX_TOKENS,
                timeout=120,  # #5: 120s 超时防止永久卡死
            )
            rate_limit_release()  # 释放槽位
            _track_tokens(response)  # #4: 追踪实际 token 用量
            raw = response.choices[0].message.content.strip()
            # #Qwen: strip thinking model 前缀
            if is_thinking_model():
                raw = _strip_thinking_prefix(raw)
            return raw
        except Exception as e:
            rate_limit_release()  # 异常时也要释放
            err = str(e).lower()
            if any(kw in err for kw in ["connection", "timeout", "reset", "refused", "network"]):
                wait = LLM_BACKOFF_BASE ** attempt
                _logger.warning(f"Retry {attempt+1}/{max_retries} in {wait}s: {e[:60]}")
                time.sleep(wait)
            else:
                raise
    return None


# ═══════════════ 主提取循环 ═══════════════
def _checkpoint_llm_progress(output_dir: Path, completed: list, skus: dict, chunk_idx: int):
    """将 LLM 提取进度写入 pipeline_state.json (断点续传)。"""
    sf = output_dir / ".pipeline_state.json"
    try:
        state = json.loads(sf.read_text(encoding="utf-8")) if sf.exists() else {}
    except Exception:
        state = {}
    state.setdefault("llm_progress", {})
    state["llm_progress"]["completed_chunks"] = list(dict.fromkeys(completed))  # dedup, preserve order
    state["llm_progress"]["skus_extracted"] = len(skus)
    state["llm_progress"]["last_chunk_idx"] = max(completed) if completed else -1
    state["timestamp"] = __import__('datetime').datetime.now().isoformat()
    sf.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def _get_cache_key(c: dict) -> str:
    """生成带内容 hash 的缓存 key (避免不同 PDF 的缓存碰撞)。"""
    import hashlib
    content_hash = hashlib.md5(c['content'][:500].encode('utf-8', errors='replace')).hexdigest()[:8]
    return f"{c['id']}_{content_hash}"


def extract_skus_llm(chunks: list, client, model: str,
                     quality_threshold: float = 0.5,
                     output_dir: Path = None,
                     parallel: bool = True) -> tuple:
    """逐块调用 LLM 提取 SKU (Phase C: 支持并行 + 断点续传)。"""
    from .skill_gen import score_sku
    from .config import FLUSH_INTERVAL_SERIAL, FLUSH_INTERVAL_PARALLEL

    skus = {}
    quality = {"total": 0, "high": 0, "low": 0, "low_ids": [], "scores": {},
               "json_errors": 0, "network_errors": 0, "cache_hits": 0}
    skus_lock = __import__('threading').Lock() if parallel else None

    # #1: 断点续传 — 读取已完成的 chunk 列表
    completed_chunks = []
    if output_dir:
        sf = output_dir / ".pipeline_state.json"
        if sf.exists():
            try:
                state = json.loads(sf.read_text(encoding="utf-8"))
                completed_chunks = state.get("llm_progress", {}).get("completed_chunks", [])
                if completed_chunks:
                    _logger.info(f"Resuming: {len(completed_chunks)} chunks done, "
                          f"{state['llm_progress'].get('skus_extracted', 0)} SKUs recovered")
                    # 恢复已完成的 SKU
                    sd = output_dir / "skus" / "skus"
                    if sd.exists():
                        for sf_sku in sd.glob("*.json"):
                            try:
                                s = json.loads(sf_sku.read_text(encoding="utf-8"))
                                skus[s["metadata"]["uuid"]] = s
                            except Exception:
                                pass
                        if skus:
                            _logger.info(f"Restored {len(skus)} SKUs from disk")
            except Exception:
                pass

    completed_set = set(completed_chunks)

    cache_dir = output_dir / ".sku_cache" if output_dir else None
    if cache_dir: cache_dir.mkdir(parents=True, exist_ok=True)

    # 过滤掉已完成的 chunk
    remaining = [c for c in chunks if c['id'] not in completed_set]
    skipped = len(chunks) - len(remaining)
    if skipped > 0:
        _logger.info(f"Skipping {skipped} already-completed chunk(s)")

    if not remaining:
        _logger.info("All chunks already processed")
        return skus, quality

    # B4: 预计算 chunk_id→index 映射 (避免 O(n²))
    id_to_idx = {c['id']: i for i, c in enumerate(chunks)}

    if parallel and len(remaining) > PARALLEL_THRESHOLD:
        # Phase C: 并行提取
        _logger.info(f"Parallel mode: {PARALLEL_WORKERS} workers for {len(remaining)} chunks")
        completed_count = skipped
        progress = ProgressTracker(len(chunks))
        progress.completed = skipped  # 跳过已完成的
        with ThreadPoolExecutor(max_workers=PARALLEL_WORKERS) as executor:
            futures = {}
            for c in remaining:
                ci = id_to_idx[c['id']]
                prev = _get_prev_chunks(chunks, ci)
                futures[executor.submit(
                    _extract_one_chunk, c, prev, ci, len(chunks),
                    client, model, quality_threshold, cache_dir, progress
                )] = (ci, c['id'])

            for future in as_completed(futures):
                ci, cid = futures[future]
                try:
                    result = future.result()
                    if result:
                        chunk_skus, chunk_quality = result
                        with (skus_lock or _noop_context()):
                            skus.update(chunk_skus)
                            _merge_quality(quality, chunk_quality)
                            completed_chunks.append(ci)
                            completed_count += 1
                            progress.update(chunks[ci]['title'] if ci < len(chunks) else f"chunk {ci}")
                            # #2: 并行模式增量 flush
                            if output_dir and completed_count % FLUSH_INTERVAL_PARALLEL == 0:
                                _flush_skus(output_dir, skus)
                                _checkpoint_llm_progress(output_dir, completed_chunks, skus, ci)
                except Exception as e:
                    _logger.error(f"[chunk {ci+1}] THREAD ERROR: {e}")
    else:
        # 串行模式
        progress = ProgressTracker(len(chunks))
        progress.completed = skipped
        for c in remaining:
            ci = id_to_idx[c['id']]
            prev = _get_prev_chunks(chunks, ci)
            result = _extract_one_chunk(c, prev, ci, len(chunks),
                                        client, model, quality_threshold, cache_dir, progress)
            if result:
                chunk_skus, chunk_quality = result
                skus.update(chunk_skus)
                _merge_quality(quality, chunk_quality)
                completed_chunks.append(ci)
                progress.update(c['title'])
                # #1: 串行模式增量 checkpoint
                if output_dir and (len(completed_chunks) - skipped) % FLUSH_INTERVAL_SERIAL == 0 and skus:
                    _flush_skus(output_dir, skus)
                    _checkpoint_llm_progress(output_dir, completed_chunks, skus, ci)

    # 最终 flush
    if output_dir and skus:
        _flush_skus(output_dir, skus)
        _checkpoint_llm_progress(output_dir, completed_chunks, skus,
                                 completed_chunks[-1] if completed_chunks else 0)

    return skus, quality


class _noop_context:
    """空上下文管理器 (用于在不需要锁时保持代码统一)。"""
    def __enter__(self): return self
    def __exit__(self, *args): pass


def _get_prev_chunks(chunks: list, ci: int) -> list:
    """D1: 获取前 N 块完整上下文 (数量由 PREV_CHUNK_CONTEXT 配置)。"""
    return chunks[max(0, ci - PREV_CHUNK_CONTEXT):ci]


# ═══════════════ 进度追踪 (Issue #12) ═══════════════
class ProgressTracker:
    """提取进度追踪 (支持并行模式下的线程安全更新)。"""
    def __init__(self, total: int):
        self.total = total
        self.completed = 0
        self.start_time = time.time()
        self.lock = __import__('threading').Lock()
        self._use_bar = hasattr(__import__('sys').stdout, 'isatty') and __import__('sys').stdout.isatty()

    def update(self, title: str = ""):
        with self.lock:
            self.completed += 1
            elapsed = time.time() - self.start_time
            rate = self.completed / elapsed if elapsed > 0 else 0
            eta = (self.total - self.completed) / rate if rate > 0 else 0

            if self._use_bar:
                bar_len = 20
                filled = int(bar_len * self.completed / self.total)
                bar = "█" * filled + "░" * (bar_len - filled)
                pct = self.completed * 100 // self.total
                print(f"\r    [{bar}] {self.completed}/{self.total} ({pct}%) | "
                      f"ETA: {eta:.0f}s | {title[:45]:<45}", end="", flush=True)
                if self.completed == self.total:
                    print()
            else:
                print(f"    [{self.completed}/{self.total}] {title[:60]}... "
                      f"(ETA: {eta:.0f}s)", flush=True)


def _extract_one_chunk(c: dict, prev: list, ci: int, total: int,
                       client, model: str, quality_threshold: float,
                       cache_dir, progress: ProgressTracker = None) -> Optional[tuple]:
    """Phase C: 提取单个 chunk (线程安全)。返回 (chunk_skus, chunk_quality)。"""
    from .skill_gen import score_sku
    from .config import MIN_EXECUTION_BODY_CHARS

    if progress is None:
        print(f"    [{ci+1}/{total}] {c['title'][:60]}...", end=" ", flush=True)

    # #4: 检查缓存 (带内容 hash)
    if cache_dir:
        cache_key = _get_cache_key(c)
        cache_file = cache_dir / f"{cache_key}.json"
        if cache_file.exists():
            try:
                cached = json.loads(cache_file.read_text(encoding="utf-8"))
                chunk_skus = {}; chunk_quality = {"total": 0, "high": 0, "low": 0,
                    "low_ids": [], "scores": {}, "cache_hits": len(cached)}
                for sku_raw in cached:
                    exe = sku_raw.get("execution_body", "")
                    if not exe or len(exe) < MIN_EXECUTION_BODY_CHARS: continue
                    uid = f"sku_{ci:04d}_{len(chunk_skus):02d}"
                    tags = sku_raw.get("tags", []);
                    if isinstance(tags, str): tags = [t.strip() for t in tags.split(",")]
                    variables = sku_raw.get("variables", [])
                    if isinstance(variables, str): variables = []
                    q = score_sku(exe, tags, variables, len(sku_raw.get("constraints", [])))
                    sku = build_sku_dict(uid, c, sku_raw, tags, variables, q, quality_threshold)
                    chunk_skus[uid] = sku; chunk_quality["total"] += 1
                    if q["total"] >= quality_threshold: chunk_quality["high"] += 1
                    else: chunk_quality["low"] += 1
                print(f"\r-> {len(cached)} SKU(s) [cached]    ", flush=True) if progress and progress._use_bar else print(f"-> {len(cached)} SKU(s) [cached]")
                return (chunk_skus, chunk_quality)
            except Exception:
                pass

    # LLM 提取
    raw = call_llm_with_retry(
        client, model,
        [{"role": "system", "content": SKU_EXTRACTION_SYSTEM},
         {"role": "user", "content": build_user_prompt(c['title'], c['content'], prev)}],
    )

    chunk_quality = {"total": 0, "high": 0, "low": 0, "low_ids": [],
                     "scores": {}, "json_errors": 0, "network_errors": 0, "cache_hits": 0}

    if raw is None:
        print("\rNETWORK ERROR         ", flush=True) if progress and progress._use_bar else print("NETWORK ERROR")
        chunk_quality["network_errors"] += 1
        return ({}, chunk_quality)

    extracted = repair_json(raw)
    if extracted is None:
        print("\rJSON ERROR, retrying...", end=" ", flush=True) if progress and progress._use_bar else print("JSON ERROR, retrying...", end=" ", flush=True)
        retry_raw = call_llm_with_retry(
            client, model,
            [{"role": "system", "content": SKU_EXTRACTION_SYSTEM},
             {"role": "user", "content": f"{build_user_prompt(c['title'], c['content'], prev)}\n\nCRITICAL: Return ONLY the JSON list. No markdown fences."}],
            max_retries=1, temperature=0.0,
        )
        if retry_raw: extracted = repair_json(retry_raw)
        if extracted is None:
            print("\rSTILL JSON ERROR     ", flush=True) if progress and progress._use_bar else print("STILL JSON ERROR")
            chunk_quality["json_errors"] += 1
            return ({}, chunk_quality)
        print("OK", end=" ", flush=True)

    chunk_skus = {}; n = 0
    for sku_raw in extracted:
        if not isinstance(sku_raw, dict): continue
        exe = sku_raw.get("execution_body", "")
        if not exe or len(exe) < MIN_EXECUTION_BODY_CHARS: continue
        uid = f"sku_{ci:04d}_{len(chunk_skus):02d}"
        tags = sku_raw.get("tags", [])
        if isinstance(tags, str): tags = [t.strip() for t in tags.split(",")]
        variables = sku_raw.get("variables", [])
        if isinstance(variables, str): variables = []
        q = score_sku(exe, tags, variables, len(sku_raw.get("constraints", [])))
        sku = build_sku_dict(uid, c, sku_raw, tags, variables, q, quality_threshold)
        chunk_skus[uid] = sku; n += 1; chunk_quality["total"] += 1
        if q["total"] >= quality_threshold: chunk_quality["high"] += 1
        else: chunk_quality["low"] += 1

    # #4: 保存缓存 (带内容 hash)
    if cache_dir and extracted:
        try:
            cache_key = _get_cache_key(c)
            (cache_dir / f"{cache_key}.json").write_text(json.dumps(extracted, ensure_ascii=False))
        except Exception: pass

    print(f"\r-> {n} SKU(s)    ", flush=True) if progress and progress._use_bar else print(f"-> {n} SKU(s)")
    return (chunk_skus, chunk_quality)


def _merge_quality(total_q: dict, chunk_q: dict):
    """合并质量统计。"""
    for k in ["total", "high", "low", "json_errors", "network_errors", "cache_hits"]:
        total_q[k] = total_q.get(k, 0) + chunk_q.get(k, 0)


def _flush_skus(output_dir: Path, skus: dict):
    """H1: 将当前 SKU 写入磁盘 (崩溃恢复)。"""
    sd = output_dir / "skus" / "skus"
    sd.mkdir(parents=True, exist_ok=True)
    for uid, sku in skus.items():
        (sd / f"{uid}.json").write_text(json.dumps(sku, ensure_ascii=False, indent=2), encoding="utf-8")


def build_sku_dict(uid: str, chunk: dict, raw: dict, tags: list,
                   variables: list, q: dict, threshold: float) -> dict:
    """构建标准 SKU 字典 (消除重复代码)。"""
    return {
        "metadata": {"uuid": uid, "name": raw.get("name", chunk['title'][:100]),
                     "source_ref": {"chunk_id": chunk['id'], "snippet": raw.get("execution_body", "")[:100]}},
        "context": {"applicable_objects": raw.get("objects", [])[:5],
                    "prerequisites": raw.get("prerequisites", [])[:5],
                    "constraints": raw.get("constraints", [])[:5]},
        "trigger": {"condition_logic": raw.get("trigger", "")},
        "core_logic": {"logic_type": raw.get("logic_type", "Formula"),
                       "execution_body": raw.get("execution_body", ""),
                       "variables": variables[:10]},
        "output": {"output_type": raw.get("output_type", "Value"),
                   "result_template": raw.get("result_template", "")},
        "custom_attributes": {"domain_tags": tags[:8],
            "confidence": "high" if q["total"] >= threshold else "low"},
        "_quality": q,
    }

"""S10: full.md → full_cn.md 自动翻译 (v7.4)。

参考 My_Trans_ChatGPT_Gemini.py 的 Two-Pass 架构：
Phase 1: 提取术语表 (≥40K chars 时启用)
Phase 2: 带术语约束的精准翻译
"""
import json, logging, re, time
from pathlib import Path

logger = logging.getLogger(__name__)

# ── 翻译系统提示词 (复用自 My_Trans_ChatGPT_Gemini.py) ──
TRANSLATION_SYSTEM = """你是一位专业的 IT 技术文档与科研论文翻译专家。
我现在会将一份长篇 Markdown 文档的大章节发给你。请将其中的英文彻底、完整地翻译成流畅且专业的简体中文。
【严格要求】：
1. 绝对保持原有的 Markdown 排版格式不变（包括各级标题、加粗、斜体、列表、表格、引用块、YAML Front Matter 等）。
2. 代码块内的代码不要翻译，仅可酌情翻译代码注释。
3. 链接（[文本](链接)）、图片标签（![说明](链接)）、数学公式（$公式$ 或 $$公式$$）、HTML 标签、转义字符必须原样保留。
4. 务必逐字逐句翻译，绝对不允许擅自省略、总结、合并或跳过任何段落。
5. 若某些内容本身已是中文，则保持原意与格式，不要改写成别的风格。
6. 【克制使用中英对照】：仅当遇到**带有特定英文简称**的专有名词（如 脉冲重复频率 (PRF)），或者**极度生僻、极具争议**的新核心术语时，才使用『中文 (英文/简称)』格式。对于常见的通用技术词汇（如雷达模拟器、风场、相控阵、时间序列、散射体等），请直接翻译为纯中文，绝对不要在后面加括号附带英文原词，避免译文显得臃肿死板！
7. 直接输出翻译后的内容，绝对不要输出任何多余的寒暄、解释、前言或结尾。
8. 【极其重要】：文档中出现的人名（如作者姓名）、机构名称、参考文献列表等，请务必保留英文原文，绝对不要进行中文音译！
9. 【图表截断修复】：由于原文档排版问题，完整的句子可能会被图片标签 `![...](...)` 或图注强行从中间截断。遇到此类情况时，请将该句子前后拼接理解，翻译成一句通顺连贯的中文，并将图片标签统一移动到该段完整译文的【上方】或【下方】，绝对不要在中文译文的句子中间生硬地插入图片代码！
10. 【API/缩写/命令行不译】：API 函数名、命令行参数、配置文件键名、代码标识符、寄存器名称等纯技术符号必须保持原样。例如：`malloc()`、`/dev/sda`、`max_connections` 等绝对不要翻译。
11. 【表格逐格翻译】：表格的每个单元格独立翻译，表头翻译为中文。表格的列数、行数、对齐方式必须与原文完全一致。
12. 【图注紧跟图片】：图片引用 `![caption](path)` 中的 caption 翻译为中文，图片标签整体移动到段落外部。
13. 【目录/索引保留原样】：如果文档包含目录（TOC）或索引章节，直接保留英文原文不作翻译。"""

# ── 术语提取系统提示词 (复用) ──
EXTRACTION_SYSTEM = """你是一位资深的 IT 技术与科研论文翻译专家。
请阅读接下来的 Markdown 文本，提取出其中最具代表性的英文专业术语、核心概念，并给出精准的简体中文翻译。
【提取范围与格式的严格约束】：
1. 宁缺毋滥：仅提取极其核心、高度专业的术语，或带有特定缩写的专有名词。绝对不要提取普通的通用技术词汇（例如 Wind Field、Scatterers、Simulators、Signals 等基础名词）。
2. 如果在文本中遇到了带有简称定义的术语（如 Software Defined Radio (SDR)），请务必将"全称"和"简称"作为两个独立的条目分别提取。
3. 为了方便学术文献的对照阅读，针对带有简称的术语，其目标翻译请务必采用『中文全称 (英文简称)』的格式（例如：脉冲重复频率 (PRF)）。不带简称的纯英文核心术语，直接翻译为纯中文即可，不要带英文括号。
4. 绝对只输出合法的 JSON 格式，不要输出任何解释性文字或 Markdown 代码块标记（如 ```json）。
格式示例：
{
    "Radar Cross Section": "雷达截面积 (RCS)",
    "RCS": "雷达截面积 (RCS)",
    "Orthogonal Frequency Division Multiplexing": "正交频分复用 (OFDM)"
}"""

GLOSSARY_THRESHOLD = 40_000  # 超过此字符数启用术语表
CHUNK_SOFT_LIMIT = 40_000   # H1 标题处切分
CHUNK_HARD_LIMIT = 50_000   # 空行处切分 (lesson #8: 125KB导致~500重复字符)
CHUNK_ABSOLUTE_LIMIT = 60_000  # 强制切分
FREQUENCY_PENALTY = 0.2
MAX_RETRIES = 3
RETRY_BACKOFF = 3.0
MAX_TOKENS_TRANSLATE = 16384  # #8: 从 100K 降到合理值

FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
ATX_H1_RE = re.compile(r"^\s{0,3}#(?!#)\s+")


def _split_by_headings(text: str) -> list:
    """按标题切分 Markdown。H1 优先 → 空行 → 绝对阈值。代码块内不切。"""
    if not text:
        return []
    lines = text.splitlines(keepends=True)
    chunks, current, current_len = [], [], 0
    in_fence, fence_char, fence_len = False, "", 0

    def flush():
        nonlocal current, current_len
        if current:
            chunks.append("".join(current))
            current, current_len = [], 0

    for i, line in enumerate(lines):
        next_line = lines[i + 1] if i + 1 < len(lines) else ""

        # 代码块检测
        fm = FENCE_RE.match(line)
        if fm:
            marker = fm.group(1)
            ch, cl = marker[0], len(marker)
            if not in_fence:
                in_fence, fence_char, fence_len = True, ch, cl
            elif ch == fence_char and cl >= fence_len:
                in_fence, fence_char, fence_len = False, "", 0

        # H1 切分
        if current and not in_fence and current_len >= CHUNK_SOFT_LIMIT:
            if ATX_H1_RE.match(line):
                flush()

        current.append(line)
        current_len += len(line)

        # 空行切分
        if current and not in_fence and current_len >= CHUNK_HARD_LIMIT and line.strip() == "":
            flush()
        elif current and current_len >= CHUNK_ABSOLUTE_LIMIT:
            logger.warning(f"Chunk exceeds absolute limit ({CHUNK_ABSOLUTE_LIMIT}), force-split")
            flush()

    flush()
    return chunks


def _strip_thinking(raw: str) -> str:
    """Strip Qwen </think> prefix."""
    if raw.startswith("</think>"):
        return raw.split("\n", 1)[-1].strip()
    if "\n</think>" in raw:
        return raw.split("</think>", 1)[-1].strip()
    return raw


def _call_llm(client, model: str, messages: list, temperature: float = 0.2,
              max_tokens: int = 4096, frequency_penalty: float = 0.0,
              timeout: int = 300) -> str:
    """带重试的 LLM 调用。"""
    last_error = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            response = client.chat.completions.create(
                model=model, messages=messages,
                temperature=temperature, max_tokens=max_tokens,
                frequency_penalty=frequency_penalty,
                timeout=timeout,
            )
            raw = response.choices[0].message.content.strip()
            return _strip_thinking(raw)
        except Exception as e:
            last_error = e
            logger.warning(f"LLM attempt {attempt}/{MAX_RETRIES}: {str(e)[:80]}")
            if attempt < MAX_RETRIES:
                time.sleep(RETRY_BACKOFF * (2 ** (attempt - 1)))
    raise RuntimeError(f"LLM call failed after {MAX_RETRIES} attempts: {last_error}")


# ═══════════════ Phase 1: 术语提取 ═══════════════

def _extract_glossary(chunks: list, client, model: str) -> dict:
    """从多个 chunk 中提取全局术语表。"""
    glossary_path = None  # 由调用者管理
    glossary = {}
    total = len(chunks)

    for i, chunk in enumerate(chunks):
        logger.info(f"  Glossary extraction [{i+1}/{total}] ({len(chunk)} chars)")
        try:
            result = _call_llm(
                client, model,
                messages=[
                    {"role": "system", "content": EXTRACTION_SYSTEM},
                    {"role": "user", "content": f"请提取以下文本中的术语并返回 JSON：\n\n{chunk[:8000]}"},
                ],
                temperature=0.1, max_tokens=4096, timeout=120,
            )
            # 提取 JSON
            m = re.search(r'\{.*\}', result, re.DOTALL)
            if m:
                chunk_glossary = json.loads(m.group(0))
                for en, zh in chunk_glossary.items():
                    if en not in glossary:
                        glossary[en] = zh
        except Exception as e:
            logger.warning(f"  Glossary extraction chunk {i+1} failed: {e}")

    logger.info(f"  Glossary: {len(glossary)} terms extracted")
    return glossary


def _build_glossary_prompt(chunk_text: str, glossary: dict) -> str:
    """动态匹配当前 chunk 中出现的术语，注入系统提示。"""
    local = {}
    for en, zh in glossary.items():
        try:
            if re.search(r'\b' + re.escape(en) + r'\b', chunk_text, re.IGNORECASE):
                local[en] = zh
        except re.error:
            pass
    if not local:
        return ""
    lines = ["\n\n【全局强制术语表】（请务必遵循以下翻译，保持上下文一致）："]
    for en, zh in local.items():
        lines.append(f"- {en} -> {zh}")
    return "\n".join(lines)


# ═══════════════ Phase 2: 翻译 ═══════════════

def _translate_chunks(chunks: list, client, model: str, glossary: dict,
                      full_cn: Path, progress_path: Path):
    """逐块翻译，支持断点续传 + 失败块自动重试。"""
    total = len(chunks)
    completed = 0
    failed_set = set()

    # 读取进度
    if progress_path.exists():
        try:
            state = json.loads(progress_path.read_text(encoding="utf-8"))
            completed = state.get("completed", 0)
            failed_list = state.get("failed_chunks", [])
            if isinstance(failed_list, list):
                failed_set = set(failed_list)
            if completed > 0:
                logger.info(f"  Resuming translation from chunk {completed + 1}/{total}"
                           f" (had {len(failed_set)} failed)")
        except Exception:
            logger.warning("  Progress file corrupt — restarting from beginning")
            completed = 0

    mode = "w" if completed == 0 else "a"
    if mode == "w":
        logger.info("  Starting fresh translation")
    with open(full_cn, mode, encoding="utf-8", newline="") as f_out:
        for i in range(completed, total):
            chunk = chunks[i]
            logger.info(f"  Translating chunk [{i+1}/{total}] ({len(chunk)} chars)")

            glossary_prompt = _build_glossary_prompt(chunk, glossary) if glossary else ""
            system_prompt = TRANSLATION_SYSTEM + glossary_prompt

            # ── 尝试翻译 (含多层质量检测 + 多次重试) ──
            translated = _translate_one_chunk(
                client, model, chunk, system_prompt, i, total)

            if translated is None:
                # 所有重试均失败 → 保留英文原文作为 fallback
                logger.error(f"  Chunk {i+1} ALL RETRIES FAILED — keeping original English")
                failed_set.add(i)
                f_out.write(f"\n\n<!-- ⚠ CHUNK {i+1} TRANSLATION FAILED — original English preserved below -->\n\n")
                f_out.write(chunk)
                f_out.write("\n")
            else:
                f_out.write(translated)
            f_out.flush()

            # 保存进度 (记录哪些块失败)
            json.dump({"completed": i + 1, "total": total,
                       "failed_chunks": sorted(failed_set)},
                      progress_path.open("w", encoding="utf-8"),
                      ensure_ascii=False, indent=2)
            time.sleep(0.3)

    if failed_set:
        logger.warning(f"  {len(failed_set)} chunk(s) could not be translated "
                       f"(original English preserved)")
    progress_path.unlink(missing_ok=True)


def _translate_one_chunk(client, model: str, chunk: str, system_prompt: str,
                         chunk_idx: int, total: int) -> str | None:
    """翻译单个 chunk，含多层质量检测和重试。返回译文或 None（不可恢复失败）。"""
    max_retries = MAX_RETRIES
    min_output_ratio = 0.25  # 输出 < 输入 25% → 视为内容丢失

    for attempt in range(max_retries):
        temperature = min(0.2 + attempt * 0.15, 0.8)
        penalty = min(FREQUENCY_PENALTY + attempt * 0.2, 0.8)
        try:
            translated = _call_llm(
                client, model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": f"请翻译以下 Markdown 文档片段：\n\n{chunk}"},
                ],
                temperature=temperature, max_tokens=MAX_TOKENS_TRANSLATE,
                frequency_penalty=penalty, timeout=600,
            )
        except Exception as e:
            logger.warning(f"  Chunk {chunk_idx+1}/{total} API error "
                          f"(attempt {attempt+1}/{max_retries}): {str(e)[:80]}")
            if attempt < max_retries - 1:
                time.sleep(RETRY_BACKOFF * (2 ** attempt))
            continue

        # ── 质量检测 1: 输出过短 (大段内容丢失) ──
        if len(translated) < len(chunk) * min_output_ratio:
            logger.warning(
                f"  Chunk {chunk_idx+1}/{total} output TOO SHORT "
                f"(input {len(chunk)} → output {len(translated)} chars, "
                f"ratio {len(translated)/max(len(chunk),1):.1%}). Retrying...")
            if attempt < max_retries - 1:
                time.sleep(RETRY_BACKOFF)
            continue

        # ── 质量检测 2: 复读 (输出异常过长) ──
        if len(translated) > len(chunk) * 2.5 and len(translated) > 200:
            logger.warning(
                f"  Chunk {chunk_idx+1}/{total} REPETITION detected "
                f"(input {len(chunk)} → output {len(translated)} chars). Retrying...")
            if attempt < max_retries - 1:
                time.sleep(RETRY_BACKOFF)
            continue

        # ── 通过所有检测 ──
        return translated

    return None


# ═══════════════ 翻译后验证 ═══════════════

def _verify_latex(content: str) -> list:
    """LaTeX 四重检查 (来自 verify_latex_final.py)。
    返回警告列表，空列表 = 全部通过。"""
    warnings = []
    # 排除代码块
    no_code = re.sub(r'```.*?```', '', content, flags=re.DOTALL)

    # 1. $$ 配对
    dd_count = len(re.findall(r'\$\$', no_code))
    if dd_count % 2 != 0:
        warnings.append(f"$$ count is odd ({dd_count})")

    # 2. $$ 块内大括号平衡 (排除 \left\{...\right. 模式 — lesson #16)
    blocks = re.findall(r'\$\$(.*?)\$\$', no_code, re.DOTALL)
    for i, body in enumerate(blocks):
        opens = body.count('{')
        closes = body.count('}')
        # 排除 \left\{ 和 \right\} 的影响
        left_brace_escaped = len(re.findall(r'\\left\\\{', body)) + len(re.findall(r'\\\{', body))
        right_brace_escaped = len(re.findall(r'\\right\\\}', body)) + len(re.findall(r'\\\}', body))
        if opens - left_brace_escaped != closes - right_brace_escaped:
            warnings.append(f"$$ block #{i+1}: unbalanced braces ({opens} open, {closes} close)")

    # 3. \begin/\end 配对
    begins = re.findall(r'\\begin\{(\w+)\}', no_code)
    ends = re.findall(r'\\end\{(\w+)\}', no_code)
    from collections import Counter
    b_cnt, e_cnt = Counter(begins), Counter(ends)
    for k in sorted(set(list(b_cnt.keys()) + list(e_cnt.keys()))):
        if b_cnt[k] != e_cnt[k]:
            warnings.append(f"\\begin/\\end mismatch: {k} (begin={b_cnt[k]}, end={e_cnt[k]})")

    # 4. 中文字符混入行内数学模式
    inline_math = re.findall(r'(?<!\$)\$(?!\$)([^$]+?)\$(?!\$)', no_code)
    cn_in_math = sum(1 for m in inline_math if re.search(r'[一-鿿]', m))
    if cn_in_math > 0:
        warnings.append(f"{cn_in_math} inline formulas contain Chinese characters")

    return warnings


def _verify_line_count(orig_text: str, translated_text: str) -> bool:
    """行数比对 (lesson #9): 差异 >5% 警告。"""
    orig_lines = len(orig_text.splitlines())
    trans_lines = len(translated_text.splitlines())
    if orig_lines == 0:
        return True
    diff_pct = abs(trans_lines - orig_lines) / orig_lines * 100
    if diff_pct > 5:
        logger.warning(
            f"  Line count mismatch: original={orig_lines}, translated={trans_lines} "
            f"({diff_pct:.1f}% difference — may indicate corruption)")
        return False
    return True


# ═══════════════ 主入口 ═══════════════

def translate_markdown(full_md: Path, full_cn: Path, client, model: str):
    """翻译 full.md → full_cn.md。文件大时分两阶段。"""
    # 时间戳判断
    if full_cn.exists() and full_md.exists():
        if full_cn.stat().st_mtime > full_md.stat().st_mtime:
            logger.info("[10/10] Translation (SKIPPED — full_cn.md is newer)")
            return
        logger.info("[10/10] Re-translating (full.md has been updated)")

    logger.info("[10/10] Translating full.md → full_cn.md")
    text = full_md.read_text(encoding="utf-8")

    # #15: 控制字符清洗 (MinerU 可能产生 \x01 SOH 等)
    text = text.replace('\x01', '').replace('\x00', '')

    if not text.strip():
        full_cn.write_text("", encoding="utf-8")
        return

    # 切分
    chunks = _split_by_headings(text)
    logger.info(f"  Split into {len(chunks)} chunks")

    # Phase 1: 术语表（仅大文件）
    glossary = {}
    progress_path = full_cn.with_suffix(".progress_cn.json")
    need_glossary = len(text) >= GLOSSARY_THRESHOLD and len(chunks) > 3

    if need_glossary:
        logger.info("  Phase 1: Extracting glossary...")
        from .client import get_llm_client_for
        gc, gm = get_llm_client_for("glossary")
        sample_chunks = [chunks[i] for i in range(0, len(chunks), max(1, len(chunks) // 8))][:8]
        glossary = _extract_glossary(sample_chunks, gc, gm)

    # Phase 2: 翻译
    logger.info("  Phase 2: Translating chunks...")
    _translate_chunks(chunks, client, model, glossary, full_cn, progress_path)

    # 翻译后验证
    translated_text = full_cn.read_text(encoding="utf-8")
    _verify_line_count(text, translated_text)

    latex_warnings = _verify_latex(translated_text)
    if latex_warnings:
        logger.warning(f"  LaTeX issues found ({len(latex_warnings)}):")
        for w in latex_warnings:
            logger.warning(f"    - {w}")
    else:
        logger.info("  LaTeX verification: OK")

    logger.info(f"  Translation complete: {full_cn}")

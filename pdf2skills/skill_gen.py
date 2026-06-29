"""Skill generation — LLM semantic grouping + SKILL.md writing."""
import json, re, shutil, time, textwrap
from pathlib import Path
from collections import defaultdict
from .client import get_llm_client


def score_sku(execution: str, tags: list, variables: list,
              n_constraints: int = 0) -> dict:
    """6 维质量评分。"""
    s = {}
    cl = len(execution)
    s["completeness"] = 1.0 if cl > 500 else 0.8 if cl > 300 else 0.5 if cl > 150 else 0.2

    # #6/#20c: 增强公式检测 — LaTeX 命令 + 纯文本数学
    LATEX_PATTERNS = [
        r'\$\$', r'\$[^$]+\$',                          # inline/display math
        r'\\frac\{', r'\\sum', r'\\int', r'\\prod',     # operations
        r'\\sqrt', r'\\log', r'\\exp', r'\\lim',        # functions
        r'\\alpha', r'\\beta', r'\\gamma', r'\\delta',  # Greek letters
        r'\\theta', r'\\lambda', r'\\sigma', r'\\phi',
        r'\\rho', r'\\omega', r'\\mu', r'\\eta', r'\\epsilon',
        r'\\partial', r'\\nabla', r'\\infty',           # symbols
        r'\\begin\{', r'\\end\{',                       # environments
        r'\\left', r'\\right', r'\\cdot', r'\\times',   # delimiters
        r'\\pm', r'\\mp', r'\\approx', r'\\propto',     # operators
        r'\\hat', r'\\bar', r'\\vec', r'\\dot',         # accents
        r'\\text', r'\\mathrm', r'\\mathbf',            # text in math
        r'\\langle', r'\\rangle', r'\\mid', r'\\vert',  # brackets
        r'\\longrightarrow', r'\\rightarrow', r'\\Rightarrow',  # arrows
    ]
    latex_fc = sum(len(re.findall(p, execution)) for p in LATEX_PATTERNS)

    # 纯文本数学 fallback (权重 0.6)
    PLAIN_MATH_PATTERNS = [
        r'(?<!\$)\b[A-Za-z_]\w*\s*=\s*[A-Za-z\d]',       # x = y
        r'\b\d+(?:\.\d+)?\s*[-+*/^]\s*\d+(?:\.\d+)?',     # 3.14 * 2^5
        r'(?i)\b(?:log|ln|sin|cos|tan|exp|sqrt|abs|max|min)\s*\(',  # log(x)
        r'[α-ωΑ-Ω]',                                       # Unicode Greek
        r'\b\d+(?:\.\d+)?\s*(?:dBZ|dBm|mW|kHz|MHz|GHz|mm|cm|km|m/s|kg|dB|deg|rad)\b',  # units
        r'[∑∫∏√∞∂∇±≈≠≤≥]',                               # math Unicode symbols
        r'\b(?:coefficient|factor|index|ratio|parameter|constant|wavelength)\b',
        r'_{[A-Za-z]+}',                                    # plain text subscript _{xx}
        r'\^\{[A-Za-z\d]+\}',                               # plain text superscript ^{xx}
    ]
    plain_fc = sum(len(re.findall(p, execution)) for p in PLAIN_MATH_PATTERNS)

    # #3: 混合计数 + 上限防饱和 — LaTeX 权重 1.0, 纯文本权重 0.6
    fc = min(latex_fc + int(plain_fc * 0.6), 25)
    # 提高阈值使评分更具区分度
    if fc >= 15: s["formula_density"] = 1.0
    elif fc >= 10: s["formula_density"] = 0.9
    elif fc >= 6: s["formula_density"] = 0.7
    elif fc >= 3: s["formula_density"] = 0.5
    elif fc >= 1: s["formula_density"] = 0.3
    else: s["formula_density"] = 0.1
    ss = 0.0
    if re.search(r'\d+\.\s+\w+', execution): ss += 0.3
    if execution.count('\n') > 3: ss += 0.3
    if any(kw in execution.lower() for kw in ["step","procedure","algorithm"]): ss += 0.4
    s["structure"] = min(ss, 1.0)
    aa = 0.0
    if re.search(r'(?i)if\s+.+\s+then', execution): aa += 0.5
    if any(kw in execution.lower() for kw in ["apply","use","compute","estimate"]): aa += 0.3
    s["actionable"] = min(aa, 1.0)
    s["tag_richness"] = 1.0 if len(tags) >= 4 else 0.6 if len(tags) >= 2 else 0.3
    s["variable_quality"] = 1.0 if len(variables) >= 3 else 0.6 if len(variables) >= 1 else 0.1
    s["constraint_quality"] = 1.0 if n_constraints >= 2 else 0.5 if n_constraints >= 1 else 0.0
    from .config import get_quality_weights
    w = get_quality_weights()  # R6: 从配置读取权重
    s["total"] = round(sum(s[k]*w[k] for k in w), 3)
    return s


# ═══════════════ LLM 语义分组 ═══════════════
SKILL_GROUPING_SYSTEM = textwrap.dedent("""\
You are organizing knowledge units into thematic skills.
Each unit has an ID (like "sku_001"), a name, and tags.

Group related units together. Return ONLY a JSON object:
{"Skill Name": ["sku_001", "sku_003"], "Another Skill": ["sku_002", "sku_005"]}

===== GOOD EXAMPLE =====
Units:
  sku_001: Radar Equation for Point Targets [radar-equation, scattering]
  sku_002: Weather Radar Equation for Volume Targets [radar-equation, reflectivity]
  sku_003: Raindrop Size Distribution Gamma Model [DSD, microphysics]
  sku_004: Marshall-Palmer Exponential DSD [DSD, microphysics]
  sku_005: Antenna Beam Pattern for Parabolic Dish [antenna, beam-pattern]

Good grouping:
{
  "Radar Equation Fundamentals": ["sku_001", "sku_002"],
  "Drop Size Distribution Models": ["sku_003", "sku_004"],
  "Antenna and Beam Patterns": ["sku_005"]
}

===== BAD EXAMPLE (too granular — DO NOT DO THIS) =====
{
  "Radar Equation for Point Targets": ["sku_001"],
  "Weather Radar Equation for Volume Targets": ["sku_002"],
  "Raindrop Size Distribution Gamma Model": ["sku_003"],
  "Marshall-Palmer Exponential DSD": ["sku_004"],
  "Antenna Beam Pattern": ["sku_005"]
}
WHY BAD: Too many single-unit skills. Merge related ones.

===== RULES =====
- Each skill should have 2-15 units (merge when possible)
- Use broader theme names: "Radar Hardware" not "Magnetron" + "Klystron" + "SSPA"
- Use the EXACT unit IDs provided — do not modify them
- Every unit ID must appear in exactly ONE skill
- Return ONLY valid JSON, no explanations, no markdown fences
- Before returning, SELF-CHECK: count total units in output = count in input
""")

def llm_group_skills(skus: dict, client, model: str) -> dict:
    """用 LLM 将 SKU 语义分组为技能。"""
    if len(skus) <= 12:
        groups = defaultdict(list)
        for uid, s in skus.items():
            tags = s["custom_attributes"]["domain_tags"]
            if tags: groups[tags[0]].append(uid)
        return dict(groups)

    # 构建简洁的 SKU 列表 (用 UID + 前2个标签)
    sku_list = []
    for uid, s in skus.items():
        name = s["metadata"]["name"]
        # 清理 LaTeX 符号
        name_clean = re.sub(r'\$[^$]*\$', '', name).strip()
        name_clean = re.sub(r'\\[a-zA-Z]+', '', name_clean).strip()
        tags = s["custom_attributes"]["domain_tags"][:3]
        sku_list.append(f"{uid}: {name_clean[:60]} [{', '.join(tags)}]")

    # 限制长度
    sku_text = "\n".join(sku_list)
    if len(sku_text) > 6000:
        sku_text = sku_text[:6000] + "\n... (truncated)"

    prompt = f"""Group these {len(skus)} units into 4-12 thematic skills.
Return JSON: {{"skill_name": ["uid1", "uid2"], ...}}

Units:
{sku_text}"""

    # 重试最多 3 次 (和 SKU 提取一样)
    for attempt in range(3):
        try:
            response = client.chat.completions.create(
                model=model,
                messages=[{"role": "system", "content": SKILL_GROUPING_SYSTEM},
                          {"role": "user", "content": prompt}],
                temperature=0.1 if attempt == 0 else 0.3,  # 重试时提高温度
                max_tokens=2048,
            )
            raw = response.choices[0].message.content.strip()
            if raw.startswith("</think>"): raw = raw.split("\n", 1)[-1].strip()
            # 清理
            if raw.startswith("```"):
                raw = re.sub(r'^```\w*\s*', '', raw)
                raw = re.sub(r'\s*```$', '', raw)
            # 解析
            groups = json.loads(raw)
            if isinstance(groups, dict) and groups:
                valid_uids = set(skus.keys())
                result = {}
                for sn, uid_list in groups.items():
                    valid = [u for u in uid_list if u in valid_uids]
                    if valid: result[sn] = valid
                if result:
                    print(f"  LLM grouped into {len(result)} skills (attempt {attempt+1})")
                    return result
        except Exception as e:
            if attempt < 2:
                time.sleep(1)  # 短暂等待后重试
            else:
                print(f"  LLM grouping failed after 3 attempts: {str(e)[:60]}")

    # Fallback: tag-based with smarter merging
    print("  Using tag-based grouping")
    groups = defaultdict(list)
    for uid, s in skus.items():
        tags = s["custom_attributes"]["domain_tags"]
        if tags: groups[tags[0]].append(uid)

    # Keep groups of 2+
    merged = {t: sl for t, sl in groups.items() if len(sl) >= 2}
    singletons = [(t, sl[0]) for t, sl in groups.items() if len(sl) == 1]

    for t, uid in singletons:
        s = skus[uid]
        my_tags = set(s["custom_attributes"]["domain_tags"])
        best, best_score = None, 0
        for mt in merged:
            if mt in my_tags:
                best, best_score = mt, 2; break
            for muid in merged[mt]:
                mtags = set(skus[muid]["custom_attributes"]["domain_tags"])
                overlap = len(my_tags & mtags)
                if overlap > best_score: best, best_score = mt, overlap
        if best:
            merged[best].append(uid)  # Always merge, even with score=0
        else:
            merged[t] = [uid]

    return merged


# ═══════════════ E2: LLM 批量写技能描述 ═══════════════
def llm_skill_descriptions(all_skills: dict, skus: dict) -> dict:
    """用单次 LLM 调用为所有技能批量生成专业描述 (替代逐个调用的 E2)。"""
    skill_list = []
    for tag, sl in all_skills.items():
        names = [skus[uid]["metadata"]["name"] for uid in sl[:5] if uid in skus]
        skill_list.append({"tag": tag, "count": len(sl), "samples": names[:3]})

    if not skill_list:
        return {}

    prompt = f"""Write a 1-2 sentence technical description for each of these {len(skill_list)} skills.
Be specific. Mention the domain, key topics, and when to use each skill.
Return a JSON object: {{"Skill Tag": "description text", ...}}

Skills:
{json.dumps(skill_list, ensure_ascii=False, indent=2)[:6000]}"""

    for attempt in range(3):
        try:
            client, model = get_llm_client()
            response = client.chat.completions.create(
                model=model,
                messages=[{"role": "system", "content": "You write concise technical skill descriptions. Return ONLY valid JSON."},
                          {"role": "user", "content": prompt}],
                temperature=0.3 if attempt > 0 else 0.1,
                max_tokens=2048,
            )
            raw = response.choices[0].message.content.strip()
            if raw.startswith("</think>"): raw = raw.split("\n", 1)[-1].strip()
            if raw.startswith("```"):
                raw = re.sub(r'^```\w*\s*', '', raw)
                raw = re.sub(r'\s*```$', '', raw)
            result = json.loads(raw)
            if isinstance(result, dict) and result:
                return result
        except Exception as e:
            if attempt < 2:
                time.sleep(1)
            else:
                print(f"  Batch description failed: {str(e)[:60]}")

    # #16: 增强的 fallback — 从 SKU 名提取动作动词和主题
    fallback = {}
    for tag, sl in all_skills.items():
        names = [skus[uid]["metadata"]["name"] for uid in sl[:5] if uid in skus]

        # 检测动作类型
        actions = set()
        for name in names:
            for pattern, verb in [
                (r'\b(Calculat|Comput|Estim|Measur|Detect|Classif|Predict|Analyz|Simulat|Deriv)', 'computation'),
                (r'\b(Design|Config|Setup|Install|Deploy|Build|Construct)', 'design'),
                (r'\b(Calibrat|Correct|Adjust|Optimiz|Improve|Enhance|Compensat)', 'calibration'),
                (r'\b(Convert|Transform|Map|Translate)', 'conversion'),
                (r'\b(Select|Choose|Determine|Identify|Discriminat)', 'selection'),
                (r'\b(Model|Represent|Describ|Characteriz)', 'modeling'),
            ]:
                if re.search(pattern, name, re.IGNORECASE):
                    actions.add(verb)
                    break

        domain = tag.replace('_', ' ').replace('-', ' ').title()
        action_desc = " and ".join(sorted(actions)[:2]) if actions else "analysis"
        sample_topics = ", ".join(n[:60] for n in names[:2]) if names else tag
        fallback[tag] = (
            f"Covers {domain.lower()} {action_desc} across {len(sl)} knowledge units. "
            f"Key topics include {sample_topics}."
        )
    return fallback


# ═══════════════ 写 Skills 到磁盘 ═══════════════
def write_skills(output_dir: Path, skus: dict, groups: dict,
                 book_title: str = "Document") -> int:
    gd = output_dir / "generated_skills"
    if gd.exists(): shutil.rmtree(gd)
    gd.mkdir(parents=True, exist_ok=True)

    # 检测多分配
    sku_to_skills = defaultdict(list)
    for t, sl in groups.items():
        for uid in sl: sku_to_skills[uid].append(t)
    multi = {uid: tags for uid, tags in sku_to_skills.items() if len(tags) > 1}

    # E2: 批量生成所有技能描述 (单次 LLM 调用)
    descriptions = llm_skill_descriptions(groups, skus)

    sc = 0
    for tag, sl in groups.items():
        sc += 1; sn = tag.replace(" ", "-").replace("/", "-")
        sg = gd / sn; sg.mkdir(parents=True, exist_ok=True)
        desc = descriptions.get(tag, f"Covers {len(sl)} knowledge units about {tag.lower()}.")

        lines = ["---", f"name: {sn}",
                 f"description: {desc}", "---", "",
                 f"# {tag.title()}", "", f"**{len(sl)} SKUs**", ""]
        if len(sl) > 30:
            logger.warning(f"Skill '{tag}' has {len(sl)} SKUs — only first 30 written to SKILL.md")
        for uid in sl[:30]:
            s = skus[uid]; m = s["metadata"]; co = s["core_logic"]; o = s["output"]
            t = s["custom_attributes"]["domain_tags"]
            q = s.get("_quality", {}).get("total", 0)
            chunk_id = m.get("source_ref", {}).get("chunk_id", "?")
            sku_file = f"skus/{uid}.json"
            lines.append(f"## {m['name']} [Q:{q:.2f}]")
            lines.append(f"**UUID:** `{uid}` | Chunk: `{chunk_id}` | File: `{sku_file}`")
            lines.append(f"**Type:** {co['logic_type']} | Tags: {', '.join(t)}")
            lines.append(f"**Trigger:** {s['trigger']['condition_logic']}")
            lines.append("**Core Logic:**")
            # #9: 扩展到 1500 字符，在自然边界截断
            body = co['execution_body']
            if len(body) > 1500:
                # 在最后一个完整句号处截断
                cut = body[:1500].rfind('. ')
                if cut > 1000:
                    body = body[:cut+1]
                else:
                    # fallback: 在最后一个空格处截断
                    cut = body[:1500].rfind(' ')
                    body = body[:cut] if cut > 1000 else body[:1500]
            lines.append(body)
            if co['variables']:
                lines.append("**Variables:** " +
                             ", ".join(f"{v['name']}({v['type']})" for v in co['variables'][:8]))
            lines.append(f"**Output:** {o['result_template']}")
            lines.append("")
        (sg / "SKILL.md").write_text("\n".join(lines), encoding="utf-8")

    # Router
    orphan_count = len(skus) - sum(len(sl) for sl in groups.values())
    idx_l = [f"# {book_title} — Skill Index", "",
             f"> {len(skus)} SKUs → {sc} skills", ""]
    for t in sorted(groups.keys()):
        idx_l.append(f"- [{t}]({t.replace(' ','-').replace('/','-')}/SKILL.md) ({len(groups[t])})")
    if multi:
        idx_l += ["", "## Multi-assigned"]
        for uid, tags in list(multi.items())[:10]:
            idx_l.append(f"- {uid}: {tags}")
    if orphan_count > 0: idx_l.append(f"\n⚠ {orphan_count} orphans")
    (gd / "index.md").write_text("\n".join(idx_l), encoding="utf-8")

    # 写入完整的 skill↔SKU 映射文件 (正向 + 反向)
    skill_mapping = {
        "skills": {tag: {"slug": tag.replace(" ", "-").replace("/", "-"),
                          "sku_count": len(sl),
                          "skus": [{"uuid": uid,
                                     "name": skus[uid]["metadata"]["name"] if uid in skus else "?",
                                     "chunk_id": skus[uid]["metadata"]["source_ref"]["chunk_id"] if uid in skus else "?"}
                                    for uid in sl]}
                   for tag, sl in groups.items()},
        "sku_to_skill": {uid: tag for tag, sl in groups.items() for uid in sl},
    }
    (gd / "skill_mapping.json").write_text(
        json.dumps(skill_mapping, ensure_ascii=False, indent=2), encoding="utf-8")

    return sc

"""Markdown 标题合理性检查器。

检查: 编号序列、层级跳级、伪标题、无编号章节。
输出: HTML 报告 + 控制台摘要。
"""
import re, sys
from pathlib import Path
from collections import Counter

# ── 伪标题模式 ──
PSEUDO_PATTERNS = [
    re.compile(r'^(名称|Name)$'),
    re.compile(r'^(描述|Description)$'),
    re.compile(r'^(参数|Parameters)$'),
    re.compile(r'^(详细|详细信息|详细说明|Details)$'),
    re.compile(r'^(输入|输出|Input|Output).*(数据|Data|格式|Format)$'),
    re.compile(r'^(用户参数|User Parameters|User parameters)$'),
    re.compile(r'^(格式|Format)$'),
    re.compile(r'^(文件名|Filename|File name|FileName)$'),
    re.compile(r'^(配置|Configuration)$'),
    re.compile(r'^(其中|Where)$'),
    re.compile(r'^(例如|For example|Example)：?$'),
    re.compile(r'^(文件位置|File location|File Location)$'),
    re.compile(r'^[A-Za-z_]+\s*[:：].*$'),
    re.compile(r'^[A-Z][a-zA-Z0-9]+[A-Z][a-z]+$'),
]

# ── 无编号但应为章节的标题 ──
KNOWN_CHAPTERS = {
    "目录", "Contents", "引言", "Introduction", "摘要", "Abstract",
    "修改历史", "Change History", "变更历史",
    "专有信息", "Proprietary Information", "产品注册", "Product Registration",
    "参考文献", "References", "致谢", "Acknowledgments",
    "图目录", "List of figures", "表目录", "List of tables",
    "附录", "Appendix", "术语表", "Glossary", "索引", "Index",
    "前言", "Preface", "后记", "Postface",
}


def extract_number(text: str):
    """提取编号: Arabic 1.2.3 或 Roman I. II."""
    m = re.match(r'^(\d+(?:\.\d+)*)\.?\s*', text)
    if m:
        return tuple(int(x) for x in m.group(1).split('.'))
    m = re.match(r'^([IVX]+)\.\s+', text)
    if m:
        roman = {'I':1,'II':2,'III':3,'IV':4,'V':5,'VI':6,'VII':7,'VIII':8,'IX':9,'X':10}
        return (roman.get(m.group(1), 0),)
    return None


def extract_headings(filepath: Path) -> list:
    """提取所有标题: [(行号, 级别, 编号, 文本, 是否伪标题)]."""
    headings = []
    lines = filepath.read_text(encoding="utf-8").splitlines()
    for i, line in enumerate(lines, 1):
        m = re.match(r'^(#{1,6})\s+(.*)', line)
        if not m:
            continue
        level = len(m.group(1))
        text = m.group(2).strip()
        num = extract_number(text)
        is_pseudo = any(p.match(text) for p in PSEUDO_PATTERNS)
        headings.append((i, level, num, text, is_pseudo))
    return headings


def check_headings(md_path: Path, output_html: Path = None) -> dict:
    """全面检查标题合理性，输出 HTML 报告。"""
    if output_html is None:
        output_html = md_path.with_suffix(".headings.html")

    h = extract_headings(md_path)
    if not h:
        print("No headings found.")
        return {}

    # 统计
    level_counts = Counter(lv for _, lv, _, _, _ in h)
    numbered = [x for x in h if x[2] is not None]
    unnumbered = [x for x in h if x[2] is None]
    pseudos = [x for x in h if x[4]]

    # 编号序列检查
    seq_issues = []
    for idx in range(len(numbered) - 1):
        cur = numbered[idx][2]
        nxt = numbered[idx + 1][2]
        # 跳级检测
        if len(nxt) > len(cur) + 1:
            seq_issues.append((numbered[idx + 1][0],
                f"LEVEL SKIP: {cur} → {nxt} (jumped {len(nxt)-len(cur)} levels)",
                numbered[idx + 1][3]))
        # 同级父级一致性
        if len(nxt) == len(cur) and len(cur) > 1:
            if nxt[:-1] != cur[:-1]:
                seq_issues.append((numbered[idx + 1][0],
                    f"SIBLING MISMATCH: parent of {cur} vs {nxt}",
                    numbered[idx + 1][3]))
        # 深度变浅但新编号不是旧编号的前缀
        if len(nxt) < len(cur):
            if cur[:len(nxt)] != nxt:
                seq_issues.append((numbered[idx + 1][0],
                    f"PARENT SHIFT: {cur} → {nxt} (expected parent {nxt})",
                    numbered[idx + 1][3]))

    # 仅 H1 的扁平结构检测
    flat_h1 = [x for x in h if x[1] == 1]
    all_flat = len(flat_h1) > 5 and len(flat_h1) == len(h)

    # 无编号章节
    unnum_chapters = [(ln, t) for ln, lv, n, t, _ in h
                      if n is None and lv == 1 and t not in KNOWN_CHAPTERS]

    # 疑似伪标题
    pseudo_list = [(ln, lv, t) for ln, lv, n, t, ps in h if ps]

    # 生成 HTML
    _generate_html(output_html, md_path.name, h, level_counts,
                   seq_issues, all_flat, unnum_chapters, pseudo_list,
                   numbered, unnumbered)

    return {
        "total": len(h),
        "levels": dict(level_counts),
        "numbered": len(numbered),
        "unnumbered": len(unnumbered),
        "pseudos": len(pseudos),
        "seq_issues": len(seq_issues),
        "all_flat": all_flat,
        "output": str(output_html),
    }


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="UTF-8"><title>{title}</title>
<style>
:root {{ --c-bg:#faf9f6; --c-text:#1a1a1f; --c-accent:#8b5e3c; --c-card:#fff; --c-border:#e0ddd6; --c-muted:#6b6b76; }}
* {{ margin:0; padding:0; box-sizing:border-box; }}
body {{ font-family:'Segoe UI','Microsoft YaHei',sans-serif; background:var(--c-bg); color:var(--c-text); max-width:960px; margin:0 auto; padding:40px 24px 80px; }}
h1 {{ font-size:1.4rem; margin-bottom:4px; }}
h2 {{ font-size:1.1rem; margin:32px 0 12px; padding-bottom:4px; border-bottom:2px solid var(--c-accent); }}
.subtitle {{ color:var(--c-muted); font-size:.85rem; margin-bottom:28px; }}
table {{ width:100%; border-collapse:collapse; margin:12px 0; font-size:.88rem; }}
th {{ background:#f7f5f0; padding:8px 12px; text-align:left; font-weight:600; border-bottom:2px solid var(--c-accent); }}
td {{ padding:6px 12px; border-bottom:1px solid var(--c-border); }}
tr:nth-child(even) td {{ background:#faf8f4; }}
.warn {{ background:#fff3cd!important; border-left:3px solid #f59e0b; padding:2px 0 2px 8px; }}
.ok {{ color:#059669; }}
.bad {{ color:#dc2626; font-weight:600; }}
.tag {{ display:inline-block; padding:1px 8px; border-radius:10px; font-size:.72rem; margin-right:4px; }}
.tag.red {{ background:#fee2e2; color:#dc2626; }}
.tag.amber {{ background:#fef3c7; color:#d97706; }}
.tag.green {{ background:#d1fae5; color:#059669; }}
.code {{ font-family:Consolas,monospace; font-size:.82rem; background:#f0ede6; padding:1px 5px; border-radius:3px; }}
.tree {{ font-family:Consolas,monospace; font-size:.82rem; white-space:pre; line-height:1.6; color:#444; margin:8px 0; }}
</style></head>
<body>
<h1>{title}</h1>
<p class="subtitle">标题合理性检查报告 | 总标题: {total} | 编号: {n_numbered} | 无编号: {n_unnumbered}</p>

<h2>1. 统计概览</h2>
<table>
<tr><th>级别</th><th>数量</th></tr>
{level_rows}
</table>
<p>伪标题: <span class="tag amber">{n_pseudos}</span></p>
{flat_warning}

<h2>2. 编号序列问题 ({n_seq})</h2>
{seq_table}

<h2>3. 疑似伪标题</h2>
{pseudo_table}

<h2>4. 无编号章节标题</h2>
{unnum_table}

<h2>5. 完整标题树</h2>
<pre class="tree">{tree}</pre>
</body></html>"""


def _generate_html(output, fname, h, lc, seq, flat, unnum, pseudos,
                   numbered, unnumbered):
    # 统计行
    level_rows = "\n".join(
        f"<tr><td>H{k}</td><td>{v}</td></tr>"
        for k, v in sorted(lc.items()))

    flat_warning = ""
    if flat:
        flat_warning = f'<p class="warn"><span class="bad">⚠ 标题结构全部扁平 (所有标题均为 H1)</span> — 可能需用 fix_headings 修复</p>'

    # 序列问题
    if seq:
        seq_rows = []
        for ln, msg, txt in seq[:50]:
            seq_rows.append(f"<tr><td>L{ln}</td><td class='bad'>{msg}</td><td>{txt[:80]}</td></tr>")
        seq_table = "<table><tr><th>行</th><th>问题</th><th>标题</th></tr>" + "\n".join(seq_rows) + "</table>"
    else:
        seq_table = "<p class='ok'>✅ 无编号序列问题</p>"

    # 伪标题
    if pseudos:
        p_rows = [f"<tr><td>L{ln}</td><td>H{lv}</td><td>{t[:80]}</td></tr>" for ln, lv, t in pseudos[:30]]
        pseudo_table = "<table><tr><th>行</th><th>级别</th><th>文本</th></tr>" + "\n".join(p_rows) + "</table>"
    else:
        pseudo_table = "<p class='ok'>✅ 未检测到伪标题</p>"

    # 无编号章节
    if unnum:
        u_rows = [f"<tr><td>L{ln}</td><td>{t[:80]}</td></tr>" for ln, t in unnum[:20]]
        unnum_table = "<table><tr><th>行</th><th>标题</th></tr>" + "\n".join(u_rows) + "</table>"
    else:
        unnum_table = "<p class='ok'>✅ 所有 H1 均有编号</p>"

    # 完整树
    tree_lines = []
    for ln, lv, num, txt, ps in h:
        indent = "  " * (lv - 1)
        mark = " [PSEUDO]" if ps else ""
        num_str = f" [{'.'.join(str(x) for x in num)}]" if num else " [·]"
        tree_lines.append(f"L{ln:5d} {'#'*lv}{indent}{txt[:90]}{num_str}{mark}")

    html = HTML_TEMPLATE.format(
        title=f"标题检查 — {fname}",
        total=len(h), n_numbered=len(numbered), n_unnumbered=len(unnumbered),
        level_rows=level_rows, flat_warning=flat_warning,
        n_pseudos=len(pseudos), n_seq=len(seq),
        seq_table=seq_table, pseudo_table=pseudo_table, unnum_table=unnum_table,
        tree="\n".join(tree_lines),
    )
    output.write_text(html, encoding="utf-8")
    print(f"Report: {output}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python -m pdf2skills.verify_headings <file.md>")
        sys.exit(1)
    md = Path(sys.argv[1])
    if not md.exists():
        print(f"File not found: {md}")
        sys.exit(1)
    result = check_headings(md)
    print(f"Headings: {result['total']} | Levels: {result['levels']} | Issues: {result['seq_issues']} | All-flat: {result['all_flat']}")

"""修复扁平 Markdown 标题层级 (v2: numbered + unnumbered 分类)。

参考: fix_headings_v2.py 的编号驱动+无编号分类算法。
"""
import re, shutil, sys
from pathlib import Path

# ── 已知英语章节白名单 ──
H2_HEADINGS = {
    "Introduction", "Abstract", "Contents", "Change History",
    "References", "Acknowledgments", "Proprietary Information",
    "Product Registration", "List of figures", "List of tables",
    "Glossary", "Index", "Preface", "Postface", "Appendix",
    "Overview", "Summary", "Background", "Conclusion",
    "Related Documents", "Applicable Documents", "Terms and Abbreviations",
    "Safety", "Installation", "Setup", "Getting Started",
    "Theory of Operation", "Operational Use", "Functional Description",
}

# ── 伪标题模式 ──
PSEUDO_PATTERNS = [
    re.compile(r'^(Name|名称)$'),
    re.compile(r'^(Description|描述)$'),
    re.compile(r'^(Parameters|参数|Arguments)$'),
    re.compile(r'^(Details|详细|详细信息|详细说明)$'),
    re.compile(r'^(Input|Output|输入|输出)\s*(Data|Format|数据|格式)?$'),
    re.compile(r'^(User Parameters|User parameters|用户参数)$'),
    re.compile(r'^(Format|格式)$'),
    re.compile(r'^(Filename|文件名|File name|FileName)$'),
    re.compile(r'^(Configuration|配置)$'),
    re.compile(r'^(Where|其中)$'),
    re.compile(r'^(For example|Example|例如)：?$'),
    re.compile(r'^(File location|文件位置)$'),
    re.compile(r'^(Syntax|语法)$'),
    re.compile(r'^(Return\s+Value|返回值|Returns)$'),
    re.compile(r'^(Remarks|备注|Notes)$'),
    re.compile(r'^(See\s+Also|参见|Related)$'),
    re.compile(r'^[A-Za-z_]+\s*[:：].*$'),
    re.compile(r'^[A-Z][a-zA-Z0-9]+[A-Z][a-z]+$'),
    re.compile(r'^(Table|图|Figure)\s+\d+'),
    re.compile(r'^Note\s*:?\s*$'),
    re.compile(r'^WARNING\s*:?\s*$'),
    re.compile(r'^CAUTION\s*:?\s*$'),
]


def _extract_number(text: str):
    """提取编号: Arabic 1.2.3 或 Roman I. II. 或字母 A. B."""
    m = re.match(r'^(\d+(?:\.\d+)*)\.?\s*', text)
    if m:
        return tuple(int(x) for x in m.group(1).split('.'))
    m = re.match(r'^([IVX]+)\.\s+', text)
    if m:
        rm = {'I':1,'II':2,'III':3,'IV':4,'V':5,'VI':6,'VII':7,'VIII':8,'IX':9,'X':10,
              'XI':11,'XII':12,'XIII':13,'XIV':14,'XV':15}
        return (rm.get(m.group(1), 0),)
    return None


def _is_pseudo(text: str) -> bool:
    for pat in PSEUDO_PATTERNS:
        if pat.match(text.strip()):
            return True
    return False


def _classify_unnumbered(text: str) -> str:
    """分类无编号标题: title/h2/pseudo/context。"""
    t = text.strip()
    if t in H2_HEADINGS:
        return 'h2'
    if _is_pseudo(t):
        return 'pseudo'
    return 'context'


def fix_headings(md_path: Path, backup: bool = True) -> list:
    """修复扁平标题层级。返回修复后的行列表。"""
    lines = md_path.read_text(encoding="utf-8").splitlines(keepends=True)

    # 收集所有标题
    headings = []
    for i, line in enumerate(lines):
        m = re.match(r'^(#{1,6})\s+(.*)', line)
        if m:
            text = m.group(2).strip()
            num = _extract_number(text)
            headings.append((i, num, text))

    if not headings:
        print("No headings found.")
        return lines

    # 计算正确级别
    corrections = {}
    last_parent = 1

    for idx, (li, num, text) in enumerate(headings):
        if num is not None:
            new_lv = min(len(num) + 1, 6)
            corrections[li] = new_lv
            last_parent = new_lv
        else:
            if idx == 0:
                category = 'title'
            else:
                category = _classify_unnumbered(text)
            if category == 'title':
                new_lv = 1; last_parent = 1
            elif category == 'h2':
                new_lv = 2; last_parent = 2
            else:
                new_lv = min(last_parent + 1, 6)
            corrections[li] = new_lv

    # 应用编号修复
    fixed = []
    for i, line in enumerate(lines):
        m = re.match(r'^(#{1,6})\s+(.*)', line)
        if m and i in corrections:
            fixed.append('#' * corrections[i] + ' ' + m.group(2))
        else:
            fixed.append(line.rstrip('\n'))

    # 后处理: 提升已知顶级章节到 H2 (REFERENCES/Acknowledgments/Appendix...)
    TOP_LEVEL_UNNUMBERED = {
        "REFERENCES", "References", "ACKNOWLEDGMENTS", "Acknowledgments",
        "APPENDIX", "Appendix", "GLOSSARY", "Glossary", "INDEX", "Index",
    }
    for i in range(len(fixed)):
        m = re.match(r'^(#{3,6})\s+(.*)', fixed[i])
        if m:
            txt = m.group(2).strip()
            if txt in TOP_LEVEL_UNNUMBERED:
                fixed[i] = '## ' + txt

    return fixed


def fix_file(md_path: Path, dry_run: bool = False, backup: bool = True):
    """修复一个 Markdown 文件的标题层级。"""
    if dry_run:
        print(f"[DRY RUN] Would fix: {md_path}")
        headings = [(i, l.rstrip()) for i, l in enumerate(md_path.read_text(encoding="utf-8").splitlines())
                    if re.match(r'^#{1,6}\s', l)]
        print(f"  Headings: {len(headings)}")
        dist = {}
        for _, l in headings:
            lv = len(re.match(r'^(#+)', l).group(1))
            dist[lv] = dist.get(lv, 0) + 1
        print(f"  Current: {dict(sorted(dist.items()))}")
        # Preview what would change
        fixed = fix_headings(md_path, backup=False)
        dist2 = {}
        for l in fixed:
            m = re.match(r'^(#+)\s', l)
            if m:
                lv = len(m.group(1))
                dist2[lv] = dist2.get(lv, 0) + 1
        print(f"  After fix: {dict(sorted(dist2.items()))}")
        return

    if backup:
        bak_path = md_path.with_suffix(md_path.suffix + ".bak2")
        shutil.copy2(md_path, bak_path)
        print(f"Backup: {bak_path}")

    fixed = fix_headings(md_path)
    md_path.write_text('\n'.join(fixed), encoding="utf-8")

    dist = {}
    for l in fixed:
        m = re.match(r'^#+\s', l)
        if m:
            lv = l.count('#', 0, 6)
            dist[lv] = dist.get(lv, 0) + 1
    print(f"Fixed: {md_path.name} → {dict(sorted(dist.items()))}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python -m pdf2skills.fix_headings <file.md> [--dry-run] [--output out.md]")
        sys.exit(1)
    src = Path(sys.argv[1])
    dry = "--dry-run" in sys.argv
    out_arg = None
    for i, a in enumerate(sys.argv):
        if a == "--output" and i + 1 < len(sys.argv):
            out_arg = Path(sys.argv[i + 1])
            break
    if out_arg:
        fixed = fix_headings(src, backup=False)
        out_arg.write_text('\n'.join(fixed), encoding='utf-8')
        print(f"{src.name} → {out_arg.name}")
    else:
        fix_file(src, dry_run=dry)

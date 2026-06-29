"""Markdown → Word (.docx) 转换器。

Pandoc --reference-doc (公式 OMML + 样式) + customizations.xml 注入 (快捷键)。
预处理: HTML <table> → pipe table + \\tag{...} 公式编号转义。
"""
import io, os, re, subprocess, tempfile, zipfile
from pathlib import Path
from docx import Document
from docx.shared import Pt, RGBColor
from docx.oxml.ns import qn
from docx.oxml import OxmlElement


def _fix_equation_tags(md_text: str) -> str:
    """将 \\tag{...} 公式编号转为 Pandoc 兼容格式。
    $$...\\tag{1}$$ → $$...$$\n\n<div style="text-align:right">(1)</div>
    """
    TAG_MARKER = '\x01TAG\x01'  # 临时标记，避免反斜杠转义问题
    result = []
    i = 0
    while i < len(md_text):
        # 找 $$ 开始
        s = md_text.find('$$', i)
        if s == -1:
            result.append(md_text[i:])
            break
        # 找 $$ 结束
        e = md_text.find('$$', s + 2)
        if e == -1:
            result.append(md_text[i:])
            break
        body = md_text[s+2:e]
        # 检查是否有 \\tag{...}
        if '\\tag{' in body:
            # 提取 tag 编号
            tag_start = body.find('\\tag{') + 5
            tag_end = body.find('}', tag_start)
            if tag_end > tag_start:
                tag_num = body[tag_start:tag_end]
                # 去掉 \\tag{...} 部分
                clean = body[:body.find('\\tag{')].strip() + body[tag_end+1:].strip()
                result.append(md_text[i:s])
                result.append(f'$$\n{clean}\n$$\n\n<div style="text-align:right">({tag_num})</div>')
                i = e + 2
                continue
        result.append(md_text[i:e+2])
        i = e + 2
    return ''.join(result)


def _strip_duplicate_heading_numbers(md_text: str) -> str:
    """去除与自动编号重复的手动编号。
    H1-H5 样式有自动编号，若标题文本开头已含相同编号则删除。
    """
    ROMAN_MAP = {'I':1,'II':2,'III':3,'IV':4,'V':5,'VI':6,'VII':7,'VIII':8,'IX':9,'X':10,
                 'XI':11,'XII':12,'XIII':13,'XIV':14,'XV':15}
    LETTER_NUMS = {chr(ord('a')+i): i+1 for i in range(26)}

    def _extract_num(text: str):
        """提取手动编号: Arabic 1.2.3 或 Roman I. II. 或字母 a. b."""
        text = text.strip()
        m = re.match(r'^(\d+(?:\.\d+)*)\.?\s+', text)
        if m:
            return tuple(int(x) for x in m.group(1).split('.')), m.group(0)
        m = re.match(r'^([IVX]+)\.\s+', text)
        if m:
            rv = ROMAN_MAP.get(m.group(1))
            if rv is not None:
                return (rv,), m.group(0)
        m = re.match(r'^([a-zA-Z])[.)]\s+', text)
        if m:
            # 字母编号不删除（附录/特殊章节用，不重复于数字自动编号）
            return None, ''
        return None, ''

    # 收集所有标题及其层级
    headings = []
    for m in re.finditer(r'^(#{1,5})\s+(.+)', md_text, re.MULTILINE):
        lv = len(m.group(1))
        txt = m.group(2)
        num, prefix = _extract_num(txt)
        headings.append({'level': lv, 'text': txt, 'num': num, 'prefix': prefix,
                         'start': m.start(), 'end': m.end(), 'match_start': m.start(2)})

    if not headings:
        return md_text

    # 计算预期编号：跟踪每个层级的计数
    # ★ 无编号标题 (摘要/前言/目录等) 不参与计数 — 否则会偏移后续编号
    counters = [0, 0, 0, 0, 0]  # 索引 0=H1, 1=H2, ...
    for h in headings:
        lv = h['level']
        idx = lv - 1
        if h['num'] is not None:
            counters[idx] += 1
        # 有编号标题出现时重置更深层级计数 (无编号标题不会开始新的子序列)
        if h['num'] is not None:
            for i in range(idx + 1, 5):
                counters[i] = 0
        # 构建预期编号
        expected = tuple(c for c in counters[:idx+1] if c > 0)
        h['expected'] = expected
        # 判断匹配
        h['match'] = (h['num'] is not None and h['num'] == expected)

    # 从后往前替换（避免索引偏移）
    result = list(md_text)
    for h in reversed(headings):
        if not h['match']:
            if h['num'] is not None:
                # 有手动编号但不匹配 → 保留，不处理
                pass
            continue
        # 匹配 → 删除手动编号
        prefix = h['prefix']
        text_start = h['match_start']
        # 从标题文本中删除编号前缀
        new_text = h['text'][len(prefix):].strip()
        if new_text:
            result[text_start:h['end']] = new_text
        else:
            # 如果删除编号后为空，保留原标题
            pass

    return ''.join(result)


def _html_table_to_md(html: str) -> str:
    """将 HTML <table> 转为 Markdown pipe table (转义 | 防止破坏结构)。"""
    rows = re.findall(r'<tr>(.*?)</tr>', html, re.DOTALL)
    if not rows:
        return html
    md_rows = []
    for ri, row in enumerate(rows):
        cells = re.findall(r'<t[dh][^>]*>(.*?)</t[dh]>', row, re.DOTALL)
        # 转义 cell 中的 | 防止破坏 pipe table 结构
        escaped = [c.strip().replace('|', '\\|') for c in cells]
        md_rows.append('| ' + ' | '.join(escaped) + ' |')
        if ri == 0:
            md_rows.append('| ' + ' | '.join('---' for _ in cells) + ' |')
    return '\n'.join(md_rows)


def convert_md_to_docx(md_path: Path, docx_path: Path, images_dir: Path = None,
                       template_path: Path = None):
    """将 Markdown 转为 Word 文档。

    Pandoc --reference-doc 生成 DOCX (样式+公式+图片完整)。
    然后注入模板的 customizations.xml 来恢复快捷键。
    """
    os.makedirs(docx_path.parent, exist_ok=True)

    has_template = template_path and Path(template_path).exists()
    resource_dir = str(md_path.parent.resolve())

    # 读取 MD 并预处理
    md_text = md_path.read_text(encoding="utf-8")
    md_text = _fix_equation_tags(md_text)
    md_text = _strip_duplicate_heading_numbers(md_text)
    md_text = re.sub(r'<table>.*?</table>', lambda m: _html_table_to_md(m.group(0)), md_text, flags=re.DOTALL)

    # 写临时 MD 文件
    with tempfile.NamedTemporaryFile(suffix=".md", mode="w", encoding="utf-8", delete=False) as tf:
        tf.write(md_text)
        tmp_md = tf.name

    try:
        cmd = ["pandoc", tmp_md, "-o", str(docx_path),
               "--from", "markdown", "--to", "docx",
               f"--resource-path={resource_dir}"]
        if has_template:
            cmd.append(f"--reference-doc={template_path}")
        subprocess.run(cmd, capture_output=True, timeout=120)
    finally:
        os.unlink(tmp_md)

    if not docx_path.exists() or docx_path.stat().st_size == 0:
        raise RuntimeError("Pandoc conversion failed")

    # 后处理: 英文标题 → 中文标题居中加粗 → 标题间段落清除 → 摘要→H1 → 标题提升 → 结构 → 格式
    _insert_english_title(docx_path, md_path)
    _format_chinese_title(docx_path)
    _strip_heading_styles_between(docx_path)
    _promote_abstract_to_h1(docx_path)
    _promote_headings(docx_path)
    _add_spacing_before_headings(docx_path)
    _add_spacing_after_images(docx_path)
    _shrink_oversize_images(docx_path)
    _replace_soft_breaks(docx_path)
    _format_tables(docx_path)
    _apply_body_style(docx_path)

    # ★ python-docx save() 会丢弃 customizations.xml → 最后注入
    if has_template:
        _merge_customizations(docx_path, template_path)

    return docx_path.stat().st_size


def _replace_soft_breaks(docx_path: Path):
    """将软换行符 (^l, w:br) 替换为段落标记 (^p)。
    使用深拷贝方式保留段落属性。
    """
    from lxml import etree
    import io as _io, copy as _copy
    W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
    nsmap = {'w': W}
    buf = _io.BytesIO()
    with zipfile.ZipFile(docx_path, 'r') as src:
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as dst:
            for item in src.infolist():
                if item.filename == 'word/document.xml':
                    doc = etree.fromstring(src.read(item.filename))
                    modified = False
                    for br in doc.findall('.//w:br', nsmap):
                        parent = br.getparent()
                        if parent is None: continue
                        grandparent = parent.getparent()
                        if grandparent is None: continue
                        gp_parent = grandparent.getparent()
                        if gp_parent is None: continue
                        after_runs = []
                        found = False
                        for child in list(grandparent):
                            if child is parent: found = True; continue
                            if found: after_runs.append(child)
                        if after_runs:
                            # 深拷贝整个旧段落作为新段落
                            new_p = _copy.deepcopy(grandparent)
                            # 清空新段落, 只保留 pPr
                            for ch in list(new_p):
                                if ch.tag != f'{{{W}}}pPr':
                                    new_p.remove(ch)
                            for r in after_runs:
                                grandparent.remove(r)
                                new_p.append(r)
                            gp_parent.insert(list(gp_parent).index(grandparent) + 1, new_p)
                        grandparent.remove(parent)
                        modified = True
                    dst.writestr(item, etree.tostring(doc, encoding='unicode').encode('utf-8')
                                  if modified else src.read(item.filename))
                else:
                    dst.writestr(item, src.read(item.filename))
    with open(docx_path, 'wb') as f: f.write(buf.getvalue())
    buf.close()


def _insert_english_title(docx_path: Path, cn_md_path: Path):
    """从英文 full.md 提取标题，插入 DOCX 第一行。"""
    en_md = cn_md_path.parent / 'full.md'
    if not en_md.exists():
        return
    # 找第一个 # 标题
    title = None
    for line in en_md.read_text(encoding='utf-8').splitlines():
        m = re.match(r'^#\s+(.+)', line)
        if m:
            title = m.group(1).strip()
            break
    if not title:
        return
    from lxml import etree
    import io as _io
    W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
    nsmap = {'w': W}
    buf = _io.BytesIO()
    with zipfile.ZipFile(docx_path, 'r') as src:
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as dst:
            for item in src.infolist():
                if item.filename == 'word/document.xml':
                    doc = etree.fromstring(src.read(item.filename))
                    body = doc.find(f'{{{W}}}body')
                    if body is not None:
                        # 创建标题段落 (style 125, 居中, 加粗)
                        title_p = etree.Element(f'{{{W}}}p')
                        pPr = etree.SubElement(title_p, f'{{{W}}}pPr')
                        pStyle = etree.SubElement(pPr, f'{{{W}}}pStyle')
                        pStyle.set(f'{{{W}}}val', '125')
                        jc = etree.SubElement(pPr, f'{{{W}}}jc')
                        jc.set(f'{{{W}}}val', 'center')
                        r = etree.SubElement(title_p, f'{{{W}}}r')
                        rPr = etree.SubElement(r, f'{{{W}}}rPr')
                        b = etree.SubElement(rPr, f'{{{W}}}b')
                        sz = etree.SubElement(rPr, f'{{{W}}}sz')
                        sz.set(f'{{{W}}}val', '36')  # 18pt
                        t = etree.SubElement(r, f'{{{W}}}t')
                        t.text = title
                        t.set('{http://www.w3.org/XML/1998/namespace}space', 'preserve')
                        body.insert(0, title_p)
                    dst.writestr(item, etree.tostring(doc, encoding='unicode').encode('utf-8'))
                else:
                    dst.writestr(item, src.read(item.filename))
    with open(docx_path, 'wb') as f: f.write(buf.getvalue())
    buf.close()


def _make_empty_para(W):
    """创建带 style 125 的空段落。"""
    from lxml import etree
    p = etree.Element(f'{{{W}}}p')
    pPr = etree.SubElement(p, f'{{{W}}}pPr')
    pStyle = etree.SubElement(pPr, f'{{{W}}}pStyle')
    pStyle.set(f'{{{W}}}val', '125')
    return p


def _format_chinese_title(docx_path: Path):
    """第一个 H1 (中文标题) 改为 style 125 + 居中加粗 (同英文标题格式)。"""
    from lxml import etree; import io as _io
    W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'; nsmap = {'w': W}
    buf = _io.BytesIO()
    with zipfile.ZipFile(docx_path, 'r') as src:
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as dst:
            for item in src.infolist():
                if item.filename == 'word/document.xml':
                    doc = etree.fromstring(src.read(item.filename))
                    for p in doc.findall('.//w:p', nsmap):
                        pPr = p.find(f'{{{W}}}pPr')
                        if pPr is None: continue
                        pStyle = pPr.find(f'{{{W}}}pStyle')
                        if pStyle is None: continue
                        if pStyle.get(f'{{{W}}}val') != '1': continue
                        # 改为 style 125
                        pStyle.set(f'{{{W}}}val', '125')
                        # 居中
                        jc = pPr.find(f'{{{W}}}jc')
                        if jc is None:
                            jc = etree.SubElement(pPr, f'{{{W}}}jc')
                        jc.set(f'{{{W}}}val', 'center')
                        for r in p.findall(f'.//{{{W}}}r'):
                            rPr = r.find(f'{{{W}}}rPr')
                            if rPr is None:
                                rPr = etree.Element(f'{{{W}}}rPr'); r.insert(0, rPr)
                            if rPr.find(f'{{{W}}}b') is None:
                                etree.SubElement(rPr, f'{{{W}}}b')
                            sz = rPr.find(f'{{{W}}}sz')
                            if sz is None:
                                sz = etree.SubElement(rPr, f'{{{W}}}sz')
                            sz.set(f'{{{W}}}val', '36')  # 18pt = 小二
                        break
                    dst.writestr(item, etree.tostring(doc, encoding='unicode').encode('utf-8'))
                else:
                    dst.writestr(item, src.read(item.filename))
    with open(docx_path, 'wb') as f: f.write(buf.getvalue())
    buf.close()


def _strip_heading_styles_between(docx_path: Path):
    """英文标题后的第3段到摘要之间的段落清除 H1-H5 格式，改为 style 125。"""
    from lxml import etree; import io as _io
    W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'; nsmap = {'w': W}
    HEADING_IDS = {str(i) for i in range(1, 6)}
    buf = _io.BytesIO()
    with zipfile.ZipFile(docx_path, 'r') as src:
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as dst:
            for item in src.infolist():
                if item.filename == 'word/document.xml':
                    doc = etree.fromstring(src.read(item.filename))
                    all_ps = doc.findall('.//w:p', nsmap)
                    # 英文标题 = paragraph 0, 中文标题 = paragraph 1, 作者信息从 paragraph 2 开始
                    abstract_idx = -1
                    for i, p in enumerate(all_ps):
                        txt = ''.join(t.text or '' for t in p.findall('.//w:t', nsmap))
                        if '摘要' in txt or 'ABSTRACT' in txt.upper():
                            abstract_idx = i; break
                    start = 2  # 英文标题(0) + 中文标题(1)
                    if abstract_idx > start:
                        for i in range(start, abstract_idx):
                            p = all_ps[i]
                            pPr = p.find(f'{{{W}}}pPr')
                            if pPr is None: continue
                            pStyle = pPr.find(f'{{{W}}}pStyle')
                            if pStyle is None: continue
                            if pStyle.get(f'{{{W}}}val') in HEADING_IDS:
                                pStyle.set(f'{{{W}}}val', '125')
                    dst.writestr(item, etree.tostring(doc, encoding='unicode').encode('utf-8'))
                else:
                    dst.writestr(item, src.read(item.filename))
    with open(docx_path, 'wb') as f: f.write(buf.getvalue())
    buf.close()


def _promote_abstract_to_h1(docx_path: Path):
    """第一个含"摘要"的段落提升为 H1。"""
    from lxml import etree; import io as _io
    W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'; nsmap = {'w': W}
    buf = _io.BytesIO()
    with zipfile.ZipFile(docx_path, 'r') as src:
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as dst:
            for item in src.infolist():
                if item.filename == 'word/document.xml':
                    doc = etree.fromstring(src.read(item.filename))
                    for p in doc.findall('.//w:p', nsmap):
                        txt = ''.join(t.text or '' for t in p.findall('.//w:t', nsmap))
                        if '摘要' in txt or 'ABSTRACT' in txt.upper():
                            pPr = p.find(f'{{{W}}}pPr')
                            if pPr is None:
                                pPr = etree.SubElement(p, f'{{{W}}}pPr')
                            pStyle = pPr.find(f'{{{W}}}pStyle')
                            if pStyle is None:
                                pStyle = etree.SubElement(pPr, f'{{{W}}}pStyle')
                            pStyle.set(f'{{{W}}}val', '1')
                            break
                    dst.writestr(item, etree.tostring(doc, encoding='unicode').encode('utf-8'))
                else:
                    dst.writestr(item, src.read(item.filename))
    with open(docx_path, 'wb') as f: f.write(buf.getvalue())
    buf.close()


def _promote_headings(docx_path: Path):
    """标题提升1级: H2→H1, H3→H2, H4→H3, H5→H4, H1不变。"""
    from lxml import etree
    import io as _io
    W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
    nsmap = {'w': W}
    PROMOTE = {'2': '1', '3': '2', '4': '3', '5': '4'}
    buf = _io.BytesIO()
    with zipfile.ZipFile(docx_path, 'r') as src:
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as dst:
            for item in src.infolist():
                if item.filename == 'word/document.xml':
                    doc = etree.fromstring(src.read(item.filename))
                    for p in doc.findall('.//w:p', nsmap):
                        pPr = p.find(f'{{{W}}}pPr')
                        if pPr is None: continue
                        pStyle = pPr.find(f'{{{W}}}pStyle')
                        if pStyle is None: continue
                        style = pStyle.get(f'{{{W}}}val')
                        if style in PROMOTE:
                            pStyle.set(f'{{{W}}}val', PROMOTE[style])
                    dst.writestr(item, etree.tostring(doc, encoding='unicode').encode('utf-8'))
                else:
                    dst.writestr(item, src.read(item.filename))
    with open(docx_path, 'wb') as f: f.write(buf.getvalue())
    buf.close()


def _add_spacing_before_headings(docx_path: Path):
    """标题前插入空行: H1=3行, H2=2行, H3=1行。"""
    from lxml import etree
    import io as _io
    W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
    nsmap = {'w': W}
    HEADING_BLANKS = {'1': 2, '2': 1, '3': 1}
    buf = _io.BytesIO()
    with zipfile.ZipFile(docx_path, 'r') as src:
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as dst:
            for item in src.infolist():
                if item.filename == 'word/document.xml':
                    doc = etree.fromstring(src.read(item.filename))
                    for p in doc.findall('.//w:p', nsmap):
                        pPr = p.find(f'{{{W}}}pPr')
                        if pPr is None: continue
                        pStyle = pPr.find(f'{{{W}}}pStyle')
                        if pStyle is None: continue
                        style = pStyle.get(f'{{{W}}}val')
                        if style not in HEADING_BLANKS: continue
                        parent = p.getparent()
                        if parent is None: continue
                        idx = list(parent).index(p)
                        n = HEADING_BLANKS[style]
                        for _ in range(n):
                            parent.insert(idx, _make_empty_para(W))
                    dst.writestr(item, etree.tostring(doc, encoding='unicode').encode('utf-8'))
                else:
                    dst.writestr(item, src.read(item.filename))
    with open(docx_path, 'wb') as f: f.write(buf.getvalue())
    buf.close()


def _add_spacing_after_images(docx_path: Path):
    """每个图片段落下方插入两个空段落（含 style 125）。"""
    from lxml import etree
    import io as _io
    W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
    nsmap = {'w': W}
    buf = _io.BytesIO()
    with zipfile.ZipFile(docx_path, 'r') as src:
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as dst:
            for item in src.infolist():
                if item.filename == 'word/document.xml':
                    doc = etree.fromstring(src.read(item.filename))
                    for p in doc.findall('.//w:p', nsmap):
                        drawings = p.findall('.//w:drawing', nsmap)
                        pics = p.findall('.//w:pict', nsmap)
                        if not drawings and not pics:
                            continue
                        parent = p.getparent()
                        if parent is None: continue
                        idx = list(parent).index(p)
                        for _ in range(2):
                            empty_p = etree.Element(f'{{{W}}}p')
                            pPr = etree.SubElement(empty_p, f'{{{W}}}pPr')
                            pStyle = etree.SubElement(pPr, f'{{{W}}}pStyle')
                            pStyle.set(f'{{{W}}}val', '125')
                            parent.insert(idx + 1, empty_p)
                    dst.writestr(item, etree.tostring(doc, encoding='unicode').encode('utf-8'))
                else:
                    dst.writestr(item, src.read(item.filename))
    with open(docx_path, 'wb') as f: f.write(buf.getvalue())
    buf.close()


def _apply_body_style(docx_path: Path):
    """将正文段落应用 Ctrl+Alt+` 快捷键对应的样式 (模板样式 125)。
    等效: 选中全文 → Ctrl+Alt+` 的效果。跳过标题段落。
    """
    STYLE_BODY = '125'
    HEADING_IDS = {str(i) for i in range(1, 10)}  # '1'~'9' = Heading 1~9
    doc = Document(str(docx_path))
    for p in doc.paragraphs:
        pPr = p._element.find('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}pPr')
        if pPr is None:
            continue
        pStyle = pPr.find('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}pStyle')
        if pStyle is None:
            continue
        style = pStyle.get('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val')
        if style in HEADING_IDS:
            continue  # 跳过标题
        pStyle.set('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val', STYLE_BODY)
    doc.save(str(docx_path))


def _add_shading(paragraph, color="2563eb"):
    """给段落加背景色。"""
    pPr = paragraph._element.get_or_add_pPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear"); shd.set(qn("w:color"), "auto"); shd.set(qn("w:fill"), color)
    pPr.append(shd)


def _set_cell_borders(cell):
    """给单元格加边框。"""
    tc = cell._tc; tcPr = tc.get_or_add_tcPr()
    borders = OxmlElement("w:tcBorders")
    for edge in ("top", "left", "bottom", "right"):
        e = OxmlElement(f"w:{edge}")
        e.set(qn("w:val"), "single"); e.set(qn("w:sz"), "4"); e.set(qn("w:color"), "808080"); e.set(qn("w:space"), "0")
        borders.append(e)
    tcPr.append(borders)


def _shrink_oversize_images(docx_path: Path):
    """将超出右边距的图片自动缩小至可用宽度。
    读取 sectPr 获取页面宽度和页边距，计算可用宽度。
    对每个 wp:extent，若 cx 超出则等比缩放 cx 和 cy。
    """
    from lxml import etree
    import io as _io
    W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
    WP = 'http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing'
    A = 'http://schemas.openxmlformats.org/drawingml/2006/main'
    PIC = 'http://schemas.openxmlformats.org/drawingml/2006/picture'
    nsmap = {'w': W, 'wp': WP, 'a': A, 'pic': PIC}

    EMU_PER_TWIP = 635
    # 默认值 (A4, 1 inch margins)
    page_w_twips = 11907
    left_margin_twips = 1440
    right_margin_twips = 1440

    buf = _io.BytesIO()
    with zipfile.ZipFile(docx_path, 'r') as src:
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as dst:
            for item in src.infolist():
                if item.filename == 'word/document.xml':
                    doc_xml = etree.fromstring(src.read(item.filename))

                    # 读页面尺寸和边距
                    sectPr = doc_xml.find('.//w:sectPr', nsmap)
                    if sectPr is not None:
                        pgSz = sectPr.find('w:pgSz', nsmap)
                        if pgSz is not None:
                            pw = pgSz.get(f'{{{W}}}w')
                            if pw: page_w_twips = int(pw)
                        pgMar = sectPr.find('w:pgMar', nsmap)
                        if pgMar is not None:
                            lm = pgMar.get(f'{{{W}}}left')
                            if lm: left_margin_twips = int(lm)
                            rm = pgMar.get(f'{{{W}}}right')
                            if rm: right_margin_twips = int(rm)

                    available_emu = (page_w_twips - left_margin_twips - right_margin_twips) * EMU_PER_TWIP
                    # 图片宽度限制为可用宽度的 85%（即缩小 15%）
                    max_emu = int(available_emu * 0.85)
                    modified = False

                    # 处理所有图片 (wp:inline 和 wp:anchor)
                    for drawing in doc_xml.findall('.//w:drawing', nsmap):
                        extent = drawing.find('.//wp:extent', nsmap)
                        if extent is None:
                            continue
                        cx = int(extent.get('cx', '0'))
                        cy = int(extent.get('cy', '0'))
                        if cx <= max_emu:
                            continue
                        # 等比缩放
                        scale = max_emu / cx
                        new_cx = max_emu
                        new_cy = int(cy * scale)
                        extent.set('cx', str(new_cx))
                        extent.set('cy', str(new_cy))
                        # 同步更新 a:ext (在 pic:spPr/a:xfrm 中)
                        for a_ext in drawing.findall('.//a:ext', nsmap):
                            a_ext.set('cx', str(new_cx))
                            a_ext.set('cy', str(new_cy))
                        modified = True

                    dst.writestr(item, etree.tostring(doc_xml, encoding='unicode').encode('utf-8')
                                  if modified else src.read(item.filename))
                else:
                    dst.writestr(item, src.read(item.filename))
    with open(docx_path, 'wb') as f: f.write(buf.getvalue())
    buf.close()


def _format_tables(docx_path: Path):
    """后处理: 表格居中 + 表头加粗 + 边框 (无斑马纹)。"""
    from lxml import etree
    import io as _io
    W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
    nsmap = {'w': W}
    buf = _io.BytesIO()
    with zipfile.ZipFile(docx_path, 'r') as src:
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as dst:
            for item in src.infolist():
                if item.filename == 'word/document.xml':
                    doc_xml = etree.fromstring(src.read(item.filename))
                    for tbl in doc_xml.findall('.//w:tbl', nsmap):
                        # 表格居中
                        tblPr = tbl.find('w:tblPr', nsmap)
                        if tblPr is None:
                            tblPr = etree.Element(f'{{{W}}}tblPr')
                            tbl.insert(0, tblPr)
                        jc = tblPr.find('w:jc', nsmap)
                        if jc is None:
                            jc = etree.SubElement(tblPr, f'{{{W}}}jc')
                        jc.set(f'{{{W}}}val', 'center')
                        # 表头加粗 + 边框
                        for ri, row in enumerate(tbl.findall('w:tr', nsmap)):
                            for cell in row.findall('w:tc', nsmap):
                                # 边框
                                tcPr = cell.find('w:tcPr', nsmap)
                                if tcPr is None:
                                    tcPr = etree.Element(f'{{{W}}}tcPr')
                                    cell.insert(0, tcPr)
                                borders = tcPr.find('w:tcBorders', nsmap)
                                if borders is None:
                                    borders = etree.SubElement(tcPr, f'{{{W}}}tcBorders')
                                for edge in ('top', 'left', 'bottom', 'right'):
                                    e = borders.find(f'w:{edge}', nsmap)
                                    if e is None:
                                        e = etree.SubElement(borders, f'{{{W}}}{edge}')
                                    e.set(f'{{{W}}}val', 'single')
                                    e.set(f'{{{W}}}sz', '4')
                                    e.set(f'{{{W}}}color', '808080')
                                    e.set(f'{{{W}}}space', '0')
                                # 表头加粗
                                if ri == 0:
                                    for r in cell.findall('.//w:r', nsmap):
                                        rPr = r.find('w:rPr', nsmap)
                                        if rPr is None:
                                            rPr = etree.Element(f'{{{W}}}rPr')
                                            r.insert(0, rPr)
                                        b = rPr.find('w:b', nsmap)
                                        if b is None:
                                            etree.SubElement(rPr, f'{{{W}}}b')
                    dst.writestr(item, etree.tostring(doc_xml, encoding='unicode').encode('utf-8'))
                else:
                    dst.writestr(item, src.read(item.filename))
    with open(docx_path, 'wb') as f: f.write(buf.getvalue())
    buf.close()


def _merge_customizations(docx_path: Path, template_path: Path):
    """将模板 customizations.xml 合并到 DOCX: 更新 [Content_Types] + word/_rels/document.xml.rels 引用。"""
    with zipfile.ZipFile(template_path, 'r') as tz:
        try:
            cust_data = tz.read('word/customizations.xml')
        except KeyError:
            return

    CUST_TYPE = 'application/vnd.ms-word.keyMapCustomizations+xml'

    buf = io.BytesIO()
    with zipfile.ZipFile(docx_path, 'r') as src:
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as dst:
            for item in src.infolist():
                data = src.read(item.filename)
                if item.filename == 'word/customizations.xml':
                    continue
                # [Content_Types].xml: 注册 customizations
                if item.filename == '[Content_Types].xml':
                    ct = data.decode('utf-8')
                    if CUST_TYPE not in ct:
                        ct = ct.replace('</Types>',
                            f'  <Override PartName="/word/customizations.xml" ContentType="{CUST_TYPE}"/>\n</Types>')
                    dst.writestr(zipfile.ZipInfo('[Content_Types].xml'), ct.encode('utf-8'))
                # document.xml.rels: 添加 customizations 引用
                elif item.filename == 'word/_rels/document.xml.rels':
                    rels = data.decode('utf-8')
                    if 'customizations.xml' not in rels:
                        # 找到最大 rId
                        import re
                        ids = [int(m.group(1)) for m in re.finditer(r'Id="rId(\d+)"', rels)]
                        next_id = max(ids) + 1 if ids else 100
                        rels = rels.replace('</Relationships>',
                            f'  <Relationship Id="rId{next_id}" Type="http://schemas.microsoft.com/office/2006/relationships/keyMapCustomizations" Target="customizations.xml"/>\n</Relationships>')
                    dst.writestr(zipfile.ZipInfo('word/_rels/document.xml.rels'), rels.encode('utf-8'))
                else:
                    dst.writestr(item, data)
            # 写入 customizations.xml
            dst.writestr(zipfile.ZipInfo('word/customizations.xml'), cust_data)
    with open(docx_path, 'wb') as f:
        f.write(buf.getvalue())
    buf.close()


def organize_translated_docx(output_dir: Path, pdf_path: Path):
    """将翻译后的 DOCX 整理到"翻译"子文件夹。

    1. 创建  翻译/  子文件夹
    2. 移动 full_cn.docx → 翻译/<PDF文件名>（中文版）.docx
    3. 复制原始 PDF → 翻译/<PDF文件名>.pdf (不删除原始)
    """
    import shutil

    def _xp(p: Path) -> str:
        """Windows extended-length path (突破 260 字符限制)."""
        s = str(p.resolve() if not p.is_absolute() else p)
        if s.startswith('\\\\'):  # UNC
            return s
        return '\\\\?\\' + s

    docx = output_dir / "full_cn.docx"
    if not docx.exists():
        return

    trans_dir = output_dir / "翻译"
    trans_dir.mkdir(exist_ok=True)

    pdf_stem = pdf_path.stem
    new_docx = trans_dir / f"{pdf_stem}（中文版）.docx"
    pdf_copy = trans_dir / f"{pdf_stem}.pdf"

    shutil.move(_xp(docx), _xp(new_docx))
    # shutil.copy2 的 Windows CopyFile2 不完全兼容 \\?\ 长路径 → 手动复制
    with open(_xp(pdf_path), 'rb') as fsrc:
        with open(_xp(pdf_copy), 'wb') as fdst:
            while chunk := fsrc.read(1 << 20):
                fdst.write(chunk)

"""将 summary.md 转换为带侧边栏 TOC + KaTeX 公式渲染的单文件 HTML。

方案 B: 纯 Python + 内嵌模板。采用优雅的论文风格排版。
"""
import re
from pathlib import Path
from markdown_it import MarkdownIt

_md = MarkdownIt("commonmark", {"typographer": True, "html": True})
_md.enable(["table", "strikethrough", "linkify"])


def _md_to_html_body(md_text: str) -> str:
    return _md.render(md_text)


def _add_ids_to_headings(html_body: str) -> str:
    counter = [0]
    def replacer(m):
        counter[0] += 1
        level, text = m.group(1), m.group(2)
        slug = re.sub(r'<[^>]+>', '', text).strip()
        slug = re.sub(r'[^\w一-鿿]+', '-', slug).strip('-')
        if not slug: slug = f"section-{counter[0]}"
        return f'<h{level} id="{slug}">{text}</h{level}>'
    return re.sub(r'<h([23])>(.+?)</h[23]>', replacer, html_body, flags=re.DOTALL)


def _extract_toc(html_body: str) -> str:
    headings = re.findall(
        r'<h([23])(?:\s+id="([^"]*)")?\s*>(.+?)</h[23]>', html_body, re.DOTALL)
    if not headings: return ""
    items = []
    for level, hid, text in headings:
        clean = re.sub(r'<[^>]+>', '', text).strip()
        cls = ' class="l2"' if level == "3" else ""
        if hid:
            items.append(f'<a href="#{hid}"{cls}>{clean}</a>')
        else:
            items.append(f'<span{cls}>{clean}</span>')
    return "\n".join(items)


def _extract_metadata(md_text: str) -> dict:
    """从 summary.md 提取元数据行 (blockquote: 生成时间 | 技能数 | SKU数 | 评分)。"""
    m = re.search(r'>\s*生成时间:\s*([^|]+)\s*\|\s*总技能:\s*(\d+)\s*\|\s*总知识单元:\s*(\d+)\s*\|\s*审查评分:\s*([\d.]+)', md_text)
    if m:
        return {"date": m.group(1).strip(), "skills": m.group(2), "skus": m.group(3), "score": m.group(4)}
    return {}


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{title}</title>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.css" onerror="this.onerror=null;this.href='';document.documentElement.classList.add('no-katex')">
<style>
/* ====== Fonts (system serif stack, no CDN) ====== */
@font-face {{
  font-family: 'Body Serif';
  src: local('Crimson Pro'), local('CrimsonPro-Regular'),
       local('Source Serif 4'), local('SourceSerif4-Regular'),
       local('Noto Serif'), local('NotoSerif-Regular'),
       local('Georgia'), local('Times New Roman');
}}
@font-face {{
  font-family: 'Display Serif';
  src: local('Crimson Pro'), local('CrimsonPro-SemiBold'),
       local('Source Serif 4'), local('SourceSerif4-SemiBold'),
       local('Noto Serif'), local('NotoSerif-SemiBold'),
       local('Georgia'), local('Times New Roman');
}}
@font-face {{
  font-family: 'UI Sans';
  src: local('Inter'), local('Inter-Regular'),
       local('SF Pro Display'), local('SFProDisplay-Regular'),
       local('Segoe UI'), local('Helvetica Neue'), local('Arial');
}}

*, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}

:root {{
  --sidebar-w: 260px;
  --c-bg:      #faf9f6;
  --c-sidebar: #1e1e24;
  --c-sidebar-hover: #2c2c36;
  --c-card:    #ffffff;
  --c-text:    #1a1a1f;
  --c-muted:   #6b6b76;
  --c-accent:  #8b5e3c;
  --c-accent-light: #f5ede3;
  --c-border:  #e0ddd6;
  --c-table-head: #f7f5f0;
  --c-table-stripe: #faf8f4;
  --reading-w: 720px;
}}

html {{ scroll-behavior: smooth; font-size: 17px; }}

body {{
  font-family: 'Body Serif', 'Crimson Pro', 'Source Serif 4', 'Noto Serif', Georgia, 'Times New Roman', serif;
  background: var(--c-bg); color: var(--c-text);
  display: flex; font-weight: 400;
  -webkit-font-smoothing: antialiased;
}}

/* ====== Sidebar ====== */
.sidebar {{
  width: var(--sidebar-w); height: 100vh; position: fixed; top: 0; left: 0;
  background: var(--c-sidebar); color: #bcbcc6; overflow-y: auto; z-index: 100;
  font-family: 'UI Sans', 'Inter', -apple-system, 'Segoe UI', sans-serif; font-size: .82rem;
}}
.sidebar::-webkit-scrollbar {{ width: 4px; }}
.sidebar::-webkit-scrollbar-thumb {{ background: #4a4a56; border-radius: 4px; }}

.sidebar-header {{
  padding: 20px 18px 14px; border-bottom: 1px solid rgba(255,255,255,.06);
}}
.sidebar-header .title {{
  font-size: .88rem; font-weight: 700; color: #ffffff; line-height: 1.35; letter-spacing: .01em;
}}
.sidebar-header .subtitle {{
  font-size: .70rem; color: #8e8e9a; margin-top: 4px;
}}

.sidebar-nav {{ padding: 8px 0; }}
.sidebar-nav a {{
  display: block; padding: 5px 18px; color: #a8a8b4; text-decoration: none;
  border-left: 2px solid transparent; font-size: .78rem; transition: all .15s;
}}
.sidebar-nav a:hover, .sidebar-nav a.active {{
  color: #ffffff; background: var(--c-sidebar-hover); border-left-color: var(--c-accent);
}}
.sidebar-nav a.l2 {{ padding-left: 32px; font-size: .74rem; }}
.sidebar-nav .section-label {{
  padding: 12px 18px 3px; font-size: .62rem; font-weight: 700;
  text-transform: uppercase; letter-spacing: .10em; color: #6b6b78;
}}

/* ====== Main Content ====== */
.main {{
  margin-left: var(--sidebar-w); padding: 48px 56px 80px;
  max-width: calc(var(--sidebar-w) + var(--reading-w) + 100px); width: 100%;
}}

/* ====== Report Header ====== */
.report-header {{
  text-align: center; margin-bottom: 36px; padding-bottom: 28px;
  border-bottom: 1px solid var(--c-border);
}}
.report-title {{
  font-family: 'Display Serif', 'Crimson Pro', 'Source Serif 4', 'Noto Serif', Georgia, serif;
  font-size: 1.65rem; font-weight: 700; line-height: 1.3; letter-spacing: .01em;
  color: #111; margin-bottom: 14px;
}}
.report-meta {{
  font-size: .85rem; color: var(--c-muted); line-height: 1.6;
}}
.report-meta span {{ margin: 0 8px; }}
.report-meta .score {{
  display: inline-block; background: var(--c-accent); color: #fff;
  padding: 2px 10px; border-radius: 10px; font-size: .80rem; font-weight: 600;
}}

/* ====== Reading Content ====== */
.reading-content {{
  max-width: var(--reading-w); margin: 0 auto;
}}
.reading-content p {{
  margin-bottom: 14px; line-height: 1.75; text-align: justify; hyphens: auto; word-spacing: .01em;
}}
.reading-content h1 {{
  font-family: 'Display Serif', 'Crimson Pro', 'Source Serif 4', 'Noto Serif', Georgia, serif;
  font-size: 1.3rem; font-weight: 700; margin: 36px 0 14px; color: #111; letter-spacing: .02em;
}}
.reading-content h1:first-child {{ margin-top: 0; }}
.reading-content h2 {{
  font-family: 'Display Serif', 'Crimson Pro', 'Source Serif 4', 'Noto Serif', Georgia, serif;
  font-size: 1.08rem; font-weight: 600; font-style: italic; margin: 24px 0 10px; color: #222;
}}
.reading-content h3 {{
  font-family: 'Body Serif', Georgia, serif; font-size: .95rem; font-weight: 600;
  margin: 20px 0 8px; color: #333;
}}
.reading-content blockquote {{
  margin: 18px 0; padding: 14px 20px;
  background: var(--c-accent-light); border-left: 3px solid var(--c-accent);
  font-style: italic; color: #5a4a3a; font-size: .92rem;
}}
.reading-content blockquote p {{ margin-bottom: 0; }}

/* ====== Tables ====== */
.reading-content table {{
  width: 100%; border-collapse: collapse; margin: 18px 0; font-size: .85rem;
  font-family: 'UI Sans', 'Inter', 'Segoe UI', sans-serif;
}}
.reading-content thead {{ border-bottom: 2px solid var(--c-accent); }}
.reading-content th {{
  padding: 10px 12px; text-align: left; font-weight: 600; color: #444;
  background: var(--c-table-head); font-size: .78rem; letter-spacing: .03em;
}}
.reading-content td {{ padding: 8px 12px; border-bottom: 1px solid var(--c-border); }}
.reading-content tr:nth-child(even) td {{ background: var(--c-table-stripe); }}

/* ====== Code ====== */
.reading-content code {{
  background: #f0ede6; padding: 2px 6px; border-radius: 3px;
  font-size: .85rem; font-family: 'JetBrains Mono', 'Fira Code', 'Consolas', monospace;
}}
.reading-content pre {{
  background: #1e1e24; color: #d4d4d8; padding: 16px 20px; border-radius: 6px;
  overflow-x: auto; font-size: .78rem; line-height: 1.6; margin: 16px 0;
}}
.reading-content pre code {{ background: transparent; padding: 0; color: inherit; font-size: inherit; }}

.reading-content ul, .reading-content ol {{ padding-left: 28px; margin: 10px 0; }}
.reading-content li {{ margin: 5px 0; line-height: 1.65; }}
.reading-content strong {{ color: #1a1a1f; }}
.reading-content hr {{ border: none; border-top: 1px solid var(--c-border); margin: 32px 0; }}

/* ====== Images ====== */
.reading-content img {{ max-width: 100%; height: auto; border-radius: 4px; margin: 12px 0; }}

/* ====== No-KaTeX fallback ====== */
.no-katex .katex {{
  display: inline; font-family: "Latin Modern Math", "Cambria Math", serif;
  font-style: italic; background: #f0ede6; padding: 1px 5px; border-radius: 3px;
}}
.no-katex .katex-display {{
  display: block; text-align: center; margin: 14px 0;
  background: var(--c-accent-light); padding: 10px; border-radius: 6px;
}}

/* ====== Print ====== */
@media print {{
  .sidebar {{ display: none; }}
  .main {{ margin-left: 0; padding: 20px 30px; max-width: 100%; }}
  .reading-content {{ max-width: 100%; }}
  body {{ font-size: 12px; }}
}}

/* ====== Mobile ====== */
@media (max-width: 768px) {{
  .sidebar {{ width: 100%; height: auto; position: relative; }}
  .main {{ margin-left: 0; padding: 24px 18px; }}
  .report-title {{ font-size: 1.2rem; }}
}}
</style>
</head>
<body>
<aside class="sidebar">
  <div class="sidebar-header">
    <div class="title">{title_short}</div>
    <div class="subtitle">{subtitle}</div>
  </div>
  <div class="sidebar-nav">
{toc}
  </div>
</aside>
<main class="main">
  <div class="report-header">
    <h1 class="report-title">{title}</h1>
    <div class="report-meta">
      <span>🕐 {date}</span><span>📚 {skills} 技能</span><span>📝 {skus} 知识单元</span><span class="score">★ {score}/10</span>
    </div>
  </div>
  <div class="reading-content">
{body}
  </div>
</main>
<script>
(function() {{
  var katexLoaded = false;
  var timeout = setTimeout(function() {{
    if (!katexLoaded) document.documentElement.classList.add('no-katex');
  }}, 3000);
  function loadScript(src, cb) {{
    var s = document.createElement('script'); s.src = src;
    s.onload = cb; s.onerror = function() {{ clearTimeout(timeout); document.documentElement.classList.add('no-katex'); }};
    document.head.appendChild(s);
  }}
  loadScript('https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.js', function() {{
    loadScript('https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/contrib/auto-render.min.js', function() {{
      clearTimeout(timeout); katexLoaded = true;
      try {{
        renderMathInElement(document.body, {{
          delimiters: [{{left:"$$",right:"$$",display:true}},{{left:"$",right:"$",display:false}}],
          throwOnError: false, strict: false, trust: true
        }});
      }} catch(e) {{ document.documentElement.classList.add('no-katex'); }}
    }});
  }});
}})();
// Scroll-spy
(function() {{
  const links = document.querySelectorAll('.sidebar-nav a[href]');
  const observer = new IntersectionObserver(function(entries) {{
    entries.forEach(function(e) {{
      if (e.isIntersecting) {{
        links.forEach(function(l) {{ l.classList.remove('active'); }});
        const match = document.querySelector('.sidebar-nav a[href="#' + e.target.id + '"]');
        if (match) match.classList.add('active');
      }}
    }});
  }}, {{ rootMargin: '-10% 0px -80% 0px' }});
  links.forEach(function(a) {{
    const el = document.getElementById(a.getAttribute('href').slice(1));
    if (el) observer.observe(el);
  }});
}})();
</script>
</body>
</html>"""


def convert_summary_to_html(md_path: Path) -> Path:
    """将 summary.md 转换为带侧边栏 TOC 的 HTML 文件。"""
    md_text = md_path.read_text(encoding="utf-8")

    # 提取元数据
    meta = _extract_metadata(md_text)

    # 标题
    title_match = re.search(r'^#\s+(.+)$', md_text, re.MULTILINE)
    full_title = title_match.group(1).strip() if title_match else md_path.stem
    # 短标题 (用于侧边栏)
    short_title = re.sub(r'[—–-].*$', '', full_title).strip()[:50]

    # MD → HTML
    body = _md_to_html_body(md_text)
    body = _add_ids_to_headings(body)
    toc = _extract_toc(body)

    html_path = md_path.with_suffix(".html")
    html = HTML_TEMPLATE.format(
        title=full_title,
        title_short=short_title,
        subtitle="技能提取小结报告",
        date=meta.get("date", ""),
        skills=meta.get("skills", "?"),
        skus=meta.get("skus", "?"),
        score=meta.get("score", "?"),
        toc=toc,
        body=body,
    )
    html_path.write_text(html, encoding="utf-8")
    return html_path

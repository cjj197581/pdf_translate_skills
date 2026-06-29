"""PDF→MD conversion + chunking."""
import json, logging, os, re, shutil
from pathlib import Path
from .client import BATCH_PAGES, TMP_DIR, MAX_CHUNK_CHARS
from .config import (
    load_config, MIN_HEADING_LENGTH, PARA_MIN_CHARS, LV2_SPLIT_THRESHOLD,
    HEADING_CHUNK_MIN_CHARS, SPLIT_SEARCH_RANGE, SUB_CHUNK_MIN_CHARS,
    TOKEN_ESTIMATION_FACTOR, HEADING_THRESHOLD,
)

_logger = logging.getLogger(__name__)


def _get_mineru_token() -> str:
    """获取 MinerU token: 环境变量 > config.json > 本地 .env > 报错。"""
    # 1. 环境变量
    token = os.getenv("MINERU_TOKEN") or os.getenv("MINERU_API_KEY")
    if token:
        return token

    # 2. config.json
    from dotenv import load_dotenv
    load_dotenv()
    cfg = load_config()
    token = cfg.get("api", {}).get("mineru", {}).get("token", "")
    if token:
        return token

    # 3. config.json 中配置的外部 .env 路径
    override_path = cfg.get("paths", {}).get("mineru_env_override", "")
    if override_path:
        from dotenv import dotenv_values
        env_f = Path(override_path)
        if env_f.exists():
            token = dotenv_values(env_f).get("MINERU_TOKEN") or dotenv_values(env_f).get("MINERU_API_KEY") or ""
            if token:
                return token

    # 4. 项目本地 .env
    env_f = Path(__file__).parent.parent / ".pdf2skills" / ".env"
    if env_f.exists():
        from dotenv import dotenv_values
        token = dotenv_values(env_f).get("MINERU_API_KEY") or dotenv_values(env_f).get("MINERU_TOKEN") or ""
        if token:
            return token

    raise RuntimeError("MINERU_TOKEN missing — set in config.json, environment, or .pdf2skills/.env")


def pdf_to_markdown(pdf_path: Path, output_dir: Path, lang: str = "en") -> int:
    """MinerU API 转换 PDF→Markdown。"""
    try:
        from PyPDF2 import PdfReader
        total_pages = len(PdfReader(str(pdf_path)).pages)
    except Exception:
        total_pages = 100
    _logger.info(f"  [{total_pages} pages]")

    token = _get_mineru_token()

    from mineru import MinerU
    client = MinerU(token)
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "images").mkdir(parents=True, exist_ok=True)

    batches = [(s, min(s + BATCH_PAGES - 1, total_pages))
               for s in range(1, total_pages + 1, BATCH_PAGES)]
    _logger.info(f"  {len(batches)} batch(es)...")

    full_md = output_dir / "full.md"
    state_file = output_dir / ".mineru_state.json"

    # B2: 断点续传 — 检查已完成的批次
    completed = set()
    if state_file.exists():
        completed = set(json.loads(state_file.read_text(encoding="utf-8")).get("done", []))
        _logger.info(f"  Resuming: {len(completed)} batch(es) already done")

    all_parts = []
    if full_md.exists() and completed:
        all_parts = [full_md.read_text(encoding="utf-8")]

    for bi, (start, end) in enumerate(batches):
        batch_id = f"{start}-{end}"
        if batch_id in completed:
            _logger.info(f"    batch {bi+1}/{len(batches)}: SKIPPED (already done)")
            continue

        batch_out = TMP_DIR / f"b_{start}_{end}"
        try:
            result = client.extract(str(pdf_path), model="pipeline", ocr=False,
                                    language=lang, pages=batch_id,
                                    formula=True, table=True)
            stem = pdf_path.stem; fd = batch_out / stem
            fd.mkdir(parents=True, exist_ok=True)
            result.save_all(str(fd))
            si = fd / "images"
            if si.exists():
                for img in si.iterdir():
                    shutil.copy2(img, output_dir / "images" / img.name)
            mf = fd / f"{stem}.md"
            if not mf.exists(): mf = fd / "full.md"
            if mf.exists(): all_parts.append(mf.read_text(encoding="utf-8"))
            shutil.rmtree(batch_out, ignore_errors=True)

            # 立即写入 full.md (追加模式)
            full_md.write_text("\n\n".join(all_parts), encoding="utf-8")
            completed.add(batch_id)
            state_file.write_text(json.dumps({"done": list(completed)}, ensure_ascii=False), encoding="utf-8")
            _logger.info(f"    batch {bi+1}/{len(batches)}: OK")
        except Exception as e:
            _logger.warning(f"    batch {bi+1}/{len(batches)}: FAILED ({e})")

    if not all_parts: raise RuntimeError("All MinerU batches failed")
    state_file.unlink(missing_ok=True)
    # #15: 清理 MinerU 临时目录
    if TMP_DIR.exists():
        shutil.rmtree(TMP_DIR, ignore_errors=True)
    return total_pages


def chunk_document(output_dir: Path) -> tuple:
    """分块，返回 (chunks_list, chunks_index)。"""
    full_md = output_dir / "full.md"
    if not full_md.exists(): raise FileNotFoundError(str(full_md))
    lines = full_md.read_text(encoding="utf-8").split("\n")
    cd = output_dir / "chunks"
    if cd.exists(): shutil.rmtree(cd)
    cd.mkdir(parents=True, exist_ok=True)

    headings = [
        (i, len(m.group(1)), m.group(2).strip())
        for i, line in enumerate(lines)
        if (m := re.match(r'^(#{1,3})\s+(.+?)$', line.strip()))
        and len(m.group(2).strip()) > 3
        and not re.match(r'^\d+$', m.group(2).strip())
    ]

    if len(headings) < HEADING_THRESHOLD:
        # C1: 无标题时在段落边界 (空行) 处切分, 而非定长
        paragraph_starts = [0]
        for i in range(1, len(lines)):
            if lines[i].strip() == "" and lines[i-1].strip() != "":
                paragraph_starts.append(i)
        paragraph_starts.append(len(lines))

        chunks = []; chunk_id = 0
        for pi in range(len(paragraph_starts) - 1):
            s, e = paragraph_starts[pi], paragraph_starts[pi+1]
            content = "\n".join(lines[s:e]).strip()
            if len(content) > PARA_MIN_CHARS:
                chunk_id += 1
                chunks.append({"id": f"chunk_{chunk_id:03d}",
                               "title": f"Section {chunk_id}",
                               "parent_path": [], "content": content,
                               "start_line": s+1, "end_line": e})
    else:
        ps = [headings[0][2]]; chunks = []; cid = 0; cs = headings[0][0]
        for hi in range(1, len(headings)):
            hl, lv, ht = headings[hi]
            seg_len = sum(len(lines[j]) for j in range(cs, hl))
            if (lv == 1 or (lv <= 3 and seg_len > LV2_SPLIT_THRESHOLD)) and seg_len > HEADING_CHUNK_MIN_CHARS:
                content = "\n".join(lines[cs:hl]).strip()
                if len(content) > 100:
                    cid += 1; cid_s = f"chunk_{cid:03d}"
                    if len(content) > MAX_CHUNK_CHARS:
                        # C2: 保护公式边界
                        sub = content.split("\n")
                        # 找公式块
                        formula_regions = []
                        in_formula = False; f_start = 0
                        for j, sl in enumerate(sub):
                            if sl.strip().startswith("$$") and not in_formula:
                                in_formula = True; f_start = j
                            elif sl.strip().endswith("$$") and in_formula:
                                in_formula = False
                                formula_regions.append((f_start, j))
                        mid = len(sub)//2
                        # 避免在公式中间切断
                        best = mid
                        for o in range(SPLIT_SEARCH_RANGE):
                            test = mid + o
                            if test < len(sub) and not sub[test].strip():
                                in_f = any(fs <= test <= fe for fs, fe in formula_regions)
                                if not in_f: best = test; break
                            test = mid - o
                            if test >= 0 and not sub[test].strip():
                                in_f = any(fs <= test <= fe for fs, fe in formula_regions)
                                if not in_f: best = test; break
                        for pi, p in enumerate(["\n".join(sub[:best]), "\n".join(sub[best:])]):
                            if len(p) > SUB_CHUNK_MIN_CHARS:
                                chunks.append({"id": f"chunk_{cid+pi:03d}",
                                               "title": ps[-1][:80], "parent_path": ps.copy(),
                                               "content": p.strip(),
                                               "start_line": cs+1, "end_line": hl})
                        cid += 1
                    else:
                        chunks.append({"id": cid_s, "title": ps[-1][:80],
                                       "parent_path": ps.copy(), "content": content,
                                       "start_line": cs+1, "end_line": hl})
                cs = hl
                if lv == 1: ps = [ht]
                elif lv == 2: ps = ps[:1]+[ht] if ps else [ht]
                elif lv == 3: ps = ps[:2]+[ht] if len(ps)>=2 else ps+[ht]
        last = "\n".join(lines[cs:]).strip()
        if len(last) > 80:
            cid += 1
            chunks.append({"id": f"chunk_{cid:03d}", "title": ps[-1][:80],
                           "parent_path": ps.copy(), "content": last,
                           "start_line": cs+1, "end_line": len(lines)})

    idx = []
    for c in chunks:
        # #17: 检测图片引用
        image_refs = re.findall(r'!\[.*?\]\((images/[^)]+)\)', c['content'])
        c['image_refs'] = image_refs

        frontmatter_lines = [
            f"---",
            f"id: {c['id']}",
            f"title: \"{c['title']}\"",
            f"parent_path: {json.dumps(c['parent_path'])}",
            f"start_line: {c['start_line']}",
            f"end_line: {c['end_line']}",
        ]
        if image_refs:
            frontmatter_lines.append(f"images: {json.dumps(image_refs)}")
        frontmatter_lines.append(f"---")
        frontmatter_lines.append("")
        frontmatter_lines.append(c['content'])

        (cd / f"{c['id']}.md").write_text("\n".join(frontmatter_lines), encoding="utf-8")
        idx.append({"id": c['id'], "title": c['title'],
                    "parent_path": c['parent_path'], "file": f"{c['id']}.md",
                    "start_line": c['start_line'], "end_line": c['end_line'],
                    "tokens": len(c['content']) // TOKEN_ESTIMATION_FACTOR,
                    "image_refs": image_refs})
    (cd / "chunks_index.json").write_text(json.dumps(idx, ensure_ascii=False, indent=2), encoding="utf-8")
    return chunks, idx

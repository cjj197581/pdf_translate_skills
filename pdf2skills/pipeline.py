"""Main pipeline v7 — 8-stage with density, fusion, parallel, persistence."""
import argparse, json, logging, re, shutil, sys, time
from datetime import datetime
from pathlib import Path

from .client import get_llm_client, get_llm_client_for, sku_target
from .config import AUTO_FIX_THRESHOLD, DENSITY_SKIP_BELOW
from .mineru import pdf_to_markdown, chunk_document
from .density import run_density_analysis
from .llm_extract import extract_skus_llm
from .fusion import run_knowledge_fusion
from .skill_gen import llm_group_skills, write_skills
from .review import run_review, generate_report, apply_review_fixes


def _load_state(output_dir: Path) -> dict:
    sf = output_dir / ".pipeline_state.json"
    return json.loads(sf.read_text(encoding="utf-8")) if sf.exists() else {}

def _save_state(output_dir: Path, **kwargs):
    state = _load_state(output_dir); state.update(kwargs)
    state["timestamp"] = datetime.now().isoformat()
    (output_dir / ".pipeline_state.json").write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

def setup_logging(output_dir: Path):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S",
        handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler(output_dir/"run.log", encoding="utf-8")])

def run(pdf_path, output_dir, title, lang="en", skip_mineru=False, quality=0.5,
        review_mode=None, auto_fix=False, no_parallel=False,
        skip_density=False, skip_fusion=False,
        translate_only=False, skills_only=False, skip_translate=False):
    """v7.5: 9-stage pipeline (翻译可独立运行)。"""
    output_dir.mkdir(parents=True,exist_ok=True);setup_logging(output_dir)
    logger=logging.getLogger(__name__);state=_load_state(output_dir)
    logger.info(f"pdf2skills v7.5: {title}")
    client,model=get_llm_client();logger.info(f"LLM: {model}")
    t0=time.time();total_pages=100

    # S1: PDF→MD
    if "mineru" not in state.get("stages_completed",[]):
        if not skip_mineru and not skills_only:
            logger.info("[1/9] PDF->Markdown");total_pages=pdf_to_markdown(pdf_path,output_dir,lang)
        elif skills_only:
            logger.info("[1/9] PDF->Markdown (SKIPPED — skills-only mode)")
        else:logger.info("[1/9] PDF->Markdown (SKIPPED)")
        _save_state(output_dir,stages_completed=["mineru"])
    else:logger.info("[1/9] PDF->Markdown (RESUMED)")

    # S1.5: 修复 MinerU 产出的扁平标题层级
    # MinerU 重跑时删除旧的 full_mineru.md (原始已更新)
    full_md = output_dir / "full.md"
    full_mineru = output_dir / "full_mineru.md"
    if not skip_mineru and full_mineru.exists():
        full_mineru.unlink()
    if full_md.exists() and not skills_only:
        if not full_mineru.exists():
            import shutil as _shutil
            _shutil.copy2(full_md, full_mineru)  # 保留原始
            from .fix_headings import fix_headings
            fixed = fix_headings(full_md, backup=False)
            full_md.write_text('\n'.join(fixed), encoding='utf-8')
            logger.info("[1.5/9] Headings fixed (full_mineru.md preserved)")
        else:
            logger.info("[1.5/9] Headings already fixed — skipped")

    # S2: Translate (使用 Flash 模型 — 快且省钱)
    if not skip_translate and not skills_only:
        if full_md.exists():
            from .translator import translate_markdown
            tx_client, tx_model = get_llm_client_for("translation")
            logger.info(f"Translation model: {tx_model}")
            full_cn = output_dir / "full_cn.md"
            skip_cn = full_cn.exists() and full_md.exists() and full_cn.stat().st_mtime > full_md.stat().st_mtime
            if not skip_cn:
                logger.info("[2/9] Translating full.md → full_cn.md")
                translate_markdown(full_md, full_cn, tx_client, tx_model)
                # 翻译后自动转 DOCX
                if full_cn.exists():
                    from .md2docx import convert_md_to_docx, organize_translated_docx
                    logger.info("  Converting full_cn.md → full_cn.docx")
                    template = Path(__file__).resolve().parent.parent / "20260501_文件模版.docx"
                    convert_md_to_docx(full_cn, output_dir / "full_cn.docx",
                                       output_dir / "images", template if template.exists() else None)
                    organize_translated_docx(output_dir, pdf_path)
            else:
                logger.info("[2/9] Translation (SKIPPED — full_cn.md is newer)")
        else:
            logger.info("[2/9] Translation (SKIPPED — no full.md)")
    elif skills_only:
        logger.info("[2/9] Translation (SKIPPED — skills-only mode)")
    else:
        logger.info("[2/9] Translation (SKIPPED)")

    if translate_only:
        # #7: 检查 full.md 是否真的存在
        if not full_md.exists():
            logger.error("Translate-only mode: full.md not found. MinerU may have failed.")
            return
        elapsed=time.time()-t0
        logger.info(f"Translate-only done in {elapsed:.0f}s")
        # #5: 也写 _COMPLETED.json (含 mode 字段)
        (output_dir / "_COMPLETED.json").write_text(json.dumps({
            "version": "7.5", "status": "completed", "mode": "translate",
            "pdf_file": str(pdf_path.name), "output_dir": str(output_dir),
            "completed_at": datetime.now().isoformat(),
            "elapsed_seconds": int(elapsed),
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        return

    # #2: skills-only 前检查 full.md 存在
    full_md_path = output_dir / "full.md"
    if skills_only and not full_md_path.exists():
        logger.error(f"Skills-only mode requires full.md but not found at: {full_md_path}")
        logger.error("Run MinerU first, or use the full pipeline without --skills-only.")
        return

    # S3: Chunk
    logger.info("[3/9] Chunking")
    # #7: 清理可能残留的旧输出 (避免新旧文件混在一起)
    for stale in ["skus", "generated_skills", ".sku_cache"]:
        sp = output_dir / stale
        if sp.exists(): shutil.rmtree(sp)
    chunks,chunks_index=chunk_document(output_dir)
    _save_state(output_dir,stages_completed=["mineru","chunk"])
    logger.info(f"  {len(chunks)} chunks")
    # R5: 估算页数 (从 chunks 的最大 end_line 反推, ~50行/页)
    if total_pages == 100 and chunks_index:
        max_line = max((c.get("end_line", 0) for c in chunks_index), default=0)
        if max_line > 0:
            total_pages = max(total_pages, max_line // 50)

    # S4: Density (Phase A — Flash) — 小文件自动跳过
    density_ids=None
    if len(chunks) < DENSITY_SKIP_BELOW:
        logger.info(f"[4/9] Density Analysis (SKIPPED — {len(chunks)} chunks < {DENSITY_SKIP_BELOW})")
    elif not skip_density and "density" not in state.get("stages_completed",[]):
        dc, dm = get_llm_client_for("density")
        logger.info("[4/9] Density Analysis");density_ids,_=run_density_analysis(output_dir,dc,dm)
        _save_state(output_dir,stages_completed=["mineru","chunk","density"])
    elif skip_density:logger.info("[4/9] Density Analysis (SKIPPED)")

    # S5: LLM SKU (Phase C: parallel, only high-density)
    target_chunks=chunks
    if density_ids:
        id_set=set(density_ids);target_chunks=[c for c in chunks if c["id"] in id_set]
        logger.info(f"[5/9] LLM SKU ({len(target_chunks)}/{len(chunks)} high-density chunks)")
    else:logger.info(f"[5/9] LLM SKU ({len(chunks)} chunks)")
    skus,extract_q=extract_skus_llm(target_chunks,client,model,quality,output_dir,parallel=not no_parallel)
    ns=len(skus)
    logger.info(f"  {ns} SKUs | High:{extract_q['high']} Low:{extract_q['low']} | JSON err:{extract_q.get('json_errors',0)}")

    # #14: 空 SKU 保护
    if ns == 0:
        logger.error("No SKUs extracted from any chunk. Pipeline cannot continue.")
        logger.error("Possible causes: empty/invalid full.md, LLM API failure, or document has no extractable knowledge.")
        _save_state(output_dir, stages_completed=["mineru","chunk"], error="zero_skus")
        return

    sd=output_dir/"skus"/"skus"
    if sd.exists():shutil.rmtree(sd)
    sd.mkdir(parents=True,exist_ok=True)
    for uid,sku in skus.items():(sd/f"{uid}.json").write_text(json.dumps(sku,ensure_ascii=False,indent=2),encoding="utf-8")
    idx=[{"uuid":s["metadata"]["uuid"],"name":s["metadata"]["name"],"chunk_id":s["metadata"]["source_ref"]["chunk_id"],"file":f"skus/{s['metadata']['uuid']}.json","quality":s.get("_quality",{}).get("total",0)} for s in skus.values()]
    (output_dir/"skus"/"skus_index.json").write_text(json.dumps(idx,ensure_ascii=False,indent=2),encoding="utf-8")
    (output_dir/"quality_report.json").write_text(json.dumps(extract_q,ensure_ascii=False,indent=2),encoding="utf-8")

    # S6: Fusion (Phase B — Flash)
    if not skip_fusion and "fusion" not in state.get("stages_completed",[]):
        fc, fm = get_llm_client_for("fusion")
        logger.info("[6/9] Knowledge Fusion");run_knowledge_fusion(output_dir,fc,fm)
        _save_state(output_dir,stages_completed=["mineru","chunk","density","fusion"])
    elif skip_fusion:logger.info("[6/9] Knowledge Fusion (SKIPPED)")

    # S7: Skills (Flash)
    sc, sm = get_llm_client_for("skill_group")
    logger.info("[7/9] Skill Grouping");groups=llm_group_skills(skus,sc,sm)
    nk=write_skills(output_dir,skus,groups,title)
    sizes=[len(sl) for sl in groups.values()]
    if sizes:logger.info(f"  {nk} skills | sizes: min={min(sizes)} max={max(sizes)} avg={sum(sizes)/len(sizes):.1f}")

    # S8: Review
    rc, rm = get_llm_client_for("review")
    logger.info("[8/9] LLM Review");review=run_review(skus,groups,output_dir/"full.md",rc,rm)
    review_path=generate_report(output_dir,review,skus,groups,title)
    try: review_score=float(str(review.get("overall_score",10)).split("/")[0])
    except (ValueError, TypeError): review_score=5.0
    logger.info(f"  Score: {review_score}/10 -> {review_path.name}")

    # Auto-fix (使用 Flash 模型: sc/sm=skill_group, rc/rm=review)
    if auto_fix and review_score < AUTO_FIX_THRESHOLD:
        logger.info("[Fix] Auto-fixing...");skus=apply_review_fixes(output_dir,review,skus,client,model)
        if sd.exists():shutil.rmtree(sd);sd.mkdir(parents=True,exist_ok=True)
        for uid,sku in skus.items():(sd/f"{uid}.json").write_text(json.dumps(sku,ensure_ascii=False,indent=2),encoding="utf-8")
        groups=llm_group_skills(skus,sc,sm);nk=write_skills(output_dir,skus,groups,title)
        review2=run_review(skus,groups,output_dir/"full.md",rc,rm)
        generate_report(output_dir,review2,skus,groups,title)
        logger.info(f"  Post-fix: {review2.get('overall_score','?')}/10")
    if review_mode:
        logger.info(f"[Fix] From {review_mode}")
        review_data=json.loads(Path(review_mode).read_text(encoding="utf-8")) if Path(review_mode).exists() else review
        skus=apply_review_fixes(output_dir,review_data,skus,client,model)
        if sd.exists():shutil.rmtree(sd);sd.mkdir(parents=True,exist_ok=True)
        for uid,sku in skus.items():(sd/f"{uid}.json").write_text(json.dumps(sku,ensure_ascii=False,indent=2),encoding="utf-8")
        groups=llm_group_skills(skus,sc,sm);nk=write_skills(output_dir,skus,groups,title)
        review2=run_review(skus,groups,output_dir/"full.md",rc,rm)
        generate_report(output_dir,review2,skus,groups,title)
        logger.info(f"  Post-fix: {review2.get('overall_score','?')}/10")

    # Cleanup: 删除不再需要的缓存文件
    cache_dir = output_dir / ".sku_cache"
    if cache_dir.exists():
        shutil.rmtree(cache_dir)
        logger.info("Cleaned up .sku_cache")

    # Summary
    low,high=sku_target(total_pages)
    elapsed=time.time()-t0
    # #4: 使用实际 API token 统计 + chunks_index 估算
    from .llm_extract import get_token_usage
    actual_tokens = get_token_usage()
    if actual_tokens["total"] > 0:
        est_str = f"{actual_tokens['total']//1000}K actual (in:{actual_tokens['prompt']//1000}K out:{actual_tokens['completion']//1000}K)"
    elif chunks_index:
        est_tokens = sum(c.get("tokens",5000) for c in chunks_index)
        est_str = f"~{est_tokens//1000}K estimated"
    else:
        est_str = f"~{len(target_chunks)*10}K estimated"
    logger.info(f"Done {elapsed:.0f}s: {len(chunks)}c->{ns}s->{nk}sk")
    logger.info(f"Stats: {est_str} tokens, {elapsed/60:.0f}min, json_err={extract_q.get('json_errors',0)}, net_err={extract_q.get('network_errors',0)}")
    _save_state(output_dir,stages_completed=["mineru","chunk","density","fusion","skills","review"])

    # 写入完成标记文件
    from .llm_extract import get_token_usage
    actual_tk = get_token_usage()
    completed_marker = {
        "version": "7.5", "status": "completed",
        "pdf_file": str(pdf_path.name),
        "output_dir": str(output_dir),
        "completed_at": datetime.now().isoformat(),
        "stages_completed": ["mineru","chunk","density","fusion","skills","review"],
        "stats": {
            "total_chunks": len(chunks),
            "total_skus": ns,
            "total_skills": nk,
            "review_score": review_score,
            "elapsed_seconds": int(elapsed),
            "tokens_used": actual_tk.get("total", 0),
            "json_errors": extract_q.get("json_errors", 0),
            "network_errors": extract_q.get("network_errors", 0),
        }
    }
    (output_dir / "_COMPLETED.json").write_text(
        json.dumps(completed_marker, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("Completion marker written: _COMPLETED.json")

    # S9: 生成中文小结报告 (如已有则跳过)
    existing_summaries = list(output_dir.glob("summary_*.md"))
    if not existing_summaries:
        logger.info("[9/9] Chinese Summary Report")
        from .summary import generate_skill_summary
        summary_path = generate_skill_summary(output_dir, skus, groups, title, client, model)
        if summary_path:
            from .html_export import convert_summary_to_html
            html_path = convert_summary_to_html(summary_path)
            logger.info(f"  HTML export: {html_path.name}")
    else:
        logger.info("[9/9] Chinese Summary Report (SKIPPED — already exists)")

def main():
    p=argparse.ArgumentParser(description="pdf2skills v7.5: PDF→Skills + Translation pipeline")
    p.add_argument("pdf");p.add_argument("--output","-o");p.add_argument("--lang",default="en")
    p.add_argument("--skip-mineru",action="store_true");p.add_argument("--title")
    p.add_argument("--quality",type=float,default=0.5);p.add_argument("--auto-fix",action="store_true")
    p.add_argument("--review");p.add_argument("--dry-run",action="store_true")
    p.add_argument("--no-parallel",action="store_true",help="Disable parallel LLM calls")
    p.add_argument("--skip-density",action="store_true");p.add_argument("--skip-fusion",action="store_true")
    p.add_argument("--translate-only",action="store_true",help="Only MinerU + Translate, skip skill extraction")
    p.add_argument("--skills-only",action="store_true",help="Only skill extraction from existing full.md, skip MinerU + Translate")
    p.add_argument("--skip-translate",action="store_true",help="Skip the translation step")
    a=p.parse_args()
    # #1: 互斥检查
    if a.translate_only and a.skills_only:
        print("ERROR: --translate-only and --skills-only are mutually exclusive")
        sys.exit(1)
    pdf=Path(a.pdf).resolve()
    if not pdf.exists():print(f"ERROR:{pdf} not found");sys.exit(1)
    od=Path(a.output) if a.output else Path(pdf.stem)
    title=a.title or pdf.stem.replace("_"," ")
    if a.dry_run:
        od.mkdir(parents=True,exist_ok=True)

        # #11: 验证 LLM 连通性
        try:
            client, model = get_llm_client()
            print(f"  LLM: {model} [OK]")
        except Exception as e:
            print(f"  LLM: FAILED ({e})")
            sys.exit(1)

        # 验证 MinerU 配置
        if not a.skip_mineru:
            from .mineru import _get_mineru_token
            try:
                token = _get_mineru_token()
                print(f"  MinerU: {'Configured' if token else 'NOT CONFIGURED'}")
            except Exception as e:
                print(f"  MinerU: FAILED ({e})")

        fm=od/"full.md"
        if not fm.exists():
            print("Need full.md. Run without --dry-run first (or supply a pre-converted PDF).")
            sys.exit(1)

        chunks,chunks_index=chunk_document(od)
        # 用实际 token 数估算
        est_tokens=sum(c.get("tokens",5000) for c in chunks_index)
        low,high=sku_target(total_pages=100)

        # #11: 费用估算 (DeepSeek: ~$0.28/M input, ~$1.10/M output tokens)
        input_cost=est_tokens*0.28/1_000_000
        output_cost=(high*2000)*1.10/1_000_000
        total_cost=input_cost+output_cost

        print(f"\n[Dry Run]")
        print(f"  Chunks:       {len(chunks)}")
        print(f"  Est tokens:   ~{est_tokens:,} ({est_tokens//1000}K)")
        print(f"  Target SKUs:  {low}-{high}")
        print(f"  Est time:     ~{len(chunks)//2}-{len(chunks)}min")
        print(f"  Est cost:     ~${total_cost:.3f} (input: ${input_cost:.3f} + output: ${output_cost:.3f})")
        if not a.skip_density:
            print(f"  Density:      {len(chunks)} chunks to score")
        print(f"  Output dir:   {od}")
        return
    run(pdf,od,title,a.lang,a.skip_mineru,a.quality,a.review,a.auto_fix,a.no_parallel,a.skip_density,a.skip_fusion,
        a.translate_only,a.skills_only,a.skip_translate)

if __name__=="__main__":main()

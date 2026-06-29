"""Unified configuration loader for pdf2skills.

Priority: environment variables > config.json > hardcoded defaults.
"""
import json, os
from pathlib import Path
from typing import Any

# Cache
_config = None
_config_path = None


def _find_config() -> Path:
    """Locate config.json: project root (walk up from __file__), then CWD."""
    global _config_path
    if _config_path is not None:
        return _config_path

    # Walk up from this file to find project root
    current = Path(__file__).resolve().parent.parent
    for _ in range(5):
        candidate = current / "config.json"
        if candidate.exists():
            _config_path = candidate
            return candidate
        current = current.parent

    # Fallback: CWD
    cwd_candidate = Path.cwd() / "config.json"
    if cwd_candidate.exists():
        _config_path = cwd_candidate
        return cwd_candidate

    raise FileNotFoundError("config.json not found in project root or CWD")


def load_config(force_reload: bool = False) -> dict:
    """Load and cache the unified config."""
    global _config
    if _config is not None and not force_reload:
        return _config

    path = _find_config()
    _config = json.loads(path.read_text(encoding="utf-8"))

    # Overlay environment variables
    _apply_env_overrides(_config)

    return _config


def _apply_env_overrides(config: dict):
    """Apply environment variable overrides (higher priority)."""
    # DeepSeek
    if os.getenv("DEEPSEEK_API_KEY"):
        config.setdefault("api", {}).setdefault("deepseek", {})["api_key"] = os.getenv("DEEPSEEK_API_KEY")
    if os.getenv("DEEPSEEK_BASE_URL"):
        config["api"]["deepseek"]["base_url"] = os.getenv("DEEPSEEK_BASE_URL")
    if os.getenv("DEEPSEEK_MODEL"):
        config["api"]["deepseek"]["model"] = os.getenv("DEEPSEEK_MODEL")

    # MinerU
    mineru_cfg = config.setdefault("api", {}).setdefault("mineru", {})
    if os.getenv("MINERU_TOKEN"):
        mineru_cfg["token"] = os.getenv("MINERU_TOKEN")
    if os.getenv("MINERU_API_KEY"):
        mineru_cfg["token"] = os.getenv("MINERU_API_KEY")

    # Pipeline
    pipe = config.setdefault("pipeline", {})
    if os.getenv("OUTPUT_LANGUAGE"):
        pipe["output_language"] = os.getenv("OUTPUT_LANGUAGE")


# ── Typed accessors ──

def get_deepseek_config() -> dict:
    return load_config()["api"]["deepseek"]

def get_mineru_config() -> dict:
    return load_config()["api"]["mineru"]

def get_pipeline_config() -> dict:
    return load_config()["pipeline"]

def get_quality_weights() -> dict:
    return load_config()["quality"]["weights"]

def get_density_config() -> dict:
    return load_config()["density"]

def get_llm_provider_config() -> dict:
    """获取当前活跃 LLM provider 的配置。"""
    cfg = load_config()
    llm = cfg.get("llm", {})
    provider = llm.get("provider", "deepseek")
    return llm.get("providers", {}).get(provider, {})

def get_fallback_provider_config() -> dict:
    """获取回退 (deepseek) provider 的配置。"""
    cfg = load_config()
    return cfg.get("llm", {}).get("providers", {}).get("deepseek", {})

def get_llm_provider_name() -> str:
    """获取当前 LLM provider 名称。"""
    return load_config().get("llm", {}).get("provider", "deepseek")

def get_auto_fallback() -> bool:
    """是否启用自动回退。"""
    return load_config().get("llm", {}).get("auto_fallback", True)


# ── Convenience: export all constants that were in client.py ──
# #12: 惰性加载 + 默认值保护 — config.json 缺失时不崩溃

_FALLBACKS = {
    "BATCH_PAGES": 100, "TMP_DIR": "", "MAX_CHUNK_CHARS": 25000,
    "QUALITY_THRESHOLD": 0.5, "RATE_LIMIT_DELAY": 0.3, "MAX_RETRIES": 3,
    "LLM_MAX_TOKENS": 4096, "PARALLEL_WORKERS": 4, "MAX_CONCURRENT_API_CALLS": 2,
    "DENSITY_TOP_FRACTION": 0.8, "DENSITY_ADAPTIVE": True, "DENSITY_MIN_CHUNKS": 5,
    "FLUSH_INTERVAL_SERIAL": 10, "FLUSH_INTERVAL_PARALLEL": 5,
    "AUTO_FIX_THRESHOLD": 7.0, "CALIBRATION_SAMPLES": 20,
    "MIN_EXECUTION_BODY_CHARS": 30, "MAX_CONTEXT_ITEMS": 5,
    "MAX_VARIABLES": 10, "MAX_TAGS": 8, "ENABLE_CACHE": True, "PARALLEL_THRESHOLD": 5,
    "MIN_HEADING_LENGTH": 3, "PARA_MIN_CHARS": 80, "LV2_SPLIT_THRESHOLD": 2000,
    "HEADING_CHUNK_MIN_CHARS": 100, "SPLIT_SEARCH_RANGE": 100,
    "SUB_CHUNK_MIN_CHARS": 80, "TOKEN_ESTIMATION_FACTOR": 2, "HEADING_THRESHOLD": 3,
    "LLM_BACKOFF_BASE": 2, "DENSITY_CLI_TIMEOUT": 120, "SIMILARITY_CLI_TIMEOUT": 60,
    "PREV_CHUNK_CONTEXT": 2, "CHUNK_CONTENT_MAX": 8000,
}

def _get_cfg(key: str, default=None):
    """安全获取配置值，config.json 不可用时使用默认值。"""
    try:
        cfg = load_config()
    except Exception:
        return _FALLBACKS.get(key, default)
    # 按路径获取，如 "pipeline.batch_pages"
    parts = key.split(".")
    val = cfg
    for p in parts:
        if isinstance(val, dict):
            val = val.get(p)
        else:
            return _FALLBACKS.get(key, default)
    return val if val is not None else _FALLBACKS.get(key, default)


BATCH_PAGES = _get_cfg("pipeline.batch_pages")
_tmp = _get_cfg("pipeline.tmp_dir")
if not _tmp:
    import tempfile
    _tmp = str(Path(tempfile.gettempdir()) / "pdf2skills_md")
TMP_DIR = Path(_tmp)
MAX_CHUNK_CHARS = _get_cfg("pipeline.max_chunk_chars")
QUALITY_THRESHOLD = _get_cfg("pipeline.quality_threshold")
RATE_LIMIT_DELAY = _get_cfg("api.openai_compatible.rate_limit_delay")
MAX_RETRIES = _get_cfg("api.openai_compatible.max_retries")
LLM_MAX_TOKENS = _get_cfg("api.openai_compatible.max_tokens")
PARALLEL_WORKERS = _get_cfg("api.openai_compatible.parallel_workers")
MAX_CONCURRENT_API_CALLS = _get_cfg("api.openai_compatible.max_concurrent_api_calls")
DENSITY_TOP_FRACTION = _get_cfg("pipeline.density_top_fraction")
DENSITY_ADAPTIVE = _get_cfg("pipeline.density_adaptive")
DENSITY_MIN_CHUNKS = _get_cfg("pipeline.density_min_chunks")
DENSITY_SKIP_BELOW = _get_cfg("pipeline.density_skip_below")

FLUSH_INTERVAL_SERIAL = _get_cfg("pipeline.flush_interval_serial")
FLUSH_INTERVAL_PARALLEL = _get_cfg("pipeline.flush_interval_parallel")
AUTO_FIX_THRESHOLD = _get_cfg("pipeline.auto_fix_threshold")
CALIBRATION_SAMPLES = _get_cfg("pipeline.calibration_samples")

MIN_EXECUTION_BODY_CHARS = _get_cfg("extraction.min_execution_body_chars")
MAX_CONTEXT_ITEMS = _get_cfg("extraction.max_context_items")
MAX_VARIABLES = _get_cfg("extraction.max_variables")
MAX_TAGS = _get_cfg("extraction.max_tags")
ENABLE_CACHE = _get_cfg("extraction.enable_cache")
PARALLEL_THRESHOLD = _get_cfg("extraction.parallel_threshold")

MIN_HEADING_LENGTH = _get_cfg("chunking.min_heading_length")
PARA_MIN_CHARS = _get_cfg("chunking.para_min_chars")
LV2_SPLIT_THRESHOLD = _get_cfg("chunking.lv2_split_threshold")
HEADING_CHUNK_MIN_CHARS = _get_cfg("chunking.heading_chunk_min_chars")
SPLIT_SEARCH_RANGE = _get_cfg("chunking.split_search_range")
SUB_CHUNK_MIN_CHARS = _get_cfg("chunking.sub_chunk_min_chars")
TOKEN_ESTIMATION_FACTOR = _get_cfg("chunking.token_estimation_factor")
HEADING_THRESHOLD = _get_cfg("chunking.heading_threshold")

LLM_BACKOFF_BASE = _get_cfg("timeouts.llm_backoff_base")
DENSITY_CLI_TIMEOUT = _get_cfg("timeouts.density_cli")
SIMILARITY_CLI_TIMEOUT = _get_cfg("timeouts.similarity_cli")

PREV_CHUNK_CONTEXT = _get_cfg("prompt_limits.prev_chunk_context_count")
CHUNK_CONTENT_MAX = _get_cfg("prompt_limits.chunk_content_max_chars")

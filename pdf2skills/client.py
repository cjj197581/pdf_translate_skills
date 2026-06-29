"""Shared LLM client + thread-safe rate limiter + config re-exports."""
import os, time, threading, logging
from pathlib import Path
from dotenv import load_dotenv, dotenv_values

from .config import (
    load_config, get_deepseek_config, get_mineru_config, get_pipeline_config,
    get_llm_provider_config, get_fallback_provider_config,
    get_llm_provider_name, get_auto_fallback,
    BATCH_PAGES, TMP_DIR, MAX_CHUNK_CHARS, QUALITY_THRESHOLD,
    RATE_LIMIT_DELAY, MAX_RETRIES, LLM_MAX_TOKENS,
    PARALLEL_WORKERS, PARALLEL_THRESHOLD, MAX_CONCURRENT_API_CALLS, DENSITY_TOP_FRACTION,
    DENSITY_ADAPTIVE, DENSITY_MIN_CHUNKS, DENSITY_SKIP_BELOW,
    FLUSH_INTERVAL_SERIAL, FLUSH_INTERVAL_PARALLEL,
    CALIBRATION_SAMPLES, DENSITY_CLI_TIMEOUT, LLM_BACKOFF_BASE,
)

logger = logging.getLogger(__name__)

# ═══════════════ LLM 客户端 (多 provider + 自动回退) ═══════════════
_llm_client = None
_llm_model = None
_provider_name = None
_provider_failed = False
_call_semaphore = threading.BoundedSemaphore(MAX_CONCURRENT_API_CALLS)
_last_release_time = 0
_sem_lock = threading.Lock()


def _create_openai_client(provider_cfg: dict) -> tuple:
    """根据 provider 配置创建 OpenAI 兼容客户端。"""
    from openai import OpenAI
    api_key = provider_cfg.get("api_key", "")
    base_url = provider_cfg.get("base_url", "")
    if not api_key:
        raise RuntimeError(f"API key missing for provider")
    return OpenAI(api_key=api_key, base_url=base_url), provider_cfg.get("model", "")


def _verify_provider(client, model: str) -> bool:
    """发送轻量请求验证 provider 连通性。"""
    try:
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": "hi"}],
            max_tokens=5, timeout=15,
        )
        return response.choices is not None and len(response.choices) > 0
    except Exception as e:
        logger.warning(f"Provider verification failed: {str(e)[:100]}")
        return False


def _configure_for_provider(provider_cfg: dict):
    """根据 provider 配置调整全局参数。"""
    global _call_semaphore, MAX_CONCURRENT_API_CALLS
    max_cc = provider_cfg.get("max_concurrent_api_calls", 1)
    _call_semaphore = threading.BoundedSemaphore(max_cc)
    # 允许动态覆盖 (不影响模块级常量, 但影响 semaphore 行为)


def get_llm_client():
    """获取 LLM 客户端 (多 provider + 自动回退)。

    首次调用时:
    1. 尝试连接 config.json 中配置的 primary provider
    2. 发送轻量请求验证连通性
    3. 如果不可用且 auto_fallback=true, 打印警告并切换到 deepseek
    4. 之后本次会话永久使用当前 provider
    """
    global _llm_client, _llm_model, _provider_name, _provider_failed

    if _llm_client is not None:
        return _llm_client, _llm_model

    load_dotenv()
    provider_name = get_llm_provider_name()
    auto_fallback = get_auto_fallback()

    # 尝试 primary provider
    if not _provider_failed:
        provider_cfg = get_llm_provider_config()
        if provider_cfg:
            try:
                client, model = _create_openai_client(provider_cfg)
                logger.info(f"Connecting to primary LLM: {provider_name} ({model})...")
                if _verify_provider(client, model):
                    _llm_client = client
                    _llm_model = model
                    _provider_name = provider_name
                    _configure_for_provider(provider_cfg)
                    logger.info(f"LLM: {model} [{provider_name}]")
                    return _llm_client, _llm_model
                else:
                    logger.warning(f"⚠ Primary provider '{provider_name}' verification failed")
            except Exception as e:
                logger.warning(f"⚠ Primary provider '{provider_name}' error: {str(e)[:120]}")

            if auto_fallback:
                logger.warning(f"→ Falling back to deepseek")
                _provider_failed = True
            else:
                raise RuntimeError(f"Primary provider '{provider_name}' unavailable and auto_fallback disabled")

    # 回退到 deepseek
    fallback_cfg = get_fallback_provider_config()
    try:
        client, model = _create_openai_client(fallback_cfg)
        _llm_client = client
        _llm_model = model
        _provider_name = "deepseek"
        _configure_for_provider(fallback_cfg)
        logger.info(f"LLM: {model} [deepseek - fallback]")
        return _llm_client, _llm_model
    except Exception as e:
        raise RuntimeError(f"Fallback provider (deepseek) also failed: {e}")


def get_active_provider_name() -> str:
    """返回当前活跃的 provider 名称。"""
    return _provider_name or get_llm_provider_name()


def reset_provider():
    """#6/#10: 重置 provider 状态 (批处理中每个 PDF 开始时调用, 允许重试 primary)。"""
    global _llm_client, _llm_model, _provider_failed, _provider_name
    _llm_client = None
    _llm_model = None
    _provider_failed = False
    _provider_name = None


def get_llm_client_for(task: str = "default"):
    """获取特定任务专属的 LLM 客户端 (覆盖 provider 的 model)。

    从 config.json 的 llm.task_model 中查找任务对应的 model。
    例如: task="translation" → deepseek-v4-flash, task="default" → deepseek-v4-pro
    """
    global _llm_client, _llm_model
    cfg = load_config()
    task_models = cfg.get("llm", {}).get("task_model", {})
    model_override = task_models.get(task)
    if model_override:
        # 释放已有客户端以应用 model 覆盖
        _llm_client = None
        _llm_model = None
        # 临时覆盖 config 中的 model 字段
        provider = cfg["llm"].get("provider", "deepseek")
        cfg["llm"]["providers"][provider]["model"] = model_override
    return get_llm_client()


def is_thinking_model() -> bool:
    """当前活跃 provider 是否为 thinking model (需要 strip 前缀)。"""
    cfg = get_llm_provider_config() if not _provider_failed else get_fallback_provider_config()
    return cfg.get("is_thinking_model", False)


def rate_limit():
    """Acquire a concurrent API call slot (thread-safe)."""
    _call_semaphore.acquire()


def rate_limit_release():
    """Release the API call slot, enforcing minimum delay."""
    global _last_release_time
    with _sem_lock:
        elapsed = time.time() - _last_release_time
        if elapsed < RATE_LIMIT_DELAY:
            time.sleep(RATE_LIMIT_DELAY - elapsed)
        _last_release_time = time.time()
    _call_semaphore.release()


def sku_target(pages: int) -> tuple:
    """Get target SKU range based on page count (from config)."""
    pipe = get_pipeline_config()
    targets = pipe.get("sku_target", {})
    if pages < 40:
        r = targets.get("small", (15, 25))
    elif pages < 200:
        r = targets.get("medium", (30, 60))
    elif pages < 400:
        r = targets.get("large", (50, 90))
    else:
        r = targets.get("xlarge", (80, 140))
    return (r[0], r[1]) if isinstance(r, list) else (int(r), int(r) * 2)


def log_subprocess_error(result, output_dir: Path, stage: str):
    """Write full subprocess stderr to file, print summary to console."""
    import logging
    logger = logging.getLogger(__name__)
    if result.returncode != 0:
        ts = __import__('datetime').datetime.now().strftime("%Y%m%d_%H%M%S")
        err_file = output_dir / f"errors_{stage}_{ts}.log"
        err_text = result.stderr or "(no stderr)"
        err_file.write_text(err_text, encoding="utf-8")
        logger.error(f"{stage} CLI failed (rc={result.returncode}). Full log: {err_file}")

"""Official source identities shared by ingestion and RAG."""

from urllib.parse import urlsplit

_DEEPSEEK_TARIFF_PATHS = {"/quick_start/pricing": "en", "/zh-cn/quick_start/pricing": "zh-cn"}


def deepseek_tariff_locale(url: str) -> str | None:
    """Recognize only DeepSeek's two official model price pages."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.netloc != "api-docs.deepseek.com":
        return None
    return _DEEPSEEK_TARIFF_PATHS.get(parts.path.rstrip("/"))

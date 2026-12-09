"""Official source identities shared by ingestion and RAG."""

from urllib.parse import urlsplit

DEEPSEEK_TARIFF_SECTIONS = {
    "en": "https://api-docs.deepseek.com/quick_start/pricing#model-details",
    "zh-cn": "https://api-docs.deepseek.com/zh-cn/quick_start/pricing#模型细节",
}
_TARIFF_PATHS = {urlsplit(url).path: locale for locale, url in DEEPSEEK_TARIFF_SECTIONS.items()}


def deepseek_tariff_locale(url: str) -> str | None:
    """Recognize only DeepSeek's two official model price pages."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.netloc != "api-docs.deepseek.com":
        return None
    return _TARIFF_PATHS.get(parts.path.rstrip("/"))

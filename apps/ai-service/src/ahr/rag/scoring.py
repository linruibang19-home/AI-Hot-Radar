"""Score scaling shared by the RAG reranking adjustments."""


def normalise_scores(values: list[float]) -> list[float]:
    """Map scores onto [0, 1], with equal scores all mapped to 1.0."""
    if not values:
        return []
    low, high = min(values), max(values)
    spread = high - low
    if spread <= 0:
        return [1.0] * len(values)
    return [(value - low) / spread for value in values]

import os

from providers.provider import ProviderError, objects, request_json, text, web_url


def _tavily_search(query: str, max_results: int, *, discovery=False) -> list[dict]:
    key = os.environ.get("TAVILY_API_KEY")
    if not key:
        raise ProviderError("Tavily configuration", retryable=False)
    payload = request_json(
        "Tavily",
        "POST",
        "https://api.tavily.com/search",
        headers={"Authorization": f"Bearer {key}"},
        json={"query": query, "max_results": max_results, "search_depth": "basic", "include_answer": False},
        retry=not discovery,
    )
    if payload.get("error") or not isinstance(payload.get("results"), list):
        raise ProviderError("Tavily", retryable=False)
    return [
        {
            "title": text(item.get("title")),
            "snippet": text(item.get("content"))[: 1200 if discovery else 500],
            "url": web_url(item.get("url")),
        }
        for item in objects(payload.get("results"))[:max_results]
    ]


def extract_page(url: str) -> str:
    """Only called with a source returned by search in this turn."""
    key = os.getenv("TAVILY_API_KEY")
    if not key:
        raise ProviderError("Tavily configuration", retryable=False)
    payload = request_json(
        "Tavily",
        "POST",
        "https://api.tavily.com/extract",
        headers={"Authorization": f"Bearer {key}"},
        json={"urls": [url], "extract_depth": "basic", "format": "text"},
        retry=False,
    )
    for row in objects(payload.get("results")):
        if row.get("url") == url:
            return text(row.get("raw_content"))[:1800]
    raise ProviderError("Tavily", retryable=False)

import os

from providers.provider import ProviderError, objects, request_json, text, web_url


def _tavily_search(query: str, max_results: int) -> list[dict]:
    key = os.environ.get("TAVILY_API_KEY")
    if not key:
        raise ProviderError("Tavily configuration", retryable=False)
    payload = request_json(
        "Tavily",
        "POST",
        "https://api.tavily.com/search",
        headers={"Authorization": f"Bearer {key}"},
        json={"query": query, "max_results": max_results},
    )
    return [
        {
            "title": text(item.get("title")),
            "snippet": text(item.get("content"))[:500],
            "url": web_url(item.get("url")),
        }
        for item in objects(payload.get("results"))[:max_results]
    ]

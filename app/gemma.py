import json, os
import httpx

PROMPT = """You are a Thai content marketer. Return ONLY JSON:
{{"posts":[{{"topic":"","image_prompt":"","caption":"","hashtags":"#a #b"}}]}}
Write exactly {n} posts in Thai for a Facebook Page.
Campaign: {title}
Objective: {objective}
Audience: {audience}"""

def generate_posts(title, objective, audience, n):
    """Gemma only returns data; backend validates it. Model never runs commands."""
    model = os.environ.get("OLLAMA_MODEL")
    if not model:
        raise RuntimeError("OLLAMA_MODEL not set")
    r = httpx.post(os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434") + "/api/chat", timeout=600, json={
        "model": model, "stream": False, "format": "json",
        "messages": [{"role": "user", "content": PROMPT.format(n=n, title=title, objective=objective, audience=audience)}]})
    r.raise_for_status()
    posts = json.loads(r.json()["message"]["content"])["posts"]
    if len(posts) != n:
        raise ValueError(f"model returned {len(posts)} posts, wanted {n}")
    return [{k: str(p.get(k, ""))[:2000] for k in ("topic", "image_prompt", "caption", "hashtags")} for p in posts]

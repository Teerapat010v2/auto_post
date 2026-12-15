import json
import httpx

PROMPT = """{system}

{knowledge}Return ONLY JSON:
{{"posts":[{{"topic":"","image_prompt":"","caption":"","hashtags":"#a #b"}}]}}
Write exactly {n} posts.
Campaign: {title}
Objective: {objective}
Audience: {audience}
Visual style: {style}"""

def generate_posts(title, objective, audience, n, text_cfg, knowledge="", style=""):
    """The model only returns data; the backend validates it. It never runs commands."""
    if not text_cfg["model"]:
        raise RuntimeError("text model not set (Settings > Text AI)")
    k = f"Background knowledge (use it, do not contradict it):\n{knowledge}\n\n" if knowledge else ""
    r = httpx.post(text_cfg["url"].rstrip("/") + "/api/chat", timeout=600, json={
        "model": text_cfg["model"], "stream": False, "format": "json",
        "messages": [{"role": "user", "content": PROMPT.format(system=text_cfg["system"], knowledge=k, n=n, title=title,
                                                               objective=objective, audience=audience, style=style or "any")}]})
    r.raise_for_status()
    posts = json.loads(r.json()["message"]["content"])["posts"]
    if len(posts) != n:
        raise ValueError(f"model returned {len(posts)} posts, wanted {n}")
    return [{k: str(p.get(k, ""))[:2000] for k in ("topic", "image_prompt", "caption", "hashtags")} for p in posts]

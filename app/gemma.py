import json
import httpx
from . import relay

def pick_model(cfg):
    """Model left blank = first model Ollama has installed, so a fresh install works without settings."""
    if cfg["model"]:
        return cfg["model"]
    if relay.connected():     # the tags lookup is a direct call; the AI machine is only reachable through the relay
        raise RuntimeError("text model not set (Settings > Text AI > model)")
    names = [m["name"] for m in httpx.get(cfg["url"].rstrip("/") + "/api/tags", timeout=8).json().get("models", [])]
    names = [n for n in names if "embed" not in n]
    if not names:
        raise RuntimeError("no model installed in Ollama (run: ollama pull qwen2.5:7b)")
    return names[0]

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
    k = f"Extra instructions and knowledge (follow them, do not contradict them):\n{knowledge}\n\n" if knowledge else ""
    r = relay.post(text_cfg["url"].rstrip("/") + "/api/chat", timeout=600, json={
        "model": pick_model(text_cfg), "stream": False, "format": "json",
        "messages": [{"role": "user", "content": PROMPT.format(system=text_cfg["system"], knowledge=k, n=n, title=title,
                                                               objective=objective, audience=audience, style=style or "any")}]})
    r.raise_for_status()
    posts = json.loads(r.json()["message"]["content"])["posts"]
    if len(posts) != n:
        raise ValueError(f"model returned {len(posts)} posts, wanted {n}")
    return [{k: str(p.get(k, ""))[:2000] for k in ("topic", "image_prompt", "caption", "hashtags")} for p in posts]


STYLE_Q = ("Describe the visual style of this image for an image-generation prompt, in English, 3-5 short sentences: "
           "color palette, lighting, composition, mood, medium/technique. No brand names, no reading of text.")

def describe_image(text_cfg, data: bytes) -> str:
    import base64
    if not text_cfg.get("vision_model"):
        raise RuntimeError("vision model not set (Settings > Text AI > vision model)")
    r = relay.post(text_cfg["url"].rstrip("/") + "/api/chat", timeout=600, json={
        "model": text_cfg["vision_model"], "stream": False,
        "messages": [{"role": "user", "content": STYLE_Q, "images": [base64.b64encode(data).decode()]}]})
    r.raise_for_status()
    return r.json()["message"]["content"].strip()[:1500]

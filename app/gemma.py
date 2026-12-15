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
{{"posts":[{{"topic":"","image_prompt":"","caption":"","hashtags":"#a #b"{poster_fields}}}]}}
Write exactly {n} posts.{poster_rules}
Campaign: {title}
Objective: {objective}
Audience: {audience}
Visual style: {style}"""

POSTER_FIELDS = ',"headline":"","subline":"","points":["","","",""],"offer":""'
POSTER_RULES = ("\nEach post is also printed as a poster, so write its on-image Thai text: headline (max 40 characters, "
                "wrap the key phrase in *asterisks* to highlight it), subline (max 60), exactly 4 points (max 40 each) and offer (max 50). "
                "Do not put phone numbers, LINE ids or websites in them. image_prompt must describe only the scene, with no text.")

def generate_posts(title, objective, audience, n, text_cfg, knowledge="", style="", poster=False):
    """The model only returns data; the backend validates it. It never runs commands."""
    k = f"Extra instructions and knowledge (follow them, do not contradict them):\n{knowledge}\n\n" if knowledge else ""
    r = relay.post(text_cfg["url"].rstrip("/") + "/api/chat", timeout=600, json={
        "model": pick_model(text_cfg), "stream": False, "format": "json",
        "messages": [{"role": "user", "content": PROMPT.format(system=text_cfg["system"], knowledge=k, n=n, title=title,
                                                               objective=objective, audience=audience, style=style or "any",
                                                               poster_fields=POSTER_FIELDS if poster else "", poster_rules=POSTER_RULES if poster else "")}]})
    r.raise_for_status()
    posts = json.loads(r.json()["message"]["content"])["posts"]
    if len(posts) != n:
        raise ValueError(f"model returned {len(posts)} posts, wanted {n}")
    out = [{k: str(p.get(k, ""))[:2000] for k in ("topic", "image_prompt", "caption", "hashtags", "headline", "subline", "offer")} for p in posts]
    for o, p in zip(out, posts):    # points arrive as a list; stored one per line
        pts = p.get("points", "")
        o["points"] = "\n".join(str(x).strip() for x in pts if str(x).strip())[:2000] if isinstance(pts, list) else str(pts)[:2000]
    return out


def suggest_title(text_cfg, objective, audience, knowledge, taken, today):
    """A short Thai campaign title for 'let the AI name it'; avoids titles already used."""
    k = f"Knowledge about the page:\n{knowledge}\n\n" if knowledge else ""
    msg = (f"{text_cfg['system']}\n\n{k}Return ONLY JSON: {{\"title\":\"\"}}\n"
           f"Think of the title for the next content campaign of this Facebook page: Thai, specific, at most 60 characters, no quotes.\n"
           f"Today: {today}\nObjective: {objective or 'not given, choose a useful topic for the page'}\nAudience: {audience or 'general'}\n"
           f"Titles already used (do not repeat or paraphrase them): {'; '.join(taken[-30:]) or 'none'}")
    r = relay.post(text_cfg["url"].rstrip("/") + "/api/chat", timeout=300, json={
        "model": pick_model(text_cfg), "stream": False, "format": "json", "messages": [{"role": "user", "content": msg}]})
    r.raise_for_status()
    t = str(json.loads(r.json()["message"]["content"]).get("title", "")).strip()[:80]
    if not t:
        raise ValueError("model returned no title")
    return t

STYLE_Q = ("Describe the visual style of this image for an image-generation prompt, in English, 3-5 short sentences: "
           "color palette, lighting, composition, mood, medium/technique. No brand names, no reading of text.")

def describe_image(text_cfg, data: bytes) -> str:
    import base64
    model = text_cfg.get("vision_model") or pick_model(text_cfg)   # blank: try the text model, many (gemma, qwen-vl, llava) read images
    r = relay.post(text_cfg["url"].rstrip("/") + "/api/chat", timeout=600, json={
        "model": model, "stream": False,
        "messages": [{"role": "user", "content": STYLE_Q, "images": [base64.b64encode(data).decode()]}]})
    if r.status_code >= 400:
        raise RuntimeError(f"model '{model}' could not read the image: {r.text[:200]} (set a vision model in Settings > Text AI, e.g. ollama pull qwen2.5vl:7b)")
    return r.json()["message"]["content"].strip()[:1500]

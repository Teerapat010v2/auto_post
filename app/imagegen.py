import base64
import httpx
from . import relay

MAX = 12 * 1024 * 1024

def generate(cfg: dict, prompt: str, size: str) -> bytes:
    """OpenAI-compatible images API. shortcut: one wire format; add providers when one is actually needed."""
    if not (cfg["base_url"] and cfg["model"]):
        raise RuntimeError("image API not configured (Settings > Image API)")
    h = {"Authorization": f"Bearer {cfg['key']}"} if cfg.get("key") else {}
    r = relay.post(cfg["base_url"].rstrip("/") + "/images/generations", headers=h, timeout=300,
                   json={"model": cfg["model"], "prompt": prompt, "size": size, "n": 1})
    r.raise_for_status()
    d = r.json()["data"][0]
    if d.get("b64_json"):
        data = base64.b64decode(d["b64_json"])
    elif d.get("url"):
        g = httpx.get(d["url"], timeout=120, follow_redirects=True)
        g.raise_for_status()
        data = g.content
    else:
        raise RuntimeError("image API returned neither b64_json nor url")
    if len(data) > MAX:
        raise RuntimeError("generated image too large")
    return data

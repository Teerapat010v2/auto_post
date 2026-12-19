import base64, math, os, shlex, shutil, subprocess, time
from pathlib import Path
import httpx
from . import relay

MAX = 12 * 1024 * 1024
PROVIDERS = ("openai", "gemini", "ideogram")      # shortcut: add a vendor = one function below + one name here; async/polling vendors (Flux, Replicate) are not covered

def ready(cfg: dict) -> bool:
    p = cfg.get("provider", "openai")
    return bool((cfg["base_url"] or p != "openai") and (cfg["model"] or p == "ideogram"))     # the vendors' own hosts are built in; Ideogram has one model

def _ok(r):
    if r.status_code >= 400:         # the vendor's own reason (bad key, blocked prompt, size not allowed...), not just "400 Bad Request"
        raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
    return r

def _download(url):
    return _ok(httpx.get(url, timeout=120, follow_redirects=True)).content

def _openai(cfg, prompt, size):
    """OpenAI-compatible: POST {base_url}/images/generations (OpenAI, Together, ComfyUI/SD servers with that API...)."""
    h = {"Authorization": f"Bearer {cfg['key']}"} if cfg.get("key") else {}
    r = _ok(relay.post(cfg["base_url"].rstrip("/") + "/images/generations", headers=h, timeout=300,
                       json={"model": cfg["model"], "prompt": prompt, "size": size, "n": 1}))
    d = r.json()["data"][0]
    if d.get("b64_json"):
        return base64.b64decode(d["b64_json"])
    if d.get("url"):
        return _download(d["url"])
    raise RuntimeError("image API returned neither b64_json nor url")

def _gemini(cfg, prompt, size):
    """Google Gemini 'interactions' API (per ai.google.dev docs, checked 2026-12): the answer is steps[].content[] with a base64 image."""
    w, h = (int(x) for x in size.split("x")); g = math.gcd(w, h)
    r = _ok(httpx.post((cfg["base_url"] or "https://generativelanguage.googleapis.com").rstrip("/") + "/v1beta/interactions", timeout=300,
                       headers={"x-goog-api-key": cfg.get("key") or "", "Api-Revision": "2026-05-20"},
                       json={"model": cfg["model"], "input": [{"type": "text", "text": prompt}],
                             "response_format": {"type": "image", "mime_type": "image/jpeg", "aspect_ratio": f"{w // g}:{h // g}"}}))
    for step in r.json().get("steps", []):
        for part in step.get("content", []) if step.get("type") == "model_output" else []:
            if part.get("type") == "image" and part.get("data"):
                return base64.b64decode(part["data"])
    raise RuntimeError("Gemini did not return an image (the prompt may have been blocked)")

def _ideogram(cfg, prompt, size):
    """Ideogram 3 (per developer.ideogram.ai v2 docs): multipart form, the answer is a short-lived image url."""
    r = _ok(httpx.post((cfg["base_url"] or "https://api.ideogram.ai").rstrip("/") + "/v2/image/generate/ideogram-3", timeout=300,
                       headers={"Api-Key": cfg.get("key") or ""}, files={"prompt": (None, prompt), "resolution": (None, size)}))
    url = (r.json().get("data") or [{}])[0].get("url")
    if not url:
        raise RuntimeError("Ideogram returned no image (its safety check blocked it): change the prompt")
    return _download(url)

CLI_PRESETS = {      # examples only: not run against the real tools yet. Codex needs --skip-git-repo-check outside a git folder; Gemini image tools come from the nanobanana extension
    "codex": "codex exec --skip-git-repo-check --sandbox workspace-write -",
    "gemini": 'gemini --approval-mode yolo -p "Do what the text above asks."',
    "custom": "",
}
CLI_LEAD = ("Create ONE image from the description below with your image generation tool (the $imagegen skill in Codex, the generate_image tool in Gemini). "
            "Save it as a PNG or JPG file in the current folder. Do nothing else.\n\nDescription:\n")

def run_cli(cfg: dict, prompt: str, default_out) -> bytes:
    """The prompt goes in on stdin, never into the command line: on Windows the tools are .cmd files and a quote or & in AI text could run something else."""
    cmd = cfg["command"].strip() or CLI_PRESETS.get(cfg["tool"], "")
    if not cmd:
        raise RuntimeError("no command set (Settings > Image > command line)")
    out = Path(os.path.expandvars(cfg["out"].strip())).expanduser() if cfg["out"].strip() else Path(default_out)
    out.mkdir(parents=True, exist_ok=True)
    argv = [a[1:-1] if len(a) > 1 and a[0] == a[-1] and a[0] in "\"'" else a for a in shlex.split(cmd, posix=os.name != "nt")]
    argv = [a.replace("{out}", str(out)) for a in argv]
    exe = shutil.which(argv[0])
    if not exe:
        raise RuntimeError(f"'{argv[0]}' not found on this PC: install it and sign in, or fix the command")
    start = time.time() - 1
    try:
        r = subprocess.run([exe, *argv[1:]], input=(CLI_LEAD + prompt).encode("utf-8"), cwd=out, capture_output=True, timeout=cfg["wait"])
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"the command did not finish in {cfg['wait']} s")      # shortcut: on Windows only the .cmd shell is killed, upgrade to a process-tree kill if it lingers
    dirs = [out] + ([Path(os.path.expandvars(cfg["watch"].strip())).expanduser()] if cfg["watch"].strip() else [])
    new = [f for d in dirs if d.is_dir() for f in d.rglob("*") if f.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") and f.is_file() and f.stat().st_mtime >= start]
    if not new:
        tail = ((r.stderr or b"") + (r.stdout or b""))[-300:].decode("utf-8", "replace").strip()
        raise RuntimeError(f"no new image in {out} (exit code {r.returncode}): {tail}")
    return max(new, key=lambda f: f.stat().st_mtime).read_bytes()

def models(cfg: dict) -> list:
    """Image models this Google key can see. Seeing one is not the same as having free quota for it: a 429 'limit: 0' still means billing."""
    r = _ok(httpx.get((cfg["base_url"] or "https://generativelanguage.googleapis.com").rstrip("/") + "/v1beta/models?pageSize=200",
                      headers={"x-goog-api-key": cfg.get("key") or ""}, timeout=30))      # shortcut: first 200 models only, upgrade when Google lists more
    return sorted(n for n in (m["name"].removeprefix("models/") for m in r.json().get("models", [])) if "image" in n and "imagen" not in n)     # Imagen models use another endpoint (:predict) this app does not call

def generate(cfg: dict, prompt: str, size: str) -> bytes:
    if not ready(cfg):
        raise RuntimeError("image API not configured (Settings > Image API)")
    data = {"gemini": _gemini, "ideogram": _ideogram}.get(cfg.get("provider", "openai"), _openai)(cfg, prompt, size)
    if len(data) > MAX:
        raise RuntimeError("generated image too large")
    return data

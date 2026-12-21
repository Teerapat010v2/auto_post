import base64, math, os, shlex, shutil, subprocess, tempfile, time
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

CLI_PRESETS = {      # examples: Antigravity was confirmed by the user on their PC; Codex and Gemini were not. Codex needs --skip-git-repo-check outside a git folder
    "codex": "codex exec --skip-git-repo-check --sandbox workspace-write -",
    "gemini": 'gemini --approval-mode yolo -p "Do what the text above asks."',
    "antigravity": 'agy -p "{prompt}" --print-timeout 10m',
    "custom": "",
}
CLI_LEAD = "Create ONE image from the description below with your image generation tool. Save it as a PNG or JPG file in the current folder. Do nothing else.\n\nDescription:\n"
CLI_LEADS = {      # Codex: the community codex-image skill names the built-in tool directly; naming the $imagegen skill sent Codex to its paid API fallback
    "codex": "Use the built-in image_gen tool to generate ONE image from the description below. Copy the generated image into the current folder as image.png. Do nothing else.\n\nDescription:\n",
}

def _kill(p):
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)      # the whole tree: the tool starts helpers of its own
    else:
        p.kill()

def run_cli(cfg: dict, prompt: str, default_out) -> bytes:
    """The prompt reaches the tool on stdin, or in place of {prompt} in the command. {prompt} is only allowed for a real program (.exe): a .cmd file is run by cmd.exe,
    where a quote or & in AI text could run something else."""
    cmd = cfg["command"].strip() or CLI_PRESETS.get(cfg["tool"], "")
    if not cmd:
        raise RuntimeError("no command set (Settings > Image > command line)")
    out = Path(os.path.expandvars(cfg["out"].strip())).expanduser() if cfg["out"].strip() else Path(default_out)
    out.mkdir(parents=True, exist_ok=True)
    argv = [a[1:-1] if len(a) > 1 and a[0] == a[-1] and a[0] in "\"'" else a for a in shlex.split(cmd, posix=os.name != "nt")]
    argv = [a.replace("{out}", str(out)) for a in argv]
    text = CLI_LEADS.get(cfg["tool"], CLI_LEAD) + prompt
    arg_mode = any("{prompt}" in a for a in argv)
    if arg_mode:
        argv = [a.replace("{prompt}", text) for a in argv]
    exe = shutil.which(argv[0])
    if not exe:
        raise RuntimeError(f"'{argv[0]}' not found on this PC: install it and sign in, or fix the command")
    if arg_mode and exe.lower().endswith((".cmd", ".bat")):
        raise RuntimeError(f"'{argv[0]}' is a .cmd file: the prompt cannot be put in the command safely. Remove {{prompt}} from the command so it is sent on stdin")
    if sum(len(a) + 1 for a in argv) > 30000:
        raise RuntimeError("the prompt is too long for a command line: use a command without {prompt} so it is sent on stdin")
    start = time.time() - 1
    with tempfile.TemporaryFile() as log:      # a file, not a pipe: a helper that outlives the tool cannot keep us waiting for the pipe to close
        p = subprocess.Popen([exe, *argv[1:]], cwd=out, stdin=subprocess.DEVNULL if arg_mode else subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT)
        if not arg_mode:
            try:
                p.stdin.write(text.encode("utf-8")); p.stdin.close()
            except OSError:
                pass      # the tool quit before reading it all: its output below says why
        try:
            code, late = p.wait(timeout=cfg["wait"]), False
        except subprocess.TimeoutExpired:
            _kill(p); code, late = None, True
        log.seek(0)
        tail = log.read()[-300:].decode("utf-8", "replace").strip()
    dirs = [out] + ([Path(os.path.expandvars(cfg["watch"].strip())).expanduser()] if cfg["watch"].strip() else [])
    new = [f for d in dirs if d.is_dir() for f in d.rglob("*") if f.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") and f.is_file() and f.stat().st_mtime >= start]
    if not new:      # an image that arrived before a hang still counts: only an empty folder is a failure
        raise RuntimeError(f"the command did not finish in {cfg['wait']} s and saved no image in {out}: {tail}" if late else f"no new image in {out} (exit code {code}): {tail}")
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

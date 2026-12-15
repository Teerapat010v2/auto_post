"""AI relay: a web host that cannot reach the AI machine hands each AI call to a worker running there.
The worker connects OUT to this server (token auth), so no port is opened on the AI machine."""
import hmac, ipaddress, os, queue, threading, time, uuid
from urllib.parse import urlparse
import httpx

_q: "queue.Queue[dict]" = queue.Queue()
_wait: dict[str, list] = {}
_seen = [0.0]
_taken: set[str] = set()

def token_ok(t: str) -> bool:
    want = os.environ.get("RELAY_TOKEN", "")
    return bool(want) and hmac.compare_digest(t or "", want)

def connected() -> bool:
    return time.time() - _seen[0] < 30

def _on_ai_machine(url) -> bool:
    """Only loopback/LAN targets need the worker; a public API (OpenAI, ...) is reachable from here and the worker refuses it."""
    h = urlparse(url).hostname or ""
    try:
        return ipaddress.ip_address(h).is_private
    except ValueError:
        return h == "localhost"

def post(url, json, headers=None, timeout=300) -> httpx.Response:
    """Same as httpx.post, but goes through the worker while one is connected."""
    if not connected() or not _on_ai_machine(url):
        return httpx.post(url, json=json, headers=headers, timeout=timeout)
    jid, ev = uuid.uuid4().hex, threading.Event()
    _wait[jid] = [ev, None]
    _q.put({"id": jid, "url": url, "json": json, "headers": headers or {}, "timeout": timeout})
    t0 = time.time()
    while not ev.wait(5):
        gone = jid not in _taken and time.time() - _seen[0] > 45      # worker left before taking the job
        if gone or time.time() - t0 > timeout + 15:
            _wait.pop(jid, None); _taken.discard(jid)
            raise RuntimeError("AI machine did not answer (is the page open there and Ollama running?)")
    _taken.discard(jid)
    r = _wait.pop(jid)[1]
    return httpx.Response(r["status"], content=r["text"].encode(), request=httpx.Request("POST", url))

def next_job(wait=20):
    _seen[0] = time.time()
    try:
        job = _q.get(timeout=wait)
        _taken.add(job["id"])
        return job
    except queue.Empty:
        return None
    finally:
        _seen[0] = time.time()

def finish(jid: str, status: int, text: str) -> bool:
    w = _wait.get(jid)
    if not w:
        return False
    w[1] = {"status": status, "text": text}
    w[0].set()
    return True

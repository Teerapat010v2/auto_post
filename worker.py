"""Run on the AI machine:  SITE=https://your-site RELAY_TOKEN=... python worker.py
Takes AI calls queued by the web server, runs them against the local Ollama / image server, sends the answer back.
Only talks to hosts in ALLOW (default: this machine) and only to the two AI endpoints."""
import os, sys, time
from urllib.parse import urlparse
import httpx

SITE = os.environ["SITE"].rstrip("/")
H = {"x-relay-token": os.environ["RELAY_TOKEN"]}
ALLOW = {h.strip() for h in os.environ.get("ALLOW", "127.0.0.1,localhost").split(",")}
PATHS = ("/api/chat", "/images/generations")

def allowed(url: str) -> bool:
    u = urlparse(url)
    return u.scheme in ("http", "https") and u.hostname in ALLOW and u.path.endswith(PATHS)

def run(job):
    if not allowed(job["url"]):
        return 403, "worker refused this URL"
    try:
        r = httpx.post(job["url"], json=job["json"], headers=job["headers"], timeout=job["timeout"])
        return r.status_code, r.text
    except Exception as e:
        return 502, f"worker: {e}"

def main():
    print("worker up ->", SITE, flush=True)
    with httpx.Client(headers=H, timeout=40) as c:
        while True:
            try:
                r = c.get(SITE + "/api/relay/next")
                if r.status_code == 401:
                    sys.exit("bad RELAY_TOKEN")
                if r.status_code != 200:
                    time.sleep(1); continue
                job = r.json()
                st, text = run(job)
                c.post(SITE + f"/api/relay/result/{job['id']}", json={"status": st, "text": text})
                print("done", job["url"], st, flush=True)
            except Exception as e:
                print("retry:", e, flush=True); time.sleep(5)

if __name__ == "__main__":
    main()

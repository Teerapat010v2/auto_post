import os
import httpx

GRAPH = "https://graph.facebook.com/v21.0"   # shortcut: pinned version; check Meta docs for current version/permissions before going live

def creds():
    """Page id + token from Settings > Facebook, falling back to the FB_PAGE_ID / FB_PAGE_TOKEN env vars."""
    from . import db, settings as cfg
    f = cfg.load(db.conn(), with_key=True)["facebook"]
    page, token = f["page_id"] or os.environ.get("FB_PAGE_ID", ""), f["key"] or os.environ.get("FB_PAGE_TOKEN", "")
    if not (page and token):
        raise RuntimeError("Facebook Page not linked (Settings > Facebook)")
    return page, token

def _err(r, token):
    try:
        m = r.json()["error"]["message"]
    except Exception:
        m = f"HTTP {r.status_code}"
    return m.replace(token, "***")

def check(page, token):
    """Returns the Page name if the id + token work."""
    r = httpx.get(f"{GRAPH}/{page}", params={"fields": "name", "access_token": token}, timeout=20)
    if r.status_code != 200:
        raise RuntimeError(_err(r, token))
    return r.json().get("name", page)

def publish_photo(image_path, caption):
    page, token = creds()
    with open(image_path, "rb") as f:
        r = httpx.post(f"{GRAPH}/{page}/photos", timeout=120,
                       data={"message": caption, "access_token": token}, files={"source": f})
    if r.status_code >= 400:
        raise RuntimeError(_err(r, token))      # Meta's own reason (expired token, missing permission...), token scrubbed
    return r.json()["id"]

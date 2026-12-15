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
    """Returns the Page name if this is the Page's own access token. Posting as a Page needs that exact token:
    a User token (or another Page's) can still read the Page, so a plain GET would pass and the first post would fail."""
    r = httpx.get(f"{GRAPH}/me", params={"fields": "id,name", "access_token": token}, timeout=20)
    if r.status_code != 200:
        raise RuntimeError(_err(r, token))
    me = r.json()
    if me.get("id") != page:
        pages = ""
        try:   # only a User token can list the Pages it manages
            a = httpx.get(f"{GRAPH}/me/accounts", params={"fields": "id,name", "access_token": token}, timeout=20)
            if a.status_code == 200 and a.json().get("data"):
                pages = " เพจที่ token นี้ดูแล: " + ", ".join(f"{x['name']} ({x['id']})" for x in a.json()["data"][:10]) + "."
        except Exception:
            pass
        raise RuntimeError(f"token นี้เป็นของ “{me.get('name')}” (ID {me.get('id')}) ไม่ใช่ Page access token ของเพจ ID {page}.{pages} "
                           "ต้องใช้ Page access token ของเพจนั้น (Graph API Explorer: เลือกเพจในช่อง User or Page แล้วกด Generate Access Token) และ Page ID ต้องเป็นของเพจ ไม่ใช่โปรไฟล์ส่วนตัว")
    return me.get("name", page)

def publish_photo(image_path, caption):
    page, token = creds()
    with open(image_path, "rb") as f:
        r = httpx.post(f"{GRAPH}/{page}/photos", timeout=120,
                       data={"message": caption, "access_token": token}, files={"source": f})
    if r.status_code >= 400:
        raise RuntimeError(_err(r, token))      # Meta's own reason (expired token, missing permission...), token scrubbed
    return r.json()["id"]

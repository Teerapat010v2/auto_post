import os
import httpx

GRAPH = os.environ.get("FB_GRAPH_URL", "https://graph.facebook.com/v21.0")   # env override: tests / proxies; shortcut: pinned version; check Meta docs for current version/permissions before going live

def pages():
    """Linked Pages with tokens (Settings > Facebook); the FB_PAGE_ID / FB_PAGE_TOKEN env pair counts as one when none are saved."""
    from . import db, settings as cfg
    ps = [x for x in cfg.load(db.conn(), with_key=True)["facebook"] if x["page_id"] and x["key"]]
    if not ps and os.environ.get("FB_PAGE_ID") and os.environ.get("FB_PAGE_TOKEN"):
        ps = [{"page_id": os.environ["FB_PAGE_ID"], "key": os.environ["FB_PAGE_TOKEN"], "name": ""}]
    return ps

def pick(page_id=""):
    """(page id, token) for the Page a post chose. With one Page linked no choice is needed; with several, guessing would post to the wrong Page."""
    ps = pages()
    if page_id:
        x = next((x for x in ps if x["page_id"] == page_id), None)
        if not x:
            raise RuntimeError("เพจที่เลือกไว้ไม่ได้เชื่อมต่ออยู่แล้ว ไปเลือกเพจใหม่ที่ขั้นตอน 4")
    elif len(ps) == 1:
        x = ps[0]
    else:
        raise RuntimeError("Facebook Page not linked (Settings > Facebook)" if not ps else "มีหลายเพจ เลือกเพจที่จะโพสต์ก่อน (ขั้นตอน 4)")
    return x["page_id"], x["key"]

def _err(r, *secrets):
    try:
        m = r.json()["error"]["message"]
    except Exception:
        m = f"HTTP {r.status_code}"
    for s in secrets:
        if s:
            m = m.replace(s, "***")
    return m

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

def exchange(app_id, app_secret, user_token, page_id):
    """Short-lived User token -> long-lived User token -> the Page's own token, which does not expire. The app secret is used once, never stored."""
    sec = (app_secret, user_token)
    r = httpx.get(f"{GRAPH}/oauth/access_token", timeout=20, params={"grant_type": "fb_exchange_token", "client_id": app_id,
                  "client_secret": app_secret, "fb_exchange_token": user_token})
    if r.status_code != 200:
        raise RuntimeError(_err(r, *sec))
    long_user = r.json()["access_token"]
    a = httpx.get(f"{GRAPH}/me/accounts", timeout=20, params={"fields": "id,name,access_token", "limit": 100, "access_token": long_user})
    if a.status_code != 200:
        raise RuntimeError(_err(a, *sec, long_user))
    pages = a.json().get("data", [])
    pick = [x for x in pages if x["id"] == page_id] if page_id else (pages if len(pages) == 1 else [])
    if not pick:
        names = ", ".join(f"{x['name']} ({x['id']})" for x in pages[:10]) or "ไม่พบเพจ (ตรวจว่าติ๊กสิทธิ์ pages_show_list และบัญชีนี้เป็นแอดมินของเพจ)"
        raise RuntimeError(f"ไม่พบเพจ ID {page_id or '(ว่าง)'} ในบัญชีนี้ เพจที่ดูแล: {names}")
    page = pick[0]
    out = {"page_id": page["id"], "name": page["name"], "token": page["access_token"], "never_expires": None, "valid": None, "scopes": []}
    try:        # proof from Meta that the saved token does not expire (expires_at 0)
        d = httpx.get(f"{GRAPH}/debug_token", timeout=20, params={"input_token": out["token"], "access_token": f"{app_id}|{app_secret}"})
        if d.status_code == 200:
            d = d.json()["data"]
            out.update(never_expires=d.get("expires_at", 1) == 0, valid=d.get("is_valid"), scopes=d.get("scopes", []))
    except Exception:
        pass
    return out

def publish_photo(image_path, caption, page_id=""):
    page, token = pick(page_id)
    with open(image_path, "rb") as f:
        r = httpx.post(f"{GRAPH}/{page}/photos", timeout=120,
                       data={"message": caption, "access_token": token}, files={"source": f})
    if r.status_code >= 400:
        raise RuntimeError(_err(r, token))      # Meta's own reason (expired token, missing permission...), token scrubbed
    return r.json()["id"]

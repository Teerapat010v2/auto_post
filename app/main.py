import io, os, time
from pathlib import Path
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import Depends, FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from itsdangerous import BadSignature, URLSafeTimedSerializer
from PIL import Image
from pydantic import BaseModel

from . import db, facebook, gemma, imagegen, settings as cfg
from .setup import bootstrap, create_user

app = FastAPI()
bootstrap()
ph = PasswordHasher()
SESSION_AGE = 8 * 3600
MAX_IMG = 8 * 1024 * 1024
FORMATS = {"PNG": "png", "JPEG": "jpg", "WEBP": "webp"}
MAX_FAILS, LOCK_SECS = 5, 900

def signer():
    return URLSafeTimedSerializer(os.environ["APP_SECRET"])

@app.middleware("http")
async def same_origin(request: Request, call_next):
    # CSRF: cookie is SameSite=Strict; also refuse cross-origin writes.
    o = request.headers.get("origin")
    if request.method not in ("GET", "HEAD") and o and o.split("://", 1)[-1] != request.headers.get("host"):
        return Response("bad origin", status_code=403)
    return await call_next(request)

def me(request: Request):
    try:
        uid = signer().loads(request.cookies.get("s", ""), max_age=SESSION_AGE)
    except BadSignature:
        raise HTTPException(401)
    c = db.conn()
    u = c.execute("SELECT id,username,role FROM users WHERE id=?", (uid,)).fetchone()
    if not u:
        raise HTTPException(401)
    return dict(u)

def admin(u=Depends(me)):
    if u["role"] != "admin":
        raise HTTPException(403)
    return u

class Login(BaseModel):
    username: str
    password: str

@app.post("/api/login")
def login(b: Login, response: Response):
    c = db.conn()
    u = c.execute("SELECT * FROM users WHERE username=?", (b.username,)).fetchone()
    if u and u["locked_until"] > time.time():
        raise HTTPException(429, "locked, try later")
    try:
        if not u:
            raise VerificationError()
        ph.verify(u["pw_hash"], b.password)
    except VerificationError:
        if u:
            fails = u["fails"] + 1
            c.execute("UPDATE users SET fails=?, locked_until=? WHERE id=?",
                      (0 if fails >= MAX_FAILS else fails, time.time() + LOCK_SECS if fails >= MAX_FAILS else 0, u["id"]))
            db.audit(c, u["id"], "login_fail")
            c.commit()
        raise HTTPException(401, "bad credentials")
    c.execute("UPDATE users SET fails=0 WHERE id=?", (u["id"],))
    db.audit(c, u["id"], "login")
    c.commit()
    response.set_cookie("s", signer().dumps(u["id"]), max_age=SESSION_AGE, httponly=True,
                        samesite="strict", secure=os.environ.get("COOKIE_SECURE") == "1")
    return {"role": u["role"]}

@app.post("/api/logout")
def logout(response: Response):
    response.delete_cookie("s")
    return {}

class NewUser(BaseModel):
    username: str
    password: str

@app.post("/api/users")
def add_user(b: NewUser, a=Depends(admin)):
    if len(b.password) < 10:
        raise HTTPException(400, "password too short")
    create_user(b.username, b.password, "user")
    return {}

# ---- campaigns ----
class NewCampaign(BaseModel):
    title: str
    objective: str = ""
    audience: str = ""
    posts: int = 7
    style_id: str = ""

def own_campaign(c, cid, u):
    row = c.execute("SELECT * FROM campaigns WHERE id=?", (cid,)).fetchone()
    if not row or (u["role"] != "admin" and row["owner_id"] != u["id"]):
        raise HTTPException(404)
    return row

def style_of(conf, camp):
    return next((x for x in conf["styles"] if x["id"] == camp["style_id"]), None)

def post_md(c, camp, p):
    conf = cfg.load(c)
    st = style_of(conf, camp) or {"name": "", "suffix": "", "negative": "", "size": conf["image"]["size"]}
    return cfg.render_md(conf["md_template"], campaign_id=camp["id"], post_id=f"POST-{p['n']:02d}", objective=camp["objective"],
                         audience=camp["audience"], style=st["name"], image_prompt=full_prompt(p, st), size=st["size"],
                         negative=st["negative"], caption=p["caption"], hashtags=p["hashtags"], status=p["status"], topic=p["topic"])

def full_prompt(p, st):
    return f"{p['image_prompt']}. {st['suffix']}".strip(". ") if st and st["suffix"] else p["image_prompt"]

@app.post("/api/campaigns")
def new_campaign(b: NewCampaign, u=Depends(me)):
    if not 1 <= b.posts <= 31:
        raise HTTPException(400, "posts must be 1-31")
    c = db.conn()
    conf = cfg.load(c)
    st = next((x for x in conf["styles"] if x["id"] == b.style_id), None)
    know = "\n\n".join(f"## {k['title']}\n{k['body']}" for k in conf["knowledge"] if k["on"])
    try:
        items = gemma.generate_posts(b.title, b.objective, b.audience, b.posts, conf["text"], know,
                                     f"{st['name']}: {st['suffix']}" if st else "")
    except Exception as e:
        raise HTTPException(502, f"AI failed: {e}")
    year = time.strftime("%Y")
    n = c.execute("SELECT COUNT(*) FROM campaigns WHERE id LIKE ?", (f"CAM-{year}-%",)).fetchone()[0] + 1
    cid = f"CAM-{year}-{n:04d}"
    c.execute("INSERT INTO campaigns(id,title,objective,audience,style_id,owner_id) VALUES(?,?,?,?,?,?)",
              (cid, b.title, b.objective, b.audience, st["id"] if st else "", u["id"]))
    for i, p in enumerate(items, 1):
        c.execute("INSERT INTO posts(campaign_id,n,topic,image_prompt,caption,hashtags,status) VALUES(?,?,?,?,?,?,'WAITING_FOR_IMAGE')",
                  (cid, i, p["topic"], p["image_prompt"], p["caption"], p["hashtags"]))
    db.audit(c, u["id"], "campaign_create", cid)
    c.commit()
    return {"id": cid}

@app.get("/api/campaigns")
def list_campaigns(u=Depends(me)):
    c = db.conn()
    q = "SELECT * FROM campaigns" + ("" if u["role"] == "admin" else " WHERE owner_id=%d" % u["id"])
    return [dict(r) for r in c.execute(q + " ORDER BY id DESC")]

@app.get("/api/campaigns/{cid}")
def get_campaign(cid: str, u=Depends(me)):
    c = db.conn()
    camp = own_campaign(c, cid, u)
    posts = [dict(r) for r in c.execute("SELECT * FROM posts WHERE campaign_id=? ORDER BY n", (cid,))]
    for p in posts:
        p.pop("image_path")
    return {**dict(camp), "posts": posts}

def get_post(c, cid, n, u):
    camp = own_campaign(c, cid, u)
    p = c.execute("SELECT * FROM posts WHERE campaign_id=? AND n=?", (cid, n)).fetchone()
    if not p:
        raise HTTPException(404)
    return camp, p

@app.get("/api/campaigns/{cid}/posts/{n}/md")
def download_md(cid: str, n: int, u=Depends(me)):
    c = db.conn()
    camp, p = get_post(c, cid, n, u)
    return PlainTextResponse(post_md(c, camp, p), headers={"Content-Disposition": f'attachment; filename="{cid}-POST-{n:02d}.md"'})

@app.get("/api/campaigns/{cid}/posts/{n}/image")
def get_image(cid: str, n: int, u=Depends(me)):
    _, p = get_post(db.conn(), cid, n, u)
    if not p["image_path"]:
        raise HTTPException(404)
    return FileResponse(p["image_path"])

LOCKED = ("PUBLISHING", "PUBLISHED")

def reset(c, p, **fields):
    """Any content change voids approval and bumps the version."""
    if p["status"] in LOCKED:
        raise HTTPException(409, "post already publishing/published")
    sets = {**fields, "version": p["version"] + 1, "approved_version": None, "approved_by": None, "error": None}
    img = fields.get("image_path", p["image_path"])
    sets["status"] = "IMAGE_UPLOADED" if img else "WAITING_FOR_IMAGE"
    c.execute(f"UPDATE posts SET {','.join(k + '=?' for k in sets)} WHERE id=?", (*sets.values(), p["id"]))

class Edit(BaseModel):
    caption: str | None = None
    hashtags: str | None = None
    image_prompt: str | None = None

@app.patch("/api/campaigns/{cid}/posts/{n}")
def edit_post(cid: str, n: int, b: Edit, u=Depends(me)):
    c = db.conn()
    _, p = get_post(c, cid, n, u)
    f = {k: v for k, v in b.model_dump().items() if v is not None}
    if "image_prompt" in f:   # prompt is not posted content: no approval reset
        c.execute("UPDATE posts SET image_prompt=? WHERE id=?", (f.pop("image_prompt")[:2000], p["id"]))
    if f:
        reset(c, p, **f)
    db.audit(c, u["id"], "edit", f"{cid}/{n}")
    c.commit()
    return {}

def store_image(c, cid, n, p, data, u):
    if len(data) > MAX_IMG:
        raise HTTPException(413, "image too large")
    try:
        img = Image.open(io.BytesIO(data))
        img.verify()  # real content check, not the client's MIME/filename
    except Exception:
        raise HTTPException(400, "not an image")
    ext = FORMATS.get(img.format)
    if not ext:
        raise HTTPException(400, "PNG/JPG/WEBP only")
    d = db.DATA / "uploads" / cid
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"POST-{n:02d}-v{p['version'] + 1}.{ext}"  # server-chosen name: no path traversal
    path.write_bytes(data)
    reset(c, p, image_path=str(path))
    db.audit(c, u["id"], "image", f"{cid}/{n}")
    c.commit()

@app.post("/api/campaigns/{cid}/posts/{n}/image")
async def upload_image(cid: str, n: int, file: UploadFile = File(...), u=Depends(me)):
    data = await file.read(MAX_IMG + 1)
    c = db.conn()
    _, p = get_post(c, cid, n, u)
    store_image(c, cid, n, p, data, u)
    return {}

@app.post("/api/campaigns/{cid}/posts/{n}/generate-image")
def generate_image(cid: str, n: int, u=Depends(me)):
    c = db.conn()
    camp, p = get_post(c, cid, n, u)
    conf = cfg.load(c, with_key=True)
    st = style_of(conf, camp)
    try:
        data = imagegen.generate(conf["image"], full_prompt(p, st), st["size"] if st else conf["image"]["size"])
    except Exception as e:
        raise HTTPException(502, f"image AI failed: {e}")
    store_image(c, cid, n, p, data, u)
    return {}

# ---- approval ----
@app.post("/api/campaigns/{cid}/posts/{n}/submit")
def submit(cid: str, n: int, u=Depends(me)):
    c = db.conn()
    _, p = get_post(c, cid, n, u)
    if p["status"] not in ("IMAGE_UPLOADED", "REJECTED", "FAILED") or not p["image_path"] or not p["caption"]:
        raise HTTPException(409, "needs image and caption first")
    c.execute("UPDATE posts SET status='PENDING_APPROVAL' WHERE id=?", (p["id"],))
    db.audit(c, u["id"], "submit", f"{cid}/{n}")
    c.commit()
    return {}

@app.post("/api/campaigns/{cid}/posts/{n}/approve")
def approve(cid: str, n: int, u=Depends(admin)):
    c = db.conn()
    _, p = get_post(c, cid, n, u)
    cur = c.execute("UPDATE posts SET status='APPROVED', approved_version=version, approved_by=? WHERE id=? AND status='PENDING_APPROVAL'",
                    (u["id"], p["id"]))
    if not cur.rowcount:
        raise HTTPException(409, "not pending approval")
    db.audit(c, u["id"], "approve", f"{cid}/{n} v{p['version']}")
    c.commit()
    return {}

@app.post("/api/campaigns/{cid}/posts/{n}/reject")
def reject(cid: str, n: int, u=Depends(admin)):
    c = db.conn()
    _, p = get_post(c, cid, n, u)
    cur = c.execute("UPDATE posts SET status='REJECTED' WHERE id=? AND status='PENDING_APPROVAL'", (p["id"],))
    if not cur.rowcount:
        raise HTTPException(409, "not pending approval")
    db.audit(c, u["id"], "reject", f"{cid}/{n}")
    c.commit()
    return {}

@app.post("/api/campaigns/{cid}/posts/{n}/publish")
def publish(cid: str, n: int, u=Depends(admin)):
    c = db.conn()
    _, p = get_post(c, cid, n, u)
    # atomic claim: only an APPROVED, unchanged version can start publishing; double click -> 409
    cur = c.execute("UPDATE posts SET status='PUBLISHING' WHERE id=? AND status='APPROVED' AND approved_version=version", (p["id"],))
    c.commit()
    if not cur.rowcount:
        raise HTTPException(409, "not approved")
    try:
        fid = facebook.publish_photo(p["image_path"], f"{p['caption']}\n\n{p['hashtags']}")
    except Exception as e:
        # no auto-retry: Facebook may have posted despite the error; admin must check the Page first
        c.execute("UPDATE posts SET status='FAILED', error=? WHERE id=?", (str(e)[:500], p["id"]))
        db.audit(c, u["id"], "publish_fail", f"{cid}/{n}")
        c.commit()
        raise HTTPException(502, "publish failed; check the Page before retrying")
    c.execute("UPDATE posts SET status='PUBLISHED', fb_post_id=? WHERE id=?", (fid, p["id"]))
    db.audit(c, u["id"], "publish", f"{cid}/{n} {fid}")
    c.commit()
    return {"fb_post_id": fid}

# ---- settings ----
@app.get("/api/config")
def config(u=Depends(me)):
    conf = cfg.load(db.conn())
    return {"role": u["role"], "username": u["username"], "styles": [{"id": x["id"], "name": x["name"]} for x in conf["styles"]],
            "image_ready": bool(conf["image"]["base_url"] and conf["image"]["model"])}

@app.get("/api/settings")
def get_settings(a=Depends(admin)):
    return cfg.load(db.conn())

@app.put("/api/settings")
def put_settings(b: cfg.Settings, a=Depends(admin)):
    c = db.conn()
    cfg.save(c, b)
    db.audit(c, a["id"], "settings")
    c.commit()
    return {}

app.mount("/", StaticFiles(directory=Path(__file__).parent.parent / "static", html=True), name="static")

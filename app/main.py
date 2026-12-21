import io, json, os, queue, re, shutil, sqlite3, threading, time
import httpx
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from itsdangerous import BadSignature, URLSafeTimedSerializer
from PIL import Image
from pydantic import BaseModel, Field

from . import backup, db, facebook, storage, update, gemma, imagegen, relay, settings as cfg
from .setup import bootstrap, create_user

@asynccontextmanager
async def lifespan(_):
    recover_stuck()
    db.conn().execute("UPDATE auto_campaigns SET status='pending' WHERE status='running'").connection.commit()   # killed mid-run: try again
    if os.environ.get("SCHEDULER", "1") == "1":
        threading.Thread(target=scheduler_loop, daemon=True).start()
    if backup.enabled():
        threading.Thread(target=backup.loop, daemon=True).start()
    yield
    backup.push()      # deploy/shutdown: send the last changes before the disk goes away

app = FastAPI(lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=1000)
backup.restore()      # fresh disk + cloud copy -> get the data back before the first admin is created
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

PROXY_HEADERS = ("x-forwarded-for", "x-forwarded-host", "x-real-ip", "forwarded", "via", "cf-connecting-ip", "cf-ray", "true-client-ip")

def local_mode() -> bool:
    """The installed app on this PC (start.cmd), not a hosted copy. Running a command on the machine is only allowed here."""
    return os.environ.get("LOCAL_AUTOLOGIN", "1" if os.environ.get("AIC_LAUNCHER") else "0") == "1"

def autologin_ok(request: Request) -> bool:
    """This PC only: loopback client + loopback Host + no proxy/tunnel headers. A tunnel (cloudflared, ngrok) also connects from 127.0.0.1,
    so the Host and proxy-header checks are what keep the open internet out. Default on when started with start.cmd; LOCAL_AUTOLOGIN=0 turns it off."""
    if not local_mode():
        return False
    h = request.headers.get("host") or ""
    host = h[:h.index("]") + 1] if h.startswith("[") and "]" in h else h.split(":")[0]
    return (request.client is not None and request.client.host in ("127.0.0.1", "::1") and host in ("127.0.0.1", "localhost", "[::1]")
            and not any(h in request.headers for h in PROXY_HEADERS))

def me(request: Request):
    try:
        uid = signer().loads(request.cookies.get("s", ""), max_age=SESSION_AGE)
    except BadSignature:
        if autologin_ok(request):
            r = db.conn().execute("SELECT id,username,role FROM users WHERE role='admin' ORDER BY id LIMIT 1").fetchone()
            if r:
                request.state.auto = True       # signed in by being on this PC, not by a session cookie (cookies ignore ports, so stale ones exist)
                return dict(r)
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
    note: str = Field("", max_length=5000)       # what the images should look like, in a sentence
    assets: list[int] = Field([], max_length=50)

def own_campaign(c, cid, u):
    row = c.execute("SELECT * FROM campaigns WHERE id=?", (cid,)).fetchone()
    if not row or (u["role"] != "admin" and row["owner_id"] != u["id"]):
        raise HTTPException(404)
    return row

def style_of(conf, camp):
    return next((x for x in conf["styles"] if x["id"] == camp["style_id"]), None)

def refs_text(c, style_id=""):
    rows = c.execute("SELECT name,description FROM examples WHERE on_=1 AND description!='' AND (style_id='' OR style_id=?)", (style_id,))
    return "\n".join(f"- {r['name']}: {r['description']}" for r in rows)

def post_md(c, camp, p):
    conf = cfg.load(c)
    st = style_of(conf, camp) or {"name": "", "suffix": "", "negative": "", "size": conf["image"]["size"]}
    return cfg.render_md(conf["md_template"], campaign_id=camp["id"], post_id=f"POST-{p['n']:02d}", objective=camp["objective"],
                         audience=camp["audience"], style=st["name"], image_prompt=full_prompt(p, st, conf["poster"], extra_of(c, camp)), size=st["size"], references=refs_text(c, camp["style_id"]),
                         negative=st["negative"], caption=p["caption"], hashtags=p["hashtags"], status=p["status"], topic=p["topic"])

SCENE_RULES = (". Square 1:1 photo. Absolutely no text, letters, numbers, logos, signs or watermarks anywhere in the image. "
               "Keep the main subjects in the middle band; leave the top third and the bottom quarter calm and uncluttered (space for overlay text).")

KINDS = {"logo": "Logo", "person": "Person", "outfit": "Outfit", "other": "Item"}

def visual_text(note, assets):
    out = [f"Client's visual direction: {note.strip()}"] if note.strip() else []
    out += [f"{KINDS.get(a['kind'], 'Item')} to show: {a['name']}" + (f" - {a['description']}" if a["description"] else "") for a in assets]
    return "\n".join(out)

def extra_of(c, camp):
    ids = [int(x) for x in (camp["asset_ids"] or "").split(",") if x]
    rows = [r for i in ids if (r := c.execute("SELECT * FROM assets WHERE id=?", (i,)).fetchone())]
    return visual_text(camp["note"] or "", [r for r in rows if r["kind"] != "logo"])   # a logo is drawn by the page, not by the image AI

def full_prompt(p, st, poster=None, extra=""):
    base = f"{p['image_prompt']}. {st['suffix']}".strip(". ") if st and st["suffix"] else p["image_prompt"]
    if extra:
        base += ". " + extra.replace("\n", ". ")
    if not (poster and poster["on"]):
        return base
    q = lambda s: '"' + s.replace('"', "'") + '"'
    out = [base, f"POSTER LAYOUT: {poster['layout']}"]
    if poster["colors"]:
        out.append(f"COLORS: {poster['colors']}")
    if poster["brand"]:
        out.append(f"LOGO TAB TEXT (top center): {q(poster['brand'])}")
    out.append("PRINT THIS THAI TEXT ON THE POSTER, spelled exactly, character for character (do not print the * marks; the part between them is highlighted in the accent color):")
    for label, val in (("Headline", p["headline"]), ("Subheadline", p["subline"])):
        if val.strip():
            out.append(f"- {label}: {q(val.strip())}")
    pts = [x.strip() for x in p["points"].splitlines() if x.strip()]
    if pts:
        out.append("- Four feature points, each with a check icon: " + "; ".join(f"{i}. {q(x)}" for i, x in enumerate(pts, 1)))
    if p["offer"].strip():
        out.append(f"- Offer banner: {q(p['offer'].strip())}")
    foot = [x.strip() for x in poster["footer"].splitlines() if x.strip()]
    if foot:
        out.append("- Footer band, one line each, exactly as written: " + " / ".join(q(x) for x in foot))
    out.append("Print no other text, numbers, logos or watermarks. Check the spelling of every Thai word and every digit.")
    return "\n".join(out)

CANCELLED = {}      # job id -> time. shortcut: the AI call itself cannot be stopped (it keeps running on the AI machine); its answer is just thrown away

def cancelled(request: Request) -> bool:
    now = time.time()
    for k in [k for k, t in CANCELLED.items() if now - t > 3600]:
        CANCELLED.pop(k, None)
    jid = request.headers.get("x-job", "")
    return bool(jid) and CANCELLED.pop(jid, None) is not None

def stop_if_cancelled(request: Request):
    if cancelled(request):
        raise HTTPException(499, "cancelled")

@app.post("/api/cancel/{jid}")
def cancel_job(jid: str, u=Depends(me)):
    CANCELLED[jid[:64]] = time.time()
    return {}

@app.post("/api/campaigns")
def new_campaign(b: NewCampaign, request: Request, u=Depends(me)):
    return {"id": make_campaign(db.conn(), u, b, lambda: stop_if_cancelled(request))}

def make_campaign(c, u, b: NewCampaign, check=lambda: None) -> str:
    """Shared by the form and the auto-schedule. A blank title means: the AI names it."""
    if not 1 <= b.posts <= 31:
        raise HTTPException(400, "posts must be 1-31")
    conf = cfg.load(c)
    st = next((x for x in conf["styles"] if x["id"] == b.style_id), None)
    know = "\n\n".join(f"## {k['title']}\n{k['body']}" for k in conf["knowledge"] if k["on"])
    refs = refs_text(c, b.style_id)
    know = know + ("\n\n## Visual style references (from example images)\n" + refs if refs else "")
    picked = [r for i in b.assets if (r := c.execute("SELECT * FROM assets WHERE id=?", (i,)).fetchone())]
    vis = visual_text(b.note, picked)
    know = know + ("\n\n## Visual requirements (every image_prompt must follow them)\n" + vis if vis else "")
    try:
        title = b.title.strip() or gemma.suggest_title(conf["text"], b.objective, b.audience, know,
                                                     [r[0] for r in c.execute("SELECT title FROM campaigns ORDER BY created, id")], time.strftime("%Y-%m-%d"))
        items = gemma.generate_posts(title, b.objective, b.audience, b.posts, conf["text"], know,
                                     f"{st['name']}: {st['suffix']}" if st else "", conf["poster"]["on"])
    except Exception as e:
        raise HTTPException(502, f"AI failed: {e}")
    check()
    year = time.strftime("%Y")
    for _ in range(20):      # two campaigns finishing at once (a scheduled one and a manual one) read the same max: the loser takes the next number instead of losing minutes of AI work
        n = max([int(r[0][-4:]) for r in c.execute("SELECT id FROM campaigns WHERE id LIKE ?", (f"CAM-{year}-%",))] + [0]) + 1   # not COUNT: deleting a campaign must not recycle a live id
        cid = f"CAM-{year}-{n:04d}"
        try:
            c.execute("INSERT INTO campaigns(id,title,objective,audience,style_id,owner_id,note,asset_ids) VALUES(?,?,?,?,?,?,?,?)",
                      (cid, title, b.objective, b.audience, st["id"] if st else "", u["id"], b.note.strip(), ",".join(str(r["id"]) for r in picked)))
            break
        except sqlite3.IntegrityError:
            continue
    else:
        raise HTTPException(409, "campaign number busy, try again")
    for i, p in enumerate(items, 1):
        c.execute("INSERT INTO posts(campaign_id,n,topic,image_prompt,caption,hashtags,headline,subline,points,offer,status) VALUES(?,?,?,?,?,?,?,?,?,?,'WAITING_FOR_IMAGE')",
                  (cid, i, p["topic"], p["image_prompt"], p["caption"], p["hashtags"], *(p.get(k, "") for k in ("headline", "subline", "points", "offer"))))
    db.audit(c, u["id"], "campaign_create", cid)
    c.commit()
    try:
        queue_images(c, cid, u)          # the campaign is saved: a problem here must never fail the request
    except Exception as e:
        print("auto images:", e, flush=True)
    return cid

@app.get("/api/campaigns")
def list_campaigns(u=Depends(me)):
    c = db.conn()
    q = "SELECT * FROM campaigns" + ("" if u["role"] == "admin" else " WHERE owner_id=%d" % u["id"])
    rows = [dict(r, counts={}) for r in c.execute(q + " ORDER BY id DESC")]
    by = {r["id"]: r for r in rows}
    for r in c.execute("SELECT campaign_id, status, COUNT(*) n FROM posts GROUP BY campaign_id, status"):
        if r["campaign_id"] in by:
            by[r["campaign_id"]]["counts"][r["status"]] = r["n"]
    return rows

class CampaignEdit(BaseModel):
    title: str = Field(min_length=1, max_length=500)
    objective: str = Field("", max_length=20000)
    audience: str = Field("", max_length=20000)

@app.patch("/api/campaigns/{cid}")
def edit_campaign(cid: str, b: CampaignEdit, u=Depends(me)):
    c = db.conn()
    own_campaign(c, cid, u)
    c.execute("UPDATE campaigns SET title=?, objective=?, audience=? WHERE id=?", (b.title.strip(), b.objective, b.audience, cid))
    db.audit(c, u["id"], "campaign_edit", cid)
    c.commit()
    return {}

@app.delete("/api/campaigns/{cid}")
def delete_campaign(cid: str, u=Depends(me)):
    c = db.conn()
    own_campaign(c, cid, u)
    if c.execute("SELECT 1 FROM posts WHERE campaign_id=? AND status='PUBLISHING'", (cid,)).fetchone():
        raise HTTPException(409, "a post is being published right now")
    c.execute("DELETE FROM posts WHERE campaign_id=?", (cid,))
    c.execute("DELETE FROM campaigns WHERE id=?", (cid,))
    db.audit(c, u["id"], "campaign_delete", cid)
    c.commit()
    shutil.rmtree(db.DATA / "uploads" / cid, ignore_errors=True)   # cid is a server-made id that matched a row
    return {}

@app.get("/api/campaigns/{cid}")
def get_campaign(cid: str, u=Depends(me)):
    c = db.conn()
    camp = own_campaign(c, cid, u)
    posts = [dict(r) for r in c.execute("SELECT * FROM posts WHERE campaign_id=? ORDER BY n", (cid,))]
    for p in posts:
        p.pop("image_path")
    job = IMG_JOBS.get(cid)
    return {**dict(camp), "posts": posts, "auto_images": {k: v for k, v in job.items() if k != "stop"} if job else None}

def get_post(c, cid, n, u):
    camp = own_campaign(c, cid, u)
    p = c.execute("SELECT * FROM posts WHERE campaign_id=? AND n=?", (cid, n)).fetchone()
    if not p:
        raise HTTPException(404)
    return camp, p

@app.get("/api/campaigns/{cid}/posts/{n}/md")
def download_md(cid: str, n: int, only: str = "", u=Depends(me)):
    c = db.conn()
    camp, p = get_post(c, cid, n, u)
    if only in ("prompt", "scene"):      # just the text to paste into another image AI
        conf = cfg.load(c)
        if only == "scene":   # picture only: the web page prints the Thai text itself, so no AI misspells it
            return PlainTextResponse(full_prompt(p, style_of(conf, camp), None, extra_of(c, camp)) + SCENE_RULES)
        return PlainTextResponse(full_prompt(p, style_of(conf, camp), conf["poster"], extra_of(c, camp)))
    return PlainTextResponse(post_md(c, camp, p), headers={"Content-Disposition": f'attachment; filename="{cid}-POST-{n:02d}.md"'})

@app.get("/api/campaigns/{cid}/posts/{n}/image")
def get_image(cid: str, n: int, u=Depends(me)):
    _, p = get_post(db.conn(), cid, n, u)
    if not p["image_path"]:
        raise HTTPException(404)
    return FileResponse(db.local(p["image_path"]))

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
    headline: str | None = None     # poster text: part of the image prompt, not the posted content
    subline: str | None = None
    points: str | None = None
    offer: str | None = None

@app.patch("/api/campaigns/{cid}/posts/{n}")
def edit_post(cid: str, n: int, b: Edit, u=Depends(me)):
    c = db.conn()
    _, p = get_post(c, cid, n, u)
    f = {k: v for k, v in b.model_dump().items() if v is not None}
    for k in ("image_prompt", "headline", "subline", "points", "offer"):   # prompt inputs are not posted content: no approval reset
        if k in f:
            c.execute(f"UPDATE posts SET {k}=? WHERE id=?", (f.pop(k)[:2000], p["id"]))
    if f:
        reset(c, p, **f)
    db.audit(c, u["id"], "edit", f"{cid}/{n}")
    c.commit()
    return {}

CLI_LOCK = threading.Lock()      # two command runs at once would each pick up the other's newest image

def draw(c, camp, p, conf, source) -> bytes:
    """One image for one post from the chosen source. Shared by the button and the background job."""
    st = style_of(conf, camp)
    prompt = full_prompt(p, st, conf["poster"], extra_of(c, camp))
    if source == "cli":
        with CLI_LOCK:
            return imagegen.run_cli(conf["image_cli"], prompt, db.DATA / "cli-images")
    ic = conf["image" if source == "api" else "image_local"]
    return imagegen.generate(ic, prompt, st["size"] if st else ic["size"])

# ---- automatic images after a campaign is made ----
IMG_JOBS = {}          # campaign id -> {state: running|done|stopped|not_ready, done, total, errors[], stop}; memory only: a restart forgets it and the posts just stay "no image yet"
IMGQ = queue.Queue()
_worker = []

def image_worker():
    while True:
        cid, source, u = IMGQ.get()
        job = IMG_JOBS[cid]
        try:
            c = db.conn()
            conf = cfg.load(c, with_key=True)
            camp = c.execute("SELECT * FROM campaigns WHERE id=?", (cid,)).fetchone()
            for p in c.execute("SELECT * FROM posts WHERE campaign_id=? AND status='WAITING_FOR_IMAGE' ORDER BY n", (cid,)).fetchall():
                if job["stop"]:
                    break
                try:
                    store_image(c, cid, p["n"], p, draw(c, camp, p, conf, source), u)
                except Exception as e:
                    job["errors"].append(f"{p['n']}: {getattr(e, 'detail', e)}")
                job["done"] += 1
        except Exception as e:
            job["errors"].append(str(e))
        job["state"] = "stopped" if job["stop"] else "done"

def queue_images(c, cid, u, source=None):
    conf = cfg.load(c)
    source = source or conf["auto_image"]
    if not source:
        return
    if not _worker:
        _worker.append(threading.Thread(target=image_worker, daemon=True))
        _worker[0].start()
    ok = {"api": imagegen.ready(conf["image"]), "local": imagegen.ready(conf["image_local"]), "cli": local_mode()}[source]
    total = c.execute("SELECT COUNT(*) FROM posts WHERE campaign_id=? AND status='WAITING_FOR_IMAGE'", (cid,)).fetchone()[0]
    IMG_JOBS[cid] = {"state": "running" if ok else "not_ready", "done": 0, "total": total, "errors": [], "stop": False}
    if ok and total:
        IMGQ.put((cid, source, dict(u)))
    elif ok:
        IMG_JOBS[cid]["state"] = "done"

@app.post("/api/campaigns/{cid}/auto-images")
def start_images(cid: str, source: str = "", u=Depends(me)):
    c = db.conn()
    own_campaign(c, cid, u)
    if source not in ("", "api", "local", "cli"):
        raise HTTPException(400, "source must be api, local or cli")
    if source == "cli" and not local_mode():
        raise HTTPException(403, "the command source runs only in the app installed on this PC")
    if IMG_JOBS.get(cid, {}).get("state") == "running":
        return {}
    queue_images(c, cid, u, source or None)
    return {}

@app.post("/api/campaigns/{cid}/auto-images/stop")
def stop_images(cid: str, u=Depends(me)):
    own_campaign(db.conn(), cid, u)
    if cid in IMG_JOBS:
        IMG_JOBS[cid]["stop"] = True          # the image being made now finishes, the rest are skipped
    return {}

# ---- image made by hand on a web page (ChatGPT / Gemini), picked up from a folder ----
WEB_WATCH = {}      # (campaign id, post n) -> when the waiting began; memory only

def web_dir(conf) -> Path:
    f = conf["web_folder"].strip()
    return Path(os.path.expandvars(f)).expanduser() if f else Path.home() / "Downloads"

@app.post("/api/campaigns/{cid}/posts/{n}/web-image/start")
def web_start(cid: str, n: int, u=Depends(me)):
    if not local_mode():
        raise HTTPException(403, "this runs only in the app installed on this PC")
    get_post(db.conn(), cid, n, u)
    WEB_WATCH[(cid, n)] = time.time() - 1
    return {}

@app.get("/api/campaigns/{cid}/posts/{n}/web-image")
def web_check(cid: str, n: int, u=Depends(me)):
    if not local_mode():
        raise HTTPException(403, "this runs only in the app installed on this PC")
    c = db.conn()
    camp, p = get_post(c, cid, n, u)
    start = WEB_WATCH.get((cid, n))
    d = web_dir(cfg.load(c))
    if start is None or not d.is_dir():
        return {"found": False}
    def born(f):      # a downloaded file is created when the download ends; its modified time can be the web server's older date
        s = f.stat()
        return max(s.st_mtime, s.st_ctime)
    new = [f for f in d.glob("*") if f.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") and f.is_file() and start <= born(f) < time.time() - 1.5]      # not newer than 1.5 s: still being written
    for f in sorted(new, key=born, reverse=True):
        try:
            store_image(c, cid, n, p, f.read_bytes(), u)
        except HTTPException:
            continue      # not a real image, or too large
        WEB_WATCH.pop((cid, n), None)
        return {"found": True}
    return {"found": False}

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
def generate_image(cid: str, n: int, request: Request, source: str = "api", u=Depends(me)):
    if source not in ("api", "local", "cli"):
        raise HTTPException(400, "source must be api, local or cli")
    if source == "cli" and not local_mode():
        raise HTTPException(403, "the command source runs only in the app installed on this PC")
    c = db.conn()
    camp, p = get_post(c, cid, n, u)
    try:
        data = draw(c, camp, p, cfg.load(c, with_key=True), source)
    except Exception as e:
        raise HTTPException(502, f"image AI failed: {e}")
    stop_if_cancelled(request)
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

def claim_and_publish(c, p, actor_id):
    """Atomic claim: only an APPROVED, unchanged version can start publishing; a second caller gets None."""
    cur = c.execute("UPDATE posts SET status='PUBLISHING' WHERE id=? AND status='APPROVED' AND approved_version=version", (p["id"],))
    c.commit()
    if not cur.rowcount:
        return None, "not approved"
    try:
        page = facebook.pick(p["page_id"])[0] if facebook.pages() else p["page_id"]       # not linked: publish_photo gives the error
        fid = facebook.publish_photo(db.local(p["image_path"]), f"{p['caption']}\n\n{p['hashtags']}", page)
    except Exception as e:
        # no auto-retry: Facebook may have posted despite the error; an admin must check the Page first
        c.execute("UPDATE posts SET status='FAILED', error=?, scheduled_at=NULL WHERE id=?", (str(e)[:500], p["id"]))
        db.audit(c, actor_id, "publish_fail", f"{p['campaign_id']}/{p['n']}")
        c.commit()
        return None, "publish failed"
    c.execute("UPDATE posts SET status='PUBLISHED', fb_post_id=?, page_id=?, scheduled_at=NULL WHERE id=?", (fid, page, p["id"]))
    db.audit(c, actor_id, "publish", f"{p['campaign_id']}/{p['n']} {fid}")
    c.commit()
    return fid, None

def need_page(p):
    if not p["page_id"] and len(facebook.pages()) > 1:
        raise HTTPException(409, "มีหลายเพจ เลือกเพจที่จะโพสต์ก่อน")

class PageChoice(BaseModel):
    page_id: str = Field("", max_length=64, pattern=r"^\d*$")

@app.put("/api/campaigns/{cid}/posts/{n}/page")
def choose_page(cid: str, n: int, b: PageChoice, u=Depends(admin)):
    """Which linked Page this post goes to. Not post content, so approval stays; it cannot change once publishing starts."""
    c = db.conn()
    _, p = get_post(c, cid, n, u)
    if p["status"] in LOCKED:
        raise HTTPException(409, "post already publishing/published")
    if b.page_id and b.page_id not in [x["page_id"] for x in facebook.pages()]:
        raise HTTPException(400, "เพจนี้ไม่ได้เชื่อมต่อไว้ใน ตั้งค่า > Facebook")
    c.execute("UPDATE posts SET page_id=? WHERE id=?", (b.page_id, p["id"]))
    db.audit(c, u["id"], "page", f"{cid}/{n} {b.page_id}")
    c.commit()
    return {}

@app.post("/api/campaigns/{cid}/posts/{n}/publish")
def publish(cid: str, n: int, u=Depends(admin)):
    c = db.conn()
    _, p = get_post(c, cid, n, u)
    if p["status"] == "APPROVED":
        need_page(p)
    fid, err = claim_and_publish(c, p, u["id"])
    if err == "not approved":
        raise HTTPException(409, "not approved")
    if err:
        raise HTTPException(502, "publish failed; check the Page before retrying")
    return {"fb_post_id": fid}

# ---- scheduling: a time is not an approval; only APPROVED + unchanged posts ever go out ----
class Sched(BaseModel):
    at: str | None = None   # ISO-8601 with timezone, or null to clear

@app.post("/api/campaigns/{cid}/posts/{n}/schedule")
def schedule(cid: str, n: int, b: Sched, u=Depends(me)):
    c = db.conn()
    _, p = get_post(c, cid, n, u)
    if p["status"] in LOCKED:
        raise HTTPException(409, "post already publishing/published")
    when = None
    if b.at:
        need_page(p)
        try:
            t = datetime.fromisoformat(b.at.replace("Z", "+00:00"))
            if t.tzinfo is None:
                raise ValueError
        except ValueError:
            raise HTTPException(400, "bad time (need ISO-8601 with timezone)")
        t = t.astimezone(timezone.utc)
        now = datetime.now(timezone.utc)
        if t < now - timedelta(minutes=1) or t > now + timedelta(days=365):
            raise HTTPException(400, "time must be in the future (within 1 year)")
        when = t.strftime("%Y-%m-%dT%H:%M:%SZ")
    c.execute("UPDATE posts SET scheduled_at=?, error=CASE WHEN status='APPROVED' THEN NULL ELSE error END WHERE id=?", (when, p["id"]))
    db.audit(c, u["id"], "schedule", f"{cid}/{n} {when}")
    c.commit()
    return {"scheduled_at": when}

MISSED_AFTER = timedelta(minutes=30)   # a schedule this late is not posted: a late promo on a public Page is worse than none

def run_due(c):
    now = datetime.now(timezone.utc)
    for p in c.execute("SELECT * FROM posts WHERE status='APPROVED' AND scheduled_at IS NOT NULL AND scheduled_at<=?",
                       (now.strftime("%Y-%m-%dT%H:%M:%SZ"),)).fetchall():
        due = datetime.strptime(p["scheduled_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        if now - due > MISSED_AFTER:
            c.execute("UPDATE posts SET scheduled_at=NULL, error=? WHERE id=? AND status='APPROVED'",
                      (f"พลาดเวลาที่ตั้งไว้ ({(due + timedelta(hours=7)).strftime('%d/%m %H:%M')} เวลาไทย) ระบบไม่โพสต์ย้อนหลัง ตั้งเวลาใหม่หรือกดโพสต์ทันที", p["id"]))
            c.commit()
            continue
        claim_and_publish(c, p, p["approved_by"])

def recover_stuck():
    """A process that died mid-publish leaves PUBLISHING forever (locked: no edit/schedule/delete). At boot nothing is in flight."""
    c = db.conn()
    n = c.execute("UPDATE posts SET status='FAILED', scheduled_at=NULL, error=? WHERE status='PUBLISHING'",
                  ("ระบบถูกรีสตาร์ตระหว่างโพสต์ ตรวจที่เพจ Facebook ก่อนว่าโพสต์ออกแล้วหรือไม่ แล้วค่อยส่งอนุมัติใหม่",)).rowcount
    c.commit()
    if n:
        print(f"recovered {n} post(s) left PUBLISHING", flush=True)
    return n

class NewAuto(NewCampaign):
    run_at: str                    # ISO-8601 with timezone
    repeat: str = ""               # "", "daily", "weekly"

STEP = {"daily": timedelta(days=1), "weekly": timedelta(days=7)}

def utc_text(t): return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

@app.post("/api/auto")
def add_auto(b: NewAuto, u=Depends(me)):
    if b.repeat not in ("", *STEP):
        raise HTTPException(400, "repeat must be empty, daily or weekly")
    if not 1 <= b.posts <= 31:
        raise HTTPException(400, "posts must be 1-31")
    try:
        t = datetime.fromisoformat(b.run_at.replace("Z", "+00:00"))
        if t.tzinfo is None:
            raise ValueError
    except ValueError:
        raise HTTPException(400, "bad time (need ISO-8601 with timezone)")
    now = datetime.now(timezone.utc)
    if t.astimezone(timezone.utc) < now - timedelta(minutes=1) or t > now + timedelta(days=365):
        raise HTTPException(400, "time must be in the future (within 1 year)")
    c = db.conn()
    spec = b.model_dump(exclude={"run_at", "repeat"})
    cur = c.execute("INSERT INTO auto_campaigns(owner_id,spec,run_at,repeat) VALUES(?,?,?,?)", (u["id"], json.dumps(spec, ensure_ascii=False), utc_text(t), b.repeat))
    db.audit(c, u["id"], "auto_add", str(cur.lastrowid)); c.commit()
    return {"id": cur.lastrowid}

@app.get("/api/auto")
def list_auto(u=Depends(me)):
    q = "SELECT * FROM auto_campaigns" + ("" if u["role"] == "admin" else " WHERE owner_id=%d" % u["id"])
    return [{"id": r["id"], "title": json.loads(r["spec"])["title"], "run_at": r["run_at"], "repeat": r["repeat"], "status": r["status"],
             "error": r["error"], "campaign_id": r["campaign_id"]} for r in db.conn().execute(q + " ORDER BY run_at")]

@app.delete("/api/auto/{aid}")
def del_auto(aid: int, u=Depends(me)):
    c = db.conn()
    r = c.execute("SELECT * FROM auto_campaigns WHERE id=?", (aid,)).fetchone()
    if not r or (u["role"] != "admin" and r["owner_id"] != u["id"]):
        raise HTTPException(404)
    c.execute("DELETE FROM auto_campaigns WHERE id=?", (aid,)); c.commit()
    return {}

def run_auto_job(aid):
    c = db.conn()
    r = c.execute("SELECT * FROM auto_campaigns WHERE id=?", (aid,)).fetchone()
    try:
        owner = c.execute("SELECT * FROM users WHERE id=?", (r["owner_id"],)).fetchone()
        cid = make_campaign(c, dict(owner), NewCampaign(**json.loads(r["spec"])))
        err = ""
    except Exception as e:
        cid, err = "", str(getattr(e, "detail", e))[:300]
    t = datetime.strptime(r["run_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    if r["repeat"]:       # next run in the future (a long downtime does not create a pile of campaigns)
        while t <= datetime.now(timezone.utc):
            t += STEP[r["repeat"]]
        c.execute("UPDATE auto_campaigns SET status='pending', run_at=?, error=?, campaign_id=? WHERE id=?", (utc_text(t), err, cid or r["campaign_id"], aid))
    else:
        c.execute("UPDATE auto_campaigns SET status=?, error=?, campaign_id=? WHERE id=?", ("failed" if err else "done", err, cid, aid))
    c.commit()

def run_auto_due(c):
    now = utc_text(datetime.now(timezone.utc))
    for r in c.execute("SELECT id FROM auto_campaigns WHERE status='pending' AND run_at<=?", (now,)).fetchall():
        if c.execute("UPDATE auto_campaigns SET status='running' WHERE id=? AND status='pending'", (r["id"],)).rowcount:
            c.commit()
            threading.Thread(target=run_auto_job, args=(r["id"],), daemon=True).start()     # AI can take minutes: never block the post publisher

def scheduler_loop():
    # shortcut: in-process polling; it only fires while the server is awake (free hosts sleep) - move to a cron/worker if that matters
    while True:
        try:
            run_due(db.conn())
            run_auto_due(db.conn())
        except Exception as e:
            print("scheduler:", e, flush=True)
        time.sleep(30)

class Rewrite(BaseModel):
    hint: str = ""

@app.post("/api/campaigns/{cid}/posts/{n}/rewrite")
def rewrite(cid: str, n: int, b: Rewrite, request: Request, u=Depends(me)):
    c = db.conn()
    camp, p = get_post(c, cid, n, u)
    conf = cfg.load(c)
    st = style_of(conf, camp)
    know = "\n\n".join(f"## {k['title']}\n{k['body']}" for k in conf["knowledge"] if k["on"])
    refs = refs_text(c, camp["style_id"])
    know += ("\n\n## Visual style references\n" + refs) if refs else ""
    try:
        new = gemma.generate_posts(camp["title"], f"{camp['objective']}. Topic of this post: {p['topic']}. {b.hint}".strip(), camp["audience"], 1,
                                   conf["text"], know, f"{st['name']}: {st['suffix']}" if st else "")[0]
    except Exception as e:
        raise HTTPException(502, f"AI failed: {e}")
    stop_if_cancelled(request)
    reset(c, p, caption=new["caption"], hashtags=new["hashtags"])
    db.audit(c, u["id"], "rewrite", f"{cid}/{n}")
    c.commit()
    return {"caption": new["caption"], "hashtags": new["hashtags"]}

# ---- AI relay (worker on the AI machine, token auth, no session) ----
def relay_auth(request: Request):
    """The worker script (token) or an admin's open browser tab (session) may take AI jobs."""
    if relay.token_ok(request.headers.get("x-relay-token", "")):
        return
    u = me(request)
    if u["role"] != "admin":
        raise HTTPException(403)

@app.get("/api/relay/next")
def relay_next(request: Request):
    relay_auth(request)
    job = relay.next_job()
    return job if job else Response(status_code=204)

class RelayRes(BaseModel):
    status: int
    text: str

@app.post("/api/relay/result/{jid}")
def relay_result(jid: str, b: RelayRes, request: Request):
    relay_auth(request)
    return {"ok": relay.finish(jid, b.status, b.text)}

class FBCheck(BaseModel):
    page_id: str = ""
    token: str = ""     # blank = use the saved token

class FBExchange(BaseModel):
    app_id: str = Field(min_length=1, max_length=200)
    app_secret: str = Field(min_length=1, max_length=500)
    user_token: str = Field(min_length=1, max_length=5000)
    page_id: str = Field("", max_length=200)

@app.post("/api/facebook/exchange")
def facebook_exchange(b: FBExchange, a=Depends(admin)):
    """Turns a short-lived token into the Page's non-expiring token and saves it. Nothing secret is returned or stored except that Page token."""
    try:
        r = facebook.exchange(re.sub(r"\D", "", b.app_id), b.app_secret.strip(), b.user_token.strip(), re.sub(r"\D", "", b.page_id))
    except Exception as e:
        raise HTTPException(502, f"Facebook failed: {e}")
    c = db.conn()
    cfg.set_facebook(c, r["page_id"], r.pop("token"), r["name"])
    db.audit(c, a["id"], "fb_exchange", r["page_id"]); c.commit()
    return r

@app.get("/api/storage")
def storage_info(a=Depends(admin)):
    return storage.info()

class MoveTo(BaseModel):
    path: str

@app.post("/api/storage/move")
def storage_move(b: MoveTo, a=Depends(admin)):
    try:
        new = storage.move(b.path)
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.audit(db.conn(), a["id"], "move-data", new)
    threading.Timer(1.5, lambda: (backup.push(), os._exit(update.RESTART))).start()
    return {"path": new}

@app.get("/api/update")
def update_status(a=Depends(admin)):
    try:
        return update.status()
    except Exception as e:
        return {"ok": True, "error": str(e)[:300]}

@app.post("/api/update")
def update_apply(a=Depends(admin)):
    try:
        r = update.apply()
    except Exception as e:
        raise HTTPException(502, f"update failed: {e}")
    db.audit(db.conn(), a["id"], "update", "restart" if r["restarting"] else "pulled")
    return r

@app.post("/api/facebook/check")
def facebook_check(b: FBCheck, a=Depends(admin)):
    try:
        page, token = b.page_id.strip(), b.token.strip()
        if not (page and token):                    # blank = the saved Page / token (the only one, when no id is typed)
            saved = facebook.pages()
            mine = next((x for x in saved if x["page_id"] == page), None) if page else saved[0] if len(saved) == 1 else None
            page, token = page or (mine or {}).get("page_id", ""), token or (mine or {}).get("key", "")
        if not (page and token):
            raise RuntimeError("enter the Page ID and token first")
        return {"name": facebook.check(page, token)}
    except Exception as e:
        raise HTTPException(502, f"Facebook failed: {e}")

@app.get("/api/ollama/models")
def ollama_models(url: str = "", a=Depends(admin)):
    base = (url or cfg.load(db.conn())["text"]["url"]).rstrip("/")
    try:
        r = httpx.get(base + "/api/tags", timeout=8)
        r.raise_for_status()
        return {"models": [m["name"] for m in r.json().get("models", [])]}
    except Exception as e:
        raise HTTPException(502, f"AI failed: cannot reach Ollama at {base} ({type(e).__name__})")

# ---- settings ----
@app.get("/api/config")
def config(request: Request, u=Depends(me)):
    conf = cfg.load(db.conn())
    return {"auto": getattr(request.state, "auto", False), "role": u["role"], "username": u["username"], "styles": [{"id": x["id"], "name": x["name"]} for x in conf["styles"]],
            "image_ready": {k: imagegen.ready(conf[n]) for k, n in (("api", "image"), ("local", "image_local"))},
            "image_model": {"api": conf["image"]["model"], "local": conf["image_local"]["model"]}, "auto_image": conf["auto_image"], "web_folder": str(web_dir(conf)),
            "cli": {"local": local_mode(), "presets": imagegen.CLI_PRESETS, "tool": conf["image_cli"]["tool"]},
            "assets": asset_list(db.conn()), "backup": {"on": backup.enabled(), "last": backup.state["last"], "error": backup.state["error"]}, "poster": conf["poster"]["on"], "poster_cfg": {k: conf["poster"][k] for k in ("brand", "colors", "footer")}, "relay": relay.connected(), "pages": [{"id": x["page_id"], "name": x["name"] or x["page_id"]} for x in conf["facebook"] if x["page_id"] and x["key_set"]] or ([{"id": os.environ["FB_PAGE_ID"], "name": os.environ["FB_PAGE_ID"]}] if os.environ.get("FB_PAGE_ID") and os.environ.get("FB_PAGE_TOKEN") else [])}

@app.get("/api/image/models")
def image_models(a=Depends(admin)):
    ic = cfg.load(db.conn(), with_key=True)["image"]
    if ic.get("provider") != "gemini":
        raise HTTPException(400, "model list is only for Google Gemini")
    try:
        return {"models": imagegen.models(ic)}
    except Exception as e:
        raise HTTPException(502, f"image AI failed: {e}")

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

# ---- example images the AI learns style from ----
def ex_row(c, eid):
    r = c.execute("SELECT * FROM examples WHERE id=?", (eid,)).fetchone()
    if not r:
        raise HTTPException(404)
    return r

def asset_row(c, aid):
    r = c.execute("SELECT * FROM assets WHERE id=?", (aid,)).fetchone()
    if not r:
        raise HTTPException(404)
    return r

def asset_list(c):
    return [{"id": r["id"], "name": r["name"], "kind": r["kind"], "description": r["description"]} for r in c.execute("SELECT * FROM assets ORDER BY id")]

@app.get("/api/assets")
def list_assets(u=Depends(me)):
    return asset_list(db.conn())

@app.post("/api/assets")
async def add_asset(file: UploadFile = File(...), name: str = Form(""), kind: str = Form("other"), description: str = Form(""), a=Depends(admin)):
    data = await file.read(MAX_IMG + 1)
    if len(data) > MAX_IMG:
        raise HTTPException(413, "image too large")
    try:
        img = Image.open(io.BytesIO(data)); img.verify()
    except Exception:
        raise HTTPException(400, "not an image")
    ext = FORMATS.get(img.format)
    if not ext:
        raise HTTPException(400, "PNG/JPG/WEBP only")
    if kind not in KINDS:
        raise HTTPException(400, "kind must be logo, person, outfit or other")
    c = db.conn()
    d = db.DATA / "assets"; d.mkdir(parents=True, exist_ok=True)
    cur = c.execute("INSERT INTO assets(name,kind,description,path) VALUES(?,?,?,'')", (name.strip()[:80] or KINDS[kind], kind, description.strip()[:600]))
    path = d / f"{cur.lastrowid}.{ext}"
    path.write_bytes(data)
    c.execute("UPDATE assets SET path=? WHERE id=?", (str(path), cur.lastrowid))
    db.audit(c, a["id"], "asset_add", str(cur.lastrowid))
    c.commit()
    return {"id": cur.lastrowid}

class AssetEdit(BaseModel):
    name: str | None = Field(None, max_length=200)
    kind: str | None = None
    description: str | None = Field(None, max_length=5000)

@app.patch("/api/assets/{aid}")
def edit_asset(aid: int, b: AssetEdit, a=Depends(admin)):
    c = db.conn(); asset_row(c, aid)
    if b.kind is not None and b.kind not in KINDS:
        raise HTTPException(400, "bad kind")
    for col in ("name", "kind", "description"):
        v = getattr(b, col)
        if v is not None:
            c.execute(f"UPDATE assets SET {col}=? WHERE id=?", (v.strip(), aid))
    c.commit()
    return {}

@app.delete("/api/assets/{aid}")
def del_asset(aid: int, a=Depends(admin)):
    c = db.conn(); r = asset_row(c, aid)
    db.local(r["path"]).unlink(missing_ok=True)
    c.execute("DELETE FROM assets WHERE id=?", (aid,)); c.commit()   # campaigns keep a dead id, which extra_of skips
    return {}

@app.get("/api/assets/{aid}/image")
def asset_image(aid: int, u=Depends(me)):
    return FileResponse(db.local(asset_row(db.conn(), aid)["path"]))

@app.get("/api/examples")
def list_examples(a=Depends(admin)):
    return [{"id": r["id"], "name": r["name"], "description": r["description"], "style_id": r["style_id"], "on": bool(r["on_"])}
            for r in db.conn().execute("SELECT * FROM examples ORDER BY id DESC")]

@app.post("/api/examples")
async def add_example(file: UploadFile = File(...), name: str = Form(""), style_id: str = Form(""), a=Depends(admin)):
    data = await file.read(MAX_IMG + 1)
    if len(data) > MAX_IMG:
        raise HTTPException(413, "image too large")
    try:
        img = Image.open(io.BytesIO(data)); img.verify()
    except Exception:
        raise HTTPException(400, "not an image")
    ext = FORMATS.get(img.format)
    if not ext:
        raise HTTPException(400, "PNG/JPG/WEBP only")
    c = db.conn()
    d = db.DATA / "examples"; d.mkdir(parents=True, exist_ok=True)
    cur = c.execute("INSERT INTO examples(name,style_id,path) VALUES(?,?,'')", (name[:80] or "ตัวอย่าง", style_id[:40]))
    path = d / f"{cur.lastrowid}.{ext}"
    path.write_bytes(data)
    c.execute("UPDATE examples SET path=? WHERE id=?", (str(path), cur.lastrowid))
    db.audit(c, a["id"], "example_add", str(cur.lastrowid))
    c.commit()
    return {"id": cur.lastrowid}

class ExEdit(BaseModel):
    name: str | None = None
    description: str | None = None
    style_id: str | None = None
    on: bool | None = None

@app.patch("/api/examples/{eid}")
def edit_example(eid: int, b: ExEdit, a=Depends(admin)):
    c = db.conn(); ex_row(c, eid)
    for col, v in (("name", b.name), ("description", b.description), ("style_id", b.style_id), ("on_", None if b.on is None else int(b.on))):
        if v is not None:
            c.execute(f"UPDATE examples SET {col}=? WHERE id=?", (v[:1500] if isinstance(v, str) else v, eid))
    c.commit()
    return {}

@app.delete("/api/examples/{eid}")
def del_example(eid: int, a=Depends(admin)):
    c = db.conn(); r = ex_row(c, eid)
    db.local(r["path"]).unlink(missing_ok=True)
    c.execute("DELETE FROM examples WHERE id=?", (eid,)); c.commit()
    return {}

@app.get("/api/examples/{eid}/image")
def example_image(eid: int, a=Depends(admin)):
    return FileResponse(db.local(ex_row(db.conn(), eid)["path"]))

@app.post("/api/examples/{eid}/analyze")
def analyze_example(eid: int, request: Request, a=Depends(admin)):
    c = db.conn(); r = ex_row(c, eid)
    try:
        text = gemma.describe_image(cfg.load(c)["text"], db.local(r["path"]).read_bytes())
    except Exception as e:
        raise HTTPException(502, f"vision AI failed: {e}")
    stop_if_cancelled(request)
    c.execute("UPDATE examples SET description=? WHERE id=?", (text, eid)); c.commit()
    return {"description": text}

app.mount("/", StaticFiles(directory=Path(__file__).parent.parent / "static", html=True), name="static")

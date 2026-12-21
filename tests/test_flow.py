import io, os
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from PIL import Image

@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_SECRET", "x" * 32)
    monkeypatch.setattr("app.db.DATA", tmp_path)
    from app import main, setup, gemma, facebook
    setup.create_user("boss", "bosspassword1", "admin")
    setup.create_user("staff", "staffpassword1", "user")
    monkeypatch.setattr(gemma, "generate_posts", lambda t, o, a, n, *x: [
        dict(topic="t", image_prompt="p", caption="cap", hashtags="#a") for _ in range(n)])
    calls = []
    monkeypatch.setattr(facebook, "publish_photo", lambda path, cap, page_id="": calls.append(path) or "FB1")
    return main.app, calls

def client(app, user, pw):
    c = TestClient(app)
    assert c.post("/api/login", json={"username": user, "password": pw}).status_code == 200
    return c

def png():
    b = io.BytesIO(); Image.new("RGB", (4, 4)).save(b, "PNG"); return b.getvalue()

def test_full_flow_and_rules(env):
    app, calls = env
    u, a = client(app, "staff", "staffpassword1"), client(app, "boss", "bosspassword1")
    cid = u.post("/api/campaigns", json={"title": "T", "posts": 2}).json()["id"]
    base = f"/api/campaigns/{cid}/posts/1"
    assert u.get(base + "/md").text.count("WAITING_FOR_IMAGE") == 1
    assert u.post(base + "/submit").status_code == 409            # no image yet
    assert u.post(base + "/image", files={"file": ("x.png", b"not an image")}).status_code == 400
    assert u.post(base + "/image", files={"file": ("x.png", png())}).status_code == 200
    assert u.post(base + "/submit").status_code == 200
    assert u.post(base + "/approve").status_code == 403           # user cannot approve
    assert a.post(base + "/publish").status_code == 409           # not approved yet
    assert a.post(base + "/approve").status_code == 200
    u.patch(base, json={"caption": "changed"})                    # edit voids approval
    assert a.post(base + "/publish").status_code == 409
    u.post(base + "/submit"); a.post(base + "/approve")
    assert a.post(base + "/publish").status_code == 200
    assert a.post(base + "/publish").status_code == 409           # no double post
    assert len(calls) == 1

def test_isolation_and_lockout(env):
    app, _ = env
    a, u = client(app, "boss", "bosspassword1"), client(app, "staff", "staffpassword1")
    cid = a.post("/api/campaigns", json={"title": "T", "posts": 1}).json()["id"]
    assert u.get(f"/api/campaigns/{cid}").status_code == 404
    bad = TestClient(app)
    for _ in range(5):
        bad.post("/api/login", json={"username": "staff", "password": "nope"})
    assert bad.post("/api/login", json={"username": "staff", "password": "staffpassword1"}).status_code == 429


def test_settings_style_knowledge_and_image_api(env, monkeypatch):
    app, _ = env
    from app import imagegen, gemma
    a, u = client(app, "boss", "bosspassword1"), client(app, "staff", "staffpassword1")
    assert u.get("/api/settings").status_code == 403 and u.put("/api/settings", json={}).status_code == 403
    conf = {"styles": [{"id": "s1", "name": "Neon", "suffix": "neon glow", "negative": "blur", "size": "1024x1024"}],
            "knowledge": [{"id": "k1", "title": "Brand", "body": "We sell tea", "on": True}],
            "image": {"base_url": "http://x/v1", "model": "m", "key": "SECRET", "size": "1024x1024"},
            "md_template": "ID={campaign_id} P={image_prompt} N={negative}"}
    assert a.put("/api/settings", json=conf).status_code == 200
    got = a.get("/api/settings").json()
    assert got["image"]["key"] is None and got["image"]["key_set"] and "SECRET" not in a.get("/api/settings").text
    a.put("/api/settings", json={**conf, "image": {**conf["image"], "key": ""}})   # blank = keep key
    seen = {}
    monkeypatch.setattr(gemma, "generate_posts", lambda t, o, au, n, tc, know, style, *_: seen.update(know=know, style=style) or [
        dict(topic="t", image_prompt="a cup", caption="c", hashtags="#a") for _ in range(n)])
    cid = u.post("/api/campaigns", json={"title": "T", "posts": 1, "style_id": "s1"}).json()["id"]
    assert "We sell tea" in seen["know"] and "Neon" in seen["style"]
    md = u.get(f"/api/campaigns/{cid}/posts/1/md").text
    assert md == f"ID={cid} P=a cup. neon glow N=blur"
    got = {}
    monkeypatch.setattr(imagegen, "generate", lambda c, prompt, size: got.update(c=c, prompt=prompt) or png())
    assert u.post(f"/api/campaigns/{cid}/posts/1/generate-image").status_code == 200
    assert got["prompt"] == "a cup. neon glow" and got["c"]["key"] == "SECRET"
    assert u.get(f"/api/campaigns/{cid}").json()["posts"][0]["status"] == "IMAGE_UPLOADED"


def test_example_images_teach_the_ai(env, monkeypatch):
    app, _ = env
    from app import gemma
    a, u = client(app, "boss", "bosspassword1"), client(app, "staff", "staffpassword1")
    assert u.post("/api/examples", files={"file": ("x.png", png())}).status_code == 403
    assert a.post("/api/examples", files={"file": ("x.png", b"junk")}).status_code == 400
    eid = a.post("/api/examples", files={"file": ("x.png", png())}, data={"name": "Pastel"}).json()["id"]
    monkeypatch.setattr(gemma, "describe_image", lambda tc, data: "soft pastel palette, flat light")
    assert a.post(f"/api/examples/{eid}/analyze").json()["description"].startswith("soft pastel")
    seen = {}
    monkeypatch.setattr(gemma, "generate_posts", lambda t, o, au, n, tc, know, style, *_: seen.update(know=know) or [
        dict(topic="t", image_prompt="p", caption="c", hashtags="#a") for _ in range(n)])
    cid = u.post("/api/campaigns", json={"title": "T", "posts": 1}).json()["id"]
    assert "Pastel: soft pastel palette" in seen["know"]
    assert "soft pastel palette" in u.get(f"/api/campaigns/{cid}/posts/1/md").text
    a.patch(f"/api/examples/{eid}", json={"on": False})
    u.post("/api/campaigns", json={"title": "T2", "posts": 1})
    assert "Pastel" not in seen["know"]
    assert a.delete(f"/api/examples/{eid}").status_code == 200


def test_local_image_source_schedule_and_rewrite(env, monkeypatch):
    app, calls = env
    from app import imagegen, gemma, main, db
    from datetime import datetime, timedelta, timezone
    a, u = client(app, "boss", "bosspassword1"), client(app, "staff", "staffpassword1")
    a.put("/api/settings", json={"image": {"base_url": "http://ext/v1", "model": "ext", "key": "K1"},
                                 "image_local": {"base_url": "http://lan:8080/v1", "model": "sdxl", "key": "K2"}})
    cf = u.get("/api/config").json()
    assert cf["image_ready"] == {"api": True, "local": True} and "K1" not in u.get("/api/config").text
    cid = u.post("/api/campaigns", json={"title": "T", "posts": 1}).json()["id"]
    base = f"/api/campaigns/{cid}/posts/1"
    used = []
    monkeypatch.setattr(imagegen, "generate", lambda c, prompt, size: used.append(c["model"]) or png())
    assert u.post(base + "/generate-image?source=local").status_code == 200
    assert used == ["sdxl"] and u.post(base + "/generate-image?source=nope").status_code == 400
    # rewrite replaces the text and voids approval
    monkeypatch.setattr(gemma, "generate_posts", lambda *x: [dict(topic="t", image_prompt="p", caption="NEW", hashtags="#n")])
    assert u.post(base + "/rewrite", json={"hint": "shorter"}).json()["caption"] == "NEW"
    # schedule: validated; a time alone never publishes an unapproved post
    soon = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    assert u.post(base + "/schedule", json={"at": "2020-01-01T00:00:00Z"}).status_code == 400
    assert u.post(base + "/schedule", json={"at": "2030-01-01T00:00"}).status_code == 400   # no timezone
    assert u.post(base + "/schedule", json={"at": soon}).status_code == 200
    u.post(base + "/submit")
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    c = db.conn(); c.execute("UPDATE posts SET scheduled_at=?", (past,)); c.commit()
    main.run_due(c)
    assert not calls                                         # still PENDING_APPROVAL: nothing posted
    a.post(base + "/approve")
    main.run_due(c); main.run_due(c)                          # due + approved: posted exactly once
    assert len(calls) == 1
    assert u.get(f"/api/campaigns/{cid}").json()["posts"][0]["status"] == "PUBLISHED"


def test_relay_hands_ai_calls_to_worker(env, monkeypatch):
    app, _ = env
    import threading, json as j
    from app import relay
    from fastapi.testclient import TestClient
    monkeypatch.setenv("RELAY_TOKEN", "relay-secret-1")
    c = TestClient(app)
    assert c.get("/api/relay/next").status_code == 401
    assert c.get("/api/relay/next", headers={"x-relay-token": "nope"}).status_code == 401
    assert c.post("/api/relay/result/x", json={"status": 200, "text": "{}"}).status_code == 401
    assert c.post("/api/relay/result/x", headers={"x-relay-token": "relay-secret-1"}, json={"status": 200, "text": "{}"}).json() == {"ok": False}
    seen = {}
    def worker():                              # what worker.py does, minus the network
        job = relay.next_job(5)
        seen.update(job)
        relay.finish(job["id"], 200, j.dumps({"message": {"content": "hi"}}))
    relay.next_job(0.01)                       # a worker polling marks itself connected
    assert relay.connected()
    t = threading.Thread(target=worker); t.start()
    r = relay.post("http://127.0.0.1:11434/api/chat", json={"model": "m"}, timeout=5)
    t.join()
    assert r.json()["message"]["content"] == "hi" and seen["url"].endswith("/api/chat") and seen["json"] == {"model": "m"}
    monkeypatch.setenv("SITE", "http://x")
    import worker
    assert worker.allowed("http://127.0.0.1:11434/api/chat") and worker.allowed("http://localhost:8080/v1/images/generations")
    assert not worker.allowed("http://192.168.1.5:11434/api/chat") and not worker.allowed("http://127.0.0.1:11434/api/delete")
    assert not worker.allowed("file:///etc/passwd")


def test_relay_open_to_admin_session_only(env):
    app, _ = env
    from app import relay
    a, u = client(app, "boss", "bosspassword1"), client(app, "staff", "staffpassword1")
    from fastapi.testclient import TestClient
    assert TestClient(app).get("/api/relay/next").status_code == 401         # nobody
    assert u.get("/api/relay/next").status_code == 403                        # plain user's tab must not take AI jobs
    assert u.post("/api/relay/result/x", json={"status": 200, "text": ""}).status_code == 403
    relay._q.put({"id": "j1", "url": "http://127.0.0.1:11434/api/chat", "json": {}, "headers": {}, "timeout": 5})
    r = a.get("/api/relay/next")                                              # admin tab takes the job
    assert r.status_code == 200 and r.json()["id"] == "j1"
    assert a.post("/api/relay/result/j1", json={"status": 200, "text": "x"}).json() == {"ok": False}   # nobody waiting


def test_facebook_link_from_settings(env, monkeypatch):
    app, calls = env
    import httpx
    from app import facebook
    a, u = client(app, "boss", "bosspassword1"), client(app, "staff", "staffpassword1")
    assert a.put("/api/settings", json={"facebook": {"page_id": "12345", "key": "TOK-SECRET"}}).status_code == 200
    s = a.get("/api/settings").text
    assert "TOK-SECRET" not in s and '"key_set":true' in s.replace(" ", "")       # token never returns to the browser
    assert "TOK-SECRET" not in u.get("/api/config").text and len(u.get("/api/config").json()["pages"]) == 1
    assert a.put("/api/settings", json={"facebook": {"page_id": "12345", "key": ""}}).status_code == 200   # blank keeps token
    assert a.put("/api/settings", json={"facebook": {"page_id": "abc", "key": ""}}).status_code == 422     # an id with no digits at all is a mistake, not "no page"
    seen = {}
    class R:
        def __init__(s, code, j): s.status_code, s._j = code, j
        def json(s): return s._j
    def fake_get(url, params=None, timeout=0):
        seen.update(params)
        if params["access_token"] == "USER-TOK":      # a person's token: /me is the person, and lists their Pages
            return R(200, {"data": [{"id": "12345", "name": "Tea Shop"}]}) if url.endswith("/me/accounts") else R(200, {"id": "777", "name": "Somchai"})
        return R(200, {"id": "12345", "name": "Tea Shop"}) if params["access_token"] == "TOK-SECRET" else R(400, {"error": {"message": f"bad token {params['access_token']}"}})
    monkeypatch.setattr(httpx, "get", fake_get)
    assert a.post("/api/facebook/check", json={}).json() == {"name": "Tea Shop"}          # saved creds
    r = a.post("/api/facebook/check", json={"page_id": "99", "token": "WRONG"})
    assert r.status_code == 502 and "WRONG" not in r.text                                 # token scrubbed from the error
    r = a.post("/api/facebook/check", json={"page_id": "12345", "token": "USER-TOK"})    # right Page id, wrong kind of token
    assert r.status_code == 502 and "Somchai" in r.text and "Tea Shop (12345)" in r.text and "Page access token" in r.text
    assert u.post("/api/facebook/check", json={}).status_code == 403
    assert facebook.pick() == ("12345", "TOK-SECRET")


def test_edit_and_delete_campaign(env):
    app, _ = env
    a, u = client(app, "boss", "bosspassword1"), client(app, "staff", "staffpassword1")
    c1 = u.post("/api/campaigns", json={"title": "one", "posts": 1}).json()["id"]
    c2 = u.post("/api/campaigns", json={"title": "two", "posts": 1}).json()["id"]
    assert u.patch(f"/api/campaigns/{c1}", json={"title": "renamed", "objective": "o", "audience": "a"}).status_code == 200
    assert u.get(f"/api/campaigns/{c1}").json()["title"] == "renamed"
    assert u.patch(f"/api/campaigns/{c1}", json={"title": ""}).status_code == 422
    other = a.post("/api/campaigns", json={"title": "boss's", "posts": 1}).json()["id"]
    assert u.delete(f"/api/campaigns/{other}").status_code == 404                # not yours
    assert u.post(f"/api/campaigns/{c1}/posts/1/image", files={"file": ("x.png", png())}).status_code == 200
    from app import db
    assert (db.DATA / "uploads" / c1).exists()
    assert u.delete(f"/api/campaigns/{c1}").status_code == 200
    assert not (db.DATA / "uploads" / c1).exists() and u.get(f"/api/campaigns/{c1}").status_code == 404
    c3 = u.post("/api/campaigns", json={"title": "three", "posts": 1}).json()["id"]
    assert c3 not in (c1, c2) and u.get(f"/api/campaigns/{c2}").status_code == 200   # ids are never recycled onto a live campaign
    c = db.conn(); c.execute("UPDATE posts SET status='PUBLISHING' WHERE campaign_id=?", (c2,)); c.commit()
    assert u.delete(f"/api/campaigns/{c2}").status_code == 409                    # mid-publish: refuse
    r = u.get("/", headers={"Accept-Encoding": "gzip"})
    assert r.headers.get("content-encoding") == "gzip"


def test_schedule_safety_missed_stuck_and_fb_errors(env, monkeypatch):
    app, calls = env
    from datetime import datetime, timedelta, timezone
    import httpx
    from app import db, main, facebook
    a = client(app, "boss", "bosspassword1")
    cid = a.post("/api/campaigns", json={"title": "T", "posts": 3}).json()["id"]
    for n in (1, 2, 3):
        b = f"/api/campaigns/{cid}/posts/{n}"
        a.post(b + "/image", files={"file": ("x.png", png())}); a.post(b + "/submit"); a.post(b + "/approve")
    c = db.conn()
    ago = lambda m: (datetime.now(timezone.utc) - timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ")
    c.execute("UPDATE posts SET scheduled_at=? WHERE campaign_id=? AND n=1", (ago(120), cid))   # 2h late: missed
    c.execute("UPDATE posts SET scheduled_at=? WHERE campaign_id=? AND n=2", (ago(5), cid))     # 5 min late: still goes
    c.commit()
    main.run_due(c)
    p = {r["n"]: r for r in c.execute("SELECT * FROM posts WHERE campaign_id=?", (cid,))}
    assert p[1]["status"] == "APPROVED" and p[1]["scheduled_at"] is None and "พลาดเวลา" in p[1]["error"]
    assert p[2]["status"] == "PUBLISHED" and len(calls) == 1
    # re-scheduling clears the "missed" note; a never-scheduled approved post is untouched
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    assert a.post(f"/api/campaigns/{cid}/posts/1/schedule", json={"at": future}).status_code == 200
    assert a.get(f"/api/campaigns/{cid}").json()["posts"][0]["error"] is None
    assert p[3]["status"] == "APPROVED"
    # a crash mid-publish no longer locks the post forever
    c.execute("UPDATE posts SET status='PUBLISHING' WHERE campaign_id=? AND n=3", (cid,)); c.commit()
    assert a.patch(f"/api/campaigns/{cid}/posts/3", json={"caption": "x"}).status_code == 409
    assert main.recover_stuck() == 1
    st = a.get(f"/api/campaigns/{cid}").json()["posts"][2]
    assert st["status"] == "FAILED" and "รีสตาร์ต" in st["error"]
    assert a.patch(f"/api/campaigns/{cid}/posts/3", json={"caption": "x"}).status_code == 200


def test_publish_photo_surfaces_meta_error(tmp_path, monkeypatch):
    import httpx
    from app import facebook
    class R:
        status_code = 400
        def json(self): return {"error": {"message": "Error validating access token: Session has expired TOK123"}}
    monkeypatch.setattr(httpx, "post", lambda *a, **k: R())
    monkeypatch.setattr(facebook, "pick", lambda page_id="": ("1", "TOK123"))
    img = tmp_path / "i.png"; img.write_bytes(png())
    with pytest.raises(RuntimeError) as e:
        facebook.publish_photo(str(img), "cap")
    assert "Session has expired" in str(e.value) and "TOK123" not in str(e.value)    # Meta's reason shown, token scrubbed


def test_settings_validation_is_specific_and_facebook_ids_are_trimmed(env):
    app, _ = env
    a = client(app, "boss", "bosspassword1")
    assert a.put("/api/settings", json={"facebook": {"page_id": " 12345\n", "key": " TOK \n"}}).status_code == 200
    assert a.get("/api/settings").json()["facebook"][0]["page_id"] == "12345"                 # pasted whitespace no longer rejects the form
    r = a.put("/api/settings", json={"knowledge": [{"id": "k1", "title": "t", "body": "x" * 100001}]})
    d = r.json()["detail"][0]
    assert r.status_code == 422 and d["loc"][-3:] == ["knowledge", 0, "body"] and d["ctx"]["max_length"] == 100000   # what errText() turns into "Prompt ชุดที่ 1 > ข้อความ prompt ยาวเกิน 12000"
    assert a.put("/api/settings", json={"knowledge": [{"id": "k1", "title": "t", "body": "x" * 100000}], "text": {"system": "s" * 100000}}).status_code == 200


def test_relay_only_carries_local_targets(monkeypatch):
    import time, httpx
    from app import relay
    relay._seen[0] = time.time()                       # a worker/bridge is connected
    sent = []
    monkeypatch.setattr(httpx, "post", lambda url, **k: sent.append(url) or httpx.Response(200, json={}, request=httpx.Request("POST", url)))
    relay.post("https://api.openai.com/v1/images/generations", json={}, timeout=5)      # public API: straight from the server
    assert sent == ["https://api.openai.com/v1/images/generations"] and relay._q.empty()
    assert relay._on_ai_machine("http://127.0.0.1:11434/api/chat") and relay._on_ai_machine("http://localhost:11434/x") and relay._on_ai_machine("http://192.168.1.20:8000/v1")
    assert not relay._on_ai_machine("https://example.com/v1") and not relay._on_ai_machine("http://8.8.8.8/x")
    relay._seen[0] = 0.0


def test_poster_prompt_carries_exact_text_for_other_ai(env, monkeypatch):
    app, _ = env
    from app import gemma
    a = client(app, "boss", "bosspassword1")
    assert a.put("/api/settings", json={"poster": {"on": True, "brand": "GURUIT Solution Co., Ltd.", "colors": "deep navy, orange",
            "footer": "โทร 02-114-7328 ต่อ 101\nLINE @guruitsupport"}}).status_code == 200
    seen = {}
    monkeypatch.setattr(gemma, "generate_posts", lambda t, o, au, n, tc, know, style, poster=False: seen.update(poster=poster) or [
        dict(topic="t", image_prompt="factory scene", caption="c", hashtags="#a", headline="รับติดตั้ง *Wi-Fi* โรงงาน",
             subline="ครอบคลุมทั้งโรงงาน", points="ก\nข\nค\nง", offer="สำรวจฟรี") for _ in range(n)])
    cid = a.post("/api/campaigns", json={"title": "T", "posts": 1}).json()["id"]
    assert seen["poster"] is True and a.get("/api/config").json()["poster"] is True
    base = f"/api/campaigns/{cid}/posts/1"
    t = a.get(base + "/md?only=prompt").text
    for must in ("factory scene", "รับติดตั้ง *Wi-Fi* โรงงาน", "02-114-7328 ต่อ 101", "@guruitsupport", "GURUIT Solution Co., Ltd.", '1. "ก"', "สำรวจฟรี", "POSTER LAYOUT"):
        assert must in t, must
    assert "รับติดตั้ง" in a.get(base + "/md").text                      # the .md file carries the same prompt
    a.post(base + "/image", files={"file": ("x.png", png())}); a.post(base + "/submit"); a.post(base + "/approve")
    assert a.patch(base, json={"headline": "หัวข้อใหม่"}).status_code == 200
    assert a.get(f"/api/campaigns/{cid}").json()["posts"][0]["status"] == "APPROVED"    # poster text is an image input, not posted content
    assert "หัวข้อใหม่" in a.get(base + "/md?only=prompt").text
    a.put("/api/settings", json={"poster": {"on": False}})
    assert a.get(base + "/md?only=prompt").text == "factory scene"       # poster mode off: plain scene prompt only


def test_generate_posts_parses_poster_fields(monkeypatch):
    import httpx, json
    from app import gemma, relay
    body = {"message": {"content": json.dumps({"posts": [{"topic": "t", "image_prompt": "p", "caption": "c", "hashtags": "#a",
            "headline": "H", "subline": "S", "points": ["a", " ", "b"], "offer": "O"}]})}}
    seen = {}
    monkeypatch.setattr(relay, "post", lambda url, **k: seen.update(prompt=k["json"]["messages"][0]["content"]) or httpx.Response(200, json=body, request=httpx.Request("POST", url)))
    cfg = {"url": "http://x", "model": "m", "system": "S"}
    r = gemma.generate_posts("T", "o", "a", 1, cfg, "", "", True)[0]
    assert (r["headline"], r["subline"], r["points"], r["offer"]) == ("H", "S", "a\nb", "O") and '"headline"' in seen["prompt"]
    gemma.generate_posts("T", "o", "a", 1, cfg)
    assert '"headline"' not in seen["prompt"]                            # off: the model is not asked for poster text


def test_vision_falls_back_to_text_model_and_explains_failure(monkeypatch):
    import httpx
    from app import gemma, relay
    sent = {}
    def fake(url, **k):
        sent["model"] = k["json"]["model"]
        return httpx.Response(200 if sent["model"] != "bad" else 400, json={"message": {"content": " flat photo "}}, request=httpx.Request("POST", url))
    monkeypatch.setattr(relay, "post", fake)
    assert gemma.describe_image({"url": "http://x", "model": "gemma", "vision_model": ""}, b"i") == "flat photo" and sent["model"] == "gemma"
    gemma.describe_image({"url": "http://x", "model": "gemma", "vision_model": "vl"}, b"i")
    assert sent["model"] == "vl"                                          # an explicit vision model still wins
    with pytest.raises(RuntimeError, match="could not read the image"):
        gemma.describe_image({"url": "http://x", "model": "bad", "vision_model": ""}, b"i")


def test_scene_prompt_has_no_text_and_config_exposes_poster_style(env, monkeypatch):
    app, _ = env
    from app import gemma
    a = client(app, "boss", "bosspassword1")
    a.put("/api/settings", json={"poster": {"on": True, "brand": "B", "colors": "#F26B21 #0B2A5B", "footer": "โทร 1"}})
    monkeypatch.setattr(gemma, "generate_posts", lambda t, o, au, n, tc, know, style, poster=False: [
        dict(topic="t", image_prompt="factory scene", caption="c", hashtags="#a", headline="หัวข้อ", subline="", points="", offer="") for _ in range(n)])
    cid = a.post("/api/campaigns", json={"title": "T", "posts": 1}).json()["id"]
    t = a.get(f"/api/campaigns/{cid}/posts/1/md?only=scene").text
    assert t.startswith("factory scene") and "no text" in t and "หัวข้อ" not in t and "POSTER LAYOUT" not in t
    assert a.get("/api/config").json()["poster_cfg"] == {"brand": "B", "colors": "#F26B21 #0B2A5B", "footer": "โทร 1"}


def test_assets_and_visual_note_reach_prompts(env, monkeypatch):
    app, _ = env
    from app import gemma
    a, u = client(app, "boss", "bosspassword1"), client(app, "staff", "staffpassword1")
    up = lambda n, k, d: a.post("/api/assets", files={"file": ("x.png", png())}, data={"name": n, "kind": k, "description": d}).json()["id"]
    logo, man, shirt = up("BRANDMARK", "logo", ""), up("ช่างสมชาย", "person", "Thai man, 30s, short black hair"), up("เสื้อโปโล", "outfit", "navy polo shirt with GURUIT logo on the chest")
    assert u.post("/api/assets", files={"file": ("x.png", png())}).status_code == 403          # only admin manages them
    assert a.post("/api/assets", files={"file": ("x.png", png())}, data={"kind": "weird"}).status_code == 400
    assert [x["name"] for x in u.get("/api/assets").json()] == ["BRANDMARK", "ช่างสมชาย", "เสื้อโปโล"] and u.get(f"/api/assets/{man}/image").status_code == 200
    seen = {}
    monkeypatch.setattr(gemma, "generate_posts", lambda t, o, au, n, tc, know, style, poster=False: seen.update(know=know) or [
        dict(topic="t", image_prompt="factory scene", caption="c", hashtags="#a") for _ in range(n)])
    cid = u.post("/api/campaigns", json={"title": "T", "posts": 1, "note": "bright, friendly, daytime", "assets": [logo, man, shirt, 999]}).json()["id"]
    assert "bright, friendly, daytime" in seen["know"] and "navy polo shirt" in seen["know"]
    camp = u.get(f"/api/campaigns/{cid}").json()
    assert camp["note"] == "bright, friendly, daytime" and camp["asset_ids"] == f"{logo},{man},{shirt}"     # unknown id 999 dropped
    base = f"/api/campaigns/{cid}/posts/1"
    for url in (base + "/md?only=prompt", base + "/md?only=scene", base + "/md"):
        t = u.get(url).text
        assert "bright, friendly, daytime" in t and "short black hair" in t and "navy polo shirt" in t, url
        assert "BRANDMARK" not in t, url                       # the logo is drawn by the page, never described to the image AI
    a.delete(f"/api/assets/{man}")
    assert "short black hair" not in u.get(base + "/md?only=scene").text and u.get(f"/api/assets/{man}/image").status_code == 404


class FakeS3:
    """Directory-backed stand-in for the three boto3 calls backup.py uses."""
    def __init__(self, root): self.root = root; self.puts = []
    def upload_file(self, path, bucket, key):
        d = self.root / key; d.parent.mkdir(parents=True, exist_ok=True); d.write_bytes(Path(path).read_bytes()); self.puts.append(key)
    def download_file(self, bucket, key, path): Path(path).write_bytes((self.root / key).read_bytes())
    def list_objects_v2(self, Bucket, Prefix, **k):
        return {"Contents": [{"Key": p.relative_to(self.root).as_posix()} for p in self.root.rglob("*") if p.is_file() and p.relative_to(self.root).as_posix().startswith(Prefix)]}


def test_cloud_backup_survives_a_wiped_disk(tmp_path, monkeypatch):
    import sqlite3
    from app import backup, db
    for k in ("ENDPOINT", "BUCKET", "KEY_ID", "SECRET"):
        monkeypatch.setenv("BACKUP_S3_" + k, "x")
    cloud, s3 = tmp_path / "cloud", None
    s3 = FakeS3(cloud)
    disk1, disk2 = tmp_path / "disk1", tmp_path / "disk2"
    monkeypatch.setattr(db, "DATA", disk1); backup._sent.clear()
    c = db.conn(); c.execute("INSERT INTO settings(key,value) VALUES('k','keep me')"); c.commit(); c.close()
    (disk1 / "uploads" / "CAM-1").mkdir(parents=True); (disk1 / "uploads" / "CAM-1" / "1.png").write_bytes(b"IMG")
    assert backup.push(s3) == 2 and sorted(s3.puts) == ["ai-content/app.db", "ai-content/uploads/CAM-1/1.png"]
    assert backup.push(s3) == 0                                          # nothing changed: nothing uploaded
    c = db.conn(); c.execute("INSERT INTO settings(key,value) VALUES('k2','v2')"); c.commit(); c.close()
    assert backup.push(s3) == 1                                          # only the database again
    # new server, empty disk
    monkeypatch.setattr(db, "DATA", disk2); backup._sent.clear()
    assert backup.restore(s3) == 2
    rc = sqlite3.connect(disk2 / "app.db"); r = rc.execute("SELECT key,value FROM settings ORDER BY key").fetchall(); rc.close()
    assert r == [("k", "keep me"), ("k2", "v2")] and (disk2 / "uploads/CAM-1/1.png").read_bytes() == b"IMG"
    assert backup.push(s3) == 0                                          # restored files are not sent back up
    assert backup.restore(s3) == 0                                       # an existing local database is never overwritten
    (cloud / "ai-content" / "evil").mkdir(); (cloud / "ai-content" / "evil" / "x").write_bytes(b"1")
    s3.list_objects_v2 = lambda Bucket, Prefix, **k: {"Contents": [{"Key": "ai-content/../../escape.txt"}]}
    (disk2 / "app.db").unlink(); assert backup.restore(s3) == 0 and not (tmp_path / "escape.txt").exists()   # keys cannot leave the data folder
    backup._sent.clear()


def test_auto_campaigns_run_when_due_and_repeat(env, monkeypatch):
    import json, time
    from datetime import datetime, timedelta, timezone
    from app import db, gemma, main
    app, _ = env
    a, u = client(app, "boss", "bosspassword1"), client(app, "staff", "staffpassword1")
    seen = {}
    monkeypatch.setattr(gemma, "generate_posts", lambda t, o, au, n, tc, know, style, poster=False: seen.update(title=t) or [
        dict(topic="t", image_prompt="p", caption="c", hashtags="#a") for _ in range(n)])
    monkeypatch.setattr(gemma, "suggest_title", lambda tc, o, au, know, taken, today: "AI-NAMED " + str(len(taken)))
    soon = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    body = {"title": "", "posts": 1, "objective": "x", "run_at": soon}
    assert u.post("/api/auto", json={**body, "run_at": "2020-01-01T00:00:00+07:00"}).status_code == 400       # past
    assert u.post("/api/auto", json={**body, "run_at": "2030-01-01T00:00:00"}).status_code == 400            # no timezone
    assert u.post("/api/auto", json={**body, "repeat": "hourly"}).status_code == 400
    one = u.post("/api/auto", json=body).json()["id"]                           # blank title: the AI names it
    rep = u.post("/api/auto", json={**body, "title": "My own", "repeat": "daily"}).json()["id"]
    assert [x["id"] for x in u.get("/api/auto").json()] == [one, rep] and a.get("/api/auto").status_code == 200
    c = db.conn(); main.run_auto_due(c); time.sleep(.3)
    assert c.execute("SELECT status FROM auto_campaigns WHERE id=?", (one,)).fetchone()[0] == "pending"     # not due yet
    past = (datetime.now(timezone.utc) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    c.execute("UPDATE auto_campaigns SET run_at=?", (past,)); c.commit()
    main.run_auto_due(c)
    for _ in range(200):
        rows = {r["id"]: r for r in c.execute("SELECT * FROM auto_campaigns")}
        if rows[one]["status"] == "done" and rows[rep]["status"] == "pending" and rows[rep]["campaign_id"]:
            break
        time.sleep(.1)
    assert rows[one]["status"] == "done" and rows[one]["campaign_id"], rows[one]["error"]
    titles = {r["id"]: r["title"] for r in c.execute("SELECT id,title FROM campaigns")}
    assert sorted(titles.values()) == ["AI-NAMED 0", "My own"] or sorted(titles.values()) == ["AI-NAMED 1", "My own"]
    assert rows[rep]["status"] == "pending" and rows[rep]["run_at"] > past and rows[rep]["error"] == ""    # daily job moved to the future
    assert u.get(f"/api/campaigns/{rows[one]['campaign_id']}").status_code == 200                           # owned by the scheduling user
    monkeypatch.setattr(gemma, "suggest_title", lambda *x: (_ for _ in ()).throw(RuntimeError("ollama down")))
    bad = u.post("/api/auto", json=body).json()["id"]
    c.execute("UPDATE auto_campaigns SET run_at=? WHERE id=?", (past, bad)); c.commit(); main.run_auto_due(c)
    for _ in range(200):
        r = c.execute("SELECT * FROM auto_campaigns WHERE id=?", (bad,)).fetchone()
        if r["status"] != "running" and r["status"] != "pending":
            break
        time.sleep(.1)
    assert r["status"] == "failed" and "ollama down" in r["error"]
    assert u.delete(f"/api/auto/{bad}").status_code == 200 and client(app, "boss", "bosspassword1").delete(f"/api/auto/{rep}").status_code == 200


def test_facebook_exchange_saves_a_page_token_that_never_expires(env, monkeypatch):
    import httpx
    from app import facebook
    app, _ = env
    a, u = client(app, "boss", "bosspassword1"), client(app, "staff", "staffpassword1")
    calls = []
    def fake_get(url, params=None, **k):
        calls.append(url.rsplit("/", 1)[-1])
        j = {"oauth/access_token": {"access_token": "LONGUSER"},
             "accounts": {"data": [{"id": "111", "name": "Other", "access_token": "TOK-OTHER"}, {"id": "222", "name": "Guru", "access_token": "PAGE-FOREVER"}]},
             "debug_token": {"data": {"expires_at": 0, "is_valid": True, "scopes": ["pages_manage_posts"]}}}[("oauth/access_token" if "oauth" in url else calls[-1])]
        assert (params.get("client_secret") == "SECRET99" or "debug_token" in url or params.get("access_token") in ("LONGUSER", "APPID|SECRET99"))
        return httpx.Response(200, json=j, request=httpx.Request("GET", url))
    monkeypatch.setattr(httpx, "get", fake_get)
    body = {"app_id": "123", "app_secret": "SECRET99", "user_token": "U" * 30, "page_id": "222"}
    assert u.post("/api/facebook/exchange", json=body).status_code == 403
    assert a.post("/api/facebook/exchange", json={**body, "app_id": ""}).status_code == 422                 # a blank field is still refused
    r = a.post("/api/facebook/exchange", json=body)
    assert r.status_code == 200 and r.json() == {"page_id": "222", "name": "Guru", "never_expires": True, "valid": True, "scopes": ["pages_manage_posts"]}
    assert "PAGE-FOREVER" not in r.text and "SECRET99" not in a.get("/api/settings").text            # the token never goes back to the browser
    assert facebook.pick() == ("222", "PAGE-FOREVER")                                                # but it is what posting uses
    bad = a.post("/api/facebook/exchange", json={**body, "page_id": "999"})
    assert bad.status_code == 502 and "Other (111), Guru (222)" in bad.json()["detail"] and "SECRET99" not in bad.text


def test_update_status_and_apply_with_a_real_git_remote(tmp_path, monkeypatch):
    import subprocess
    from app import update
    if not update.shutil.which("git"):
        pytest.skip("git not installed")
    g = lambda cwd, *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout
    remote, mine, other = tmp_path / "remote.git", tmp_path / "mine", tmp_path / "other"
    g(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    g(tmp_path, "clone", "-q", str(remote), str(mine)); (mine / "requirements.txt").write_text("")
    g(mine, "add", "."); g(mine, "commit", "-qm", "first"); g(mine, "push", "-q", "origin", "HEAD:main"); g(mine, "branch", "-u", "origin/main")
    monkeypatch.setattr(update, "ROOT", mine)
    s = update.status()
    assert s["ok"] and s["behind"] == 0 and s["subject"] == "first"
    g(tmp_path, "clone", "-q", str(remote), str(other)); (other / "new.txt").write_text("x")
    g(other, "add", "."); g(other, "commit", "-qm", "second change"); g(other, "push", "-q", "origin", "HEAD:main")
    s = update.status()
    assert s["behind"] == 1 and s["incoming"] == ["second change"] and not s["dirty"]
    monkeypatch.delenv("AIC_LAUNCHER", raising=False)
    import sqlite3
    from app import db
    (tmp_path / "d").mkdir(); sq = sqlite3.connect(tmp_path / "d" / "app.db"); sq.execute("create table t(x)"); sq.execute("insert into t values ('kept')"); sq.commit(); sq.close()
    monkeypatch.setattr(db, "DATA", tmp_path / "d")
    r = update.apply()
    assert r["restarting"] is False and (mine / "new.txt").exists() and update.status()["behind"] == 0       # no launcher: pulled, no self-kill
    snap = list((tmp_path / "d" / "backups").glob("app-*.db"))
    assert len(snap) == 1 and sqlite3.connect(snap[0]).execute("select x from t").fetchone() == ("kept",)     # the database was copied before the code changed
    (mine / "requirements.txt").write_text("local edit"); (other / "requirements.txt").write_text("remote edit")
    g(other, "add", "."); g(other, "commit", "-qm", "third"); g(other, "push", "-q", "origin", "HEAD:main")
    assert update.status()["dirty"]
    with pytest.raises(RuntimeError):
        update.apply()                                                                                       # local edits: refused, nothing lost
    assert (mine / "requirements.txt").read_text() == "local edit"
    monkeypatch.setattr(update, "ROOT", tmp_path / "nogit"); (tmp_path / "nogit").mkdir()
    assert update.status() == {"ok": False, "why": "no-repo"}


def test_update_endpoint_is_admin_only(env):
    app, _ = env
    a, u = client(app, "boss", "bosspassword1"), client(app, "staff", "staffpassword1")
    assert u.get("/api/update").status_code == 403 and u.post("/api/update").status_code == 403
    assert a.get("/api/update").status_code == 200


def test_local_autologin_is_this_pc_only(env, monkeypatch):
    app, _ = env
    mk = lambda host="127.0.0.1:8123", ip="127.0.0.1": TestClient(app, base_url="http://" + host, client=(ip, 50000))
    assert mk().get("/api/config").status_code == 401                      # off unless started by start.cmd or LOCAL_AUTOLOGIN=1
    monkeypatch.setenv("LOCAL_AUTOLOGIN", "1")
    r = mk().get("/api/config")
    assert r.status_code == 200 and r.json()["role"] == "admin" and r.json()["username"] == "boss" and r.json()["auto"] is True
    assert mk("localhost:8123").get("/api/config").status_code == 200 and mk("[::1]:8123", "::1").get("/api/config").status_code == 200
    assert mk(ip="192.168.1.50").get("/api/config").status_code == 401                          # another PC on the LAN must log in
    assert mk("192.168.1.10:8123").get("/api/config").status_code == 401                        # LAN address in the Host header
    assert mk("evil.example.com").get("/api/config").status_code == 401                         # DNS rebinding / tunnel hostname
    for h in ("x-forwarded-for", "cf-connecting-ip", "forwarded", "via"):                       # a tunnel connects from 127.0.0.1 too
        assert mk().get("/api/config", headers={h: "8.8.8.8"}).status_code == 401, h
    assert mk().post("/api/campaigns", json={"title": "x"}, headers={"origin": "https://evil.example.com"}).status_code == 403   # cross-site writes still refused
    c = mk(); c.post("/api/login", json={"username": "staff", "password": "staffpassword1"})
    assert c.get("/api/config").json()["username"] == "staff" and c.get("/api/config").json()["auto"] is False   # a real login still wins
    monkeypatch.setenv("LOCAL_AUTOLOGIN", "0")
    assert mk().get("/api/config").status_code == 401


def test_moved_data_folder_still_finds_images(env, tmp_path, monkeypatch):
    import shutil
    from app import db
    app, _ = env
    a = client(app, "boss", "bosspassword1")
    from app import gemma
    monkeypatch.setattr(gemma, "generate_posts", lambda t, o, au, n, tc, know, style, poster=False: [dict(topic="t", image_prompt="p", caption="c", hashtags="#a")])
    cid = a.post("/api/campaigns", json={"title": "T", "posts": 1}).json()["id"]
    a.post(f"/api/campaigns/{cid}/posts/1/image", files={"file": ("x.png", png())})
    old = db.DATA; new = tmp_path / "moved"
    c = db.conn(); c.close()
    shutil.copytree(old, new, ignore=shutil.ignore_patterns("*.db-wal", "*.db-shm")); shutil.rmtree(old / "uploads")      # old folder is gone
    monkeypatch.setattr(db, "DATA", new)
    assert a.get(f"/api/campaigns/{cid}/posts/1/image").status_code == 200                                              # stored absolute path re-anchored


def test_move_data_folder_copies_everything_and_points_the_next_start(env, tmp_path, monkeypatch):
    import sqlite3
    from app import db, storage
    app, _ = env
    home = tmp_path / "home"; home.mkdir()
    monkeypatch.setenv("AIC_HOME", str(home)); monkeypatch.setenv("AIC_LAUNCHER", "start")
    monkeypatch.delenv("AIC_DATA_PINNED", raising=False)
    a, u = client(app, "boss", "bosspassword1"), client(app, "staff", "staffpassword1")
    cid = a.post("/api/campaigns", json={"title": "T", "posts": 1}).json()["id"]
    assert a.post(f"/api/campaigns/{cid}/posts/1/image", files={"file": ("x.png", png())}).status_code == 200
    info = a.get("/api/storage").json()
    assert info["can_move"] and info["data"] == str(db.DATA.resolve()) and any(p["name"] == "รูปโพสต์" and p["size"] > 0 for p in info["parts"])
    assert u.get("/api/storage").status_code == 403 and u.post("/api/storage/move", json={"path": "x"}).status_code == 403
    new = tmp_path.parent / (tmp_path.name + "-moved")
    monkeypatch.setattr("threading.Timer", lambda *x, **k: type("T", (), {"start": lambda s: None})())    # no real restart in a test
    assert a.post("/api/storage/move", json={"path": str(new)}).status_code == 200
    assert (home / "datadir.txt").read_text(encoding="utf-8") == str(new.resolve())
    assert list((new / "uploads" / cid).glob("*.png")) and db.DATA.joinpath("uploads", cid).exists()      # copied, original kept
    assert sqlite3.connect(new / "app.db").execute("select count(*) from campaigns").fetchone()[0] == 1
    for bad in ("relative/dir", str(db.DATA / "sub"), str(new), str(storage.update.ROOT / "d"), ""):
        assert a.post("/api/storage/move", json={"path": bad}).status_code == 400, bad
    monkeypatch.setenv("AIC_DATA_PINNED", "1")
    assert not a.get("/api/storage").json()["can_move"] and a.post("/api/storage/move", json={"path": str(tmp_path.parent / "zz")}).status_code == 400


def test_several_facebook_pages_each_post_picks_one(env, monkeypatch):
    from app import db, facebook
    app, _ = env
    a, u = client(app, "boss", "bosspassword1"), client(app, "staff", "staffpassword1")
    sent = []
    monkeypatch.setattr(facebook, "publish_photo", lambda path, cap, page_id="": sent.append(page_id) or "FB" + page_id)
    two = [{"page_id": "111", "name": "สาขา 1", "key": "T1"}, {"page_id": "222", "name": "สาขา 2", "key": "T2"}]
    assert a.put("/api/settings", json={"facebook": two}).status_code == 200
    assert a.put("/api/settings", json={"facebook": [{**two[0], "key": ""}, {**two[1], "key": ""}]}).status_code == 200   # blank keeps each token by page id
    assert [x["name"] for x in u.get("/api/config").json()["pages"]] == ["สาขา 1", "สาขา 2"] and "T1" not in u.get("/api/config").text
    assert facebook.pick("222") == ("222", "T2")
    with pytest.raises(RuntimeError):
        facebook.pick()                                    # two Pages and no choice: never guess
    cid = u.post("/api/campaigns", json={"title": "T", "posts": 2}).json()["id"]
    for n in (1, 2):
        base = f"/api/campaigns/{cid}/posts/{n}"
        assert u.post(base + "/image", files={"file": ("x.png", png())}).status_code == 200
        assert u.post(base + "/submit").status_code == 200 and a.post(base + "/approve").status_code == 200
    b1, b2 = f"/api/campaigns/{cid}/posts/1", f"/api/campaigns/{cid}/posts/2"
    assert a.post(b1 + "/publish").status_code == 409 and sent == []                                   # no Page chosen yet
    assert a.post(b1 + "/schedule", json={"at": "2099-01-01T00:00:00+00:00"}).status_code == 409
    assert u.put(b1 + "/page", json={"page_id": "222"}).status_code == 403                             # only admins choose
    assert a.put(b1 + "/page", json={"page_id": "999"}).status_code == 400                             # not a linked Page
    assert a.put(b1 + "/page", json={"page_id": "222"}).status_code == 200 and a.put(b2 + "/page", json={"page_id": "111"}).status_code == 200
    assert a.get(f"/api/campaigns/{cid}").json()["posts"][0]["page_id"] == "222"
    assert a.post(b1 + "/publish").status_code == 200 and a.post(b2 + "/publish").status_code == 200
    assert sent == ["222", "111"]
    posts = a.get(f"/api/campaigns/{cid}").json()["posts"]
    assert [x["page_id"] for x in posts] == ["222", "111"] and a.put(b1 + "/page", json={"page_id": "111"}).status_code == 409   # locked once posted


def test_old_single_page_settings_still_load(env):
    from app import db
    app, _ = env
    a = client(app, "boss", "bosspassword1")
    c = db.conn(); c.execute("INSERT INTO settings(key,value) VALUES('all', ?)", ('{"facebook": {"page_id": "5", "key": "OLD"}}',)); c.commit()
    f = a.get("/api/settings").json()["facebook"]
    assert len(f) == 1 and f[0]["page_id"] == "5" and f[0]["key_set"] is True and f[0]["key"] is None
    assert a.get("/api/config").json()["pages"] == [{"id": "5", "name": "5"}]


def test_image_vendors_send_their_own_wire_format(monkeypatch):
    import base64, httpx
    from app import imagegen
    seen = []
    def reply(code, j=None, content=b""):
        return httpx.Response(code, json=j, request=httpx.Request("POST", "http://x")) if j is not None else httpx.Response(code, content=content, request=httpx.Request("GET", "http://x"))
    img = png()
    def fake_post(url, **k):
        seen.append((url, k))
        if "interactions" in url:
            return reply(200, {"steps": [{"type": "user_input"}, {"type": "model_output", "content": [{"type": "text", "text": "ok"}, {"type": "image", "data": base64.b64encode(img).decode()}]}]})
        return reply(200, {"data": [{"url": "http://cdn/x.png"}]}) if "ideogram" in url else reply(400, {"error": "bad key"})
    monkeypatch.setattr(httpx, "post", fake_post)
    monkeypatch.setattr(httpx, "get", lambda url, **k: reply(200, content=img))
    base = {"base_url": "", "model": "nano", "key": "K1", "size": "1024x1024"}
    assert imagegen.generate({**base, "provider": "gemini"}, "ภาพโรงงาน", "1080x1350") == img
    url, k = seen[-1]
    assert url == "https://generativelanguage.googleapis.com/v1beta/interactions" and k["headers"]["x-goog-api-key"] == "K1"
    assert k["json"]["model"] == "nano" and k["json"]["input"][0]["text"] == "ภาพโรงงาน" and k["json"]["response_format"]["aspect_ratio"] == "4:5"
    assert imagegen.generate({**base, "provider": "ideogram", "model": ""}, "p", "1024x1024") == img            # no model needed
    url, k = seen[-1]
    assert url == "https://api.ideogram.ai/v2/image/generate/ideogram-3" and k["headers"] == {"Api-Key": "K1"} and k["files"]["resolution"] == (None, "1024x1024")
    assert imagegen.ready({**base, "provider": "gemini"}) and not imagegen.ready({**base, "provider": "gemini", "model": ""}) and not imagegen.ready({**base, "provider": "openai"})
    with pytest.raises(RuntimeError, match="HTTP 400: .*bad key"):                                           # the vendor's reason reaches the user
        imagegen.generate({**base, "provider": "openai", "base_url": "http://x/v1"}, "p", "1024x1024")
    monkeypatch.setattr(httpx, "post", lambda url, **k: reply(200, {"steps": [{"type": "model_output", "content": [{"type": "text", "text": "no"}]}]}))
    with pytest.raises(RuntimeError, match="did not return an image"):
        imagegen.generate({**base, "provider": "gemini"}, "p", "1024x1024")
    monkeypatch.setattr(httpx, "post", lambda url, **k: reply(200, {"data": [{"url": None}]}))
    with pytest.raises(RuntimeError, match="safety"):
        imagegen.generate({**base, "provider": "ideogram"}, "p", "1024x1024")


def test_style_suffix_can_hold_a_long_poster_prompt(env):
    app, _ = env
    a = client(app, "boss", "bosspassword1")
    st = {"id": "s1", "name": "Guru IT", "size": "1024x1024", "suffix": "p" * 20000, "negative": "n" * 5000}
    assert a.put("/api/settings", json={"styles": [st]}).status_code == 200
    assert a.put("/api/settings", json={"styles": [{**st, "suffix": "p" * 50001}]}).status_code == 422


def test_loose_inputs_are_fixed_instead_of_rejected(env):
    app, _ = env
    a = client(app, "boss", "bosspassword1")
    st = {"id": "s1", "name": "n", "suffix": "", "negative": ""}
    r = a.put("/api/settings", json={"styles": [{**st, "size": "1024 × 1024"}, {**st, "id": "s2", "size": "banana"}, {**st, "id": "s3", "size": "1080X1350"}],
                                     "image": {"size": "1024*768"}, "facebook": [{"page_id": "id: 123 45", "key": "T"}]})
    assert r.status_code == 200
    g = a.get("/api/settings").json()
    assert [s["size"] for s in g["styles"]] == ["1024x1024", "1024x1024", "1080x1350"] and g["image"]["size"] == "1024x768"
    assert g["facebook"][0]["page_id"] == "12345"


def test_cancel_throws_the_ai_answer_away(env, monkeypatch):
    from app import gemma
    app, _ = env
    a = client(app, "boss", "bosspassword1")
    monkeypatch.setattr(gemma, "generate_posts", lambda t, o, au, n, tc, know, style, poster=False: [
        dict(topic="t", image_prompt="p", caption="c", hashtags="#a") for _ in range(n)])
    monkeypatch.setattr(gemma, "suggest_title", lambda *x: "T")
    body = {"title": "x", "posts": 1, "objective": "o"}
    assert a.post("/api/cancel/J1").status_code == 200
    r = a.post("/api/campaigns", json=body, headers={"x-job": "J1"})
    assert r.status_code == 499 and a.get("/api/campaigns").json() == []                # nothing was saved
    assert a.post("/api/campaigns", json=body, headers={"x-job": "J1"}).status_code == 200      # a cancel is used once
    assert a.post("/api/campaigns", json=body).status_code == 200                       # no job id: never cancelled


def test_gemini_model_list_shows_only_image_models(env, monkeypatch):
    import httpx
    app, _ = env
    a = client(app, "boss", "bosspassword1")
    assert a.get("/api/image/models").status_code == 400            # default provider is not gemini
    assert a.put("/api/settings", json={"image": {"provider": "gemini", "key": "K1", "model": "x"}}).status_code == 200
    seen = []
    def fake_get(url, **k):
        seen.append((url, k["headers"]))
        return httpx.Response(200, json={"models": [{"name": "models/gemini-2.5-flash"}, {"name": "models/gemini-3-flash-image"}, {"name": "models/imagen-4"}]}, request=httpx.Request("GET", url))
    monkeypatch.setattr(httpx, "get", fake_get)
    r = a.get("/api/image/models")
    assert r.json() == {"models": ["gemini-3-flash-image"]}, r.text   # Imagen models are hidden: the app cannot call them
    assert seen[0][1]["x-goog-api-key"] == "K1" and "/v1beta/models" in seen[0][0]
    monkeypatch.setattr(httpx, "get", lambda url, **k: httpx.Response(403, text="API key not valid", request=httpx.Request("GET", url)))
    r = a.get("/api/image/models")
    assert r.status_code == 502 and "API key not valid" in r.text


def test_cli_image_source_runs_the_command_and_takes_the_new_image(env, monkeypatch, tmp_path):
    import sys
    app, _ = env
    a = client(app, "boss", "bosspassword1")
    script = tmp_path / "fake.py"
    script.write_text("import sys, pathlib\nfrom PIL import Image\n"
                      "pathlib.Path('seen.txt').write_text(sys.stdin.buffer.read().decode('utf-8'), encoding='utf-8')\n"
                      "Image.new('RGB', (8, 8), 'red').save('out.png')\n", encoding="utf-8")
    cid = a.post("/api/campaigns", json={"title": "T", "posts": 1}).json()["id"]
    base = f"/api/campaigns/{cid}/posts/1"
    assert a.post(base + "/generate-image?source=cli").status_code == 403           # a hosted copy never runs commands
    cf = a.get("/api/config").json()["cli"]
    assert cf["local"] is False and "codex" in cf["presets"]["codex"]
    monkeypatch.setenv("LOCAL_AUTOLOGIN", "1")
    out = tmp_path / "o"
    ok = {"tool": "custom", "command": f'"{sys.executable}" "{script}"', "out": str(out), "wait": "30"}      # "30" is fixed to the number 30
    assert a.put("/api/settings", json={"image_cli": ok}).status_code == 200
    assert a.post(base + "/generate-image?source=cli").status_code == 200
    assert "Description:" in (out / "seen.txt").read_text(encoding="utf-8")         # the prompt arrived on stdin, with the lead-in
    assert a.get(base + "/image").status_code == 200
    # the command ran but saved nothing, and a program that is not installed: both say why
    quiet = tmp_path / "quiet.py"; quiet.write_text("print('hello')\n")
    a.put("/api/settings", json={"image_cli": {**ok, "command": f'"{sys.executable}" "{quiet}"', "out": str(tmp_path / "o2")}})
    r = a.post(base + "/generate-image?source=cli")
    assert r.status_code == 502 and "no new image" in r.text and "hello" in r.text, r.text
    a.put("/api/settings", json={"image_cli": {**ok, "command": "nosuchtool-xyz --go"}})
    r = a.post(base + "/generate-image?source=cli")
    assert r.status_code == 502 and "not found" in r.text, r.text


def test_auto_images_run_after_a_campaign_stop_retry_and_not_ready(env, monkeypatch):
    import threading, time
    from app import imagegen, gemma
    app, _ = env
    a = client(app, "boss", "bosspassword1")
    monkeypatch.setattr(gemma, "generate_posts", lambda t, o, au, n, tc, know, style, poster=False: [
        dict(topic="t", image_prompt=f"IMG-{i}", caption="c", hashtags="#a") for i in range(n)])
    monkeypatch.setattr(gemma, "suggest_title", lambda *x: "T")
    def wait_done(cid):
        for _ in range(200):
            j = a.get(f"/api/campaigns/{cid}").json()
            if j["auto_images"]["state"] != "running":
                return j
            time.sleep(0.05)
        raise AssertionError("auto images never finished")
    # off by default: nothing is queued
    cid0 = a.post("/api/campaigns", json={"title": "x", "posts": 1}).json()["id"]
    assert a.get(f"/api/campaigns/{cid0}").json()["auto_images"] is None
    # on: every post gets an image, a failing one stays waiting and says why
    def fake(c, prompt, size):
        if "IMG-1" in prompt:
            raise RuntimeError("boom")
        return png()
    monkeypatch.setattr(imagegen, "generate", fake)
    a.put("/api/settings", json={"image": {"base_url": "http://ext/v1", "model": "m", "key": "K"}, "auto_image": "api"})
    cid = a.post("/api/campaigns", json={"title": "x", "posts": 3}).json()["id"]
    j = wait_done(cid)
    assert j["auto_images"]["state"] == "done" and "boom" in j["auto_images"]["errors"][0]
    assert [p["status"] for p in j["posts"]] == ["IMAGE_UPLOADED", "WAITING_FOR_IMAGE", "IMAGE_UPLOADED"]
    # retry makes only the post that is still waiting
    monkeypatch.setattr(imagegen, "generate", lambda c, prompt, size: png())
    assert a.post(f"/api/campaigns/{cid}/auto-images").status_code == 200
    j = wait_done(cid)
    assert j["auto_images"]["total"] == 1 and all(p["status"] == "IMAGE_UPLOADED" for p in j["posts"])
    # stop: the image being made finishes, the rest are skipped
    started, gate = threading.Event(), threading.Event()
    def slow(c, prompt, size):
        started.set(); gate.wait(5)
        return png()
    monkeypatch.setattr(imagegen, "generate", slow)
    cid2 = a.post("/api/campaigns", json={"title": "x", "posts": 3}).json()["id"]
    assert started.wait(5)
    assert a.post(f"/api/campaigns/{cid2}/auto-images/stop").status_code == 200
    gate.set()
    j = wait_done(cid2)
    assert j["auto_images"]["state"] == "stopped" and [p["status"] for p in j["posts"]] == ["IMAGE_UPLOADED", "WAITING_FOR_IMAGE", "WAITING_FOR_IMAGE"]
    # a source that is not set up is reported, never a silent nothing; the campaign itself is still made
    a.put("/api/settings", json={"auto_image": "cli"})
    cid3 = a.post("/api/campaigns", json={"title": "x", "posts": 1}).json()["id"]
    assert a.get(f"/api/campaigns/{cid3}").json()["auto_images"]["state"] == "not_ready"


def test_web_image_picks_up_a_new_file_from_the_watched_folder(env, monkeypatch, tmp_path):
    import os, time
    app, _ = env
    a = client(app, "boss", "bosspassword1")
    cid = a.post("/api/campaigns", json={"title": "T", "posts": 1}).json()["id"]
    base = f"/api/campaigns/{cid}/posts/1/web-image"
    assert a.post(base + "/start").status_code == 403 and a.get(base).status_code == 403      # a hosted copy has no user folder
    monkeypatch.setenv("LOCAL_AUTOLOGIN", "1")
    folder = tmp_path / "pics"; folder.mkdir()
    old = folder / "old.png"; old.write_bytes(png())
    os.utime(old, (time.time() - 3600,) * 2)
    os.utime(folder, None)
    assert a.put("/api/settings", json={"web_folder": f'  "{folder}"  '}).status_code == 200      # pasted with quotes from Copy as path
    assert a.get("/api/config").json()["web_folder"] == str(folder)
    assert a.get(base).json() == {"found": False}                  # nothing is watched until the button starts it
    assert a.post(base + "/start").status_code == 200
    assert a.get(base).json() == {"found": False}                  # the old picture is ignored
    (folder / "notes.txt").write_text("x")
    (folder / "fake.png").write_bytes(b"not an image")
    new = folder / "apple.png"; new.write_bytes(png())
    assert a.get(base).json() == {"found": False}                  # written less than 1.5 s ago: maybe still being saved
    time.sleep(1.7)
    assert a.get(base).json() == {"found": True}                   # the real image is used; the text file and the broken png are skipped
    assert a.get(f"/api/campaigns/{cid}/posts/1/image").status_code == 200
    assert a.get(base).json() == {"found": False}                  # one pick-up per start


def test_cli_prompt_as_argument_cmd_refusal_and_late_image(tmp_path):
    import os, sys, time
    from app import imagegen
    def cfg(command, wait=30, tool="custom"):
        return {"tool": tool, "command": command, "out": str(tmp_path / "o"), "watch": "", "wait": wait}
    # {prompt} mode: the text lands in the argument, with quotes, & and newlines intact, and nothing reads stdin
    script = tmp_path / "arg.py"
    script.write_text("import sys, pathlib\nfrom PIL import Image\npathlib.Path('arg.txt').write_text(sys.argv[1], encoding='utf-8')\nImage.new('RGB', (4, 4), 'blue').save('a.png')\n", encoding="utf-8")
    cmd = f'"{sys.executable}" "{script}" "{{prompt}}"'
    nasty = 'say "hi" & calc.exe | echo %PATH%\nnext line {out}'
    assert imagegen.run_cli(cfg(cmd), nasty, tmp_path / "d")[:4] == b"\x89PNG"
    got = (tmp_path / "o" / "arg.txt").read_text(encoding="utf-8")
    assert nasty in got and "Description:" in got and not (tmp_path / "o" / "calc.exe").exists()
    # a .cmd program is refused in {prompt} mode: cmd.exe would read the & and |
    if os.name == "nt":
        bat = tmp_path / "tool.cmd"; bat.write_text("@echo off\r\n")
        try:
            imagegen.run_cli(cfg(f'"{bat}" "{{prompt}}"'), "x", tmp_path / "d")
            raise AssertionError("a .cmd with {prompt} must be refused")
        except RuntimeError as e:
            assert ".cmd" in str(e)
    # the tool saves the image then hangs: the image is still used; with no image the timeout is reported
    slow = tmp_path / "slow.py"
    slow.write_text("import time\nfrom PIL import Image\nImage.new('RGB', (4, 4), 'green').save('late.png')\ntime.sleep(60)\n", encoding="utf-8")
    t0 = time.time()
    assert imagegen.run_cli(cfg(f'"{sys.executable}" "{slow}"', wait=3), "x", tmp_path / "d")[:4] == b"\x89PNG"
    assert time.time() - t0 < 20
    hang = tmp_path / "hang.py"; hang.write_text("import time\ntime.sleep(60)\n")
    try:
        imagegen.run_cli({**cfg(f'"{sys.executable}" "{hang}"', wait=2), "out": str(tmp_path / "o3")}, "x", tmp_path / "d")
        raise AssertionError("expected a timeout error")
    except RuntimeError as e:
        assert "did not finish in 2 s" in str(e)

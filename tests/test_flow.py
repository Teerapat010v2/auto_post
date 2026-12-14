import io, os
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
    monkeypatch.setattr(gemma, "generate_posts", lambda t, o, a, n: [
        dict(topic="t", image_prompt="p", caption="cap", hashtags="#a") for _ in range(n)])
    calls = []
    monkeypatch.setattr(facebook, "publish_photo", lambda path, cap: calls.append(path) or "FB1")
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

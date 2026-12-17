import os, sqlite3
from pathlib import Path

DATA = Path(os.environ.get("DATA_DIR", "data"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL,
  pw_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN('admin','user')),
  fails INTEGER NOT NULL DEFAULT 0, locked_until REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS campaigns(id TEXT PRIMARY KEY, title TEXT NOT NULL, objective TEXT,
  audience TEXT, style_id TEXT, owner_id INTEGER NOT NULL REFERENCES users(id), created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS posts(id INTEGER PRIMARY KEY, campaign_id TEXT NOT NULL REFERENCES campaigns(id),
  n INTEGER NOT NULL, topic TEXT, image_prompt TEXT, caption TEXT, hashtags TEXT, image_path TEXT,
  status TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1, approved_version INTEGER, approved_by INTEGER,
  fb_post_id TEXT, error TEXT, scheduled_at TEXT, UNIQUE(campaign_id, n));
CREATE TABLE IF NOT EXISTS examples(id INTEGER PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
  style_id TEXT NOT NULL DEFAULT '', path TEXT NOT NULL, on_ INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS assets(id INTEGER PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'other',
  description TEXT NOT NULL DEFAULT '', path TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS auto_campaigns(id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL, spec TEXT NOT NULL,
  run_at TEXT NOT NULL, repeat TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'pending', error TEXT NOT NULL DEFAULT '',
  campaign_id TEXT NOT NULL DEFAULT '', created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit(ts TEXT DEFAULT CURRENT_TIMESTAMP, user_id INTEGER, action TEXT, detail TEXT);
"""

def local(p) -> Path:
    """Stored paths are absolute. After the data folder is moved (new install, restore on another disk) re-anchor them under DATA."""
    q = Path(p)
    if q.exists():
        return q
    parts = q.parts
    for i, x in enumerate(parts):
        if x in ("uploads", "examples", "assets"):
            return DATA.joinpath(*parts[i:])
    return q

_ready = set()      # data dirs whose schema/migrations already ran in this process (they ran on every request before)

def conn():
    DATA.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DATA / "app.db", timeout=10)
    c.row_factory = sqlite3.Row
    if str(DATA) in _ready:
        return c
    c.executescript(SCHEMA)
    if "style_id" not in [r[1] for r in c.execute("PRAGMA table_info(campaigns)")]:
        c.execute("ALTER TABLE campaigns ADD COLUMN style_id TEXT")
    if "scheduled_at" not in [r[1] for r in c.execute("PRAGMA table_info(posts)")]:
        c.execute("ALTER TABLE posts ADD COLUMN scheduled_at TEXT")
    hc = [r[1] for r in c.execute("PRAGMA table_info(campaigns)")]
    for col in ("note", "asset_ids"):       # short visual brief + ids of the logo/person/outfit assets chosen for the campaign
        if col not in hc:
            c.execute(f"ALTER TABLE campaigns ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
    have = [r[1] for r in c.execute("PRAGMA table_info(posts)")]
    for col in ("headline", "subline", "points", "offer", "page_id"):        # poster text; page_id = Facebook Page chosen for this post
        if col not in have:
            c.execute(f"ALTER TABLE posts ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
    _ready.add(str(DATA))
    return c

def audit(c, user_id, action, detail=""):
    c.execute("INSERT INTO audit(user_id,action,detail) VALUES(?,?,?)", (user_id, action, detail))

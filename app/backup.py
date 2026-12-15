"""Cloud copy of the data folder so a host with a wiped disk (free Render) keeps campaigns, settings and images.
Any S3-compatible bucket (Backblaze B2, Cloudflare R2, Supabase Storage, AWS S3). Off unless BACKUP_S3_* are set.
shortcut: copies are pushed every ~45s and on shutdown, so a hard crash can lose the last minute; files deleted here stay in the bucket (harmless orphans)."""
import os, sqlite3, tempfile, threading, time
from pathlib import Path
from . import db

DIRS = ("uploads", "examples", "assets")
INTERVAL = 45
state = {"last": 0.0, "error": ""}
_sent: dict[str, tuple] = {}
_lock = threading.Lock()

def enabled() -> bool:
    return all(os.environ.get(k) for k in ("BACKUP_S3_ENDPOINT", "BACKUP_S3_BUCKET", "BACKUP_S3_KEY_ID", "BACKUP_S3_SECRET"))

def client():
    import boto3
    return boto3.client("s3", endpoint_url=os.environ["BACKUP_S3_ENDPOINT"], aws_access_key_id=os.environ["BACKUP_S3_KEY_ID"],
                        aws_secret_access_key=os.environ["BACKUP_S3_SECRET"], region_name=os.environ.get("BACKUP_S3_REGION") or "us-east-1")

def prefix() -> str:
    return os.environ.get("BACKUP_PREFIX", "ai-content/").rstrip("/") + "/"

def restore(s3=None):
    """Boot: when the local database is missing, pull the last copy from the bucket. Never overwrites an existing local database."""
    if not enabled() or (db.DATA / "app.db").exists():
        return 0
    s3, n, tok = s3 or client(), 0, None
    while True:
        r = s3.list_objects_v2(Bucket=os.environ["BACKUP_S3_BUCKET"], Prefix=prefix(), **({"ContinuationToken": tok} if tok else {}))
        for o in r.get("Contents", []):
            rel = o["Key"][len(prefix()):]
            dst = (db.DATA / rel).resolve()
            if not rel or not dst.is_relative_to(db.DATA.resolve()):
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            s3.download_file(os.environ["BACKUP_S3_BUCKET"], o["Key"], str(dst))
            _sent[rel] = (dst.stat().st_mtime_ns, dst.stat().st_size)      # already in the bucket: do not upload it back
            n += 1
        tok = r.get("NextContinuationToken")
        if not tok:
            return n

def push(s3=None):
    """One pass: a consistent copy of the database (when it changed) plus any new or changed image files."""
    if not enabled():
        return 0
    with _lock:
        s3, bucket, n = s3 or client(), os.environ["BACKUP_S3_BUCKET"], 0
        try:
            src = db.DATA / "app.db"
            if src.exists():
                stamp = (src.stat().st_mtime_ns, src.stat().st_size)
                if _sent.get("app.db") != stamp:
                    with tempfile.TemporaryDirectory() as t:
                        snap = Path(t) / "app.db"
                        a, b = sqlite3.connect(src), sqlite3.connect(snap)
                        a.backup(b); a.close(); b.close()
                        s3.upload_file(str(snap), bucket, prefix() + "app.db")
                    _sent["app.db"] = stamp; n += 1
            for d in DIRS:
                for f in (db.DATA / d).rglob("*") if (db.DATA / d).exists() else []:
                    if f.is_file():
                        rel, st = f.relative_to(db.DATA).as_posix(), (f.stat().st_mtime_ns, f.stat().st_size)
                        if _sent.get(rel) != st:
                            s3.upload_file(str(f), bucket, prefix() + rel); _sent[rel] = st; n += 1
            state.update(last=time.time(), error="")
        except Exception as e:     # a bucket outage must never take the site down
            state["error"] = str(e)[:200]
        return n

def loop():
    while True:
        time.sleep(INTERVAL)
        push()

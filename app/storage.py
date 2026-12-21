"""Where the data lives, and moving it (settings > ที่เก็บข้อมูล).
The folder holds app.db (every setting, user and campaign) and the image files. The choice itself cannot live in app.db, so it is a one-line pointer file beside .env that start.py reads.
shortcut: the move copies (the old folder stays as a backup) and needs the start.cmd restart loop; .env stays in the home folder."""
import contextlib, os, shutil, sqlite3, tempfile
from pathlib import Path
from . import db, update

PARTS = (("uploads", "รูปโพสต์"), ("assets", "องค์ประกอบ"), ("examples", "ตัวอย่างภาพ"), ("backups", "สำรองก่อนอัปเดต"))

def home() -> Path:
    return Path(os.environ.get("AIC_HOME") or update.ROOT)

def _size(p: Path) -> int:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.exists() else 0

def info() -> dict:
    d = db.DATA.resolve()
    return {"data": str(d), "env": str(home() / ".env"), "default": str(home() / "data"), "total": _size(d),
            "parts": [{"name": n, "path": str(d / k), "size": _size(d / k)} for k, n in PARTS] + [{"name": "ฐานข้อมูลและการตั้งค่าทั้งหมด", "path": str(d / "app.db"), "size": (d / "app.db").stat().st_size if (d / "app.db").exists() else 0}],
            "can_move": bool(os.environ.get("AIC_LAUNCHER")) and not os.environ.get("AIC_DATA_PINNED"),
            "why": "pinned" if os.environ.get("AIC_DATA_PINNED") else "" if os.environ.get("AIC_LAUNCHER") else "no-launcher"}

def move(raw: str) -> str:
    """Copy the data folder to raw and point the next start at it. Returns the new path; raises ValueError (Thai text) when it is not safe."""
    if not info()["can_move"]:
        raise ValueError("ย้ายได้เฉพาะตอนเปิดด้วย start.cmd หรือไอคอน GuruAuto AI Automation")
    new = Path(raw.strip().strip('"')).expanduser()
    if not new.is_absolute():
        raise ValueError("ใส่ตำแหน่งแบบเต็ม เช่น D:\\AIContentData")
    new = new.resolve(); old = db.DATA.resolve()
    if new == old:
        raise ValueError("เป็นโฟลเดอร์ที่ใช้อยู่แล้ว")
    if new.is_relative_to(old) or old.is_relative_to(new):
        raise ValueError("โฟลเดอร์ใหม่ต้องแยกจากโฟลเดอร์เดิม (อยู่ข้างในกันไม่ได้)")
    if new.is_relative_to(update.ROOT.resolve()):
        raise ValueError("อย่าเก็บไว้ในโฟลเดอร์โปรแกรม เพราะติดตั้งใหม่แล้วจะหาย")
    if new.exists() and any(new.iterdir()):
        raise ValueError("โฟลเดอร์ใหม่ต้องว่าง (เลือกโฟลเดอร์ที่ยังไม่มี หรือโฟลเดอร์เปล่า)")
    try:
        new.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=new):
            pass
    except OSError as e:
        raise ValueError(f"เขียนลงโฟลเดอร์นี้ไม่ได้: {e.strerror or e}")
    need = _size(old)
    if shutil.disk_usage(new).free < need * 1.2 + (50 << 20):
        raise ValueError(f"พื้นที่ว่างไม่พอ ต้องใช้อย่างน้อย {need * 1.2 / 1048576:.0f} MB")
    try:
        for k, _ in PARTS:
            if (old / k).exists():
                shutil.copytree(old / k, new / k)
        with contextlib.closing(sqlite3.connect(old / "app.db")) as a, contextlib.closing(sqlite3.connect(new / "app.db")) as b:
            a.backup(b)                          # consistent copy while the app is running
    except Exception as e:
        shutil.rmtree(new, ignore_errors=True)
        raise ValueError(f"คัดลอกไม่สำเร็จ: {e}")
    (home() / "datadir.txt").write_text(str(new), encoding="utf-8")
    return str(new)

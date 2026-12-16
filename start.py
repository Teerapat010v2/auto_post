"""One-click start: double-click start.cmd. First run installs, asks for the admin password once, then opens the site.
Needs Python 3 and Ollama already installed on this PC."""
import getpass, os, secrets, shutil, socket, subprocess, sys, urllib.error, urllib.request, venv, webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)

# Data and secrets live outside the program folder (%LOCALAPPDATA%\\AIContent on Windows), so updating, reinstalling or deleting the program never touches them.
HOME = Path(os.environ.get("AIC_HOME") or (Path(os.environ["LOCALAPPDATA"]) / "AIContent" if os.environ.get("LOCALAPPDATA") else ROOT))
HOME.mkdir(parents=True, exist_ok=True)
PIN = HOME / "datadir.txt"          # written by settings > ที่เก็บข้อมูล when the data folder is moved
DATA = Path(os.environ.get("DATA_DIR") or (PIN.read_text(encoding="utf-8").strip() if PIN.exists() else "") or HOME / "data")
ENV = HOME / ".env"
os.environ["AIC_HOME"] = str(HOME)
if os.environ.get("DATA_DIR"):
    os.environ["AIC_DATA_PINNED"] = "1"          # chosen outside the app: the settings page must not move it
if HOME != ROOT and not DATA.exists() and (ROOT / "data").exists():          # an older install kept them beside the program: copy, leave the original as a backup
    shutil.copytree(ROOT / "data", DATA)
    print("ย้ายข้อมูลเดิมมาไว้ที่", DATA, "(ของเดิมยังอยู่ในโฟลเดอร์โปรแกรม)")
if HOME != ROOT and not ENV.exists() and (ROOT / ".env").exists():
    shutil.copy2(ROOT / ".env", ENV)
os.environ["DATA_DIR"] = str(DATA)

def free_port(p):
    """First free port from p (another program, or a second copy of this one, may hold it)."""
    for q in range(p, p + 20):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", q)) != 0:
                return q
    return p

BASE = int(os.environ.get("PORT") or 8123)

def running(p):
    """True when this program is already serving on port p (200 = local auto sign-in, 401 = sign-in required)."""
    try:
        return b'"styles"' in urllib.request.urlopen(f"http://127.0.0.1:{p}/api/config", timeout=2).read()
    except urllib.error.HTTPError as e:
        return e.code == 401
    except Exception:
        return False

if not os.environ.get("AIC_RESTART") and running(BASE):       # the icon was clicked while it is already open: just show it
    webbrowser.open(f"http://127.0.0.1:{BASE}")
    sys.exit(0)
PORT = free_port(BASE)
if PORT != BASE:
    print(f"พอร์ต {BASE} ถูกใช้อยู่ ใช้พอร์ต {PORT} แทน")
PY = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")

def run(*a, **k):
    return subprocess.run([str(PY), *a], check=True, **k)

if not PY.exists():
    print("ติดตั้งครั้งแรก (1-2 นาที)...")
    venv.create(".venv", with_pip=True)
run("-m", "pip", "install", "-q", "-r", "requirements.txt")

if not ENV.exists():
    ENV.write_text(f"APP_SECRET={secrets.token_urlsafe(36)}\nOLLAMA_URL=http://127.0.0.1:11434\nCOOKIE_SECURE=0\n", encoding="utf-8")

has_user = subprocess.run([str(PY), "-c", "import sqlite3,sys;from app.db import DATA;sys.exit(0 if (DATA/'app.db').exists() and sqlite3.connect(DATA/'app.db').execute('select 1 from users').fetchone() else 1)"],
                          capture_output=True).returncode == 0
if not has_user and not os.environ.get("ADMIN_PASSWORD"):
    print("\nตั้งบัญชีผู้ดูแล (ครั้งเดียว) รหัสผ่านอย่างน้อย 10 ตัว")
    name = input("ชื่อผู้ใช้ [admin]: ").strip() or "admin"
    while True:
        pw = getpass.getpass("รหัสผ่าน: ")
        if len(pw) >= 10 and pw == getpass.getpass("พิมพ์รหัสผ่านซ้ำ: "):
            break
        print("รหัสผ่านสั้นไป หรือสองครั้งไม่ตรงกัน ลองใหม่")
    run("-c", "import sys;from app.setup import create_user;create_user(sys.argv[1],sys.argv[2],'admin')", name, pw)

ips = {i[4][0] for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)} - {"127.0.0.1"}
print(f"\nเปิดแล้ว\n  เครื่องนี้:        http://127.0.0.1:{PORT}\n  ข้อมูลทั้งหมดเก็บที่: {DATA}")
for ip in sorted(ips):
    print(f"  เครื่องอื่นใน LAN: http://{ip}:{PORT}   (ถ้า Windows ถามเรื่องไฟร์วอลล์ กด Allow เฉพาะ Private)")
print("\nปิดหน้าต่างนี้เพื่อหยุดโปรแกรม\n")
if not os.environ.get("AIC_RESTART"):
    webbrowser.open(f"http://127.0.0.1:{PORT}")
rc = subprocess.run([str(PY), "-m", "uvicorn", "app.main:app", "--env-file", str(ENV), "--host", "0.0.0.0", "--port", str(PORT)],
                    env={**os.environ, "AIC_LAUNCHER": "start"}).returncode
sys.exit(rc)       # 75 = the Update button asked for a restart: start.cmd runs us again

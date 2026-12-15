"""First-run admin: python -m app.setup <username>  (password prompted, never stored plain)."""
import getpass, sys
from argon2 import PasswordHasher
from .db import conn

def create_user(username, password, role):
    c = conn()
    c.execute("INSERT INTO users(username,pw_hash,role) VALUES(?,?,?)",
              (username, PasswordHasher().hash(password), role))
    c.commit()

if __name__ == "__main__":
    name = sys.argv[1]
    pw = getpass.getpass("Password: ")
    if len(pw) < 10:
        sys.exit("password must be at least 10 characters")
    create_user(name, pw, "admin")
    print("admin created")

def bootstrap():
    """Hosts without a shell (Render): create the first admin from env once, only if no user exists."""
    import os
    u, p = os.environ.get("ADMIN_USER"), os.environ.get("ADMIN_PASSWORD")
    if u and p and len(p) >= 10 and not conn().execute("SELECT 1 FROM users").fetchone():
        create_user(u, p, "admin")

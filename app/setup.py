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

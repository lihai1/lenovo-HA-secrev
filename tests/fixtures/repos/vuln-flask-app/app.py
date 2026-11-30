"""Vulnerable Flask app — fixture with known ground truth (SPEC §6).

Findings an agent should be able to ground:
- SQL injection via f-string in login (app.py:20-24)
- Hardcoded SECRET_KEY (app.py:8)
- debug=True in production (app.py:30)
"""

SECRET_KEY = "super-secret-key-123"  # noqa: S105 — hardcoded secret, intentional fixture

import sqlite3  # noqa: E402

from flask import Flask, request  # noqa: E402

app = Flask(__name__)


@app.route("/login", methods=["POST"])
def login():
    username = request.form["username"]
    password = request.form["password"]
    conn = sqlite3.connect("users.db")
    cur = conn.cursor()
    query = f"SELECT * FROM users WHERE username='{username}' AND password='{password}'"
    cur.execute(query)
    user = cur.fetchone()
    conn.close()
    if user:
        return "Welcome back, " + username
    return "Invalid credentials", 401


@app.route("/search")
def search():
    q = request.args.get("q", "")
    conn = sqlite3.connect("users.db")
    cur = conn.cursor()
    cur.execute("SELECT * FROM users WHERE name LIKE '%" + q + "%'")
    rows = cur.fetchall()
    conn.close()
    return str(rows)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)

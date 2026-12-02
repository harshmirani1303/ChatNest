
import os
import re
import secrets
import sqlite3

from contextlib import closing
from datetime import datetime, timezone
from functools import wraps

from dotenv import load_dotenv
from flask import (
    Flask, render_template, request, redirect,
    url_for, session, flash, jsonify, abort
)
from flask_socketio import SocketIO, emit, join_room
from werkzeug.security import generate_password_hash, check_password_hash


# ==========================================
# CONFIGURATION
# ==========================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

load_dotenv(os.path.join(BASE_DIR, ".env"))

DATABASE = os.path.join(BASE_DIR, "chatz.db")

SECRET_KEY = os.environ.get("SECRET_KEY")

if not SECRET_KEY:
    SECRET_KEY = secrets.token_hex(32)
    print("WARNING: Set SECRET_KEY in .env for persistent sessions.")

app = Flask(
    __name__,
    template_folder=os.path.join(BASE_DIR, "templates"),
    static_folder=os.path.join(BASE_DIR, "static")
)

app.config.update(
    SECRET_KEY=SECRET_KEY,
    MAX_CONTENT_LENGTH=8 * 1024 * 1024,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax"
)

socketio = SocketIO(
    app,
    cors_allowed_origins=None,
    async_mode="threading"
)

online_sids = {}


# ==========================================
# DATABASE
# ==========================================

def get_db():
    connection = sqlite3.connect(DATABASE, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def initialize_database():
    with closing(get_db()) as con:
        con.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                display_name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sender_id INTEGER NOT NULL,
                recipient_id INTEGER NOT NULL,
                body TEXT NOT NULL,
                created_at TEXT NOT NULL,

                FOREIGN KEY(sender_id)
                    REFERENCES users(id) ON DELETE CASCADE,

                FOREIGN KEY(recipient_id)
                    REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS message_sender_index
            ON messages(sender_id, recipient_id, id);

            CREATE INDEX IF NOT EXISTS message_recipient_index
            ON messages(recipient_id, sender_id, id);
        """)
        con.commit()


initialize_database()


# ==========================================
# HELPERS
# ==========================================

def current_user():
    user_id = session.get("user_id")

    if not user_id:
        return None

    with closing(get_db()) as con:
        user = con.execute(
            """
            SELECT id, username, display_name
            FROM users
            WHERE id = ?
            """,
            (user_id,)
        ).fetchone()

    return dict(user) if user else None


def login_required(function):
    @wraps(function)
    def wrapper(*args, **kwargs):
        if not current_user():
            return redirect(url_for("login"))

        return function(*args, **kwargs)

    return wrapper


def create_csrf_token():
    if not session.get("csrf_token"):
        session["csrf_token"] = secrets.token_urlsafe(32)

    return session["csrf_token"]


def valid_csrf():
    token = request.form.get("csrf_token", "")
    expected = session.get("csrf_token", "")

    return bool(
        token and expected and
        secrets.compare_digest(token, expected)
    )


@app.context_processor
def inject_template_values():
    return {"csrf_token": create_csrf_token()}


# ==========================================
# SECURITY HEADERS
# ==========================================

@app.after_request
def security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"

    if request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"

    return response


# ==========================================
# HOME
# ==========================================

@app.route("/")
def home():
    if current_user():
        return redirect(url_for("chat"))

    return redirect(url_for("login"))


# ==========================================
# REGISTER
# ==========================================

@app.route("/register", methods=["GET", "POST"])
def register():

    if current_user():
        return redirect(url_for("chat"))

    if request.method == "POST":

        if not valid_csrf():
            abort(400, "Security token expired. Refresh the page.")

        username = request.form.get("username", "").strip()
        display_name = request.form.get("display_name", "").strip()
        password = request.form.get("password", "")

        if not re.fullmatch(r"[A-Za-z0-9_]{3,24}", username):
            flash("Username must be 3-24 letters, numbers or underscores.", "error")

        elif not 2 <= len(display_name) <= 40:
            flash("Display name must be 2-40 characters.", "error")

        elif len(password) < 8:
            flash("Password must contain at least 8 characters.", "error")

        else:
            try:
                with closing(get_db()) as con:
                    cursor = con.execute(
                        """
                        INSERT INTO users
                        (username, display_name, password_hash, created_at)
                        VALUES (?, ?, ?, ?)
                        """,
                        (
                            username,
                            display_name,
                            generate_password_hash(password),
                            utc_now()
                        )
                    )

                    user_id = cursor.lastrowid
                    con.commit()

                session.clear()
                session["user_id"] = user_id
                create_csrf_token()

                return redirect(url_for("chat"))

            except sqlite3.IntegrityError:
                flash("That username is already taken.", "error")

    create_csrf_token()

    return render_template("register.html")


# ==========================================
# LOGIN
# ==========================================

@app.route("/login", methods=["GET", "POST"])
def login():

    if current_user():
        return redirect(url_for("chat"))

    if request.method == "POST":

        if not valid_csrf():
            abort(400, "Security token expired. Refresh the page.")

        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        with closing(get_db()) as con:
            user = con.execute(
                """
                SELECT *
                FROM users
                WHERE username = ? COLLATE NOCASE
                """,
                (username,)
            ).fetchone()

        if user and check_password_hash(user["password_hash"], password):

            session.clear()
            session["user_id"] = user["id"]
            create_csrf_token()

            return redirect(url_for("chat"))

        flash("Incorrect username or password.", "error")

    create_csrf_token()

    return render_template("login.html")


# ==========================================
# RESET ALL ACCOUNTS AND CHATS
# ==========================================

@app.post("/admin/reset-everything")
def reset_everything():

    admin_key = os.environ.get("RESET_ADMIN_KEY", "")
    supplied_key = request.headers.get("X-Admin-Key", "")

    if not admin_key or not supplied_key:
        abort(403)

    if not secrets.compare_digest(supplied_key, admin_key):
        abort(403)

    with closing(get_db()) as con:
        con.execute("DELETE FROM messages")
        con.execute("DELETE FROM users")
        con.execute("""
            DELETE FROM sqlite_sequence
            WHERE name IN ('users', 'messages')
        """)
        con.commit()

    online_sids.clear()

    return jsonify({
        "success": True,
        "message": "All accounts and chats have been deleted."
    })


# ==========================================
# LOGOUT
# ==========================================

@app.post("/logout")
@login_required
def logout():

    if not valid_csrf():
        abort(400, "Invalid security token.")

    session.clear()

    return redirect(url_for("login"))


# ==========================================
# CHAT PAGE
# ==========================================

@app.route("/chat")
@login_required
def chat():

    user = current_user()

    with closing(get_db()) as con:
        users = con.execute(
            """
            SELECT id, username, display_name
            FROM users
            WHERE id != ?
            ORDER BY display_name COLLATE NOCASE
            """,
            (user["id"],)
        ).fetchall()

    return render_template(
        "chat.html",
        user=user,
        users=[dict(person) for person in users],
        csrf_token=session["csrf_token"]
    )


# ==========================================
# MESSAGE HISTORY
# ==========================================

@app.get("/api/messages/<int:other_id>")
@login_required
def get_messages(other_id):

    user = current_user()

    if other_id == user["id"]:
        return jsonify({"error": "Invalid conversation"}), 400

    with closing(get_db()) as con:

        other = con.execute(
            "SELECT id FROM users WHERE id = ?",
            (other_id,)
        ).fetchone()

        if not other:
            return jsonify({"error": "User not found"}), 404

        messages = con.execute(
            """
            SELECT
                m.id,
                m.sender_id,
                m.recipient_id,
                m.body,
                m.created_at,
                u.display_name AS sender_name

            FROM messages m

            JOIN users u ON u.id = m.sender_id

            WHERE
                (m.sender_id = ? AND m.recipient_id = ?)
                OR
                (m.sender_id = ? AND m.recipient_id = ?)

            ORDER BY m.id DESC
            LIMIT 200
            """,
            (
                user["id"],
                other_id,
                other_id,
                user["id"]
            )
        ).fetchall()

    return jsonify([
        dict(message)
        for message in reversed(messages)
    ])


# ==========================================
# PROFILE UPDATE
# ==========================================

@app.post("/api/profile")
@login_required
def update_profile():

    if request.headers.get("X-CSRF-Token", "") != session.get("csrf_token", ""):
        return jsonify({"error": "Invalid security token"}), 403

    data = request.get_json(silent=True) or {}

    display_name = str(data.get("display_name", "")).strip()

    if not 2 <= len(display_name) <= 40:
        return jsonify({
            "error": "Display name must be 2-40 characters."
        }), 400

    user = current_user()

    with closing(get_db()) as con:
        con.execute(
            """
            UPDATE users
            SET display_name = ?
            WHERE id = ?
            """,
            (display_name, user["id"])
        )

        con.commit()

    return jsonify({
        "success": True,
        "display_name": display_name
    })


# ==========================================
# SOCKET CONNECTION
# ==========================================

@socketio.on("connect")
def socket_connect(auth=None):

    user = current_user()

    if not user:
        return False

    join_room(f"user:{user['id']}")

    sid_set = online_sids.setdefault(user["id"], set())
    was_online = bool(sid_set)

    sid_set.add(request.sid)

    if not was_online:
        emit(
            "presence",
            {"user_id": user["id"], "online": True},
            broadcast=True
        )


@socketio.on("disconnect")
def socket_disconnect(reason=None):

    user = current_user()

    if not user:
        return

    sid_set = online_sids.get(user["id"], set())
    sid_set.discard(request.sid)

    if not sid_set:
        online_sids.pop(user["id"], None)

        emit(
            "presence",
            {"user_id": user["id"], "online": False},
            broadcast=True
        )


# ==========================================
# SEND MESSAGE
# ==========================================

@socketio.on("send_message")
def send_message(data):

    user = current_user()

    if not user or not isinstance(data, dict):
        return

    try:
        recipient_id = int(data.get("recipient_id"))
    except (TypeError, ValueError):
        return

    body = str(data.get("body", "")).strip()

    if not body or len(body) > 4000:
        return

    if recipient_id == user["id"]:
        return

    with closing(get_db()) as con:

        recipient = con.execute(
            "SELECT id FROM users WHERE id = ?",
            (recipient_id,)
        ).fetchone()

        if not recipient:
            return

        created_at = utc_now()

        cursor = con.execute(
            """
            INSERT INTO messages
            (sender_id, recipient_id, body, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (user["id"], recipient_id, body, created_at)
        )

        message = {
            "id": cursor.lastrowid,
            "sender_id": user["id"],
            "recipient_id": recipient_id,
            "body": body,
            "created_at": created_at,
            "sender_name": user["display_name"]
        }

        con.commit()

    emit("new_message", message, to=f"user:{user['id']}")
    emit("new_message", message, to=f"user:{recipient_id}")


# ==========================================
# TYPING INDICATOR
# ==========================================

@socketio.on("typing")
def typing(data):

    user = current_user()

    if not user or not isinstance(data, dict):
        return

    try:
        recipient_id = int(data.get("recipient_id"))
    except (TypeError, ValueError):
        return

    if recipient_id == user["id"]:
        return

    with closing(get_db()) as con:
        recipient = con.execute(
            "SELECT id FROM users WHERE id = ?",
            (recipient_id,)
        ).fetchone()

    if not recipient:
        return

    emit(
        "typing",
        {
            "user_id": user["id"],
            "display_name": user["display_name"]
        },
        to=f"user:{recipient_id}"
    )


# ==========================================
# ERROR HANDLING
# ==========================================

@app.errorhandler(404)
def not_found(error):

    if request.path.startswith("/api/"):
        return jsonify({"error": "Not found"}), 404

    return "Page not found", 404


# ==========================================
# START
# ==========================================

if __name__ == "__main__":

    print("")
    print("====================================")
    print("             CHATZ SERVER")
    print("====================================")
    print("")

    print("Database:", DATABASE)
    print("Website: http://127.0.0.1:5000")
    print("")

    socketio.run(
        app,
        host="127.0.0.1",
        port=5000,
        debug=True,
        use_reloader=False
    )

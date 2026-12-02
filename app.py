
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
UPLOAD_FOLDER = os.path.join(BASE_DIR, "static", "uploads")

os.makedirs(UPLOAD_FOLDER, exist_ok=True)

SECRET_KEY = os.environ.get("SECRET_KEY") or secrets.token_hex(32)

app = Flask(__name__)

app.config.update(
    SECRET_KEY=SECRET_KEY,
    MAX_CONTENT_LENGTH=8 * 1024 * 1024,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "0") == "1"
)

socketio = SocketIO(app, cors_allowed_origins=None, async_mode="threading")

online_sids = {}


# ==========================================
# DATABASE
# ==========================================

def get_db():
    con = sqlite3.connect(DATABASE, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def add_column_if_missing(con, table, column, definition):
    columns = {
        row["name"] for row in con.execute(f"PRAGMA table_info({table})")
    }
    if column not in columns:
        con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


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
                FOREIGN KEY(sender_id) REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY(recipient_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS message_sender_index
            ON messages(sender_id, recipient_id, id);

            CREATE INDEX IF NOT EXISTS message_recipient_index
            ON messages(recipient_id, sender_id, id);

            CREATE TABLE IF NOT EXISTS groups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                created_by INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(created_by) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS group_members (
                group_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                joined_at TEXT NOT NULL,
                PRIMARY KEY(group_id, user_id),
                FOREIGN KEY(group_id) REFERENCES groups(id) ON DELETE CASCADE,
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS group_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_id INTEGER NOT NULL,
                sender_id INTEGER NOT NULL,
                body TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(group_id) REFERENCES groups(id) ON DELETE CASCADE,
                FOREIGN KEY(sender_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS group_messages_index
            ON group_messages(group_id, id);
        """)

        add_column_if_missing(con, "users", "status", "TEXT NOT NULL DEFAULT ''")
        add_column_if_missing(con, "users", "avatar", "TEXT NOT NULL DEFAULT ''")

        con.commit()


initialize_database()


# ==========================================
# AUTHENTICATION AND HELPERS
# ==========================================

def current_user():
    user_id = session.get("user_id")
    if not user_id:
        return None

    with closing(get_db()) as con:
        user = con.execute("""
            SELECT id, username, display_name, status, avatar
            FROM users WHERE id = ?
        """, (user_id,)).fetchone()

    return dict(user) if user else None


def login_required(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        if not current_user():
            return redirect(url_for("login"))
        return func(*args, **kwargs)
    return wrapper


def api_login_required(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        if not current_user():
            return jsonify({"error": "Please log in again."}), 401
        return func(*args, **kwargs)
    return wrapper


def create_csrf_token():
    if not session.get("csrf_token"):
        session["csrf_token"] = secrets.token_urlsafe(32)
    return session["csrf_token"]


def valid_csrf():
    supplied = (
        request.headers.get("X-CSRF-Token")
        or request.form.get("csrf_token", "")
    )
    expected = session.get("csrf_token", "")
    return bool(
        supplied and expected and
        secrets.compare_digest(supplied, expected)
    )


def require_csrf():
    if not valid_csrf():
        abort(400, "Invalid security token. Refresh the page.")


def get_json_data():
    return request.get_json(silent=True) or {}


def is_group_member(con, group_id, user_id):
    return con.execute("""
        SELECT 1 FROM group_members
        WHERE group_id = ? AND user_id = ?
    """, (group_id, user_id)).fetchone() is not None


def is_group_creator(con, group_id, user_id):
    return con.execute("""
        SELECT 1 FROM groups
        WHERE id = ? AND created_by = ?
    """, (group_id, user_id)).fetchone() is not None


def add_online_user_to_group(user_id, group_id):
    for sid in online_sids.get(user_id, set()):
        socketio.server.enter_room(sid, f"group_{group_id}", namespace="/")


@app.context_processor
def inject_template_values():
    return {"csrf_token": create_csrf_token()}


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
        require_csrf()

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
                    cursor = con.execute("""
                        INSERT INTO users
                        (username, display_name, password_hash, created_at)
                        VALUES (?, ?, ?, ?)
                    """, (
                        username,
                        display_name,
                        generate_password_hash(password),
                        utc_now()
                    ))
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
        require_csrf()

        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        with closing(get_db()) as con:
            user = con.execute("""
                SELECT * FROM users
                WHERE username = ? COLLATE NOCASE
            """, (username,)).fetchone()

        if user and check_password_hash(user["password_hash"], password):
            session.clear()
            session["user_id"] = user["id"]
            create_csrf_token()
            return redirect(url_for("chat"))

        flash("Incorrect username or password.", "error")

    create_csrf_token()
    return render_template("login.html")


# ==========================================
# LOGOUT
# ==========================================

@app.post("/logout")
@login_required
def logout():
    require_csrf()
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
        users = con.execute("""
            SELECT id, username, display_name, status, avatar
            FROM users
            WHERE id != ?
            ORDER BY display_name COLLATE NOCASE
        """, (user["id"],)).fetchall()

    return render_template(
        "chat.html",
        user=user,
        users=[dict(person) for person in users],
        csrf_token=session["csrf_token"]
    )


# ==========================================
# SEARCH USERS
# ==========================================

@app.get("/api/users/search")
@api_login_required
def search_users():
    user = current_user()
    query = request.args.get("q", "").strip()[:40]

    if not query:
        return jsonify([])

    escaped_query = query.replace("%", r"\%").replace("_", r"\_")

    with closing(get_db()) as con:
        users = con.execute("""
            SELECT id, username, display_name, status, avatar
            FROM users
            WHERE id != ?
              AND (
                username LIKE ? ESCAPE '\\'
                OR display_name LIKE ? ESCAPE '\\'
              )
            ORDER BY display_name COLLATE NOCASE
            LIMIT 30
        """, (
            user["id"],
            f"%{escaped_query}%",
            f"%{escaped_query}%"
        )).fetchall()

    return jsonify([dict(person) for person in users])


# ==========================================
# PRIVATE MESSAGE HISTORY
# ==========================================

@app.get("/api/messages/<int:other_id>")
@api_login_required
def get_messages(other_id):
    user = current_user()

    if other_id == user["id"]:
        return jsonify({"error": "Invalid conversation."}), 400

    with closing(get_db()) as con:
        other = con.execute(
            "SELECT id FROM users WHERE id = ?", (other_id,)
        ).fetchone()

        if not other:
            return jsonify({"error": "User not found."}), 404

        messages = con.execute("""
            SELECT
                m.id, m.sender_id, m.recipient_id,
                m.body, m.created_at,
                u.display_name AS sender_name
            FROM messages m
            JOIN users u ON u.id = m.sender_id
            WHERE
                (m.sender_id = ? AND m.recipient_id = ?)
                OR
                (m.sender_id = ? AND m.recipient_id = ?)
            ORDER BY m.id ASC
            LIMIT 500
        """, (user["id"], other_id, other_id, user["id"])).fetchall()

    return jsonify([dict(message) for message in messages])


# ==========================================
# PROFILE UPDATE
# ==========================================

def valid_image_file(file):
    header = file.stream.read(12)
    file.stream.seek(0)

    return (
        header.startswith(b"\x89PNG\r\n\x1a\n")
        or header.startswith(b"\xff\xd8\xff")
        or header.startswith((b"GIF87a", b"GIF89a"))
        or (header.startswith(b"RIFF") and header[8:12] == b"WEBP")
    )


@app.post("/api/profile")
@api_login_required
def update_profile():
    require_csrf()

    user = current_user()

    username = request.form.get("username", "").strip()
    display_name = request.form.get("display_name", "").strip()
    status = request.form.get("status", "").strip()

    if not re.fullmatch(r"[A-Za-z0-9_]{3,24}", username):
        return jsonify({"error": "Username must be 3-24 letters, numbers or underscores."}), 400

    if not 2 <= len(display_name) <= 40:
        return jsonify({"error": "Display name must be 2-40 characters."}), 400

    if len(status) > 100:
        return jsonify({"error": "Status must be 100 characters or fewer."}), 400

    avatar_url = user["avatar"] or ""
    uploaded_file = request.files.get("avatar")

    if uploaded_file and uploaded_file.filename:
        if not valid_image_file(uploaded_file):
            return jsonify({"error": "Choose a valid image file."}), 400

        extension = uploaded_file.filename.rsplit(".", 1)[-1].lower()
        if extension not in {"png", "jpg", "jpeg", "gif", "webp"}:
            return jsonify({"error": "Unsupported image format."}), 400

        filename = secrets.token_hex(16) + "." + extension
        uploaded_file.save(os.path.join(UPLOAD_FOLDER, filename))
        avatar_url = url_for("static", filename=f"uploads/{filename}")

    try:
        with closing(get_db()) as con:
            con.execute("""
                UPDATE users
                SET username = ?, display_name = ?, status = ?, avatar = ?
                WHERE id = ?
            """, (username, display_name, status, avatar_url, user["id"]))
            con.commit()
    except sqlite3.IntegrityError:
        return jsonify({"error": "That username is already taken."}), 409

    return jsonify({
        "success": True,
        "username": username,
        "display_name": display_name,
        "status": status,
        "avatar": avatar_url
    })


# ==========================================
# GROUP LIST
# ==========================================

@app.get("/api/groups")
@api_login_required
def get_groups():
    user = current_user()

    with closing(get_db()) as con:
        groups = con.execute("""
            SELECT
                g.id, g.name, g.created_by,
                COUNT(gm.user_id) AS member_count
            FROM groups g
            JOIN group_members gm ON gm.group_id = g.id
            WHERE g.id IN (
                SELECT group_id FROM group_members WHERE user_id = ?
            )
            GROUP BY g.id
            ORDER BY g.id DESC
        """, (user["id"],)).fetchall()

    return jsonify([dict(group) for group in groups])


# ==========================================
# CREATE GROUP
# ==========================================

@app.post("/api/groups")
@api_login_required
def create_group():
    require_csrf()

    user = current_user()
    data = get_json_data()

    name = str(data.get("name", "")).strip()
    member_ids = data.get("member_ids", [])

    if not 2 <= len(name) <= 50:
        return jsonify({"error": "Group name must be 2-50 characters."}), 400

    if not isinstance(member_ids, list):
        return jsonify({"error": "Invalid member list."}), 400

    try:
        member_ids = list({
            int(member_id) for member_id in member_ids
            if int(member_id) != user["id"]
        })
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid member selection."}), 400

    if not member_ids:
        return jsonify({"error": "Select at least one person."}), 400

    if len(member_ids) > 100:
        return jsonify({"error": "Too many group members."}), 400

    with closing(get_db()) as con:
        placeholders = ",".join("?" for _ in member_ids)
        existing = con.execute(
            f"SELECT id FROM users WHERE id IN ({placeholders})",
            member_ids
        ).fetchall()

        if len(existing) != len(member_ids):
            return jsonify({"error": "One or more selected users do not exist."}), 400

        cursor = con.execute("""
            INSERT INTO groups (name, created_by, created_at)
            VALUES (?, ?, ?)
        """, (name, user["id"], utc_now()))

        group_id = cursor.lastrowid
        all_members = [user["id"]] + member_ids

        con.executemany("""
            INSERT INTO group_members (group_id, user_id, joined_at)
            VALUES (?, ?, ?)
        """, [(group_id, member_id, utc_now()) for member_id in all_members])

        con.commit()

    for member_id in all_members:
        add_online_user_to_group(member_id, group_id)

    socketio.emit(
        "group_updated",
        {"group_id": group_id, "name": name},
        to=f"group_{group_id}"
    )

    return jsonify({
        "success": True,
        "id": group_id,
        "name": name,
        "member_count": len(all_members)
    }), 201


# ==========================================
# GROUP DETAILS
# ==========================================

@app.get("/api/groups/<int:group_id>")
@api_login_required
def get_group_details(group_id):
    user = current_user()

    with closing(get_db()) as con:
        group = con.execute("""
            SELECT id, name, created_by, created_at
            FROM groups WHERE id = ?
        """, (group_id,)).fetchone()

        if not group or not is_group_member(con, group_id, user["id"]):
            return jsonify({"error": "Group not found."}), 404

        members = con.execute("""
            SELECT u.id, u.username, u.display_name, u.avatar
            FROM group_members gm
            JOIN users u ON u.id = gm.user_id
            WHERE gm.group_id = ?
            ORDER BY u.display_name COLLATE NOCASE
        """, (group_id,)).fetchall()

    return jsonify({
        "group": dict(group),
        "members": [dict(member) for member in members],
        "is_creator": group["created_by"] == user["id"]
    })


# ==========================================
# GROUP MESSAGE HISTORY
# ==========================================

@app.get("/api/groups/<int:group_id>/messages")
@api_login_required
def get_group_messages(group_id):
    user = current_user()

    with closing(get_db()) as con:
        if not is_group_member(con, group_id, user["id"]):
            return jsonify({"error": "Group not found."}), 404

        messages = con.execute("""
            SELECT
                gm.id, gm.group_id, gm.sender_id,
                gm.body, gm.created_at,
                u.display_name AS sender_name
            FROM group_messages gm
            JOIN users u ON u.id = gm.sender_id
            WHERE gm.group_id = ?
            ORDER BY gm.id ASC
            LIMIT 500
        """, (group_id,)).fetchall()

    return jsonify([dict(message) for message in messages])


# ==========================================
# RENAME GROUP
# ==========================================

@app.post("/api/groups/<int:group_id>/settings")
@api_login_required
def update_group_settings(group_id):
    require_csrf()

    user = current_user()
    name = str(get_json_data().get("name", "")).strip()

    if not 2 <= len(name) <= 50:
        return jsonify({"error": "Group name must be 2-50 characters."}), 400

    with closing(get_db()) as con:
        if not is_group_member(con, group_id, user["id"]):
            return jsonify({"error": "Group not found."}), 404

        if not is_group_creator(con, group_id, user["id"]):
            return jsonify({"error": "Only the group creator can rename this group."}), 403

        con.execute("UPDATE groups SET name = ? WHERE id = ?", (name, group_id))
        con.commit()

    socketio.emit(
        "group_updated",
        {"group_id": group_id, "name": name},
        to=f"group_{group_id}"
    )

    return jsonify({"success": True, "name": name})


# ==========================================
# ADD GROUP MEMBERS
# ==========================================

@app.post("/api/groups/<int:group_id>/members")
@api_login_required
def add_group_members(group_id):
    require_csrf()

    user = current_user()
    member_ids = get_json_data().get("member_ids", [])

    if not isinstance(member_ids, list):
        return jsonify({"error": "Invalid member list."}), 400

    try:
        member_ids = list({
            int(member_id) for member_id in member_ids
            if int(member_id) != user["id"]
        })
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid member selection."}), 400

    if not member_ids:
        return jsonify({"error": "Select at least one person."}), 400

    if len(member_ids) > 100:
        return jsonify({"error": "Too many members."}), 400

    with closing(get_db()) as con:
        if not is_group_member(con, group_id, user["id"]):
            return jsonify({"error": "Group not found."}), 404

        if not is_group_creator(con, group_id, user["id"]):
            return jsonify({"error": "Only the group creator can add members."}), 403

        placeholders = ",".join("?" for _ in member_ids)
        existing = con.execute(
            f"SELECT id FROM users WHERE id IN ({placeholders})",
            member_ids
        ).fetchall()

        if len(existing) != len(member_ids):
            return jsonify({"error": "One or more selected users do not exist."}), 400

        for member_id in member_ids:
            con.execute("""
                INSERT OR IGNORE INTO group_members
                (group_id, user_id, joined_at)
                VALUES (?, ?, ?)
            """, (group_id, member_id, utc_now()))

        group = con.execute(
            "SELECT name FROM groups WHERE id = ?", (group_id,)
        ).fetchone()

        con.commit()

        members = con.execute(
            "SELECT user_id FROM group_members WHERE group_id = ?",
            (group_id,)
        ).fetchall()

    for member in members:
        add_online_user_to_group(member["user_id"], group_id)

    socketio.emit(
        "group_updated",
        {"group_id": group_id, "name": group["name"]},
        to=f"group_{group_id}"
    )

    return jsonify({"success": True})


# ==========================================
# LEAVE GROUP
# ==========================================

@app.post("/api/groups/<int:group_id>/leave")
@api_login_required
def leave_group(group_id):
    require_csrf()

    user = current_user()

    with closing(get_db()) as con:
        group = con.execute(
            "SELECT created_by FROM groups WHERE id = ?", (group_id,)
        ).fetchone()

        if not group or not is_group_member(con, group_id, user["id"]):
            return jsonify({"error": "Group not found."}), 404

        con.execute("""
            DELETE FROM group_members
            WHERE group_id = ? AND user_id = ?
        """, (group_id, user["id"]))

        if group["created_by"] == user["id"]:
            next_member = con.execute("""
                SELECT user_id FROM group_members
                WHERE group_id = ?
                ORDER BY joined_at ASC
                LIMIT 1
            """, (group_id,)).fetchone()

            if next_member:
                con.execute(
                    "UPDATE groups SET created_by = ? WHERE id = ?",
                    (next_member["user_id"], group_id)
                )
            else:
                con.execute("DELETE FROM groups WHERE id = ?", (group_id,))

        con.commit()

    return jsonify({"success": True})


# ==========================================
# DELETE GROUP
# ==========================================

@app.delete("/api/groups/<int:group_id>")
@api_login_required
def delete_group(group_id):
    require_csrf()

    user = current_user()

    with closing(get_db()) as con:
        if not is_group_member(con, group_id, user["id"]):
            return jsonify({"error": "Group not found."}), 404

        if not is_group_creator(con, group_id, user["id"]):
            return jsonify({"error": "Only the group creator can delete this group."}), 403

        con.execute("DELETE FROM groups WHERE id = ?", (group_id,))
        con.commit()

    return jsonify({"success": True})


# ==========================================
# ADMIN RESET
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
        con.execute("DELETE FROM group_messages")
        con.execute("DELETE FROM group_members")
        con.execute("DELETE FROM groups")
        con.execute("DELETE FROM messages")
        con.execute("DELETE FROM users")
        con.execute("""
            DELETE FROM sqlite_sequence
            WHERE name IN ('users', 'messages', 'groups', 'group_messages')
        """)
        con.commit()

    online_sids.clear()

    return jsonify({
        "success": True,
        "message": "All accounts and chats have been deleted."
    })


# ==========================================
# SOCKET.IO: CONNECT AND PRESENCE
# ==========================================

@socketio.on("connect")
def socket_connect(auth=None):
    user = current_user()

    if not user:
        return False

    user_id = user["id"]
    join_room(f"user_{user_id}")

    with closing(get_db()) as con:
        group_ids = con.execute("""
            SELECT group_id FROM group_members WHERE user_id = ?
        """, (user_id,)).fetchall()

    for group in group_ids:
        join_room(f"group_{group['group_id']}")

    for online_id in list(online_sids.keys()):
        emit("presence", {"user_id": online_id, "online": True})

    online_sids.setdefault(user_id, set()).add(request.sid)

    socketio.emit("presence", {"user_id": user_id, "online": True})


@socketio.on("disconnect")
def socket_disconnect(reason=None):
    user_id = session.get("user_id")

    if not user_id:
        return

    sessions = online_sids.get(user_id)

    if sessions:
        sessions.discard(request.sid)

        if not sessions:
            online_sids.pop(user_id, None)
            socketio.emit("presence", {"user_id": user_id, "online": False})


# ==========================================
# SOCKET.IO: PRIVATE MESSAGES
# ==========================================

@socketio.on("send_message")
def socket_send_message(data):
    user = current_user()

    if not user or not isinstance(data, dict):
        return

    try:
        recipient_id = int(data.get("recipient_id"))
    except (TypeError, ValueError):
        return

    body = str(data.get("body", "")).strip()

    if not body or len(body) > 4000 or recipient_id == user["id"]:
        return

    with closing(get_db()) as con:
        recipient = con.execute(
            "SELECT id FROM users WHERE id = ?", (recipient_id,)
        ).fetchone()

        if not recipient:
            return

        created_at = utc_now()
        cursor = con.execute("""
            INSERT INTO messages
            (sender_id, recipient_id, body, created_at)
            VALUES (?, ?, ?, ?)
        """, (user["id"], recipient_id, body, created_at))

        message_id = cursor.lastrowid
        con.commit()

    message = {
        "id": message_id,
        "sender_id": user["id"],
        "recipient_id": recipient_id,
        "sender_name": user["display_name"],
        "body": body,
        "created_at": created_at
    }

    socketio.emit("new_message", message, to=f"user_{user['id']}")
    socketio.emit("new_message", message, to=f"user_{recipient_id}")


# ==========================================
# SOCKET.IO: PRIVATE TYPING
# ==========================================

@socketio.on("typing")
def socket_typing(data):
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
            "SELECT id FROM users WHERE id = ?", (recipient_id,)
        ).fetchone()

    if not recipient:
        return

    socketio.emit(
        "typing",
        {"user_id": user["id"], "display_name": user["display_name"]},
        to=f"user_{recipient_id}"
    )


# ==========================================
# SOCKET.IO: GROUP MESSAGES
# ==========================================

@socketio.on("send_group_message")
def socket_send_group_message(data):
    user = current_user()

    if not user or not isinstance(data, dict):
        return

    try:
        group_id = int(data.get("group_id"))
    except (TypeError, ValueError):
        return

    body = str(data.get("body", "")).strip()

    if not body or len(body) > 4000:
        return

    with closing(get_db()) as con:
        if not is_group_member(con, group_id, user["id"]):
            return

        created_at = utc_now()
        cursor = con.execute("""
            INSERT INTO group_messages
            (group_id, sender_id, body, created_at)
            VALUES (?, ?, ?, ?)
        """, (group_id, user["id"], body, created_at))

        message_id = cursor.lastrowid
        con.commit()

    message = {
        "id": message_id,
        "group_id": group_id,
        "sender_id": user["id"],
        "sender_name": user["display_name"],
        "body": body,
        "created_at": created_at
    }

    socketio.emit(
        "new_group_message",
        message,
        to=f"group_{group_id}"
    )


# ==========================================
# SOCKET.IO: GROUP TYPING
# ==========================================

@socketio.on("group_typing")
def socket_group_typing(data):
    user = current_user()

    if not user or not isinstance(data, dict):
        return

    try:
        group_id = int(data.get("group_id"))
    except (TypeError, ValueError):
        return

    with closing(get_db()) as con:
        if not is_group_member(con, group_id, user["id"]):
            return

    socketio.emit(
        "group_typing",
        {
            "group_id": group_id,
            "user_id": user["id"],
            "display_name": user["display_name"]
        },
        to=f"group_{group_id}",
        skip_sid=request.sid
    )


# ==========================================
# START SERVER
# ==========================================

if __name__ == "__main__":
    socketio.run(
        app,
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 5000)),
        debug=False
    )

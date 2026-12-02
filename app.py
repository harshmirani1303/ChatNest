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
from werkzeug.utils import secure_filename


# ==========================================
# CONFIGURATION
# ==========================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

load_dotenv(os.path.join(BASE_DIR, ".env"))

DATABASE = os.path.join(BASE_DIR, "chatz.db")
UPLOAD_FOLDER = os.path.join(BASE_DIR, "static", "uploads")

os.makedirs(UPLOAD_FOLDER, exist_ok=True)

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

ALLOWED_IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp"}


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

            CREATE TABLE IF NOT EXISTS groups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                created_by INTEGER NOT NULL,
                created_at TEXT NOT NULL,

                FOREIGN KEY(created_by)
                    REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS group_members (
                group_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                joined_at TEXT NOT NULL,

                PRIMARY KEY(group_id, user_id),

                FOREIGN KEY(group_id)
                    REFERENCES groups(id) ON DELETE CASCADE,

                FOREIGN KEY(user_id)
                    REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS group_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_id INTEGER NOT NULL,
                sender_id INTEGER NOT NULL,
                body TEXT NOT NULL,
                created_at TEXT NOT NULL,

                FOREIGN KEY(group_id)
                    REFERENCES groups(id) ON DELETE CASCADE,

                FOREIGN KEY(sender_id)
                    REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS group_messages_index
            ON group_messages(group_id, id);
        """)

        # Add new profile fields to older databases.
        user_columns = {
            row["name"]
            for row in con.execute("PRAGMA table_info(users)").fetchall()
        }

        if "status" not in user_columns:
            con.execute(
                "ALTER TABLE users ADD COLUMN status TEXT NOT NULL DEFAULT ''"
            )

        if "avatar" not in user_columns:
            con.execute(
                "ALTER TABLE users ADD COLUMN avatar TEXT NOT NULL DEFAULT ''"
            )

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
            SELECT id, username, display_name, status, avatar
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


def api_login_required(function):
    @wraps(function)
    def wrapper(*args, **kwargs):
        if not current_user():
            return jsonify({"error": "Please log in again."}), 401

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


def valid_api_csrf():
    token = request.headers.get("X-CSRF-Token", "")
    expected = session.get("csrf_token", "")

    return bool(
        token and expected and
        secrets.compare_digest(token, expected)
    )


def is_group_member(con, group_id, user_id):
    return con.execute(
        """
        SELECT 1
        FROM group_members
        WHERE group_id = ? AND user_id = ?
        """,
        (group_id, user_id)
    ).fetchone() is not None


def group_room(group_id):
    return f"group:{group_id}"


def allowed_image(filename):
    return (
        "." in filename and
        filename.rsplit(".", 1)[1].lower() in ALLOWED_IMAGE_EXTENSIONS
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
            flash(
                "Username must be 3-24 letters, numbers or underscores.",
                "error"
            )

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
        con.execute("DELETE FROM group_messages")
        con.execute("DELETE FROM group_members")
        con.execute("DELETE FROM groups")
        con.execute("DELETE FROM messages")
        con.execute("DELETE FROM users")

        con.execute("""
            DELETE FROM sqlite_sequence
            WHERE name IN (
                'users', 'messages', 'groups', 'group_messages'
            )
        """)

        con.commit()

    online_sids.clear()

    return jsonify({
        "success": True,
        "message": "All accounts, groups and chats have been deleted."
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
            SELECT id, username, display_name, status, avatar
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
# SEARCH USERS
# ==========================================

@app.get("/api/users/search")
@api_login_required
def search_users():

    user = current_user()
    query = request.args.get("q", "").strip()

    if len(query) < 1:
        return jsonify([])

    with closing(get_db()) as con:
        users = con.execute(
            """
            SELECT id, username, display_name, status, avatar
            FROM users
            WHERE id != ?
              AND (
                username LIKE ? ESCAPE '\\'
                OR display_name LIKE ? ESCAPE '\\'
              )
            ORDER BY display_name COLLATE NOCASE
            LIMIT 30
            """,
            (
                user["id"],
                "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%",
                "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            )
        ).fetchall()

    return jsonify([dict(person) for person in users])


# ==========================================
# MESSAGE HISTORY
# ==========================================

@app.get("/api/messages/<int:other_id>")
@api_login_required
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
@api_login_required
def update_profile():

    if not valid_api_csrf():
        return jsonify({"error": "Invalid security token."}), 403

    user = current_user()

    username = request.form.get("username", "").strip()
    display_name = request.form.get("display_name", "").strip()
    status = request.form.get("status", "").strip()

    if not re.fullmatch(r"[A-Za-z0-9_]{3,24}", username):
        return jsonify({
            "error": "Username must be 3-24 letters, numbers or underscores."
        }), 400

    if not 2 <= len(display_name) <= 40:
        return jsonify({
            "error": "Display name must be 2-40 characters."
        }), 400

    if len(status) > 100:
        return jsonify({
            "error": "Status must be 100 characters or fewer."
        }), 400

    avatar_url = user.get("avatar", "")

    image = request.files.get("avatar")

    if image and image.filename:
        if not allowed_image(image.filename):
            return jsonify({
                "error": "Use a PNG, JPG, GIF or WEBP image."
            }), 400

        extension = secure_filename(image.filename).rsplit(".", 1)[1].lower()
        filename = secrets.token_hex(16) + "." + extension

        image.save(os.path.join(UPLOAD_FOLDER, filename))

        avatar_url = url_for(
            "static",
            filename="uploads/" + filename
        )

    try:
        with closing(get_db()) as con:
            con.execute(
                """
                UPDATE users
                SET username = ?,
                    display_name = ?,
                    status = ?,
                    avatar = ?
                WHERE id = ?
                """,
                (
                    username,
                    display_name,
                    status,
                    avatar_url,
                    user["id"]
                )
            )

            con.commit()

    except sqlite3.IntegrityError:
        return jsonify({
            "error": "That username is already taken."
        }), 409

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
        groups = con.execute(
            """
            SELECT
                g.id,
                g.name,
                g.created_by,
                g.created_at,
                (
                    SELECT COUNT(*)
                    FROM group_members gm2
                    WHERE gm2.group_id = g.id
                ) AS member_count

            FROM groups g

            JOIN group_members gm
                ON gm.group_id = g.id

            WHERE gm.user_id = ?

            ORDER BY g.id DESC
            """,
            (user["id"],)
        ).fetchall()

    return jsonify([dict(group) for group in groups])


# ==========================================
# CREATE GROUP
# ==========================================

@app.post("/api/groups")
@api_login_required
def create_group():

    if not valid_api_csrf():
        return jsonify({"error": "Invalid security token."}), 403

    user = current_user()
    data = request.get_json(silent=True) or {}

    name = str(data.get("name", "")).strip()
    member_ids = data.get("member_ids", [])

    if not 2 <= len(name) <= 50:
        return jsonify({
            "error": "Group name must be 2-50 characters."
        }), 400

    if not isinstance(member_ids, list):
        return jsonify({"error": "Invalid member list."}), 400

    try:
        member_ids = list({
            int(member_id)
            for member_id in member_ids
            if int(member_id) != user["id"]
        })
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid member list."}), 400

    if not member_ids:
        return jsonify({
            "error": "Select at least one other member."
        }), 400

    if len(member_ids) > 50:
        return jsonify({
            "error": "A group can have up to 50 other members."
        }), 400

    with closing(get_db()) as con:

        placeholders = ",".join("?" for _ in member_ids)

        valid_members = con.execute(
            f"""
            SELECT id
            FROM users
            WHERE id IN ({placeholders})
            """,
            member_ids
        ).fetchall()

        if len(valid_members) != len(member_ids):
            return jsonify({
                "error": "One or more selected members do not exist."
            }), 400

        cursor = con.execute(
            """
            INSERT INTO groups (name, created_by, created_at)
            VALUES (?, ?, ?)
            """,
            (name, user["id"], utc_now())
        )

        group_id = cursor.lastrowid

        all_members = [user["id"]] + member_ids

        for member_id in all_members:
            con.execute(
                """
                INSERT INTO group_members (group_id, user_id, joined_at)
                VALUES (?, ?, ?)
                """,
                (group_id, member_id, utc_now())
            )

        con.commit()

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

        if not is_group_member(con, group_id, user["id"]):
            return jsonify({"error": "Group not found."}), 404

        group = con.execute(
            """
            SELECT id, name, created_by, created_at
            FROM groups
            WHERE id = ?
            """,
            (group_id,)
        ).fetchone()

        members = con.execute(
            """
            SELECT
                u.id,
                u.username,
                u.display_name,
                u.status,
                u.avatar
            FROM group_members gm
            JOIN users u ON u.id = gm.user_id
            WHERE gm.group_id = ?
            ORDER BY u.display_name COLLATE NOCASE
            """,
            (group_id,)
        ).fetchall()

    return jsonify({
        "group": dict(group),
        "members": [dict(member) for member in members],
        "is_creator": group["created_by"] == user["id"]
    })


# ==========================================
# UPDATE GROUP SETTINGS
# ==========================================

@app.post("/api/groups/<int:group_id>/settings")
@api_login_required
def update_group_settings(group_id):

    if not valid_api_csrf():
        return jsonify({"error": "Invalid security token."}), 403

    user = current_user()
    data = request.get_json(silent=True) or {}

    name = str(data.get("name", "")).strip()

    if not 2 <= len(name) <= 50:
        return jsonify({
            "error": "Group name must be 2-50 characters."
        }), 400

    with closing(get_db()) as con:

        group = con.execute(
            "SELECT created_by FROM groups WHERE id = ?",
            (group_id,)
        ).fetchone()

        if not group or not is_group_member(con, group_id, user["id"]):
            return jsonify({"error": "Group not found."}), 404

        if group["created_by"] != user["id"]:
            return jsonify({
                "error": "Only the group creator can rename this group."
            }), 403

        con.execute(
            "UPDATE groups SET name = ? WHERE id = ?",
            (name, group_id)
        )

        con.commit()

    socketio.emit(
        "group_updated",
        {"group_id": group_id, "name": name},
        to=group_room(group_id)
    )

    return jsonify({"success": True, "name": name})


# ==========================================
# ADD GROUP MEMBERS
# ==========================================

@app.post("/api/groups/<int:group_id>/members")
@api_login_required
def add_group_members(group_id):

    if not valid_api_csrf():
        return jsonify({"error": "Invalid security token."}), 403

    user = current_user()
    data = request.get_json(silent=True) or {}
    member_ids = data.get("member_ids", [])

    if not isinstance(member_ids, list) or not member_ids:
        return jsonify({"error": "Select members to add."}), 400

    try:
        member_ids = list({
            int(member_id)
            for member_id in member_ids
            if int(member_id) != user["id"]
        })
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid member list."}), 400

    with closing(get_db()) as con:

        if not is_group_member(con, group_id, user["id"]):
            return jsonify({"error": "Group not found."}), 404

        placeholders = ",".join("?" for _ in member_ids)

        valid_members = con.execute(
            f"SELECT id FROM users WHERE id IN ({placeholders})",
            member_ids
        ).fetchall()

        if len(valid_members) != len(member_ids):
            return jsonify({"error": "A selected user does not exist."}), 400

        existing_count = con.execute(
            "SELECT COUNT(*) AS total FROM group_members WHERE group_id = ?",
            (group_id,)
        ).fetchone()["total"]

        if existing_count + len(member_ids) > 51:
            return jsonify({"error": "This group has reached its member limit."}), 400

        for member_id in member_ids:
            con.execute(
                """
                INSERT OR IGNORE INTO group_members
                (group_id, user_id, joined_at)
                VALUES (?, ?, ?)
                """,
                (group_id, member_id, utc_now())
            )

        con.commit()

    # Refresh group rooms for connected members.
    with closing(get_db()) as con:
        all_members = con.execute(
            "SELECT user_id FROM group_members WHERE group_id = ?",
            (group_id,)
        ).fetchall()

    for member in all_members:
        for sid in online_sids.get(member["user_id"], set()):
            socketio.server.enter_room(sid, group_room(group_id), namespace="/")

    socketio.emit(
        "group_updated",
        {"group_id": group_id},
        to=group_room(group_id)
    )

    return jsonify({"success": True})


# ==========================================
# LEAVE GROUP
# ==========================================

@app.post("/api/groups/<int:group_id>/leave")
@api_login_required
def leave_group(group_id):

    if not valid_api_csrf():
        return jsonify({"error": "Invalid security token."}), 403

    user = current_user()

    with closing(get_db()) as con:

        group = con.execute(
            "SELECT created_by FROM groups WHERE id = ?",
            (group_id,)
        ).fetchone()

        if not group or not is_group_member(con, group_id, user["id"]):
            return jsonify({"error": "Group not found."}), 404

        if group["created_by"] == user["id"]:
            return jsonify({
                "error": "The group creator cannot leave. Transfer ownership first or delete the group."
            }), 400

        con.execute(
            """
            DELETE FROM group_members
            WHERE group_id = ? AND user_id = ?
            """,
            (group_id, user["id"])
        )

        con.commit()

    return jsonify({"success": True})


# ==========================================
# DELETE GROUP
# ==========================================

@app.delete("/api/groups/<int:group_id>")
@api_login_required
def delete_group(group_id):

    if not valid_api_csrf():
        return jsonify({"error": "Invalid security token."}), 403

    user = current_user()

    with closing(get_db()) as con:

        group = con.execute(
            "SELECT created_by FROM groups WHERE id = ?",
            (group_id,)
        ).fetchone()

        if not group or group["created_by"] != user["id"]:
            return jsonify({
                "error": "Only the group creator can delete this group."
            }), 403

        con.execute("DELETE FROM groups WHERE id = ?", (group_id,))
        con.commit()

    return jsonify({"success": True})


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

        messages = con.execute(
            """
            SELECT
                gm.id,
                gm.group_id,
                gm.sender_id,
                gm.body,
                gm.created_at,
                u.display_name AS sender_name

            FROM group_messages gm

            JOIN users u ON u.id = gm.sender_id

            WHERE gm.group_id = ?

            ORDER BY gm.id DESC
            LIMIT 200
            """,
            (group_id,)
        ).fetchall()

    return jsonify([
        dict(message)
        for message in reversed(messages)
    ])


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

    with closing(get_db()) as con:
        groups = con.execute(
            """
            SELECT group_id
            FROM group_members
            WHERE user_id = ?
            """,
            (user["id"],)
        ).fetchall()

    for group in groups:
        join_room(group_room(group["group_id"]))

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
# SEND PRIVATE MESSAGE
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
# PRIVATE TYPING INDICATOR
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
# SEND GROUP MESSAGE
# ==========================================

@socketio.on("send_group_message")
def send_group_message(data):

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

        cursor = con.execute(
            """
            INSERT INTO group_messages
            (group_id, sender_id, body, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (group_id, user["id"], body, created_at)
        )

        message = {
            "id": cursor.lastrowid,
            "group_id": group_id,
            "sender_id": user["id"],
            "body": body,
            "created_at": created_at,
            "sender_name": user["display_name"]
        }

        con.commit()

    emit(
        "new_group_message",
        message,
        to=group_room(group_id)
    )


# ==========================================
# GROUP TYPING INDICATOR
# ==========================================

@socketio.on("group_typing")
def group_typing(data):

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

    emit(
        "group_typing",
        {
            "group_id": group_id,
            "user_id": user["id"],
            "display_name": user["display_name"]
        },
        to=group_room(group_id),
        include_self=False
    )


# ==========================================
# ERROR HANDLING
# ==========================================

@app.errorhandler(404)
def not_found(error):

    if request.path.startswith("/api/"):
        return jsonify({"error": "Not found"}), 404

    return "Page not found", 404


@app.errorhandler(413)
def file_too_large(error):

    if request.path.startswith("/api/"):
        return jsonify({"error": "Image must be smaller than 8 MB."}), 413

    return "File too large.", 413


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
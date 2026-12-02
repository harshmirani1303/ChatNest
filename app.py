
import os
import re
import sqlite3
import secrets
import uuid

from functools import wraps
from datetime import datetime, timezone
from contextlib import contextmanager

from flask import (
    Flask, render_template, request, redirect, url_for,
    session, flash, jsonify, abort
)

from flask_socketio import SocketIO, emit
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename


BASE_DIR = os.path.abspath(os.path.dirname(__file__))
DATABASE = os.path.join(BASE_DIR, "chatz.db")
UPLOAD_FOLDER = os.path.join(BASE_DIR, "static", "uploads")

os.makedirs(UPLOAD_FOLDER, exist_ok=True)

app = Flask(__name__)

app.config["SECRET_KEY"] = os.environ.get(
    "SECRET_KEY",
    "chatz-local-development-key-change-this-before-deployment"
)

app.config["MAX_CONTENT_LENGTH"] = 3 * 1024 * 1024
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER

socketio = SocketIO(app, cors_allowed_origins=None)

ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp"}


# ---------------- DATABASE ----------------

@contextmanager
def get_db():
    db = sqlite3.connect(DATABASE, timeout=20)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")

    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def now():
    return datetime.now(timezone.utc).isoformat()


def init_db():
    with get_db() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL COLLATE NOCASE UNIQUE,
            display_name TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            status TEXT DEFAULT '',
            avatar TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sender_id INTEGER NOT NULL,
            recipient_id INTEGER NOT NULL,
            body TEXT NOT NULL,
            created_at TEXT NOT NULL,
            edited_at TEXT,
            FOREIGN KEY(sender_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY(recipient_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS groups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            owner_id INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(owner_id) REFERENCES users(id) ON DELETE CASCADE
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
            edited_at TEXT,
            FOREIGN KEY(group_id) REFERENCES groups(id) ON DELETE CASCADE,
            FOREIGN KEY(sender_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_messages_pair
        ON messages(sender_id, recipient_id);

        CREATE INDEX IF NOT EXISTS idx_group_messages
        ON group_messages(group_id, id);
        """)

        # Existing database migrations.

        columns = {
            row["name"]
            for row in db.execute(
                "PRAGMA table_info(users)"
            ).fetchall()
        }

        if "status" not in columns:
            db.execute(
                "ALTER TABLE users ADD COLUMN status TEXT DEFAULT ''"
            )

        if "avatar" not in columns:
            db.execute(
                "ALTER TABLE users ADD COLUMN avatar TEXT DEFAULT ''"
            )

        # Private message editing migration.

        message_columns = {
            row["name"]
            for row in db.execute(
                "PRAGMA table_info(messages)"
            ).fetchall()
        }

        if "edited_at" not in message_columns:
            db.execute(
                "ALTER TABLE messages ADD COLUMN edited_at TEXT"
            )

        # Group message editing migration.

        group_message_columns = {
            row["name"]
            for row in db.execute(
                "PRAGMA table_info(group_messages)"
            ).fetchall()
        }

        if "edited_at" not in group_message_columns:
            db.execute(
                "ALTER TABLE group_messages ADD COLUMN edited_at TEXT"
            )


init_db()


# ---------------- HELPERS ----------------

def current_user():
    user_id = session.get("user_id")

    if not user_id:
        return None

    with get_db() as db:
        return db.execute(
            "SELECT * FROM users WHERE id = ?",
            (user_id,)
        ).fetchone()


def login_required(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        if not current_user():
            if request.path.startswith("/api/"):
                return jsonify({
                    "error": "Please sign in again."
                }), 401

            return redirect(url_for("login"))

        return func(*args, **kwargs)

    return wrapper


def csrf_token():
    token = session.get("csrf_token")

    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token

    return token


@app.context_processor
def inject_csrf():
    return {"csrf_token": csrf_token()}


@app.before_request
def protect_posts():
    if request.path == "/admin/reset-everything":
        return

    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        supplied = (
            request.headers.get("X-CSRF-Token")
            or request.form.get("csrf_token")
        )

        expected = session.get("csrf_token")

        if (
            not expected
            or not supplied
            or not secrets.compare_digest(
                str(supplied), str(expected)
            )
        ):
            if request.path.startswith("/api/"):
                return jsonify({
                    "error": "Security token expired. Refresh the page."
                }), 400

            abort(400, description="Invalid security token.")


def allowed_image(filename):
    return (
        "." in filename
        and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS
    )


def user_data(row):
    return {
        "id": row["id"],
        "username": row["username"],
        "display_name": row["display_name"],
        "status": row["status"] or "",
        "avatar": row["avatar"] or ""
    }


def is_group_member(db, group_id, user_id):
    return db.execute(
        """SELECT 1 FROM group_members
           WHERE group_id = ? AND user_id = ?""",
        (group_id, user_id)
    ).fetchone() is not None


def group_data(db, group_id, user_id):
    group = db.execute(
        "SELECT * FROM groups WHERE id = ?",
        (group_id,)
    ).fetchone()

    if not group or not is_group_member(db, group_id, user_id):
        return None

    members = db.execute("""
        SELECT u.id, u.username, u.display_name, u.avatar
        FROM users u
        JOIN group_members gm ON gm.user_id = u.id
        WHERE gm.group_id = ?
        ORDER BY u.display_name COLLATE NOCASE
    """, (group_id,)).fetchall()

    return {
        "id": group["id"],
        "name": group["name"],
        "owner_id": group["owner_id"],
        "members": [dict(member) for member in members],
        "member_count": len(members)
    }


def notify_group_members(group_id):
    with get_db() as db:
        members = db.execute(
            "SELECT user_id FROM group_members WHERE group_id = ?",
            (group_id,)
        ).fetchall()

    for member in members:
        socketio.emit(
            "group_updated",
            {"group_id": group_id},
            room=f"user_{member['user_id']}"
        )


# ---------------- ADMIN RESET ----------------

@app.post("/admin/reset-everything")
def reset_everything():
    admin_key = os.environ.get("RESET_ADMIN_KEY")

    if not admin_key:
        return jsonify({
            "error": "RESET_ADMIN_KEY is not configured on the server."
        }), 503

    supplied_key = request.headers.get("X-Admin-Key", "")

    if not supplied_key or not secrets.compare_digest(
        supplied_key, admin_key
    ):
        return jsonify({"error": "Invalid admin key."}), 403

    with get_db() as db:
        avatars = db.execute(
            "SELECT avatar FROM users WHERE avatar IS NOT NULL"
        ).fetchall()

        db.execute("DELETE FROM users")

        db.execute("""
            DELETE FROM sqlite_sequence
            WHERE name IN (
                'users', 'messages', 'groups',
                'group_members', 'group_messages'
            )
        """)

    for row in avatars:
        avatar = row["avatar"] or ""

        if avatar.startswith("/static/uploads/"):
            filename = os.path.basename(avatar)
            file_path = os.path.join(UPLOAD_FOLDER, filename)

            if os.path.isfile(file_path):
                try:
                    os.remove(file_path)
                except OSError:
                    app.logger.warning(
                        "Could not remove profile picture: %s",
                        filename
                    )

    return jsonify({
        "success": True,
        "message": "All accounts and their related data have been deleted."
    }), 200


# ---------------- PAGES ----------------

@app.route("/")
def home():
    return redirect(
        url_for("chat" if current_user() else "login")
    )


@app.route("/register", methods=["GET", "POST"])
def register():
    if current_user():
        return redirect(url_for("chat"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        display_name = request.form.get("display_name", "").strip()
        password = request.form.get("password", "")

        if not re.fullmatch(r"[A-Za-z0-9_]{3,24}", username):
            flash(
                "Username must be 3–24 letters, numbers, or underscores.",
                "error"
            )
            return render_template("register.html")

        if not display_name or len(display_name) > 40:
            flash(
                "Enter a display name of up to 40 characters.",
                "error"
            )
            return render_template("register.html")

        if len(password) < 8:
            flash(
                "Password must be at least 8 characters.",
                "error"
            )
            return render_template("register.html")

        try:
            with get_db() as db:
                db.execute("""
                    INSERT INTO users
                    (username, display_name, password_hash, created_at)
                    VALUES (?, ?, ?, ?)
                """, (
                    username,
                    display_name,
                    generate_password_hash(password),
                    now()
                ))

            flash(
                "Account created! You can now sign in.",
                "success"
            )

            return redirect(url_for("login"))

        except sqlite3.IntegrityError:
            flash("That username is already taken.", "error")

    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user():
        return redirect(url_for("chat"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        with get_db() as db:
            user = db.execute(
                """SELECT * FROM users
                   WHERE username = ? COLLATE NOCASE""",
                (username,)
            ).fetchone()

        if user and check_password_hash(
            user["password_hash"], password
        ):
            session.clear()
            session["user_id"] = user["id"]
            csrf_token()

            return redirect(url_for("chat"))

        flash("Incorrect username or password.", "error")

    return render_template("login.html")


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/chat")
@login_required
def chat():
    me = current_user()

    with get_db() as db:
        users = db.execute("""
            SELECT id, username, display_name, status, avatar
            FROM users
            WHERE id != ?
            ORDER BY display_name COLLATE NOCASE
        """, (me["id"],)).fetchall()

    return render_template(
        "chat.html",
        user=user_data(me),
        users=[user_data(person) for person in users]
    )


# ---------------- USER SEARCH ----------------

@app.get("/api/users/search")
@login_required
def search_users():
    me = current_user()
    query = request.args.get("q", "").strip()

    with get_db() as db:
        if query:
            rows = db.execute("""
                SELECT id, username, display_name, status, avatar
                FROM users
                WHERE id != ?
                  AND (username LIKE ? OR display_name LIKE ?)
                ORDER BY display_name COLLATE NOCASE
                LIMIT 30
            """, (
                me["id"],
                f"%{query}%",
                f"%{query}%"
            )).fetchall()
        else:
            rows = db.execute("""
                SELECT id, username, display_name, status, avatar
                FROM users
                WHERE id != ?
                ORDER BY display_name COLLATE NOCASE
            """, (me["id"],)).fetchall()

    return jsonify([user_data(row) for row in rows])


# ---------------- PRIVATE MESSAGES ----------------

@app.get("/api/messages/<int:other_id>")
@login_required
def get_messages(other_id):
    me = current_user()

    if other_id == me["id"]:
        return jsonify({
            "error": "Invalid conversation."
        }), 400

    with get_db() as db:
        other = db.execute(
            "SELECT id FROM users WHERE id = ?",
            (other_id,)
        ).fetchone()

        if not other:
            return jsonify({
                "error": "User not found."
            }), 404

        rows = db.execute("""
            SELECT
                m.id,
                m.sender_id,
                m.recipient_id,
                m.body,
                m.created_at,
                m.edited_at,
                u.display_name,
                u.username,
                u.avatar
            FROM messages m
            JOIN users u ON u.id = m.sender_id
            WHERE (m.sender_id = ? AND m.recipient_id = ?)
               OR (m.sender_id = ? AND m.recipient_id = ?)
            ORDER BY m.id ASC
            LIMIT 500
        """, (
            me["id"],
            other_id,
            other_id,
            me["id"]
        )).fetchall()

    return jsonify([dict(row) for row in rows])


# ---------------- PRIVATE MESSAGE EDIT ----------------

@app.patch("/api/messages/<int:message_id>")
@login_required
def edit_message(message_id):
    me = current_user()
    data = request.get_json(silent=True) or {}

    body = str(data.get("body", "")).strip()

    if not body:
        return jsonify({
            "error": "Message cannot be empty."
        }), 400

    if len(body) > 4000:
        return jsonify({
            "error": "Message cannot exceed 4000 characters."
        }), 400

    edited_at = now()

    with get_db() as db:
        message = db.execute("""
            SELECT *
            FROM messages
            WHERE id = ?
        """, (message_id,)).fetchone()

        if not message:
            return jsonify({
                "error": "Message not found."
            }), 404

        if message["sender_id"] != me["id"]:
            return jsonify({
                "error": "You can only edit your own messages."
            }), 403

        db.execute("""
            UPDATE messages
            SET body = ?, edited_at = ?
            WHERE id = ?
        """, (
            body,
            edited_at,
            message_id
        ))

        updated_message = {
            "id": message_id,
            "sender_id": message["sender_id"],
            "recipient_id": message["recipient_id"],
            "body": body,
            "edited_at": edited_at
        }

        sender_id = message["sender_id"]
        recipient_id = message["recipient_id"]

    socketio.emit(
        "message_edited",
        updated_message,
        room=f"user_{sender_id}"
    )

    socketio.emit(
        "message_edited",
        updated_message,
        room=f"user_{recipient_id}"
    )

    return jsonify({
        "success": True,
        "message": updated_message
    })


# ---------------- PRIVATE MESSAGE DELETE ----------------

@app.delete("/api/messages/<int:message_id>")
@login_required
def delete_message(message_id):
    me = current_user()

    with get_db() as db:
        message = db.execute("""
            SELECT *
            FROM messages
            WHERE id = ?
        """, (message_id,)).fetchone()

        if not message:
            return jsonify({
                "error": "Message not found."
            }), 404

        if message["sender_id"] != me["id"]:
            return jsonify({
                "error": "You can only delete your own messages."
            }), 403

        sender_id = message["sender_id"]
        recipient_id = message["recipient_id"]

        db.execute(
            "DELETE FROM messages WHERE id = ?",
            (message_id,)
        )

    deleted_message = {
        "id": message_id
    }

    socketio.emit(
        "message_deleted",
        deleted_message,
        room=f"user_{sender_id}"
    )

    socketio.emit(
        "message_deleted",
        deleted_message,
        room=f"user_{recipient_id}"
    )

    return jsonify({
        "success": True
    })


# ---------------- GROUPS ----------------

@app.get("/api/groups")
@login_required
def get_groups():
    me = current_user()

    with get_db() as db:
        rows = db.execute("""
            SELECT g.id, g.name, g.owner_id,
                   COUNT(gm.user_id) AS member_count
            FROM groups g
            JOIN group_members gm ON gm.group_id = g.id
            WHERE g.id IN (
                SELECT group_id
                FROM group_members
                WHERE user_id = ?
            )
            GROUP BY g.id
            ORDER BY g.id DESC
        """, (me["id"],)).fetchall()

    return jsonify([dict(row) for row in rows])


@app.post("/api/groups")
@login_required
def create_group():
    me = current_user()
    data = request.get_json(silent=True) or {}

    name = str(data.get("name", "")).strip()
    member_ids = data.get("member_ids", [])

    if not name or len(name) > 50:
        return jsonify({
            "error": "Group name must be 1–50 characters."
        }), 400

    if not isinstance(member_ids, list):
        return jsonify({
            "error": "Invalid member list."
        }), 400

    try:
        member_ids = list({
            int(value)
            for value in member_ids
            if int(value) != me["id"]
        })
    except (ValueError, TypeError):
        return jsonify({
            "error": "Invalid member selected."
        }), 400

    with get_db() as db:
        if member_ids:
            placeholders = ",".join(
                "?" for _ in member_ids
            )

            found = db.execute(
                f"SELECT id FROM users WHERE id IN ({placeholders})",
                member_ids
            ).fetchall()

            if len(found) != len(member_ids):
                return jsonify({
                    "error": "A selected user does not exist."
                }), 400

        cursor = db.execute("""
            INSERT INTO groups (name, owner_id, created_at)
            VALUES (?, ?, ?)
        """, (
            name,
            me["id"],
            now()
        ))

        group_id = cursor.lastrowid

        for member_id in [me["id"]] + member_ids:
            db.execute("""
                INSERT INTO group_members
                (group_id, user_id, joined_at)
                VALUES (?, ?, ?)
            """, (
                group_id,
                member_id,
                now()
            ))

        result = group_data(
            db,
            group_id,
            me["id"]
        )

    notify_group_members(group_id)

    return jsonify(result), 201


@app.get("/api/groups/<int:group_id>")
@login_required
def get_group(group_id):
    me = current_user()

    with get_db() as db:
        result = group_data(
            db,
            group_id,
            me["id"]
        )

    if not result:
        return jsonify({
            "error": "Group not found."
        }), 404

    return jsonify(result)


@app.get("/api/groups/<int:group_id>/messages")
@login_required
def get_group_messages(group_id):
    me = current_user()

    with get_db() as db:
        if not is_group_member(
            db,
            group_id,
            me["id"]
        ):
            return jsonify({
                "error": "Group not found."
            }), 404

        rows = db.execute("""
            SELECT
                gm.id,
                gm.group_id,
                gm.sender_id,
                gm.body,
                gm.created_at,
                gm.edited_at,
                u.display_name,
                u.username,
                u.avatar
            FROM group_messages gm
            JOIN users u ON u.id = gm.sender_id
            WHERE gm.group_id = ?
            ORDER BY gm.id ASC
            LIMIT 500
        """, (group_id,)).fetchall()

    return jsonify([dict(row) for row in rows])


# ---------------- GROUP MESSAGE EDIT ----------------

@app.patch("/api/group-messages/<int:message_id>")
@login_required
def edit_group_message(message_id):
    me = current_user()
    data = request.get_json(silent=True) or {}

    body = str(data.get("body", "")).strip()

    if not body:
        return jsonify({
            "error": "Message cannot be empty."
        }), 400

    if len(body) > 4000:
        return jsonify({
            "error": "Message cannot exceed 4000 characters."
        }), 400

    edited_at = now()

    with get_db() as db:
        message = db.execute("""
            SELECT *
            FROM group_messages
            WHERE id = ?
        """, (message_id,)).fetchone()

        if not message:
            return jsonify({
                "error": "Message not found."
            }), 404

        if message["sender_id"] != me["id"]:
            return jsonify({
                "error": "You can only edit your own messages."
            }), 403

        group_id = message["group_id"]

        if not is_group_member(
            db,
            group_id,
            me["id"]
        ):
            return jsonify({
                "error": "Group not found."
            }), 404

        db.execute("""
            UPDATE group_messages
            SET body = ?, edited_at = ?
            WHERE id = ?
        """, (
            body,
            edited_at,
            message_id
        ))

        updated_message = {
            "id": message_id,
            "group_id": group_id,
            "sender_id": message["sender_id"],
            "body": body,
            "edited_at": edited_at
        }

        members = db.execute("""
            SELECT user_id
            FROM group_members
            WHERE group_id = ?
        """, (group_id,)).fetchall()

    for member in members:
        socketio.emit(
            "group_message_edited",
            updated_message,
            room=f"user_{member['user_id']}"
        )

    return jsonify({
        "success": True,
        "message": updated_message
    })


# ---------------- GROUP MESSAGE DELETE ----------------

@app.delete("/api/group-messages/<int:message_id>")
@login_required
def delete_group_message(message_id):
    me = current_user()

    with get_db() as db:
        message = db.execute("""
            SELECT *
            FROM group_messages
            WHERE id = ?
        """, (message_id,)).fetchone()

        if not message:
            return jsonify({
                "error": "Message not found."
            }), 404

        if message["sender_id"] != me["id"]:
            return jsonify({
                "error": "You can only delete your own messages."
            }), 403

        group_id = message["group_id"]

        if not is_group_member(
            db,
            group_id,
            me["id"]
        ):
            return jsonify({
                "error": "Group not found."
            }), 404

        db.execute(
            "DELETE FROM group_messages WHERE id = ?",
            (message_id,)
        )

        members = db.execute("""
            SELECT user_id
            FROM group_members
            WHERE group_id = ?
        """, (group_id,)).fetchall()

    deleted_message = {
        "id": message_id,
        "group_id": group_id
    }

    for member in members:
        socketio.emit(
            "group_message_deleted",
            deleted_message,
            room=f"user_{member['user_id']}"
        )

    return jsonify({
        "success": True
    })


# ---------------- GROUP SETTINGS ----------------

@app.post("/api/groups/<int:group_id>/settings")
@login_required
def update_group_settings(group_id):
    me = current_user()
    data = request.get_json(silent=True) or {}

    name = str(data.get("name", "")).strip()

    if not name or len(name) > 50:
        return jsonify({
            "error": "Group name must be 1–50 characters."
        }), 400

    with get_db() as db:
        group = db.execute(
            "SELECT * FROM groups WHERE id = ?",
            (group_id,)
        ).fetchone()

        if not group or not is_group_member(
            db,
            group_id,
            me["id"]
        ):
            return jsonify({
                "error": "Group not found."
            }), 404

        if group["owner_id"] != me["id"]:
            return jsonify({
                "error": "Only the group owner can rename this group."
            }), 403

        db.execute(
            "UPDATE groups SET name = ? WHERE id = ?",
            (name, group_id)
        )

    notify_group_members(group_id)

    return jsonify({
        "success": True,
        "name": name
    })


@app.post("/api/groups/<int:group_id>/members")
@login_required
def add_group_members(group_id):
    me = current_user()
    data = request.get_json(silent=True) or {}

    member_ids = data.get("member_ids", [])

    if not isinstance(member_ids, list):
        return jsonify({
            "error": "Invalid member list."
        }), 400

    try:
        member_ids = list({
            int(value)
            for value in member_ids
        })
    except (ValueError, TypeError):
        return jsonify({
            "error": "Invalid member selected."
        }), 400

    with get_db() as db:
        group = db.execute(
            "SELECT * FROM groups WHERE id = ?",
            (group_id,)
        ).fetchone()

        if not group or not is_group_member(
            db,
            group_id,
            me["id"]
        ):
            return jsonify({
                "error": "Group not found."
            }), 404

        if group["owner_id"] != me["id"]:
            return jsonify({
                "error": "Only the group owner can add members."
            }), 403

        for member_id in member_ids:
            if not db.execute(
                "SELECT id FROM users WHERE id = ?",
                (member_id,)
            ).fetchone():
                return jsonify({
                    "error": "A selected user does not exist."
                }), 400

            db.execute("""
                INSERT OR IGNORE INTO group_members
                (group_id, user_id, joined_at)
                VALUES (?, ?, ?)
            """, (
                group_id,
                member_id,
                now()
            ))

    notify_group_members(group_id)

    return jsonify({
        "success": True
    })


@app.post("/api/groups/<int:group_id>/leave")
@login_required
def leave_group(group_id):
    me = current_user()

    with get_db() as db:
        group = db.execute(
            "SELECT * FROM groups WHERE id = ?",
            (group_id,)
        ).fetchone()

        if not group or not is_group_member(
            db,
            group_id,
            me["id"]
        ):
            return jsonify({
                "error": "Group not found."
            }), 404

        if group["owner_id"] == me["id"]:
            return jsonify({
                "error": "The group owner must delete the group."
            }), 400

        db.execute("""
            DELETE FROM group_members
            WHERE group_id = ? AND user_id = ?
        """, (
            group_id,
            me["id"]
        ))

    socketio.emit(
        "group_updated",
        {"group_id": group_id},
        room=f"user_{me['id']}"
    )

    notify_group_members(group_id)

    return jsonify({
        "success": True
    })


@app.delete("/api/groups/<int:group_id>")
@login_required
def delete_group(group_id):
    me = current_user()

    with get_db() as db:
        group = db.execute(
            "SELECT * FROM groups WHERE id = ?",
            (group_id,)
        ).fetchone()

        if not group or not is_group_member(
            db,
            group_id,
            me["id"]
        ):
            return jsonify({
                "error": "Group not found."
            }), 404

        if group["owner_id"] != me["id"]:
            return jsonify({
                "error": "Only the group owner can delete this group."
            }), 403

        members = db.execute(
            "SELECT user_id FROM group_members WHERE group_id = ?",
            (group_id,)
        ).fetchall()

        db.execute(
            "DELETE FROM groups WHERE id = ?",
            (group_id,)
        )

    for member in members:
        socketio.emit(
            "group_updated",
            {"group_id": group_id},
            room=f"user_{member['user_id']}"
        )

    return jsonify({
        "success": True
    })


# ---------------- PROFILE ----------------

@app.post("/api/profile")
@login_required
def update_profile():
    me = current_user()

    username = request.form.get("username", "").strip()
    display_name = request.form.get("display_name", "").strip()
    status = request.form.get("status", "").strip()

    if not re.fullmatch(r"[A-Za-z0-9_]{3,24}", username):
        return jsonify({
            "error": "Username must be 3–24 letters, numbers, or underscores."
        }), 400

    if not display_name or len(display_name) > 40:
        return jsonify({
            "error": "Display name must be 1–40 characters."
        }), 400

    if len(status) > 100:
        return jsonify({
            "error": "Status must be 100 characters or fewer."
        }), 400

    avatar_url = me["avatar"] or ""
    image = request.files.get("avatar")

    if image and image.filename:
        filename = secure_filename(image.filename)

        if not allowed_image(filename):
            return jsonify({
                "error": "Choose a PNG, JPG, GIF, or WEBP image."
            }), 400

        extension = filename.rsplit(".", 1)[1].lower()
        new_filename = f"{uuid.uuid4().hex}.{extension}"

        image.save(
            os.path.join(UPLOAD_FOLDER, new_filename)
        )

        avatar_url = f"/static/uploads/{new_filename}"

    try:
        with get_db() as db:
            db.execute("""
                UPDATE users
                SET username = ?,
                    display_name = ?,
                    status = ?,
                    avatar = ?
                WHERE id = ?
            """, (
                username,
                display_name,
                status,
                avatar_url,
                me["id"]
            ))

    except sqlite3.IntegrityError:
        return jsonify({
            "error": "That username is already taken."
        }), 409

    return jsonify({
        "success": True,
        "user": {
            "id": me["id"],
            "username": username,
            "display_name": display_name,
            "status": status,
            "avatar": avatar_url
        }
    })


# ---------------- SOCKET.IO ----------------

@socketio.on("connect")
def socket_connect():
    me = current_user()

    if not me:
        return False

    from flask_socketio import join_room

    join_room(f"user_{me['id']}")

    emit("connected", {
        "user_id": me["id"]
    })


# ---------------- SEND PRIVATE MESSAGE ----------------

@socketio.on("send_message")
def socket_send_message(data):
    me = current_user()

    if not me or not isinstance(data, dict):
        return

    try:
        recipient_id = int(data.get("recipient_id"))
    except (ValueError, TypeError):
        return

    body = str(data.get("body", "")).strip()

    if (
        not body
        or len(body) > 4000
        or recipient_id == me["id"]
    ):
        return

    with get_db() as db:
        recipient = db.execute(
            "SELECT id FROM users WHERE id = ?",
            (recipient_id,)
        ).fetchone()

        if not recipient:
            return

        created_at = now()

        cursor = db.execute("""
            INSERT INTO messages
            (sender_id, recipient_id, body, created_at)
            VALUES (?, ?, ?, ?)
        """, (
            me["id"],
            recipient_id,
            body,
            created_at
        ))

        message = {
            "id": cursor.lastrowid,
            "sender_id": me["id"],
            "recipient_id": recipient_id,
            "body": body,
            "created_at": created_at,
            "edited_at": None,
            "display_name": me["display_name"],
            "username": me["username"],
            "avatar": me["avatar"] or ""
        }

    socketio.emit(
        "new_message",
        message,
        room=f"user_{recipient_id}"
    )

    socketio.emit(
        "new_message",
        message,
        room=f"user_{me['id']}"
    )


# ---------------- SEND GROUP MESSAGE ----------------

@socketio.on("send_group_message")
def socket_send_group_message(data):
    me = current_user()

    if not me or not isinstance(data, dict):
        return

    try:
        group_id = int(data.get("group_id"))
    except (ValueError, TypeError):
        return

    body = str(data.get("body", "")).strip()

    if not body or len(body) > 4000:
        return

    with get_db() as db:
        if not is_group_member(
            db,
            group_id,
            me["id"]
        ):
            return

        created_at = now()

        cursor = db.execute("""
            INSERT INTO group_messages
            (group_id, sender_id, body, created_at)
            VALUES (?, ?, ?, ?)
        """, (
            group_id,
            me["id"],
            body,
            created_at
        ))

        message = {
            "id": cursor.lastrowid,
            "group_id": group_id,
            "sender_id": me["id"],
            "body": body,
            "created_at": created_at,
            "edited_at": None,
            "display_name": me["display_name"],
            "username": me["username"],
            "avatar": me["avatar"] or ""
        }

        member_ids = db.execute(
            "SELECT user_id FROM group_members WHERE group_id = ?",
            (group_id,)
        ).fetchall()

    for member in member_ids:
        socketio.emit(
            "new_group_message",
            message,
            room=f"user_{member['user_id']}"
        )


# ---------------- TYPING ----------------

@socketio.on("typing")
def socket_typing(data):
    me = current_user()

    if not me or not isinstance(data, dict):
        return

    try:
        recipient_id = int(data.get("recipient_id"))
    except (ValueError, TypeError):
        return

    if recipient_id == me["id"]:
        return

    with get_db() as db:
        exists = db.execute(
            "SELECT id FROM users WHERE id = ?",
            (recipient_id,)
        ).fetchone()

    if not exists:
        return

    socketio.emit(
        "typing",
        {
            "user_id": me["id"],
            "display_name": me["display_name"]
        },
        room=f"user_{recipient_id}"
    )


@socketio.on("group_typing")
def socket_group_typing(data):
    me = current_user()

    if not me or not isinstance(data, dict):
        return

    try:
        group_id = int(data.get("group_id"))
    except (ValueError, TypeError):
        return

    with get_db() as db:
        if not is_group_member(
            db,
            group_id,
            me["id"]
        ):
            return

        members = db.execute(
            "SELECT user_id FROM group_members WHERE group_id = ?",
            (group_id,)
        ).fetchall()

    payload = {
        "group_id": group_id,
        "user_id": me["id"],
        "display_name": me["display_name"]
    }

    for member in members:
        if member["user_id"] != me["id"]:
            socketio.emit(
                "group_typing",
                payload,
                room=f"user_{member['user_id']}"
            )


# ---------------- RUN APPLICATION ----------------

if __name__ == "__main__":
    socketio.run(
        app,
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 5000)),
        debug=False
    )

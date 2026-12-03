import os
import secrets
import hashlib
import string
import uuid

from io import BytesIO
from functools import wraps
from datetime import datetime, timedelta

from flask import (
    Flask, request, jsonify, session, g,
    send_from_directory, send_file
)

from PIL import Image, ImageOps, UnidentifiedImageError
from cryptography.fernet import Fernet

from werkzeug.security import (
    generate_password_hash,
    check_password_hash
)

from config import (
    SECRET_KEY, HOST, PORT, ADMIN_USERNAME,
    ADMIN_PASSWORD, MESSAGE_PAGE_SIZE
)

from database import (
    connect, init_db, now, save_message,
    decode_message, cleanup_global_messages,
    save_attachment, get_attachment, get_key
)

app = Flask(__name__)
app.secret_key = SECRET_KEY

app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = False  # Set True when using HTTPS
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)

# Image upload settings
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

UPLOAD_DIR = os.path.join(BASE_DIR, "uploads", "images")
THUMBNAIL_DIR = os.path.join(BASE_DIR, "uploads", "thumbnails")

os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(THUMBNAIL_DIR, exist_ok=True)

IMAGE_CIPHER = Fernet(get_key())

MAX_IMAGE_DIMENSION = 1000
THUMBNAIL_DIMENSION = 150
IMAGE_QUALITY = 70



# GENERAL HELPERS

def result(data=None, status=200):
    return jsonify(data or {}), status


def error(message, status=400):
    return jsonify({"error": message}), status


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def make_token(user_id):
    token = secrets.token_urlsafe(40)

    db = connect()
    db.execute("""
        INSERT INTO api_tokens (user_id, token_hash, created_at)
        VALUES (?, ?, ?)
    """, (user_id, token_hash(token), now()))
    db.commit()
    db.close()

    return token


def log_admin(admin_id, action, details=""):
    db = connect()
    db.execute("""
        INSERT INTO admin_logs (admin_id, action, details, created_at)
        VALUES (?, ?, ?, ?)
    """, (admin_id, action, details, now()))
    db.commit()
    db.close()


def login_required(function):
    @wraps(function)
    def wrapper(*args, **kwargs):
        user = None

        authorization = request.headers.get("Authorization", "")

        if authorization.startswith("Bearer "):
            token = authorization[7:]

            db = connect()
            row = db.execute("""
                SELECT users.*
                FROM api_tokens
                JOIN users ON users.id = api_tokens.user_id
                WHERE api_tokens.token_hash = ?
            """, (token_hash(token),)).fetchone()
            db.close()

            user = row

        elif session.get("user_id"):
            db = connect()
            user = db.execute("""
                SELECT * FROM users WHERE id = ?
            """, (session["user_id"],)).fetchone()
            db.close()

        if not user:
            return error("Login required", 401)

        if user["banned_until"]:
            try:
                expiry = datetime.strptime(
                    user["banned_until"], "%Y-%m-%d %H:%M:%S"
                )
                if expiry > datetime.now():
                    return error("Account suspended: " +
                                 (user["ban_reason"] or "No reason given"), 403)
            except ValueError:
                return error("Invalid account suspension record", 403)

        g.user = user
        return function(*args, **kwargs)

    return wrapper


def admin_required(function):
    @wraps(function)
    def wrapper(*args, **kwargs):
        if g.user["role"] != "admin":
            return error("Website administrator permission required", 403)
        return function(*args, **kwargs)

    return wrapper


def get_room(room_id):
    db = connect()
    room = db.execute(
        "SELECT * FROM rooms WHERE id = ?", (room_id,)
    ).fetchone()
    db.close()
    return room


def room_role(room_id, user_id):
    db = connect()
    row = db.execute("""
        SELECT role FROM room_members
        WHERE room_id = ? AND user_id = ?
    """, (room_id, user_id)).fetchone()
    db.close()
    return row["role"] if row else None


def is_room_banned(room_id, user_id):
    db = connect()
    row = db.execute("""
        SELECT 1 FROM room_bans
        WHERE room_id = ? AND user_id = ?
    """, (room_id, user_id)).fetchone()
    db.close()
    return row is not None


def can_manage_room(room, user):
    return (
        user["role"] == "admin"
        or room["owner_id"] == user["id"]
        or room_role(room["id"], user["id"]) == "moderator"
    )


def is_room_owner(room, user):
    return (
        user["role"] == "admin"
        or room["owner_id"] == user["id"]
    )


def room_member(room_id, user_id):
    return room_role(room_id, user_id) is not None


def message_rows(query, params):
    db = connect()
    rows = db.execute(query, params).fetchall()
    db.close()
    return rows


def format_messages(rows):
    messages = []

    db = connect()

    for row in rows:
        message = decode_message(row)
        keys = row.keys()

        message["sender_username"] = (
            row["sender_username"]
            if "sender_username" in keys
            else row["sender_name"]
        )

        message["sender_display_name"] = (
            row["sender_display_name"]
            if "sender_display_name" in keys
            else message["sender_username"]
        )

        message["sender_avatar"] = (
            row["sender_avatar"]
            if "sender_avatar" in keys
            else ""
        )

        message["reply_to"] = None

        reply_to_id = (
            row["reply_to_id"]
            if "reply_to_id" in keys
            else None
        )

        if reply_to_id:
            original = db.execute("""
                SELECT
                    messages.*,
                    users.username AS sender_name,
                    users.username AS sender_username,
                    users.display_name AS sender_display_name,
                    users.avatar AS sender_avatar
                FROM messages
                JOIN users ON users.id = messages.sender_id
                WHERE messages.id = ?
            """, (reply_to_id,)).fetchone()

            if original:
                original_message = decode_message(original)

                message["reply_to"] = {
                    "id": original["id"],
                    "sender_id": original["sender_id"],
                    "sender_username": original["sender_username"],
                    "sender_display_name": original["sender_display_name"],
                    "message": original_message["message"]
                }

        messages.append(message)

    db.close()

    return messages


def validate_reply_target(reply_to_id, room_id, recipient_id):
    if reply_to_id in (None, "", 0):
        return None

    try:
        reply_to_id = int(reply_to_id)
    except (TypeError, ValueError):
        raise ValueError("Invalid reply message")

    db = connect()

    if room_id is not None:
        target = db.execute("""
            SELECT id
            FROM messages
            WHERE id = ?
              AND room_id = ?
              AND recipient_id IS NULL
        """, (reply_to_id, room_id)).fetchone()

    else:
        target = db.execute("""
            SELECT id
            FROM messages
            WHERE id = ?
              AND room_id IS NULL
              AND (
                  (sender_id = ? AND recipient_id = ?)
                  OR
                  (sender_id = ? AND recipient_id = ?)
              )
        """, (
            reply_to_id,
            g.user["id"], recipient_id,
            recipient_id, g.user["id"]
        )).fetchone()

    db.close()

    if not target:
        raise ValueError("Original message not found in this conversation")

    return reply_to_id



def create_room_code(db):
    # 6 characters, excluding easily confused characters.
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

    for _ in range(20):
        code = "".join(
            secrets.choice(alphabet) for _ in range(6)
        )

        existing = db.execute(
            "SELECT 1 FROM rooms WHERE room_code = ?",
            (code,)
        ).fetchone()

        if not existing:
            return code

    raise RuntimeError("Unable to generate a unique room ID")


def create_access_key():
    # Six-digit numeric access code.
    return f"{secrets.randbelow(1000000):06d}"




# IMAGE HELPERS

def encrypt_image_file(data):
    return IMAGE_CIPHER.encrypt(data)


def decrypt_image_file(data):
    return IMAGE_CIPHER.decrypt(data)


def save_encrypted_file(directory, filename, data):
    path = os.path.join(directory, filename)

    encrypted = encrypt_image_file(data)

    with open(path, "wb") as file:
        file.write(encrypted)

    return path


def delete_image_files(filename, thumbnail_filename=None):
    if filename:
        path = os.path.join(UPLOAD_DIR, os.path.basename(filename))

        if os.path.exists(path):
            os.remove(path)

    if thumbnail_filename:
        path = os.path.join(
            THUMBNAIL_DIR,
            os.path.basename(thumbnail_filename)
        )

        if os.path.exists(path):
            os.remove(path)


def process_image(file):
    raw_data = file.read()

    if not raw_data:
        raise ValueError("Empty image file")

    if len(raw_data) > 10 * 1024 * 1024:
        raise ValueError("Image exceeds the 10 MB upload limit")

    try:
        image = Image.open(BytesIO(raw_data))

        if image.format not in ("JPEG", "PNG", "WEBP"):
            raise ValueError("Only JPEG, PNG and WebP images are supported")

        image.load()
        image = ImageOps.exif_transpose(image)

        # Preserve transparency where possible.
        if "A" in image.getbands():
            image = image.convert("RGBA")
        else:
            image = image.convert("RGB")

        # Resize the main image.
        image.thumbnail(
            (MAX_IMAGE_DIMENSION, MAX_IMAGE_DIMENSION),
            Image.Resampling.LANCZOS
        )

        output = BytesIO()

        image.save(
            output,
            format="WEBP",
            quality=IMAGE_QUALITY,
            method=5
        )

        image_data = output.getvalue()

        # Generate thumbnail.
        thumbnail = image.copy()

        thumbnail.thumbnail(
            (THUMBNAIL_DIMENSION, THUMBNAIL_DIMENSION),
            Image.Resampling.LANCZOS
        )

        thumbnail_output = BytesIO()

        thumbnail.save(
            thumbnail_output,
            format="WEBP",
            quality=80,
            method=4
        )

        thumbnail_data = thumbnail_output.getvalue()

        return image_data, thumbnail_data

    except UnidentifiedImageError:
        raise ValueError("Invalid image file")

    except OSError:
        raise ValueError("Unable to process this image")


def upload_image_message(room_id, recipient_id):
    file = request.files.get("image")

    if not file:
        return error("No image selected")

    caption = request.form.get("message", "").strip()
    reply_to_id = request.form.get("reply_to_id")

    try:
        reply_to_id = validate_reply_target(
            reply_to_id, room_id, recipient_id
        )
    except ValueError as exc:
        return error(str(exc))

    if len(caption) > 1000:
        return error("Caption must not exceed 1000 characters")

    try:
        image_data, thumbnail_data = process_image(file)

    except ValueError as exc:
        return error(str(exc))

    filename = uuid.uuid4().hex + ".webp.enc"
    thumbnail_filename = uuid.uuid4().hex + ".webp.enc"

    image_path = None
    thumbnail_path = None
    message_id = None

    try:
        image_path = save_encrypted_file(
            UPLOAD_DIR,
            filename,
            image_data
        )

        thumbnail_path = save_encrypted_file(
            THUMBNAIL_DIR,
            thumbnail_filename,
            thumbnail_data
        )


        reply_to_id = request.form.get("reply_to_id")

        if reply_to_id:
            reply_to_id = validate_reply_target(
                reply_to_id,
                room_id,
                recipient_id
            )


        # Create a normal message record.
        message_id = save_message(
            room_id,
            g.user["id"],
            recipient_id,
            caption
        )

        # Link to the original message if this is a reply.
        if reply_to_id:
            db = connect()
            db.execute("""
                UPDATE messages
                SET reply_to_id = ?
                WHERE id = ?
            """, (reply_to_id, message_id))
            db.commit()
            db.close()

        attachment_id = save_attachment(
            message_id=message_id,
            filename=filename,
            thumbnail_filename=thumbnail_filename,
            original_filename=os.path.basename(file.filename or "image"),
            mime_type="image/webp",
            file_size=len(image_data),
            encrypted=True
        )

        return result({
            "success": True,
            "message_id": message_id,
            "attachment_id": attachment_id
        }, 201)

    except Exception:
        # Clean up files if the database operation fails.
        if image_path and os.path.exists(image_path):
            os.remove(image_path)

        if thumbnail_path and os.path.exists(thumbnail_path):
            os.remove(thumbnail_path)

        if message_id:
            db = connect()
            db.execute(
                "DELETE FROM messages WHERE id = ?",
                (message_id,)
            )
            db.commit()
            db.close()

        app.logger.exception("Image upload failed")
        return error("Image upload failed", 500)


def can_access_attachment(attachment):
    user_id = g.user["id"]

    room_id = attachment["room_id"]

    # Global Chat.
    if room_id == 1:
        return True

    # Chatroom image.
    if room_id is not None:
        if is_room_banned(room_id, user_id):
            return False

        if g.user["role"] == "admin":
            return True

        return room_member(room_id, user_id)

    # Private message image.
    return (
        attachment["sender_id"] == user_id
        or attachment["recipient_id"] == user_id
    )



# INITIAL DATABASE AND ADMIN ACCOUNT

init_db()

def ensure_user_settings_columns():
    db = connect()

    columns = {
        row["name"]
        for row in db.execute(
            "PRAGMA table_info(users)"
        ).fetchall()
    }

    additions = {
        "notify_private_messages": "INTEGER NOT NULL DEFAULT 1",
        "notify_mentions": "INTEGER NOT NULL DEFAULT 1",
        "notify_replies": "INTEGER NOT NULL DEFAULT 1",
        "notification_sound": "INTEGER NOT NULL DEFAULT 1",
        "theme": "TEXT NOT NULL DEFAULT 'light'",
        "notification_enabled": "INTEGER NOT NULL DEFAULT 1",
}

    for column, definition in additions.items():
        if column not in columns:
            db.execute(
                f"ALTER TABLE users ADD COLUMN {column} {definition}"
            )

    db.commit()
    db.close()


ensure_user_settings_columns()

def ensure_message_reply_column():
    db = connect()

    columns = {
        row["name"]
        for row in db.execute(
            "PRAGMA table_info(messages)"
        ).fetchall()
    }

    if "reply_to_id" not in columns:
        db.execute("""
            ALTER TABLE messages
            ADD COLUMN reply_to_id INTEGER
        """)

    db.commit()
    db.close()


ensure_message_reply_column()


def ensure_conversation_reads_table():
    db = connect()

    db.execute("""
        CREATE TABLE IF NOT EXISTS conversation_reads (
            user_id INTEGER NOT NULL,
            other_user_id INTEGER NOT NULL,
            last_read_message_id INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (user_id, other_user_id)
        )
    """)

    db.commit()
    db.close()


ensure_conversation_reads_table()


def create_default_admin():
    db = connect()

    existing = db.execute(
        "SELECT id FROM users WHERE username = ?",
        (ADMIN_USERNAME,)
    ).fetchone()

    if not existing:
        db.execute("""
            INSERT INTO users
            (username, password_hash, display_name, role, created_at)
            VALUES (?, ?, ?, 'admin', ?)
        """, (
            ADMIN_USERNAME,
            generate_password_hash(ADMIN_PASSWORD),
            ADMIN_USERNAME,
            now()
        ))

    db.commit()
    db.close()


create_default_admin()
cleanup_global_messages()



# ACCOUNT AND AUTHENTICATION

@app.post("/api/register")
def register():
    data = request.get_json(silent=True) or {}

    username = data.get("username", "").strip()
    password = data.get("password", "")

    if len(username) < 3 or len(username) > 24:
        return error("Username must be 3-24 characters")

    if not username.replace("_", "").isalnum():
        return error("Username can only contain letters, numbers and underscores")

    if len(password) < 8:
        return error("Password must be at least 8 characters")

    db = connect()

    try:
        cursor = db.execute("""
            INSERT INTO users
            (username, password_hash, display_name, created_at)
            VALUES (?, ?, ?, ?)
        """, (
            username,
            generate_password_hash(password),
            username,
            now()
        ))

        user_id = cursor.lastrowid
        db.commit()

    except Exception:
        db.close()
        return error("Username is already taken")

    db.close()

    session["user_id"] = user_id
    session.permanent = True
    token = make_token(user_id)

    return result({
        "user": {
            "id": user_id,
            "username": username,
            "display_name": username,
            "role": "user"
        },
        "token": token
    }, 201)


@app.post("/api/login")
def login():
    data = request.get_json(silent=True) or {}

    username = data.get("username", "").strip()
    password = data.get("password", "")

    db = connect()
    user = db.execute(
        "SELECT * FROM users WHERE username = ?",
        (username,)
    ).fetchone()
    db.close()

    if not user or not check_password_hash(
        user["password_hash"], password
    ):
        return error("Incorrect username or password", 401)

    if user["banned_until"]:
        try:
            expiry = datetime.strptime(
                user["banned_until"], "%Y-%m-%d %H:%M:%S"
            )
            if expiry > datetime.now():
                return error("Your account is suspended", 403)
        except ValueError:
            return error("Account suspension record is invalid", 403)

    session["user_id"] = user["id"]
    session.permanent = True
    token = make_token(user["id"])

    return result({
        "user": {
            "id": user["id"],
            "username": user["username"],
            "display_name": user["display_name"],
            "role": user["role"]
        },
        "token": token
    })


@app.post("/api/logout")
@login_required
def logout():
    authorization = request.headers.get("Authorization", "")

    if authorization.startswith("Bearer "):
        db = connect()
        db.execute(
            "DELETE FROM api_tokens WHERE token_hash = ?",
            (token_hash(authorization[7:]),)
        )
        db.commit()
        db.close()

    session.clear()
    return result({"success": True})


@app.get("/api/me")
@login_required
def me():
    user = g.user

    return result({
        "id": user["id"],
        "username": user["username"],
        "display_name": user["display_name"],
        "about": user["about"],
        "avatar": user["avatar"],
        "role": user["role"],
        "created_at": user["created_at"],

        "settings": {
            "notify_private_messages": bool(user["notify_private_messages"]),
            "notify_mentions": bool(user["notify_mentions"]),
            "notify_replies": bool(user["notify_replies"]),
            "notification_sound": bool(user["notification_sound"]),
            "theme": user["theme"],
            "notification_enabled": bool(user["notification_enabled"]),
        }
    })



# USER PROFILES

@app.put("/api/profile")
@login_required
def update_profile():
    data = request.get_json(silent=True) or {}

    display_name = data.get(
        "display_name", g.user["display_name"]
    )

    about = data.get(
        "about", g.user["about"]
    )

    avatar = data.get(
        "avatar", g.user["avatar"]
    )

    if not all(isinstance(x, str) for x in (
        display_name, about, avatar
    )):
        return error("Invalid profile information")

    display_name = display_name.strip()
    about = about.strip()
    avatar = avatar.strip()

    if not display_name or len(display_name) > 32:
        return error("Display name must be 1-32 characters")

    if len(about) > 200:
        return error("Description must not exceed 200 characters")

    if len(avatar) > 500:
        return error("Avatar URL is too long")

    settings = data.get("settings", {})

    if not isinstance(settings, dict):
        return error("Invalid settings")

    notify_private = settings.get(
        "notify_private_messages",
        g.user["notify_private_messages"]
    )

    notify_mentions = settings.get(
        "notify_mentions",
        g.user["notify_mentions"]
    )

    notify_replies = settings.get(
        "notify_replies",
        g.user["notify_replies"]
    )

    notification_sound = settings.get(
        "notification_sound",
        g.user["notification_sound"]
    )

    theme = settings.get(
        "theme",
        g.user["theme"]
    )

    for value in (
        notify_private,
        notify_mentions,
        notify_replies,
        notification_sound
    ):
        if value not in (True, False, 0, 1):
            return error("Invalid notification setting")

    if theme not in ("light", "dark"):
        return error("Theme must be light or dark")

    db = connect()

    db.execute("""
        UPDATE users
        SET
            display_name = ?,
            about = ?,
            avatar = ?,
            notify_private_messages = ?,
            notify_mentions = ?,
            notify_replies = ?,
            notification_sound = ?,
            theme = ?
        WHERE id = ?
    """, (
        display_name,
        about,
        avatar,
        int(notify_private),
        int(notify_mentions),
        int(notify_replies),
        int(notification_sound),
        theme,
        g.user["id"]
    ))

    db.commit()
    db.close()

    return result({"success": True})



@app.post("/api/profile/avatar")
@login_required
def upload_profile_avatar():
    file = request.files.get("image")

    if not file:
        return error("No image selected")

    try:
        image_data, _ = process_image(file)
    except ValueError as exc:
        return error(str(exc))

    filename = uuid.uuid4().hex + ".webp.enc"

    try:
        save_encrypted_file(
            UPLOAD_DIR,
            filename,
            image_data
        )

        avatar_url = f"/api/avatars/{filename}"

        db = connect()
        db.execute("""
            UPDATE users
            SET avatar = ?
            WHERE id = ?
        """, (avatar_url, g.user["id"]))
        db.commit()
        db.close()

        return result({
            "success": True,
            "avatar": avatar_url
        })

    except Exception:
        path = os.path.join(UPLOAD_DIR, filename)

        if os.path.exists(path):
            os.remove(path)

        app.logger.exception("Avatar upload failed")
        return error("Avatar upload failed", 500)


@app.get("/api/avatars/<filename>")
@login_required
def get_profile_avatar(filename):
    filename = os.path.basename(filename)
    avatar_url = f"/api/avatars/{filename}"

    db = connect()
    user = db.execute("""
        SELECT id FROM users
        WHERE avatar = ?
    """, (avatar_url,)).fetchone()
    db.close()

    if not user:
        return error("Avatar not found", 404)

    path = os.path.join(UPLOAD_DIR, filename)

    if not os.path.isfile(path):
        return error("Avatar file not found", 404)

    try:
        with open(path, "rb") as file:
            encrypted = file.read()

        image_data = decrypt_image_file(encrypted)

        response = send_file(
            BytesIO(image_data),
            mimetype="image/webp",
            max_age=0
        )

        response.headers["Cache-Control"] = "private, no-store"
        return response

    except Exception:
        app.logger.exception("Unable to load avatar")
        return error("Unable to load avatar", 500)


@app.get("/api/users")
@login_required
def users():
    db = connect()

    rows = db.execute("""
        SELECT id, username, display_name, avatar
        FROM users
        WHERE id != ?
        ORDER BY username
    """, (g.user["id"],)).fetchall()

    db.close()

    return result({
        "users": [dict(row) for row in rows]
    })



@app.get("/api/conversations")
@login_required
def conversations():
    user_id = g.user["id"]

    db = connect()

    rows = db.execute("""
        SELECT
            users.id,
            users.username,
            users.display_name,
            users.avatar,

            MAX(messages.id) AS last_message_id,
            MAX(messages.created_at) AS last_message_at,

            SUM(
                CASE
                    WHEN messages.recipient_id = ?
                     AND messages.sender_id = users.id
                     AND messages.id > COALESCE(
                         conversation_reads.last_read_message_id, 0
                     )
                    THEN 1
                    ELSE 0
                END
            ) AS unread_count

        FROM messages

        JOIN users ON users.id = CASE
            WHEN messages.sender_id = ?
            THEN messages.recipient_id
            ELSE messages.sender_id
        END

        LEFT JOIN conversation_reads
            ON conversation_reads.user_id = ?
            AND conversation_reads.other_user_id = users.id

        WHERE messages.room_id IS NULL
          AND (
              messages.sender_id = ?
              OR messages.recipient_id = ?
          )

        GROUP BY users.id
        ORDER BY MAX(messages.id) DESC

    """, (
        user_id,
        user_id,
        user_id,
        user_id,
        user_id
    )).fetchall()

    db.close()

    return result({
        "conversations": [
            dict(row) for row in rows
        ]
    })


@app.post("/api/conversations/<int:user_id>/read")
@login_required
def mark_conversation_read(user_id):
    if user_id == g.user["id"]:
        return error("Invalid conversation")

    db = connect()

    target = db.execute("""
        SELECT id FROM users WHERE id = ?
    """, (user_id,)).fetchone()

    if not target:
        db.close()
        return error("User not found", 404)

    latest = db.execute("""
        SELECT COALESCE(MAX(id), 0) AS last_id
        FROM messages
        WHERE room_id IS NULL
          AND (
              (sender_id = ? AND recipient_id = ?)
              OR
              (sender_id = ? AND recipient_id = ?)
          )
    """, (
        g.user["id"],
        user_id,
        user_id,
        g.user["id"]
    )).fetchone()["last_id"]

    db.execute("""
        INSERT INTO conversation_reads
        (user_id, other_user_id, last_read_message_id)
        VALUES (?, ?, ?)

        ON CONFLICT(user_id, other_user_id)
        DO UPDATE SET
            last_read_message_id = excluded.last_read_message_id
    """, (
        g.user["id"],
        user_id,
        latest
    ))

    db.commit()
    db.close()

    return result({"success": True})



@app.get("/api/users/<int:user_id>")
@login_required
def user_profile(user_id):
    db = connect()

    user = db.execute("""
        SELECT id, username, display_name, about, avatar, created_at
        FROM users WHERE id = ?
    """, (user_id,)).fetchone()

    db.close()

    if not user:
        return error("User not found", 404)

    return result(dict(user))



# ONLINE STATUS

@app.post("/api/heartbeat")
@login_required
def heartbeat():
    db = connect()

    db.execute("""
        INSERT INTO presence (user_id, last_seen)
        VALUES (?, ?)
        ON CONFLICT(user_id)
        DO UPDATE SET last_seen = excluded.last_seen
    """, (g.user["id"], now()))

    db.commit()
    db.close()

    return result({"success": True})


@app.get("/api/status")
@login_required
def status():
    cutoff = (
        datetime.now() - timedelta(seconds=90)
    ).strftime("%Y-%m-%d %H:%M:%S")

    db = connect()

    count = db.execute("""
        SELECT COUNT(*) AS total
        FROM presence
        WHERE last_seen >= ?
    """, (cutoff,)).fetchone()["total"]

    db.close()

    return result({"online": count})



# CHATROOM DIRECTORY AND CREATION

@app.get("/api/rooms")
@login_required
def my_rooms():
    db = connect()

    rows = db.execute("""
        SELECT rooms.*, room_members.role AS my_role
        FROM rooms
        JOIN room_members ON room_members.room_id = rooms.id
        WHERE room_members.user_id = ?
        ORDER BY rooms.name
    """, (g.user["id"],)).fetchall()

    db.close()

    return result({"rooms": [dict(row) for row in rows]})


@app.get("/api/rooms/public")
@login_required
def public_rooms():
    db = connect()

    rows = db.execute("""
        SELECT rooms.id, rooms.room_code, rooms.name,
               rooms.description, rooms.avatar, rooms.created_at,
               COUNT(room_members.user_id) AS member_count
        FROM rooms
        LEFT JOIN room_members ON room_members.room_id = rooms.id
        WHERE rooms.visibility = 'public' AND rooms.id != 1
        GROUP BY rooms.id
        ORDER BY rooms.name
    """).fetchall()

    db.close()

    return result({"rooms": [dict(row) for row in rows]})


@app.post("/api/rooms")
@login_required
def create_room():
    data = request.get_json(silent=True) or {}

    name = data.get("name", "").strip()
    description = data.get("description", "").strip()
    visibility = data.get("visibility", "public")

    if not name or len(name) > 40:
        return error("Room name must be 1-40 characters")

    if len(description) > 200:
        return error("Description is too long")

    if visibility not in ("public", "private"):
        return error("Invalid room visibility")

    access_key = None
    key_hash = None

    if visibility == "private":
        access_key = create_access_key()
        key_hash = generate_password_hash(access_key)

    db = connect()
    room_code = create_room_code(db)

    cursor = db.execute("""
        INSERT INTO rooms
        (room_code, name, description, owner_id,
         visibility, access_key_hash, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (
        room_code, name, description, g.user["id"],
        visibility, key_hash, now()
    ))

    room_id = cursor.lastrowid

    db.execute("""
        INSERT INTO room_members
        (room_id, user_id, role, joined_at)
        VALUES (?, ?, 'owner', ?)
    """, (room_id, g.user["id"], now()))

    db.commit()
    db.close()

    response = {
        "success": True,
        "room_id": room_id,
        "room_code": room_code
    }

    if access_key:
        response["access_key"] = access_key

    return result(response, 201)



# JOIN AND LEAVE ROOMS

@app.post("/api/rooms/<int:room_id>/join")
@login_required
def join_public_room(room_id):
    room = get_room(room_id)

    if not room or room_id == 1:
        return error("Room not found", 404)

    if room["visibility"] != "public":
        return error("This room is private", 403)

    if is_room_banned(room_id, g.user["id"]):
        return error("You are banned from this room", 403)

    db = connect()

    db.execute("""
        INSERT OR IGNORE INTO room_members
        (room_id, user_id, role, joined_at)
        VALUES (?, ?, 'member', ?)
    """, (room_id, g.user["id"], now()))

    db.commit()
    db.close()

    return result({"success": True})


@app.post("/api/rooms/join-private")
@login_required
def join_private_room():
    data = request.get_json(silent=True) or {}

    room_code = data.get("room_code", "").strip().upper()
    access_key = data.get("access_key", "").strip()

    db = connect()
    room = db.execute("""
        SELECT * FROM rooms
        WHERE room_code = ? AND visibility = 'private'
    """, (room_code,)).fetchone()
    db.close()

    if not room:
        return error("Private room not found", 404)

    if is_room_banned(room["id"], g.user["id"]):
        return error("You are banned from this room", 403)

    if not check_password_hash(room["access_key_hash"], access_key):
        return error("Incorrect access key", 403)

    db = connect()

    db.execute("""
        INSERT OR IGNORE INTO room_members
        (room_id, user_id, role, joined_at)
        VALUES (?, ?, 'member', ?)
    """, (room["id"], g.user["id"], now()))

    db.commit()
    db.close()

    return result({
        "success": True,
        "room_id": room["id"],
        "room_name": room["name"]
    })


@app.post("/api/rooms/<int:room_id>/leave")
@login_required
def leave_room(room_id):
    room = get_room(room_id)

    if not room or room_id == 1:
        return error("Room cannot be left", 400)

    if room["owner_id"] == g.user["id"]:
        return error("Transfer ownership before leaving", 403)

    db = connect()
    db.execute("""
        DELETE FROM room_members
        WHERE room_id = ? AND user_id = ?
    """, (room_id, g.user["id"]))
    db.commit()
    db.close()

    return result({"success": True})



# ROOM INFORMATION AND SETTINGS

@app.get("/api/rooms/<int:room_id>")
@login_required
def room_information(room_id):
    room = get_room(room_id)

    if not room:
        return error("Room not found", 404)

    if room["visibility"] == "private":
        if not room_member(room_id, g.user["id"]) and g.user["role"] != "admin":
            return error("Private room", 403)

    db = connect()

    count = db.execute("""
        SELECT COUNT(*) AS total FROM room_members
        WHERE room_id = ?
    """, (room_id,)).fetchone()["total"]

    owner = db.execute("""
        SELECT username, display_name
        FROM users WHERE id = ?
    """, (room["owner_id"],)).fetchone() if room["owner_id"] else None

    db.close()

    return result({
        "id": room["id"],
        "room_code": room["room_code"],
        "name": room["name"],
        "description": room["description"],
        "visibility": room["visibility"],
        "avatar": room["avatar"],
        "owner": dict(owner) if owner else None,
        "member_count": count,
        "created_at": room["created_at"],
        "my_role": room_role(room_id, g.user["id"])
    })


@app.put("/api/rooms/<int:room_id>")
@login_required
def edit_room(room_id):
    room = get_room(room_id)

    if not room or room_id == 1:
        return error("Room not found", 404)

    if not is_room_owner(room, g.user):
        return error("Only the room owner or website admin can change settings", 403)

    data = request.get_json(silent=True) or {}

    name = data.get("name", room["name"]).strip()
    description = data.get("description", room["description"]).strip()
    avatar = data.get("avatar", room["avatar"]).strip()
    visibility = data.get("visibility", room["visibility"])

    if not name or len(name) > 40:
        return error("Invalid room name")

    if len(description) > 200 or len(avatar) > 500:
        return error("Room profile field is too long")

    if visibility not in ("public", "private"):
        return error("Invalid visibility")

    db = connect()

    db.execute("""
        UPDATE rooms
        SET name = ?, description = ?, avatar = ?, visibility = ?
        WHERE id = ?
    """, (name, description, avatar, visibility, room_id))

    db.commit()
    db.close()

    return result({"success": True})


@app.post("/api/rooms/<int:room_id>/regenerate-key")
@login_required
def regenerate_room_key(room_id):
    room = get_room(room_id)

    if not room or room["visibility"] != "private":
        return error("Private room not found", 404)

    if not is_room_owner(room, g.user):
        return error("Room owner permission required", 403)

    new_key = create_access_key()

    db = connect()
    db.execute("""
        UPDATE rooms SET access_key_hash = ? WHERE id = ?
    """, (generate_password_hash(new_key), room_id))
    db.commit()
    db.close()

    return result({
        "success": True,
        "access_key": new_key
    })


@app.delete("/api/rooms/<int:room_id>")
@login_required
def delete_room(room_id):
    room = get_room(room_id)

    if not room or room_id == 1:
        return error("This room cannot be deleted", 403)

    if not is_room_owner(room, g.user):
        return error("Room owner permission required", 403)

    db = connect()
    db.execute("DELETE FROM rooms WHERE id = ?", (room_id,))
    db.commit()
    db.close()

    return result({"success": True})



# ROOM MEMBERS AND MODERATION

@app.get("/api/rooms/<int:room_id>/members")
@login_required
def room_members(room_id):
    room = get_room(room_id)

    if not room:
        return error("Room not found", 404)

    if not room_member(room_id, g.user["id"]) and g.user["role"] != "admin":
        return error("You are not a room member", 403)

    db = connect()

    rows = db.execute("""
        SELECT users.id, users.username, users.display_name,
               users.avatar, room_members.role, room_members.joined_at
        FROM room_members
        JOIN users ON users.id = room_members.user_id
        WHERE room_members.room_id = ?
        ORDER BY room_members.role, users.username
    """, (room_id,)).fetchall()

    db.close()

    return result({"members": [dict(row) for row in rows]})


@app.put("/api/rooms/<int:room_id>/members/<int:user_id>")
@login_required
def change_room_role(room_id, user_id):
    room = get_room(room_id)

    if not room or not is_room_owner(room, g.user):
        return error("Room owner permission required", 403)

    data = request.get_json(silent=True) or {}
    role = data.get("role")

    if role not in ("member", "moderator"):
        return error("Invalid room role")

    if user_id == room["owner_id"]:
        return error("Cannot change the owner's role")

    db = connect()

    member = db.execute("""
        SELECT role FROM room_members
        WHERE room_id = ? AND user_id = ?
    """, (room_id, user_id)).fetchone()

    if not member:
        db.close()
        return error("User is not a room member", 404)

    db.execute("""
        UPDATE room_members SET role = ?
        WHERE room_id = ? AND user_id = ?
    """, (role, room_id, user_id))

    db.commit()
    db.close()

    return result({"success": True})


@app.delete("/api/rooms/<int:room_id>/members/<int:user_id>")
@login_required
def remove_room_member(room_id, user_id):
    room = get_room(room_id)

    if not room or not can_manage_room(room, g.user):
        return error("Room moderation permission required", 403)

    if user_id == room["owner_id"]:
        return error("Cannot remove the room owner")

    db = connect()
    db.execute("""
        DELETE FROM room_members
        WHERE room_id = ? AND user_id = ?
    """, (room_id, user_id))
    db.commit()
    db.close()

    return result({"success": True})


@app.post("/api/rooms/<int:room_id>/ban/<int:user_id>")
@login_required
def ban_room_member(room_id, user_id):
    room = get_room(room_id)

    if not room or not can_manage_room(room, g.user):
        return error("Room moderation permission required", 403)

    if user_id == room["owner_id"] or user_id == g.user["id"]:
        return error("Cannot ban the owner or yourself")

    data = request.get_json(silent=True) or {}
    reason = data.get("reason", "").strip()[:200]

    db = connect()

    db.execute("""
        INSERT OR REPLACE INTO room_bans
        (room_id, user_id, reason, created_at)
        VALUES (?, ?, ?, ?)
    """, (room_id, user_id, reason, now()))

    db.execute("""
        DELETE FROM room_members
        WHERE room_id = ? AND user_id = ?
    """, (room_id, user_id))

    db.commit()
    db.close()

    return result({"success": True})


@app.delete("/api/rooms/<int:room_id>/ban/<int:user_id>")
@login_required
def unban_room_member(room_id, user_id):
    room = get_room(room_id)

    if not room or not can_manage_room(room, g.user):
        return error("Room moderation permission required", 403)

    db = connect()
    db.execute("""
        DELETE FROM room_bans
        WHERE room_id = ? AND user_id = ?
    """, (room_id, user_id))
    db.commit()
    db.close()

    return result({"success": True})



# ROOM MESSAGES

@app.get("/api/messages/global")
@login_required
def get_global_messages():
    room_id = request.args.get("room_id", 1, type=int)
    after = request.args.get("after", 0, type=int)
    before = request.args.get("before", type=int)
    limit = min(request.args.get("limit", MESSAGE_PAGE_SIZE, type=int), 100)

    room = get_room(room_id)

    if not room:
        return error("Room not found", 404)

    if room_id != 1:
        if is_room_banned(room_id, g.user["id"]):
            return error("You are banned from this room", 403)

        if not room_member(room_id, g.user["id"]):
            return error("Join this room first", 403)

    if room_id == 1:
        cleanup_global_messages()

    if before:
        rows = message_rows("""
            SELECT
                messages.*,
                users.username AS sender_name,
                users.username AS sender_username,
                users.display_name AS sender_display_name,
                users.avatar AS sender_avatar
            FROM messages
            JOIN users ON users.id = messages.sender_id
            WHERE messages.room_id = ? AND messages.id < ?
            ORDER BY messages.id DESC LIMIT ?
        """, (room_id, before, limit))
        rows = list(reversed(rows))

    elif after:
        rows = message_rows("""
            SELECT
                messages.*,
                users.username AS sender_name,
                users.username AS sender_username,
                users.display_name AS sender_display_name,
                users.avatar AS sender_avatar
            FROM messages
            JOIN users ON users.id = messages.sender_id
            WHERE messages.room_id = ? AND messages.id > ?
            ORDER BY messages.id ASC LIMIT ?
        """, (room_id, after, limit))
    else:
        rows = message_rows("""
            SELECT
                messages.*,
                users.username AS sender_name,
                users.username AS sender_username,
                users.display_name AS sender_display_name,
                users.avatar AS sender_avatar
            FROM messages
            JOIN users ON users.id = messages.sender_id
            WHERE messages.room_id = ?
            ORDER BY messages.id DESC LIMIT ?
        """, (room_id, limit))
        rows = list(reversed(rows))


    return result({"messages": format_messages(rows)})


@app.post("/api/messages/global")
@login_required
def send_global_message():
    data = request.get_json(silent=True) or {}

    room_id = data.get("room_id", 1)
    message = data.get("message", "").strip()
    reply_to_id = data.get("reply_to_id")

    if not isinstance(room_id, int):
        return error("Invalid room ID")

    if not message or len(message) > 1000:
        return error("Message must be 1-1000 characters")

    room = get_room(room_id)

    if not room:
        return error("Room not found", 404)

    if room_id != 1:
        if is_room_banned(room_id, g.user["id"]):
            return error("You are banned from this room", 403)

        if not room_member(room_id, g.user["id"]):
            return error("Join this room first", 403)

    try:
        reply_to_id = validate_reply_target(
            reply_to_id, room_id, None
        )
    except ValueError as exc:
        return error(str(exc))

    message_id = save_message(
        room_id, g.user["id"], None, message
    )

    if reply_to_id:
        db = connect()
        db.execute("""
            UPDATE messages
            SET reply_to_id = ?
            WHERE id = ?
        """, (reply_to_id, message_id))
        db.commit()
        db.close()

    return result({
        "success": True,
        "message_id": message_id
    }, 201)



# PRIVATE MESSAGES

@app.get("/api/messages/private/<int:user_id>")
@login_required
def get_private_messages(user_id):
    after = request.args.get("after", 0, type=int)
    before = request.args.get("before", type=int)
    limit = min(request.args.get("limit", MESSAGE_PAGE_SIZE, type=int), 100)

    db = connect()
    other = db.execute(
        "SELECT id FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    db.close()

    if not other:
        return error("User not found", 404)

    if before:
        rows = message_rows("""
            SELECT
                messages.*,
                users.username AS sender_name,
                users.username AS sender_username,
                users.display_name AS sender_display_name,
                users.avatar AS sender_avatar
            FROM messages
            JOIN users ON users.id = messages.sender_id
            WHERE messages.room_id IS NULL
              AND messages.id < ?
              AND (
                (messages.sender_id = ? AND messages.recipient_id = ?)
                OR
                (messages.sender_id = ? AND messages.recipient_id = ?)
              )
            ORDER BY messages.id DESC LIMIT ?
        """, (
            before,
            g.user["id"], user_id,
            user_id, g.user["id"],
            limit
        ))
        rows = list(reversed(rows))

    elif after:
        rows = message_rows("""
            SELECT
                messages.*,
                users.username AS sender_name,
                users.username AS sender_username,
                users.display_name AS sender_display_name,
                users.avatar AS sender_avatar
            FROM messages
            JOIN users ON users.id = messages.sender_id
            WHERE messages.room_id IS NULL
              AND messages.id > ?
              AND (
                (messages.sender_id = ? AND messages.recipient_id = ?)
                OR
                (messages.sender_id = ? AND messages.recipient_id = ?)
              )
            ORDER BY messages.id ASC LIMIT ?
        """, (
            after,
            g.user["id"], user_id,
            user_id, g.user["id"],
            limit
        ))
    else:
        rows = message_rows("""
            SELECT
                messages.*,
                users.username AS sender_name,
                users.username AS sender_username,
                users.display_name AS sender_display_name,
                users.avatar AS sender_avatar
            FROM messages
            JOIN users ON users.id = messages.sender_id
            WHERE messages.room_id IS NULL
              AND (
                (messages.sender_id = ? AND messages.recipient_id = ?)
                OR
                (messages.sender_id = ? AND messages.recipient_id = ?)
              )
            ORDER BY messages.id DESC LIMIT ?
        """, (
            g.user["id"], user_id,
            user_id, g.user["id"],
            limit
        ))
        rows = list(reversed(rows))


    return result({"messages": format_messages(rows)})


@app.post("/api/messages/private/<int:user_id>")
@login_required
def send_private_message(user_id):
    data = request.get_json(silent=True) or {}

    message = data.get("message", "").strip()
    reply_to_id = data.get("reply_to_id")

    if user_id == g.user["id"]:
        return error("Cannot message yourself")

    if not message or len(message) > 1000:
        return error("Message must be 1-1000 characters")

    db = connect()
    recipient = db.execute(
        "SELECT id FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    db.close()

    if not recipient:
        return error("User not found", 404)

    try:
        reply_to_id = validate_reply_target(
            reply_to_id, None, user_id
        )
    except ValueError as exc:
        return error(str(exc))

    message_id = save_message(
        None, g.user["id"], user_id, message
    )

    if reply_to_id:
        db = connect()
        db.execute("""
            UPDATE messages
            SET reply_to_id = ?
            WHERE id = ?
        """, (reply_to_id, message_id))
        db.commit()
        db.close()

    return result({
        "success": True,
        "message_id": message_id
    }, 201)



# IMAGE MESSAGES

@app.post("/api/messages/global/image")
@login_required
def send_global_image():
    room_id = request.form.get("room_id", "1", type=int)

    if room_id is None:
        return error("Invalid room ID")

    room = get_room(room_id)

    if not room:
        return error("Room not found", 404)

    if room_id != 1:
        if is_room_banned(room_id, g.user["id"]):
            return error("You are banned from this room", 403)

        if not room_member(room_id, g.user["id"]):
            return error("Join this room first", 403)

    return upload_image_message(room_id, None)


@app.post("/api/messages/private/<int:user_id>/image")
@login_required
def send_private_image(user_id):
    if user_id == g.user["id"]:
        return error("Cannot message yourself")

    db = connect()

    recipient = db.execute(
        "SELECT id FROM users WHERE id = ?",
        (user_id,)
    ).fetchone()

    db.close()

    if not recipient:
        return error("User not found", 404)

    return upload_image_message(None, user_id)


@app.get("/api/attachments/<int:attachment_id>")
@login_required
def view_attachment(attachment_id):
    attachment = get_attachment(attachment_id)

    if not attachment:
        return error("Image not found", 404)

    if not can_access_attachment(attachment):
        return error("You cannot access this image", 403)

    thumbnail = request.args.get("thumbnail") == "1"
    download = request.args.get("download") == "1"

    if thumbnail:
        filename = attachment["thumbnail_filename"]
        directory = THUMBNAIL_DIR
    else:
        filename = attachment["filename"]
        directory = UPLOAD_DIR

    if not filename:
        return error("Image file not found", 404)

    filename = os.path.basename(filename)
    path = os.path.join(directory, filename)

    if not os.path.isfile(path):
        return error("Image file is missing", 404)

    try:
        with open(path, "rb") as file:
            encrypted = file.read()

        image_data = decrypt_image_file(encrypted)

    except Exception:
        app.logger.exception("Unable to decrypt image")
        return error("Unable to load image", 500)

    response = send_file(
        BytesIO(image_data),
        mimetype="image/webp",
        as_attachment=download,
        download_name=(
            attachment["original_filename"] or "image.webp"
            if download else "image.webp"
        ),
        max_age=0
    )

    response.headers["Cache-Control"] = "private, no-store"

    return response



# MESSAGE MODERATION

@app.delete("/api/messages/<int:message_id>")
@login_required
def delete_message(message_id):
    db = connect()

    message = db.execute("""
        SELECT * FROM messages WHERE id = ?
    """, (message_id,)).fetchone()

    if not message:
        db.close()
        return error("Message not found", 404)

    allowed = message["sender_id"] == g.user["id"]

    if message["room_id"]:
        room = db.execute("""
            SELECT * FROM rooms WHERE id = ?
        """, (message["room_id"],)).fetchone()

        if room and can_manage_room(room, g.user):
            allowed = True

    if g.user["role"] == "admin":
        allowed = True

    if not allowed:
        db.close()
        return error("Permission denied", 403)

    attachments = db.execute("""
        SELECT filename, thumbnail_filename
        FROM attachments
        WHERE message_id = ?
    """, (message_id,)).fetchall()

    db.execute("""
        DELETE FROM attachments WHERE message_id = ?
    """, (message_id,))

    db.execute("""
        UPDATE messages
        SET reply_to_id = NULL
        WHERE reply_to_id = ?
    """, (message_id,))

    db.execute("""
        DELETE FROM messages WHERE id = ?
    """, (message_id,))

    db.commit()
    db.close()

    for attachment in attachments:
        delete_image_files(
            attachment["filename"],
            attachment["thumbnail_filename"]
        )

    return result({"success": True})



# WEBSITE ADMINISTRATION

@app.get("/api/admin/users")
@login_required
@admin_required
def admin_users():
    db = connect()

    rows = db.execute("""
        SELECT id, username, display_name, role,
               banned_until, ban_reason, created_at
        FROM users
        ORDER BY id DESC
    """).fetchall()

    db.close()

    return result({"users": [dict(row) for row in rows]})


@app.post("/api/admin/users/<int:user_id>/ban")
@login_required
@admin_required
def admin_ban_user(user_id):
    if user_id == g.user["id"]:
        return error("Cannot ban yourself")

    data = request.get_json(silent=True) or {}

    days = data.get("days", 0)
    reason = data.get("reason", "").strip()[:200]

    if not isinstance(days, int) or days < 0 or days > 3650:
        return error("Days must be between 0 and 3650")

    expiry = None

    if days > 0:
        expiry = (
            datetime.now() + timedelta(days=days)
        ).strftime("%Y-%m-%d %H:%M:%S")

    db = connect()

    target = db.execute(
        "SELECT id FROM users WHERE id = ?", (user_id,)
    ).fetchone()

    if not target:
        db.close()
        return error("User not found", 404)

    db.execute("""
        UPDATE users
        SET banned_until = ?, ban_reason = ?
        WHERE id = ?
    """, (expiry, reason, user_id))

    db.commit()
    db.close()

    log_admin(
        g.user["id"],
        "ban_user",
        f"User {user_id}; days={days}; reason={reason}"
    )

    return result({"success": True})


@app.delete("/api/admin/users/<int:user_id>/ban")
@login_required
@admin_required
def admin_unban_user(user_id):
    db = connect()

    db.execute("""
        UPDATE users
        SET banned_until = NULL, ban_reason = ''
        WHERE id = ?
    """, (user_id,))

    db.commit()
    db.close()

    log_admin(g.user["id"], "unban_user", str(user_id))

    return result({"success": True})


@app.put("/api/admin/users/<int:user_id>/role")
@login_required
@admin_required
def admin_change_role(user_id):
    data = request.get_json(silent=True) or {}
    role = data.get("role")

    if role not in ("user", "admin"):
        return error("Invalid account role")

    if user_id == g.user["id"]:
        return error("Cannot change your own administrator role")

    db = connect()

    target = db.execute(
        "SELECT id FROM users WHERE id = ?", (user_id,)
    ).fetchone()

    if not target:
        db.close()
        return error("User not found", 404)

    db.execute(
        "UPDATE users SET role = ? WHERE id = ?",
        (role, user_id)
    )

    db.commit()
    db.close()

    log_admin(g.user["id"], "change_role", f"{user_id} -> {role}")

    return result({"success": True})


@app.delete("/api/admin/users/<int:user_id>")
@login_required
@admin_required
def admin_delete_user(user_id):
    if user_id == g.user["id"]:
        return error("Cannot delete your own account")

    db = connect()

    target = db.execute(
        "SELECT id FROM users WHERE id = ?", (user_id,)
    ).fetchone()

    if not target:
        db.close()
        return error("User not found", 404)

    # Do not allow deleting an account that owns rooms.
    owned = db.execute("""
        SELECT COUNT(*) AS total FROM rooms WHERE owner_id = ?
    """, (user_id,)).fetchone()["total"]

    if owned:
        db.close()
        return error("Transfer or delete this user's rooms first")


    db.execute("""
    DELETE FROM messages
    WHERE sender_id = ? OR recipient_id = ?
""", (user_id, user_id))
    db.execute("DELETE FROM users WHERE id = ?", (user_id,))
    db.commit()
    db.close()

    log_admin(g.user["id"], "delete_user", str(user_id))

    return result({"success": True})


@app.get("/api/admin/rooms")
@login_required
@admin_required
def admin_rooms():
    db = connect()

    rows = db.execute("""
        SELECT rooms.*, users.username AS owner_name,
               COUNT(room_members.user_id) AS member_count
        FROM rooms
        LEFT JOIN users ON users.id = rooms.owner_id
        LEFT JOIN room_members ON room_members.room_id = rooms.id
        GROUP BY rooms.id
        ORDER BY rooms.id DESC
    """).fetchall()

    db.close()

    return result({"rooms": [dict(row) for row in rows]})


@app.post("/api/admin/rooms/<int:room_id>/join")
@login_required
@admin_required
def admin_join_room(room_id):
    room = get_room(room_id)

    if not room or room_id == 1:
        return error("Chatroom not found", 404)

    db = connect()

    db.execute("""
        INSERT OR IGNORE INTO room_members
        (room_id, user_id, role, joined_at)
        VALUES (?, ?, 'member', ?)
    """, (
        room_id,
        g.user["id"],
        now()
    ))

    db.commit()
    db.close()

    log_admin(
        g.user["id"],
        "admin_join_room",
        f"Joined room {room_id} ({room['name']})"
    )

    return result({
        "success": True,
        "room_id": room_id,
        "room_name": room["name"]
    })



@app.delete("/api/admin/rooms/<int:room_id>")
@login_required
@admin_required
def admin_delete_room(room_id):
    if room_id == 1:
        return error("Cannot delete Global Chat")

    db = connect()
    db.execute("DELETE FROM rooms WHERE id = ?", (room_id,))
    db.commit()
    db.close()

    log_admin(g.user["id"], "delete_room", str(room_id))

    return result({"success": True})


@app.get("/api/admin/logs")
@login_required
@admin_required
def admin_logs():
    db = connect()

    rows = db.execute("""
        SELECT admin_logs.*, users.username AS admin_name
        FROM admin_logs
        LEFT JOIN users ON users.id = admin_logs.admin_id
        ORDER BY admin_logs.id DESC
        LIMIT 100
    """).fetchall()

    db.close()

    return result({"logs": [dict(row) for row in rows]})





WEB_DIR = os.path.join(os.path.dirname(__file__), "web")


@app.get("/")
def homepage():
    return send_from_directory(WEB_DIR, "index.html")


@app.get("/style/style.css")
def website_css():
    return send_from_directory(WEB_DIR, "style.css")


@app.get("/server/app.js")
def website_javascript():
    return send_from_directory(WEB_DIR, "app.js")

@app.errorhandler(413)
def file_too_large(error):
    return jsonify({
        "error": "Image exceeds the 10 MB upload limit"
    }), 413


# SERVER

if __name__ == "__main__":
    app.run(
        host=HOST,
        port=PORT,
        debug=False
    )

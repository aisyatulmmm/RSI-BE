import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import uuid
import webbrowser
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from dotenv import load_dotenv
from http.cookies import CookieError, SimpleCookie
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pymysql
from pymysql.err import IntegrityError, MySQLError


ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
SCHEMA_PATH = ROOT / "db_backendRSIWeb.sql"
DB_HOST = os.environ.get("RSI_DB_HOST", "127.0.0.1")
DB_PORT = int(os.environ.get("RSI_DB_PORT", "3306"))
DB_USER = os.environ.get("RSI_DB_USER", "root")
DB_PASSWORD = os.environ.get("RSI_DB_PASSWORD", "")
DB_NAME = os.environ.get("RSI_DB_NAME", "db_backendRSIWeb")
PORT = int(os.environ.get("RSI_PORT", "8000"))
MAX_REQUEST_BYTES = 24 * 1024 * 1024
MAX_VIDEO_BYTES = 16 * 1024 * 1024
MAX_PROMO_IMAGE_BYTES = 8 * 1024 * 1024
PASSWORD_HASH_ITERATIONS = 600_000
SESSION_COOKIE_NAME = "rsi-admin-session"
SESSION_TTL_HOURS = 12
USERNAME_PATTERN = re.compile(r"[A-Za-z0-9._-]{3,64}\Z")
DAY_NAMES = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
TIME_PATTERN = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d\Z")
IMAGE_PATTERN = re.compile(r"data:image/(?:jpeg|png|webp);base64,([A-Za-z0-9+/]*={0,2})\Z")
VIDEO_PATTERN = re.compile(r"data:video/(mp4|webm);base64,([A-Za-z0-9+/]*={0,2})\Z")
STATIC_FILES = {
    "artikel.html",
    "dashboard.html",
    "dokter.html",
    "index.css",
    "jadwalDokter.html",
    "login.html",
    "logo-rsi.jpeg",
    "logoRSI.png",
    "api.js",
    "reels.html",
    "promo.html",
}
ALLOWED_ORIGINS = {"null", f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"}
DEFAULT_DOCTORS = [
   
]


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def hash_password(password):
    if not isinstance(password, str) or not password:
        raise ValueError("Password wajib diisi.")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PASSWORD_HASH_ITERATIONS
    )
    return f"pbkdf2_sha256${PASSWORD_HASH_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password, encoded_hash):
    if not isinstance(password, str):
        return False
    try:
        algorithm, iteration_text, salt_hex, digest_hex = encoded_hash.split("$")
        iterations = int(iteration_text)
        salt = bytes.fromhex(salt_hex)
        expected_digest = bytes.fromhex(digest_hex)
    except (AttributeError, TypeError, ValueError):
        return False

    if algorithm != "pbkdf2_sha256" or not 100_000 <= iterations <= 1_000_000:
        return False
    if len(salt) != 16 or len(expected_digest) != 32:
        return False

    actual_digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, iterations
    )
    return hmac.compare_digest(actual_digest, expected_digest)


def empty_schedule():
    return [{"day": day, "sessions": []} for day in DAY_NAMES]


def default_schedule():
    return [
        {
            "day": day,
            "sessions": [{"start": "08:00", "end": "14:00"}] if index in (0, 2, 4) else [],
        }
        for index, day in enumerate(DAY_NAMES)
    ]


@contextmanager
def database():
    raw_connection = pymysql.connect(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        connect_timeout=5,
        autocommit=False,
    )
    try:
        yield DatabaseConnection(raw_connection)
    except Exception:
        raw_connection.rollback()
        raise
    else:
        raw_connection.commit()
    finally:
        raw_connection.close()


class DatabaseResult:
    def __init__(self, rows, rowcount):
        self.rows = rows
        self.rowcount = rowcount

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None

    def fetchall(self):
        rows = self.rows
        self.rows = []
        return rows


class DatabaseConnection:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, query, parameters=()):
        cursor = self.connection.cursor()
        try:
            cursor.execute(query.replace("?", "%s"), parameters)
            rows = cursor.fetchall() if cursor.description else []
            return DatabaseResult(rows, cursor.rowcount)
        finally:
            cursor.close()


def initialize_database():
    with database() as connection:
        schema = SCHEMA_PATH.read_text(encoding="utf-8")
        for statement in schema.split(";"):
            if statement.strip():
                connection.execute(statement)
        now = utc_now()
        for index, (doctor_id, name, specialty, bio) in enumerate(DEFAULT_DOCTORS):
            connection.execute(
                """
                INSERT IGNORE INTO doctors
                    (id, name, specialty, bio, photo_data_url, is_default, sort_order, created_at, updated_at)
                VALUES (?, ?, ?, ?, '', 1, ?, ?, ?)
                """,
                (doctor_id, name, specialty, bio, index, now, now),
            )
            connection.execute(
                "INSERT IGNORE INTO doctor_schedules (doctor_id, days_json) VALUES (?, ?)",
                (doctor_id, json.dumps(default_schedule(), ensure_ascii=False)),
            )


def validate_image_data(value, max_bytes=None):
    if not isinstance(value, str):
        raise ValueError("Format gambar tidak valid.")
    if value == "":
        return value
    match = IMAGE_PATTERN.fullmatch(value)
    if not match:
        raise ValueError("Gambar harus berupa data URL JPEG, PNG, atau WebP.")
    try:
        image_data = base64.b64decode(match.group(1), validate=True)
    except ValueError as error:
        raise ValueError("Data gambar tidak valid.") from error
    if max_bytes is not None and len(image_data) > max_bytes:
        raise ValueError(f"Ukuran gambar maksimal {max_bytes // (1024 * 1024)} MB.")
    return value


def validate_promo(data):
    if not isinstance(data, dict):
        raise ValueError("Data promo tidak valid.")
    title = data.get("title")
    start_date = data.get("startDate")
    end_date = data.get("endDate")
    banner = data.get("banner")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("Judul promo wajib diisi.")
    if not isinstance(start_date, str) or not isinstance(end_date, str):
        raise ValueError("Tanggal mulai dan selesai wajib dipilih.")
    try:
        parsed_start = date.fromisoformat(start_date)
        parsed_end = date.fromisoformat(end_date)
    except ValueError as error:
        raise ValueError("Tanggal promo harus menggunakan format YYYY-MM-DD.") from error
    if parsed_start.isoformat() != start_date or parsed_end.isoformat() != end_date:
        raise ValueError("Tanggal promo harus menggunakan format YYYY-MM-DD.")
    if parsed_end < parsed_start:
        raise ValueError("Tanggal selesai tidak boleh sebelum tanggal mulai.")
    banner = validate_image_data(banner, max_bytes=MAX_PROMO_IMAGE_BYTES)
    if not banner:
        raise ValueError("Gambar banner wajib dipilih.")
    image_match = IMAGE_PATTERN.fullmatch(banner)
    if image_match is None:
        raise ValueError("Gambar banner tidak valid.")
    image_data = base64.b64decode(image_match.group(1), validate=True)
    return {
        "id": f"promo-{uuid.uuid4().hex}",
        "title": title.strip(),
        "bannerMimeType": banner.split(";", 1)[0].split(":", 1)[1],
        "bannerData": image_data,
        "startDate": start_date,
        "endDate": end_date,
        "createdAt": utc_now(),
    }


def validate_reel(data):
    if not isinstance(data, dict):
        raise ValueError("Data reels tidak valid.")
    title = data.get("title")
    video = data.get("video")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("Judul reels wajib diisi.")
    if not isinstance(video, str):
        raise ValueError("Video reels wajib dipilih.")
    match = VIDEO_PATTERN.fullmatch(video)
    if not match:
        raise ValueError("Video harus berformat MP4 atau WebM.")
    encoded_video = match.group(2)
    if len(encoded_video) > 4 * ((MAX_VIDEO_BYTES + 2) // 3):
        raise ValueError("Ukuran video maksimal 16 MB.")
    try:
        video_data = base64.b64decode(encoded_video, validate=True)
    except ValueError as error:
        raise ValueError("Data video tidak valid.") from error
    if not video_data:
        raise ValueError("File video kosong.")
    if len(video_data) > MAX_VIDEO_BYTES:
        raise ValueError("Ukuran video maksimal 16 MB.")
    return {
        "id": f"reel-{uuid.uuid4().hex}",
        "title": title.strip(),
        "mimeType": f"video/{match.group(1)}",
        "videoData": video_data,
        "createdAt": utc_now(),
    }


def validate_schedule(value):
    if not isinstance(value, list):
        raise ValueError("Jadwal harus berupa daftar hari.")

    provided = {}
    for entry in value:
        if not isinstance(entry, dict) or entry.get("day") not in DAY_NAMES:
            raise ValueError("Nama hari pada jadwal tidak valid.")
        day = entry["day"]
        if day in provided:
            raise ValueError(f"Jadwal {day} tercantum lebih dari sekali.")
        sessions = entry.get("sessions")
        if not isinstance(sessions, list):
            raise ValueError(f"Sesi jadwal {day} tidak valid.")

        normalized_sessions = []
        for session in sessions:
            if not isinstance(session, dict):
                raise ValueError(f"Sesi jadwal {day} tidak valid.")
            start = session.get("start")
            end = session.get("end")
            if not isinstance(start, str) or not TIME_PATTERN.fullmatch(start):
                raise ValueError(f"Jam mulai jadwal {day} tidak valid.")
            if not isinstance(end, str) or not TIME_PATTERN.fullmatch(end):
                raise ValueError(f"Jam selesai jadwal {day} tidak valid.")
            if start >= end:
                raise ValueError(f"Jam selesai jadwal {day} harus setelah jam mulai.")
            normalized_sessions.append({"start": start, "end": end})
        provided[day] = {"day": day, "sessions": normalized_sessions}

    return [provided.get(day, {"day": day, "sessions": []}) for day in DAY_NAMES]


def validate_article(data):
    if not isinstance(data, dict):
        raise ValueError("Data artikel tidak valid.")
    title = data.get("title")
    body = data.get("body")
    publish_date = data.get("date")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("Judul artikel wajib diisi.")
    if not isinstance(body, str) or not body.strip():
        raise ValueError("Isi artikel wajib diisi.")
    if not isinstance(publish_date, str):
        raise ValueError("Tanggal artikel wajib dipilih.")
    try:
        date.fromisoformat(publish_date)
    except ValueError as error:
        raise ValueError("Tanggal artikel harus menggunakan format YYYY-MM-DD.") from error
    cover = validate_image_data(data.get("cover", ""))
    return {
        "id": str(data.get("id") or f"article-{uuid.uuid4().hex}"),
        "title": title.strip(),
        "body": body.strip(),
        "date": publish_date,
        "cover": cover,
        "createdAt": str(data.get("createdAt") or utc_now()),
    }


def validate_doctor(data):
    if not isinstance(data, dict):
        raise ValueError("Data dokter tidak valid.")
    name = data.get("name")
    specialty = data.get("specialty")
    bio = data.get("bio", "")
    photo = validate_image_data(data.get("photo", ""))
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Nama dokter wajib diisi.")
    if not isinstance(specialty, str) or not specialty.strip():
        raise ValueError("Spesialisasi dokter wajib diisi.")
    if not isinstance(bio, str):
        raise ValueError("Bio dokter tidak valid.")
    return {
        "name": name.strip(),
        "specialty": specialty.strip(),
        "bio": bio.strip(),
        "photo": photo,
    }


def read_schedules(connection):
    rows = connection.execute("SELECT doctor_id, days_json FROM doctor_schedules").fetchall()
    return {row["doctor_id"]: json.loads(row["days_json"]) for row in rows}


def get_doctors(connection):
    schedules = read_schedules(connection)
    rows = connection.execute(
        """
        SELECT id, name, specialty, bio, photo_data_url, is_default, sort_order
        FROM doctors
        ORDER BY sort_order, name
        """
    ).fetchall()
    doctors = []
    for row in rows:
        schedule = schedules.get(row["id"], empty_schedule())
        practice_days = sum(1 for day in schedule if day.get("sessions"))
        doctors.append(
            {
                "id": row["id"],
                "name": row["name"],
                "specialty": row["specialty"],
                "bio": row["bio"],
                "photo": row["photo_data_url"],
                "isDefault": bool(row["is_default"]),
                "practiceDays": practice_days,
                "schedule": schedule,
            }
        )
    return doctors


def article_response(row):
    return {
        "id": row["id"],
        "title": row["title"],
        "body": row["body"],
        "date": row["publish_date"],
        "cover": row["cover_data_url"],
        "createdAt": row["created_at"],
    }


class APIHandler(SimpleHTTPRequestHandler):
    directory = str(ROOT)

    def end_headers(self):
        origin = self.headers.get("Origin")
        if origin in ALLOWED_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            if self.headers.get("Access-Control-Request-Private-Network") == "true":
                self.send_header("Access-Control-Allow-Private-Network", "true")
        if urlsplit(self.path).path.endswith(".html"):
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def respond_json(self, status, payload, headers=None):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if headers:
            for name, value in headers.items():
                self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError as error:
            raise ValueError("Ukuran data tidak valid.") from error
        if content_length <= 0:
            raise ValueError("Data JSON wajib dikirim.")
        if content_length > MAX_REQUEST_BYTES:
            raise ValueError("Ukuran permintaan terlalu besar.")
        try:
            value = json.loads(self.rfile.read(content_length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("Format JSON tidak valid.") from error
        if not isinstance(value, dict):
            raise ValueError("Data JSON harus berupa objek.")
        return value

    def handle_api_error(self, error):
        if isinstance(error, ValueError):
            self.respond_json(400, {"error": str(error)})
        elif isinstance(error, IntegrityError):
            self.respond_json(409, {"error": "Data dengan identitas tersebut sudah ada."})
        elif isinstance(error, MySQLError):
            self.log_error("Database error: %s", error)
            self.respond_json(500, {"error": "Operasi database gagal."})
        else:
            self.log_error("API error: %s", error)
            self.respond_json(500, {"error": "Terjadi kesalahan pada server."})

    def get_session_token(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except CookieError:
            return None
        morsel = cookie.get(SESSION_COOKIE_NAME)
        return morsel.value if morsel else None

    def get_authenticated_user(self):
        token = self.get_session_token()
        if not token:
            return None
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        with database() as connection:
            return connection.execute(
                """
                SELECT users.id, users.username
                FROM user_sessions
                JOIN users ON users.id = user_sessions.user_id
                WHERE user_sessions.token_hash = ?
                    AND user_sessions.expires_at > UTC_TIMESTAMP()
                    AND users.is_active = 1
                """,
                (token_hash,),
            ).fetchone()

    def require_api_authentication(self):
        try:
            user = self.get_authenticated_user()
        except MySQLError as error:
            self.handle_api_error(error)
            return False
        if user is None:
            self.respond_json(401, {"error": "Silakan login kembali."})
            return False
        return True

    def redirect_to_login(self):
        self.send_response(302)
        self.send_header("Location", "/login.html")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def create_login_session(self, payload):
        username = payload.get("username")
        password = payload.get("password")
        if (
            not isinstance(username, str)
            or not username.strip()
            or len(username) > 191
            or not isinstance(password, str)
            or not password
        ):
            self.respond_json(401, {"error": "Username atau password salah."})
            return

        with database() as connection:
            user = connection.execute(
                """
                SELECT id, username, password_hash
                FROM users
                WHERE username = ? AND is_active = 1
                """,
                (username.strip(),),
            ).fetchone()
            if user is None or not verify_password(password, user["password_hash"]):
                self.respond_json(401, {"error": "Username atau password salah."})
                return

            token = secrets.token_urlsafe(32)
            token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
            expires_at = (
                datetime.now(timezone.utc) + timedelta(hours=SESSION_TTL_HOURS)
            ).replace(tzinfo=None)
            connection.execute(
                "DELETE FROM user_sessions WHERE expires_at <= UTC_TIMESTAMP()"
            )
            connection.execute(
                """
                INSERT INTO user_sessions (token_hash, user_id, expires_at)
                VALUES (?, ?, ?)
                """,
                (token_hash, user["id"], expires_at),
            )

        self.respond_json(
            200,
            {"username": user["username"]},
            headers={
                "Set-Cookie": (
                    f"{SESSION_COOKIE_NAME}={token}; Path=/; Max-Age="
                    f"{SESSION_TTL_HOURS * 60 * 60}; HttpOnly; SameSite=Lax"
                )
            },
        )

    def clear_login_session(self):
        token = self.get_session_token()
        if token:
            token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
            with database() as connection:
                connection.execute(
                    "DELETE FROM user_sessions WHERE token_hash = ?",
                    (token_hash,),
                )
        self.respond_json(
            200,
            {"loggedOut": True},
            headers={
                "Set-Cookie": (
                    f"{SESSION_COOKIE_NAME}=; Path=/; Max-Age=0; "
                    "HttpOnly; SameSite=Lax"
                )
            },
        )

    def do_OPTIONS(self):
        self.send_response(204)
        self.end_headers()

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/":
            self.send_response(302)
            self.send_header("Location", "/login.html")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if not path.startswith("/api/"):
            requested = unquote(path.lstrip("/")) or "login.html"
            if requested.endswith(".html") and requested != "login.html":
                try:
                    user = self.get_authenticated_user()
                except MySQLError as error:
                    self.log_error("Authentication database error: %s", error)
                    self.send_error(503, "Autentikasi database tidak tersedia.")
                    return
                if user is None:
                    self.redirect_to_login()
                    return
            self.serve_static(path)
            return

        if path != "/api/health" and not self.require_api_authentication():
            return

        try:
            segments = [unquote(segment) for segment in path.split("/") if segment]
            if len(segments) == 4 and segments[:2] == ["api", "reels"] and segments[3] == "video":
                with database() as connection:
                    reel = connection.execute(
                        "SELECT mime_type, video_data FROM reels WHERE id = ?",
                        (segments[2],),
                    ).fetchone()
                if reel is None:
                    self.respond_json(404, {"error": "Reels tidak ditemukan."})
                    return
                self.send_response(200)
                self.send_header("Content-Type", reel["mime_type"])
                self.send_header("Content-Length", str(len(reel["video_data"])))
                self.send_header("Cache-Control", "private, max-age=3600")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(reel["video_data"])
                return
            if len(segments) == 4 and segments[:2] == ["api", "promos"] and segments[3] == "banner":
                with database() as connection:
                    promo = connection.execute(
                        "SELECT banner_mime_type, banner_data FROM promos WHERE id = ?",
                        (segments[2],),
                    ).fetchone()
                if promo is None:
                    self.respond_json(404, {"error": "Promo tidak ditemukan."})
                    return
                self.send_response(200)
                self.send_header("Content-Type", promo["banner_mime_type"])
                self.send_header("Content-Length", str(len(promo["banner_data"])))
                self.send_header("Cache-Control", "private, max-age=3600")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(promo["banner_data"])
                return

            with database() as connection:
                if path == "/api/health":
                    self.respond_json(200, {"status": "ok", "database": DB_NAME})
                elif path == "/api/articles":
                    rows = connection.execute(
                        """
                        SELECT id, title, body, publish_date, cover_data_url, created_at
                        FROM articles ORDER BY created_at DESC, id DESC
                        """
                    ).fetchall()
                    self.respond_json(200, [article_response(row) for row in rows])
                elif path == "/api/reels":
                    rows = connection.execute(
                        """
                        SELECT id, title, created_at
                        FROM reels ORDER BY created_at DESC, id DESC
                        """
                    ).fetchall()
                    self.respond_json(
                        200,
                        [
                            {
                                "id": row["id"],
                                "title": row["title"],
                                "videoPath": f"/api/reels/{row['id']}/video",
                                "createdAt": row["created_at"],
                            }
                            for row in rows
                        ],
                    )
                elif path == "/api/promos":
                    rows = connection.execute(
                        """
                        SELECT id, title, start_date, end_date, created_at
                        FROM promos ORDER BY created_at DESC, id DESC
                        """
                    ).fetchall()
                    today = date.today().isoformat()
                    self.respond_json(
                        200,
                        [
                            {
                                "id": row["id"],
                                "title": row["title"],
                                "bannerPath": f"/api/promos/{row['id']}/banner",
                                "startDate": row["start_date"],
                                "endDate": row["end_date"],
                                "createdAt": row["created_at"],
                                "isActive": row["start_date"] <= today <= row["end_date"],
                            }
                            for row in rows
                        ],
                    )
                elif path == "/api/doctors":
                    self.respond_json(200, get_doctors(connection))
                elif path == "/api/schedules":
                    self.respond_json(200, read_schedules(connection))
                else:
                    self.respond_json(404, {"error": "Endpoint tidak ditemukan."})
        except (ValueError, MySQLError) as error:
            self.handle_api_error(error)

    def do_POST(self):
        path = urlsplit(self.path).path
        try:
            if path == "/api/login":
                self.create_login_session(self.read_json())
                return
            if path == "/api/logout":
                self.clear_login_session()
                return
            if not self.require_api_authentication():
                return
            payload = self.read_json()
            if path == "/api/articles":
                article = validate_article(payload)
                with database() as connection:
                    connection.execute(
                        """
                        INSERT INTO articles (id, title, body, publish_date, cover_data_url, created_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            article["id"],
                            article["title"],
                            article["body"],
                            article["date"],
                            article["cover"],
                            article["createdAt"],
                        ),
                    )
                self.respond_json(201, article)
            elif path == "/api/reels":
                reel = validate_reel(payload)
                with database() as connection:
                    connection.execute(
                        """
                        INSERT INTO reels (id, title, mime_type, video_data, created_at)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            reel["id"],
                            reel["title"],
                            reel["mimeType"],
                            reel["videoData"],
                            reel["createdAt"],
                        ),
                    )
                self.respond_json(
                    201,
                    {
                        "id": reel["id"],
                        "title": reel["title"],
                        "videoPath": f"/api/reels/{reel['id']}/video",
                        "createdAt": reel["createdAt"],
                    },
                )
            elif path == "/api/promos":
                promo = validate_promo(payload)
                with database() as connection:
                    connection.execute(
                        """
                        INSERT INTO promos
                            (id, title, banner_mime_type, banner_data, start_date, end_date, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            promo["id"],
                            promo["title"],
                            promo["bannerMimeType"],
                            promo["bannerData"],
                            promo["startDate"],
                            promo["endDate"],
                            promo["createdAt"],
                        ),
                    )
                self.respond_json(
                    201,
                    {
                        "id": promo["id"],
                        "title": promo["title"],
                        "bannerPath": f"/api/promos/{promo['id']}/banner",
                        "startDate": promo["startDate"],
                        "endDate": promo["endDate"],
                        "createdAt": promo["createdAt"],
                    },
                )
            elif path == "/api/doctors":
                doctor = validate_doctor(payload)
                doctor_id = f"doctor-{uuid.uuid4().hex}"
                now = utc_now()
                with database() as connection:
                    sort_order_row = connection.execute(
                        "SELECT COALESCE(MAX(sort_order), -1) + 1 AS next_sort_order FROM doctors"
                    ).fetchone()
                    if sort_order_row is None:
                        raise RuntimeError("Gagal menentukan urutan dokter.")
                    sort_order = sort_order_row["next_sort_order"]
                    connection.execute(
                        """
                        INSERT INTO doctors
                            (id, name, specialty, bio, photo_data_url, is_default, sort_order, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?)
                        """,
                        (
                            doctor_id,
                            doctor["name"],
                            doctor["specialty"],
                            doctor["bio"],
                            doctor["photo"],
                            sort_order,
                            now,
                            now,
                        ),
                    )
                    connection.execute(
                        "INSERT INTO doctor_schedules (doctor_id, days_json) VALUES (?, ?)",
                        (doctor_id, json.dumps(empty_schedule(), ensure_ascii=False)),
                    )
                    saved_doctor = next(item for item in get_doctors(connection) if item["id"] == doctor_id)
                self.respond_json(201, saved_doctor)
            elif path == "/api/legacy-import":
                self.import_legacy_data(payload)
            else:
                self.respond_json(404, {"error": "Endpoint tidak ditemukan."})
        except (ValueError, MySQLError) as error:
            self.handle_api_error(error)

    def do_PUT(self):
        path = urlsplit(self.path).path
        if not self.require_api_authentication():
            return
        segments = [unquote(segment) for segment in path.split("/") if segment]
        try:
            payload = self.read_json()
            if len(segments) == 3 and segments[:2] == ["api", "doctors"]:
                doctor_id = segments[2]
                doctor = validate_doctor(payload)
                with database() as connection:
                    result = connection.execute(
                        """
                        UPDATE doctors
                        SET name = ?, specialty = ?, bio = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (doctor["name"], doctor["specialty"], doctor["bio"], utc_now(), doctor_id),
                    )
                    if result.rowcount == 0:
                        self.respond_json(404, {"error": "Dokter tidak ditemukan."})
                        return
                    saved_doctor = next(item for item in get_doctors(connection) if item["id"] == doctor_id)
                self.respond_json(200, saved_doctor)
            elif len(segments) == 4 and segments[:2] == ["api", "doctors"] and segments[3] == "photo":
                doctor_id = segments[2]
                photo = validate_image_data(payload.get("photo", ""))
                with database() as connection:
                    result = connection.execute(
                        "UPDATE doctors SET photo_data_url = ?, updated_at = ? WHERE id = ?",
                        (photo, utc_now(), doctor_id),
                    )
                    if result.rowcount == 0:
                        self.respond_json(404, {"error": "Dokter tidak ditemukan."})
                        return
                self.respond_json(200, {"id": doctor_id, "photo": photo})
            elif len(segments) == 3 and segments[:2] == ["api", "schedules"]:
                doctor_id = segments[2]
                schedule = validate_schedule(payload.get("schedule"))
                with database() as connection:
                    exists = connection.execute("SELECT 1 FROM doctors WHERE id = ?", (doctor_id,)).fetchone()
                    if not exists:
                        self.respond_json(404, {"error": "Dokter tidak ditemukan."})
                        return
                    connection.execute(
                        """
                        INSERT INTO doctor_schedules (doctor_id, days_json)
                        VALUES (?, ?)
                        ON DUPLICATE KEY UPDATE days_json = VALUES(days_json)
                        """,
                        (doctor_id, json.dumps(schedule, ensure_ascii=False)),
                    )
                self.respond_json(200, {"doctorId": doctor_id, "schedule": schedule})
            else:
                self.respond_json(404, {"error": "Endpoint tidak ditemukan."})
        except (ValueError, MySQLError) as error:
            self.handle_api_error(error)

    def import_legacy_data(self, payload):
        added_doctors = payload.get("addedDoctors", [])
        schedules = payload.get("schedules", {})
        photos = payload.get("photos", {})
        articles = payload.get("articles", [])
        if not isinstance(added_doctors, list) or not isinstance(schedules, dict):
            raise ValueError("Data dokter lama tidak valid.")
        if not isinstance(photos, dict) or not isinstance(articles, list):
            raise ValueError("Data migrasi lama tidak valid.")

        has_data = bool(added_doctors or schedules or photos or articles)
        if not has_data:
            self.respond_json(200, {"migrated": False, "reason": "Tidak ada data lama."})
            return

        with database() as connection:
            completed = connection.execute(
                "SELECT meta_value FROM app_meta WHERE meta_key = 'legacy_import_complete'"
            ).fetchone()
            if completed:
                self.respond_json(200, {"migrated": False, "reason": "Migrasi sudah pernah dilakukan."})
                return

            now = utc_now()
            imported_doctors = 0
            for item in added_doctors:
                doctor = validate_doctor(item)
                doctor_id = item.get("id")
                if not isinstance(doctor_id, str) or not doctor_id:
                    raise ValueError("Identitas dokter lama tidak valid.")
                sort_order_row = connection.execute(
                    "SELECT COALESCE(MAX(sort_order), -1) + 1 AS next_sort_order FROM doctors"
                ).fetchone()
                if sort_order_row is None:
                    raise RuntimeError("Gagal menentukan urutan dokter.")
                sort_order = sort_order_row["next_sort_order"]
                result = connection.execute(
                    """
                    INSERT IGNORE INTO doctors
                        (id, name, specialty, bio, photo_data_url, is_default, sort_order, created_at, updated_at)
                    VALUES (?, ?, ?, ?, '', 0, ?, ?, ?)
                    """,
                    (doctor_id, doctor["name"], doctor["specialty"], doctor["bio"], sort_order, now, now),
                )
                imported_doctors += result.rowcount
                connection.execute(
                    "INSERT IGNORE INTO doctor_schedules (doctor_id, days_json) VALUES (?, ?)",
                    (doctor_id, json.dumps(empty_schedule(), ensure_ascii=False)),
                )

            imported_schedules = 0
            for doctor_id, schedule_data in schedules.items():
                exists = connection.execute("SELECT 1 FROM doctors WHERE id = ?", (doctor_id,)).fetchone()
                if not exists:
                    continue
                normalized = validate_schedule(schedule_data)
                connection.execute(
                    """
                    INSERT INTO doctor_schedules (doctor_id, days_json) VALUES (?, ?)
                    ON DUPLICATE KEY UPDATE days_json = VALUES(days_json)
                    """,
                    (doctor_id, json.dumps(normalized, ensure_ascii=False)),
                )
                imported_schedules += 1

            imported_photos = 0
            for doctor_id, photo in photos.items():
                photo = validate_image_data(photo)
                result = connection.execute(
                    "UPDATE doctors SET photo_data_url = ?, updated_at = ? WHERE id = ?",
                    (photo, now, doctor_id),
                )
                imported_photos += result.rowcount

            imported_articles = 0
            for item in articles:
                article = validate_article(item)
                result = connection.execute(
                    """
                    INSERT IGNORE INTO articles (id, title, body, publish_date, cover_data_url, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        article["id"],
                        article["title"],
                        article["body"],
                        article["date"],
                        article["cover"],
                        article["createdAt"],
                    ),
                )
                imported_articles += result.rowcount

            connection.execute(
                "INSERT INTO app_meta (meta_key, meta_value) VALUES ('legacy_import_complete', ?)",
                (now,),
            )

        self.respond_json(
            200,
            {
                "migrated": True,
                "doctors": imported_doctors,
                "schedules": imported_schedules,
                "photos": imported_photos,
                "articles": imported_articles,
            },
        )

    def static_file_path(self, requested):
        if requested.endswith(".html"):
            return "/scripts/" + requested
        if requested in {"logo-rsi.jpeg", "logoRSI.png"}:
            return "/asset/" + requested
        return "/" + requested

    def serve_static(self, path):
        requested = unquote(path.lstrip("/")) or "login.html"
        if requested not in STATIC_FILES:
            self.send_error(404, "File tidak ditemukan.")
            return
        self.path = self.static_file_path(requested)
        super().do_GET()

    def do_HEAD(self):
        path = urlsplit(self.path).path
        if path == "/":
            self.send_response(302)
            self.send_header("Location", "/login.html")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        requested = unquote(path.lstrip("/")) or "login.html"
        if path.startswith("/api/") or requested not in STATIC_FILES:
            self.send_error(404, "File tidak ditemukan.")
            return
        if requested.endswith(".html") and requested != "login.html":
            try:
                user = self.get_authenticated_user()
            except MySQLError as error:
                self.log_error("Authentication database error: %s", error)
                self.send_error(503, "Autentikasi database tidak tersedia.")
                return
            if user is None:
                self.redirect_to_login()
                return
        self.path = self.static_file_path(requested)
        super().do_HEAD()


def main():
    initialize_database()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), APIHandler)
    url = f"http://127.0.0.1:{PORT}/login.html"
    print(f"RSI admin server berjalan di http://127.0.0.1:{PORT}")
    print(f"Database MySQL: {DB_NAME} di {DB_HOST}:{DB_PORT}")
    webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer dihentikan.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

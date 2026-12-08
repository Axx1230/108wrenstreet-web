"""Flask application for the 108 Wren Street website.

This module starts the web server, initializes SQLite, prepares page and API
responses, validates visitor submissions, and applies small application-wide
settings such as static-file caching and upload limits.
"""

# Standard-library imports provide security, timing, database, and path helpers.
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

# Flask imports provide the application object, request context, and HTML/JSON responses.
from flask import Flask, g, jsonify, redirect, render_template, request, url_for


# Project paths and Flask configuration.
# DATABASE_PATH allows deployments or tests to use a separate SQLite file.
BASE_DIR = Path(__file__).resolve().parent
DATABASE = Path(os.environ.get("DATABASE_PATH", BASE_DIR / "database.db"))
SCHEMA = BASE_DIR / "schema.sql"

# Memory submissions are limited before they reach SQLite to reduce accidental
# flooding. The secret makes the per-address lookup key different on restarts.
MEMORY_RATE_LIMIT = 5
MEMORY_RATE_WINDOW_SECONDS = 60 * 60
_memory_rate_limit_secret = secrets.token_bytes(32)
_memory_submission_times = {}
_memory_submission_lock = threading.Lock()

app = Flask(__name__)
# Reject requests whose combined body is larger than 32 KB.
app.config["MAX_CONTENT_LENGTH"] = 32 * 1024
# Keep immutable static assets in the browser cache for one day.
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 86400


@app.after_request
def add_cache_headers(response):
    """Cache fingerprint-independent static assets in the browser for faster revisits."""
    if request.path.startswith("/static/"):
        if request.path.endswith((".css", ".js", ".svg", ".png", ".jpg", ".jpeg", ".webp")):
            response.cache_control.clear()
            response.cache_control.public = True
            response.cache_control.max_age = 86400
    return response


def get_db():
    """Return the request-local SQLite connection and enable named row access."""
    # Flask's g object lives only for the duration of one incoming request,
    # so each request receives at most one database connection.
    if "db" not in g:
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def initialize_database():
    """Create database tables and migrate the legacy memory category list."""
    DATABASE.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DATABASE) as db:
        # executescript runs every CREATE TABLE/INDEX/INSERT statement in schema.sql.
        db.executescript(SCHEMA.read_text(encoding="utf-8"))
        # Detect an older memories table that lacks the FAMILY category, then
        # recreate it while preserving every existing row.
        memory_schema = db.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'memories'"
        ).fetchone()
        if memory_schema and "'FAMILY'" not in memory_schema[0].upper():
            db.execute("BEGIN")
            db.execute(
                "CREATE TABLE memories_migrated ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "body TEXT NOT NULL CHECK (length(body) BETWEEN 1 AND 280), "
                "author TEXT NOT NULL DEFAULT 'Anonymous', "
                "category TEXT NOT NULL DEFAULT 'MEMORY' "
                "CHECK (category IN ('LOVE', 'LOSS', 'MEMORY', 'PEOPLE', 'FAMILY')), "
                "created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))"
                ")"
            )
            db.execute(
                "INSERT INTO memories_migrated (id, body, author, category, created_at) "
                "SELECT id, body, author, category, created_at FROM memories"
            )
            db.execute("DROP TABLE memories")
            db.execute("ALTER TABLE memories_migrated RENAME TO memories")
            db.execute(
                "CREATE INDEX memories_category_created_at "
                "ON memories (category, created_at DESC)"
            )
        db.execute(
            "INSERT INTO memories (body, author, category) "
            "SELECT ?, ?, ? WHERE NOT EXISTS "
            "(SELECT 1 FROM memories WHERE body = ?)",
            (
                "Every Sunday, Dad called just to ask what I was cooking.",
                "Wren Street",
                "FAMILY",
                "Every Sunday, Dad called just to ask what I was cooking.",
            ),
        )


def get_gallery_assets():
    """Load published gallery rows and convert database paths into safe static URLs."""
    rows = get_db().execute(
        "SELECT id, title, scene_name, category, image_path, download_path, "
        "aspect_ratio, camera, lens FROM gallery_assets "
        "WHERE is_published = 1 ORDER BY display_order, id"
    ).fetchall()
    static_root = (BASE_DIR / "static").resolve()
    assets = []
    for row in rows:
        # Reject absolute paths, parent-directory traversal, files outside static/,
        # malformed aspect ratios, and assets whose files do not exist.
        image_path = Path(row["image_path"])
        download_path = Path(row["download_path"])
        if image_path.is_absolute() or download_path.is_absolute() or ".." in image_path.parts or ".." in download_path.parts:
            raise ValueError(f"Gallery asset {row['id']} contains an invalid file path.")
        image_file = (static_root / image_path).resolve()
        download_file = (static_root / download_path).resolve()
        if not image_file.is_relative_to(static_root) or not download_file.is_relative_to(static_root):
            raise ValueError(f"Gallery asset {row['id']} points outside the static directory.")
        if not image_file.is_file() or not download_file.is_file():
            raise FileNotFoundError(f"Gallery asset {row['id']} references a missing media file.")
        if not re.fullmatch(r"\d{1,2}(?:\.\d{1,2})?:\d{1,2}(?:\.\d{1,2})?", row["aspect_ratio"]):
            raise ValueError(f"Gallery asset {row['id']} has an invalid aspect ratio.")
        asset = dict(row)
        asset["aspect_ratio_css"] = row["aspect_ratio"].replace(":", " / ")
        asset["image_url"] = url_for("static", filename=image_path.as_posix())
        asset["download_url"] = url_for("static", filename=download_path.as_posix())
        assets.append(asset)
    return assets


def get_screenings():
    """Load screening records for the public press page."""
    # ISO timestamps allow sorting and date parsing before a friendlier label
    # is added for the template.
    rows = get_db().execute(
        "SELECT event_id, city, country, name, venue, starts_at, display_time "
        "FROM screenings ORDER BY starts_at"
    ).fetchall()
    screenings = []
    now = datetime.now()
    for row in rows:
        screening = dict(row)
        starts_at = datetime.fromisoformat(screening["starts_at"])
        screening["display_date"] = starts_at.strftime("%d %b %Y, %H:%M")
        screening["is_past"] = starts_at <= now
        screenings.append(screening)
    return screenings


def memory_rate_limited():
    """Allow at most five memory submissions per client address each hour."""
    # Use the final address exposed by the proxy chain as the client identity.
    # The HMAC hides raw addresses in the process-local in-memory dictionary.
    forwarded_addresses = request.access_route
    address = forwarded_addresses[-1] if forwarded_addresses else request.remote_addr
    client_key = hmac.new(
        _memory_rate_limit_secret,
        (address or "unknown").encode("utf-8"),
        hashlib.sha256,
    ).digest()
    now = time.monotonic()
    cutoff = now - MEMORY_RATE_WINDOW_SECONDS

    # Remove old timestamps and only count submissions within the current hour.
    with _memory_submission_lock:
        expired_keys = [
            key for key, timestamps in _memory_submission_times.items()
            if not timestamps or timestamps[-1] <= cutoff
        ]
        for key in expired_keys:
            del _memory_submission_times[key]

        recent = [
            timestamp
            for timestamp in _memory_submission_times.get(client_key, [])
            if timestamp > cutoff
        ]
        if len(recent) >= MEMORY_RATE_LIMIT:
            _memory_submission_times[client_key] = recent
            return True
        recent.append(now)
        _memory_submission_times[client_key] = recent
        return False


def get_trailer_chapters():
    """Load trailer chapter names and convert seconds into MM:SS display labels."""
    rows = get_db().execute(
        "SELECT label, time_seconds FROM trailer_chapters ORDER BY display_order, id"
    ).fetchall()
    chapters = []
    for row in rows:
        minutes, seconds = divmod(row["time_seconds"], 60)
        chapter = dict(row)
        chapter["timecode"] = f"{minutes:02d}:{seconds:02d}"
        chapters.append(chapter)
    return chapters


def json_payload(required_fields):
    """Parse a JSON object and require non-empty string values for the named fields."""
    # silent=True prevents malformed JSON from triggering a framework HTML error;
    # this API consistently returns JSON instead.
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return None, (jsonify(error="A JSON object is required."), 400)
    for field in required_fields:
        if not isinstance(payload.get(field), str) or not payload[field].strip():
            return None, (jsonify(error=f"{field.replace('_', ' ').capitalize()} is required."), 400)
    return payload, None


# Public story routes.
# All of these pages share render_story(); page_section tells the template
# which section should receive initial deep-link focus.
@app.get("/")
def home():
    """Render the main narrative experience."""
    return render_story()


@app.get("/oak-tree")
def oak_tree():
    """Deep-link directly to the memory-wall page section."""
    return render_story(page_section="oak-tree")


@app.get("/epk")
def epk():
    """Redirect the legacy EPK URL to the screenings section."""
    return redirect("/press#screenings", code=302)


@app.get("/collaborate")
def collaborate():
    """Deep-link directly to the collaborator form."""
    return render_story(page_section="collaborate")


def render_story(page_section=None):
    """Render the story page with media availability for conditional links."""
    trailer_file = BASE_DIR / "static" / "videos" / "official-trailer.mp4"
    return render_template(
        "index.html",
        page_section=page_section,
        trailer_available=trailer_file.is_file(),
    )


@app.get("/api/memories")
def get_memories():
    """Return the newest 100 memories for ALL or one validated category."""
    # Normalizing the query argument makes valid categories case-insensitive.
    category = request.args.get("category", "ALL").strip().upper()
    allowed_categories = {"ALL", "LOVE", "LOSS", "MEMORY", "PEOPLE", "FAMILY"}
    if category not in allowed_categories:
        return jsonify(error="Choose a valid memory category."), 400

    db = get_db()
    if category == "ALL":
        rows = db.execute(
            "SELECT id, body, author, category, created_at FROM memories "
            "ORDER BY created_at DESC, id DESC LIMIT 100"
        ).fetchall()
    else:
        rows = db.execute(
            "SELECT id, body, author, category, created_at FROM memories "
            "WHERE category = ? ORDER BY created_at DESC, id DESC LIMIT 100",
            (category,),
        ).fetchall()
    return jsonify(memories=[dict(row) for row in rows])


@app.get("/press")
@app.get("/press-kit")
def press_kit():
    """Render the press kit and provide database-backed gallery, screening, and trailer data."""
    downloads_dir = BASE_DIR / "static" / "downloads"
    trailer_file = BASE_DIR / "static" / "videos" / "official-trailer.mp4"
    return render_template(
        "press-kit.html",
        stills=get_gallery_assets(),
        screenings=get_screenings(),
        trailer_chapters=get_trailer_chapters(),
        press_kit_available=(downloads_dir / "press-kit.zip").is_file(),
        one_sheet_available=(downloads_dir / "one-sheet.pdf").is_file(),
        trailer_available=trailer_file.is_file(),
        is_press_page=True,
    )


@app.get("/api/memories/count")
def memories_count():
    """Return the total number of submitted memories."""
    total = get_db().execute("SELECT COUNT(*) FROM memories").fetchone()[0]
    return jsonify(total=total)

@app.post("/api/memories")
def create_memory():
    """Validate and insert a new memory-wall submission."""
    payload, error = json_payload(("body",))
    if error:
        return error

    body = payload["body"].strip()
    author = payload.get("author", "Anonymous")
    category = payload.get("category", "MEMORY")
    if not isinstance(author, str) or not isinstance(category, str):
        return jsonify(error="Author and category must be text values."), 400
    author = author.strip() or "Anonymous"
    category = category.strip().upper()
    if len(body) > 280:
        return jsonify(error="Memory text must be 280 characters or fewer."), 400
    if len(author) > 80:
        return jsonify(error="Author attribution must be 80 characters or fewer."), 400
    if category not in {"LOVE", "LOSS", "MEMORY", "PEOPLE", "FAMILY"}:
        return jsonify(error="Choose a valid memory category."), 400

    if memory_rate_limited():
        return jsonify(error="Please wait before posting another memory."), 429

    # Parameter placeholders prevent visitor text from being interpreted as SQL.
    cursor = get_db().execute(
        "INSERT INTO memories (body, author, category) VALUES (?, ?, ?)",
        (body, author, category),
    )
    get_db().commit()
    memory = get_db().execute(
        "SELECT id, body, author, category, created_at FROM memories WHERE id = ?",
        (cursor.lastrowid,),
    ).fetchone()
    return jsonify(memory=dict(memory)), 201


@app.post("/api/rsvp")
def create_rsvp():
    """Validate and store an RSVP for an existing screening event."""
    payload, error = json_payload(("event_id", "name", "email"))
    if error:
        return error

    event_id = payload["event_id"].strip()
    name = payload["name"].strip()
    email = payload["email"].strip()
    seats = payload.get("seats", 1)
    screening = get_db().execute(
        "SELECT starts_at FROM screenings WHERE event_id = ?",
        (event_id,),
    ).fetchone()
    if screening is None:
        return jsonify(error="Choose a valid screening."), 400
    if datetime.fromisoformat(screening["starts_at"]) <= datetime.now():
        return jsonify(error="RSVPs are closed for this screening."), 400
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        return jsonify(error="Enter a valid email address."), 400
    if len(event_id) > 100 or len(name) > 100 or len(email) > 254:
        return jsonify(error="Name or email is too long."), 400
    if type(seats) is not int or not 1 <= seats <= 6:
        return jsonify(error="Choose between 1 and 6 seats."), 400

    cursor = get_db().execute(
        "INSERT INTO rsvps (event_id, name, email, seats) VALUES (?, ?, ?, ?)",
        (event_id, name, email, seats),
    )
    get_db().commit()
    return jsonify(rsvp_id=cursor.lastrowid, event_id=event_id, seats=seats), 201


@app.post("/api/collaborate")
def create_collaborator():
    """Validate and store an open-call/collaboration submission."""
    payload, error = json_payload(("name", "email", "specialism"))
    if error:
        return error

    name = payload["name"].strip()
    email = payload["email"].strip()
    specialism = payload["specialism"].strip()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        return jsonify(error="Enter a valid email address."), 400
    if len(name) > 100 or len(email) > 254 or len(specialism) > 80:
        return jsonify(error="One or more fields are too long."), 400
    optional_fields = ("portfolio_url", "showreel_url", "message")
    if any(not isinstance(payload.get(field, ""), str) for field in optional_fields):
        return jsonify(error="Optional form fields must be text values."), 400
    portfolio_url = payload.get("portfolio_url", "").strip()
    showreel_url = payload.get("showreel_url", "").strip()
    message = payload.get("message", "").strip()
    if len(portfolio_url) > 500 or len(showreel_url) > 500 or len(message) > 2000:
        return jsonify(error="One or more optional fields are too long."), 400

    cursor = get_db().execute(
        "INSERT INTO collaborators "
        "(name, email, specialism, portfolio_url, showreel_url, message) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            name,
            email,
            specialism,
            portfolio_url,
            showreel_url,
            message,
        ),
    )
    get_db().commit()
    return jsonify(submission_id=cursor.lastrowid), 201

@app.get("/robots.txt")
def robots_txt():
    """Tell search engines what to crawl and where the sitemap is."""
    body = (
        "User-agent: *\n"
        "Allow: /\n"
        "Disallow: /api/\n"
        f"Sitemap: {url_for('sitemap_xml', _external=True)}\n"
    )
    return body, 200, {"Content-Type": "text/plain; charset=utf-8"}


@app.get("/sitemap.xml")
def sitemap_xml():
    """List the public pages for search engines."""
    pages = [url_for("home", _external=True), url_for("press_kit", _external=True)]
    urls = "".join(f"<url><loc>{page}</loc></url>" for page in pages)
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>'
    )
    return xml, 200, {"Content-Type": "application/xml; charset=utf-8"}



@app.errorhandler(413)
def request_too_large(_error):
    """Return JSON for API requests and a themed page for browser requests."""
    if request.path.startswith("/api/"):
        return jsonify(error="The submitted form is too large."), 413
    return render_template(
        "error.html",
        error_code=413,
        error_title="Payload rejected",
        error_message="The submitted file or form is larger than this system can accept.",
    ), 413

@app.errorhandler(404)
def page_not_found(_error):
    """Distinguish missing API resources from missing HTML pages."""
    if request.path.startswith("/api/"):
        return jsonify(error="API endpoint not found."), 404
    return render_template(
        "error.html",
        error_code=404,
        error_title="Memory not found",
        error_message="The requested file does not exist or may have been moved from the archive.",
    ), 404


@app.errorhandler(405)
def method_not_allowed(_error):
    """Explain requests that use an unsupported HTTP method."""
    if request.path.startswith("/api/"):
        return jsonify(error="Method not allowed."), 405
    return render_template(
        "error.html",
        error_code=405,
        error_title="Invalid method",
        error_message="This address cannot be reached using the requested action.",
    ), 405


@app.errorhandler(500)
def internal_server_error(_error):
    """Hide unexpected server details while keeping the response easy to read."""
    if request.path.startswith("/api/"):
        return jsonify(error="An internal server error occurred."), 500
    return render_template(
        "error.html",
        error_code=500,
        error_title="Extraction failed",
        error_message="The system encountered an unexpected fault while processing this request.",
    ), 500


@app.errorhandler(505)
def unsupported_http_version(_error):
    """Handle a protocol-level error with the same API/HTML split as the others."""
    if request.path.startswith("/api/"):
        return jsonify(error="HTTP version not supported."), 505
    return render_template(
        "error.html",
        error_code=505,
        error_title="Protocol rejected",
        error_message="This memory service does not support the HTTP version used by the request.",
    ), 505


# Initialize once before the server begins accepting requests. This creates
# missing tables, repairs supported schema changes, and installs starter rows.
with app.app_context():
    initialize_database()


if __name__ == "__main__":
    # FLASK_DEBUG enables debug mode only when explicitly requested by the environment.
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")

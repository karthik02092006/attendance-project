import sqlite3
import math
import queue
from datetime import datetime
from pathlib import Path

from flask import Flask, Response, render_template, request, jsonify


BASE_DIR = Path(__file__).resolve().parent
DATABASE = BASE_DIR / "attendance.db"

app = Flask(__name__)
subscribers = set()
subscribers_lock = __import__("threading").Lock()


def broadcast_dashboard_update():
    with subscribers_lock:
        subscribers_snapshot = tuple(subscribers)
    for subscriber in subscribers_snapshot:
        try:
            subscriber.put_nowait("refresh")
        except queue.Full:
            pass


def get_db():
    db = sqlite3.connect(DATABASE, timeout=1)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout = 3000")
    return db


def init_db():
    with get_db() as db:
        db.execute("PRAGMA journal_mode = WAL")
        db.execute("PRAGMA synchronous = NORMAL")
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS employees (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                employee_code TEXT NOT NULL UNIQUE
            );

            CREATE TABLE IF NOT EXISTS checkins (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                employee_id INTEGER NOT NULL,
                checked_at TEXT NOT NULL,
                latitude REAL NOT NULL,
                longitude REAL NOT NULL,
                photo TEXT,
                status TEXT NOT NULL,
                FOREIGN KEY (employee_id) REFERENCES employees(id)
            );

            CREATE TABLE IF NOT EXISTS locations (
                employee_id INTEGER PRIMARY KEY,
                latitude REAL NOT NULL,
                longitude REAL NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (employee_id) REFERENCES employees(id)
            );

            CREATE INDEX IF NOT EXISTS idx_checkins_id ON checkins(id DESC);
            CREATE INDEX IF NOT EXISTS idx_checkins_employee ON checkins(employee_id);
            """
        )
        if db.execute("SELECT COUNT(*) FROM employees").fetchone()[0] == 0:
            db.executemany(
                "INSERT INTO employees (name, employee_code) VALUES (?, ?)",
                [
                    ("Aarav Sharma", "EMP001"),
                    ("Maya Patel", "EMP002"),
                    ("Noah Williams", "EMP003"),
                ],
            )


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/admin")
def admin():
    return render_template("admin.html")


@app.route("/api/employees")
def employees():
    with get_db() as db:
        rows = db.execute(
            "SELECT id, name, employee_code FROM employees ORDER BY name"
        ).fetchall()
    return jsonify([dict(row) for row in rows])


@app.route("/api/checkin", methods=["POST"])
def checkin():
    data = request.get_json(silent=True) or {}
    required = ("employee_id", "latitude", "longitude")
    if any(field not in data for field in required):
        return jsonify({"error": "Employee and location are required"}), 400

    try:
        employee_id = int(data["employee_id"])
        latitude = float(data["latitude"])
        longitude = float(data["longitude"])
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid employee or location"}), 400

    geofence = data.get("geofence", {})
    try:
        center_lat = float(geofence.get("latitude", 12.9716))
        center_lng = float(geofence.get("longitude", 77.5946))
        radius = float(geofence.get("radius", 500))
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid geofence"}), 400

    earth_radius = 6371000
    lat1 = math.radians(latitude)
    lat2 = math.radians(center_lat)
    dlat = math.radians(center_lat - latitude)
    dlng = math.radians(longitude - center_lng)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2) ** 2
    )
    distance = 2 * earth_radius * math.atan2(math.sqrt(a), math.sqrt(1 - a))

    status = "Inside geofence" if distance <= radius else "Outside geofence"
    photo = data.get("photo")
    if photo and len(photo) > 2_500_000:
        return jsonify({"error": "Photo is too large"}), 400

    with get_db() as db:
        db.execute(
            """
            INSERT INTO checkins
            (employee_id, checked_at, latitude, longitude, photo, status)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (employee_id, datetime.now().isoformat(timespec="seconds"), latitude, longitude, photo, status),
        )

    broadcast_dashboard_update()
    return jsonify({
        "ok": True,
        "status": status,
        "distance_m": round(distance),
    })


@app.route("/api/checkins")
def checkins():
    with get_db() as db:
        rows = db.execute(
            """
            SELECT c.id, c.checked_at, c.latitude, c.longitude, c.status,
                   e.name, e.employee_code
            FROM checkins c
            JOIN employees e ON e.id = c.employee_id
            ORDER BY c.id DESC
            LIMIT 100
            """
        ).fetchall()
    return jsonify([dict(row) for row in rows])


@app.route("/api/location", methods=["POST"])
def update_location():
    data = request.get_json(silent=True) or {}
    try:
        employee_id = int(data["employee_id"])
        latitude = float(data["latitude"])
        longitude = float(data["longitude"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"error": "Employee and location are required"}), 400

    with get_db() as db:
        db.execute(
            """
            INSERT INTO locations (employee_id, latitude, longitude, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(employee_id) DO UPDATE SET
                latitude = excluded.latitude,
                longitude = excluded.longitude,
                updated_at = excluded.updated_at
            """,
            (employee_id, latitude, longitude, datetime.now().isoformat(timespec="seconds")),
        )
    broadcast_dashboard_update()
    return jsonify({"ok": True})


@app.route("/api/locations")
def locations():
    with get_db() as db:
        rows = db.execute(
            """
            SELECT l.employee_id, l.latitude, l.longitude, l.updated_at,
                   e.name, e.employee_code
            FROM locations l
            JOIN employees e ON e.id = l.employee_id
            """
        ).fetchall()
    return jsonify([dict(row) for row in rows])


@app.route("/api/dashboard")
def dashboard():
    with get_db() as db:
        checkins = db.execute(
            """
            SELECT c.id, c.checked_at, c.latitude, c.longitude, c.status,
                   e.name, e.employee_code
            FROM checkins c
            JOIN employees e ON e.id = c.employee_id
            ORDER BY c.id DESC
            LIMIT 100
            """
        ).fetchall()
        live_locations = db.execute(
            """
            SELECT l.employee_id, l.latitude, l.longitude, l.updated_at,
                   e.name, e.employee_code
            FROM locations l
            JOIN employees e ON e.id = l.employee_id
            """
        ).fetchall()
    return jsonify({
        "checkins": [dict(row) for row in checkins],
        "locations": [dict(row) for row in live_locations],
    })


@app.route("/api/events")
def events():
    subscriber = queue.Queue(maxsize=20)
    with subscribers_lock:
        subscribers.add(subscriber)

    def stream():
        try:
            yield "event: refresh\ndata: {}\n\n"
            while True:
                try:
                    subscriber.get(timeout=15)
                    yield "event: refresh\ndata: {}\n\n"
                except queue.Empty:
                    yield ": heartbeat\n\n"
        finally:
            with subscribers_lock:
                subscribers.discard(subscriber)

    return Response(stream(), mimetype="text/event-stream", headers={
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
    })


init_db()


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5055, debug=False, threaded=True)

import os
import secrets
import sqlite3
import uuid
from pathlib import Path

from flask import (
    Flask, jsonify, redirect, render_template,
    request, session, url_for, g
)

app = Flask(__name__)
app.secret_key = os.environ.get(
    "SECRET_KEY", "numberquest-local-secret"
)

MAX_NUMBER = 10000000
ALLOWED_ATTEMPTS = {10, 20, 30}

DB_PATH = Path(app.instance_path) / "numberquest.db"
DB_PATH.parent.mkdir(parents=True, exist_ok=True)


# ================= DATABASE =================

def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH, timeout=15)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    db = sqlite3.connect(DB_PATH)

    db.executescript("""
        CREATE TABLE IF NOT EXISTS computer_games (
            game_id TEXT PRIMARY KEY,
            owner_key TEXT NOT NULL,
            secret_number INTEGER NOT NULL,
            min_number INTEGER NOT NULL,
            max_number INTEGER NOT NULL,
            max_attempts INTEGER NOT NULL,
            attempts_used INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'playing'
        );

        CREATE TABLE IF NOT EXISTS rooms (
            room_code TEXT PRIMARY KEY,
            secret_number INTEGER NOT NULL,
            min_number INTEGER NOT NULL,
            max_number INTEGER NOT NULL,
            max_attempts INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'waiting',
            winner_key TEXT,
            winner_name TEXT
        );

        CREATE TABLE IF NOT EXISTS room_players (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            room_code TEXT NOT NULL,
            player_key TEXT NOT NULL,
            player_name TEXT NOT NULL,
            attempts_used INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'playing',
            UNIQUE(room_code, player_key),
            FOREIGN KEY(room_code)
            REFERENCES rooms(room_code) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS room_guesses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            room_code TEXT NOT NULL,
            player_key TEXT NOT NULL,
            guess_number INTEGER NOT NULL,
            hint TEXT NOT NULL,
            FOREIGN KEY(room_code)
            REFERENCES rooms(room_code) ON DELETE CASCADE
        );
    """)

    db.commit()
    db.close()


init_db()


# ================= HELPER FUNCTIONS =================

def user_key():
    if "player_key" not in session:
        session["player_key"] = uuid.uuid4().hex
    return session["player_key"]


def clean_name(value, default="Player"):
    name = " ".join(str(value or "").strip().split())[:18]
    return name or default


def read_settings(data):
    try:
        low = int(data.get("min_number", 1))
        high = int(data.get("max_number", 100))
        attempts = int(data.get("max_attempts", 10))

    except (TypeError, ValueError):
        return None, "Enter valid whole numbers."

    if low < 1 or high > MAX_NUMBER or low >= high:
        return None, (
            "Choose a valid range between 1 and 1 crore. "
            "Maximum must be greater than minimum."
        )

    if attempts not in ALLOWED_ATTEMPTS:
        return None, "Choose 10, 20, or 30 attempts."

    return (low, high, attempts), None


def api_error(message, code=400):
    return jsonify(ok=False, error=message), code


# ================= HOME PAGE =================

@app.get("/")
def home():
    return render_template(
        "index.html",
        page="home",
        room_code="",
        game_id=""
    )


# ================= COMPUTER MODE =================

@app.post("/api/computer/start")
def computer_start():
    data = request.get_json(silent=True) or {}

    settings, problem = read_settings(data)

    if problem:
        return api_error(problem)

    low, high, attempts = settings

    game_id = secrets.token_urlsafe(12)
    secret = secrets.randbelow(high - low + 1) + low

    db = get_db()

    db.execute("""
        INSERT INTO computer_games
        (game_id, owner_key, secret_number,
         min_number, max_number, max_attempts)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (
        game_id, user_key(), secret,
        low, high, attempts
    ))

    db.commit()

    return jsonify(
        ok=True,
        url=url_for("computer_page", game_id=game_id)
    )


@app.get("/computer/<game_id>")
def computer_page(game_id):
    db = get_db()

    game = db.execute("""
        SELECT game_id FROM computer_games
        WHERE game_id=? AND owner_key=?
    """, (game_id, user_key())).fetchone()

    if not game:
        return redirect(url_for("home"))

    return render_template(
        "index.html",
        page="computer",
        room_code="",
        game_id=game_id
    )


@app.get("/api/computer/<game_id>/state")
def computer_state(game_id):
    db = get_db()

    game = db.execute("""
        SELECT * FROM computer_games
        WHERE game_id=? AND owner_key=?
    """, (game_id, user_key())).fetchone()

    if not game:
        return api_error("Game not found.", 404)

    return jsonify(
        ok=True,
        min_number=game["min_number"],
        max_number=game["max_number"],
        max_attempts=game["max_attempts"],
        attempts_used=game["attempts_used"],
        attempts_left=max(
            0, game["max_attempts"] - game["attempts_used"]
        ),
        status=game["status"],
        secret_number=(
            game["secret_number"]
            if game["status"] != "playing" else None
        )
    )


@app.post("/api/computer/<game_id>/guess")
def computer_guess(game_id):
    data = request.get_json(silent=True) or {}

    try:
        guess = int(data.get("guess"))
    except (TypeError, ValueError):
        return api_error("Please enter a whole number.")

    db = get_db()
    db.execute("BEGIN IMMEDIATE")

    game = db.execute("""
        SELECT * FROM computer_games
        WHERE game_id=? AND owner_key=?
    """, (game_id, user_key())).fetchone()

    if not game:
        db.rollback()
        return api_error("Game not found.", 404)

    if game["status"] != "playing":
        db.rollback()
        return api_error("Game already finished.", 409)

    if not game["min_number"] <= guess <= game["max_number"]:
        db.rollback()
        return api_error("Enter a number within the range.")

    used = game["attempts_used"] + 1

    if guess == game["secret_number"]:
        status = "won"
        hint = "correct"
        message = "Amazing! You found the secret number."

    else:
        hint = (
            "too_low"
            if guess < game["secret_number"]
            else "too_high"
        )

        status = (
            "lost" if used >= game["max_attempts"]
            else "playing"
        )

        message = (
            "Go higher!" if hint == "too_low"
            else "Go lower!"
        )

    db.execute("""
        UPDATE computer_games
        SET attempts_used=?, status=?
        WHERE game_id=?
    """, (used, status, game_id))

    db.commit()

    return jsonify(
        ok=True,
        hint=hint,
        message=message,
        status=status,
        attempts_used=used,
        attempts_left=max(0, game["max_attempts"] - used),
        secret_number=(
            game["secret_number"]
            if status != "playing" else None
        )
    )


# ================= FRIENDS MODE =================

ROOM_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def new_room_code(db):
    for _ in range(30):
        code = "".join(
            secrets.choice(ROOM_ALPHABET)
            for _ in range(6)
        )

        exists = db.execute(
            "SELECT 1 FROM rooms WHERE room_code=?",
            (code,)
        ).fetchone()

        if not exists:
            return code

    raise RuntimeError("Could not create a room.")


@app.post("/api/rooms")
def create_room():
    data = request.get_json(silent=True) or {}

    settings, problem = read_settings(data)

    if problem:
        return api_error(problem)

    low, high, attempts = settings

    name = clean_name(data.get("player_name"), "Player 1")
    key = user_key()
    db = get_db()

    code = new_room_code(db)
    secret = secrets.randbelow(high - low + 1) + low

    db.execute("""
        INSERT INTO rooms
        (room_code, secret_number, min_number,
         max_number, max_attempts)
        VALUES (?, ?, ?, ?, ?)
    """, (code, secret, low, high, attempts))

    db.execute("""
        INSERT INTO room_players
        (room_code, player_key, player_name)
        VALUES (?, ?, ?)
    """, (code, key, name))

    db.commit()

    return jsonify(
        ok=True,
        url=url_for("room_page", code=code),
        room_code=code
    )


@app.get("/room/<code>")
def room_page(code):
    db = get_db()

    room = db.execute("""
        SELECT room_code FROM rooms WHERE room_code=?
    """, (code.upper(),)).fetchone()

    if not room:
        return render_template(
            "index.html",
            page="not_found",
            room_code=code.upper(),
            game_id=""
        ), 404

    return render_template(
        "index.html",
        page="room",
        room_code=code.upper(),
        game_id=""
    )


@app.post("/api/rooms/<code>/join")
def join_room(code):
    code = code.upper()
    data = request.get_json(silent=True) or {}

    name = clean_name(data.get("player_name"), "Player 2")
    key = user_key()
    db = get_db()

    db.execute("BEGIN IMMEDIATE")

    room = db.execute("""
        SELECT * FROM rooms WHERE room_code=?
    """, (code,)).fetchone()

    if not room:
        db.rollback()
        return api_error("Room does not exist.", 404)

    already = db.execute("""
        SELECT 1 FROM room_players
        WHERE room_code=? AND player_key=?
    """, (code, key)).fetchone()

    if already:
        db.commit()
        return jsonify(ok=True)

    if room["status"] != "waiting":
        db.rollback()
        return api_error("This game has already started.", 409)

    count = db.execute("""
        SELECT COUNT(*) AS n FROM room_players
        WHERE room_code=?
    """, (code,)).fetchone()["n"]

    if count >= 2:
        db.rollback()
        return api_error("Room is full.", 409)

    db.execute("""
        INSERT INTO room_players
        (room_code, player_key, player_name)
        VALUES (?, ?, ?)
    """, (code, key, name))

    db.execute("""
        UPDATE rooms SET status='playing'
        WHERE room_code=?
    """, (code,))

    db.commit()

    return jsonify(ok=True)


# ================= ROOM STATUS =================

@app.get("/api/rooms/<code>/state")
def room_state(code):
    code = code.upper()
    db = get_db()

    room = db.execute("""
        SELECT * FROM rooms WHERE room_code=?
    """, (code,)).fetchone()

    if not room:
        return api_error("Room not found.", 404)

    key = session.get("player_key")

    me = db.execute("""
        SELECT * FROM room_players
        WHERE room_code=? AND player_key=?
    """, (code, key)).fetchone() if key else None

    players = db.execute("""
        SELECT player_name, attempts_used, status
        FROM room_players
        WHERE room_code=? ORDER BY id
    """, (code,)).fetchall()

    result = {
        "ok": True,
        "joined": me is not None,
        "room_code": code,
        "room_status": room["status"],
        "min_number": room["min_number"],
        "max_number": room["max_number"],
        "max_attempts": room["max_attempts"],
        "players": [
            {
                "name": p["player_name"],
                "attempts_used": p["attempts_used"],
                "attempts_left": max(
                    0, room["max_attempts"] - p["attempts_used"]
                ),
                "status": p["status"]
            }
            for p in players
        ]
    }

    if me:
        guesses = db.execute("""
            SELECT guess_number, hint FROM room_guesses
            WHERE room_code=? AND player_key=?
            ORDER BY id DESC
        """, (code, key)).fetchall()

        result.update(
            my_name=me["player_name"],
            my_status=me["status"],
            my_attempts_used=me["attempts_used"],
            my_attempts_left=max(
                0, room["max_attempts"] - me["attempts_used"]
            ),
            my_guesses=[
                {
                    "guess": item["guess_number"],
                    "hint": item["hint"]
                }
                for item in guesses
            ]
        )

    if room["status"] in {"won", "lost"}:
        result.update(
            secret_number=room["secret_number"],
            winner_name=room["winner_name"],
            is_winner=bool(
                me and room["winner_key"] == key
            )
        )

    return jsonify(result)


# ================= FRIENDS GUESS =================

@app.post("/api/rooms/<code>/guess")
def room_guess(code):
    data = request.get_json(silent=True) or {}

    try:
        guess = int(data.get("guess"))
    except (TypeError, ValueError):
        return api_error("Please enter a whole number.")

    code = code.upper()
    key = session.get("player_key")

    if not key:
        return api_error("Join the room first.", 403)

    db = get_db()
    db.execute("BEGIN IMMEDIATE")

    room = db.execute("""
        SELECT * FROM rooms WHERE room_code=?
    """, (code,)).fetchone()

    player = db.execute("""
        SELECT * FROM room_players
        WHERE room_code=? AND player_key=?
    """, (code, key)).fetchone()

    if not room or not player:
        db.rollback()
        return api_error("Join this room first.", 403)

    if room["status"] != "playing":
        db.rollback()
        return api_error("Game is not active.", 409)

    if player["status"] != "playing":
        db.rollback()
        return api_error("No attempts left.", 409)

    if not room["min_number"] <= guess <= room["max_number"]:
        db.rollback()
        return api_error("Enter a number within the range.")

    used = player["attempts_used"] + 1

    if guess == room["secret_number"]:
        hint = "correct"
        player_status = "won"
        message = "You guessed it first! You win!"

        db.execute("""
            UPDATE rooms
            SET status='won', winner_key=?, winner_name=?
            WHERE room_code=?
        """, (key, player["player_name"], code))

    else:
        hint = (
            "too_low"
            if guess < room["secret_number"]
            else "too_high"
        )

        player_status = (
            "out" if used >= room["max_attempts"]
            else "playing"
        )

        message = (
            "Go higher!" if hint == "too_low"
            else "Go lower!"
        )

    db.execute("""
        UPDATE room_players
        SET attempts_used=?, status=?
        WHERE room_code=? AND player_key=?
    """, (used, player_status, code, key))

    db.execute("""
        INSERT INTO room_guesses
        (room_code, player_key, guess_number, hint)
        VALUES (?, ?, ?, ?)
    """, (code, key, guess, hint))

    still_playing = db.execute("""
        SELECT COUNT(*) AS n FROM room_players
        WHERE room_code=? AND status='playing'
    """, (code,)).fetchone()["n"]

    if player_status != "won" and still_playing == 0:
        db.execute("""
            UPDATE rooms SET status='lost'
            WHERE room_code=?
        """, (code,))

    db.commit()

    return jsonify(
        ok=True,
        hint=hint,
        message=message,
        attempts_used=used,
        attempts_left=max(0, room["max_attempts"] - used),
        player_status=player_status
    )


# ================= RUN APPLICATION =================

if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=5000,
        debug=False
    )
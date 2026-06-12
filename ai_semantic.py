import os
import sqlite3
import json
from pathlib import Path
from typing import Optional, Sequence

import numpy as np
from fastembed import TextEmbedding
from sklearn.metrics.pairwise import cosine_similarity

DB_PATH = Path(__file__).parent / "songs.db"
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

MYSQL_ENABLED = False
MYSQL_CONFIG = {}
mysql_connector = None

DB_HOST = os.getenv("DB_HOST", "")
DB_PORT = int(os.getenv("DB_PORT", "3306")) if os.getenv("DB_PORT") else 3306
DB_USER = os.getenv("DB_USER", "")
DB_PASSWORD = os.getenv("DB_PASSWORD", "")
DB_NAME = os.getenv("DB_NAME", "")
DB_URL = os.getenv("DATABASE_URL", "")

if DB_HOST and DB_USER and DB_NAME:
    try:
        import mysql.connector as mysql_connector_module

        mysql_connector_module.connect(
            host=DB_HOST,
            port=DB_PORT,
            user=DB_USER,
            password=DB_PASSWORD,
            database=DB_NAME,
            charset="utf8mb4",
            use_unicode=True,
        ).close()

        MYSQL_ENABLED = True
        MYSQL_CONFIG = {
            "host": DB_HOST,
            "port": DB_PORT,
            "user": DB_USER,
            "password": DB_PASSWORD,
            "database": DB_NAME,
            "charset": "utf8mb4",
            "use_unicode": True,
        }
        mysql_connector = mysql_connector_module
        print("[AI] ai_semantic loaded")
        print("[DB] Using MariaDB/MySQL backend")
    except Exception as exc:
        print("[AI] ai_semantic loaded")
        print(f"[DB] MariaDB/MySQL unavailable: {exc}, falling back to SQLite")

elif DB_URL:
    try:
        import mysql.connector as mysql_connector_module
        from urllib.parse import urlparse

        parsed = urlparse(DB_URL)
        if parsed.scheme.startswith("mysql") or parsed.scheme.startswith("mariadb"):
            mysql_connector_module.connect(
                host=parsed.hostname,
                port=parsed.port or 3306,
                user=parsed.username,
                password=parsed.password,
                database=parsed.path.lstrip("/"),
                charset="utf8mb4",
                use_unicode=True,
            ).close()
            MYSQL_ENABLED = True
            MYSQL_CONFIG = {
                "host": parsed.hostname,
                "port": parsed.port or 3306,
                "user": parsed.username,
                "password": parsed.password,
                "database": parsed.path.lstrip("/"),
                "charset": "utf8mb4",
                "use_unicode": True,
            }
            mysql_connector = mysql_connector_module
            print("[DB] Using MariaDB/MySQL backend from DATABASE_URL")
    except Exception as exc:
        print(f"[DB] MariaDB/MySQL unavailable from DATABASE_URL: {exc}, falling back to SQLite")

print("[AI] ai_semantic loaded")
embedding_model = TextEmbedding()


def get_connection():
    if MYSQL_ENABLED and mysql_connector is not None:
        return mysql_connector.connect(**MYSQL_CONFIG)

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def execute(query: str, params=None, fetch=False, one=False, many=False, commit=False):
    params = params or ()
    conn = get_connection()
    cursor = conn.cursor(dictionary=MYSQL_ENABLED) if MYSQL_ENABLED and hasattr(conn, "cursor") else conn.cursor()

    if many:
        cursor.executemany(query, params)
    else:
        cursor.execute(query, params)

    results = None
    if fetch:
        results = cursor.fetchone() if one else cursor.fetchall()

    if commit:
        conn.commit()

    cursor.close()
    conn.close()
    return results


def init_db(songs_dir: Optional[Path] = None):
    if MYSQL_ENABLED:
        execute(
            """
            CREATE TABLE IF NOT EXISTS songs (
                id INT AUTO_INCREMENT PRIMARY KEY,
                title VARCHAR(512) NOT NULL,
                artist VARCHAR(255) NOT NULL DEFAULT '',
                tags TEXT,
                embedding LONGTEXT,
                UNIQUE KEY uq_songs_title_artist (title, artist)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
            """,
            commit=True,
        )
        execute(
            """
            CREATE TABLE IF NOT EXISTS playlists (
                id INT AUTO_INCREMENT PRIMARY KEY,
                name VARCHAR(255) NOT NULL UNIQUE
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
            """,
            commit=True,
        )
        execute(
            """
            CREATE TABLE IF NOT EXISTS playlist_items (
                id INT AUTO_INCREMENT PRIMARY KEY,
                playlist_id INT NOT NULL,
                position INT NOT NULL,
                title VARCHAR(512) NOT NULL,
                INDEX idx_playlist_items_playlist_id (playlist_id),
                FOREIGN KEY(playlist_id) REFERENCES playlists(id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
            """,
            commit=True,
        )
    else:
        execute(
            """
            CREATE TABLE IF NOT EXISTS songs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                artist TEXT,
                tags TEXT,
                embedding TEXT,
                UNIQUE(title, artist)
            )
            """,
            commit=True,
        )
        execute(
            """
            CREATE TABLE IF NOT EXISTS playlists (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE
            )
            """,
            commit=True,
        )
        execute(
            """
            CREATE TABLE IF NOT EXISTS playlist_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                playlist_id INTEGER NOT NULL,
                position INTEGER NOT NULL,
                title TEXT NOT NULL,
                FOREIGN KEY(playlist_id) REFERENCES playlists(id)
            )
            """,
            commit=True,
        )
        execute(
            "CREATE INDEX IF NOT EXISTS idx_playlist_items_playlist_id ON playlist_items(playlist_id)",
            commit=True,
        )

    if songs_dir is not None:
        migrate_text_playlists(songs_dir)


def json_dumps(value):
    return json.dumps(value, ensure_ascii=False)


def json_loads(value):
    return json.loads(value) if value else []


def create_embedding(text: str):
    vec = list(embedding_model.embed([text]))[0]
    return np.array(vec)


def add_song(title: str, artist: str = "", tags=None):
    print("[AI] add_song called")
    tags = tags or []

    semantic_text = f"""
    {title}
    {artist}
    {' '.join(tags)}
    """

    embedding = create_embedding(semantic_text)
    embedding_json = json_dumps(embedding.tolist())
    tags_json = json_dumps(tags)

    insert_query = (
        "INSERT INTO songs (title, artist, tags, embedding) VALUES (%s, %s, %s, %s)"
        " ON DUPLICATE KEY UPDATE tags = VALUES(tags), embedding = VALUES(embedding)"
        if MYSQL_ENABLED
        else "INSERT OR REPLACE INTO songs (title, artist, tags, embedding) VALUES (?, ?, ?, ?)"
    )

    execute(insert_query, (title, artist, tags_json, embedding_json), commit=True)

    print(f"[AI] Added: {title}")


def list_playlists():
    rows = execute(
        "SELECT name FROM playlists ORDER BY name",
        fetch=True,
    )
    return [row["name"] for row in rows or []]


def load_playlist(name: str):
    playlist = execute(
        "SELECT id FROM playlists WHERE name = %s" if MYSQL_ENABLED else "SELECT id FROM playlists WHERE name = ?",
        (name,),
        fetch=True,
        one=True,
    )
    if not playlist:
        return []

    rows = execute(
        "SELECT title FROM playlist_items WHERE playlist_id = %s ORDER BY position" if MYSQL_ENABLED else "SELECT title FROM playlist_items WHERE playlist_id = ? ORDER BY position",
        (playlist["id"],),
        fetch=True,
    )
    return [row["title"] for row in rows or []]


def save_playlist(name: str, titles: Sequence[str]):
    insert_playlist = (
        "INSERT IGNORE INTO playlists (name) VALUES (%s)"
        if MYSQL_ENABLED
        else "INSERT OR IGNORE INTO playlists (name) VALUES (?)"
    )
    execute(insert_playlist, (name,), commit=True)

    playlist = execute(
        "SELECT id FROM playlists WHERE name = %s" if MYSQL_ENABLED else "SELECT id FROM playlists WHERE name = ?",
        (name,),
        fetch=True,
        one=True,
    )
    playlist_id = playlist["id"]

    execute(
        "DELETE FROM playlist_items WHERE playlist_id = %s" if MYSQL_ENABLED else "DELETE FROM playlist_items WHERE playlist_id = ?",
        (playlist_id,),
        commit=True,
    )

    insert_items = (
        "INSERT INTO playlist_items (playlist_id, position, title) VALUES (%s, %s, %s)"
        if MYSQL_ENABLED
        else "INSERT INTO playlist_items (playlist_id, position, title) VALUES (?, ?, ?)"
    )
    execute(insert_items, [(playlist_id, index, title) for index, title in enumerate(titles)], many=True, commit=True)


def migrate_text_playlists(songs_dir: Path):
    if not songs_dir.exists():
        return

    if list_playlists():
        return

    for file_path in sorted(songs_dir.glob("*.txt")):
        lines = file_path.read_text(encoding="utf-8").splitlines()
        titles = [line.strip() for line in lines if line.strip()]
        if titles:
            save_playlist(file_path.name, titles)


def semantic_search(query: str, limit: int = 5):
    rows = execute(
        "SELECT title, artist, tags, embedding FROM songs",
        fetch=True,
    )

    if not rows:
        return []

    query_embedding = create_embedding(query)
    scores = []

    for row in rows:
        embedding = np.array(json_loads(row["embedding"]))
        song_embedding = embedding.reshape(1, -1)
        similarity = cosine_similarity(
            query_embedding.reshape(1, -1),
            song_embedding,
        )[0][0]

        scores.append((similarity, {
            "title": row["title"],
            "artist": row["artist"],
            "tags": json_loads(row["tags"]),
        }))

    scores.sort(key=lambda x: x[0], reverse=True)
    return [item[1] for item in scores[:limit]]

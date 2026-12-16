import sqlite3
import os
import math
import json
import time
import uuid
import re
import threading
from html_sanitizer import sanitize_html

# A request that fails between its first write and its commit used to leave that connection (and SQLite's single write
# lock) open, so every later write failed with "database is locked". The server turns tracking on for each request
# thread and closes whatever is still open when the request ends.
_thread_state = threading.local()

def track_connections():
    _thread_state.conns = []

def release_connections():
    conns = getattr(_thread_state, "conns", None)
    _thread_state.conns = None
    for c in conns or []:
        try:
            c.close()  # closing rolls back anything uncommitted
        except Exception:
            pass

def _resolve_db_path():
    env_path = os.environ.get("READER_DB_PATH")
    if env_path:
        return env_path
    if os.path.isdir("/data") and os.access("/data", os.W_OK):
        return "/data/reader.db"
    return os.path.join(os.path.dirname(__file__), "reader.db")

def get_db():
    conn = sqlite3.connect(_resolve_db_path(), timeout=30.0)
    tracked = getattr(_thread_state, "conns", None)
    if tracked is not None:
        tracked.append(conn)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 30000")
        conn.execute("PRAGMA cache_size = -2000")
        conn.execute("PRAGMA temp_store = FILE")
        conn.execute("PRAGMA mmap_size = 0")
    except Exception:
        pass
    return conn

def init_db():
    conn = get_db()
    cursor = conn.cursor()
    
    # Users / Sync Profiles
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY,
        sync_key TEXT UNIQUE NOT NULL,
        display_name TEXT,
        demo_seeded INTEGER DEFAULT 0,
        created_at REAL NOT NULL,
        last_active REAL NOT NULL
    )
    """)
    try:
        cursor.execute("ALTER TABLE users ADD COLUMN demo_seeded INTEGER DEFAULT 0")
    except Exception:
        pass
    
    # Devices (for "Remember This Device" on iOS / Web)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS devices (
        device_token TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        device_name TEXT NOT NULL,
        user_agent TEXT,
        is_remembered INTEGER DEFAULT 1,
        created_at REAL NOT NULL,
        last_seen REAL NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    )
    """)
    
    # Novels (Can contain single file or multiple volume files)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS novels (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        author TEXT DEFAULT 'Unknown Author',
        description TEXT DEFAULT '',
        cover_data TEXT, -- Base64 data URL or path
        user_id TEXT NOT NULL,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    )
    """)
    
    # Volumes (Each volume represents an individual .epub file in a multi-file novel)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS volumes (
        id TEXT PRIMARY KEY,
        novel_id TEXT NOT NULL,
        volume_number INTEGER NOT NULL,
        title TEXT NOT NULL,
        file_name TEXT NOT NULL,
        total_chapters INTEGER DEFAULT 0,
        created_at REAL NOT NULL,
        FOREIGN KEY (novel_id) REFERENCES novels(id) ON DELETE CASCADE
    )
    """)
    
    # Chapters
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS chapters (
        id TEXT PRIMARY KEY,
        novel_id TEXT NOT NULL,
        volume_id TEXT NOT NULL,
        chapter_index INTEGER NOT NULL, -- index within volume
        global_index INTEGER NOT NULL,  -- continuous index across all volumes
        title TEXT NOT NULL,
        content_html TEXT NOT NULL,
        word_count INTEGER DEFAULT 0,
        FOREIGN KEY (novel_id) REFERENCES novels(id) ON DELETE CASCADE,
        FOREIGN KEY (volume_id) REFERENCES volumes(id) ON DELETE CASCADE
    )
    """)
    
    # Reading Progress (saved exact paragraph, chapter, volume, percentage)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS reading_progress (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        novel_id TEXT NOT NULL,
        volume_id TEXT NOT NULL,
        chapter_id TEXT NOT NULL,
        paragraph_index INTEGER DEFAULT 0,
        scroll_percent REAL DEFAULT 0.0,
        updated_at REAL NOT NULL,
        UNIQUE(user_id, novel_id),
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
        FOREIGN KEY (novel_id) REFERENCES novels(id) ON DELETE CASCADE
    )
    """)
    
    # User Settings / Preferences (theme, font, auto-scroll, TTS voice)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS user_settings (
        user_id TEXT PRIMARY KEY,
        theme TEXT DEFAULT 'monochrome-dark',
        font_family TEXT DEFAULT 'times',
        font_size INTEGER DEFAULT 19,
        line_height REAL DEFAULT 1.85,
        content_width TEXT DEFAULT 'normal',
        auto_scroll_speed INTEGER DEFAULT 35,
        tts_voice TEXT DEFAULT 'en-US-BrianNeural',
        tts_rate REAL DEFAULT 1.0,
        tts_pitch REAL DEFAULT 1.0,
        library_view_mode TEXT DEFAULT 'tile',
        library_sort_by TEXT DEFAULT 'last_read',
        updated_at REAL NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    )
    """)
    
    # Safe migrations for existing databases
    for col, col_type, default_val in [
        ("library_view_mode", "TEXT", "'tile'"),
        ("library_sort_by", "TEXT", "'last_read'"),
        ("extra_json", "TEXT", "'{}'")
    ]:
        try:
            cursor.execute(f"ALTER TABLE user_settings ADD COLUMN {col} {col_type} DEFAULT {default_val}")
        except sqlite3.OperationalError:
            pass

    # Lets the server drop a stale save that arrives after a newer one from the same device
    for col, col_type in [("client_id", "TEXT"), ("client_ts", "REAL")]:
        try:
            cursor.execute(f"ALTER TABLE reading_progress ADD COLUMN {col} {col_type}")
        except sqlite3.OperationalError:
            pass

    conn.commit()
    conn.close()

# Helper Functions
def get_or_create_user(sync_key: str, display_name: str = None, requested_user_id: str = None):
    import hashlib
    conn = get_db()
    cur = conn.cursor()
    sync_key = (sync_key or "").strip().upper()
    if is_placeholder_key(sync_key):
        sync_key = ""  # a placeholder key proves nothing: it is not a key anybody was given
    now = time.time()

    # 1. If sync_key is provided and already exists in users table, return its user_id
    if sync_key:
        cur.execute("SELECT * FROM users WHERE sync_key = ?", (sync_key,))
        row = cur.fetchone()
        if row:
            cur.execute("UPDATE users SET last_active = ? WHERE id = ?", (now, row["id"]))
            conn.commit()
            conn.close()
            return row["id"]

    # 2. Derive deterministic user_id from sync_key if available. This is also how an unclaimed account (made on the
    # fly after a restart) gets its real key back: only the key its id was derived from can take it (step 3), so
    # knowing someone's user id is not enough to claim their account.
    if sync_key:
        det_hash = hashlib.sha256(sync_key.encode("utf-8")).hexdigest()[:12]
        det_user_id = f"usr_{det_hash}"
    elif requested_user_id and requested_user_id.startswith("usr_"):
        det_user_id = requested_user_id
    else:
        import secrets
        det_user_id = f"usr_{secrets.token_hex(6)}"

    # 3. Check if det_user_id exists
    cur.execute("SELECT * FROM users WHERE id = ?", (det_user_id,))
    id_row = cur.fetchone()
    if id_row:
        if sync_key and id_row["sync_key"] != sync_key:
            if is_placeholder_key(id_row["sync_key"]):
                # claiming an unclaimed account: no device linked before the real key proved it may stay linked
                cur.execute("DELETE FROM devices WHERE user_id = ?", (det_user_id,))
            cur.execute("UPDATE users SET sync_key = ?, last_active = ? WHERE id = ?", (sync_key, now, det_user_id))
        else:
            cur.execute("UPDATE users SET last_active = ? WHERE id = ?", (now, det_user_id))
        conn.commit()
        conn.close()
        return det_user_id

    # 4. Insert new user row
    final_sync_key = sync_key or f"READER-{uuid.uuid4().hex[:12].upper()}"
    cur.execute(
        "INSERT OR IGNORE INTO users (id, sync_key, display_name, created_at, last_active) VALUES (?, ?, ?, ?, ?)",
        (det_user_id, final_sync_key, display_name or f"Reader_{final_sync_key[:6]}", now, now)
    )
    cur.execute(
        "INSERT OR IGNORE INTO user_settings (user_id, updated_at) VALUES (?, 0)",
        (det_user_id,)
    )
    conn.commit()
    conn.close()
    return det_user_id

# An account row made on the fly (a read or save for an id the server did not know, e.g. right after a restart wiped
# the database) gets a placeholder key nobody holds. It stays open like a missing account until the sync key its id
# was derived from (usr_ + hash of the key) claims it, so a phone touching the server first can no longer lock the
# owner and the keeper out, and knowing the id alone never claims it.
UNCLAIMED_PREFIX = "UNCLAIMED-"

def is_placeholder_key(key) -> bool:
    return isinstance(key, str) and key.strip().upper().startswith(UNCLAIMED_PREFIX)

def ensure_user_exists(user_id: str, sync_key: str = None):
    """Guarantees a valid user row exists to prevent any FOREIGN KEY failures."""
    if not user_id:
        return
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT id FROM users WHERE id = ?", (user_id,))
    if not cur.fetchone():
        now = time.time()
        key = sync_key
        if key:
            cur.execute("SELECT id FROM users WHERE sync_key = ?", (key,))
            if cur.fetchone():
                key = None
        if not key:
            key = f"{UNCLAIMED_PREFIX}{uuid.uuid4().hex[:12].upper()}"
        cur.execute("""
            INSERT OR IGNORE INTO users (id, sync_key, display_name, demo_seeded, created_at, last_active)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (user_id, key, "Reader", 1, now, now))
        cur.execute("""
            INSERT OR IGNORE INTO user_settings (user_id, updated_at)
            VALUES (?, 0)
        """, (user_id,))
        conn.commit()
    conn.close()

def register_device(user_id: str, device_token: str, device_name: str, user_agent: str, remember: bool = True):
    conn = get_db()
    cur = conn.cursor()
    now = time.time()
    cur.execute("""
        INSERT INTO devices (device_token, user_id, device_name, user_agent, is_remembered, created_at, last_seen)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(device_token) DO UPDATE SET
            user_id = excluded.user_id,
            device_name = excluded.device_name,
            user_agent = excluded.user_agent,
            is_remembered = excluded.is_remembered,
            last_seen = excluded.last_seen
    """, (device_token, user_id, device_name, user_agent, 1 if remember else 0, now, now))
    conn.commit()
    conn.close()

def get_user_by_device(device_token: str):
    conn = get_db()
    cur = conn.cursor()
    cur.execute("""
        SELECT u.*, d.device_name, d.is_remembered
        FROM devices d
        JOIN users u ON d.user_id = u.id
        WHERE d.device_token = ? AND d.is_remembered = 1
    """, (device_token,))
    row = cur.fetchone()
    if row:
        cur.execute("UPDATE devices SET last_seen = ? WHERE device_token = ?", (time.time(), device_token))
        conn.commit()
    conn.close()
    return dict(row) if row else None

def user_exists(user_id: str) -> bool:
    if not user_id:
        return False
    conn = get_db()
    try:
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM users WHERE id = ?", (user_id,))
        return cur.fetchone() is not None
    finally:
        conn.close()

def is_unclaimed(user_id: str) -> bool:
    """True for an account row made on the fly that no real sync key has claimed yet."""
    if not user_id:
        return False
    conn = get_db()
    try:
        cur = conn.cursor()
        cur.execute("SELECT sync_key FROM users WHERE id = ?", (user_id,))
        row = cur.fetchone()
    finally:
        conn.close()
    return bool(row and str(row["sync_key"] or "").startswith(UNCLAIMED_PREFIX))

def device_belongs_to_user(device_token: str, user_id: str) -> bool:
    if not device_token or not user_id:
        return False
    conn = get_db()
    try:
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM devices WHERE device_token = ? AND user_id = ?", (device_token, user_id))
        return cur.fetchone() is not None
    finally:
        conn.close()

def sync_key_matches(user_id: str, sync_key: str) -> bool:
    import hmac
    if not user_id or not sync_key:
        return False
    conn = get_db()
    try:
        cur = conn.cursor()
        cur.execute("SELECT sync_key FROM users WHERE id = ?", (user_id,))
        row = cur.fetchone()
    finally:
        conn.close()
    if is_placeholder_key(sync_key):
        return False
    return bool(row and row["sync_key"] and hmac.compare_digest(row["sync_key"], sync_key.strip().upper()))

def account_id_for_sync_key(sync_key: str):
    """The account this sync key already belongs to, or None. Never creates one."""
    if not sync_key or not isinstance(sync_key, str):
        return None
    key = sync_key.strip().upper()
    if not key or key in ("OFFLINE", "DEFAULT_READER") or is_placeholder_key(key):
        return None
    conn = get_db()
    try:
        cur = conn.cursor()
        cur.execute("SELECT id FROM users WHERE sync_key = ?", (key,))
        row = cur.fetchone()
    finally:
        conn.close()
    return row["id"] if row else None

def get_user_devices(user_id: str):
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT device_token, device_name, user_agent, is_remembered, last_seen, created_at FROM devices WHERE user_id = ? ORDER BY last_seen DESC", (user_id,))
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows

def unlink_device(user_id: str, device_token: str):
    conn = get_db()
    cur = conn.cursor()
    cur.execute("DELETE FROM devices WHERE user_id = ? AND device_token = ?", (user_id, device_token))
    conn.commit()
    conn.close()

def export_backup_data(user_id: str, novel_id: str = None):
    conn = get_db()
    cur = conn.cursor()

    novels = []
    if user_id and novel_id:
        cur.execute("SELECT * FROM novels WHERE user_id = ? AND id = ?", (user_id, novel_id))
        novels = [dict(r) for r in cur.fetchall()]
    elif user_id:
        cur.execute("SELECT * FROM novels WHERE user_id = ?", (user_id,))
        novels = [dict(r) for r in cur.fetchall()]

    novel_ids = [n["id"] for n in novels]
    volumes = []
    chapters = []
    if novel_ids:
        placeholders = ",".join("?" for _ in novel_ids)
        cur.execute(f"SELECT * FROM volumes WHERE novel_id IN ({placeholders})", novel_ids)
        volumes = [dict(r) for r in cur.fetchall()]

        cur.execute(f"SELECT * FROM chapters WHERE novel_id IN ({placeholders})", novel_ids)
        chapters = [dict(r) for r in cur.fetchall()]

    progress = []
    if user_id:
        cur.execute("SELECT * FROM reading_progress WHERE user_id = ?", (user_id,))
        # A one-book backup carries only that book's position: the others point at novels the file does not hold,
        # and restoring them failed the whole restore on a foreign key.
        progress = [dict(r) for r in cur.fetchall() if not novel_id or r["novel_id"] in novel_ids]

    settings = {}
    sync_key = None
    if user_id:
        cur.execute("SELECT * FROM user_settings WHERE user_id = ?", (user_id,))
        settings_row = cur.fetchone()
        settings = dict(settings_row) if settings_row else {}

        cur.execute("SELECT sync_key FROM users WHERE id = ?", (user_id,))
        u_row = cur.fetchone()
        if u_row and not is_placeholder_key(u_row["sync_key"]):
            sync_key = u_row["sync_key"]  # an unclaimed account's placeholder is never handed out

    conn.close()
    return {
        "version": "1.0",
        "app": "byob",
        "exported_at": time.time(),
        "user_id": user_id,
        "sync_key": sync_key,
        "novels": novels,
        "volumes": volumes,
        "chapters": chapters,
        "progress": progress,
        "settings": settings
    }

def import_backup_data(data: dict, user_id: str, sync_key: str = None):
    import hashlib
    conn = get_db()
    cur = conn.cursor()
    now = time.time()

    owner_dict = data.get("owner") if isinstance(data.get("owner"), dict) else {}
    effective_sync_key = (sync_key or data.get("sync_key") or owner_dict.get("sync_key") or "").strip().upper()
    if is_placeholder_key(effective_sync_key):
        effective_sync_key = ""
    if effective_sync_key:
        cur.execute("SELECT id FROM users WHERE sync_key = ?", (effective_sync_key,))
        owner = cur.fetchone()
        if owner:
            # Reconcile user_id so books and progress restore directly to the owner of this sync key
            user_id = owner["id"]
        else:
            # The key's own account (usr_ + hash of the key). An unclaimed row made on the fly after a restart gets
            # its real key back here; any other unclaimed id is never claimed by a key it was not derived from.
            det_hash = hashlib.sha256(effective_sync_key.encode("utf-8")).hexdigest()[:12]
            det_user_id = f"usr_{det_hash}"
            user_id = det_user_id
            ensure_user_exists(user_id, sync_key=effective_sync_key)
            cur.execute("SELECT sync_key FROM users WHERE id = ?", (user_id,))
            prev = cur.fetchone()
            if prev and is_placeholder_key(prev["sync_key"]):
                cur.execute("DELETE FROM devices WHERE user_id = ?", (user_id,))  # see get_or_create_user step 3
            cur.execute("UPDATE users SET sync_key = ? WHERE id = ?", (effective_sync_key, user_id))
            conn.commit()
    else:
        ensure_user_exists(user_id)

    novels = data.get("novels", [])
    volumes = data.get("volumes", [])
    chapters = data.get("chapters", [])
    progress_list = data.get("progress", [])
    settings = data.get("settings", {})

    cur.execute("SELECT id, title FROM novels WHERE user_id = ?", (user_id,))
    existing_novels = {r["title"].strip().lower(): r["id"] for r in cur.fetchall()}
    user_has_real_books = any(not nid.startswith("nov_demo") and "chronicles of the aether" not in title.lower() for title, nid in existing_novels.items())

    # If user has real novels, remove any residual demo novel and refresh existing_novels
    if user_has_real_books:
        cur.execute("DELETE FROM novels WHERE user_id = ? AND (id LIKE 'nov_demo%' OR title LIKE '%Chronicles of the Aether%')", (user_id,))
        cur.execute("SELECT id, title FROM novels WHERE user_id = ?", (user_id,))
        existing_novels = {r["title"].strip().lower(): r["id"] for r in cur.fetchall()}
    cur.execute("UPDATE users SET demo_seeded = 1 WHERE id = ?", (user_id,))

    # Reading positions this account already has. Re-importing a novel replaces its row, and that cascades away its
    # saved position, so keep these to put back whenever they are newer than what the backup carries.
    cur.execute("SELECT * FROM reading_progress WHERE user_id = ?", (user_id,))
    existing_progress = {r["novel_id"]: dict(r) for r in cur.fetchall()}

    # Map old novel ID -> final novel ID for this user
    novel_id_remap = {}
    # Backup novels folded into a same-titled book the account already has. Their volumes and chapters are matched
    # to what is there instead of being inserted again, or every restore added another copy of the whole book.
    merged_into_existing = set()

    for n in novels:
        n_id = n.get("id", "")
        n_title = (n.get("title") or "").strip()
        # Do not inject demo novel if user already has real books
        if user_has_real_books and (n_id.startswith("nov_demo") or "chronicles of the aether" in n_title.lower()):
            continue
        # If novel with identical title already exists for this user, reuse existing novel ID
        if n_title.lower() in existing_novels and existing_novels[n_title.lower()] != n_id:
            novel_id_remap[n_id] = existing_novels[n_title.lower()]
            merged_into_existing.add(n_id)
            continue

        # Check if n_id is currently owned by another user in database
        target_nid = n_id
        cur.execute("SELECT user_id FROM novels WHERE id = ?", (n_id,))
        owner_row = cur.fetchone()
        if owner_row and owner_row["user_id"] != user_id:
            target_nid = f"nov_{uuid.uuid4().hex[:12]}"
            novel_id_remap[n_id] = target_nid
        else:
            novel_id_remap[n_id] = target_nid

        # Update in place. INSERT OR REPLACE deleted the old row first, and the cascade took every chapter, volume and
        # position with it: chapters added after the backup was made were lost by restoring it.
        cur.execute("""
            INSERT INTO novels (id, title, author, description, cover_data, user_id, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET title = excluded.title, author = excluded.author,
                description = excluded.description, cover_data = excluded.cover_data, user_id = excluded.user_id,
                created_at = excluded.created_at, updated_at = excluded.updated_at
        """, (target_nid, n_title, n.get("author", "Unknown"), n.get("description", ""), n.get("cover_data"), user_id, n.get("created_at", now), now))
        existing_novels[n_title.lower()] = target_nid

    final_novels = set(novel_id_remap.values())
    volume_id_remap = {}
    for v in volumes:
        orig_nid = v.get("novel_id")
        final_nid = novel_id_remap.get(orig_nid, orig_nid)
        v_id = v.get("id")
        if final_nid not in final_novels:
            continue  # its novel was skipped (demo book) or is not in this backup
        if orig_nid in merged_into_existing:
            cur.execute("SELECT id FROM volumes WHERE novel_id = ? AND volume_number = ? ORDER BY created_at LIMIT 1",
                        (final_nid, v.get("volume_number", 1)))
            same = cur.fetchone()
            if same:
                volume_id_remap[v_id] = same["id"]
                continue
        target_vid = v_id
        cur.execute("SELECT novel_id FROM volumes WHERE id = ?", (v_id,))
        v_row = cur.fetchone()
        if v_row and (v_row["novel_id"] != final_nid or orig_nid != final_nid):
            target_vid = f"vol_{uuid.uuid4().hex[:12]}"
        volume_id_remap[v_id] = target_vid

        cur.execute("""
            INSERT INTO volumes (id, novel_id, volume_number, title, file_name, total_chapters, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET novel_id = excluded.novel_id, volume_number = excluded.volume_number,
                title = excluded.title, file_name = excluded.file_name, total_chapters = excluded.total_chapters,
                created_at = excluded.created_at
        """, (target_vid, final_nid, v.get("volume_number", 1), v.get("title", ""), v.get("file_name", ""), v.get("total_chapters", 0), v.get("created_at", now)))

    chapter_id_remap = {}
    for c in chapters:
        orig_nid = c.get("novel_id")
        final_nid = novel_id_remap.get(orig_nid, orig_nid)
        orig_vid = c.get("volume_id")
        final_vid = volume_id_remap.get(orig_vid, orig_vid)
        c_id = c.get("id")
        if final_nid not in final_novels:
            continue  # its novel was not restored; inserting it would fail the whole restore
        if orig_vid and orig_vid not in volume_id_remap:
            cur.execute("SELECT 1 FROM volumes WHERE id = ? AND novel_id = ?", (orig_vid, final_nid))
            if not cur.fetchone():
                continue  # points at a volume that is neither in the backup nor on the server
        if orig_nid in merged_into_existing:
            cur.execute("SELECT id FROM chapters WHERE novel_id = ? AND global_index = ? AND title = ? LIMIT 1",
                        (final_nid, c.get("global_index", 1), c.get("title", "")))
            same = cur.fetchone()
            if same:
                chapter_id_remap[c_id] = same["id"]
                continue
        target_cid = c_id
        cur.execute("SELECT novel_id FROM chapters WHERE id = ?", (c_id,))
        c_row = cur.fetchone()
        if c_row and (c_row["novel_id"] != final_nid or orig_nid != final_nid):
            target_cid = f"ch_{uuid.uuid4().hex[:12]}"
        chapter_id_remap[c_id] = target_cid

        cur.execute("""
            INSERT INTO chapters (id, novel_id, volume_id, chapter_index, global_index, title, content_html, word_count)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET novel_id = excluded.novel_id, volume_id = excluded.volume_id,
                chapter_index = excluded.chapter_index, global_index = excluded.global_index, title = excluded.title,
                content_html = excluded.content_html, word_count = excluded.word_count
        """, (target_cid, final_nid, final_vid, c.get("chapter_index", 1), c.get("global_index", 1), c.get("title", ""), sanitize_html(c.get("content_html", "")), c.get("word_count", 0)))

    for p in progress_list:
        orig_nid = p.get("novel_id")
        final_nid = novel_id_remap.get(orig_nid, orig_nid)
        orig_vid = p.get("volume_id", "")
        final_vid = volume_id_remap.get(orig_vid, orig_vid)
        orig_cid = p.get("chapter_id", "")
        final_cid = chapter_id_remap.get(orig_cid, orig_cid)
        # A position for a novel this restore did not bring in and the account does not own would fail the foreign
        # key and abort the whole restore (one-book backups used to carry every book's position).
        cur.execute("SELECT 1 FROM novels WHERE id = ? AND user_id = ?", (final_nid, user_id))
        if not cur.fetchone():
            continue

        # Keep the time the position was really saved. Stamping it "now" made an old snapshot (after a free-tier
        # server reset) look newer than the reader's own place, and rolled the book back a chapter or two.
        try:
            saved_at = float(p.get("updated_at") or 0) or now
        except (TypeError, ValueError):
            saved_at = now
        saved_at = min(saved_at, now)
        # Never replace a position the server already has with an older one
        kept = existing_progress.get(final_nid)
        if kept and (kept["updated_at"] or 0) >= saved_at:
            continue
        cur.execute("""
            INSERT OR REPLACE INTO reading_progress (id, user_id, novel_id, volume_id, chapter_id, paragraph_index, scroll_percent, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, ((kept or {}).get("id") or p.get("id") or f"prog_{uuid.uuid4().hex[:12]}", user_id, final_nid, final_vid, final_cid, p.get("paragraph_index", 0), p.get("scroll_percent", 0.0), saved_at))
        existing_progress.pop(final_nid, None)

    # Put back any existing position the novel re-import wiped and the backup did not replace with something newer
    for nid, kept in existing_progress.items():
        cur.execute("SELECT 1 FROM novels WHERE id = ? AND user_id = ?", (nid, user_id))
        if not cur.fetchone():
            continue
        cur.execute("SELECT 1 FROM reading_progress WHERE user_id = ? AND novel_id = ?", (user_id, nid))
        if cur.fetchone():
            continue
        cur.execute("""
            INSERT OR REPLACE INTO reading_progress (id, user_id, novel_id, volume_id, chapter_id, paragraph_index, scroll_percent, updated_at, client_id, client_ts)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (kept["id"], user_id, nid, kept["volume_id"], kept["chapter_id"], kept["paragraph_index"], kept["scroll_percent"], kept["updated_at"], kept.get("client_id"), kept.get("client_ts")))

    # Settings keep the time they were really saved, and never replace newer ones the server already has (same rule
    # as reading positions above). Stamping a restored snapshot "now" (a phone's auto-restore after a free-tier
    # reset) rolled settings back and made every device's newer change lose to it.
    # A snapshot with no usable time (0, missing, not a number) counts as never set: it only fills an account whose
    # settings were never set either, and never replaces real ones.
    settings_at = 0.0
    if not isinstance(settings, dict):
        settings = None
    if settings:
        try:
            settings_at = float(settings.get("updated_at") or 0)
        except (TypeError, ValueError):
            settings_at = 0.0
        if not math.isfinite(settings_at) or settings_at <= 0:
            settings_at = 0.0
        settings_at = min(settings_at, now)
        cur.execute("SELECT updated_at FROM user_settings WHERE user_id = ?", (user_id,))
        have = cur.fetchone()
        have_at = (have["updated_at"] or 0) if have else 0
        if have_at > 0 and have_at >= settings_at:
            settings = None
    if settings:
        cur.execute("""
            INSERT OR REPLACE INTO user_settings (user_id, theme, font_family, font_size, line_height, content_width, auto_scroll_speed, tts_voice, tts_rate, tts_pitch, library_view_mode, library_sort_by, extra_json, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            user_id,
            settings.get("theme", "monochrome-dark"),
            settings.get("font_family", "times"),
            settings.get("font_size", 19),
            settings.get("line_height", 1.85),
            settings.get("content_width", "normal"),
            settings.get("auto_scroll_speed", 35),
            settings.get("tts_voice", "en-US-JennyNeural"),
            settings.get("tts_rate", 1.0),
            settings.get("tts_pitch", 0.0),
            settings.get("library_view_mode", "tile"),
            settings.get("library_sort_by", "last_read"),
            settings.get("extra_json") if isinstance(settings.get("extra_json"), str) else "{}",
            settings_at
        ))

    conn.commit()
    conn.close()
    return {
        "novels_restored": len(novels),
        "volumes_restored": len(volumes),
        "chapters_restored": len(chapters)
    }

COVER_DATA_RE = re.compile(r"^data:image/(?:png|jpe?g|gif|webp|avif|bmp|svg\+xml);base64,[A-Za-z0-9+/=]+$")
MAX_COVER_BYTES = 6 * 1024 * 1024

def sync_state(user_id: str):
    """Small summary of an account (no chapter text): lets devices and the keeper see what changed cheaply."""
    conn = get_db()
    cur = conn.cursor()
    cur.execute("""
        SELECT n.id, n.title, n.author, n.updated_at, n.created_at,
               (SELECT COUNT(*) FROM chapters c WHERE c.novel_id = n.id) AS chapter_count,
               (n.cover_data IS NOT NULL AND n.cover_data != '') AS has_cover
        FROM novels n WHERE n.user_id = ?
    """, (user_id,))
    novels = [dict(r) for r in cur.fetchall()]
    cur.execute("SELECT * FROM reading_progress WHERE user_id = ?", (user_id,))
    progress = [dict(r) for r in cur.fetchall()]
    cur.execute("SELECT * FROM user_settings WHERE user_id = ?", (user_id,))
    row = cur.fetchone()
    conn.close()
    return {"novels": novels, "progress": progress, "settings": dict(row) if row else {}}

def is_valid_cover_data(cover_data) -> bool:
    return isinstance(cover_data, str) and len(cover_data) <= MAX_COVER_BYTES and bool(COVER_DATA_RE.match(cover_data))

def update_novel_cover(novel_id: str, user_id: str, cover_data: str):
    if not is_valid_cover_data(cover_data):
        return False
    conn = get_db()
    try:
        cur = conn.cursor()
        now = time.time()
        # Only the owner (or an unowned legacy novel) may change a cover
        cur.execute(
            "UPDATE novels SET cover_data = ?, updated_at = ? WHERE id = ? AND (user_id = ? OR user_id IS NULL OR user_id = '' OR user_id = 'guest')",
            (cover_data, now, novel_id, user_id)
        )
        if cur.rowcount == 0:
            cur.execute("SELECT id FROM novels WHERE id = ?", (novel_id,))
            if not cur.fetchone():
                # The server lost this novel (ephemeral hosting reset); recreate the shell so the cover is not lost
                effective_uid = user_id or "guest"
                cur.execute(
                    "INSERT OR IGNORE INTO users (id, sync_key, display_name, created_at, last_active) VALUES (?, ?, ?, ?, ?)",
                    (effective_uid, f"BYOB-{effective_uid[:8].upper()}", effective_uid, now, now)
                )
                cur.execute(
                    "INSERT INTO novels (id, title, author, description, cover_data, user_id, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (novel_id, "Novel", "Unknown Author", "", cover_data, effective_uid, now, now)
                )
        conn.commit()
        cur.execute("SELECT cover_data FROM novels WHERE id = ? AND (user_id = ? OR user_id IS NULL OR user_id = '' OR user_id = 'guest')", (novel_id, user_id or "guest"))
        row = cur.fetchone()
        return bool(row and row[0] == cover_data)
    finally:
        conn.close()

def clean_novel_obfuscation(novel_id: str, user_id: str):
    """
    Cleans filter-dotted words across all chapters of a given novel.
    Returns the count of cleaned chapters.
    """
    import epub_parser
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT id FROM novels WHERE id = ? AND user_id = ?", (novel_id, user_id))
    if not cur.fetchone():
        conn.close()
        return {"error": "Novel not found or unauthorized", "cleaned_chapters": 0}

    cur.execute("SELECT id, content_html FROM chapters WHERE novel_id = ?", (novel_id,))
    rows = cur.fetchall()
    cleaned_count = 0
    now = time.time()
    for r in rows:
        ch_id = r["id"]
        raw_html = r["content_html"] or ""
        cleaned_html = epub_parser.deobfuscate_censored_words(raw_html)
        if cleaned_html != raw_html:
            plain = re.sub(r'<[^>]+>', ' ', cleaned_html)
            wc = len(plain.split())
            cur.execute("UPDATE chapters SET content_html = ?, word_count = ? WHERE id = ?", (cleaned_html, wc, ch_id))
            cleaned_count += 1

    cur.execute("UPDATE novels SET updated_at = ? WHERE id = ?", (now, novel_id))
    conn.commit()
    conn.close()
    return {"success": True, "cleaned_chapters": cleaned_count, "total_chapters": len(rows)}

def rechapter_novel(novel_id: str, user_id: str):
    """Fold page-split entries of an already imported novel into real chapters.

    Runs the same detection as import (chaptering.plan_merge) per volume. The
    first entry of each group keeps its id, the rest are removed, and saved
    reading positions on removed entries are moved to the merged chapter with
    their paragraph index shifted. Returns a remap {old_id: [new_id, offset]}
    so the app can move its local position too.
    """
    import chaptering
    conn = get_db()
    try:
        cur = conn.cursor()
        cur.execute("SELECT id FROM novels WHERE id = ? AND user_id = ?", (novel_id, user_id))
        if not cur.fetchone():
            return {"error": "Novel not found or unauthorized", "merged": 0}

        cur.execute("SELECT id FROM volumes WHERE novel_id = ? ORDER BY volume_number, created_at", (novel_id,))
        vol_ids = [r["id"] for r in cur.fetchall()]
        cur.execute("SELECT DISTINCT volume_id FROM chapters WHERE novel_id = ?", (novel_id,))
        for r in cur.fetchall():
            if r["volume_id"] not in vol_ids:
                vol_ids.append(r["volume_id"])

        total_before = 0
        remap = {}
        removed = []
        for vid in vol_ids:
            cur.execute(
                "SELECT id, title, content_html, word_count, chapter_index, global_index FROM chapters "
                "WHERE novel_id = ? AND volume_id = ? ORDER BY global_index, chapter_index",
                (novel_id, vid),
            )
            rows = [dict(r) for r in cur.fetchall()]
            total_before += len(rows)
            groups = chaptering.plan_merge(rows)
            if not groups:
                continue
            for g in groups:
                if len(g) < 2:
                    continue
                first = rows[g[0]]
                title = chaptering._chapter_label(first) or first.get("title") or ""
                merged, wc, offsets = chaptering.merge_group_html(rows, g, title)
                cur.execute(
                    "UPDATE chapters SET title = ?, content_html = ?, word_count = ? WHERE id = ?",
                    (title, sanitize_html(merged), wc, first["id"]),
                )
                for k, ci in enumerate(g):
                    remap[rows[ci]["id"]] = [first["id"], offsets[k]]
                    if k > 0:
                        removed.append(rows[ci]["id"])

        if not removed:
            return {"success": True, "merged": 0, "total_before": total_before,
                    "total_after": total_before, "remap": {}}

        # Move saved positions before the rows they point at are removed.
        cur.execute("SELECT id, chapter_id, paragraph_index FROM reading_progress WHERE novel_id = ?", (novel_id,))
        for p in cur.fetchall():
            hit = remap.get(p["chapter_id"])
            if hit and (hit[0] != p["chapter_id"] or hit[1]):
                cur.execute(
                    "UPDATE reading_progress SET chapter_id = ?, paragraph_index = ? WHERE id = ?",
                    (hit[0], int(p["paragraph_index"] or 0) + int(hit[1]), p["id"]),
                )
        cur.executemany("DELETE FROM chapters WHERE id = ?", [(cid,) for cid in removed])

        # Re-number so chapter_index (per volume) and global_index (whole book) have no gaps.
        gi = 0
        for vid in vol_ids:
            cur.execute(
                "SELECT id FROM chapters WHERE novel_id = ? AND volume_id = ? ORDER BY global_index, chapter_index",
                (novel_id, vid),
            )
            ids = [r["id"] for r in cur.fetchall()]
            for ci, cid in enumerate(ids, start=1):
                gi += 1
                cur.execute("UPDATE chapters SET chapter_index = ?, global_index = ? WHERE id = ?", (ci, gi, cid))
            cur.execute("UPDATE volumes SET total_chapters = ? WHERE id = ?", (len(ids), vid))

        cur.execute("UPDATE novels SET updated_at = ? WHERE id = ?", (time.time(), novel_id))
        conn.commit()
        return {"success": True, "merged": len(removed), "total_before": total_before,
                "total_after": gi, "remap": remap}
    finally:
        conn.close()

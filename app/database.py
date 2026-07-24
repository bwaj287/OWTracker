from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


BASE_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "owtracker.sqlite3"
DEBUG_MARKS_PATH = DATA_DIR / "debug_marks.jsonl"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def match_fingerprint(
    *,
    game_mode: str,
    team_size: int | None,
    players: list[dict[str, Any]],
) -> str:
    normalized_players: list[dict[str, Any]] = []
    for player in players:
        player_name = str(player.get("player_name", "")).strip().upper()
        if not player_name:
            continue
        normalized_players.append(
            {
                "team": str(player.get("team", "")).strip().lower(),
                "slot_index": int(player.get("slot_index") or 0),
                "player_name": player_name,
                "eliminations": player.get("eliminations"),
                "assists": player.get("assists"),
                "deaths": player.get("deaths"),
                "damage": player.get("damage"),
                "healing": player.get("healing"),
                "mitigation": player.get("mitigation"),
            }
        )

    normalized_players.sort(
        key=lambda player: (
            0 if player["team"] == "blue" else 1,
            player["slot_index"],
            player["player_name"],
        )
    )
    payload = {
        "game_mode": game_mode,
        "team_size": team_size,
        "players": normalized_players,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def player_stat_signature(player: dict[str, Any] | sqlite3.Row) -> tuple[Any, ...] | None:
    player_name = str(player["player_name"] if isinstance(player, sqlite3.Row) else player.get("player_name", ""))
    player_name = player_name.strip().upper()
    if not player_name:
        return None

    def value(key: str) -> Any:
        return player[key] if isinstance(player, sqlite3.Row) else player.get(key)

    return (
        str(value("team") or "").strip().lower(),
        player_name,
        value("eliminations"),
        value("assists"),
        value("deaths"),
        value("damage"),
        value("healing"),
        value("mitigation"),
    )


def player_score_signature(player: dict[str, Any] | sqlite3.Row) -> tuple[Any, ...] | None:
    def value(key: str) -> Any:
        return player[key] if isinstance(player, sqlite3.Row) else player.get(key)

    hero_slug = str(value("hero_slug") or "").strip().lower()
    if not hero_slug:
        return None
    stats = (
        value("eliminations"),
        value("assists"),
        value("deaths"),
        value("damage"),
        value("healing"),
        value("mitigation"),
    )
    if any(item is None for item in stats):
        return None
    return (
        str(value("team") or "").strip().lower(),
        hero_slug,
        *stats,
    )


def connect(db_path: Path = DB_PATH) -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    init_db(connection)
    return connection


def init_db(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS matches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            captured_at TEXT NOT NULL,
            screenshot_path TEXT NOT NULL UNIQUE,
            screenshot_width INTEGER NOT NULL,
            screenshot_height INTEGER NOT NULL,
            game_mode TEXT NOT NULL,
            team_size INTEGER,
            blue_rows INTEGER,
            red_rows INTEGER,
            match_result TEXT CHECK (match_result IN ('W', 'L', 'D') OR match_result IS NULL),
            match_fingerprint TEXT,
            mode_confidence REAL NOT NULL,
            detection_details TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS player_slots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            match_id INTEGER NOT NULL,
            team TEXT NOT NULL CHECK (team IN ('blue', 'red')),
            slot_index INTEGER NOT NULL,
            player_name TEXT,
            hero_slug TEXT,
            hero_name TEXT,
            hero_confidence REAL,
            eliminations INTEGER,
            assists INTEGER,
            deaths INTEGER,
            damage INTEGER,
            healing INTEGER,
            mitigation INTEGER,
            created_at TEXT NOT NULL,
            FOREIGN KEY(match_id) REFERENCES matches(id) ON DELETE CASCADE,
            UNIQUE(match_id, team, slot_index)
        );

        CREATE TABLE IF NOT EXISTS opening_scans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            captured_at TEXT NOT NULL,
            screenshot_path TEXT NOT NULL UNIQUE,
            screenshot_width INTEGER NOT NULL,
            screenshot_height INTEGER NOT NULL,
            game_mode TEXT NOT NULL,
            team_size INTEGER,
            scan_status TEXT NOT NULL,
            scan_message TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS opening_scan_players (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scan_id INTEGER NOT NULL,
            team TEXT CHECK (team IN ('blue', 'red', 'unknown')),
            slot_index INTEGER,
            player_name TEXT NOT NULL,
            history_matches INTEGER NOT NULL DEFAULT 0,
            history_stat_matches INTEGER NOT NULL DEFAULT 0,
            history_eliminations INTEGER,
            history_assists INTEGER,
            history_deaths INTEGER,
            history_avg_eliminations REAL,
            history_avg_assists REAL,
            history_avg_deaths REAL,
            history_kda REAL,
            history_kd REAL,
            history_wins INTEGER NOT NULL DEFAULT 0,
            history_losses INTEGER NOT NULL DEFAULT 0,
            history_draws INTEGER NOT NULL DEFAULT 0,
            history_win_rate REAL,
            history_5v5_matches INTEGER NOT NULL DEFAULT 0,
            history_6v6_matches INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            FOREIGN KEY(scan_id) REFERENCES opening_scans(id) ON DELETE CASCADE,
            UNIQUE(scan_id, player_name)
        );

        CREATE TABLE IF NOT EXISTS debug_marks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            marked_at TEXT NOT NULL,
            context_type TEXT NOT NULL CHECK (context_type IN ('match', 'scan', 'screenshot')),
            context_id INTEGER,
            screenshot_path TEXT NOT NULL,
            note TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS player_notes (
            normalized_player_name TEXT PRIMARY KEY,
            player_name TEXT NOT NULL,
            note_kind TEXT NOT NULL CHECK (note_kind IN ('thrower', 'toxic', 'smurf', 'bad')),
            updated_at TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """
    )
    match_columns = {
        row["name"]
        for row in connection.execute("PRAGMA table_info(matches)").fetchall()
    }
    if "match_result" not in match_columns:
        connection.execute("ALTER TABLE matches ADD COLUMN match_result TEXT")

    player_note_sql = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'player_notes'"
    ).fetchone()
    if player_note_sql and "'bad'" not in str(player_note_sql["sql"]):
        connection.executescript(
            """
            ALTER TABLE player_notes RENAME TO player_notes_old;
            CREATE TABLE player_notes (
                normalized_player_name TEXT PRIMARY KEY,
                player_name TEXT NOT NULL,
                note_kind TEXT NOT NULL CHECK (note_kind IN ('thrower', 'toxic', 'smurf', 'bad')),
                updated_at TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            INSERT INTO player_notes (
                normalized_player_name,
                player_name,
                note_kind,
                updated_at,
                created_at
            )
            SELECT
                normalized_player_name,
                player_name,
                note_kind,
                updated_at,
                created_at
            FROM player_notes_old;
            DROP TABLE player_notes_old;
            """
        )
    if "match_fingerprint" not in match_columns:
        connection.execute("ALTER TABLE matches ADD COLUMN match_fingerprint TEXT")

    columns = {
        row["name"]
        for row in connection.execute("PRAGMA table_info(opening_scan_players)").fetchall()
    }
    opening_scan_player_columns = {
        "history_stat_matches": "INTEGER NOT NULL DEFAULT 0",
        "history_avg_eliminations": "REAL",
        "history_avg_assists": "REAL",
        "history_avg_deaths": "REAL",
        "history_kd": "REAL",
        "history_wins": "INTEGER NOT NULL DEFAULT 0",
        "history_losses": "INTEGER NOT NULL DEFAULT 0",
        "history_draws": "INTEGER NOT NULL DEFAULT 0",
        "history_win_rate": "REAL",
        "history_5v5_matches": "INTEGER NOT NULL DEFAULT 0",
        "history_6v6_matches": "INTEGER NOT NULL DEFAULT 0",
    }
    for column, definition in opening_scan_player_columns.items():
        if column not in columns:
            connection.execute(f"ALTER TABLE opening_scan_players ADD COLUMN {column} {definition}")

    backfill_match_fingerprints(connection)
    connection.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_matches_match_fingerprint
        ON matches(match_fingerprint)
        WHERE match_fingerprint IS NOT NULL
        """
    )
    connection.commit()


def normalize_player_name(player_name: str) -> str:
    return player_name.strip().lower()


def player_note(player_name: str) -> dict[str, Any] | None:
    normalized = normalize_player_name(player_name)
    if not normalized:
        return None
    with connect() as connection:
        row = connection.execute(
            """
            SELECT player_name, note_kind, updated_at, created_at
            FROM player_notes
            WHERE normalized_player_name = ?
            """,
            (normalized,),
        ).fetchone()
    return dict(row) if row else None


def set_player_note(player_name: str, note_kind: str | None) -> None:
    normalized = normalize_player_name(player_name)
    if not normalized:
        return
    if note_kind is None:
        with connect() as connection:
            connection.execute("DELETE FROM player_notes WHERE normalized_player_name = ?", (normalized,))
            connection.commit()
        return

    if note_kind not in {"thrower", "toxic", "smurf", "bad"}:
        raise ValueError(f"Unknown player note kind: {note_kind}")

    now = utc_now()
    with connect() as connection:
        connection.execute(
            """
            INSERT INTO player_notes (
                normalized_player_name,
                player_name,
                note_kind,
                updated_at,
                created_at
            )
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(normalized_player_name) DO UPDATE SET
                player_name = excluded.player_name,
                note_kind = excluded.note_kind,
                updated_at = excluded.updated_at
            """,
            (normalized, player_name.strip(), note_kind, now, now),
        )
        connection.commit()


def player_name_merge_plan(name_a: str, name_b: str) -> dict[str, Any]:
    names = [name_a.strip(), name_b.strip()]
    if not names[0] or not names[1]:
        raise ValueError("Both player names are required.")

    normalized = [normalize_player_name(name) for name in names]
    if normalized[0] == normalized[1]:
        raise ValueError("Those names already normalize to the same player.")

    with connect() as connection:
        counts: list[dict[str, Any]] = []
        for index, (name, normalized_name) in enumerate(zip(names, normalized)):
            match_row = connection.execute(
                """
                SELECT
                    COUNT(DISTINCT match_id) AS matches,
                    COUNT(*) AS match_rows
                FROM player_slots
                WHERE player_name IS NOT NULL
                  AND lower(player_name) = ?
                """,
                (normalized_name,),
            ).fetchone()
            scan_row = connection.execute(
                """
                SELECT
                    COUNT(DISTINCT scan_id) AS scans,
                    COUNT(*) AS scan_rows
                FROM opening_scan_players
                WHERE player_name IS NOT NULL
                  AND lower(player_name) = ?
                """,
                (normalized_name,),
            ).fetchone()
            display_row = connection.execute(
                """
                SELECT player_name
                FROM (
                    SELECT player_name, COUNT(*) AS appearances
                    FROM player_slots
                    WHERE player_name IS NOT NULL
                      AND lower(player_name) = ?
                    GROUP BY player_name
                    UNION ALL
                    SELECT player_name, COUNT(*) AS appearances
                    FROM opening_scan_players
                    WHERE player_name IS NOT NULL
                      AND lower(player_name) = ?
                    GROUP BY player_name
                )
                ORDER BY appearances DESC, length(player_name) DESC
                LIMIT 1
                """,
                (normalized_name, normalized_name),
            ).fetchone()
            counts.append(
                {
                    "input": name,
                    "normalized": normalized_name,
                    "display_name": str(display_row["player_name"] if display_row else name).strip(),
                    "matches": int(match_row["matches"] or 0),
                    "match_rows": int(match_row["match_rows"] or 0),
                    "scans": int(scan_row["scans"] or 0),
                    "scan_rows": int(scan_row["scan_rows"] or 0),
                    "input_order": index,
                }
            )

    if not any(item["match_rows"] or item["scan_rows"] for item in counts):
        raise ValueError("Neither name exists in match or scan history.")
    if any(not (item["match_rows"] or item["scan_rows"]) for item in counts):
        missing = next(item for item in counts if not (item["match_rows"] or item["scan_rows"]))
        raise ValueError(f"'{missing['input']}' was not found in match or scan history.")

    canonical = max(
        counts,
        key=lambda item: (
            item["matches"],
            item["match_rows"],
            item["scans"],
            item["scan_rows"],
            -item["input_order"],
        ),
    )
    merged = counts[1] if canonical is counts[0] else counts[0]
    return {
        "canonical": canonical,
        "merged": merged,
        "names": counts,
    }


def merge_player_names(name_a: str, name_b: str) -> dict[str, Any]:
    plan = player_name_merge_plan(name_a, name_b)
    canonical = plan["canonical"]
    merged = plan["merged"]
    canonical_name = str(canonical["display_name"]).strip()
    canonical_normalized = str(canonical["normalized"])
    merged_normalized = str(merged["normalized"])

    with connect() as connection:
        affected_match_rows = connection.execute(
            """
            SELECT DISTINCT match_id
            FROM player_slots
            WHERE player_name IS NOT NULL
              AND lower(player_name) = ?
            """,
            (merged_normalized,),
        ).fetchall()
        affected_match_ids = [int(row["match_id"]) for row in affected_match_rows]

        match_cursor = connection.execute(
            """
            UPDATE player_slots
            SET player_name = ?
            WHERE player_name IS NOT NULL
              AND lower(player_name) = ?
            """,
            (canonical_name, merged_normalized),
        )
        scan_cursor = connection.execute(
            """
            UPDATE opening_scan_players
            SET player_name = ?
            WHERE player_name IS NOT NULL
              AND lower(player_name) = ?
            """,
            (canonical_name, merged_normalized),
        )

        canonical_note = connection.execute(
            "SELECT note_kind FROM player_notes WHERE normalized_player_name = ?",
            (canonical_normalized,),
        ).fetchone()
        merged_note = connection.execute(
            "SELECT note_kind FROM player_notes WHERE normalized_player_name = ?",
            (merged_normalized,),
        ).fetchone()
        if canonical_note is None and merged_note is not None:
            now = utc_now()
            connection.execute(
                """
                INSERT INTO player_notes (
                    normalized_player_name,
                    player_name,
                    note_kind,
                    updated_at,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(normalized_player_name) DO UPDATE SET
                    player_name = excluded.player_name,
                    note_kind = excluded.note_kind,
                    updated_at = excluded.updated_at
                """,
                (canonical_normalized, canonical_name, merged_note["note_kind"], now, now),
            )
        connection.execute(
            "DELETE FROM player_notes WHERE normalized_player_name = ?",
            (merged_normalized,),
        )
        connection.execute(
            "UPDATE player_notes SET player_name = ? WHERE normalized_player_name = ?",
            (canonical_name, canonical_normalized),
        )
        connection.commit()

    for match_id in affected_match_ids:
        refresh_match_fingerprint(match_id)

    return {
        **plan,
        "canonical_name": canonical_name,
        "merged_name": str(merged["display_name"]),
        "updated_match_rows": int(match_cursor.rowcount or 0),
        "updated_scan_rows": int(scan_cursor.rowcount or 0),
        "updated_matches": len(affected_match_ids),
    }


def attach_player_note(player: dict[str, Any]) -> dict[str, Any]:
    note = player_note(str(player.get("player_name") or ""))
    player["note_kind"] = note["note_kind"] if note else None
    return player


def backfill_match_fingerprints(connection: sqlite3.Connection) -> None:
    rows = connection.execute(
        """
        SELECT id, game_mode, team_size
        FROM matches
        WHERE match_fingerprint IS NULL
        ORDER BY id
        """
    ).fetchall()
    for row in rows:
        players = [
            dict(player)
            for player in connection.execute(
                """
                SELECT
                    team,
                    slot_index,
                    player_name,
                    hero_slug,
                    hero_name,
                    hero_confidence,
                    eliminations,
                    assists,
                    deaths,
                    damage,
                    healing,
                    mitigation
                FROM player_slots
                WHERE match_id = ?
                  AND player_name IS NOT NULL
                  AND trim(player_name) <> ''
                ORDER BY CASE team WHEN 'blue' THEN 0 ELSE 1 END, slot_index
                """,
                (row["id"],),
            )
        ]
        if not players:
            continue
        fingerprint = match_fingerprint(
            game_mode=row["game_mode"],
            team_size=row["team_size"],
            players=players,
        )
        duplicate = connection.execute(
            "SELECT id FROM matches WHERE match_fingerprint = ? AND id <> ?",
            (fingerprint, row["id"]),
        ).fetchone()
        if duplicate is None:
            connection.execute(
                "UPDATE matches SET match_fingerprint = ? WHERE id = ?",
                (fingerprint, row["id"]),
            )


def insert_match(
    *,
    screenshot_path: Path,
    captured_at: str,
    width: int,
    height: int,
    game_mode: str,
    team_size: int | None,
    blue_rows: int | None,
    red_rows: int | None,
    mode_confidence: float,
    detection_details: dict[str, Any],
    fingerprint: str | None,
    players: list[dict[str, Any]] | None = None,
) -> int:
    created_at = utc_now()
    details_json = json.dumps(detection_details, ensure_ascii=False, sort_keys=True)

    with connect() as connection:
        cursor = connection.execute(
            """
            INSERT INTO matches (
                captured_at,
                screenshot_path,
                screenshot_width,
                screenshot_height,
                game_mode,
                team_size,
                blue_rows,
                red_rows,
                match_result,
                match_fingerprint,
                mode_confidence,
                detection_details,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(screenshot_path) DO UPDATE SET
                game_mode = excluded.game_mode,
                team_size = excluded.team_size,
                blue_rows = excluded.blue_rows,
                red_rows = excluded.red_rows,
                match_fingerprint = excluded.match_fingerprint,
                mode_confidence = excluded.mode_confidence,
                detection_details = excluded.detection_details
            RETURNING id
            """,
            (
                captured_at,
                str(screenshot_path),
                width,
                height,
                game_mode,
                team_size,
                blue_rows,
                red_rows,
                None,
                fingerprint,
                mode_confidence,
                details_json,
                created_at,
            ),
        )
        match_id = int(cursor.fetchone()["id"])

        for player in players or []:
            player_name = str(player.get("player_name", "")).strip()
            if not player_name:
                continue

            connection.execute(
                """
                INSERT INTO player_slots (
                    match_id,
                    team,
                    slot_index,
                    player_name,
                    hero_slug,
                    hero_name,
                    hero_confidence,
                    eliminations,
                    assists,
                    deaths,
                    damage,
                    healing,
                    mitigation,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(match_id, team, slot_index) DO UPDATE SET
                    player_name = excluded.player_name,
                    hero_slug = COALESCE(excluded.hero_slug, player_slots.hero_slug),
                    hero_name = COALESCE(excluded.hero_name, player_slots.hero_name),
                    hero_confidence = COALESCE(excluded.hero_confidence, player_slots.hero_confidence),
                    eliminations = COALESCE(excluded.eliminations, player_slots.eliminations),
                    assists = COALESCE(excluded.assists, player_slots.assists),
                    deaths = COALESCE(excluded.deaths, player_slots.deaths),
                    damage = COALESCE(excluded.damage, player_slots.damage),
                    healing = COALESCE(excluded.healing, player_slots.healing),
                    mitigation = COALESCE(excluded.mitigation, player_slots.mitigation)
                """,
                (
                    match_id,
                    player["team"],
                    player["slot_index"],
                    player_name,
                    player.get("hero_slug"),
                    player.get("hero_name"),
                    player.get("hero_confidence"),
                    player.get("eliminations"),
                    player.get("assists"),
                    player.get("deaths"),
                    player.get("damage"),
                    player.get("healing"),
                    player.get("mitigation"),
                    created_at,
                ),
            )

        connection.commit()
        return match_id


def latest_matches(limit: int = 10) -> list[sqlite3.Row]:
    with connect() as connection:
        return list(
            connection.execute(
                """
                SELECT
                    id,
                    captured_at,
                    screenshot_path,
                    game_mode,
                    team_size,
                    blue_rows,
                    red_rows,
                    match_result,
                    created_at,
                    mode_confidence
                FROM matches
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            )
        )


def find_match_by_fingerprint(fingerprint: str) -> sqlite3.Row | None:
    with connect() as connection:
        return connection.execute(
            """
            SELECT
                id,
                captured_at,
                screenshot_path,
                game_mode,
                team_size,
                match_result
            FROM matches
            WHERE match_fingerprint = ?
            """,
            (fingerprint,),
        ).fetchone()


def find_near_duplicate_match(
    *,
    game_mode: str,
    team_size: int | None,
    players: list[dict[str, Any]],
    min_overlap: int = 8,
) -> sqlite3.Row | None:
    current_named_signatures = {
        signature
        for player in players
        if (signature := player_stat_signature(player)) is not None
    }
    current_score_signatures = {
        signature
        for player in players
        if (signature := player_score_signature(player)) is not None
    }
    if len(current_named_signatures) < min_overlap and len(current_score_signatures) < min_overlap:
        return None

    with connect() as connection:
        matches = connection.execute(
            """
            SELECT
                id,
                captured_at,
                screenshot_path,
                game_mode,
                team_size,
                match_result
            FROM matches
            WHERE game_mode = ?
              AND (team_size IS ? OR team_size = ?)
            ORDER BY id DESC
            """,
            (game_mode, team_size, team_size),
        ).fetchall()

        for match in matches:
            existing_rows = connection.execute(
                """
                SELECT
                    team,
                    player_name,
                    hero_slug,
                    eliminations,
                    assists,
                    deaths,
                    damage,
                    healing,
                    mitigation
                FROM player_slots
                WHERE match_id = ?
                  AND player_name IS NOT NULL
                  AND trim(player_name) <> ''
                """,
                (match["id"],),
            ).fetchall()
            existing_signatures = {
                signature
                for row in existing_rows
                if (signature := player_stat_signature(row)) is not None
            }
            existing_score_signatures = {
                signature
                for row in existing_rows
                if (signature := player_score_signature(row)) is not None
            }
            named_overlap = len(current_named_signatures & existing_signatures)
            score_overlap = len(current_score_signatures & existing_score_signatures)
            if named_overlap >= min_overlap or score_overlap >= min_overlap:
                return match

    return None


def update_match_result(match_id: int, match_result: str | None) -> None:
    normalized_result = match_result.strip().upper() if match_result else None
    if normalized_result == "":
        normalized_result = None
    if normalized_result not in (None, "W", "L", "D"):
        raise ValueError("match_result must be W, L, D, or None")

    with connect() as connection:
        connection.execute(
            "UPDATE matches SET match_result = ? WHERE id = ?",
            (normalized_result, match_id),
        )
        connection.commit()


def delete_match(match_id: int) -> dict[str, int]:
    with connect() as connection:
        match_count = int(
            connection.execute("SELECT COUNT(*) FROM matches WHERE id = ?", (match_id,)).fetchone()[0]
            or 0
        )
        player_count = int(
            connection.execute("SELECT COUNT(*) FROM player_slots WHERE match_id = ?", (match_id,)).fetchone()[0]
            or 0
        )
        mark_count = int(
            connection.execute(
                "SELECT COUNT(*) FROM debug_marks WHERE context_type = 'match' AND context_id = ?",
                (match_id,),
            ).fetchone()[0]
            or 0
        )
        connection.execute(
            "DELETE FROM debug_marks WHERE context_type = 'match' AND context_id = ?",
            (match_id,),
        )
        connection.execute("DELETE FROM player_slots WHERE match_id = ?", (match_id,))
        connection.execute("DELETE FROM matches WHERE id = ?", (match_id,))
        connection.commit()

    return {
        "matches": match_count,
        "players": player_count,
        "debug_marks": mark_count,
    }


def update_match_player_hero(
    *,
    match_id: int,
    team: str,
    slot_index: int,
    hero_slug: str,
    hero_name: str,
    hero_confidence: float = 1.0,
) -> None:
    with connect() as connection:
        connection.execute(
            """
            UPDATE player_slots
            SET hero_slug = ?,
                hero_name = ?,
                hero_confidence = ?
            WHERE match_id = ?
              AND team = ?
              AND slot_index = ?
            """,
            (
                hero_slug,
                hero_name,
                hero_confidence,
                match_id,
                team,
                slot_index,
            ),
        )
        connection.commit()


def refresh_match_fingerprint(match_id: int) -> None:
    with connect() as connection:
        match = connection.execute(
            "SELECT game_mode, team_size FROM matches WHERE id = ?",
            (match_id,),
        ).fetchone()
        if match is None:
            return
        players = [
            dict(row)
            for row in connection.execute(
                """
                SELECT
                    team,
                    slot_index,
                    player_name,
                    eliminations,
                    assists,
                    deaths,
                    damage,
                    healing,
                    mitigation
                FROM player_slots
                WHERE match_id = ?
                ORDER BY CASE team WHEN 'blue' THEN 0 ELSE 1 END, slot_index
                """,
                (match_id,),
            ).fetchall()
        ]
        fingerprint = match_fingerprint(
            game_mode=str(match["game_mode"]),
            team_size=match["team_size"],
            players=players,
        )
        connection.execute(
            "UPDATE matches SET match_fingerprint = ? WHERE id = ?",
            (fingerprint, match_id),
        )
        connection.commit()


def update_match_player_name(
    *,
    match_id: int,
    team: str,
    slot_index: int,
    player_name: str,
) -> None:
    with connect() as connection:
        connection.execute(
            """
            UPDATE player_slots
            SET player_name = ?
            WHERE match_id = ?
              AND team = ?
              AND slot_index = ?
            """,
            (
                player_name.strip(),
                match_id,
                team,
                slot_index,
            ),
        )
        connection.commit()
    refresh_match_fingerprint(match_id)


def update_opening_scan_player_name(
    *,
    scan_id: int,
    team: str,
    slot_index: int,
    player_name: str,
) -> None:
    with connect() as connection:
        connection.execute(
            """
            UPDATE opening_scan_players
            SET player_name = ?
            WHERE scan_id = ?
              AND team = ?
              AND slot_index = ?
            """,
            (
                player_name.strip(),
                scan_id,
                team,
                slot_index,
            ),
        )
        connection.commit()


def add_debug_mark(
    *,
    context_type: str,
    context_id: int | None,
    screenshot_path: str | Path,
    note: str,
) -> int:
    if context_type not in ("match", "scan", "screenshot"):
        raise ValueError("context_type must be match, scan, or screenshot")

    marked_at = utc_now()
    created_at = utc_now()
    screenshot_text = str(screenshot_path)
    note_text = note.strip() or "Marked for debug review from the UI."

    with connect() as connection:
        cursor = connection.execute(
            """
            INSERT INTO debug_marks (
                marked_at,
                context_type,
                context_id,
                screenshot_path,
                note,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                marked_at,
                context_type,
                context_id,
                screenshot_text,
                note_text,
                created_at,
            ),
        )
        mark_id = int(cursor.lastrowid)
        connection.commit()

    DEBUG_MARKS_PATH.parent.mkdir(parents=True, exist_ok=True)
    with DEBUG_MARKS_PATH.open("a", encoding="utf-8") as handle:
        handle.write(
            json.dumps(
                {
                    "id": mark_id,
                    "marked_at": marked_at,
                    "context_type": context_type,
                    "context_id": context_id,
                    "screenshot_path": screenshot_text,
                    "note": note_text,
                },
                ensure_ascii=False,
                sort_keys=True,
            )
            + "\n"
        )

    return mark_id


def debug_marks(limit: int | None = None) -> list[sqlite3.Row]:
    query = """
        SELECT
            id,
            marked_at,
            context_type,
            context_id,
            screenshot_path,
            note,
            created_at
        FROM debug_marks
        ORDER BY id
    """
    parameters: tuple[Any, ...] = ()
    if limit is not None:
        query += " LIMIT ?"
        parameters = (limit,)
    with connect() as connection:
        return list(connection.execute(query, parameters))


def delete_debug_mark(mark_id: int) -> None:
    with connect() as connection:
        connection.execute("DELETE FROM debug_marks WHERE id = ?", (mark_id,))
        connection.commit()


def debug_mark_count() -> int:
    with connect() as connection:
        return int(connection.execute("SELECT COUNT(*) FROM debug_marks").fetchone()[0] or 0)


def clear_debug_marks() -> int:
    with connect() as connection:
        count = int(connection.execute("SELECT COUNT(*) FROM debug_marks").fetchone()[0] or 0)
        connection.execute("DELETE FROM debug_marks")
        connection.commit()

    if DEBUG_MARKS_PATH.exists() and DEBUG_MARKS_PATH.stat().st_size > 0:
        archived_path = DEBUG_MARKS_PATH.with_name(
            f"debug_marks_resolved_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.jsonl"
        )
        DEBUG_MARKS_PATH.replace(archived_path)
    DEBUG_MARKS_PATH.parent.mkdir(parents=True, exist_ok=True)
    DEBUG_MARKS_PATH.write_text("", encoding="utf-8")
    return count


def player_history(player_name: str, *, captured_since: str | None = None) -> dict[str, Any]:
    normalized_name = player_name.strip().lower()
    if not normalized_name:
        return {
            "player_name": player_name,
            "matches": 0,
            "stat_matches": 0,
            "eliminations": 0,
            "assists": 0,
            "deaths": 0,
            "avg_eliminations": None,
            "avg_assists": None,
            "avg_deaths": None,
            "kda": None,
            "kd": None,
            "wins": 0,
            "losses": 0,
            "draws": 0,
            "win_rate": None,
            "five_v_five_matches": 0,
            "six_v_six_matches": 0,
            "teammate_matches": 0,
            "teammate_wins": 0,
            "teammate_losses": 0,
            "teammate_draws": 0,
            "teammate_win_rate": None,
            "opponent_matches": 0,
            "opponent_wins": 0,
            "opponent_losses": 0,
            "opponent_draws": 0,
            "opponent_win_rate": None,
            "hero_summary": "",
            "note_kind": None,
        }

    with connect() as connection:
        row = connection.execute(
            """
            SELECT
                COUNT(DISTINCT player_slots.match_id) AS matches,
                COUNT(DISTINCT CASE
                    WHEN matches.team_size = 5 OR matches.game_mode = '5v5'
                    THEN player_slots.match_id
                END) AS five_v_five_matches,
                COUNT(DISTINCT CASE
                    WHEN matches.team_size = 6 OR matches.game_mode = '6v6'
                    THEN player_slots.match_id
                END) AS six_v_six_matches,
                COUNT(DISTINCT CASE
                    WHEN eliminations IS NOT NULL
                     AND assists IS NOT NULL
                     AND deaths IS NOT NULL
                    THEN player_slots.match_id
                END) AS stat_matches,
                SUM(COALESCE(eliminations, 0)) AS eliminations,
                SUM(COALESCE(assists, 0)) AS assists,
                SUM(COALESCE(deaths, 0)) AS deaths,
                SUM(CASE
                    WHEN matches.match_result = 'W' AND player_slots.team = 'blue' THEN 1
                    WHEN matches.match_result = 'L' AND player_slots.team = 'red' THEN 1
                    ELSE 0
                END) AS wins,
                SUM(CASE
                    WHEN matches.match_result = 'L' AND player_slots.team = 'blue' THEN 1
                    WHEN matches.match_result = 'W' AND player_slots.team = 'red' THEN 1
                    ELSE 0
                END) AS losses,
                SUM(CASE
                    WHEN matches.match_result = 'D' THEN 1
                    ELSE 0
                END) AS draws,
                COUNT(DISTINCT CASE
                    WHEN player_slots.team = 'blue' THEN player_slots.match_id
                END) AS teammate_matches,
                SUM(CASE
                    WHEN player_slots.team = 'blue' AND matches.match_result = 'W' THEN 1
                    ELSE 0
                END) AS teammate_wins,
                SUM(CASE
                    WHEN player_slots.team = 'blue' AND matches.match_result = 'L' THEN 1
                    ELSE 0
                END) AS teammate_losses,
                SUM(CASE
                    WHEN player_slots.team = 'blue' AND matches.match_result = 'D' THEN 1
                    ELSE 0
                END) AS teammate_draws,
                COUNT(DISTINCT CASE
                    WHEN player_slots.team = 'red' THEN player_slots.match_id
                END) AS opponent_matches,
                SUM(CASE
                    WHEN player_slots.team = 'red' AND matches.match_result = 'L' THEN 1
                    ELSE 0
                END) AS opponent_wins,
                SUM(CASE
                    WHEN player_slots.team = 'red' AND matches.match_result = 'W' THEN 1
                    ELSE 0
                END) AS opponent_losses,
                SUM(CASE
                    WHEN player_slots.team = 'red' AND matches.match_result = 'D' THEN 1
                    ELSE 0
                END) AS opponent_draws
            FROM player_slots
            JOIN matches ON matches.id = player_slots.match_id
            WHERE player_slots.player_name IS NOT NULL
              AND lower(player_slots.player_name) = ?
              AND (? IS NULL OR datetime(matches.captured_at) >= datetime(?))
            """,
            (normalized_name, captured_since, captured_since),
        ).fetchone()
        hero_rows = connection.execute(
            """
            SELECT hero_name, COUNT(*) AS appearances
            FROM player_slots
            JOIN matches ON matches.id = player_slots.match_id
            WHERE player_name IS NOT NULL
              AND lower(player_name) = ?
              AND hero_name IS NOT NULL
              AND trim(hero_name) <> ''
              AND (? IS NULL OR datetime(matches.captured_at) >= datetime(?))
            GROUP BY hero_slug, hero_name
            ORDER BY appearances DESC, MAX(match_id) DESC
            LIMIT 3
            """,
            (normalized_name, captured_since, captured_since),
        ).fetchall()

    matches = int(row["matches"] or 0)
    stat_matches = int(row["stat_matches"] or 0)
    eliminations = int(row["eliminations"] or 0)
    assists = int(row["assists"] or 0)
    deaths = int(row["deaths"] or 0)
    kda = (eliminations + assists) / max(1, deaths) if stat_matches else None
    kd = eliminations / max(1, deaths) if stat_matches else None
    avg_eliminations = eliminations / stat_matches if stat_matches else None
    avg_assists = assists / stat_matches if stat_matches else None
    avg_deaths = deaths / stat_matches if stat_matches else None
    wins = int(row["wins"] or 0)
    losses = int(row["losses"] or 0)
    draws = int(row["draws"] or 0)
    five_v_five_matches = int(row["five_v_five_matches"] or 0)
    six_v_six_matches = int(row["six_v_six_matches"] or 0)
    teammate_matches = int(row["teammate_matches"] or 0)
    teammate_wins = int(row["teammate_wins"] or 0)
    teammate_losses = int(row["teammate_losses"] or 0)
    teammate_draws = int(row["teammate_draws"] or 0)
    opponent_matches = int(row["opponent_matches"] or 0)
    opponent_wins = int(row["opponent_wins"] or 0)
    opponent_losses = int(row["opponent_losses"] or 0)
    opponent_draws = int(row["opponent_draws"] or 0)
    result_matches = wins + losses + draws
    win_rate = wins / result_matches if result_matches else None
    teammate_result_matches = teammate_wins + teammate_losses + teammate_draws
    teammate_win_rate = teammate_wins / teammate_result_matches if teammate_result_matches else None
    opponent_result_matches = opponent_wins + opponent_losses + opponent_draws
    opponent_win_rate = opponent_wins / opponent_result_matches if opponent_result_matches else None
    hero_summary = ", ".join(
        f"{hero_row['hero_name']} x{int(hero_row['appearances'] or 0)}"
        for hero_row in hero_rows
        if hero_row["hero_name"]
    )

    return attach_player_note({
        "player_name": player_name,
        "matches": matches,
        "stat_matches": stat_matches,
        "eliminations": eliminations,
        "assists": assists,
        "deaths": deaths,
        "avg_eliminations": round(avg_eliminations, 2) if avg_eliminations is not None else None,
        "avg_assists": round(avg_assists, 2) if avg_assists is not None else None,
        "avg_deaths": round(avg_deaths, 2) if avg_deaths is not None else None,
        "kda": round(kda, 2) if kda is not None else None,
        "kd": round(kd, 2) if kd is not None else None,
        "wins": wins,
        "losses": losses,
        "draws": draws,
        "win_rate": round(win_rate * 100, 1) if win_rate is not None else None,
        "five_v_five_matches": five_v_five_matches,
        "six_v_six_matches": six_v_six_matches,
        "teammate_matches": teammate_matches,
        "teammate_wins": teammate_wins,
        "teammate_losses": teammate_losses,
        "teammate_draws": teammate_draws,
        "teammate_win_rate": round(teammate_win_rate * 100, 1) if teammate_win_rate is not None else None,
        "opponent_matches": opponent_matches,
        "opponent_wins": opponent_wins,
        "opponent_losses": opponent_losses,
        "opponent_draws": opponent_draws,
        "opponent_win_rate": round(opponent_win_rate * 100, 1) if opponent_win_rate is not None else None,
        "hero_summary": hero_summary,
    })


def player_recent_matches(
    player_name: str,
    limit: int = 6,
    *,
    captured_since: str | None = None,
) -> list[dict[str, Any]]:
    normalized_name = player_name.strip().lower()
    if not normalized_name:
        return []

    with connect() as connection:
        rows = connection.execute(
            """
            SELECT
                matches.id AS match_id,
                matches.captured_at,
                matches.created_at,
                matches.screenshot_path,
                matches.game_mode,
                matches.match_result,
                player_slots.team,
                player_slots.hero_name,
                player_slots.eliminations,
                player_slots.assists,
                player_slots.deaths
            FROM player_slots
            JOIN matches ON matches.id = player_slots.match_id
            WHERE player_slots.player_name IS NOT NULL
              AND lower(player_slots.player_name) = ?
              AND (? IS NULL OR datetime(matches.captured_at) >= datetime(?))
            ORDER BY datetime(matches.captured_at) DESC, matches.id DESC
            LIMIT ?
            """,
            (normalized_name, captured_since, captured_since, int(limit)),
        ).fetchall()

    recent: list[dict[str, Any]] = []
    for row in rows:
        match_result = row["match_result"]
        player_result = None
        if match_result == "D":
            player_result = "D"
        elif row["team"] == "blue":
            player_result = match_result
        elif row["team"] == "red":
            if match_result == "W":
                player_result = "L"
            elif match_result == "L":
                player_result = "W"

        recent.append(
            {
                "match_id": row["match_id"],
                "captured_at": row["captured_at"],
                "created_at": row["created_at"],
                "screenshot_path": row["screenshot_path"],
                "game_mode": row["game_mode"],
                "team": row["team"],
                "match_result": match_result,
                "player_result": player_result,
                "hero_name": row["hero_name"],
                "eliminations": row["eliminations"],
                "assists": row["assists"],
                "deaths": row["deaths"],
            }
        )
    return recent


def known_player_name_counts() -> list[dict[str, Any]]:
    with connect() as connection:
        rows = connection.execute(
            """
            SELECT
                MIN(player_name) AS player_name,
                COUNT(DISTINCT match_id) AS matches
            FROM player_slots
            WHERE player_name IS NOT NULL
              AND trim(player_name) <> ''
            GROUP BY lower(player_name)
            ORDER BY matches DESC, length(player_name) DESC
            """
        ).fetchall()
    return [dict(row) for row in rows]


def all_tracked_player_histories(*, captured_since: str | None = None) -> list[dict[str, Any]]:
    with connect() as connection:
        rows = connection.execute(
            """
            SELECT MIN(player_name) AS player_name
            FROM player_slots
            JOIN matches ON matches.id = player_slots.match_id
            WHERE player_name IS NOT NULL
              AND trim(player_name) <> ''
              AND (? IS NULL OR datetime(matches.captured_at) >= datetime(?))
            GROUP BY lower(player_name)
            ORDER BY lower(player_name)
            """,
            (captured_since, captured_since),
        ).fetchall()

    histories: list[dict[str, Any]] = []
    for row in rows:
        history = player_history(str(row["player_name"]), captured_since=captured_since)
        if history["teammate_matches"] and history["opponent_matches"]:
            history["team"] = "blue/red"
        elif history["teammate_matches"]:
            history["team"] = "blue"
        else:
            history["team"] = "red"
        histories.append(history)
    return histories


def match_players(match_id: int) -> list[dict[str, Any]]:
    with connect() as connection:
        rows = connection.execute(
            """
            SELECT
                team,
                slot_index,
                player_name,
                hero_slug,
                hero_name,
                hero_confidence,
                eliminations,
                assists,
                deaths,
                damage,
                healing,
                mitigation
            FROM player_slots
            WHERE match_id = ?
              AND player_name IS NOT NULL
              AND trim(player_name) <> ''
            ORDER BY CASE team WHEN 'blue' THEN 0 ELSE 1 END, slot_index
            """,
            (match_id,),
        ).fetchall()

    players: list[dict[str, Any]] = []
    for row in rows:
        player = dict(row)
        player.update(player_history(str(row["player_name"])))
        player["match_id"] = match_id
        player["team"] = row["team"]
        player["hero_slug"] = row["hero_slug"]
        player["hero_name"] = row["hero_name"]
        player["hero_confidence"] = row["hero_confidence"]
        player["match_hero_name"] = row["hero_name"]
        player["match_eliminations"] = row["eliminations"]
        player["match_assists"] = row["assists"]
        player["match_deaths"] = row["deaths"]
        players.append(attach_player_note(player))
    return players


def insert_opening_scan(
    *,
    screenshot_path: Path,
    captured_at: str,
    width: int,
    height: int,
    game_mode: str,
    team_size: int | None,
    scan_status: str,
    scan_message: str,
    players: list[dict[str, Any]],
) -> int:
    created_at = utc_now()

    with connect() as connection:
        cursor = connection.execute(
            """
            INSERT INTO opening_scans (
                captured_at,
                screenshot_path,
                screenshot_width,
                screenshot_height,
                game_mode,
                team_size,
                scan_status,
                scan_message,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(screenshot_path) DO UPDATE SET
                game_mode = excluded.game_mode,
                team_size = excluded.team_size,
                scan_status = excluded.scan_status,
                scan_message = excluded.scan_message
            RETURNING id
            """,
            (
                captured_at,
                str(screenshot_path),
                width,
                height,
                game_mode,
                team_size,
                scan_status,
                scan_message,
                created_at,
            ),
        )
        scan_id = int(cursor.fetchone()["id"])

        connection.execute("DELETE FROM opening_scan_players WHERE scan_id = ?", (scan_id,))
        for player in players:
            player_name = str(player.get("player_name", "")).strip()
            if not player_name:
                continue

            history = player_history(player_name)
            connection.execute(
                """
                INSERT INTO opening_scan_players (
                    scan_id,
                    team,
                    slot_index,
                    player_name,
                    history_matches,
                    history_stat_matches,
                    history_eliminations,
                    history_assists,
                    history_deaths,
                    history_avg_eliminations,
                    history_avg_assists,
                    history_avg_deaths,
                    history_kda,
                    history_kd,
                    history_wins,
                    history_losses,
                    history_draws,
                    history_win_rate,
                    history_5v5_matches,
                    history_6v6_matches,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    scan_id,
                    player.get("team", "unknown"),
                    player.get("slot_index"),
                    player_name,
                    history["matches"],
                    history["stat_matches"],
                    history["eliminations"],
                    history["assists"],
                    history["deaths"],
                    history["avg_eliminations"],
                    history["avg_assists"],
                    history["avg_deaths"],
                    history["kda"],
                    history["kd"],
                    history["wins"],
                    history["losses"],
                    history["draws"],
                    history["win_rate"],
                    history["five_v_five_matches"],
                    history["six_v_six_matches"],
                    created_at,
                ),
            )

        connection.commit()
        return scan_id


def opening_scan_players(scan_id: int) -> list[dict[str, Any]]:
    with connect() as connection:
        rows = connection.execute(
            """
            SELECT
                player_name,
                team,
                slot_index
            FROM opening_scan_players
            WHERE scan_id = ?
            ORDER BY CASE team WHEN 'blue' THEN 0 WHEN 'red' THEN 1 ELSE 2 END, slot_index, player_name
            """,
            (scan_id,),
        ).fetchall()

    players: list[dict[str, Any]] = []
    for row in rows:
        player = player_history(str(row["player_name"]))
        player["team"] = row["team"]
        player["slot_index"] = row["slot_index"]
        players.append(attach_player_note(player))
    return players


def latest_opening_scan_roster(
    *,
    captured_at: str,
    game_mode: str,
    team_size: int | None,
    max_age_minutes: int = 45,
) -> dict[str, Any] | None:
    try:
        match_time = datetime.fromisoformat(captured_at)
    except ValueError:
        return None
    if match_time.tzinfo is None:
        match_time = match_time.replace(tzinfo=timezone.utc)

    parameters: list[Any] = [game_mode]
    team_clause = ""
    if team_size is not None:
        team_clause = "AND team_size = ?"
        parameters.append(team_size)

    with connect() as connection:
        scan_rows = connection.execute(
            f"""
            SELECT
                id,
                captured_at,
                screenshot_path,
                game_mode,
                team_size,
                scan_status
            FROM opening_scans
            WHERE game_mode = ?
              {team_clause}
              AND scan_status IN ('ok', 'name_check', 'ocr_partial')
            ORDER BY id DESC
            LIMIT 30
            """,
            parameters,
        ).fetchall()

        for scan in scan_rows:
            try:
                scan_time = datetime.fromisoformat(str(scan["captured_at"]))
            except ValueError:
                continue
            if scan_time.tzinfo is None:
                scan_time = scan_time.replace(tzinfo=timezone.utc)
            if scan_time > match_time:
                continue
            if match_time - scan_time > timedelta(minutes=max_age_minutes):
                continue

            players = list(
                connection.execute(
                    """
                    SELECT
                        team,
                        slot_index,
                        player_name
                    FROM opening_scan_players
                    WHERE scan_id = ?
                      AND player_name IS NOT NULL
                      AND trim(player_name) <> ''
                    ORDER BY CASE team WHEN 'blue' THEN 0 WHEN 'red' THEN 1 ELSE 2 END, slot_index
                    """,
                    (scan["id"],),
                )
            )
            if players:
                return {
                    "id": scan["id"],
                    "captured_at": scan["captured_at"],
                    "screenshot_path": scan["screenshot_path"],
                    "scan_status": scan["scan_status"],
                    "players": players,
                }

    return None


def latest_opening_scans(limit: int = 10) -> list[sqlite3.Row]:
    with connect() as connection:
        return list(
            connection.execute(
                """
                SELECT
                    id,
                    captured_at,
                    screenshot_path,
                    game_mode,
                    team_size,
                    scan_status,
                    scan_message,
                    created_at
                FROM opening_scans
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            )
        )

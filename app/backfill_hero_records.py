from __future__ import annotations

import argparse
import json
from pathlib import Path

from PIL import Image

from database import connect
from hero_recognition import recognize_hero_for_slot


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Backfill recognized hero names for stored OWTracker matches.")
    parser.add_argument("--match-id", type=int, help="Only backfill one match.")
    parser.add_argument("--force", action="store_true", help="Overwrite existing hero fields.")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    updated = 0
    checked = 0

    with connect() as connection:
        query = """
            SELECT id, screenshot_path, team_size, detection_details
            FROM matches
            WHERE team_size IN (5, 6)
        """
        params: tuple[object, ...] = ()
        if args.match_id is not None:
            query += " AND id = ?"
            params = (args.match_id,)
        query += " ORDER BY id"

        rows = connection.execute(query, params).fetchall()
        for row in rows:
            screenshot_path = Path(row["screenshot_path"])
            if not screenshot_path.exists():
                continue

            image = Image.open(screenshot_path).convert("RGB")
            details = json.loads(row["detection_details"])
            team_size = int(row["team_size"])
            for team in ("blue", "red"):
                for slot_index in range(1, team_size + 1):
                    checked += 1
                    match = recognize_hero_for_slot(
                        image,
                        team=team,
                        slot_index=slot_index,
                        team_size=team_size,
                        detection_details=details,
                    )
                    if match is None:
                        continue

                    if args.force:
                        cursor = connection.execute(
                            """
                            UPDATE player_slots
                            SET hero_slug = ?,
                                hero_name = ?,
                                hero_confidence = ?
                            WHERE match_id = ?
                              AND team = ?
                              AND slot_index = ?
                              AND player_name IS NOT NULL
                              AND trim(player_name) <> ''
                            """,
                            (
                                match.slug,
                                match.name,
                                match.confidence,
                                row["id"],
                                team,
                                slot_index,
                            ),
                        )
                    else:
                        cursor = connection.execute(
                            """
                            UPDATE player_slots
                            SET hero_slug = ?,
                                hero_name = ?,
                                hero_confidence = ?
                            WHERE match_id = ?
                              AND team = ?
                              AND slot_index = ?
                              AND player_name IS NOT NULL
                              AND trim(player_name) <> ''
                              AND (
                                  hero_slug IS NULL
                                  OR trim(hero_slug) = ''
                                  OR hero_confidence IS NULL
                                  OR hero_confidence < ?
                              )
                            """,
                            (
                                match.slug,
                                match.name,
                                match.confidence,
                                row["id"],
                                team,
                                slot_index,
                                match.confidence,
                            ),
                        )
                    updated += cursor.rowcount
        connection.commit()

    print(f"Checked slots: {checked}")
    print(f"Updated hero fields: {updated}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

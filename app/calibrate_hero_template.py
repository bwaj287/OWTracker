from __future__ import annotations

import argparse
import sqlite3
from datetime import datetime
from pathlib import Path

from PIL import Image

from database import DB_PATH
from hero_recognition import crop_hero_icon, save_custom_template
from process_screenshot import detect_game_mode


def screenshot_from_match(match_id: int) -> Path:
    with sqlite3.connect(DB_PATH) as connection:
        row = connection.execute(
            "SELECT screenshot_path FROM matches WHERE id = ?",
            (match_id,),
        ).fetchone()
    if row is None:
        raise ValueError(f"No match #{match_id} exists.")
    return Path(row[0])


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Create a local scoreboard hero template from a known slot.")
    parser.add_argument("--screenshot", help="Screenshot path. Use either this or --match-id.")
    parser.add_argument("--match-id", type=int, help="Existing match id to use as the screenshot source.")
    parser.add_argument("--team", choices=("blue", "red"), required=True)
    parser.add_argument("--slot", type=int, required=True)
    parser.add_argument("--hero", required=True, help="Hero name or slug, such as junkrat.")
    parser.add_argument("--label", help="Optional template file label.")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if not args.screenshot and not args.match_id:
        raise SystemExit("Use --screenshot or --match-id.")

    screenshot = Path(args.screenshot) if args.screenshot else screenshot_from_match(args.match_id)
    image = Image.open(screenshot).convert("RGB")
    _game_mode, team_size, _blue_rows, _red_rows, _confidence, details = detect_game_mode(image)
    crop = crop_hero_icon(
        image,
        team=args.team,
        slot_index=args.slot,
        team_size=team_size,
        detection_details=details,
    )
    if crop is None:
        raise RuntimeError("Could not crop that hero slot from the screenshot.")

    default_label = (
        f"{screenshot.stem}_{args.team}_{args.slot}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    )
    output_path = save_custom_template(
        crop,
        hero=args.hero,
        label=args.label or default_label,
    )
    print(f"Saved template: {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

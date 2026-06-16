from __future__ import annotations

import argparse
import json
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

from PIL import Image

from database import insert_opening_scan, known_player_name_counts, opening_scan_players
from process_screenshot import detect_game_mode, latest_screenshot
from scoreboard_ocr import extract_scoreboard_players

MIN_SCAN_PLAYER_RATIO = 0.7
SCAN_OCR_TIMEOUT_SECONDS = 9.5


@dataclass(frozen=True)
class OpeningScanResult:
    scan_id: int
    screenshot_path: str
    width: int
    height: int
    game_mode: str
    team_size: Optional[int]
    scan_status: str
    scan_message: str
    players: list[dict]


def has_plausible_scan_name(player: dict) -> bool:
    name = str(player.get("player_name", "")).strip()
    if len(name) < 3:
        return False
    return any(character.isalpha() for character in name)


def validate_opening_scan(team_size: Optional[int], players: list[dict]) -> tuple[bool, str]:
    if team_size not in (5, 6):
        return False, "team size was not detected"

    minimum_players = max(team_size, round(team_size * 2 * MIN_SCAN_PLAYER_RATIO))
    if len(players) < minimum_players:
        return False, f"only {len(players)} of {team_size * 2} player rows were readable"

    counts_by_team = {
        "blue": sum(1 for player in players if player.get("team") == "blue"),
        "red": sum(1 for player in players if player.get("team") == "red"),
    }
    minimum_team_rows = max(2, team_size - 2)
    if counts_by_team["blue"] < minimum_team_rows or counts_by_team["red"] < minimum_team_rows:
        return False, f"team rows were incomplete: blue {counts_by_team['blue']}, red {counts_by_team['red']}"

    plausible_names = sum(1 for player in players if has_plausible_scan_name(player))
    if plausible_names < minimum_players:
        return False, f"only {plausible_names} player names looked valid"

    return True, "valid opening scan"


def edit_distance(left: str, right: str, max_distance: int = 2) -> int:
    if abs(len(left) - len(right)) > max_distance:
        return max_distance + 1

    previous = list(range(len(right) + 1))
    for left_index, left_char in enumerate(left, start=1):
        current = [left_index]
        row_minimum = current[0]
        for right_index, right_char in enumerate(right, start=1):
            cost = 0 if left_char == right_char else 1
            value = min(
                previous[right_index] + 1,
                current[right_index - 1] + 1,
                previous[right_index - 1] + cost,
            )
            current.append(value)
            row_minimum = min(row_minimum, value)
        if row_minimum > max_distance:
            return max_distance + 1
        previous = current
    return previous[-1]


def is_subsequence(shorter: str, longer: str) -> bool:
    iterator = iter(longer)
    return all(character in iterator for character in shorter)


def correct_scan_player_names(players: list[dict]) -> list[dict]:
    known_names = known_player_name_counts()
    corrected_players: list[dict] = []
    for player in players:
        name = str(player.get("player_name", "")).strip()
        normalized_name = name.upper()
        best_name = name
        best_score: tuple[int, int] | None = None
        for known in known_names:
            known_name = str(known.get("player_name", "")).strip()
            known_normalized = known_name.upper()
            known_matches = int(known.get("matches", 0) or 0)
            if not known_name:
                continue
            long_character_omission = (
                len(normalized_name) >= 8
                and 1 <= len(known_normalized) - len(normalized_name) <= 2
                and is_subsequence(normalized_name, known_normalized)
            )
            prefix_extension = (
                len(normalized_name) >= 4
                and 1 <= len(known_normalized) - len(normalized_name) <= 3
                and known_normalized.startswith(normalized_name)
            )
            max_distance = 3 if prefix_extension else 2 if long_character_omission else 1
            distance = edit_distance(normalized_name, known_normalized, max_distance=max_distance)
            if distance > max_distance:
                continue
            if known_matches < 2:
                one_character_extension = (
                    len(known_normalized) - len(normalized_name) == 1
                    and (
                        known_normalized.startswith(normalized_name)
                        or (len(normalized_name) >= 5 and known_normalized.endswith(normalized_name))
                    )
                )
                suffix_extension = (
                    1 <= len(known_normalized) - len(normalized_name) <= 4
                    and len(normalized_name) >= 5
                    and known_normalized.endswith(normalized_name)
                )
                digit_name_substitution = (
                    distance <= 1
                    and any(character.isdigit() for character in normalized_name)
                    and any(character.isdigit() for character in known_normalized)
                )
                allowed_single_match_correction = (
                    one_character_extension
                    or suffix_extension
                    or digit_name_substitution
                    or long_character_omission
                    or prefix_extension
                )
                if not allowed_single_match_correction:
                    continue
            score = (known_matches, -distance)
            if best_score is None or score > best_score:
                best_name = known_name
                best_score = score

        corrected = dict(player)
        corrected["player_name"] = best_name
        corrected_players.append(corrected)
    return corrected_players


def process_opening_scan(path: Path) -> OpeningScanResult:
    image = Image.open(path)
    width, height = image.size
    captured_at = datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat()
    game_mode, team_size, _blue_rows, _red_rows, _confidence, _details = detect_game_mode(image)
    scan_deadline = time.monotonic() + SCAN_OCR_TIMEOUT_SECONDS
    players, scan_message = extract_scoreboard_players(
        image,
        team_size=team_size,
        detection_details=_details,
        include_stats=False,
        fast_names=True,
        deadline=scan_deadline,
    )
    player_dicts = [asdict(player) for player in players if player.player_name.strip()]
    player_dicts = correct_scan_player_names(player_dicts)
    is_valid_scan, validation_message = validate_opening_scan(team_size, player_dicts)
    if is_valid_scan:
        scan_status = "ok"
        stored_players = player_dicts
    else:
        scan_status = "ocr_partial" if player_dicts else "ocr_empty"
        scan_message = f"{validation_message}. {scan_message}"
        stored_players = player_dicts if player_dicts else []

    scan_id = insert_opening_scan(
        screenshot_path=path,
        captured_at=captured_at,
        width=width,
        height=height,
        game_mode=game_mode,
        team_size=team_size,
        scan_status=scan_status,
        scan_message=scan_message,
        players=stored_players,
    )

    return OpeningScanResult(
        scan_id=scan_id,
        screenshot_path=str(path),
        width=width,
        height=height,
        game_mode=game_mode,
        team_size=team_size,
        scan_status=scan_status,
        scan_message=scan_message,
        players=[dict(row) for row in opening_scan_players(scan_id)],
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Process a match-start screenshot for player history.")
    parser.add_argument("screenshot", nargs="?", help="Screenshot path. Defaults to latest screenshot.")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    path = Path(args.screenshot) if args.screenshot else latest_screenshot()
    result = process_opening_scan(path)
    print(json.dumps(asdict(result), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

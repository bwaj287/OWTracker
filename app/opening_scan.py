from __future__ import annotations

import argparse
import json
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from PIL import Image

from database import insert_opening_scan, known_player_name_counts, latest_opening_scans, opening_scan_players
from process_screenshot import detect_game_mode, latest_screenshot, should_use_known_name
from scoreboard_ocr import extract_scoreboard_players

MIN_SCAN_PLAYER_RATIO = 0.7
SCAN_OCR_TIMEOUT_SECONDS = 9.5
SCAN_RESCAN_MAX_AGE_MINUTES = 12
COMPLETE_SCAN_STATUSES = {"ok", "name_check"}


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
    confidence = player.get("player_confidence")
    if confidence is not None:
        try:
            if float(confidence) <= 0.05:
                return False
        except (TypeError, ValueError):
            pass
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


def scan_is_complete(team_size: Optional[int], players: list[dict]) -> bool:
    if team_size not in (5, 6):
        return False
    counts_by_team = {
        "blue": sum(1 for player in players if player.get("team") == "blue"),
        "red": sum(1 for player in players if player.get("team") == "red"),
    }
    return counts_by_team["blue"] >= team_size and counts_by_team["red"] >= team_size


def parse_scan_time(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed


def latest_related_scan(
    *,
    captured_at: str,
    game_mode: str,
    team_size: Optional[int],
) -> dict | None:
    current_time = parse_scan_time(captured_at)
    if current_time is None:
        return None

    for row in latest_opening_scans(8):
        if str(row["game_mode"]) != game_mode:
            continue
        if team_size is not None and row["team_size"] is not None and int(row["team_size"]) != team_size:
            continue
        previous_time = parse_scan_time(str(row["captured_at"]))
        if previous_time is None:
            continue
        if previous_time > current_time:
            continue
        if current_time - previous_time > timedelta(minutes=SCAN_RESCAN_MAX_AGE_MINUTES):
            continue
        players = [dict(player) for player in opening_scan_players(int(row["id"]))]
        if not players:
            continue
        return {
            "id": int(row["id"]),
            "scan_status": str(row["scan_status"]),
            "captured_at": str(row["captured_at"]),
            "players": players,
        }
    return None


def normalized_name(value: str) -> str:
    return value.strip().upper()


def is_latin_name(value: str) -> bool:
    return any(character.isalpha() for character in value) and not any(
        "\u4e00" <= character <= "\u9fff" for character in value
    )


def scan_names_similar(left: str, right: str) -> bool:
    left_name = normalized_name(left)
    right_name = normalized_name(right)
    if not left_name or not right_name:
        return False
    if left_name == right_name:
        return True
    if len(left_name) >= 4 and len(right_name) >= 4 and (left_name in right_name or right_name in left_name):
        return True
    if min(len(left_name), len(right_name)) >= 5:
        return edit_distance(left_name, right_name, max_distance=2) <= 2
    return False


def choose_scan_name(current: dict | None, previous: dict | None) -> tuple[dict | None, str | None]:
    if current is None:
        return previous, None
    if previous is None:
        return current, None

    current_name = str(current.get("player_name", "")).strip()
    previous_name = str(previous.get("player_name", "")).strip()
    if not previous_name or current_name == previous_name:
        return current, None
    if not current_name:
        return previous, None

    current_latin = is_latin_name(current_name)
    previous_latin = is_latin_name(previous_name)
    current_normalized = normalized_name(current_name)
    previous_normalized = normalized_name(previous_name)

    if previous_latin and not current_latin:
        chosen = dict(previous)
        return chosen, f"{current_name}->{previous_name}"
    if current_latin and not previous_latin:
        return current, f"{previous_name}->{current_name}"

    if current_latin and previous_latin:
        if current_normalized in previous_normalized and len(previous_name) > len(current_name):
            return dict(previous), f"{current_name}->{previous_name}"
        if previous_normalized in current_normalized and len(current_name) > len(previous_name):
            return current, f"{previous_name}->{current_name}"

    current_confidence = float(current.get("player_confidence") or 0.0)
    previous_confidence = float(previous.get("player_confidence") or 0.0)
    if previous_confidence >= current_confidence + 0.10 and scan_names_similar(current_name, previous_name):
        return dict(previous), f"{current_name}->{previous_name}"
    return current, None


def merge_with_related_scan(
    *,
    captured_at: str,
    game_mode: str,
    team_size: Optional[int],
    players: list[dict],
    scan_status: str,
    scan_message: str,
) -> tuple[list[dict], str, str]:
    previous_scan = latest_related_scan(captured_at=captured_at, game_mode=game_mode, team_size=team_size)
    if previous_scan is None:
        return players, scan_status, scan_message

    previous_players = previous_scan["players"]
    previous_complete = (
        previous_scan["scan_status"] in COMPLETE_SCAN_STATUSES
        and scan_is_complete(team_size, previous_players)
    )
    current_complete = scan_status in COMPLETE_SCAN_STATUSES and scan_is_complete(team_size, players)

    previous_by_slot = {
        (str(player.get("team")), int(player.get("slot_index") or 0)): player
        for player in previous_players
    }
    current_by_slot = {
        (str(player.get("team")), int(player.get("slot_index") or 0)): player
        for player in players
    }
    if not current_by_slot:
        return players, scan_status, scan_message

    same_slot_overlap = 0
    for key, current_player in current_by_slot.items():
        previous_player = previous_by_slot.get(key)
        if previous_player is None:
            continue
        if scan_names_similar(
            str(current_player.get("player_name", "")),
            str(previous_player.get("player_name", "")),
        ):
            same_slot_overlap += 1
    overlap_floor = max(2, min(team_size or 5, len(current_by_slot), len(previous_by_slot)) // 2)
    if current_by_slot and same_slot_overlap < overlap_floor:
        return players, scan_status, scan_message

    all_keys = sorted(
        set(previous_by_slot) | set(current_by_slot),
        key=lambda item: (0 if item[0] == "blue" else 1, item[1]),
    )

    merged_players: list[dict] = []
    corrections: list[str] = []
    fills = 0
    for key in all_keys:
        current_player = current_by_slot.get(key)
        previous_player = previous_by_slot.get(key)
        chosen, correction = choose_scan_name(current_player, previous_player)
        if chosen is None:
            continue
        if current_player is None and previous_player is not None:
            fills += 1
        if correction:
            corrections.append(f"{key[0]}{key[1]}:{correction}")
        merged_players.append(dict(chosen))

    if not merged_players:
        return players, scan_status, scan_message

    merged_valid, merged_validation = validate_opening_scan(team_size, merged_players)
    if previous_complete and current_complete:
        if corrections:
            preview = ", ".join(corrections[:4])
            suffix = "" if len(corrections) <= 4 else f", +{len(corrections) - 4} more"
            return (
                merged_players,
                "name_check",
                f"Name check against scan #{previous_scan['id']}: {preview}{suffix}. {scan_message}",
            )
        return (
            merged_players,
            "ok",
            f"Name check passed against scan #{previous_scan['id']}. {scan_message}",
        )

    if fills or corrections or (merged_valid and not current_complete):
        status = "ok" if merged_valid else scan_status
        action = "Supplemented" if not previous_complete else "Reused complete"
        details = []
        if fills:
            details.append(f"filled {fills} missing slot(s)")
        if corrections:
            preview = ", ".join(corrections[:3])
            suffix = "" if len(corrections) <= 3 else f", +{len(corrections) - 3} more"
            details.append(f"name fixes {preview}{suffix}")
        if merged_valid and not current_complete:
            details.append(merged_validation)
        detail_text = "; ".join(details) or "merged roster evidence"
        return (
            merged_players,
            status,
            f"{action} from scan #{previous_scan['id']}: {detail_text}. {scan_message}",
        )

    return players, scan_status, scan_message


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
            if not known_name or not should_use_known_name(normalized_name, known_normalized, known_matches):
                continue
            distance_limit = min(6, max(2, abs(len(known_normalized) - len(normalized_name))))
            distance = edit_distance(normalized_name, known_normalized, max_distance=distance_limit)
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
    player_dicts = [player for player in player_dicts if has_plausible_scan_name(player)]
    is_valid_scan, validation_message = validate_opening_scan(team_size, player_dicts)
    if is_valid_scan:
        scan_status = "ok"
        stored_players = player_dicts
    else:
        scan_status = "ocr_partial" if player_dicts else "ocr_empty"
        scan_message = f"{validation_message}. {scan_message}"
        stored_players = player_dicts if player_dicts else []

    stored_players, scan_status, scan_message = merge_with_related_scan(
        captured_at=captured_at,
        game_mode=game_mode,
        team_size=team_size,
        players=stored_players,
        scan_status=scan_status,
        scan_message=scan_message,
    )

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

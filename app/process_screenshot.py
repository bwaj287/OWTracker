from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Optional

import numpy as np
from PIL import Image

from database import (
    find_match_by_fingerprint,
    find_near_duplicate_match,
    insert_match,
    known_player_name_counts,
    latest_matches,
    match_fingerprint,
)
from scoreboard_ocr import extract_scoreboard_players


BASE_DIR = Path(__file__).resolve().parents[1]
SCREENSHOTS_DIR = BASE_DIR / "screenshots"
MIN_VALID_PLAYER_RATIO = 0.5


@dataclass(frozen=True)
class TeamBand:
    team: str
    top: int
    bottom: int
    height: int
    mean_fraction: float


@dataclass(frozen=True)
class ProcessResult:
    match_id: Optional[int]
    screenshot_path: str
    width: int
    height: int
    game_mode: str
    team_size: Optional[int]
    blue_rows: Optional[int]
    red_rows: Optional[int]
    mode_confidence: float
    players_read: int
    ocr_message: str
    detection_details: dict
    stored: bool
    duplicate_match_id: Optional[int]


def latest_screenshot() -> Path:
    images = [
        path
        for path in SCREENSHOTS_DIR.iterdir()
        if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".bmp"}
    ]
    if not images:
        raise FileNotFoundError(f"No screenshots found in {SCREENSHOTS_DIR}")
    return max(images, key=lambda path: path.stat().st_mtime)


def find_color_band(
    image_array: np.ndarray,
    *,
    team: str,
    x_left: int,
    x_right: int,
) -> Optional[TeamBand]:
    roi = image_array[:, x_left:x_right, :].astype(np.int16)
    red = roi[:, :, 0]
    green = roi[:, :, 1]
    blue = roi[:, :, 2]

    if team == "blue":
        mask = (green > 120) & (blue > 120) & (red < 110) & ((green + blue - red) > 250)
    elif team == "red":
        mask = (red > 130) & (green < 110) & ((red - green) > 65)
    else:
        raise ValueError(f"Unknown team: {team}")

    fraction_by_y = mask.mean(axis=1)
    threshold = 0.22
    min_height = max(35, round(image_array.shape[0] * 0.025))
    bands: list[TeamBand] = []
    start: Optional[int] = None

    for y, fraction in enumerate(fraction_by_y):
        if fraction > threshold and start is None:
            start = y
        elif (fraction <= threshold or y == len(fraction_by_y) - 1) and start is not None:
            end = y - 1 if fraction <= threshold else y
            height = end - start + 1
            if height >= min_height:
                bands.append(
                    TeamBand(
                        team=team,
                        top=start,
                        bottom=end,
                        height=height,
                        mean_fraction=float(fraction_by_y[start : end + 1].mean()),
                    )
                )
            start = None

    if not bands:
        return None

    max_merge_gap = max(6, round(image_array.shape[0] * 0.008))
    merged_bands: list[TeamBand] = []
    for band in bands:
        if merged_bands and band.top - merged_bands[-1].bottom <= max_merge_gap:
            previous = merged_bands[-1]
            top = previous.top
            bottom = band.bottom
            merged_bands[-1] = TeamBand(
                team=team,
                top=top,
                bottom=bottom,
                height=bottom - top + 1,
                mean_fraction=float(fraction_by_y[top : bottom + 1].mean()),
            )
        else:
            merged_bands.append(band)

    bands = merged_bands

    return max(bands, key=lambda band: band.height * band.mean_fraction)


def estimate_band_x_extent(image_array: np.ndarray, band: Optional[TeamBand]) -> Optional[dict]:
    if band is None:
        return None

    roi = image_array[band.top : band.bottom + 1, :, :].astype(np.int16)
    red = roi[:, :, 0]
    green = roi[:, :, 1]
    blue = roi[:, :, 2]

    if band.team == "blue":
        mask = (green > 120) & (blue > 120) & (red < 110) & ((green + blue - red) > 250)
    elif band.team == "red":
        mask = (red > 130) & (green < 110) & ((red - green) > 65)
    else:
        return None

    fraction_by_x = mask.mean(axis=0)
    columns = np.flatnonzero(fraction_by_x > 0.12)
    if columns.size == 0:
        return None

    left = int(columns[0])
    right = int(columns[-1])
    width = int(image_array.shape[1])
    return {
        "left": left,
        "right": right,
        "left_ratio": left / width,
        "right_ratio": right / width,
        "mean_fraction": float(fraction_by_x[left : right + 1].mean()),
    }


def estimate_rows_from_band(band: Optional[TeamBand], image_height: int) -> tuple[Optional[int], float]:
    if band is None:
        return None, 0.0

    # OW scoreboard rows in the current UI are about 6% of screen height.
    # This is intentionally stored as a heuristic; real 6v6 screenshots can tune it later.
    expected_row_height_ratio = 0.060
    raw_count = (band.height / image_height) / expected_row_height_ratio
    rounded = int(round(raw_count))

    if rounded not in (4, 5, 6):
        return None, max(0.0, 1.0 - abs(raw_count - rounded))

    confidence = max(0.0, 1.0 - abs(raw_count - rounded) / 0.35)
    confidence = min(confidence, band.mean_fraction)
    return rounded, float(confidence)


def detect_game_mode(image: Image.Image) -> tuple[str, Optional[int], Optional[int], Optional[int], float, dict]:
    array = np.asarray(image.convert("RGB"))
    height, width, _ = array.shape
    x_left = round(width * 0.25)
    x_right = round(width * 0.75)

    blue_band = find_color_band(array, team="blue", x_left=x_left, x_right=x_right)
    red_band = find_color_band(array, team="red", x_left=x_left, x_right=x_right)
    blue_rows, blue_confidence = estimate_rows_from_band(blue_band, height)
    red_rows, red_confidence = estimate_rows_from_band(red_band, height)
    layout = "standard_scoreboard"

    if blue_band and red_band and red_rows in (5, 6):
        blue_is_truncated = blue_rows not in (5, 6) and blue_band.height < red_band.height * 0.65
        looks_like_ingame = blue_band.top < height * 0.20 or red_band.top < height * 0.58
        if blue_is_truncated and looks_like_ingame:
            # In the in-match scoreboard, hero/skill icons can split the blue
            # color mask. Use the intact red block height to recover row slices.
            blue_band = replace(
                blue_band,
                bottom=blue_band.top + red_band.height - 1,
                height=red_band.height,
            )
            blue_rows = red_rows
            blue_confidence = min(red_confidence, blue_band.mean_fraction)
            layout = "ingame_scoreboard_v2"

    blue_x_extent = estimate_band_x_extent(array, blue_band)
    red_x_extent = estimate_band_x_extent(array, red_band)
    left_shifted_extents = [
        extent
        for extent in (blue_x_extent, red_x_extent)
        if extent and extent["left_ratio"] < 0.22 and extent["right_ratio"] < 0.66
    ]
    if layout == "standard_scoreboard" and len(left_shifted_extents) >= 2:
        # The in-match "hero info / scoreboard" tab opens a hero detail panel
        # on the right and compresses the scoreboard left. Its row colors are
        # still detected correctly, but player names live much farther left.
        layout = "hero_detail_panel_scoreboard"

    row_candidates = [rows for rows in (blue_rows, red_rows) if rows in (5, 6)]
    if blue_rows == red_rows and blue_rows in (5, 6):
        team_size = blue_rows
        game_mode = f"{team_size}v{team_size}"
        mode_confidence = round((blue_confidence + red_confidence) / 2, 3)
    elif row_candidates:
        team_size = max(set(row_candidates), key=row_candidates.count)
        game_mode = f"{team_size}v{team_size}"
        mode_confidence = round(max(blue_confidence, red_confidence) * 0.75, 3)
    else:
        team_size = None
        game_mode = "unknown"
        mode_confidence = 0.0

    details = {
        "method": "team_color_band_height_v1",
        "layout": layout,
        "scan_x_left": x_left,
        "scan_x_right": x_right,
        "blue_band": asdict(blue_band) if blue_band else None,
        "red_band": asdict(red_band) if red_band else None,
        "blue_rows": blue_rows,
        "red_rows": red_rows,
        "blue_x_extent": blue_x_extent,
        "red_x_extent": red_x_extent,
        "blue_confidence": blue_confidence,
        "red_confidence": red_confidence,
    }

    return game_mode, team_size, blue_rows, red_rows, mode_confidence, details


def has_plausible_player_name(player: dict) -> bool:
    name = str(player.get("player_name", "")).strip()
    if len(name) < 3:
        return False
    return any(character.isalpha() for character in name)


def has_plausible_stats(player: dict) -> bool:
    combat_limits = {
        "eliminations": 99,
        "assists": 99,
        "deaths": 50,
    }
    volume_limits = {
        "damage": 99999,
        "healing": 99999,
        "mitigation": 99999,
    }

    for field, limit in {**combat_limits, **volume_limits}.items():
        value = player.get(field)
        if value is None:
            continue
        try:
            numeric_value = int(value)
        except (TypeError, ValueError):
            return False
        if numeric_value < 0 or numeric_value > limit:
            return False
    return True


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


def should_use_known_name(normalized_name: str, known_normalized: str, known_matches: int) -> bool:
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
    if known_matches >= 2:
        return distance <= max_distance

    if known_matches < 1:
        return False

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
    return (
        one_character_extension
        or suffix_extension
        or digit_name_substitution
        or long_character_omission
        or prefix_extension
    )


def correct_scoreboard_player_names(players: list[dict]) -> list[dict]:
    known_names = known_player_name_counts()
    corrected_players: list[dict] = []
    for player in players:
        name = str(player.get("player_name", "")).strip()
        normalized_name = name.upper()
        best_name = name
        best_score: tuple[int, int, int] | None = None
        for known in known_names:
            known_name = str(known.get("player_name", "")).strip()
            known_normalized = known_name.upper()
            known_matches = int(known.get("matches", 0) or 0)
            if not known_name or not should_use_known_name(normalized_name, known_normalized, known_matches):
                continue
            distance = edit_distance(normalized_name, known_normalized, max_distance=2)
            score = (known_matches, -distance, len(known_name))
            if best_score is None or score > best_score:
                best_name = known_name
                best_score = score

        corrected = dict(player)
        corrected["player_name"] = best_name
        corrected_players.append(corrected)
    return corrected_players


def is_valid_scoreboard_read(team_size: Optional[int], players: list[dict]) -> tuple[bool, str]:
    if team_size not in (5, 6):
        return False, "team size was not detected"

    minimum_players = max(team_size, int(team_size * 2 * MIN_VALID_PLAYER_RATIO))
    if len(players) < minimum_players:
        return False, f"only {len(players)} of {team_size * 2} player rows were readable"

    counts_by_team = {
        "blue": sum(1 for player in players if player.get("team") == "blue"),
        "red": sum(1 for player in players if player.get("team") == "red"),
    }
    minimum_team_rows = max(1, team_size - 3)
    if counts_by_team["blue"] < minimum_team_rows or counts_by_team["red"] < minimum_team_rows:
        return False, f"team rows were incomplete: blue {counts_by_team['blue']}, red {counts_by_team['red']}"

    plausible_names = sum(1 for player in players if has_plausible_player_name(player))
    if plausible_names < minimum_players:
        return False, f"only {plausible_names} player names looked valid"

    plausible_stat_rows = sum(1 for player in players if has_plausible_stats(player))
    if plausible_stat_rows < minimum_players:
        return False, f"only {plausible_stat_rows} player stat rows looked valid"

    return True, "valid scoreboard"


def process_and_store_screenshot(path: Path) -> ProcessResult:
    image = Image.open(path)
    width, height = image.size
    captured_at = datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat()
    game_mode, team_size, blue_rows, red_rows, confidence, details = detect_game_mode(image)
    players, ocr_message = extract_scoreboard_players(
        image,
        team_size=team_size,
        detection_details=details,
        include_stats=True,
        include_heroes=True,
    )
    player_dicts = [asdict(player) for player in players if player.player_name.strip()]
    player_dicts = correct_scoreboard_player_names(player_dicts)

    is_valid_scoreboard, validation_message = is_valid_scoreboard_read(team_size, player_dicts)
    match_id = None
    duplicate_match_id = None
    stored = False
    if is_valid_scoreboard:
        fingerprint = match_fingerprint(
            game_mode=game_mode,
            team_size=team_size,
            players=player_dicts,
        )
        duplicate = find_match_by_fingerprint(fingerprint)
        if duplicate is not None:
            duplicate_match_id = int(duplicate["id"])
            match_id = duplicate_match_id
            ocr_message = f"Duplicate ignored: already stored as match #{duplicate_match_id}."
        else:
            near_duplicate = find_near_duplicate_match(
                game_mode=game_mode,
                team_size=team_size,
                players=player_dicts,
            )
            if near_duplicate is not None:
                duplicate_match_id = int(near_duplicate["id"])
                match_id = duplicate_match_id
                ocr_message = (
                    f"Near-duplicate ignored: overlaps an existing scoreboard as match #{duplicate_match_id}."
                )
            else:
                match_id = insert_match(
                    screenshot_path=path,
                    captured_at=captured_at,
                    width=width,
                    height=height,
                    game_mode=game_mode,
                    team_size=team_size,
                    blue_rows=blue_rows,
                    red_rows=red_rows,
                    mode_confidence=confidence,
                    detection_details=details,
                    fingerprint=fingerprint,
                    players=player_dicts,
                )
                stored = True
    else:
        ocr_message = (
            f"Not stored: no valid scoreboard detected ({validation_message}). {ocr_message}"
        )

    return ProcessResult(
        match_id=match_id,
        screenshot_path=str(path),
        width=width,
        height=height,
        game_mode=game_mode,
        team_size=team_size,
        blue_rows=blue_rows,
        red_rows=red_rows,
        mode_confidence=confidence,
        players_read=len(player_dicts),
        ocr_message=ocr_message,
        detection_details=details,
        stored=stored,
        duplicate_match_id=duplicate_match_id,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Process OWTracker screenshots into the local database.")
    parser.add_argument("screenshot", nargs="?", help="Screenshot path. Defaults to latest screenshot.")
    parser.add_argument("--latest", action="store_true", help="Print latest database rows after processing.")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    screenshot = Path(args.screenshot) if args.screenshot else latest_screenshot()
    result = process_and_store_screenshot(screenshot)
    print(json.dumps(asdict(result), ensure_ascii=False, indent=2))

    if args.latest:
        print("\nLatest matches:")
        for row in latest_matches():
            print(dict(row))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

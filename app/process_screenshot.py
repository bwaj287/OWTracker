from __future__ import annotations

import argparse
import json
import math
import re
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
    latest_opening_scan_roster,
    latest_matches,
    match_fingerprint,
)
from scoreboard_ocr import extract_scoreboard_players


BASE_DIR = Path(__file__).resolve().parents[1]
SCREENSHOTS_DIR = BASE_DIR / "screenshots"
MIN_VALID_PLAYER_RATIO = 0.5
MAX_SCAN_NAME_BACKFILL_MINUTES = 45
MIN_SCAN_BACKFILL_VISIBLE_NAMES = 3
MIN_SCAN_BACKFILL_MATCH_RATIO = 0.60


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
    confidence = player.get("player_confidence")
    if confidence is not None:
        try:
            if float(confidence) <= 0.05:
                return False
        except (TypeError, ValueError):
            pass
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
    length_difference = len(known_normalized) - len(normalized_name)
    long_character_omission = (
        len(normalized_name) >= 8
        and 1 <= length_difference <= 2
        and is_subsequence(normalized_name, known_normalized)
    )
    prefix_extension = (
        1 <= length_difference <= 3
        and known_normalized.startswith(normalized_name)
        and (
            len(normalized_name) >= 4
            or (
                len(normalized_name) >= 7
                and any(character.isdigit() for character in known_normalized[len(normalized_name):])
            )
        )
    )
    suffix_extension = (
        1 <= length_difference <= 3
        and len(normalized_name) >= 7
        and known_normalized.endswith(normalized_name)
    )
    leading_character_omission = (
        length_difference == 1
        and len(normalized_name) >= 5
        and known_normalized.endswith(normalized_name)
    )
    max_distance = 1
    if prefix_extension or suffix_extension:
        max_distance = min(6, max(2, length_difference))
    elif long_character_omission:
        max_distance = 2
    distance = edit_distance(normalized_name, known_normalized, max_distance=max_distance)
    digit_name_substitution = (
        distance <= 1
        and any(character.isdigit() for character in normalized_name)
        and any(character.isdigit() for character in known_normalized)
    )
    same_length_substitution = (
        length_difference == 0
        and len(normalized_name) >= 5
        and distance <= 1
    )
    if known_matches >= 2:
        return (
            prefix_extension
            or suffix_extension
            or leading_character_omission
            or digit_name_substitution
            or long_character_omission
            or same_length_substitution
        ) and distance <= max_distance

    if known_matches < 1:
        return False

    one_character_extension = (
        length_difference == 1
        and (
            known_normalized.startswith(normalized_name)
            or (len(normalized_name) >= 7 and known_normalized.endswith(normalized_name))
        )
    )
    return (
        one_character_extension
        or suffix_extension
        or leading_character_omission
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
            distance_limit = min(6, max(2, abs(len(known_normalized) - len(normalized_name))))
            distance = edit_distance(normalized_name, known_normalized, max_distance=distance_limit)
            score = (known_matches, -distance, len(known_name))
            if best_score is None or score > best_score:
                best_name = known_name
                best_score = score

        corrected = dict(player)
        corrected["player_name"] = best_name
        corrected_players.append(corrected)
    return corrected_players


def normalize_name_for_scan_match(name: str) -> str:
    return re.sub(r"[^\w]", "", name, flags=re.UNICODE).upper()


def scan_names_match(left: str, right: str) -> bool:
    left_normalized = normalize_name_for_scan_match(left)
    right_normalized = normalize_name_for_scan_match(right)
    if not left_normalized or not right_normalized:
        return False
    if left_normalized == right_normalized:
        return True
    if min(len(left_normalized), len(right_normalized)) < 5:
        return False
    return edit_distance(left_normalized, right_normalized, max_distance=1) <= 1


def is_latin_name(value: str) -> bool:
    if bool(re.search(r"[\u4e00-\u9fff]", value)):
        return False
    for character in value:
        if not character.isalpha():
            continue
        try:
            import unicodedata

            if "LATIN" in unicodedata.name(character):
                return True
        except ValueError:
            if re.match(r"[A-Za-z]", character):
                return True
    return False


def should_replace_visible_name_with_scan(scoreboard_name: str, scan_name: str) -> bool:
    scoreboard_name = scoreboard_name.strip()
    scan_name = scan_name.strip()
    if not scoreboard_name or not scan_name or scoreboard_name == scan_name:
        return False

    scoreboard_latin = is_latin_name(scoreboard_name)
    scan_latin = is_latin_name(scan_name)
    if scoreboard_latin and not scan_latin:
        return False
    if scan_latin and not scoreboard_latin:
        return True
    if not scoreboard_latin or not scan_latin:
        return False

    scoreboard_normalized = normalize_name_for_scan_match(scoreboard_name)
    scan_normalized = normalize_name_for_scan_match(scan_name)
    if len(scan_normalized) > len(scoreboard_normalized) and scoreboard_normalized in scan_normalized:
        return True
    if len(scoreboard_normalized) > len(scan_normalized) and scan_normalized in scoreboard_normalized:
        return False
    if len(scan_normalized) >= 5 and len(scan_normalized) > len(scoreboard_normalized):
        distance_limit = min(3, len(scan_normalized) - len(scoreboard_normalized) + 1)
        return edit_distance(scoreboard_normalized, scan_normalized, max_distance=distance_limit) <= distance_limit
    return False


def backfill_names_from_latest_scan(
    players: list[dict],
    *,
    captured_at: str,
    game_mode: str,
    team_size: int | None,
) -> tuple[list[dict], str | None]:
    scan = latest_opening_scan_roster(
        captured_at=captured_at,
        game_mode=game_mode,
        team_size=team_size,
        max_age_minutes=MAX_SCAN_NAME_BACKFILL_MINUTES,
    )
    if scan is None:
        hidden_count = sum(1 for player in players if not has_plausible_player_name(player))
        if hidden_count:
            return players, "Skipped hidden-name backfill: no recent - scan was available."
        return players, None

    scan_rows: list[dict] = []
    for row in scan["players"]:
        player_name = str(row["player_name"]).strip()
        try:
            slot_index = int(row["slot_index"])
        except (TypeError, ValueError):
            continue
        scan_player = {"player_name": player_name}
        if has_plausible_player_name(scan_player):
            scan_rows.append(
                {
                    "team": str(row["team"]).strip().lower(),
                    "slot_index": slot_index,
                    "player_name": player_name,
                }
            )

    hidden_count = sum(1 for player in players if not has_plausible_player_name(player))
    visible_players = [player for player in players if has_plausible_player_name(player)]
    if len(visible_players) < MIN_SCAN_BACKFILL_VISIBLE_NAMES:
        if not hidden_count:
            return players, None
        return (
            players,
            f"Skipped scan #{scan['id']} name backfill: only {len(visible_players)} visible names in scoreboard.",
        )

    unmatched_scan_indexes = set(range(len(scan_rows)))
    visible_matches: list[dict] = []
    for player in visible_players:
        player_team = str(player.get("team", "")).strip().lower()
        player_name = str(player.get("player_name", "")).strip()
        best_index = None
        best_same_slot = False
        for index in sorted(unmatched_scan_indexes):
            scan_row = scan_rows[index]
            if scan_row["team"] != player_team:
                continue
            if not scan_names_match(player_name, scan_row["player_name"]):
                continue
            same_slot = int(player.get("slot_index") or 0) == int(scan_row["slot_index"])
            if best_index is None or (same_slot and not best_same_slot):
                best_index = index
                best_same_slot = same_slot
        if best_index is None:
            continue
        unmatched_scan_indexes.remove(best_index)
        visible_matches.append(
            {
                "team": player_team,
                "scoreboard_slot": int(player.get("slot_index") or 0),
                "scan_slot": int(scan_rows[best_index]["slot_index"]),
                "scan_index": best_index,
            }
        )

    required_matches = max(
        MIN_SCAN_BACKFILL_VISIBLE_NAMES,
        math.ceil(len(visible_players) * MIN_SCAN_BACKFILL_MATCH_RATIO),
    )
    if len(visible_matches) < required_matches:
        if not hidden_count:
            return players, None
        return (
            players,
            (
                f"Skipped scan #{scan['id']} name backfill: "
                f"{len(visible_matches)}/{len(visible_players)} visible names matched, need {required_matches}."
            ),
        )

    scan_rows_by_slot = {
        (str(row["team"]).strip().lower(), int(row["slot_index"])): row
        for row in scan_rows
    }
    trusted_scan_for_visible_corrections = (
        str(scan.get("scan_status", "")).strip() in {"ok", "name_check"}
        and team_size in (5, 6)
        and len(scan_rows) >= team_size * 2
    )
    visible_corrections: list[str] = []
    players_with_visible_corrections: list[dict] = []
    for player in players:
        corrected = dict(player)
        if trusted_scan_for_visible_corrections and has_plausible_player_name(player):
            team = str(player.get("team", "")).strip().lower()
            try:
                slot_index = int(player.get("slot_index"))
            except (TypeError, ValueError):
                slot_index = 0
            scan_row = scan_rows_by_slot.get((team, slot_index))
            if scan_row is not None:
                scoreboard_name = str(player.get("player_name", "")).strip()
                scan_name = str(scan_row["player_name"]).strip()
                if should_replace_visible_name_with_scan(scoreboard_name, scan_name):
                    corrected["player_name"] = scan_name
                    corrected["player_confidence"] = max(float(corrected.get("player_confidence") or 0.0), 0.95)
                    visible_corrections.append(f"{team}{slot_index}:{scoreboard_name}->{scan_name}")
        players_with_visible_corrections.append(corrected)

    if not hidden_count:
        if visible_corrections:
            preview = ", ".join(visible_corrections[:4])
            suffix = "" if len(visible_corrections) <= 4 else f", +{len(visible_corrections) - 4} more"
            return (
                players_with_visible_corrections,
                f"Corrected {len(visible_corrections)} visible name(s) from scan #{scan['id']}: {preview}{suffix}.",
            )
        return players_with_visible_corrections, None

    matched_scan_indexes = {int(match["scan_index"]) for match in visible_matches}
    missing_scan_rows_by_team: dict[str, list[dict]] = {"blue": [], "red": []}
    for index, scan_row in enumerate(scan_rows):
        if index in matched_scan_indexes:
            continue
        missing_scan_rows_by_team.setdefault(scan_row["team"], []).append(scan_row)

    visible_count_by_team = {
        team: sum(
            1 for player in visible_players
            if str(player.get("team", "")).strip().lower() == team
        )
        for team in ("blue", "red")
    }
    visible_match_count_by_team = {
        team: sum(1 for match in visible_matches if match["team"] == team)
        for team in ("blue", "red")
    }
    slot_mismatch_by_team = {
        team: any(
            match["team"] == team and match["scoreboard_slot"] != match["scan_slot"]
            for match in visible_matches
        )
        for team in ("blue", "red")
    }

    backfilled_players: list[dict] = []
    filled: list[str] = []
    skipped_ambiguous = 0
    hidden_by_team: dict[str, list[dict]] = {"blue": [], "red": []}
    for index, player in enumerate(players_with_visible_corrections):
        if not has_plausible_player_name(player):
            hidden_by_team.setdefault(str(player.get("team", "")).strip().lower(), []).append(
                {"index": index, "player": player}
            )

    replacements_by_index: dict[int, str] = {}
    skipped_low_team_confidence = 0
    for team, hidden_rows in hidden_by_team.items():
        if not hidden_rows:
            continue
        missing_scan_rows = missing_scan_rows_by_team.get(team, [])
        if not missing_scan_rows:
            continue

        team_visible_count = visible_count_by_team.get(team, 0)
        team_match_count = visible_match_count_by_team.get(team, 0)
        team_required_matches = max(2, math.ceil(team_visible_count * MIN_SCAN_BACKFILL_MATCH_RATIO))
        if team_visible_count < 2 or team_match_count < team_required_matches:
            skipped_low_team_confidence += len(hidden_rows)
            continue

        if len(hidden_rows) == 1 and len(missing_scan_rows) == 1:
            replacements_by_index[hidden_rows[0]["index"]] = str(missing_scan_rows[0]["player_name"])
            continue

        if slot_mismatch_by_team.get(team):
            skipped_ambiguous += len(hidden_rows)
            continue

        missing_by_slot = {
            int(row["slot_index"]): str(row["player_name"])
            for row in missing_scan_rows
        }
        for hidden in hidden_rows:
            try:
                slot_index = int(hidden["player"].get("slot_index"))
            except (TypeError, ValueError):
                slot_index = 0
            replacement_name = missing_by_slot.get(slot_index)
            if replacement_name:
                replacements_by_index[hidden["index"]] = replacement_name
            else:
                skipped_ambiguous += 1

    for index, player in enumerate(players_with_visible_corrections):
        corrected = dict(player)
        replacement_name = replacements_by_index.get(index)
        if replacement_name:
            try:
                slot_index = int(corrected.get("slot_index"))
            except (TypeError, ValueError):
                slot_index = 0
            team = str(corrected.get("team", "")).strip().lower()
            corrected["player_name"] = replacement_name
            corrected["player_confidence"] = max(float(corrected.get("player_confidence") or 0.0), 0.95)
            filled.append(f"{team}{slot_index}:{replacement_name}")
        backfilled_players.append(corrected)

    if not filled:
        if visible_corrections:
            preview = ", ".join(visible_corrections[:4])
            suffix = "" if len(visible_corrections) <= 4 else f", +{len(visible_corrections) - 4} more"
            return (
                backfilled_players,
                f"Corrected {len(visible_corrections)} visible name(s) from scan #{scan['id']}: {preview}{suffix}.",
            )
        if skipped_low_team_confidence:
            return (
                backfilled_players,
                (
                    f"Skipped scan #{scan['id']} name backfill: "
                    f"{skipped_low_team_confidence} hidden row(s) did not have enough same-team evidence."
                ),
            )
        if skipped_ambiguous:
            return (
                backfilled_players,
                f"Skipped scan #{scan['id']} name backfill: {skipped_ambiguous} hidden row(s) were ambiguous.",
            )
        return backfilled_players, None

    change_items = filled + visible_corrections
    preview = ", ".join(change_items[:4])
    suffix = "" if len(change_items) <= 4 else f", +{len(change_items) - 4} more"
    return (
        backfilled_players,
        f"Backfilled {len(filled)} hidden and corrected {len(visible_corrections)} visible name(s) from scan #{scan['id']}: {preview}{suffix}.",
    )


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
    player_dicts = [asdict(player) for player in players]
    player_dicts = correct_scoreboard_player_names(player_dicts)
    player_dicts, backfill_message = backfill_names_from_latest_scan(
        player_dicts,
        captured_at=captured_at,
        game_mode=game_mode,
        team_size=team_size,
    )
    player_dicts = correct_scoreboard_player_names(player_dicts)
    player_dicts = [player for player in player_dicts if has_plausible_player_name(player)]
    if backfill_message:
        ocr_message = f"{ocr_message} {backfill_message}"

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

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from PIL import Image, ImageEnhance, ImageOps

from database import (
    connect,
    debug_marks,
    delete_debug_mark,
    known_player_name_counts,
    latest_opening_scan_roster,
    update_match_player_name,
    update_opening_scan_player_name,
)
from process_screenshot import detect_game_mode, normalize_name_for_scan_match
from hdr_correction import normalize_hdr_for_ocr
from scoreboard_ocr import (
    choose_player_name_from_votes,
    extract_scoreboard_players,
    name_range_variants,
    name_ranges_for_layout,
)


BASE_DIR = Path(__file__).resolve().parents[1]
REPAIR_LOG_PATH = BASE_DIR / "data" / "marked_ocr_repair.jsonl"


@dataclass(frozen=True)
class RepairUpdate:
    context_type: str
    context_id: int
    team: str
    slot_index: int
    old_name: str
    new_name: str
    confidence: float
    evidence: str


@dataclass(frozen=True)
class RepairCandidateOption:
    name: str
    confidence: float
    score: float
    votes: int
    known_matches: int
    sources: tuple[str, ...]


@dataclass(frozen=True)
class RepairSuggestion:
    mark_id: int
    context_type: str
    context_id: int
    team: str
    slot_index: int
    stored_name: str
    reason: str
    candidates: list[RepairCandidateOption]


@dataclass
class RepairReport:
    checked_marks: int = 0
    cleared_marks: int = 0
    updated_names: int = 0
    updates: list[RepairUpdate] = field(default_factory=list)
    suggestions: list[RepairSuggestion] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class AggregatedCandidate:
    name: str
    best_confidence: float
    average_confidence: float
    votes: int
    sources: tuple[str, ...]
    known_matches: int

    @property
    def score(self) -> float:
        vote_bonus = min(0.16, max(0, self.votes - 1) * 0.04)
        known_bonus = min(0.12, self.known_matches * 0.03)
        scan_bonus = 0.08 if any(source.startswith("scan") for source in self.sources) else 0.0
        match_bonus = 0.08 if any(source.startswith("match") for source in self.sources) else 0.0
        return self.average_confidence + vote_bonus + known_bonus + scan_bonus + match_bonus


def image_variants(image: Image.Image) -> list[tuple[str, Image.Image]]:
    rgb = image.convert("RGB")
    autocontrast = ImageOps.autocontrast(rgb, cutoff=1)
    return [
        ("raw", rgb),
        ("autocontrast", autocontrast),
        ("dim", ImageEnhance.Brightness(autocontrast).enhance(0.72)),
        ("bright", ImageEnhance.Brightness(autocontrast).enhance(1.18)),
        ("contrast", ImageEnhance.Contrast(autocontrast).enhance(1.65)),
        ("sharp", ImageEnhance.Sharpness(autocontrast).enhance(1.8)),
    ]


def known_name_map() -> dict[str, int]:
    output: dict[str, int] = {}
    for row in known_player_name_counts():
        name = str(row.get("player_name", "")).strip()
        if not name:
            continue
        output[normalize_name_for_scan_match(name)] = int(row.get("matches", 0) or 0)
    return output


def add_candidate(
    candidates: dict[tuple[str, int], dict[str, list[tuple[float, str]]]],
    *,
    team: str,
    slot_index: int,
    name: str,
    confidence: float,
    source: str,
) -> None:
    clean_name = name.strip()
    if not clean_name:
        return
    candidates[(team, slot_index)][clean_name].append((float(confidence), source))


def aggregate_candidates(
    raw_candidates: dict[str, list[tuple[float, str]]],
    known_names: dict[str, int],
) -> list[AggregatedCandidate]:
    aggregated: list[AggregatedCandidate] = []
    for name, items in raw_candidates.items():
        confidences = [confidence for confidence, _source in items]
        sources = tuple(source for _confidence, source in items)
        aggregated.append(
            AggregatedCandidate(
                name=name,
                best_confidence=max(confidences),
                average_confidence=sum(confidences) / len(confidences),
                votes=len(items),
                sources=sources,
                known_matches=known_names.get(normalize_name_for_scan_match(name), 0),
            )
        )
    return sorted(
        aggregated,
        key=lambda item: (item.score, item.best_confidence, item.votes, len(item.name)),
        reverse=True,
    )


def parse_timestamp(value: object) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def add_nearby_match_candidates(
    candidates: dict[tuple[str, int], dict[str, list[tuple[float, str]]]],
    *,
    captured_at: object,
    team_size: int | None,
    target_slot: tuple[str, int] | None,
    max_age_minutes: int = 75,
) -> None:
    scan_time = parse_timestamp(captured_at)
    if scan_time is None:
        return
    window_start = scan_time - timedelta(minutes=max_age_minutes)
    window_end = scan_time + timedelta(minutes=max_age_minutes)

    with connect() as connection:
        rows = connection.execute(
            """
            SELECT
                matches.id AS match_id,
                matches.captured_at,
                player_slots.team,
                player_slots.slot_index,
                player_slots.player_name
            FROM matches
            JOIN player_slots ON player_slots.match_id = matches.id
            WHERE (? IS NULL OR matches.team_size = ?)
              AND player_slots.player_name IS NOT NULL
              AND trim(player_slots.player_name) <> ''
            ORDER BY matches.id DESC
            LIMIT 500
            """,
            (team_size, team_size),
        ).fetchall()

    for row in rows:
        match_time = parse_timestamp(row["captured_at"])
        if match_time is None or match_time < window_start or match_time > window_end:
            continue
        key = (str(row["team"]), int(row["slot_index"]))
        if target_slot is not None and key != target_slot:
            continue
        add_candidate(
            candidates,
            team=key[0],
            slot_index=key[1],
            name=str(row["player_name"]),
            confidence=0.94,
            source=f"match:{row['match_id']}",
        )


def read_target_slot_name(
    image: Image.Image,
    *,
    team_size: int | None,
    detection_details: dict[str, Any],
    team: str,
    slot_index: int,
) -> tuple[str | None, float]:
    if team_size not in (5, 6):
        return None, 0.0
    band = detection_details.get(f"{team}_band")
    if not isinstance(band, dict):
        return None, 0.0

    width, _height = image.size
    layout_name = str(detection_details.get("layout") or "standard_scoreboard")
    top = int(band["top"])
    band_height = int(band["height"])
    row_count = int(detection_details.get(f"{team}_rows") or team_size)
    row_height = band_height / row_count
    row_top = round(top + (slot_index - 1) * row_height)
    row_bottom = round(top + slot_index * row_height)
    inset = max(4, round(row_height * 0.06))
    if layout_name == "hero_detail_panel_scoreboard":
        name_bottom = row_bottom - inset
    else:
        name_bottom = min(row_bottom - inset, round(row_top + row_height * 0.80))

    hdr_image = normalize_hdr_for_ocr(image)
    crop_pairs = []
    for name_x1_ratio, name_x2_ratio in name_ranges_for_layout(layout_name):
        vertical_ranges = []
        if layout_name != "hero_detail_panel_scoreboard":
            name_only_bottom = min(row_bottom - inset, round(row_top + row_height * 0.54))
            if name_only_bottom > row_top + inset + 8:
                vertical_ranges.append(("name_only", name_only_bottom))
        vertical_ranges.append(("main", name_bottom))
        full_name_bottom = row_bottom - inset
        if full_name_bottom > name_bottom + 2:
            vertical_ranges.append(("full", full_name_bottom))
        for vertical_label, y_bottom in vertical_ranges:
            for label, x1_ratio, x2_ratio in name_range_variants(
                name_x1_ratio,
                name_x2_ratio,
                fast=False,
            ):
                name_box = (
                    max(0, round(width * x1_ratio)),
                    row_top + inset,
                    min(width, round(width * x2_ratio)),
                    y_bottom,
                )
                if name_box[2] <= name_box[0] or name_box[3] <= name_box[1]:
                    continue
                crop_pairs.append(
                    (
                        f"{vertical_label}_{label}",
                        image.crop(name_box),
                        hdr_image.crop(name_box),
                    )
                )
    return choose_player_name_from_votes(crop_pairs, fast=False)


def collect_target_slot_candidates(
    image: Image.Image,
    *,
    team_size: int | None,
    detection_details: dict[str, Any],
    target_slot: tuple[str, int],
) -> dict[tuple[str, int], dict[str, list[tuple[float, str]]]]:
    candidates: dict[tuple[str, int], dict[str, list[tuple[float, str]]]] = defaultdict(lambda: defaultdict(list))
    team, slot_index = target_slot
    for label, variant in image_variants(image):
        name, confidence = read_target_slot_name(
            variant,
            team_size=team_size,
            detection_details=detection_details,
            team=team,
            slot_index=slot_index,
        )
        if name:
            add_candidate(
                candidates,
                team=team,
                slot_index=slot_index,
                name=name,
                confidence=confidence,
                source=f"ocr:{label}",
            )
    return candidates


def collect_match_candidates(
    match_id: int,
    *,
    target_slot: tuple[str, int] | None = None,
) -> tuple[dict[tuple[str, int], dict[str, list[tuple[float, str]]]], str | None]:
    with connect() as connection:
        match = connection.execute(
            """
            SELECT captured_at, screenshot_path, game_mode, team_size, detection_details
            FROM matches
            WHERE id = ?
            """,
            (match_id,),
        ).fetchone()
    if match is None:
        return {}, f"match #{match_id} no longer exists"

    screenshot_path = Path(str(match["screenshot_path"]))
    if not screenshot_path.exists():
        return {}, f"match #{match_id} screenshot is missing"

    details = json.loads(str(match["detection_details"]))
    team_size = int(match["team_size"] or 0) or None
    image = Image.open(screenshot_path).convert("RGB")
    if target_slot is not None:
        candidates = collect_target_slot_candidates(
            image,
            team_size=team_size,
            detection_details=details,
            target_slot=target_slot,
        )
    else:
        candidates = defaultdict(lambda: defaultdict(list))
        for label, variant in image_variants(image):
            players, _message = extract_scoreboard_players(
                variant,
                team_size=team_size,
                detection_details=details,
                include_stats=False,
                include_heroes=False,
                fast_names=False,
            )
            for player in players:
                add_candidate(
                    candidates,
                    team=player.team,
                    slot_index=player.slot_index,
                    name=player.player_name,
                    confidence=player.player_confidence,
                    source=f"ocr:{label}",
                )

    scan = latest_opening_scan_roster(
        captured_at=str(match["captured_at"]),
        game_mode=str(match["game_mode"]),
        team_size=team_size,
        max_age_minutes=45,
    )
    if scan is not None:
        for row in scan["players"]:
            try:
                slot_index = int(row["slot_index"])
            except (TypeError, ValueError):
                continue
            row_key = (str(row["team"]), slot_index)
            if target_slot is not None and row_key != target_slot:
                continue
            add_candidate(
                candidates,
                team=row_key[0],
                slot_index=slot_index,
                name=str(row["player_name"]),
                confidence=0.95,
                source=f"scan:{scan['id']}",
            )

    return candidates, None


def collect_scan_candidates(
    scan_id: int,
    *,
    target_slot: tuple[str, int] | None = None,
) -> tuple[dict[tuple[str, int], dict[str, list[tuple[float, str]]]], str | None]:
    with connect() as connection:
        scan = connection.execute(
            """
            SELECT captured_at, screenshot_path, team_size
            FROM opening_scans
            WHERE id = ?
            """,
            (scan_id,),
        ).fetchone()
    if scan is None:
        return {}, f"scan #{scan_id} no longer exists"

    screenshot_path = Path(str(scan["screenshot_path"]))
    if not screenshot_path.exists():
        return {}, f"scan #{scan_id} screenshot is missing"

    image = Image.open(screenshot_path).convert("RGB")
    _game_mode, detected_team_size, _blue_rows, _red_rows, _confidence, details = detect_game_mode(image)
    team_size = int(detected_team_size or scan["team_size"] or 0) or None
    if target_slot is not None:
        candidates = collect_target_slot_candidates(
            image,
            team_size=team_size,
            detection_details=details,
            target_slot=target_slot,
        )
    else:
        candidates = defaultdict(lambda: defaultdict(list))
        for label, variant in image_variants(image):
            players, _message = extract_scoreboard_players(
                variant,
                team_size=team_size,
                detection_details=details,
                include_stats=False,
                include_heroes=False,
                fast_names=False,
            )
            for player in players:
                add_candidate(
                    candidates,
                    team=player.team,
                    slot_index=player.slot_index,
                    name=player.player_name,
                    confidence=player.player_confidence,
                    source=f"ocr:{label}",
                )
    add_nearby_match_candidates(
        candidates,
        captured_at=scan["captured_at"],
        team_size=team_size,
        target_slot=target_slot,
    )
    return candidates, None


def stored_match_names(match_id: int) -> dict[tuple[str, int], str]:
    with connect() as connection:
        rows = connection.execute(
            """
            SELECT team, slot_index, player_name
            FROM player_slots
            WHERE match_id = ?
            ORDER BY CASE team WHEN 'blue' THEN 0 ELSE 1 END, slot_index
            """,
            (match_id,),
        ).fetchall()
    return {
        (str(row["team"]), int(row["slot_index"])): str(row["player_name"] or "").strip()
        for row in rows
    }


def stored_scan_names(scan_id: int) -> dict[tuple[str, int], str]:
    with connect() as connection:
        rows = connection.execute(
            """
            SELECT team, slot_index, player_name
            FROM opening_scan_players
            WHERE scan_id = ?
            ORDER BY CASE team WHEN 'blue' THEN 0 WHEN 'red' THEN 1 ELSE 2 END, slot_index
            """,
            (scan_id,),
        ).fetchall()
    output: dict[tuple[str, int], str] = {}
    for row in rows:
        try:
            slot_index = int(row["slot_index"])
        except (TypeError, ValueError):
            continue
        output[(str(row["team"]), slot_index)] = str(row["player_name"] or "").strip()
    return output


def choose_repair_candidate(
    *,
    stored_name: str,
    candidates: list[AggregatedCandidate],
) -> tuple[AggregatedCandidate | None, str]:
    if not candidates:
        return None, "no OCR candidates"

    stored_key = normalize_name_for_scan_match(stored_name)
    best = candidates[0]
    stored_candidate = next(
        (candidate for candidate in candidates if normalize_name_for_scan_match(candidate.name) == stored_key),
        None,
    )

    if not stored_name:
        if best.best_confidence >= 0.78 and best.votes >= 2:
            return best, "empty stored name"
        return None, "empty stored name but OCR was not confident"

    if normalize_name_for_scan_match(best.name) == stored_key:
        return None, f"advanced OCR agrees with stored name '{stored_name}'"

    stored_score = stored_candidate.score if stored_candidate is not None else 0.0
    best_key = normalize_name_for_scan_match(best.name)
    if best_key and stored_key and best_key in stored_key and len(best_key) < len(stored_key):
        extra = ""
        if stored_key.startswith(best_key):
            extra = stored_key[len(best_key) :]
        elif stored_key.endswith(best_key):
            extra = stored_key[: -len(best_key)]
        numeric_tail_pollution = bool(extra) and extra.isdecimal()
        current_ocr_sources = [source for source in best.sources if source.startswith("ocr")]
        current_screenshot_override = (
            len(current_ocr_sources) >= 3
            and best.best_confidence >= 0.90
            and best.average_confidence >= 0.84
        )
        if not numeric_tail_pollution:
            if not current_screenshot_override:
                return None, (
                    f"best alternative '{best.name}' is a shorter substring of stored name '{stored_name}'"
                )
            stored_score = min(stored_score, best.score - 0.22)

    has_independent_evidence = best.votes >= 2 or best.known_matches > 0 or any(
        source.startswith("scan") for source in best.sources
    )
    clearly_better = best.score >= stored_score + 0.18
    high_confidence = best.best_confidence >= 0.86 and best.votes >= 2
    known_repair = best.known_matches > 0 and best.best_confidence >= 0.74

    if has_independent_evidence and (clearly_better or high_confidence or known_repair):
        return best, (
            f"score {best.score:.3f} vs stored {stored_score:.3f}; "
            f"votes {best.votes}; sources {','.join(best.sources[:4])}"
        )

    return None, (
        f"best alternative '{best.name}' was not safe enough "
        f"(score {best.score:.3f}, stored {stored_score:.3f}, votes {best.votes})"
    )


def repair_suggestion_options(
    candidates: list[AggregatedCandidate],
    *,
    limit: int = 4,
    stored_name: str = "",
) -> list[RepairCandidateOption]:
    output: list[RepairCandidateOption] = []
    stored_key = normalize_name_for_scan_match(stored_name)
    for candidate in candidates:
        candidate_key = normalize_name_for_scan_match(candidate.name)
        likely_suffix_repair = (
            bool(stored_key)
            and candidate_key.startswith(stored_key)
            and 1 <= len(candidate_key) - len(stored_key) <= 2
            and candidate.best_confidence >= 0.78
        )
        if candidate.best_confidence < 0.70 and candidate.score < 0.82:
            continue
        if candidate.votes < 2 and candidate.known_matches <= 0 and not likely_suffix_repair:
            continue
        output.append(
            RepairCandidateOption(
                name=candidate.name,
                confidence=round(candidate.best_confidence, 4),
                score=round(candidate.score, 4),
                votes=candidate.votes,
                known_matches=candidate.known_matches,
                sources=candidate.sources[:8],
            )
        )
        if len(output) >= limit:
            break
    return output


def target_slot_from_note(note: str) -> tuple[str, int] | None:
    match = re.search(r"name_slot=(blue|red)(\d+)", note, flags=re.IGNORECASE)
    if not match:
        return None
    return match.group(1).lower(), int(match.group(2))


def is_resolved_non_name_mark(note: str) -> bool:
    normalized = note.strip().lower()
    return normalized.startswith("manual hero correction from hero deck:")


def filter_target_slots(
    stored_names: dict[tuple[str, int], str],
    *,
    note: str,
) -> dict[tuple[str, int], str]:
    target = target_slot_from_note(note)
    if target is None:
        return stored_names
    if target not in stored_names:
        return {}
    return {target: stored_names[target]}


def repair_match_mark(
    mark_id: int,
    match_id: int,
    report: RepairReport,
    known_names: dict[str, int],
    *,
    note: str,
) -> bool:
    stored_names = stored_match_names(match_id)
    target_slot = target_slot_from_note(note)
    if target_slot is None:
        report.unresolved.append(
            f"mark #{mark_id}: generic match mark cannot be auto-repaired quickly; "
            "click the player row first, then Mark wrong for name OCR repair."
        )
        return False
    stored_names = filter_target_slots(stored_names, note=note)
    if not stored_names:
        report.unresolved.append(f"mark #{mark_id}: selected name slot was not found in match #{match_id}")
        return False
    candidates_by_slot, error = collect_match_candidates(match_id, target_slot=target_slot)
    if error:
        report.unresolved.append(f"mark #{mark_id}: {error}")
        return False

    applied = 0
    unresolved: list[str] = []
    for key, stored_name in stored_names.items():
        candidates = aggregate_candidates(candidates_by_slot.get(key, {}), known_names)
        chosen, reason = choose_repair_candidate(stored_name=stored_name, candidates=candidates)
        if chosen is None:
            options = repair_suggestion_options(candidates, stored_name=stored_name)
            if options:
                report.suggestions.append(
                    RepairSuggestion(
                        mark_id=mark_id,
                        context_type="match",
                        context_id=match_id,
                        team=key[0],
                        slot_index=key[1],
                        stored_name=stored_name,
                        reason=reason,
                        candidates=options,
                    )
                )
            if "agrees with stored" not in reason:
                unresolved.append(f"{key[0]}{key[1]} {stored_name}: {reason}")
            continue

        team, slot_index = key
        update_match_player_name(
            match_id=match_id,
            team=team,
            slot_index=slot_index,
            player_name=chosen.name,
        )
        update = RepairUpdate(
            context_type="match",
            context_id=match_id,
            team=team,
            slot_index=slot_index,
            old_name=stored_name,
            new_name=chosen.name,
            confidence=round(chosen.best_confidence, 4),
            evidence=reason,
        )
        report.updates.append(update)
        applied += 1

    report.updated_names += applied
    if applied and not unresolved:
        delete_debug_mark(mark_id)
        report.cleared_marks += 1
        return True
    if unresolved:
        report.unresolved.extend(f"mark #{mark_id}: {item}" for item in unresolved[:5])
    elif not applied:
        report.unresolved.append(f"mark #{mark_id}: no safe automatic name repair found")
    return False


def repair_scan_mark(
    mark_id: int,
    scan_id: int,
    report: RepairReport,
    known_names: dict[str, int],
    *,
    note: str,
) -> bool:
    stored_names = stored_scan_names(scan_id)
    target_slot = target_slot_from_note(note)
    if target_slot is None:
        report.unresolved.append(
            f"mark #{mark_id}: generic scan mark cannot be auto-repaired quickly; "
            "click the player row first, then Mark wrong for name OCR repair."
        )
        return False
    stored_names = filter_target_slots(stored_names, note=note)
    if not stored_names:
        report.unresolved.append(f"mark #{mark_id}: selected name slot was not found in scan #{scan_id}")
        return False
    candidates_by_slot, error = collect_scan_candidates(scan_id, target_slot=target_slot)
    if error:
        report.unresolved.append(f"mark #{mark_id}: {error}")
        return False

    applied = 0
    unresolved: list[str] = []
    for key, stored_name in stored_names.items():
        candidates = aggregate_candidates(candidates_by_slot.get(key, {}), known_names)
        chosen, reason = choose_repair_candidate(stored_name=stored_name, candidates=candidates)
        if chosen is None:
            options = repair_suggestion_options(candidates, stored_name=stored_name)
            if options:
                report.suggestions.append(
                    RepairSuggestion(
                        mark_id=mark_id,
                        context_type="scan",
                        context_id=scan_id,
                        team=key[0],
                        slot_index=key[1],
                        stored_name=stored_name,
                        reason=reason,
                        candidates=options,
                    )
                )
            if "agrees with stored" not in reason:
                unresolved.append(f"{key[0]}{key[1]} {stored_name}: {reason}")
            continue

        team, slot_index = key
        try:
            update_opening_scan_player_name(
                scan_id=scan_id,
                team=team,
                slot_index=slot_index,
                player_name=chosen.name,
            )
        except Exception as exc:
            unresolved.append(f"{team}{slot_index} {stored_name}: could not update scan row: {exc}")
            continue
        update = RepairUpdate(
            context_type="scan",
            context_id=scan_id,
            team=team,
            slot_index=slot_index,
            old_name=stored_name,
            new_name=chosen.name,
            confidence=round(chosen.best_confidence, 4),
            evidence=reason,
        )
        report.updates.append(update)
        applied += 1

    report.updated_names += applied
    if applied and not unresolved:
        delete_debug_mark(mark_id)
        report.cleared_marks += 1
        return True
    if unresolved:
        report.unresolved.extend(f"mark #{mark_id}: {item}" for item in unresolved[:5])
    elif not applied:
        report.unresolved.append(f"mark #{mark_id}: no safe automatic name repair found")
    return False


def write_repair_log(report: RepairReport) -> None:
    REPAIR_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "checked_marks": report.checked_marks,
        "cleared_marks": report.cleared_marks,
        "updated_names": report.updated_names,
        "updates": [asdict(update) for update in report.updates],
        "suggestions": [asdict(suggestion) for suggestion in report.suggestions],
        "unresolved": report.unresolved,
    }
    with REPAIR_LOG_PATH.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")


def repair_all_debug_marks() -> RepairReport:
    report = RepairReport()
    marks = [dict(row) for row in debug_marks()]
    report.checked_marks = len(marks)
    known_names = known_name_map()

    for mark in marks:
        context_type = str(mark["context_type"])
        context_id = mark["context_id"]
        mark_id = int(mark["id"])
        note = str(mark.get("note") or "")
        if target_slot_from_note(note) is None and is_resolved_non_name_mark(note):
            delete_debug_mark(mark_id)
            report.cleared_marks += 1
            continue
        if context_id is None:
            report.unresolved.append(f"mark #{mark_id}: screenshot mark has no match/scan id")
            continue
        if context_type == "match":
            repair_match_mark(mark_id, int(context_id), report, known_names, note=note)
        elif context_type == "scan":
            repair_scan_mark(mark_id, int(context_id), report, known_names, note=note)
        else:
            report.unresolved.append(f"mark #{mark_id}: screenshot-only mark cannot be name-repaired")

    write_repair_log(report)
    return report

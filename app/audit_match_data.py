from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageOps

from database import connect
from hero_recognition import crop_hero_icon
from process_screenshot import (
    backfill_names_from_latest_scan,
    correct_scoreboard_player_names,
    detect_game_mode,
    has_plausible_player_name,
    is_valid_scoreboard_read,
)
from scoreboard_ocr import extract_scoreboard_players


BASE_DIR = Path(__file__).resolve().parents[1]
AUDIT_DIR = BASE_DIR / "data" / "audit"
STAT_FIELDS = ("eliminations", "assists", "deaths", "damage", "healing", "mitigation")


def row_key(row: dict[str, Any]) -> tuple[str, int]:
    return (str(row.get("team", "")).strip().lower(), int(row.get("slot_index") or 0))


def safe_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def load_stored_matches(limit: int | None = None) -> list[dict[str, Any]]:
    query = """
        SELECT
            id,
            captured_at,
            screenshot_path,
            game_mode,
            team_size,
            blue_rows,
            red_rows,
            mode_confidence,
            detection_details
        FROM matches
        ORDER BY id
    """
    params: tuple[Any, ...] = ()
    if limit is not None:
        query += " LIMIT ?"
        params = (limit,)

    with connect() as connection:
        matches = [dict(row) for row in connection.execute(query, params)]
        for match in matches:
            players = [
                dict(row)
                for row in connection.execute(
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
                    ORDER BY CASE team WHEN 'blue' THEN 0 ELSE 1 END, slot_index
                    """,
                    (match["id"],),
                )
            ]
            match["players"] = players
    return matches


def current_read_for_match(match: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any], str]:
    screenshot_path = Path(str(match["screenshot_path"]))
    image = Image.open(screenshot_path).convert("RGB")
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
        captured_at=str(match["captured_at"]),
        game_mode=game_mode,
        team_size=team_size,
    )
    player_dicts = correct_scoreboard_player_names(player_dicts)
    player_dicts = [player for player in player_dicts if has_plausible_player_name(player)]
    if backfill_message:
        ocr_message = f"{ocr_message} {backfill_message}"

    valid, validation_message = is_valid_scoreboard_read(team_size, player_dicts)
    details.update(
        {
            "game_mode": game_mode,
            "team_size": team_size,
            "blue_rows": blue_rows,
            "red_rows": red_rows,
            "mode_confidence": confidence,
            "valid": valid,
            "validation_message": validation_message,
        }
    )
    return player_dicts, details, ocr_message


def compare_match(match: dict[str, Any]) -> dict[str, Any]:
    stored_players = [dict(player) for player in match["players"]]
    stored_by_slot = {row_key(player): player for player in stored_players}

    issues: list[dict[str, Any]] = []
    screenshot_path = Path(str(match["screenshot_path"]))
    if not screenshot_path.exists():
        return {
            "match_id": match["id"],
            "screenshot_path": str(screenshot_path),
            "stored_players": len(stored_players),
            "issues": [{"kind": "missing_screenshot", "severity": "high"}],
        }

    try:
        current_players, current_details, ocr_message = current_read_for_match(match)
    except Exception as exc:
        return {
            "match_id": match["id"],
            "screenshot_path": str(screenshot_path),
            "stored_players": len(stored_players),
            "issues": [{"kind": "ocr_error", "severity": "high", "message": str(exc)}],
        }

    current_by_slot = {row_key(player): player for player in current_players}
    if str(match.get("game_mode")) != str(current_details.get("game_mode")):
        issues.append(
            {
                "kind": "mode_mismatch",
                "severity": "medium",
                "stored": match.get("game_mode"),
                "current": current_details.get("game_mode"),
            }
        )

    for key, stored in stored_by_slot.items():
        current = current_by_slot.get(key)
        if current is None:
            issues.append(
                {
                    "kind": "stored_slot_not_currently_read",
                    "severity": "medium",
                    "team": key[0],
                    "slot_index": key[1],
                    "player_name": stored.get("player_name"),
                    "hero_name": stored.get("hero_name"),
                }
            )
            continue

        stored_name = str(stored.get("player_name") or "").strip()
        current_name = str(current.get("player_name") or "").strip()
        if stored_name and current_name and stored_name.upper() != current_name.upper():
            issues.append(
                {
                    "kind": "name_mismatch",
                    "severity": "medium",
                    "team": key[0],
                    "slot_index": key[1],
                    "stored": stored_name,
                    "current": current_name,
                    "current_confidence": current.get("player_confidence"),
                }
            )

        stored_hero = str(stored.get("hero_name") or "").strip()
        current_hero = str(current.get("hero_name") or "").strip()
        stored_confidence = safe_float(stored.get("hero_confidence"))
        current_confidence = safe_float(current.get("hero_confidence"))
        if not stored_hero:
            issues.append(
                {
                    "kind": "missing_stored_hero",
                    "severity": "medium",
                    "team": key[0],
                    "slot_index": key[1],
                    "player_name": stored_name,
                    "current_hero": current_hero,
                    "current_confidence": current_confidence,
                }
            )
        elif stored_confidence is not None and stored_confidence < 0.45:
            issues.append(
                {
                    "kind": "low_stored_hero_confidence",
                    "severity": "low",
                    "team": key[0],
                    "slot_index": key[1],
                    "player_name": stored_name,
                    "stored_hero": stored_hero,
                    "stored_confidence": stored_confidence,
                    "current_hero": current_hero,
                    "current_confidence": current_confidence,
                }
            )
        if (
            stored_hero
            and current_hero
            and stored_hero.casefold() != current_hero.casefold()
            and current_confidence is not None
            and current_confidence >= 0.60
        ):
            issues.append(
                {
                    "kind": "hero_mismatch",
                    "severity": "high",
                    "team": key[0],
                    "slot_index": key[1],
                    "player_name": stored_name,
                    "stored": stored_hero,
                    "stored_confidence": stored_confidence,
                    "current": current_hero,
                    "current_confidence": current_confidence,
                }
            )

        for field in STAT_FIELDS:
            stored_value = stored.get(field)
            current_value = current.get(field)
            if stored_value is None or current_value is None:
                continue
            if int(stored_value) != int(current_value):
                issues.append(
                    {
                        "kind": "stat_mismatch",
                        "severity": "high",
                        "team": key[0],
                        "slot_index": key[1],
                        "player_name": stored_name,
                        "field": field,
                        "stored": stored_value,
                        "current": current_value,
                    }
                )

    for key, current in current_by_slot.items():
        if key not in stored_by_slot:
            issues.append(
                {
                    "kind": "current_slot_not_stored",
                    "severity": "medium",
                    "team": key[0],
                    "slot_index": key[1],
                    "player_name": current.get("player_name"),
                    "hero_name": current.get("hero_name"),
                }
            )

    stored_count = len(stored_players)
    expected_count = int(match.get("team_size") or 5) * 2
    if stored_count < expected_count:
        issues.append(
            {
                "kind": "partial_stored_match",
                "severity": "info",
                "stored_players": stored_count,
                "expected_players": expected_count,
            }
        )

    return {
        "match_id": match["id"],
        "screenshot_path": str(screenshot_path),
        "stored_players": stored_count,
        "current_players": len(current_players),
        "stored_game_mode": match.get("game_mode"),
        "current_game_mode": current_details.get("game_mode"),
        "current_valid": current_details.get("valid"),
        "ocr_message": ocr_message,
        "issues": issues,
    }


def make_issue_contact_sheet(report: list[dict[str, Any]], output_path: Path, max_tiles: int = 80) -> int:
    rows: list[tuple[dict[str, Any], Image.Image]] = []
    with connect() as connection:
        for match_report in report:
            match_id = int(match_report["match_id"])
            details_row = connection.execute(
                "SELECT screenshot_path, team_size, detection_details FROM matches WHERE id = ?",
                (match_id,),
            ).fetchone()
            if details_row is None:
                continue
            try:
                image = Image.open(details_row["screenshot_path"]).convert("RGB")
                details = json.loads(details_row["detection_details"] or "{}")
            except Exception:
                continue
            for issue in match_report["issues"]:
                if issue.get("kind") not in {
                    "hero_mismatch",
                    "missing_stored_hero",
                    "low_stored_hero_confidence",
                    "stat_mismatch",
                    "name_mismatch",
                }:
                    continue
                team = issue.get("team")
                slot_index = issue.get("slot_index")
                if team not in ("blue", "red") or not slot_index:
                    continue
                crop = crop_hero_icon(
                    image,
                    team=str(team),
                    slot_index=int(slot_index),
                    team_size=details_row["team_size"],
                    detection_details=details,
                )
                if crop is None:
                    continue
                rows.append(({"match_id": match_id, **issue}, crop.convert("RGB")))
                if len(rows) >= max_tiles:
                    break
            if len(rows) >= max_tiles:
                break

    if not rows:
        return 0

    tile_w, tile_h = 150, 120
    label_h = 76
    columns = 4
    sheet_w = columns * tile_w
    sheet_h = ((len(rows) + columns - 1) // columns) * (tile_h + label_h)
    sheet = Image.new("RGB", (sheet_w, sheet_h), "#07101b")
    draw = ImageDraw.Draw(sheet)
    for index, (issue, crop) in enumerate(rows):
        col = index % columns
        row = index // columns
        x = col * tile_w
        y = row * (tile_h + label_h)
        preview = ImageOps.contain(crop, (tile_w - 12, tile_h - 16), Image.Resampling.LANCZOS)
        sheet.paste(preview, (x + 6, y + 8))
        label = (
            f"#{issue['match_id']} {issue.get('team')}{issue.get('slot_index')}\n"
            f"{issue.get('player_name', '')}\n"
            f"{issue.get('kind')}\n"
            f"{issue.get('stored', issue.get('stored_hero', ''))} -> {issue.get('current', issue.get('current_hero', ''))}"
        )
        draw.text((x + 6, y + tile_h), label[:120], fill="#f5f8fc")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output_path)
    return len(rows)


def write_markdown_summary(report: list[dict[str, Any]], output_path: Path) -> None:
    issue_counts: dict[str, int] = {}
    high_issues: list[tuple[int, dict[str, Any]]] = []
    for match_report in report:
        for issue in match_report["issues"]:
            kind = str(issue["kind"])
            issue_counts[kind] = issue_counts.get(kind, 0) + 1
            if issue.get("severity") == "high":
                high_issues.append((int(match_report["match_id"]), issue))

    lines = [
        "# OWTracker Match Audit",
        "",
        f"Generated: {datetime.now().astimezone().isoformat(timespec='seconds')}",
        f"Matches audited: {len(report)}",
        "",
        "## Issue Counts",
    ]
    if issue_counts:
        for kind, count in sorted(issue_counts.items(), key=lambda item: (-item[1], item[0])):
            lines.append(f"- {kind}: {count}")
    else:
        lines.append("- No issues found.")

    lines.extend(["", "## High Severity"])
    if high_issues:
        for match_id, issue in high_issues[:80]:
            slot = f"{issue.get('team', '?')}{issue.get('slot_index', '?')}"
            lines.append(f"- match #{match_id} {slot} {issue.get('kind')}: {issue}")
    else:
        lines.append("- None.")

    lines.extend(["", "## Matches With Issues"])
    for match_report in report:
        if not match_report["issues"]:
            continue
        lines.append(
            f"- match #{match_report['match_id']}: "
            f"{len(match_report['issues'])} issue(s), "
            f"stored {match_report.get('stored_players')} current {match_report.get('current_players')}"
        )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Audit stored match rows against current screenshot OCR.")
    parser.add_argument("--limit", type=int, help="Only audit the first N matches ordered by id.")
    parser.add_argument("--match-id", type=int, action="append", help="Only audit specific match id(s).")
    parser.add_argument("--max-sheet-tiles", type=int, default=80)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    matches = load_stored_matches(limit=args.limit)
    if args.match_id:
        wanted = set(args.match_id)
        matches = [match for match in matches if int(match["id"]) in wanted]

    report: list[dict[str, Any]] = []
    for index, match in enumerate(matches, start=1):
        print(f"[{index}/{len(matches)}] auditing match #{match['id']}")
        report.append(compare_match(match))

    output_dir = AUDIT_DIR / timestamp
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "match_audit.json"
    md_path = output_dir / "match_audit.md"
    sheet_path = output_dir / "issue_contact_sheet.png"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    write_markdown_summary(report, md_path)
    sheet_count = make_issue_contact_sheet(report, sheet_path, max_tiles=args.max_sheet_tiles)

    total_issues = sum(len(match["issues"]) for match in report)
    high_issues = sum(
        1
        for match in report
        for issue in match["issues"]
        if issue.get("severity") == "high"
    )
    print(f"Report: {json_path}")
    print(f"Summary: {md_path}")
    print(f"Contact sheet: {sheet_path if sheet_count else 'none'} ({sheet_count} tiles)")
    print(f"Matches audited: {len(report)}")
    print(f"Total issues: {total_issues}; high severity: {high_issues}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

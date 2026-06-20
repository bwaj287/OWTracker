# OWTracker

OWTracker is a local Windows desktop helper for tracking Overwatch matches. It captures the scoreboard, extracts players, heroes, and scoreboard stats, then builds a personal history database so you can quickly see whether a teammate or opponent has appeared before.

The project is intentionally local-first: screenshots and the SQLite database stay on your machine and are ignored by Git.

## Features

- Global hotkeys only activate while Overwatch is the foreground window.
- `-` captures the lobby or match-start scoreboard and scans player names for history lookup.
- `=` captures the scoreboard and records a match.
- `=w`, `=l`, and `=d` record the scoreboard with the blue-team result set to win, loss, or draw.
- The user is always treated as blue team. Red-team player win/loss records are automatically inverted.
- Player history tracks seen count, 5v5/6v6 count, total win rate, teammate win rate, opponent win rate, K/A/D, KDA, K/D, and most-played heroes.
- Daily, last-24-hours, week, month, and total views summarize player history.
- Clicking a player in latest-match or history view previews screenshots from matches where that player appeared, with previous/next screenshot navigation.
- Player flags can be saved from the UI: `送`, `嘴臭`, `炸`, and `菜逼`.
- Debug marks can be saved from the UI when OCR, hero recognition, or results look wrong.
- `Auto OCR selected names` can repair marked player-name OCR issues when a specific player row was selected before marking.
- Near-duplicate detection uses player stats and hero signatures so repeated screenshots of the same scoreboard are ignored even when OCR reads one name differently.
- Old screenshots can be archived into weekly zip partitions and restored automatically when the UI needs to preview them.

## Project Layout

```text
F:\OWTracker
  app\                    Python application code
  docs\                   Design and recognition notes
  data\                   Local runtime data, ignored by Git
  screenshots\            Raw screenshot captures, ignored by Git
  archives\               Weekly screenshot zip partitions, ignored by Git
  cache\                  Restored screenshot cache, ignored by Git
  run_hotkey.cmd          Start the desktop app
  archive_screenshots.cmd Archive old screenshots
  requirements.txt        Python dependencies
```

## Requirements

- Windows 10 or newer
- Python 3.11 or newer recommended
- Overwatch running in borderless or fullscreen mode

Install dependencies:

```powershell
cd /d F:\OWTracker
python -m pip install -r requirements.txt
```

Refresh the local hero metadata and portrait cache before first use:

```powershell
cd /d F:\OWTracker
python app\refresh_official_heroes.py
```

This writes local assets under `data\official_heroes`, which is intentionally ignored by Git.

## Run

Start the desktop app:

```bat
F:\OWTracker\run_hotkey.cmd
```

Keep the OWTracker window open or minimized while playing. The keyboard hook stops when the app is fully closed.

Hotkeys:

| Key | Action |
| --- | --- |
| `-` | Scan current lobby or match-start scoreboard for player history |
| `=` | Record current scoreboard without setting result |
| `=w` | Record scoreboard as a blue-team win |
| `=l` | Record scoreboard as a blue-team loss |
| `=d` | Record scoreboard as a draw |

## Data Model

Runtime data is stored in `data\owtracker.sqlite3`.

Main tables:

- `matches`: one row per recorded scoreboard screenshot
- `player_slots`: per-match player, hero, and stat rows
- `opening_scans`: screenshots captured with `-`
- `opening_scan_players`: player history snapshots for lobby scans
- `debug_marks`: screenshots marked from the UI for later review
- `player_notes`: user flags for specific players

The database and screenshots are ignored by Git so private match history is not pushed.

## Review And Correction Workflow

If OCR, hero recognition, or result data looks wrong:

1. Select the match or player row in the UI.
2. Compare the row with the screenshot preview on the right.
3. For hero mistakes, drag or choose the correct hero from the hero deck.
4. For name OCR mistakes, click the affected player row first, then press `Mark wrong`.
5. When out of game, press `Auto OCR selected names` to retry marked name slots with slower OCR.

Generic marks are kept for manual review. Selected-row marks include the team and slot, which lets the repair tool work safely without scanning the whole screenshot.

## Screenshot Archive

Screenshots can grow quickly. Use the archive helper to partition old screenshots into weekly zip files:

```bat
F:\OWTracker\archive_screenshots.cmd
```

Default behavior:

- Keeps the most recent 7 days in `screenshots\`.
- Moves older files into weekly archives like `archives\screenshots\screenshots_2026-W25.zip`.
- Verifies the zip before deleting original files.
- Restores archived screenshots into `cache\screenshots\...` automatically when the UI needs to preview them.

Dry-run example:

```powershell
cd /d F:\OWTracker
python app\screenshot_archive.py --keep-days 7 --dry-run
```

## Development Notes

Useful commands:

```powershell
cd /d F:\OWTracker
python -X utf8 -m py_compile app\*.py
python app\process_screenshot.py --latest
python app\opening_scan.py
python app\audit_match_data.py --limit 20
```

Hero recognition uses local templates from `data\hero_templates` and official hero metadata from `data\official_heroes`. These are runtime assets and are not committed.

OCR and recognition are designed around HDR screenshots. The app applies HDR normalization, white-text masks, grayscale fallback, multi-crop name voting, and hero-template matching. Debug marks remain the main workflow for correcting misses and adding better templates.

Name repair and audit helpers:

- `app\marked_ocr_repair.py`: repairs selected marked name slots using slower OCR and nearby scan/match evidence.
- `app\audit_match_data.py`: re-reads stored screenshots and writes audit artifacts under `data\audit`.
- `app\screenshot_archive.py`: partitions old screenshots into weekly zip archives and restores previews on demand.

## Git Policy

Committed files should be source code, docs, launch scripts, and dependency metadata.

Do not commit:

- `data\`
- `screenshots\`
- `archives\`
- `cache\`
- `tmp_debug\`
- SQLite database backups
- local debug contact sheets

# OWTracker Design Notes

## Goals

OWTracker is a local desktop companion for Overwatch match tracking. It should make two actions fast during play:

1. Press `-` at match start to scan visible player names and show their history.
2. Press `=` or `=w/=l/=d` on the scoreboard to record player names, heroes, stats, and result.

The app is optimized for local privacy. Screenshots, OCR output, and the SQLite database stay under `F:\OWTracker` and are ignored by Git.

## Main Flow

```text
Overwatch foreground
  -> global keyboard hook
  -> monitor screenshot
  -> OCR / hero recognition
  -> SQLite
  -> Tkinter review UI
```

The keyboard hook consumes `-` and `=` while Overwatch is foreground so the game does not react to those keys.

## UI Views

- `Latest`, `Previous`, `Next`: review stored matches and set or correct the blue-team result.
- `Week`, `Month`, `Total`: summarize tracked players by time range.
- Player detail panel: click any player to inspect history, marks, recent matches, and screenshots.
- Screenshot check panel: compare table rows against the captured screenshot and mark wrong rows for later debugging.

## Result Semantics

The user is always blue team.

- Blue player result follows the stored match result.
- Red player result is inverted.
- Draws remain draws for both teams.

This lets teammate win rate and opponent win rate be tracked separately.

## Runtime Data

The app writes local data into:

- `data\owtracker.sqlite3`
- `screenshots\`
- `archives\screenshots\`
- `cache\screenshots\`
- `data\official_heroes\`
- `data\hero_templates\`

These paths are ignored by Git.

## Screenshot Archiving

Old screenshots are partitioned into weekly zip archives. The database keeps the original screenshot path. If that file has been archived, the UI restores it into `cache\screenshots` on demand.

This keeps the database stable while allowing old screenshots to move out of the hot folder.

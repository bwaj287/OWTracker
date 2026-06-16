# Recognition Notes

## HDR screenshots

Overwatch is running in HDR, so raw screenshots can be overexposed. Hero portraits may lose facial detail, especially white hair, bright UI frames, and support/tank portraits with strong glow.

Before hero recognition, use a preprocessing pass:

1. Crop only the hero portrait area.
2. Apply local autocontrast.
3. Reduce brightness slightly.
4. Increase contrast and sharpness.
5. Compare against hero portrait templates.

The app should store a confidence score and allow `unknown` instead of forcing a hero guess.

## First correction sample

From screenshot `ow_20260614_234028_040.png`:

| Player | Previous guess | Status |
|---|---|---|
| UPOOPCHECKER | Hanzo | Wrong, mark as unknown until confirmed |
| G4VIN | Lifeweaver | Wrong, likely Illari, needs confirmation |

These examples should be kept as early negative samples for hero recognition.

## Debug helper

Run:

```bat
cd /d F:\OWTracker
python app\debug_hero_portraits.py
```

It reads the latest screenshot, crops all 10 hero portraits, applies HDR normalization, and writes debug images to:

`F:\OWTracker\data\debug\hero_portraits`

## Official hero portrait library

Refresh the local official hero portrait templates from Blizzard's current heroes page:

```bat
cd /d F:\OWTracker
python app\refresh_official_heroes.py
```

This writes:

- `F:\OWTracker\data\official_heroes\manifest.json`
- `F:\OWTracker\data\official_heroes\portraits`
- `F:\OWTracker\data\official_heroes\contact_sheet.png`

The source page is:

`https://overwatch.blizzard.com/en-us/heroes/`

Last verified against the official heroes page on 2026-06-15:

- parsed hero count: 51
- newer/current roster entries present in the local library: Anran, Domina, Emre, Freja, Hazard, Jetpack Cat, Mizuki, Sierra, Vendetta, Wuyang

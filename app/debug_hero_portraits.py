from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageOps


BASE_DIR = Path(__file__).resolve().parents[1]
SCREENSHOTS_DIR = BASE_DIR / "screenshots"
DEBUG_DIR = BASE_DIR / "data" / "debug" / "hero_portraits"


@dataclass(frozen=True)
class PortraitSlot:
    label: str
    player: str
    left_ratio: float
    top_ratio: float
    right_ratio: float
    bottom_ratio: float


# Ratios are measured from the first 2560x1440 scoreboard screenshot.
PORTRAIT_SLOTS = [
    PortraitSlot("blue_1", "GEEKBARFIEND", 748 / 2560, 320 / 1440, 842 / 2560, 398 / 1440),
    PortraitSlot("blue_2", "ALBINOZEBRA", 748 / 2560, 405 / 1440, 842 / 2560, 483 / 1440),
    PortraitSlot("blue_3", "UPOOPCHECKER", 748 / 2560, 490 / 1440, 842 / 2560, 568 / 1440),
    PortraitSlot("blue_4", "ALEXISGAY", 748 / 2560, 575 / 1440, 842 / 2560, 653 / 1440),
    PortraitSlot("blue_5", "THATBISH69", 748 / 2560, 660 / 1440, 842 / 2560, 738 / 1440),
    PortraitSlot("red_1", "XPFC", 748 / 2560, 870 / 1440, 842 / 2560, 948 / 1440),
    PortraitSlot("red_2", "CORRUPTION", 748 / 2560, 955 / 1440, 842 / 2560, 1033 / 1440),
    PortraitSlot("red_3", "FROSTYARCA9", 748 / 2560, 1040 / 1440, 842 / 2560, 1118 / 1440),
    PortraitSlot("red_4", "G4VIN", 748 / 2560, 1125 / 1440, 842 / 2560, 1203 / 1440),
    PortraitSlot("red_5", "SOYSAUCER", 748 / 2560, 1210 / 1440, 842 / 2560, 1288 / 1440),
]


def latest_screenshot() -> Path:
    images = [
        path
        for path in SCREENSHOTS_DIR.iterdir()
        if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".bmp"}
    ]
    if not images:
        raise FileNotFoundError(f"No screenshots found in {SCREENSHOTS_DIR}")
    return max(images, key=lambda path: path.stat().st_mtime)


def crop_slot(image: Image.Image, slot: PortraitSlot) -> Image.Image:
    width, height = image.size
    box = (
        round(slot.left_ratio * width),
        round(slot.top_ratio * height),
        round(slot.right_ratio * width),
        round(slot.bottom_ratio * height),
    )
    return image.crop(box)


def normalize_hdr_crop(crop: Image.Image) -> Image.Image:
    rgb = crop.convert("RGB")
    rgb = ImageOps.autocontrast(rgb, cutoff=1)
    rgb = ImageEnhance.Brightness(rgb).enhance(0.82)
    rgb = ImageEnhance.Contrast(rgb).enhance(1.22)
    rgb = ImageEnhance.Color(rgb).enhance(0.86)
    rgb = ImageEnhance.Sharpness(rgb).enhance(1.6)
    return rgb


def make_contact_sheet(rows: list[tuple[PortraitSlot, Image.Image, Image.Image]]) -> Image.Image:
    scale = 4
    crop_width, crop_height = rows[0][1].size
    tile_width = crop_width * scale
    tile_height = crop_height * scale
    label_width = 170
    gap = 24
    header_height = 34
    sheet_width = label_width + tile_width * 2 + gap
    sheet_height = header_height + tile_height * len(rows)

    sheet = Image.new("RGB", (sheet_width, sheet_height), "white")
    draw = ImageDraw.Draw(sheet)
    draw.text((label_width, 8), "original", fill="black")
    draw.text((label_width + tile_width + gap, 8), "hdr-normalized", fill="black")

    for index, (slot, original, normalized) in enumerate(rows):
        y = header_height + index * tile_height
        draw.text((8, y + 10), f"{slot.label}\n{slot.player}", fill="black")
        sheet.paste(original.resize((tile_width, tile_height)), (label_width, y))
        sheet.paste(normalized.resize((tile_width, tile_height)), (label_width + tile_width + gap, y))

    return sheet


def main() -> int:
    screenshot = latest_screenshot()
    DEBUG_DIR.mkdir(parents=True, exist_ok=True)

    image = Image.open(screenshot)
    rows: list[tuple[PortraitSlot, Image.Image, Image.Image]] = []

    for slot in PORTRAIT_SLOTS:
        original = crop_slot(image, slot)
        normalized = normalize_hdr_crop(original)
        original.save(DEBUG_DIR / f"{slot.label}_{slot.player}_original.png")
        normalized.save(DEBUG_DIR / f"{slot.label}_{slot.player}_normalized.png")
        rows.append((slot, original, normalized))

    contact_sheet = make_contact_sheet(rows)
    output_path = DEBUG_DIR / "contact_sheet.png"
    contact_sheet.save(output_path)

    print(f"Screenshot: {screenshot}")
    print(f"Contact sheet: {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

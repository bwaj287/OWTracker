from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np
from PIL import Image


BASE_DIR = Path(__file__).resolve().parents[1]
SCREENSHOT_PATH = BASE_DIR / "screenshots" / "ow_20260614_234028_040.png"
OUTPUT_PATH = BASE_DIR / "data" / "digit_templates" / "ow_digits_v1.json"


@dataclass(frozen=True)
class Row:
    player: str
    top: int
    bottom: int


@dataclass(frozen=True)
class Column:
    name: str
    left: int
    right: int


ROWS = [
    Row("GEEKBARFIEND", 318, 404),
    Row("ALBINOZEBRA", 404, 490),
    Row("UPOOPCHECKER", 490, 576),
    Row("ALEXISGAY", 576, 662),
    Row("THATBISH69", 662, 748),
    Row("XPFC", 872, 960),
    Row("CORRUPTION", 960, 1049),
    Row("FROSTYARCA9", 1049, 1138),
    Row("G4VIN", 1138, 1227),
    Row("SOYSAUCER", 1227, 1316),
]

COLUMNS = [
    Column("eliminations", 1210, 1285),
    Column("assists", 1285, 1350),
    Column("deaths", 1350, 1425),
    Column("damage", 1460, 1585),
    Column("healing", 1595, 1715),
    Column("mitigation", 1725, 1845),
]

EXPECTED = {
    "GEEKBARFIEND": ["14", "1", "5", "9889", "434", "11923"],
    "ALBINOZEBRA": ["19", "2", "4", "10413", "0", "160"],
    "UPOOPCHECKER": ["9", "0", "1", "9752", "504", "0"],
    "ALEXISGAY": ["9", "10", "3", "3364", "8449", "423"],
    "THATBISH69": ["0", "16", "2", "279", "7400", "0"],
    "XPFC": ["9", "3", "4", "9464", "444", "11969"],
    "CORRUPTION": ["8", "0", "5", "5955", "489", "0"],
    "FROSTYARCA9": ["7", "2", "8", "5738", "0", "0"],
    "G4VIN": ["7", "6", "3", "3017", "10062", "0"],
    "SOYSAUCER": ["7", "7", "6", "2355", "8885", "524"],
}


def digit_mask(crop: np.ndarray) -> np.ndarray:
    hsv = cv2.cvtColor(crop, cv2.COLOR_RGB2HSV)
    _hue, saturation, value = cv2.split(hsv)
    mask = ((value > 155) & (saturation < 115)).astype("uint8") * 255
    return cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))


def raw_boxes(mask: np.ndarray) -> list[tuple[int, int, int, int, int]]:
    count, _labels, stats, _centroids = cv2.connectedComponentsWithStats(mask, 8)
    boxes: list[tuple[int, int, int, int, int]] = []
    for index in range(1, count):
        x, y, width, height, area = stats[index]
        if area >= 5 and height >= 8 and width >= 2:
            boxes.append((int(x), int(y), int(width), int(height), int(area)))
    return sorted(boxes, key=lambda box: box[0])


def split_box(box: tuple[int, int, int, int, int]) -> list[tuple[int, int, int, int, int]]:
    x, y, width, height, area = box
    typical_width = max(10, height * 0.72)
    part_count = max(1, int(round(width / typical_width)))
    if part_count == 1 or width < height * 1.25:
        return [box]
    return [
        (
            x + round(index * width / part_count),
            y,
            round((index + 1) * width / part_count) - round(index * width / part_count),
            height,
            max(1, area // part_count),
        )
        for index in range(part_count)
    ]


def digit_boxes(mask: np.ndarray) -> list[tuple[int, int, int, int, int]]:
    boxes: list[tuple[int, int, int, int, int]] = []
    for box in raw_boxes(mask):
        boxes.extend(split_box(box))
    return sorted(boxes, key=lambda box: box[0])


def normalize_digit(mask: np.ndarray, box: tuple[int, int, int, int, int]) -> list[list[int]]:
    x, y, width, height, _area = box
    digit = mask[max(0, y - 1) : y + height + 1, max(0, x - 1) : x + width + 1]
    target_width = 18
    target_height = 24
    scale = min((target_width - 4) / digit.shape[1], (target_height - 4) / digit.shape[0])
    new_width = max(1, int(round(digit.shape[1] * scale)))
    new_height = max(1, int(round(digit.shape[0] * scale)))
    resized = cv2.resize(digit, (new_width, new_height), interpolation=cv2.INTER_NEAREST)
    canvas = np.zeros((target_height, target_width), dtype="uint8")
    offset_x = (target_width - new_width) // 2
    offset_y = (target_height - new_height) // 2
    canvas[offset_y : offset_y + new_height, offset_x : offset_x + new_width] = resized
    return (canvas > 0).astype("uint8").tolist()


def main() -> int:
    image = np.array(Image.open(SCREENSHOT_PATH).convert("RGB"))
    templates = {str(digit): [] for digit in range(10)}

    for row in ROWS:
        for column, expected in zip(COLUMNS, EXPECTED[row.player]):
            crop = image[row.top + 8 : row.bottom - 8, column.left : column.right]
            mask = digit_mask(crop)
            boxes = digit_boxes(mask)
            if len(boxes) != len(expected):
                raise RuntimeError(
                    f"Calibration failed for {row.player} {column.name}: "
                    f"expected {expected}, got {len(boxes)} boxes"
                )
            for digit, box in zip(expected, boxes):
                templates[digit].append(normalize_digit(mask, box))

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "source_screenshot": str(SCREENSHOT_PATH),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "digit_size": [18, 24],
        "templates": templates,
    }
    OUTPUT_PATH.write_text(json.dumps(payload), encoding="utf-8")
    print(f"Wrote {OUTPUT_PATH}")
    print({digit: len(items) for digit, items in templates.items()})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

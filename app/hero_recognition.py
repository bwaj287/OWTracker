from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageOps


BASE_DIR = Path(__file__).resolve().parents[1]
MANIFEST_PATH = BASE_DIR / "data" / "official_heroes" / "manifest.json"
CUSTOM_TEMPLATE_DIR = BASE_DIR / "data" / "hero_templates"
AUTO_TEMPLATE_SCORE = 0.92
AUTO_TEMPLATE_MARGIN = 0.22

# Measured from current OW scoreboard screenshots. Keep this narrow so the
# colored team plate does not dominate the hero comparison.
HERO_ICON_X_RATIO = (0.292, 0.329)
HERO_ICON_X_RATIOS_BY_LAYOUT = {
    "standard_scoreboard": HERO_ICON_X_RATIO,
    "ingame_scoreboard_v2": (0.151, 0.190),
    "hero_detail_panel_scoreboard": (0.181, 0.213),
}


@dataclass(frozen=True)
class HeroInfo:
    slug: str
    name: str
    role: str = ""


@dataclass(frozen=True)
class HeroMatch:
    slug: str
    name: str
    confidence: float
    source: str
    margin: float = 0.0


@dataclass(frozen=True)
class HeroTemplate:
    slug: str
    name: str
    path: Path
    gray: np.ndarray
    edge: np.ndarray


@dataclass(frozen=True)
class HeroSlotMatch:
    match: HeroMatch
    crop: Image.Image


def _slugify(value: str) -> str:
    normalized = value.strip().lower().replace(".", "")
    normalized = normalized.replace(":", "")
    normalized = normalized.replace("ú", "u").replace("ö", "o")
    normalized = re.sub(r"[^a-z0-9]+", "-", normalized)
    return normalized.strip("-")


@lru_cache(maxsize=1)
def load_hero_manifest() -> dict[str, HeroInfo]:
    if not MANIFEST_PATH.exists():
        return {}

    import json

    payload = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    heroes = payload.get("heroes", payload if isinstance(payload, list) else [])
    output: dict[str, HeroInfo] = {}
    for hero in heroes:
        slug = str(hero.get("slug", "")).strip()
        name = str(hero.get("name", "")).strip()
        if not slug or not name:
            continue
        output[slug] = HeroInfo(slug=slug, name=name, role=str(hero.get("role", "")))
    return output


def resolve_hero(value: str) -> HeroInfo:
    heroes = load_hero_manifest()
    slug = _slugify(value)
    if slug in heroes:
        return heroes[slug]

    folded = value.casefold().strip()
    for hero in heroes.values():
        if hero.name.casefold() == folded:
            return hero

    raise ValueError(f"Unknown hero '{value}'. Refresh or check the official hero manifest.")


def crop_hero_icon(
    image: Image.Image,
    *,
    team: str,
    slot_index: int,
    team_size: int | None,
    detection_details: dict[str, Any],
) -> Image.Image | None:
    if team_size not in (4, 5, 6):
        return None

    band = detection_details.get(f"{team}_band")
    if not isinstance(band, dict):
        return None

    width, _height = image.size
    top = int(band["top"])
    band_height = int(band["height"])
    row_height = band_height / team_size
    row_top = round(top + (slot_index - 1) * row_height)
    row_bottom = round(top + slot_index * row_height)
    inset = max(2, round(row_height * 0.03))

    layout = str(detection_details.get("layout") or "standard_scoreboard")
    x_ratio = HERO_ICON_X_RATIOS_BY_LAYOUT.get(layout, HERO_ICON_X_RATIO)
    x1 = round(width * x_ratio[0])
    x2 = round(width * x_ratio[1])
    y1 = row_top + inset
    y2 = row_bottom - inset
    if x2 <= x1 or y2 <= y1:
        return None
    return image.crop((x1, y1, x2, y2))


def crop_hero_icon_variants(
    image: Image.Image,
    *,
    team: str,
    slot_index: int,
    team_size: int | None,
    detection_details: dict[str, Any],
) -> list[tuple[str, Image.Image]]:
    if team_size not in (4, 5, 6):
        return []

    band = detection_details.get(f"{team}_band")
    if not isinstance(band, dict):
        return []

    width, _height = image.size
    top = int(band["top"])
    band_height = int(band["height"])
    row_height = band_height / team_size
    row_top = round(top + (slot_index - 1) * row_height)
    row_bottom = round(top + slot_index * row_height)
    inset = max(2, round(row_height * 0.03))

    layout = str(detection_details.get("layout") or "standard_scoreboard")
    base_x_ratio = HERO_ICON_X_RATIOS_BY_LAYOUT.get(layout, HERO_ICON_X_RATIO)
    ranges = [
        ("base", base_x_ratio),
        ("left", (base_x_ratio[0] - 0.004, base_x_ratio[1] - 0.004)),
        ("right", (base_x_ratio[0] + 0.004, base_x_ratio[1] + 0.004)),
        ("wide", (base_x_ratio[0] - 0.003, base_x_ratio[1] + 0.003)),
        ("tight", (base_x_ratio[0] + 0.003, base_x_ratio[1] - 0.003)),
    ]
    y_ranges = [
        ("center", row_top + inset, row_bottom - inset),
        ("up", row_top + max(1, inset - 2), row_bottom - inset - 2),
        ("down", row_top + inset + 2, row_bottom - max(1, inset - 2)),
    ]

    variants: list[tuple[str, Image.Image]] = []
    seen_boxes: set[tuple[int, int, int, int]] = set()
    for x_label, (x1_ratio, x2_ratio) in ranges:
        for y_label, y1_raw, y2_raw in y_ranges:
            x1 = max(0, min(width - 1, round(width * x1_ratio)))
            x2 = max(0, min(width, round(width * x2_ratio)))
            y1 = max(0, round(y1_raw))
            y2 = max(0, round(y2_raw))
            box = (x1, y1, x2, y2)
            if x2 <= x1 or y2 <= y1 or box in seen_boxes:
                continue
            seen_boxes.add(box)
            variants.append((f"{x_label}_{y_label}", image.crop(box)))
    return variants


def _features(crop: Image.Image) -> tuple[np.ndarray, np.ndarray]:
    rgb = ImageOps.autocontrast(crop.convert("RGB"), cutoff=1)
    array = np.asarray(rgb)
    lab = cv2.cvtColor(array, cv2.COLOR_RGB2LAB)
    lightness, a_channel, b_channel = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(4, 4))
    lightness = clahe.apply(lightness)
    normalized = cv2.cvtColor(cv2.merge([lightness, a_channel, b_channel]), cv2.COLOR_LAB2RGB)
    gray = cv2.cvtColor(normalized, cv2.COLOR_RGB2GRAY)
    gray = cv2.resize(gray, (96, 96), interpolation=cv2.INTER_AREA)
    gray = cv2.GaussianBlur(gray, (3, 3), 0)
    gray = cv2.equalizeHist(gray).astype("float32")
    gray = (gray - gray.mean()) / (gray.std() + 1e-6)

    preview = ((gray - gray.min()) / (gray.max() - gray.min() + 1e-6) * 255).astype("uint8")
    edge = cv2.Canny(preview, 60, 160).astype("float32") / 255
    edge = (edge - edge.mean()) / (edge.std() + 1e-6)
    return gray, edge


def _feature_score(left: np.ndarray, right: np.ndarray) -> float:
    return float((left * right).mean())


def _similarity(
    crop_features: tuple[np.ndarray, np.ndarray],
    template: HeroTemplate,
) -> float:
    gray, edge = crop_features
    return 0.55 * _feature_score(gray, template.gray) + 0.45 * _feature_score(edge, template.edge)


@lru_cache(maxsize=1)
def load_custom_templates() -> tuple[HeroTemplate, ...]:
    heroes = load_hero_manifest()
    templates: list[HeroTemplate] = []
    if not CUSTOM_TEMPLATE_DIR.exists():
        return tuple()

    for hero_dir in sorted(CUSTOM_TEMPLATE_DIR.iterdir()):
        if not hero_dir.is_dir():
            continue
        hero = heroes.get(hero_dir.name)
        if hero is None:
            continue
        for path in sorted(hero_dir.glob("*.png")):
            try:
                image = Image.open(path)
                gray, edge = _features(image)
            except Exception:
                continue
            templates.append(
                HeroTemplate(
                    slug=hero.slug,
                    name=hero.name,
                    path=path,
                    gray=gray,
                    edge=edge,
                )
            )
    return tuple(templates)


def recognize_hero_from_crop(
    crop: Image.Image | None,
    *,
    min_score: float = 0.72,
    min_margin: float = 0.12,
    exact_score: float = 0.96,
    distinctive_score: float = 0.40,
    distinctive_margin: float = 0.18,
) -> HeroMatch | None:
    if crop is None:
        return None

    templates = load_custom_templates()
    if not templates:
        return None

    crop_features = _features(crop)
    ranked = sorted(
        ((_similarity(crop_features, template), template) for template in templates),
        key=lambda item: item[0],
        reverse=True,
    )
    if not ranked:
        return None

    best_score, best_template = ranked[0]
    second_score = -1.0
    for score, template in ranked[1:]:
        if template.slug != best_template.slug:
            second_score = score
            break
    margin = best_score - second_score
    exact_match = best_score >= exact_score
    high_confidence = best_score >= min_score and margin >= min_margin
    distinctive_match = best_score >= distinctive_score and margin >= distinctive_margin
    if not exact_match and not high_confidence and not distinctive_match:
        return None

    return HeroMatch(
        slug=best_template.slug,
        name=best_template.name,
        confidence=round(best_score, 4),
        source="custom_template",
        margin=round(margin, 4),
    )


def recognize_hero_for_slot(
    image: Image.Image,
    *,
    team: str,
    slot_index: int,
    team_size: int | None,
    detection_details: dict[str, Any],
) -> HeroMatch | None:
    slot_match = recognize_hero_slot(
        image,
        team=team,
        slot_index=slot_index,
        team_size=team_size,
        detection_details=detection_details,
    )
    return slot_match.match if slot_match else None


def recognize_hero_slot(
    image: Image.Image,
    *,
    team: str,
    slot_index: int,
    team_size: int | None,
    detection_details: dict[str, Any],
) -> HeroSlotMatch | None:
    best: HeroSlotMatch | None = None
    for _label, crop in crop_hero_icon_variants(
        image,
        team=team,
        slot_index=slot_index,
        team_size=team_size,
        detection_details=detection_details,
    ):
        hero_match = recognize_hero_from_crop(crop)
        if hero_match is None:
            continue
        if best is None or hero_match.confidence > best.match.confidence:
            best = HeroSlotMatch(match=hero_match, crop=crop)
    return best


def save_custom_template(
    crop: Image.Image,
    *,
    hero: str,
    label: str,
) -> Path:
    hero_info = resolve_hero(hero)
    safe_label = re.sub(r"[^A-Za-z0-9_-]+", "_", label).strip("_") or "template"
    output_dir = CUSTOM_TEMPLATE_DIR / hero_info.slug
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / f"{safe_label}.png"
    crop.convert("RGB").save(output_path)
    load_custom_templates.cache_clear()
    return output_path


def save_auto_template_if_confident(
    slot_match: HeroSlotMatch | None,
    *,
    label: str,
) -> Path | None:
    if slot_match is None:
        return None
    hero_match = slot_match.match
    if hero_match.confidence < AUTO_TEMPLATE_SCORE or hero_match.margin < AUTO_TEMPLATE_MARGIN:
        return None

    safe_label = re.sub(r"[^A-Za-z0-9_-]+", "_", label).strip("_") or "auto"
    output_dir = CUSTOM_TEMPLATE_DIR / hero_match.slug
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / f"auto_{safe_label}.png"
    if output_path.exists():
        return output_path

    slot_match.crop.convert("RGB").save(output_path)
    load_custom_templates.cache_clear()
    return output_path

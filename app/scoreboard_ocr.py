from __future__ import annotations

import json
import os
import re
import time
import warnings
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

import cv2
import numpy as np
from PIL import Image, ImageEnhance, ImageOps

from hdr_correction import normalize_hdr_for_ocr
from hero_recognition import recognize_hero_slot, save_auto_template_if_confident


try:
    from rapidocr_onnxruntime import RapidOCR
except Exception:
    RapidOCR = None


_OCR_ENGINE = None
BASE_DIR = Path(__file__).resolve().parents[1]
DIGIT_TEMPLATE_PATH = BASE_DIR / "data" / "digit_templates" / "ow_digits_v1.json"
SCOREBOARD_LAYOUTS = {
    "standard_scoreboard": {
        "name": (0.332, 0.477),
        "stats": {
            "eliminations": (0.473, 0.502),
            "assists": (0.502, 0.527),
            "deaths": (0.527, 0.557),
            "damage": (0.572, 0.615),
            "healing": (0.625, 0.668),
            "mitigation": (0.678, 0.719),
        },
    },
    "ingame_scoreboard_v2": {
        "name": (0.190, 0.350),
        "stats": {
            "eliminations": (0.370, 0.398),
            "assists": (0.393, 0.422),
            "deaths": (0.427, 0.455),
            "damage": (0.455, 0.500),
            "healing": (0.495, 0.540),
            "mitigation": (0.555, 0.610),
        },
    },
    "hero_detail_panel_scoreboard": {
        "name": (0.200, 0.420),
        "stats": {
            "eliminations": (0.350, 0.380),
            "assists": (0.380, 0.410),
            "deaths": (0.407, 0.436),
            "damage": (0.444, 0.489),
            "healing": (0.492, 0.535),
            "mitigation": (0.535, 0.580),
        },
    },
}


@dataclass(frozen=True)
class OcrPlayer:
    team: str
    slot_index: int
    player_name: str
    player_confidence: float
    hero_slug: Optional[str] = None
    hero_name: Optional[str] = None
    hero_confidence: Optional[float] = None
    eliminations: Optional[int] = None
    assists: Optional[int] = None
    deaths: Optional[int] = None
    damage: Optional[int] = None
    healing: Optional[int] = None
    mitigation: Optional[int] = None


@dataclass(frozen=True)
class NameCandidate:
    name: str
    confidence: float
    source: str
    is_latin: bool


def ocr_available() -> bool:
    return RapidOCR is not None


def ocr_cuda_requested() -> bool:
    value = os.getenv("OWTRACKER_OCR_CUDA", "").strip().lower()
    provider = os.getenv("OWTRACKER_OCR_PROVIDER", "").strip().lower()
    return value in {"1", "true", "yes", "on", "cuda", "gpu"} or provider in {"cuda", "gpu"}


def ocr_directml_requested() -> bool:
    provider = os.getenv("OWTRACKER_OCR_PROVIDER", "").strip().lower()
    value = os.getenv("OWTRACKER_OCR_DIRECTML", "").strip().lower()
    return provider in {"directml", "dml"} or value in {"1", "true", "yes", "on", "directml", "dml"}


def ocr_provider_label() -> str:
    if ocr_directml_requested():
        return "DirectML requested"
    if ocr_cuda_requested():
        return "CUDA requested"
    return "off"


def rapidocr_init_kwargs() -> dict[str, Any]:
    if not ocr_cuda_requested() or ocr_directml_requested():
        return {}

    # RapidOCR's UpdateParameters expects model_path to be present whenever a
    # Det/Cls/Rec option is overridden. Empty paths tell it to keep defaults.
    return {
        "det_use_cuda": True,
        "det_model_path": "",
        "cls_use_cuda": True,
        "cls_model_path": "",
        "rec_use_cuda": True,
        "rec_model_path": "",
    }


def install_directml_session_patch() -> None:
    if not ocr_directml_requested():
        return

    try:
        import rapidocr_onnxruntime.ch_ppocr_v2_cls.text_cls as cls_module
        import rapidocr_onnxruntime.ch_ppocr_v3_det.text_detect as det_module
        import rapidocr_onnxruntime.ch_ppocr_v3_rec.text_recognize as rec_module
        import rapidocr_onnxruntime.utils as rapid_utils
        from onnxruntime import GraphOptimizationLevel, InferenceSession, SessionOptions, get_available_providers
    except Exception:
        return

    class DirectMLOrtInferSession:
        def __init__(self, config: dict[str, Any]) -> None:
            sess_opt = SessionOptions()
            sess_opt.log_severity_level = 4
            sess_opt.enable_cpu_mem_arena = False
            sess_opt.graph_optimization_level = GraphOptimizationLevel.ORT_ENABLE_ALL

            cpu_ep = "CPUExecutionProvider"
            cpu_provider_options = {"arena_extend_strategy": "kSameAsRequested"}
            dml_ep = "DmlExecutionProvider"

            providers: list[Any] = []
            if dml_ep in get_available_providers():
                providers.append((dml_ep, {"device_id": 0}))
            providers.append((cpu_ep, cpu_provider_options))

            self._verify_model(config["model_path"])
            self.session = InferenceSession(
                config["model_path"],
                sess_options=sess_opt,
                providers=providers,
            )

            if dml_ep not in self.session.get_providers():
                warnings.warn(
                    f"{dml_ep} is not available; OCR inference is falling back to {cpu_ep}.",
                    RuntimeWarning,
                )

        def __call__(self, input_content: np.ndarray) -> np.ndarray:
            input_dict = dict(zip(self.get_input_names(), [input_content]))
            try:
                return self.session.run(self.get_output_names(), input_dict)
            except Exception as exc:
                raise rapid_utils.ONNXRuntimeError("ONNXRuntime inference failed.") from exc

        def get_input_names(self) -> list[str]:
            return [item.name for item in self.session.get_inputs()]

        def get_output_names(self) -> list[str]:
            return [item.name for item in self.session.get_outputs()]

        def get_character_list(self, key: str = "character") -> list[str]:
            return self.meta_dict[key].splitlines()

        def have_key(self, key: str = "character") -> bool:
            self.meta_dict = self.session.get_modelmeta().custom_metadata_map
            return key in self.meta_dict.keys()

        @staticmethod
        def _verify_model(model_path: str | Path) -> None:
            path = Path(model_path)
            if not path.exists():
                raise FileNotFoundError(f"{path} does not exists.")
            if not path.is_file():
                raise FileExistsError(f"{path} is not a file.")

    rapid_utils.OrtInferSession = DirectMLOrtInferSession
    det_module.OrtInferSession = DirectMLOrtInferSession
    rec_module.OrtInferSession = DirectMLOrtInferSession
    cls_module.OrtInferSession = DirectMLOrtInferSession


def ocr_engine():
    global _OCR_ENGINE
    if RapidOCR is None:
        return None
    if _OCR_ENGINE is None:
        install_directml_session_patch()
        if ocr_cuda_requested():
            try:
                import onnxruntime as ort

                if hasattr(ort, "preload_dlls"):
                    # Let ORT find CUDA/cuDNN DLLs from PyTorch or NVIDIA
                    # site-packages when onnxruntime-gpu is installed.
                    ort.preload_dlls()
            except Exception:
                pass
        _OCR_ENGINE = RapidOCR(**rapidocr_init_kwargs())
    return _OCR_ENGINE


def ocr_runtime_info() -> str:
    engine = ocr_engine()
    if engine is None:
        return "OCR unavailable"

    parts = []
    session_specs = [
        ("det", getattr(getattr(engine, "text_detector", None), "infer", None)),
        ("rec", getattr(getattr(engine, "text_recognizer", None), "session", None)),
        ("cls", getattr(getattr(engine, "text_cls", None), "infer", None)),
    ]
    for label, wrapper in session_specs:
        session = getattr(wrapper, "session", None)
        if session is None:
            continue
        try:
            providers = ",".join(session.get_providers())
        except Exception:
            providers = "unknown"
        parts.append(f"{label}={providers}")

    return f"OCR provider {ocr_provider_label()}; " + "; ".join(parts)


def preprocess_text_crop(crop: Image.Image) -> Image.Image:
    crop = crop.convert("RGB")
    crop = ImageOps.autocontrast(crop, cutoff=1)
    crop = ImageEnhance.Contrast(crop).enhance(1.45)
    crop = ImageEnhance.Sharpness(crop).enhance(1.55)
    return crop


def preprocess_white_name_crop(crop: Image.Image) -> Image.Image:
    rgb = np.asarray(ImageOps.autocontrast(crop.convert("RGB"), cutoff=1))
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    _hue, saturation, value = cv2.split(hsv)
    channel_min = rgb.min(axis=2)
    channel_max = rgb.max(axis=2)
    channel_spread = channel_max - channel_min

    # Player names are rendered as white text. The colored blue/purple/yellow
    # subtitle under a hidden name is a title, not a player name.
    mask = ((value > 145) & (saturation < 95)) | ((channel_min > 150) & (channel_spread < 70))
    mask = mask.astype("uint8") * 255
    kernel = np.ones((2, 2), np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
    mask = cv2.dilate(mask, kernel, iterations=1)

    output = np.full(mask.shape, 255, dtype="uint8")
    output[mask > 0] = 0
    output = cv2.resize(output, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
    return Image.fromarray(cv2.cvtColor(output, cv2.COLOR_GRAY2RGB))


def preprocess_gray_name_crop(crop: Image.Image) -> Image.Image:
    rgb = np.asarray(ImageOps.autocontrast(crop.convert("RGB"), cutoff=1))
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    clahe = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(4, 4))
    gray = clahe.apply(gray)
    gray = cv2.GaussianBlur(gray, (3, 3), 0)
    gray = cv2.resize(gray, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
    return Image.fromarray(cv2.cvtColor(gray, cv2.COLOR_GRAY2RGB))


def run_ocr(
    crop: Image.Image,
    *,
    fast: bool = False,
    deadline: float | None = None,
) -> list[tuple[str, float]]:
    engine = ocr_engine()
    if engine is None:
        return []
    if deadline is not None and time.monotonic() >= deadline:
        return []

    rgb_crop = crop.convert("RGB")
    if fast:
        attempts = [np.asarray(preprocess_text_crop(rgb_crop))]
    else:
        attempts = [
            np.asarray(preprocess_text_crop(rgb_crop)),
            np.asarray(rgb_crop),
            cv2.cvtColor(np.asarray(rgb_crop.convert("L")), cv2.COLOR_GRAY2RGB),
        ]
    result = None
    for attempt in attempts:
        if deadline is not None and time.monotonic() >= deadline:
            break
        result, _elapsed = engine(attempt)
        if result:
            break

    output: list[tuple[str, float]] = []
    for item in result or []:
        if len(item) < 3:
            continue
        text = str(item[1]).strip()
        try:
            confidence = float(item[2])
        except (TypeError, ValueError):
            confidence = 0.0
        output.append((text, confidence))
    return output


def is_cjk_character(character: str) -> bool:
    return "\u4e00" <= character <= "\u9fff"


def is_latin_character(character: str) -> bool:
    if not character.isalpha() or is_cjk_character(character):
        return False
    try:
        import unicodedata

        return "LATIN" in unicodedata.name(character)
    except ValueError:
        return bool(re.match(r"[A-Za-z]", character))


def normalize_latin_name(text: str) -> str:
    normalized = "".join(
        character
        for character in text.strip().upper()
        if character.isdecimal() or character in "_-" or is_latin_character(character)
    )
    normalized = normalized.strip("_-")
    return normalized


def choose_player_name(texts: list[tuple[str, float]]) -> tuple[Optional[str], float]:
    latin_candidates: list[tuple[float, str]] = []
    cjk_candidates: list[tuple[float, str]] = []

    for text, confidence in texts:
        latin = normalize_latin_name(text)
        if 3 <= len(latin) <= 16 and any(is_latin_character(character) for character in latin):
            latin_candidates.append((confidence, latin))
            continue

        cjk = "".join(
            character
            for character in text.strip()
            if is_cjk_character(character)
            or character.isdecimal()
            or character in "_-"
            or is_latin_character(character)
        )
        has_cjk = bool(re.search(r"[\u4e00-\u9fff]", cjk))
        has_latin = any(is_latin_character(character) for character in cjk)
        if not has_cjk and not has_latin:
            continue
        if has_cjk and has_latin and len(cjk) < 4:
            continue
        if 2 <= len(cjk) <= 16:
            cjk_candidates.append((confidence * 0.85, cjk))

    if latin_candidates:
        confidence, name = max(latin_candidates, key=lambda item: (item[0], len(item[1])))
        if confidence >= 0.45 or not cjk_candidates:
            return name, float(confidence)

    candidates = latin_candidates + cjk_candidates
    if not candidates:
        return None, 0.0

    confidence, name = max(candidates, key=lambda item: (item[0], len(item[1])))
    return name, float(confidence)


def is_latin_player_name(name: str) -> bool:
    return any(is_latin_character(character) for character in name) and not bool(
        re.search(r"[\u4e00-\u9fff]", name)
    )


def name_candidate_from_texts(source: str, texts: list[tuple[str, float]]) -> NameCandidate | None:
    name, confidence = choose_player_name(texts)
    if not name:
        return None
    return NameCandidate(
        name=name,
        confidence=float(confidence),
        source=source,
        is_latin=is_latin_player_name(name),
    )


def rank_name_candidates(candidates: list[NameCandidate]) -> tuple[Optional[str], float]:
    if not candidates:
        return None, 0.0

    groups: dict[str, list[NameCandidate]] = {}
    for candidate in candidates:
        groups.setdefault(candidate.name, []).append(candidate)

    has_latin = any(candidate.is_latin for candidate in candidates)
    scored: list[tuple[float, float, str]] = []
    for name, items in groups.items():
        best_confidence = max(item.confidence for item in items)
        is_latin = any(item.is_latin for item in items)
        letters = sum(1 for character in name if is_latin_character(character))
        digits = len(re.findall(r"[0-9]", name))
        crop_labels = {item.source.split(":", 1)[0] for item in items}
        vote_bonus = min(0.14, 0.035 * (len(items) - 1))
        length_bonus = min(0.14, len(name) * 0.009)
        source_bonus = 0.0
        if any("generic" in item.source for item in items):
            source_bonus += 0.045
        if any("white" in item.source for item in items):
            source_bonus += 0.035
        if any("gray" in item.source for item in items):
            source_bonus += 0.025

        latin_bonus = 0.10 if is_latin else 0.0
        cjk_penalty = 0.35 if has_latin and not is_latin else 0.0
        short_penalty = 0.06 if is_latin and letters <= 3 else 0.0
        digit_penalty = 0.22 if is_latin and digits > max(letters, 1) else 0.0
        right_guard_digit_penalty = (
            0.20
            if is_latin
            and digits >= 2
            and all(("right_guard" in item.source or "suffix_guard" in item.source) for item in items)
            else 0.0
        )

        containment_bonus = 0.0
        containment_penalty = 0.0
        for other_name, other_items in groups.items():
            if other_name == name:
                continue
            other_best_confidence = max(item.confidence for item in other_items)
            other_crop_labels = {item.source.split(":", 1)[0] for item in other_items}
            if len(name) > len(other_name) and other_name and other_name in name:
                suffix = name[len(other_name) :] if name.startswith(other_name) else ""
                digit_suffix_from_wide_crop = (
                    bool(suffix)
                    and suffix.isdecimal()
                    and 1 <= len(suffix) <= 4
                    and bool(crop_labels)
                    and all(
                        "wide" in crop_label
                        or "right_guard" in crop_label
                        or "suffix_guard" in crop_label
                        for crop_label in crop_labels
                    )
                )
                if digit_suffix_from_wide_crop:
                    containment_penalty = max(containment_penalty, 0.34)
                    continue
                # A longer string that contains a clean shorter one is often
                # badge/title bleed at the crop edge (for example SHANE being
                # read as EMASHANE). Only trust it if multiple independent
                # crop positions support it with clearly stronger confidence.
                has_independent_support = len(crop_labels) >= 2
                clearly_stronger = best_confidence >= other_best_confidence + 0.08
                prefix_restoration = (
                    other_name
                    and name.endswith(other_name)
                    and 1 <= len(name) - len(other_name) <= 6
                    and best_confidence >= other_best_confidence - 0.08
                    and (
                        len(name) - len(other_name) <= 2
                        or any("no_badge_left" in item.source for item in items)
                    )
                )
                if prefix_restoration:
                    containment_bonus = max(containment_bonus, 0.16)
                elif has_independent_support and clearly_stronger:
                    containment_bonus = max(containment_bonus, 0.08)
                else:
                    containment_penalty = max(containment_penalty, 0.20)
            if len(name) < len(other_name) and name and name in other_name:
                # Do not punish the shorter candidate by default; it may be
                # the true white player name while the longer one came from a
                # contaminated crop. Give it a small lift if independent crops
                # or white/gray preprocessing agree.
                suffix = other_name[len(name) :] if other_name.startswith(name) else ""
                other_digit_suffix_from_wide_crop = (
                    bool(suffix)
                    and suffix.isdecimal()
                    and 1 <= len(suffix) <= 4
                    and bool(other_crop_labels)
                    and all(
                        "wide" in crop_label
                        or "right_guard" in crop_label
                        or "suffix_guard" in crop_label
                        for crop_label in other_crop_labels
                    )
                )
                if other_digit_suffix_from_wide_crop:
                    containment_bonus = max(containment_bonus, 0.12)
                    continue
                likely_missing_prefix = (
                    other_name.endswith(name)
                    and 1 <= len(other_name) - len(name) <= 6
                    and other_best_confidence >= best_confidence - 0.12
                )
                likely_missing_suffix = (
                    other_name.startswith(name)
                    and 1 <= len(other_name) - len(name) <= 8
                    and other_best_confidence >= best_confidence - 0.12
                )
                if likely_missing_prefix or likely_missing_suffix:
                    containment_penalty = max(containment_penalty, 0.22)
                elif len(crop_labels) >= 2 or crop_labels != other_crop_labels:
                    containment_bonus = max(containment_bonus, 0.06)

        score = (
            best_confidence
            + vote_bonus
            + length_bonus
            + source_bonus
            + latin_bonus
            + containment_bonus
            - cjk_penalty
            - short_penalty
            - digit_penalty
            - right_guard_digit_penalty
            - containment_penalty
        )
        scored.append((score, best_confidence, name))

    score, confidence, name = max(scored, key=lambda item: (item[0], item[1], len(item[2])))
    if score < 0.45:
        return None, 0.0
    return name, float(min(0.99, max(confidence, score)))


def parse_int(text: str) -> Optional[int]:
    digits = re.sub(r"[^0-9]", "", text)
    if not digits:
        return None
    try:
        return int(digits)
    except ValueError:
        return None


@lru_cache(maxsize=1)
def load_digit_templates() -> dict[str, list[np.ndarray]]:
    if not DIGIT_TEMPLATE_PATH.exists():
        return {}

    payload = json.loads(DIGIT_TEMPLATE_PATH.read_text(encoding="utf-8"))
    templates: dict[str, list[np.ndarray]] = {}
    for digit, items in payload.get("templates", {}).items():
        templates[digit] = [np.array(item, dtype="uint8") for item in items]
    return templates


def digit_mask(crop: np.ndarray) -> np.ndarray:
    hsv = cv2.cvtColor(crop, cv2.COLOR_RGB2HSV)
    _hue, saturation, value = cv2.split(hsv)
    mask = ((value > 155) & (saturation < 115)).astype("uint8") * 255
    return cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))


def raw_digit_boxes(mask: np.ndarray) -> list[tuple[int, int, int, int, int]]:
    count, _labels, stats, _centroids = cv2.connectedComponentsWithStats(mask, 8)
    boxes: list[tuple[int, int, int, int, int]] = []

    for index in range(1, count):
        x, y, width, height, area = stats[index]
        if area >= 5 and height >= 8 and width >= 2:
            boxes.append((int(x), int(y), int(width), int(height), int(area)))

    return sorted(boxes, key=lambda box: box[0])


def split_digit_box(box: tuple[int, int, int, int, int]) -> list[tuple[int, int, int, int, int]]:
    x, y, width, height, area = box
    typical_width = max(10, height * 0.72)
    part_count = max(1, int(round(width / typical_width)))

    if part_count == 1 or width < height * 1.25:
        return [box]

    parts = []
    for index in range(part_count):
        start_x = x + round(index * width / part_count)
        end_x = x + round((index + 1) * width / part_count)
        parts.append((start_x, y, end_x - start_x, height, max(1, area // part_count)))
    return parts


def digit_boxes(mask: np.ndarray) -> list[tuple[int, int, int, int, int]]:
    boxes: list[tuple[int, int, int, int, int]] = []
    for box in raw_digit_boxes(mask):
        boxes.extend(split_digit_box(box))
    return sorted(boxes, key=lambda box: box[0])


def normalize_digit(mask: np.ndarray, box: tuple[int, int, int, int, int]) -> np.ndarray:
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
    return (canvas > 0).astype("uint8")


def template_score(candidate: np.ndarray, template: np.ndarray) -> float:
    intersection = np.logical_and(candidate, template).sum()
    union = np.logical_or(candidate, template).sum()
    return float(intersection / (union + 1e-6))


def classify_digit(candidate: np.ndarray, templates: dict[str, list[np.ndarray]]) -> tuple[str, float]:
    best_digit = ""
    best_score = 0.0

    for digit, digit_templates in templates.items():
        for template in digit_templates:
            score = template_score(candidate, template)
            if score > best_score:
                best_score = score
                best_digit = digit

    return best_digit, best_score


def read_cell_int_with_templates(image: Image.Image, box: tuple[int, int, int, int]) -> tuple[Optional[int], float]:
    templates = load_digit_templates()
    if not templates:
        return None, 0.0

    crop = np.asarray(image.crop(box).convert("RGB"))
    mask = digit_mask(crop)
    boxes = digit_boxes(mask)
    if not boxes:
        return None, 0.0

    digits = []
    scores = []
    for box_item in boxes:
        digit, score = classify_digit(normalize_digit(mask, box_item), templates)
        if not digit:
            return None, 0.0
        digits.append(digit)
        scores.append(score)

    return int("".join(digits)), float(sum(scores) / len(scores))


def read_cell_int(image: Image.Image, box: tuple[int, int, int, int], min_confidence: float = 0.62) -> Optional[int]:
    template_value, template_confidence = read_cell_int_with_templates(image, box)
    if template_value is not None and template_confidence >= 0.45:
        return template_value

    crop = image.crop(box)
    texts = run_ocr(crop)
    if not texts:
        return None

    text, confidence = max(texts, key=lambda item: item[1])
    if confidence < min_confidence:
        return None
    return parse_int(text)


def choose_player_name_from_crops(
    original_crop: Image.Image,
    hdr_crop: Image.Image,
    *,
    fast: bool = False,
    deadline: float | None = None,
) -> tuple[Optional[str], float]:
    original_name, original_confidence = choose_player_name(run_ocr(original_crop, fast=fast, deadline=deadline))
    if original_name and original_confidence >= 0.60:
        return original_name, original_confidence

    if deadline is not None and time.monotonic() >= deadline:
        return original_name, original_confidence

    hdr_name, hdr_confidence = choose_player_name(run_ocr(hdr_crop, fast=fast, deadline=deadline))
    if hdr_name and (not original_name or hdr_confidence >= original_confidence + 0.05):
        return hdr_name, hdr_confidence
    return original_name, original_confidence


def choose_player_name_from_white_text(
    original_crop: Image.Image,
    hdr_crop: Image.Image,
    *,
    fast: bool = False,
    deadline: float | None = None,
) -> tuple[Optional[str], float]:
    texts = run_ocr(preprocess_white_name_crop(original_crop), fast=fast, deadline=deadline)
    name, confidence = choose_player_name(texts)
    if name and confidence >= 0.45:
        return name, confidence

    if deadline is not None and time.monotonic() >= deadline:
        return None, 0.0

    texts = run_ocr(preprocess_white_name_crop(hdr_crop), fast=fast, deadline=deadline)
    name, confidence = choose_player_name(texts)
    if name and confidence >= 0.45:
        return name, confidence

    return None, 0.0


def choose_player_name_from_votes(
    crop_pairs: list[tuple[str, Image.Image, Image.Image]],
    *,
    fast: bool = False,
    deadline: float | None = None,
) -> tuple[Optional[str], float]:
    candidates: list[NameCandidate] = []
    for label, original_crop, hdr_crop in crop_pairs:
        if deadline is not None and time.monotonic() >= deadline:
            break

        generic_candidate = name_candidate_from_texts(
            f"{label}:generic",
            run_ocr(original_crop, fast=True, deadline=deadline),
        )
        if generic_candidate is not None:
            candidates.append(generic_candidate)

        # Lobby scans need to stay snappy. A clear Latin hit from the normal
        # nameplate crop is usually better than the white mask on HDR captures.
        if fast and generic_candidate and generic_candidate.is_latin:
            letters = sum(1 for character in generic_candidate.name if is_latin_character(character))
            minimum_confidence = 0.72 if label.endswith("base") else 0.65
            short_name_threshold = 0.65 if fast else 0.86
            strong_short_name = letters == 3 and generic_candidate.confidence >= short_name_threshold
            strong_alnum_scan_name = (
                fast
                and len(generic_candidate.name) >= 3
                and generic_candidate.confidence >= 0.65
            )
            if (
                (letters >= 4 and generic_candidate.confidence >= minimum_confidence)
                or strong_short_name
                or strong_alnum_scan_name
            ):
                name, confidence = rank_name_candidates(candidates)
                if name:
                    return name, confidence

        if deadline is not None and time.monotonic() >= deadline:
            break

        white_candidate = name_candidate_from_texts(
            f"{label}:white",
            run_ocr(preprocess_white_name_crop(original_crop), fast=True, deadline=deadline),
        )
        if white_candidate is not None:
            candidates.append(white_candidate)

        if not fast and "no_badge_left" in label:
            continue

        name, confidence = rank_name_candidates(candidates)
        if name and is_latin_player_name(name):
            letters = sum(1 for character in name if is_latin_character(character))
            crop_label_count = len({candidate.source.split(":", 1)[0] for candidate in candidates})
            source_kind_count = len(
                {
                    candidate.source.split(":", 1)[1]
                    for candidate in candidates
                    if ":" in candidate.source
                }
            )
            crop_labels_seen = {candidate.source.split(":", 1)[0] for candidate in candidates}
            suffix_guard_seen = any(
                "right_guard" in crop_label or "suffix_guard" in crop_label
                for crop_label in crop_labels_seen
            )
            if fast and ((letters >= 4 and confidence >= 0.68) or (letters == 3 and confidence >= 0.92)):
                return name, confidence
            if (
                not fast
                and suffix_guard_seen
                and (crop_label_count >= 2 or source_kind_count >= 2)
                and ((letters >= 4 and confidence >= 0.82) or (letters == 3 and confidence >= 0.94))
            ):
                return name, confidence

        if fast or label != "base":
            continue

        name, confidence = rank_name_candidates(candidates)
        if name and confidence >= 0.72:
            continue

        if deadline is not None and time.monotonic() >= deadline:
            break

        for source, crop in (
            (f"{label}:generic_hdr", hdr_crop),
            (f"{label}:white_hdr", preprocess_white_name_crop(hdr_crop)),
            (f"{label}:gray", preprocess_gray_name_crop(original_crop)),
        ):
            if deadline is not None and time.monotonic() >= deadline:
                break
            candidate = name_candidate_from_texts(source, run_ocr(crop, fast=True, deadline=deadline))
            if candidate is not None:
                candidates.append(candidate)

    return rank_name_candidates(candidates)


def name_ranges_for_layout(layout_name: str) -> list[tuple[float, float]]:
    ranges = [SCOREBOARD_LAYOUTS.get(layout_name, SCOREBOARD_LAYOUTS["standard_scoreboard"])["name"]]
    if layout_name == "ingame_scoreboard_v2":
        standard_range = SCOREBOARD_LAYOUTS["standard_scoreboard"]["name"]
        if standard_range not in ranges:
            ranges.append(standard_range)
    return ranges


def name_range_variants(
    name_x1_ratio: float,
    name_x2_ratio: float,
    *,
    fast: bool,
) -> list[tuple[str, float, float]]:
    # The left edge of the nameplate often contains the circular level/rank
    # badge. It is not part of the player name, and HDR bloom can make OCR
    # read its rim or icon as letters. Keep the base crop for safety, but give
    # the voter cleaner crops that start just after the badge.
    if fast:
        return [
            ("base", name_x1_ratio, name_x2_ratio),
            ("badge_safe", name_x1_ratio + 0.018, name_x2_ratio + 0.020),
            ("wide", name_x1_ratio + 0.004, name_x2_ratio + 0.035),
        ]
    variants = [
        # Some scoreboard rows have no circular badge/title before the name.
        # In that layout the text starts much farther left, so the normal
        # badge-safe crops can chop off the first letters (ELGATO -> LGATO).
        # Keep the right edge conservative so scoreboard numbers are less
        # likely to bleed into the OCR result.
        ("no_badge_left", max(0.0, name_x1_ratio - 0.045), name_x2_ratio),
        ("base", name_x1_ratio, name_x2_ratio),
        ("badge_safe", name_x1_ratio + 0.018, name_x2_ratio + 0.020),
        ("wide", name_x1_ratio + 0.004, name_x2_ratio + 0.035),
        ("right_guard", name_x1_ratio, name_x2_ratio + 0.055),
        ("suffix_guard", name_x1_ratio + 0.002, name_x2_ratio + 0.075),
    ]
    return variants


def read_cell_int_with_hdr_fallback(
    original_image: Image.Image,
    hdr_image: Image.Image,
    box: tuple[int, int, int, int],
) -> Optional[int]:
    original_value = read_cell_int(original_image, box)
    if original_value is not None:
        return original_value
    return read_cell_int(hdr_image, box)


def band_from_details(details: dict[str, Any], team: str) -> Optional[dict[str, Any]]:
    band = details.get(f"{team}_band")
    return band if isinstance(band, dict) else None


def extract_scoreboard_players(
    image: Image.Image,
    *,
    team_size: Optional[int],
    detection_details: dict[str, Any],
    include_stats: bool,
    include_heroes: bool = False,
    fast_names: bool = False,
    deadline: float | None = None,
) -> tuple[list[OcrPlayer], str]:
    if not ocr_available():
        return [], "No local OCR engine is installed."

    if not team_size:
        return [], "Could not detect team size, so OCR row slicing was skipped."

    working_image = normalize_hdr_for_ocr(image)
    width, _height = image.size
    layout_name = str(detection_details.get("layout") or "standard_scoreboard")
    layout = SCOREBOARD_LAYOUTS.get(layout_name, SCOREBOARD_LAYOUTS["standard_scoreboard"])
    name_ranges = name_ranges_for_layout(layout_name)
    stat_columns = layout["stats"]

    players: list[OcrPlayer] = []

    for team in ("blue", "red"):
        band = band_from_details(detection_details, team)
        if not band:
            continue

        top = int(band["top"])
        height = int(band["height"])
        row_count = int(detection_details.get(f"{team}_rows") or team_size)
        if row_count not in (4, 5, 6):
            row_count = team_size
        row_height = height / row_count

        for slot_index in range(1, row_count + 1):
            if deadline is not None and time.monotonic() >= deadline:
                return players, f"OCR stopped at the scan time budget after reading {len(players)} players."

            row_top = round(top + (slot_index - 1) * row_height)
            row_bottom = round(top + slot_index * row_height)
            inset = max(4, round(row_height * 0.06))
            if layout_name == "hero_detail_panel_scoreboard":
                name_bottom = row_bottom - inset
            else:
                name_bottom = min(row_bottom - inset, round(row_top + row_height * 0.80))
            name = None
            confidence = 0.0
            crop_pairs: list[tuple[str, Image.Image, Image.Image]] = []
            for name_x1_ratio, name_x2_ratio in name_ranges:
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
                        fast=fast_names,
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
                                working_image.crop(name_box),
                            )
                        )

            candidate_name, candidate_confidence = choose_player_name_from_votes(
                crop_pairs,
                fast=fast_names,
                deadline=deadline,
            )
            if candidate_name:
                name = candidate_name
                confidence = candidate_confidence
            if not name and not include_stats:
                continue

            hero_slug = None
            hero_name = None
            hero_confidence = None
            if include_heroes:
                hero_slot_match = recognize_hero_slot(
                    image,
                    team=team,
                    slot_index=slot_index,
                    team_size=row_count,
                    detection_details=detection_details,
                ) or recognize_hero_slot(
                    working_image,
                    team=team,
                    slot_index=slot_index,
                    team_size=row_count,
                    detection_details=detection_details,
                )
                if hero_slot_match is not None:
                    hero_match = hero_slot_match.match
                    hero_slug = hero_match.slug
                    hero_name = hero_match.name
                    hero_confidence = hero_match.confidence
                    save_auto_template_if_confident(
                        hero_slot_match,
                        label=f"{team}_{slot_index}_{name or 'blank'}_{hero_match.slug}",
                    )

            values: dict[str, Optional[int]] = {
                "eliminations": None,
                "assists": None,
                "deaths": None,
                "damage": None,
                "healing": None,
                "mitigation": None,
            }

            if include_stats:
                for field, (x1_ratio, x2_ratio) in stat_columns.items():
                    box = (
                        round(width * x1_ratio),
                        row_top + inset,
                        round(width * x2_ratio),
                        row_bottom - inset,
                    )
                    values[field] = read_cell_int_with_hdr_fallback(image, working_image, box)

            players.append(
                OcrPlayer(
                    team=team,
                    slot_index=slot_index,
                    player_name=name or "",
                    player_confidence=confidence,
                    hero_slug=hero_slug,
                    hero_name=hero_name,
                    hero_confidence=hero_confidence,
                    **values,
                )
            )

    if not players:
        return [], "OCR ran, but no player names passed the confidence filters."

    named_players = sum(1 for player in players if player.player_name.strip())
    if named_players == len(players):
        return players, f"Read {len(players)} player names from the scoreboard."
    if named_players:
        return players, f"Read {len(players)} scoreboard rows; {named_players} names passed OCR."
    return players, f"Read {len(players)} scoreboard rows, but no player names passed OCR."

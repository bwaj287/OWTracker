from __future__ import annotations

import cv2
import numpy as np
from PIL import Image


def normalize_hdr_for_ocr(image: Image.Image) -> Image.Image:
    """Tone-map HDR-looking screenshots into a steadier SDR image for OCR.

    The original screenshot is still kept on disk. This working copy darkens
    clipped highlights and restores local contrast so scoreboard text and hero
    portraits survive bright HDR captures better.
    """
    rgb = np.asarray(image.convert("RGB")).astype("uint8")
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB)
    lightness, a_channel, b_channel = cv2.split(lab)

    lightness_float = lightness.astype("float32") / 255.0
    low, high = np.percentile(lightness_float, (0.8, 99.2))
    if high - low > 0.02:
        lightness_float = np.clip((lightness_float - low) / (high - low), 0.0, 1.0)

    # Gamma > 1 darkens the blown-out scoreboard whites without crushing shadows.
    lightness_float = np.power(lightness_float, 1.28)
    lightness_mapped = np.clip(lightness_float * 255, 0, 255).astype("uint8")
    lightness_mapped = cv2.createCLAHE(clipLimit=1.7, tileGridSize=(8, 8)).apply(lightness_mapped)

    corrected = cv2.cvtColor(cv2.merge([lightness_mapped, a_channel, b_channel]), cv2.COLOR_LAB2RGB)

    hsv = cv2.cvtColor(corrected, cv2.COLOR_RGB2HSV).astype("float32")
    hue, saturation, value = cv2.split(hsv)
    saturation *= 0.9
    value *= 0.92

    bright_mask = value > 220
    saturation[bright_mask] *= 0.72
    value[bright_mask] = 220 + (value[bright_mask] - 220) * 0.35

    corrected = cv2.cvtColor(
        cv2.merge(
            [
                hue,
                np.clip(saturation, 0, 255),
                np.clip(value, 0, 255),
            ]
        ).astype("uint8"),
        cv2.COLOR_HSV2RGB,
    )
    return Image.fromarray(corrected, mode="RGB")

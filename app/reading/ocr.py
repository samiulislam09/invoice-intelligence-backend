"""OCR with Tesseract running in-process, plus the image clean-up poor scans need."""

import os
import re

os.environ.setdefault("OMP_THREAD_LIMIT", "1")  # parallelism comes from worker processes

import cv2
import numpy as np
import tesserocr
from PIL import Image

from ..config import settings
from .layout import PageLayout, Word

GOOD_ENOUGH = 0.80
UNSURE = 0.90  # below this, a second opinion is worth its time
MAX_SIDE = 4200
_api: tesserocr.PyTessBaseAPI | None = None

_L_FOR_I = re.compile(r"l[bcdfghjkmnpqrstvwxz][a-z]{3}")


def _tesseract() -> tesserocr.PyTessBaseAPI:
    global _api
    if _api is None:
        _api = tesserocr.PyTessBaseAPI(
            path=str(settings.tessdata_dir),
            lang="eng",
            psm=tesserocr.PSM.AUTO,
            oem=tesserocr.OEM.LSTM_ONLY,
        )
        _api.SetVariable("debug_file", "/dev/null")
    return _api


def ocr_image(image: Image.Image) -> tuple[PageLayout, float]:
    """Read an image. Returns the words and the mean confidence (0-1)."""
    layout, conf, _ = ocr_readings(image, again=False)
    return layout, conf


def ocr_readings(image: Image.Image, again: bool = True) -> tuple[PageLayout, float, list[PageLayout]]:
    """Like ocr_image. With `again`, a poor page is read three more times with other settings, to compare."""
    gray = np.asarray(image.convert("L"))
    height, width = gray.shape
    base, to_base = _normalise(gray)

    best = _recognise(base)
    matrix, upright = np.eye(3), base
    if best[1] < GOOD_ENOUGH:
        # Work harder only on pages that need it.
        cleaned = _clean(base)
        sparse = tesserocr.PSM.SPARSE_TEXT
        attempts = (best, _recognise(cleaned), _recognise(cleaned, sparse))
        best = max(attempts, key=_score)
        if best[1] < 0.6:
            for turns in (1, 3, 2):
                rotated, m = _rotate(base, turns)
                candidate = _recognise(rotated)
                if _score(candidate) > _score(best) * 1.3:
                    best, matrix, upright = candidate, m, rotated
    words, conf = best
    to_page = np.linalg.inv(matrix @ to_base)
    transform = [float(v) for v in to_page[:2].flatten()]
    others = []
    if again and conf < UNSURE:
        block = tesserocr.PSM.SINGLE_BLOCK
        for img, mode in ((upright, block), (_sharpen(upright), tesserocr.PSM.AUTO), (_even_light(upright), block)):
            others.append(PageLayout(width, height, _recognise(img, mode)[0], transform))
    return PageLayout(width, height, words, transform), conf, others


def _score(result: tuple[list[Word], float]) -> float:
    """Confidently read characters: rewards both reading more and reading better."""
    return sum(len(w.text) * w.conf for w in result[0] if w.conf > 0.5)


def _normalise(gray: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Scale to a size Tesseract reads well and straighten. Also returns the 3x3 transform used."""
    height, width = gray.shape
    scale = 1.0
    if max(height, width) < 2000:
        scale = min(3.0, 2400 / max(height, width))
    elif max(height, width) > MAX_SIDE:
        scale = MAX_SIDE / max(height, width)
    if scale != 1.0:
        interpolation = cv2.INTER_CUBIC if scale > 1 else cv2.INTER_AREA
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=interpolation)
    matrix = np.diag([scale, scale, 1.0])

    angle = _skew(gray)
    if abs(angle) >= 0.2:
        h, w = gray.shape
        turn = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
        gray = cv2.warpAffine(gray, turn, (w, h), flags=cv2.INTER_LINEAR, borderValue=255)
        matrix = np.vstack([turn, [0, 0, 1]]) @ matrix
    return gray, matrix


def _skew(gray: np.ndarray, limit: float = 8.0) -> float:
    """Angle that makes text rows sharpest in the horizontal projection."""
    small = cv2.resize(gray, None, fx=700 / max(gray.shape), fy=700 / max(gray.shape), interpolation=cv2.INTER_AREA)
    ink = cv2.threshold(cv2.medianBlur(small, 3), 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    h, w = ink.shape

    def sharpness(angle: float) -> float:
        m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
        rows = cv2.warpAffine(ink, m, (w, h)).sum(axis=1, dtype=np.float64)
        return float(((rows[1:] - rows[:-1]) ** 2).sum())

    coarse = max(np.arange(-limit, limit + 0.1, 1.0), key=sharpness)
    fine = max(np.arange(coarse - 0.8, coarse + 0.81, 0.2), key=sharpness)
    return float(fine) if sharpness(fine) > sharpness(0) * 1.05 else 0.0


def _clean(gray: np.ndarray) -> np.ndarray:
    """Remove speckle and uneven lighting."""
    denoised = cv2.medianBlur(gray, 3)
    background = cv2.medianBlur(cv2.dilate(denoised, np.ones((7, 7), np.uint8)), 31)
    flat = 255 - cv2.absdiff(denoised, background)
    return cv2.normalize(flat, None, 0, 255, cv2.NORM_MINMAX)


def _sharpen(gray: np.ndarray) -> np.ndarray:
    return cv2.addWeighted(gray, 1.7, cv2.GaussianBlur(gray, (0, 0), 2), -0.7, 0)


def _even_light(gray: np.ndarray) -> np.ndarray:
    """Remove shadows and folds without touching thin strokes, then soften the grain."""
    background = cv2.medianBlur(cv2.dilate(gray, np.ones((15, 15), np.uint8)), 51)
    return cv2.GaussianBlur(cv2.divide(gray, background, scale=255), (0, 0), 1.0)


def _rotate(gray: np.ndarray, turns: int) -> tuple[np.ndarray, np.ndarray]:
    """Rotate by quarter turns counter-clockwise, with the matching transform."""
    h, w = gray.shape
    m = {
        1: [[0, 1, 0], [-1, 0, w], [0, 0, 1]],
        2: [[-1, 0, w], [0, -1, h], [0, 0, 1]],
        3: [[0, -1, h], [1, 0, 0], [0, 0, 1]],
    }[turns]
    return np.ascontiguousarray(np.rot90(gray, turns)), np.array(m, dtype=float)


def fix_capital_i(word: str) -> str:
    """Tesseract reads "Invoice" as "lnvoice" in many fonts. No English word of this length starts with l and a consonant."""
    return "I" + word[1:] if _L_FOR_I.match(word) else word


def _recognise(gray: np.ndarray, mode: int = tesserocr.PSM.AUTO) -> tuple[list[Word], float]:
    api = _tesseract()
    api.SetPageSegMode(mode)
    height, width = gray.shape
    api.SetImageBytes(gray.tobytes(), width, height, 1, width)
    api.SetSourceResolution(300)
    words: list[Word] = []
    weight = total = 0.0
    for row in api.GetTSVText(0).splitlines():
        cols = row.split("\t")
        if len(cols) < 12 or cols[0] != "5":
            continue
        text, conf = cols[11].strip(), float(cols[10]) / 100
        x, y, w, h = (int(v) for v in cols[6:10])
        if not text or conf < 0.1 or not any(c.isalnum() or c in "$€£₹¥%#&+-" for c in text):
            continue
        if h > height * 0.2 or w > width * 0.9:
            continue  # borders and shading read as text
        words.append(Word(x, y, x + w, y + h, fix_capital_i(text), conf))
        weight += len(text)
        total += len(text) * conf
    api.Clear()
    return words, (total / weight if weight else 0.0)

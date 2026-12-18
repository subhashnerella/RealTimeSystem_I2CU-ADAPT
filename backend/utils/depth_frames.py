"""
Depth frame files.

New frames are stored as the 8-bit image the YOLO depth model reads,
cv2.normalize(depth_mm, None, 0, 255, cv2.NORM_MINMAX), in a lossless PNG (issue #1).
That image no longer holds the real distances, so the statistics the depth pipeline reports
(computed from the millimetre values at capture) and the recording frame rate are stored in
the PNG's text fields. min_depth and max_depth are the values that 0 and 255 stand for.

Older recordings store the raw uint16 millimetres as a gzipped .npy array (.gz).
Both formats can be read.
"""
import gzip

import cv2
import numpy as np
from PIL import Image
from PIL.PngImagePlugin import PngInfo

FRAME_EXTENSION = ".png"
FRAME_EXTENSIONS = (".png", ".gz")
STAT_KEYS = ("min_depth", "max_depth", "mean_depth", "median_depth", "valid_pixels")


def is_depth_frame(filename):
    """True for a depth frame file of either format"""
    return filename.lower().endswith(FRAME_EXTENSIONS)


def depth_stats(depth_mm):
    """Statistics of a depth frame in millimetres, as reported in the depth results JSON"""
    return {
        "min_depth": float(depth_mm.min()),
        "max_depth": float(depth_mm.max()),
        "mean_depth": float(depth_mm.mean()),
        "median_depth": float(np.median(depth_mm)),
        "valid_pixels": int((depth_mm > 0).sum()),
    }


def to_model_image(depth_mm):
    """The 8-bit grayscale image the YOLO depth model reads (min-max scaled per frame)"""
    return cv2.normalize(depth_mm, None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)


def save_depth_frame(path, depth_mm, fps=None):
    """Save a depth frame (uint16 millimetres) as the model's 8-bit image, with its statistics"""
    depth_mm = depth_mm.astype(np.uint16, copy=False)
    info = PngInfo()
    for key, value in depth_stats(depth_mm).items():
        info.add_text(key, str(value))
    info.add_text("depth_units", "mm")
    info.add_text("scaling", "cv2.NORM_MINMAX per frame: 0 = min_depth, 255 = max_depth")
    if fps:
        info.add_text("fps", str(fps))
    Image.fromarray(to_model_image(depth_mm)).save(path, pnginfo=info, compress_level=6)


def load_depth_frame(path):
    """
    Read a depth frame of either format.

    Returns (model_image, stats, fps): the 8-bit image the YOLO model reads, the millimetre
    statistics, and the recording frame rate if the file stores it (otherwise None).
    Returns (None, None, None) if the file cannot be read.
    """
    try:
        if path.lower().endswith(".png"):
            with Image.open(path) as img:
                image = np.array(img)
                text = dict(img.text)
            stats = {key: float(text[key]) for key in STAT_KEYS}
            stats["valid_pixels"] = int(stats["valid_pixels"])
            fps = float(text["fps"]) if "fps" in text else None
            return image, stats, fps

        with gzip.open(path, "rb") as f:
            try:
                depth_mm = np.load(f)
            except Exception:
                f.seek(0)
                depth_mm = np.loadtxt(f, dtype=np.uint16)
        return to_model_image(depth_mm), depth_stats(depth_mm), None
    except Exception:
        return None, None, None

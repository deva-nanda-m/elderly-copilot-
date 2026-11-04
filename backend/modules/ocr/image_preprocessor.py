"""
Image Preprocessor Module for Medicine Package Photography.
Provides robust orientation correction, adaptive contrast enhancement,
noise reduction, and text sharpening without destroying fine text details.
"""

import io
import logging
from dataclasses import dataclass
from typing import Optional, Tuple, Union

import numpy as np
from PIL import Image, ImageOps

logger = logging.getLogger("ocr.preprocessor")


@dataclass
class PreprocessorConfig:
    """Configurable pipeline options for image preprocessing."""
    auto_orient: bool = True
    resize_small: bool = True
    min_dimension: int = 800
    max_dimension: int = 2400
    enhance_contrast: bool = True
    clip_limit: float = 2.0
    reduce_noise: bool = True
    sharpen: bool = True
    grayscale_for_ocr: bool = False


class ImagePreprocessor:
    """Safely preprocesses medicine package photos before OCR processing."""

    def __init__(self, config: Optional[PreprocessorConfig] = None):
        self.config = config or PreprocessorConfig()

    def load_image(
        self,
        image_input: Union[str, bytes, io.BytesIO, np.ndarray, Image.Image]
    ) -> np.ndarray:
        """
        Safely loads an image from various input types and returns a numpy BGR/RGB array.
        """
        try:
            if isinstance(image_input, np.ndarray):
                return image_input.copy()

            if isinstance(image_input, (str, bytes, io.BytesIO)):
                if isinstance(image_input, bytes):
                    buf = io.BytesIO(image_input)
                elif isinstance(image_input, io.BytesIO):
                    buf = image_input
                else:
                    buf = image_input
                pil_img = Image.open(buf)
            elif isinstance(image_input, Image.Image):
                pil_img = image_input
            else:
                raise ValueError(f"Unsupported image input type: {type(image_input)}")

            if self.config.auto_orient:
                try:
                    pil_img = ImageOps.exif_transpose(pil_img)
                except Exception as exif_err:
                    logger.debug("EXIF orientation transpose skipped: %s", exif_err)

            if pil_img.mode != "RGB":
                pil_img = pil_img.convert("RGB")

            return np.array(pil_img)

        except Exception as err:
            logger.error("Failed to load image safely: %s", err)
            raise ValueError(f"Unreadable or corrupt image: {err}") from err

    def preprocess(
        self,
        image_input: Union[str, bytes, io.BytesIO, np.ndarray, Image.Image],
        custom_config: Optional[PreprocessorConfig] = None
    ) -> Tuple[np.ndarray, np.ndarray]:
        """
        Applies configurable preprocessing to the input image.
        Returns:
            Tuple of (preprocessed_image_ndarray, original_image_ndarray)
        If any preprocessing stage fails, the original image is preserved as fallback.
        """
        cfg = custom_config or self.config
        original = self.load_image(image_input)
        processed = original.copy()

        try:
            import cv2

            h, w = processed.shape[:2]

            # 1. Scale image if dimensions are too small for fine font readability
            if cfg.resize_small and (h < cfg.min_dimension or w < cfg.min_dimension):
                scale = max(cfg.min_dimension / h, cfg.min_dimension / w)
                new_w = int(w * scale)
                new_h = int(h * scale)
                processed = cv2.resize(processed, (new_w, new_h), interpolation=cv2.INTER_CUBIC)
            elif h > cfg.max_dimension or w > cfg.max_dimension:
                scale = min(cfg.max_dimension / h, cfg.max_dimension / w)
                new_w = int(w * scale)
                new_h = int(h * scale)
                processed = cv2.resize(processed, (new_w, new_h), interpolation=cv2.INTER_AREA)

            # 2. Edge-preserving noise smoothing
            if cfg.reduce_noise:
                processed = cv2.bilateralFilter(processed, d=5, sigmaColor=35, sigmaSpace=35)

            # 3. CLAHE Contrast Enhancement in LAB color space
            if cfg.enhance_contrast:
                lab = cv2.cvtColor(processed, cv2.COLOR_RGB2LAB)
                l_channel, a_channel, b_channel = cv2.split(lab)
                clahe = cv2.createCLAHE(clipLimit=cfg.clip_limit, tileGridSize=(8, 8))
                cl = clahe.apply(l_channel)
                merged = cv2.merge((cl, a_channel, b_channel))
                processed = cv2.cvtColor(merged, cv2.COLOR_LAB2RGB)

            # 4. Unsharp Masking for crisp text edges
            if cfg.sharpen:
                gaussian = cv2.GaussianBlur(processed, (0, 0), sigmaX=1.5)
                processed = cv2.addWeighted(processed, 1.3, gaussian, -0.3, 0)

            # 5. Optional Grayscale
            if cfg.grayscale_for_ocr:
                processed = cv2.cvtColor(processed, cv2.COLOR_RGB2GRAY)

            return processed, original

        except Exception as e:
            logger.warning("Preprocessing encountered an issue, falling back to original image: %s", e)
            return original, original

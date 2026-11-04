"""
Local PaddleOCR Service Module.
Initializes PaddleOCR locally, runs text detection and recognition,
and formats bounding boxes, confidence scores, and text.
"""

import logging
import os
from typing import Any, Dict, List, Optional, Union

import numpy as np
from PIL import Image

from .image_preprocessor import ImagePreprocessor, PreprocessorConfig

logger = logging.getLogger("ocr.service")


class PaddleOCRService:
    """
    Local PaddleOCR service for text detection and recognition on medicine packages.
    Runs completely offline using downloaded model weights.
    """

    def __init__(
        self,
        lang: str = "en",
        use_angle_cls: bool = True,
        preprocessor_config: Optional[PreprocessorConfig] = None
    ):
        self.lang = lang
        self.use_angle_cls = use_angle_cls
        self.preprocessor = ImagePreprocessor(config=preprocessor_config)
        self._ocr_engine = None

    def _get_engine(self):
        """Lazily initializes the PaddleOCR engine to avoid slow startup."""
        if self._ocr_engine is None:
            logger.info(
                "Initializing local PaddleOCR engine (lang=%s, angle_cls=%s)...",
                self.lang,
                self.use_angle_cls
            )
            try:
                from paddleocr import PaddleOCR
                # On Windows CPU, enable_mkldnn=False avoids PIR array attribute incompatibility
                self._ocr_engine = PaddleOCR(
                    enable_mkldnn=False,
                    lang=self.lang,
                )
                logger.info("PaddleOCR engine initialized successfully.")
            except Exception as e:
                logger.error("Failed to initialize PaddleOCR engine: %s", e)
                raise RuntimeError(f"Could not load local PaddleOCR models: {e}") from e
        return self._ocr_engine

    def recognize(
        self,
        image_input: Union[str, bytes, np.ndarray, Image.Image],
        apply_preprocessing: bool = True
    ) -> Dict[str, Any]:
        """
        Executes OCR on the given image.
        Returns:
            {
                "success": bool,
                "text": str,
                "detections": [
                    {
                        "text": str,
                        "confidence": float,
                        "bbox": [[x, y], ...]
                    }
                ],
                "detections_count": int,
                "error": Optional[str]
            }
        """
        try:
            if apply_preprocessing:
                processed_img, _ = self.preprocessor.preprocess(image_input)
            else:
                processed_img = self.preprocessor.load_image(image_input)

            engine = self._get_engine()
            
            # PaddleOCR 3.x uses predict(), fallback to ocr() if needed
            raw_result = None
            if hasattr(engine, "predict"):
                try:
                    raw_result = engine.predict(processed_img)
                except Exception as pred_err:
                    logger.debug("engine.predict failed, falling back to engine.ocr: %s", pred_err)
                    raw_result = engine.ocr(processed_img)
            else:
                raw_result = engine.ocr(processed_img)

            detections: List[Dict[str, Any]] = []
            extracted_lines: List[str] = []

            if raw_result and isinstance(raw_result, list):
                for item in raw_result:
                    if not item:
                        continue

                    # PaddleOCR 3.x predict dictionary format
                    if isinstance(item, dict) and "rec_texts" in item:
                        rec_texts = item.get("rec_texts", [])
                        rec_scores = item.get("rec_scores", [])
                        rec_polys = item.get("rec_polys", item.get("rec_boxes", []))
                        for idx, text_val in enumerate(rec_texts):
                            text_clean = str(text_val).strip()
                            if not text_clean:
                                continue
                            conf_val = float(rec_scores[idx]) if idx < len(rec_scores) else 1.0
                            box = rec_polys[idx] if idx < len(rec_polys) else []
                            bbox_list = []
                            if isinstance(box, (list, tuple, np.ndarray)):
                                bbox_list = [
                                    [float(pt[0]), float(pt[1])]
                                    for pt in box
                                    if len(pt) >= 2
                                ]
                            detections.append({
                                "text": text_clean,
                                "confidence": round(conf_val, 4),
                                "bbox": bbox_list,
                            })
                            extracted_lines.append(text_clean)

                    # Standard PaddleOCR item: [bbox_pts, (text, conf)]
                    elif isinstance(item, (list, tuple)) and len(item) >= 2 and not isinstance(item[0], (list, tuple)):
                        box = item[0]
                        text_score = item[1]

                        if isinstance(text_score, (list, tuple)) and len(text_score) >= 2:
                            text_val = str(text_score[0]).strip()
                            conf_val = float(text_score[1])
                        else:
                            text_val = str(text_score).strip()
                            conf_val = 1.0

                        bbox_list = []
                        if isinstance(box, (list, tuple, np.ndarray)):
                            bbox_list = [
                                [float(pt[0]), float(pt[1])]
                                for pt in box
                                if len(pt) >= 2
                            ]

                        if text_val:
                            detections.append({
                                "text": text_val,
                                "confidence": round(conf_val, 4),
                                "bbox": bbox_list,
                            })
                            extracted_lines.append(text_val)

                    # Nested list format: [[[bbox, (text, conf)], ...]]
                    elif isinstance(item, list):
                        for sub_item in item:
                            if not sub_item or not isinstance(sub_item, (list, tuple)) or len(sub_item) < 2:
                                continue
                            box = sub_item[0]
                            text_score = sub_item[1]
                            if isinstance(text_score, (list, tuple)) and len(text_score) >= 2:
                                text_val = str(text_score[0]).strip()
                                conf_val = float(text_score[1])
                            else:
                                text_val = str(text_score).strip()
                                conf_val = 1.0

                            bbox_list = []
                            if isinstance(box, (list, tuple, np.ndarray)):
                                bbox_list = [
                                    [float(pt[0]), float(pt[1])]
                                    for pt in box
                                    if len(pt) >= 2
                                ]

                            if text_val:
                                detections.append({
                                    "text": text_val,
                                    "confidence": round(conf_val, 4),
                                    "bbox": bbox_list,
                                })
                                extracted_lines.append(text_val)

            full_text = " ".join(extracted_lines).strip()
            success = len(detections) > 0

            return {
                "success": success,
                "text": full_text,
                "detections": detections,
                "detections_count": len(detections),
                "error": None if success else "No readable text detected in the image."
            }

        except Exception as exc:
            logger.error("OCR execution failed: %s", exc, exc_info=True)
            return {
                "success": False,
                "text": "",
                "detections": [],
                "detections_count": 0,
                "error": f"OCR processing failure: {exc}"
            }


default_ocr_service = PaddleOCRService()

"""
OCR and Medicine Extraction Module for ElderCare Copilot.
"""

from .image_preprocessor import ImagePreprocessor, PreprocessorConfig
from .medicine_db import MatchResult, MedicineDatabase, MedicineRecord, default_medicine_db
from .medicine_extractor import ExtractedMedicineInfo, MedicineExtractor, default_medicine_extractor
from .ocr_service import PaddleOCRService, default_ocr_service

__all__ = [
    "ImagePreprocessor",
    "PreprocessorConfig",
    "MedicineDatabase",
    "MedicineRecord",
    "MatchResult",
    "default_medicine_db",
    "MedicineExtractor",
    "ExtractedMedicineInfo",
    "default_medicine_extractor",
    "PaddleOCRService",
    "default_ocr_service",
]

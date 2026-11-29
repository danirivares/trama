"""Paquete principal para la exploración, manipulación y conversión de ficheros."""

from .dataset import Dataset, FilterCondition, Record, Scalar, infer_scalar
from .formats import (
    FormatParseError,
    FormatRegistry,
    FormatStrategy,
    load_dataset,
    save_dataset,
)

__all__ = [
    "Dataset",
    "FilterCondition",
    "FormatParseError",
    "FormatRegistry",
    "FormatStrategy",
    "Record",
    "Scalar",
    "infer_scalar",
    "load_dataset",
    "save_dataset",
]

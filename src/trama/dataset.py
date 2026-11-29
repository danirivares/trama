"""Núcleo tabular en memoria con colecciones nativas de Python, dtypes por columna y filtrado."""

from __future__ import annotations

import math
import operator
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Self

type Scalar = str | int | float | bool | None
type Record = dict[str, Scalar]
type ColumnType = Literal["int", "float", "bool", "str", "any"]

ROW_ID_FIELD = "#"

_COMPARE_OPS: dict[str, Callable[[Any, Any], bool]] = {
    "=": operator.eq,
    "!=": operator.ne,
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}

_FILTER_RE = re.compile(
    r'^\s*(?:"([^"]+)"|\'([^\']+)\'|(\S+?))\s*(!=|<=|>=|==|=|<|>|\bcontains\b)\s*(.*?)\s*$',
    re.IGNORECASE,
)


def _is_null_raw(value: Any) -> bool:
    """Indica si un valor de entrada representa nulo o cadena vacía."""
    return value is None or (isinstance(value, str) and value.strip() == "")


def _has_leading_zero_number(text: str) -> bool:
    """Detecta literales tipo '007' o '012' que deben conservarse como texto."""
    unsigned = text.lstrip("+-")
    return unsigned.startswith("0") and len(unsigned) > 1 and not unsigned.startswith("0.")


def _try_int(value: Any, allow_leading_zero: bool = False) -> int | None:
    """Intenta convertir a entero (excluyendo bool); devuelve None si no aplica."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if allow_leading_zero and math.isfinite(value) and value.is_integer() else None
    if not isinstance(value, str):
        return None

    text = value.strip()
    if not text or "_" in text:
        return None
    if not allow_leading_zero and _has_leading_zero_number(text):
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _try_float(value: Any, allow_leading_zero: bool = False) -> float | None:
    """Intenta convertir a flotante finito (excluyendo bool); devuelve None si no aplica."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        return num if math.isfinite(num) else None
    if not isinstance(value, str):
        return None

    text = value.strip()
    if not text or "_" in text:
        return None
    if not allow_leading_zero and _has_leading_zero_number(text):
        return None
    try:
        num = float(text)
    except ValueError:
        return None
    return num if math.isfinite(num) else None


def _try_bool(value: Any) -> bool | None:
    """Intenta interpretar booleanos nativos o literales true/false/1/0."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in {"true", "1"}:
            return True
        if low in {"false", "0"}:
            return False
    return None


def _scalar_type(val: Scalar) -> ColumnType:
    """Devuelve el dtype asociado a un escalar ya normalizado."""
    if val is None:
        return "any"
    if isinstance(val, bool):
        return "bool"
    if isinstance(val, int):
        return "int"
    if isinstance(val, float):
        return "float"
    return "str"


def _infer_column_type(raw_values: Sequence[Any]) -> ColumnType:
    """Infiere el tipo homogéneo de una columna a partir de sus valores no nulos."""
    non_null = [v for v in raw_values if not _is_null_raw(v)]
    if not non_null:
        return "any"
    if all(isinstance(v, bool) for v in non_null):
        return "bool"
    if not any(isinstance(v, float) and not isinstance(v, bool) for v in non_null) and all(
        _try_int(v) is not None for v in non_null
    ):
        return "int"
    if all(_try_float(v) is not None for v in non_null):
        return "float"
    return "str"


def infer_scalar(value: Any) -> Scalar:
    """Normaliza un valor crudo a escalar nativo preservando ceros a la izquierda y booleanos textuales."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)

    if not isinstance(value, str):
        return str(value)

    text = value.strip()
    if text == "":
        return None

    int_val = _try_int(text)
    if int_val is not None:
        return int_val

    float_val = _try_float(text)
    if float_val is not None:
        return float_val

    return text


def strip_matching_quotes(text: str) -> str:
    """Elimina comillas exteriores emparejadas ('...' o \"...\") si existen."""
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ('"', "'"):
        return text[1:-1]
    return text


def _parse_finite_float(text: str) -> float | None:
    """Convierte texto a float finito o devuelve None si no es numérico válido."""
    return _try_float(text, allow_leading_zero=True)


@dataclass(frozen=True, slots=True)
class FilterCondition:
    """Representa una condición simple de selección sobre un campo de un registro."""

    field: str
    op: str
    raw_target: str
    quoted: bool = False
    _is_null_target: bool = field(init=False, repr=False, compare=False)
    _target_folded: str = field(init=False, repr=False, compare=False)
    _target_num: float | None = field(init=False, repr=False, compare=False)
    _target_bool: bool | None = field(init=False, repr=False, compare=False)
    _cmp_fn: Callable[[Any, Any], bool] | None = field(
        init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        normalized_op = "=" if self.op == "==" else self.op.lower()
        if normalized_op not in _COMPARE_OPS and normalized_op != "contains":
            raise ValueError(f"Operador no soportado: '{self.op}'")
        is_null_target = self.raw_target == "" or (
            not self.quoted and self.raw_target.lower() in {"null", "none"}
        )
        object.__setattr__(self, "op", normalized_op)
        object.__setattr__(self, "_is_null_target", is_null_target)
        object.__setattr__(self, "_target_folded", self.raw_target.casefold())
        object.__setattr__(self, "_target_num", _parse_finite_float(self.raw_target))
        object.__setattr__(self, "_target_bool", _try_bool(self.raw_target))
        object.__setattr__(self, "_cmp_fn", _COMPARE_OPS.get(normalized_op))

    @classmethod
    def parse(cls, expr: str) -> Self:
        """Parsea una expresión del tipo '<campo> <op> <valor>'."""
        match = _FILTER_RE.match(expr)
        if not match:
            raise ValueError(
                "Sintaxis de filtro inválida. Usa: <campo> <op> <valor> "
                "(op: =, !=, <, <=, >, >=, contains)"
            )

        field_name = match.group(1) or match.group(2) or match.group(3)
        op = match.group(4)
        raw_value = match.group(5)
        target = strip_matching_quotes(raw_value)
        return cls(
            field=field_name,
            op=op,
            raw_target=target,
            quoted=target != raw_value,
        )

    def validate_for_dtype(self, col_type: ColumnType) -> None:
        """Comprueba que el literal objetivo de la condición es compatible con el dtype."""
        if self._is_null_target or self.op == "contains":
            return
        if col_type in {"int", "float"} and self._target_num is None:
            raise ValueError(
                f"El campo '{self.field}' es de tipo {col_type}; "
                f"'{self.raw_target}' no es un valor numérico válido."
            )
        if col_type == "bool" and self._target_bool is None:
            raise ValueError(
                f"El campo '{self.field}' es de tipo bool; "
                f"usa true/false o 1/0 en lugar de '{self.raw_target}'."
            )

    def matches(self, record: Record, row_index: int | None = None) -> bool:
        """Evalúa si el registro satisface la condición."""
        val: Scalar = (
            row_index
            if self.field == ROW_ID_FIELD and row_index is not None
            else record.get(self.field)
        )

        if self._is_null_target:
            if self.op == "=":
                return val is None or val == ""
            if self.op == "!=":
                return val is not None and val != ""
            return False

        if val is None:
            return self.op == "!="

        if self.op == "contains":
            return self._target_folded in str(val).casefold()

        cmp_fn = self._cmp_fn
        assert cmp_fn is not None

        if isinstance(val, bool):
            if self.op in {"=", "!="}:
                if self._target_bool is not None:
                    return (
                        (val == self._target_bool)
                        if self.op == "="
                        else (val != self._target_bool)
                    )
                return self.op == "!="
            return cmp_fn(str(val).casefold(), self._target_folded)

        if isinstance(val, (int, float)):
            if self._target_num is not None:
                return cmp_fn(float(val), self._target_num)
            if self.op == "=":
                return False
            if self.op == "!=":
                return True
            raise ValueError(
                f"El campo '{self.field}' es numérico; no se puede comparar con '{self.raw_target}'"
            )

        if self.op in {"<", "<=", ">", ">="} and self._target_num is not None:
            val_num = _parse_finite_float(val)
            if val_num is None:
                return False
            return cmp_fn(val_num, self._target_num)

        return cmp_fn(val.casefold(), self._target_folded)


def _coerce_to_dtype(field_name: str, col_type: ColumnType, value: Any) -> Scalar:
    """Convierte un valor al dtype especificado, admitiendo nulos."""
    if _is_null_raw(value):
        return None
    if col_type == "any":
        return infer_scalar(value)
    if col_type == "int":
        parsed_int = _try_int(value, allow_leading_zero=True)
        if parsed_int is None:
            raise ValueError(
                f"Valor '{value}' inválido para la columna '{field_name}' (tipo int)."
            )
        return parsed_int
    if col_type == "float":
        parsed_float = _try_float(value, allow_leading_zero=True)
        if parsed_float is None:
            raise ValueError(
                f"Valor '{value}' inválido para la columna '{field_name}' (tipo float)."
            )
        return parsed_float
    if col_type == "bool":
        parsed_bool = _try_bool(value)
        if parsed_bool is None:
            raise ValueError(
                f"Valor '{value}' inválido para la columna '{field_name}' (tipo bool)."
            )
        return parsed_bool
    return value.strip() if isinstance(value, str) else str(value)


@dataclass(slots=True)
class Dataset:
    """Contenedor tabular en memoria con tipado homogéneo por columna (dtypes)."""

    fields: list[str] = field(default_factory=list)
    records: list[Record] = field(default_factory=list)
    source_path: Path | None = None
    source_format: str | None = None
    metadata: dict[str, str] = field(default_factory=dict)
    dtypes: dict[str, ColumnType] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for col in self.fields:
            if col not in self.dtypes:
                self.dtypes[col] = _infer_column_type(
                    [record.get(col) for record in self.records]
                )

    @classmethod
    def from_records(
        cls,
        raw_records: Iterable[Mapping[str, Any]],
        fields: Sequence[str] | None = None,
        source_path: Path | None = None,
        source_format: str | None = None,
        metadata: dict[str, str] | None = None,
    ) -> Self:
        """Construye un Dataset infiriendo el esquema ordenado y el dtype de cada columna."""
        raw_list = list(raw_records)
        ordered_fields: list[str] = []
        seen: set[str] = set()

        if fields is not None:
            for col in fields:
                if col not in seen:
                    seen.add(col)
                    ordered_fields.append(col)

        for row in raw_list:
            for col in row.keys():
                if col not in seen:
                    seen.add(col)
                    ordered_fields.append(col)

        dtypes: dict[str, ColumnType] = {
            col: _infer_column_type([row.get(col) for row in raw_list])
            for col in ordered_fields
        }

        ds = cls(
            fields=ordered_fields,
            records=[],
            source_path=source_path,
            source_format=source_format,
            metadata=dict(metadata) if metadata else {},
            dtypes=dtypes,
        )
        field_pairs = [(col, dtypes[col]) for col in ordered_fields]
        ds.records = [
            {col: _coerce_to_dtype(col, col_type, row.get(col)) for col, col_type in field_pairs}
            for row in raw_list
        ]
        return ds

    def __len__(self) -> int:
        return len(self.records)

    @property
    def full_path(self) -> str:
        """Devuelve la ruta absoluta del fichero leído o un indicador en memoria."""
        return str(self.source_path.resolve()) if self.source_path is not None else "(en memoria)"

    def validate_field(self, field_name: str) -> None:
        """Comprueba que el campo pertenece al esquema actual."""
        if field_name not in self.dtypes:
            available = ", ".join(self.fields) if self.fields else "(ninguno)"
            raise KeyError(
                f"Campo desconocido '{field_name}'. Campos disponibles: {available}"
            )

    def coerce_for_field(self, field_name: str, value: Any) -> Scalar:
        """Convierte un valor al dtype declarado para la columna, admitiendo nulos."""
        self.validate_field(field_name)
        return _coerce_to_dtype(field_name, self.dtypes[field_name], value)

    def _validate_condition(self, condition: FilterCondition) -> None:
        """Valida que la condición es compatible con el esquema y el dtype del campo."""
        if condition.field == ROW_ID_FIELD:
            col_type: ColumnType = "int"
        else:
            self.validate_field(condition.field)
            col_type = self.dtypes.get(condition.field, "any")
        condition.validate_for_dtype(col_type)

    def select_indexed(self, condition: FilterCondition) -> list[tuple[int, Record]]:
        """Devuelve pares (índice_1_based, registro) que cumplen la condición dada."""
        self._validate_condition(condition)
        return [
            (idx, record)
            for idx, record in enumerate(self.records, start=1)
            if condition.matches(record, idx)
        ]

    def select(self, condition: FilterCondition) -> list[Record]:
        """Devuelve el subconjunto de registros que cumplen la condición dada."""
        return [record for _, record in self.select_indexed(condition)]

    def insert(self, values: Mapping[str, Any]) -> Record:
        """Inserta un nuevo registro validando el esquema y el dtype de cada columna."""
        unknown = [key for key in values if key not in self.dtypes]
        if unknown:
            raise KeyError(
                f"Campos desconocidos al insertar: {', '.join(unknown)}. "
                f"Esquema actual: {', '.join(self.fields)}"
            )
        new_record: Record = {
            col: _coerce_to_dtype(col, self.dtypes[col], values.get(col))
            for col in self.fields
        }
        for col, new_val in new_record.items():
            if self.dtypes[col] == "any" and new_val is not None:
                self.dtypes[col] = _scalar_type(new_val)
        self.records.append(new_record)
        return new_record

    def delete(self, condition: FilterCondition) -> int:
        """Elimina los registros que cumplen el filtro y devuelve cuántos se borraron."""
        self._validate_condition(condition)
        kept = [
            record
            for idx, record in enumerate(self.records, start=1)
            if not condition.matches(record, idx)
        ]
        removed = len(self.records) - len(kept)
        self.records = kept
        return removed

    def update(self, target_field: str, new_value: Any, condition: FilterCondition) -> int:
        """Actualiza un campo concreto validando su dtype en los registros filtrados."""
        self.validate_field(target_field)
        self._validate_condition(condition)
        parsed = _coerce_to_dtype(target_field, self.dtypes[target_field], new_value)
        matched = [
            record
            for idx, record in enumerate(self.records, start=1)
            if condition.matches(record, idx)
        ]
        for record in matched:
            record[target_field] = parsed
        if matched and parsed is not None and self.dtypes[target_field] == "any":
            self.dtypes[target_field] = _scalar_type(parsed)
        return len(matched)

    def add_field(self, name: str, default: Any = None) -> None:
        """Añade un nuevo campo al esquema e infiere su dtype a partir del valor por defecto."""
        clean = name.strip()
        if not clean:
            raise ValueError("El nombre del campo no puede estar vacío.")
        if clean == ROW_ID_FIELD:
            raise ValueError("El nombre '#' está reservado para el índice de fila.")
        if clean in self.dtypes:
            raise ValueError(f"El campo '{clean}' ya existe en el esquema.")
        parsed_default = infer_scalar(default)
        self.fields.append(clean)
        self.dtypes[clean] = _scalar_type(parsed_default)
        for record in self.records:
            record[clean] = parsed_default

    def drop_field(self, name: str) -> None:
        """Suprime un campo existente del esquema y de todos los registros."""
        self.validate_field(name)
        self.fields.remove(name)
        self.dtypes.pop(name, None)
        for record in self.records:
            record.pop(name, None)

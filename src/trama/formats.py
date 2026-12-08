"""Estrategias de E/S intercambiables (Strategy + Template Method + Registry)."""

from __future__ import annotations

import csv
import json
import re
import xml.etree.ElementTree as ET
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO

from .dataset import Dataset

_XML_INVALID_CHARS_RE = re.compile(r"[^A-Za-z0-9_.-]")


class FormatParseError(ValueError):
    """Error de dominio al interpretar el contenido de un fichero de datos."""


def _sanitize_xml_tag(name: str, fallback: str = "field") -> str:
    """Convierte un nombre arbitrario en una etiqueta XML válida."""
    cleaned = _XML_INVALID_CHARS_RE.sub("_", name.strip())
    if not cleaned:
        return fallback
    if not (cleaned[0].isalpha() or cleaned[0] == "_"):
        cleaned = f"_{cleaned}"
    if cleaned.lower().startswith("xml"):
        cleaned = f"_{cleaned}"
    return cleaned


def _flatten_json_record(
    obj: Mapping[str, Any],
    prefix: str = "",
    out: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Proyecta un objeto JSON jerárquico (incluyendo BadgerFish) a rutas '/'."""
    if out is None:
        out = {}

    if prefix and "#text" in obj:
        out[prefix] = obj["#text"]

    for key, val in obj.items():
        if prefix and key == "#text":
            continue
        full_key = f"{prefix}/{key}" if prefix else str(key)
        if isinstance(val, Mapping):
            if val:
                _flatten_json_record(val, full_key, out)
            else:
                out[full_key] = None
        elif isinstance(val, list):
            out[full_key] = json.dumps(val, ensure_ascii=False)
        else:
            out[full_key] = val

    return out


def _unflatten_json_record(
    record: Mapping[str, Any],
    fields: Sequence[str],
) -> dict[str, Any]:
    """Reanida rutas '/' en objetos JSON siguiendo la convención BadgerFish (#text, @attr)."""
    root: dict[str, Any] = {}
    for col in fields:
        parts = [p for p in col.split("/") if p]
        if not parts:
            continue
        val = record.get(col)
        cursor = root
        for part in parts[:-1]:
            existing = cursor.get(part)
            if not isinstance(existing, dict):
                cursor[part] = {"#text": existing} if existing is not None else {}
            cursor = cursor[part]

        leaf = parts[-1]
        existing_leaf = cursor.get(leaf)
        if isinstance(existing_leaf, dict):
            if val is not None:
                existing_leaf["#text"] = val
        else:
            cursor[leaf] = val

    return root


def _extract_xml_record(
    elem: ET.Element,
    prefix: str = "",
    out: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Extrae recursivamente atributos (@attr) y subelementos (padre/hijo) de un nodo XML."""
    if out is None:
        out = {}

    children = list(elem)
    clean_text = " ".join((elem.text or "").split())

    if prefix == "":
        for attr_name, attr_val in elem.attrib.items():
            out[f"@{attr_name}"] = attr_val
        if not children and clean_text:
            out["#text"] = clean_text
        for child in children:
            _extract_xml_record(child, prefix=child.tag, out=out)
        return out

    if clean_text or (not elem.attrib and not children):
        if prefix in out and clean_text:
            out[prefix] = f"{out[prefix]}, {clean_text}" if out[prefix] else clean_text
        elif prefix not in out:
            out[prefix] = clean_text

    for attr_name, attr_val in elem.attrib.items():
        out[f"{prefix}/@{attr_name}"] = attr_val

    for child in children:
        _extract_xml_record(child, prefix=f"{prefix}/{child.tag}", out=out)

    return out


def _ensure_xml_path(
    parent: ET.Element,
    parts: Sequence[str],
    cache: dict[tuple[str, ...], ET.Element],
) -> ET.Element:
    """Obtiene o crea la ruta de subelementos XML reutilizando nodos ya abiertos."""
    current = parent
    path_key: tuple[str, ...] = ()
    for part in parts:
        path_key = (*path_key, part)
        node = cache.get(path_key)
        if node is None:
            node = ET.SubElement(current, _sanitize_xml_tag(part))
            cache[path_key] = node
        current = node
    return current


class FormatStrategy(ABC):
    """Clase base abstracta que combina Strategy y Template Method para leer y guardar ficheros."""

    format_name: str
    extensions: tuple[str, ...]

    def load(self, path: str | Path) -> Dataset:
        """Template Method: valida la ruta, abre el stream en UTF-8 y delega el parseo."""
        resolved = Path(path).expanduser().resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f"No existe el fichero: {resolved}")

        with open(resolved, mode="r", encoding="utf-8-sig", newline="") as stream:
            records, fields, metadata = self._read_from_stream(stream)

        return Dataset.from_records(
            records,
            fields=fields,
            source_path=resolved,
            source_format=self.format_name,
            metadata=metadata,
        )

    def save(self, dataset: Dataset, path: str | Path) -> Path:
        """Template Method: prepara la ruta, abre el stream y delega la serialización."""
        resolved = Path(path).expanduser().resolve()
        resolved.parent.mkdir(parents=True, exist_ok=True)

        with open(resolved, mode="w", encoding="utf-8", newline="") as stream:
            self._write_to_stream(dataset, stream)

        return resolved

    @abstractmethod
    def _read_from_stream(
        self, stream: TextIO
    ) -> tuple[list[dict[str, Any]], list[str] | None, dict[str, str]]:
        """Hook abstracto que lee registros, esquema opcional y metadatos desde un stream."""

    @abstractmethod
    def _write_to_stream(self, dataset: Dataset, stream: TextIO) -> None:
        """Hook abstracto que serializa el Dataset sobre un stream abierto."""


class FormatRegistry:
    """Registro central de estrategias de formato indexado por nombre y extensión."""

    _by_name: dict[str, FormatStrategy] = {}
    _by_ext: dict[str, FormatStrategy] = {}

    @classmethod
    def register(cls, strategy_cls: type[FormatStrategy]) -> type[FormatStrategy]:
        """Decorador que instancia y registra automáticamente una estrategia de formato."""
        instance = strategy_cls()
        cls._by_name[instance.format_name.lower()] = instance
        for ext in instance.extensions:
            normalized = ext.lower() if ext.startswith(".") else f".{ext.lower()}"
            cls._by_ext[normalized] = instance
        return strategy_cls

    @classmethod
    def get(cls, fmt_or_ext: str) -> FormatStrategy:
        """Obtiene una estrategia por nombre ('csv') o extensión ('.csv')."""
        key = fmt_or_ext.strip().lower()
        if key in cls._by_name:
            return cls._by_name[key]
        if key in cls._by_ext:
            return cls._by_ext[key]
        available = ", ".join(cls.supported_formats())
        raise ValueError(
            f"Formato no soportado: '{fmt_or_ext}'. Formatos disponibles: {available}"
        )

    @classmethod
    def for_path(cls, path: str | Path) -> FormatStrategy:
        """Deduce la estrategia adecuada a partir de la extensión de una ruta."""
        suffix = Path(path).suffix.lower()
        if not suffix or suffix not in cls._by_ext:
            available = ", ".join(cls.supported_formats())
            raise ValueError(
                f"No se pudo deducir el formato para '{path}'. Formatos disponibles: {available}"
            )
        return cls._by_ext[suffix]

    @classmethod
    def supported_formats(cls) -> list[str]:
        """Devuelve la lista ordenada de formatos registrados."""
        return sorted(cls._by_name.keys())

    @classmethod
    def supported_extensions(cls) -> frozenset[str]:
        """Devuelve el conjunto inmutable de extensiones registradas (con punto)."""
        return frozenset(cls._by_ext.keys())


@FormatRegistry.register
class CsvFormat(FormatStrategy):
    """Estrategia de lectura y escritura para ficheros CSV."""

    format_name = "csv"
    extensions = (".csv",)

    def _read_from_stream(
        self, stream: TextIO
    ) -> tuple[list[dict[str, Any]], list[str] | None, dict[str, str]]:
        try:
            reader = csv.DictReader(stream)
            fields = list(reader.fieldnames) if reader.fieldnames is not None else []
            records = [
                {k: v for k, v in row.items() if k is not None}
                for row in reader
            ]
        except csv.Error as exc:
            raise FormatParseError(f"CSV mal formado: {exc}") from exc
        return records, fields, {}

    def _write_to_stream(self, dataset: Dataset, stream: TextIO) -> None:
        if not dataset.fields:
            return
        writer = csv.DictWriter(
            stream,
            fieldnames=dataset.fields,
            lineterminator="\n",
            extrasaction="ignore",
        )
        writer.writeheader()
        for record in dataset.records:
            writer.writerow(
                {
                    col: ("" if record.get(col) is None else record.get(col))
                    for col in dataset.fields
                }
            )


@FormatRegistry.register
class JsonFormat(FormatStrategy):
    """Estrategia de lectura y escritura para ficheros JSON tabulares."""

    format_name = "json"
    extensions = (".json",)

    def _read_from_stream(
        self, stream: TextIO
    ) -> tuple[list[dict[str, Any]], list[str] | None, dict[str, str]]:
        try:
            data = json.load(stream)
        except json.JSONDecodeError as exc:
            raise FormatParseError(
                f"JSON mal formado (línea {exc.lineno}, columna {exc.colno}): {exc.msg}"
            ) from exc
        metadata: dict[str, str] = {}

        if isinstance(data, list):
            raw_items = data
        elif isinstance(data, dict):
            list_entries = [(k, val) for k, val in data.items() if isinstance(val, list)]
            if len(list_entries) != 1:
                raise FormatParseError(
                    "El JSON debe ser una lista de objetos o contener una única lista de registros."
                )
            root_key, raw_items = list_entries[0]
            metadata = {"root_tag": root_key}
        else:
            raise FormatParseError("El JSON raíz debe ser una lista de registros.")

        records: list[dict[str, Any]] = []
        for idx, item in enumerate(raw_items, start=1):
            if not isinstance(item, Mapping):
                raise FormatParseError(
                    f"El registro #{idx} del JSON no es un objeto válido."
                )
            records.append(_flatten_json_record(item))

        return records, None, metadata

    def _write_to_stream(self, dataset: Dataset, stream: TextIO) -> None:
        payload = [
            _unflatten_json_record(record, dataset.fields)
            for record in dataset.records
        ]
        json.dump(payload, stream, ensure_ascii=False, indent=4)
        stream.write("\n")


@FormatRegistry.register
class XmlFormat(FormatStrategy):
    """Estrategia de lectura y escritura para ficheros XML preservando jerarquía y atributos."""

    format_name = "xml"
    extensions = (".xml",)

    def _read_from_stream(
        self, stream: TextIO
    ) -> tuple[list[dict[str, Any]], list[str] | None, dict[str, str]]:
        try:
            tree = ET.parse(stream)
        except ET.ParseError as exc:
            raise FormatParseError(f"XML mal formado: {exc}") from exc
        root = tree.getroot()
        record_tag = root[0].tag if len(root) > 0 else "record"
        metadata = {"root_tag": root.tag, "record_tag": record_tag}

        records = [_extract_xml_record(elem) for elem in root]
        return records, None, metadata

    def _write_to_stream(self, dataset: Dataset, stream: TextIO) -> None:
        root_tag = _sanitize_xml_tag(dataset.metadata.get("root_tag", "dataset"), "dataset")
        record_tag = _sanitize_xml_tag(dataset.metadata.get("record_tag", "record"), "record")

        root = ET.Element(root_tag)
        for record in dataset.records:
            rec_elem = ET.SubElement(root, record_tag)
            cache: dict[tuple[str, ...], ET.Element] = {}
            for col in dataset.fields:
                parts = [p for p in col.split("/") if p]
                if not parts:
                    continue
                value = record.get(col)
                last = parts[-1]
                if last.startswith("@"):
                    if value is not None:
                        target = (
                            rec_elem
                            if len(parts) == 1
                            else _ensure_xml_path(rec_elem, parts[:-1], cache)
                        )
                        target.set(_sanitize_xml_tag(last[1:], "attr"), str(value))
                elif last == "#text":
                    target = (
                        rec_elem
                        if len(parts) == 1
                        else _ensure_xml_path(rec_elem, parts[:-1], cache)
                    )
                    target.text = "" if value is None else str(value)
                else:
                    target = _ensure_xml_path(rec_elem, parts, cache)
                    target.text = "" if value is None else str(value)

        tree = ET.ElementTree(root)
        ET.indent(tree, space="    ")
        stream.write('<?xml version="1.0" encoding="UTF-8"?>\n')
        tree.write(stream, encoding="unicode")
        stream.write("\n")


def load_dataset(path: str | Path) -> Dataset:
    """Carga un fichero detectando automáticamente su estrategia por extensión."""
    strategy = FormatRegistry.for_path(path)
    return strategy.load(path)


def resolve_save_target(
    dataset: Dataset,
    path: str | Path | None = None,
    fmt: str | None = None,
) -> tuple[Path, FormatStrategy]:
    """Resuelve la ruta absoluta de destino y la estrategia de formato aplicable."""
    candidate = Path(path) if path is not None else dataset.source_path
    if candidate is None:
        raise ValueError("Debes indicar una ruta de destino para guardar los datos.")

    if fmt is not None:
        strategy = FormatRegistry.get(fmt)
    elif path is not None and candidate.suffix:
        strategy = FormatRegistry.for_path(candidate)
    elif dataset.source_format:
        strategy = FormatRegistry.get(dataset.source_format)
    elif path is None and candidate.suffix:
        strategy = FormatRegistry.for_path(candidate)
    else:
        raise ValueError(
            "Indica una extensión o un formato de salida explícito (csv, json, xml)."
        )

    if (
        path is not None
        and fmt is not None
        and candidate.suffix
        and candidate.suffix.lower() not in strategy.extensions
    ):
        expected = ", ".join(strategy.extensions)
        raise ValueError(
            f"La extensión '{candidate.suffix}' de '{candidate.name}' no coincide "
            f"con el formato indicado '{strategy.format_name}' (esperado: {expected})."
        )

    if (path is None and fmt is not None) or not candidate.suffix:
        candidate = candidate.with_suffix(strategy.extensions[0])

    return candidate.expanduser().resolve(), strategy


def save_dataset(
    dataset: Dataset,
    path: str | Path | None = None,
    fmt: str | None = None,
) -> tuple[Path, str]:
    """Guarda el Dataset usando por defecto ruta/formato de origen o los indicados."""
    target_path, strategy = resolve_save_target(dataset, path=path, fmt=fmt)
    saved = strategy.save(dataset, target_path)
    return saved, strategy.format_name

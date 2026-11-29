"""Formateadores de salida tabular y vista de detalle en terminal."""

from __future__ import annotations

import shutil
import textwrap
from collections.abc import Sequence
from typing import Any

from .dataset import Record


def _format_cell(value: Any) -> str:
    """Convierte un valor escalar en texto de una línea."""
    if value is None:
        return "-"
    return " ".join(str(value).splitlines())


def _truncate(text: str, width: int) -> str:
    """Trunca un texto al ancho máximo añadiendo puntos suspensivos."""
    if len(text) <= width:
        return text
    if width <= 3:
        return text[:width]
    return text[: width - 3] + "..."


def format_table(
    fields: Sequence[str],
    records: Sequence[Record],
    max_width: int | None = None,
    indices: Sequence[int] | None = None,
    show_count: bool = True,
) -> str:
    """Renderiza una lista de registros en formato columnar limpio estilo terminal."""
    if not fields:
        return "(sin campos definidos)"

    row_numbers = range(1, len(records) + 1) if indices is None else indices
    headers = ["#", *fields]
    rows: list[list[str]] = [
        [str(idx), *[_format_cell(rec.get(col)) for col in fields]]
        for idx, rec in zip(row_numbers, records)
    ]

    widths = [
        max([len(headers[col_idx]), *(len(row[col_idx]) for row in rows)])
        for col_idx in range(len(headers))
    ]

    term_width = (
        max_width
        if max_width is not None
        else shutil.get_terminal_size((120, 30)).columns
    )
    available_content = term_width - 2 * (len(headers) - 1)
    if available_content > 0 and sum(widths) > available_content:
        min_widths = [widths[0], *(min(8, w) for w in widths[1:])]
        while sum(widths) > available_content:
            shrinkable = [
                i for i in range(1, len(widths)) if widths[i] > min_widths[i]
            ]
            if not shrinkable:
                break
            widest_idx = max(shrinkable, key=lambda i: widths[i])
            widths[widest_idx] -= 1

    numeric_cols = {0}
    for col_offset, col_name in enumerate(fields, start=1):
        values = [
            rec.get(col_name) for rec in records if rec.get(col_name) is not None
        ]
        if values and all(
            isinstance(v, (int, float)) and not isinstance(v, bool)
            for v in values
        ):
            numeric_cols.add(col_offset)

    def render_row(cells: list[str], align_numbers: bool = True) -> str:
        formatted: list[str] = []
        for idx, (cell, width) in enumerate(zip(cells, widths)):
            clipped = _truncate(cell, width)
            if align_numbers and idx in numeric_cols:
                formatted.append(clipped.rjust(width))
            else:
                formatted.append(clipped.ljust(width))
        return "  ".join(formatted).rstrip()

    lines = [
        render_row(headers, align_numbers=False),
        "  ".join("-" * w for w in widths),
    ]
    for row in rows:
        lines.append(render_row(row, align_numbers=True))
    if show_count:
        label = "registro" if len(records) == 1 else "registros"
        lines.append(f"({len(records)} {label})")
    return "\n".join(lines)


def format_record_detail(
    fields: Sequence[str],
    record: Record,
    index: int,
    total: int,
    max_width: int | None = None,
) -> str:
    """Formatea verticalmente todos los campos de un registro sin truncarlos."""
    header = f"Registro #{index} de {total}"
    if not fields:
        return f"{header}\n(sin campos definidos)"

    label_w = max(len(col) for col in fields)
    term_width = (
        max_width
        if max_width is not None
        else shutil.get_terminal_size((120, 30)).columns
    )
    wrap_width = max(term_width, label_w + 25)
    lines = [header]

    for col in fields:
        raw_val = record.get(col)
        val_str = "-" if raw_val is None else " ".join(str(raw_val).splitlines())
        prefix = f"  {col.ljust(label_w)} : "
        if not val_str:
            lines.append(prefix.rstrip())
            continue
        lines.append(
            textwrap.fill(
                val_str,
                width=wrap_width,
                initial_indent=prefix,
                subsequent_indent=" " * len(prefix),
                break_long_words=False,
                break_on_hyphens=False,
            )
        )

    return "\n".join(lines)

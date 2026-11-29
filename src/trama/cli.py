"""Interfaz interactiva en terminal (REPL) para explorar y manipular ficheros."""

from __future__ import annotations

import cmd
import glob
import re
import shlex
import shutil
import sys
import textwrap
from collections.abc import Callable
from dataclasses import dataclass
from functools import wraps
from pathlib import Path
from typing import Any

from .dataset import ROW_ID_FIELD, Dataset, FilterCondition, strip_matching_quotes
from .display import format_record_detail, format_table
from .formats import FormatParseError, FormatRegistry, load_dataset, resolve_save_target

_FILTER_OPS = ("=", "!=", "<", "<=", ">", ">=", "contains")
_UNQUOTED_WHERE_RE = re.compile(
    r"""(?:"[^"]*"|'[^']*')|(\s+where\s+)""",
    re.IGNORECASE,
)
_RAW_TOKEN_RE = re.compile(r"""(?:[^\s"']+|"[^"]*"|'[^']*')+""")


@dataclass(frozen=True, slots=True)
class _HelpTopic:
    """Ficha de ayuda declarativa para un comando del REPL."""

    name: str
    category: str
    short_syntax: str
    short_desc: str
    usage: str
    details: str
    examples: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()


_HELP_CATEGORIES: tuple[str, ...] = (
    "Exploración y ficheros",
    "Selección y manipulación",
    "Esquema",
    "Sistema",
)

_HELP_TOPICS: tuple[_HelpTopic, ...] = (
    _HelpTopic(
        name="files",
        category="Exploración y ficheros",
        short_syntax="files [ruta]",
        short_desc="Lista ficheros .csv, .json y .xml disponibles",
        usage="files [directorio]",
        details="Muestra los ficheros de datos soportados y su tamaño en bytes.",
        examples=("files", "files ./datos"),
    ),
    _HelpTopic(
        name="load",
        category="Exploración y ficheros",
        short_syntax="load <fichero>",
        short_desc="Carga fichero en memoria y muestra resumen",
        usage="load <ruta_fichero>   (alias: open)",
        details="Lee un fichero CSV, JSON o XML en memoria e imprime su resumen inicial.",
        examples=("load iris.csv", "load movies.xml", 'open "country.json"'),
        aliases=("open",),
    ),
    _HelpTopic(
        name="info",
        category="Exploración y ficheros",
        short_syntax="info",
        short_desc="Ruta completa, formato, registros y campos",
        usage="info",
        details="Muestra la ruta absoluta del fichero cargado, formato, número de registros y columnas.",
        examples=("info",),
    ),
    _HelpTopic(
        name="show",
        category="Exploración y ficheros",
        short_syntax="show [N]",
        short_desc="Muestra el fichero completo (o N filas)",
        usage="show [N]",
        details="Imprime en columnas todo el contenido en memoria o los primeros N registros.",
        examples=("show", "show 10"),
    ),
    _HelpTopic(
        name="inspect",
        category="Exploración y ficheros",
        short_syntax="inspect <N>",
        short_desc="Muestra en detalle todos los campos de la fila N",
        usage="inspect <número_de_registro>",
        details=(
            "Muestra en formato vertical y sin truncar todos los campos del registro "
            "indicado por su índice (#)."
        ),
        examples=("inspect 1", "inspect 12"),
    ),
    _HelpTopic(
        name="save",
        category="Exploración y ficheros",
        short_syntax="save [ruta] [formato]",
        short_desc="Guarda en disco o exporta a otro formato",
        usage="save [destino] [formato]  |  save --format <csv|json|xml>",
        details=(
            "Guarda los datos en memoria usando por defecto la ruta y formato de origen "
            "(solicitando confirmación antes de sobrescribir el fichero cargado). "
            "Permite exportar a otro formato indicando extensión o '--format'."
        ),
        examples=(
            "save",
            "save salida.json",
            "save --format csv",
            "save copia_peliculas xml",
        ),
    ),
    _HelpTopic(
        name="filter",
        category="Selección y manipulación",
        short_syntax="filter <c> <op> <v>",
        short_desc="Filtra registros por condición simple",
        usage="filter <campo> <op> <valor>",
        details=(
            "Selecciona y muestra los registros que cumplen la condición. "
            "Operadores: =, !=, <, <=, >, >=, contains (usa 'null' o 'none' para vacíos)."
        ),
        examples=(
            "filter year >= 2000",
            "filter iris = Iris-setosa",
            "filter @title contains Batman",
            "filter code = null",
        ),
    ),
    _HelpTopic(
        name="insert",
        category="Selección y manipulación",
        short_syntax="insert [c=v ...]",
        short_desc="Inserta registro (en línea o guiado)",
        usage="insert [campo1=valor1 campo2=valor2 ...]",
        details=(
            "Añade un nuevo registro al final. Sin argumentos abre un asistente paso a paso "
            "(Enter deja el campo vacío)."
        ),
        examples=(
            "insert",
            'insert name="Andorra" code=AD',
            'insert @title="Dune" year=2021 rating=PG-13 @favorite=True',
        ),
    ),
    _HelpTopic(
        name="update",
        category="Selección y manipulación",
        short_syntax="update <c>=<v> where ...",
        short_desc="Modifica un campo según filtro (o guiado)",
        usage="update <campo> = <nuevo_valor> where <campo_filtro> <op> <valor>",
        details=(
            "Actualiza el valor de un campo en los registros que cumplen el filtro. "
            "Sin argumentos solicita los tres datos de forma guiada."
        ),
        examples=(
            "update",
            "update rating = PG-13 where # = 5",
            "update rating = PG-13 where rating = PG13",
            'update code = "XX" where code = null',
        ),
    ),
    _HelpTopic(
        name="delete",
        category="Selección y manipulación",
        short_syntax="delete <c> <op> <v>",
        short_desc="Borra registros que cumplen el filtro",
        usage="delete <campo> <op> <valor>",
        details="Elimina de memoria todos los registros que satisfacen la condición dada.",
        examples=("delete # = 3", "delete year < 1980", "delete code = null"),
    ),
    _HelpTopic(
        name="addcol",
        category="Esquema",
        short_syntax="addcol <campo> [defecto]",
        short_desc="Añade una columna al esquema",
        usage="addcol <nombre_campo> [valor_por_defecto]",
        details="Agrega un nuevo campo a todos los registros (vacío si se omite valor por defecto).",
        examples=("addcol director", 'addcol idioma "EN"'),
    ),
    _HelpTopic(
        name="dropcol",
        category="Esquema",
        short_syntax="dropcol <campo>",
        short_desc="Suprime una columna del esquema",
        usage="dropcol <nombre_campo>",
        details="Elimina permanentemente un campo del esquema y de todos los registros en memoria.",
        examples=("dropcol description", "dropcol format/@multiple"),
    ),
    _HelpTopic(
        name="help",
        category="Sistema",
        short_syntax="help [comando]",
        short_desc="Muestra ayuda general o de un comando",
        usage="help [comando]   (también funciona '?')",
        details="Muestra el resumen de comandos o la ficha detallada con ejemplos de uno concreto.",
        examples=("help", "help filter", "? save"),
    ),
    _HelpTopic(
        name="clear",
        category="Sistema",
        short_syntax="clear",
        short_desc="Limpia la pantalla (alias: cls)",
        usage="clear   (alias: cls)",
        details="Limpia el contenido visible de la terminal.",
        examples=("clear", "cls"),
        aliases=("cls",),
    ),
    _HelpTopic(
        name="exit",
        category="Sistema",
        short_syntax="exit",
        short_desc="Sale del programa (alias: quit)",
        usage="exit   (alias: quit)",
        details="Cierra la sesión interactiva actual.",
        examples=("exit", "quit"),
        aliases=("quit",),
    ),
)

_HELP_INDEX: dict[str, _HelpTopic] = {}
for _topic in _HELP_TOPICS:
    _HELP_INDEX[_topic.name] = _topic
    for _alias in _topic.aliases:
        _HELP_INDEX[_alias] = _topic


def _split_tokens(arg: str) -> list[str]:
    """Divide argumentos respetando comillas simples/dobles sin interpretar '\\' como escape."""
    lexer = shlex.shlex(arg, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    lexer.escape = ""
    return list(lexer)


def _split_raw_tokens(arg: str) -> list[str]:
    """Divide argumentos respetando comillas pero conservando las comillas en cada token."""
    _split_tokens(arg)  # Valida comillas balanceadas antes de tokenizar.
    return _RAW_TOKEN_RE.findall(arg)


def _parse_cli_value(raw: str) -> str | None:
    """Interpreta un valor CLI: 'null'/'none' o vacío sin comillas equivale a None."""
    trimmed = raw.strip()
    if trimmed == "":
        return None
    if len(trimmed) >= 2 and trimmed[0] == trimmed[-1] and trimmed[0] in ('"', "'"):
        inner = trimmed[1:-1]
        return None if inner == "" else inner
    if trimmed.lower() in {"null", "none"}:
        return None
    return trimmed


def _split_update_where(arg: str) -> tuple[str, FilterCondition]:
    """Separa '<campo> = <valor>' y la cláusula 'where <filtro>' ignorando comillas."""
    spans = [m.span(1) for m in _UNQUOTED_WHERE_RE.finditer(arg) if m.group(1)]
    if len(spans) != 1 or "=" not in arg[: spans[0][0]]:
        raise ValueError(
            "Uso: update <campo> = <nuevo_valor> where <campo_filtro> <op> <valor>"
        )
    start, end = spans[0]
    return arg[:start], FilterCondition.parse(arg[end:])


def _tokens_before(line: str, begidx: int) -> list[str]:
    """Extrae los tokens completos situados antes de la palabra bajo el cursor."""
    prefix = line[:begidx]
    try:
        return _split_tokens(prefix)
    except ValueError:
        return prefix.split()


def _complete_data_path(text: str, dirs_only: bool = False) -> list[str]:
    """Autocompleta subdirectorios y ficheros de datos soportando rutas relativas."""
    if text == "..":
        return ["../"]
    supported_exts = FormatRegistry.supported_extensions()
    matches: list[str] = []
    for raw in sorted(glob.glob(f"{glob.escape(text)}*"), key=str.lower):
        path = Path(raw)
        norm = raw.replace("\\", "/")
        if path.is_dir():
            matches.append(norm if norm.endswith("/") else f"{norm}/")
        elif not dirs_only and path.suffix.lower() in supported_exts:
            matches.append(norm)
    return matches


def _require_dataset(method: Callable[[DataShell, str], Any]) -> Callable[[DataShell, str], Any]:
    """Decorador que exige un fichero cargado en memoria y captura errores esperados."""

    @wraps(method)
    def wrapper(self: DataShell, arg: str) -> Any:
        if self.dataset is None:
            self.println("No hay ningún fichero cargado. Usa: load <fichero>")
            return None
        try:
            return method(self, arg)
        except (
            FormatParseError,
            ValueError,
            KeyError,
            FileNotFoundError,
            OSError,
        ) as exc:
            msg = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
            self.println(f"Error: {msg}")
            return None

    return wrapper


class DataShell(cmd.Cmd):
    """Intérprete interactivo de comandos (REPL) para explorar y manipular ficheros."""

    intro = (
        "trama - entorno interactivo de datos (csv, json, xml)\n"
        "Escribe 'help' para ver los comandos, 'files' para listar ficheros "
        "o 'load <fichero>' para empezar.\n"
    )

    def __init__(
        self,
        stdin: Any = None,
        stdout: Any = None,
    ) -> None:
        super().__init__(stdin=stdin, stdout=stdout)
        if stdin is not None:
            self.use_rawinput = False
        self.dataset: Dataset | None = None
        self._refresh_prompt()

    def preloop(self) -> None:
        """Ajusta delimitadores de readline para no partir rutas ni campos con '@' o '/'."""
        try:
            import readline
        except ImportError:
            return
        readline.set_completer_delims(" \t\n")

    def completenames(self, text: str, *ignored: Any) -> list[str]:
        """Sugiere nombres de comandos evitando exponer 'EOF'."""
        return [
            name for name in super().completenames(text, *ignored) if name != "EOF"
        ]

    def println(self, text: str = "") -> None:
        """Escribe una línea en la salida activa del REPL."""
        self.stdout.write(f"{text}\n")
        self.stdout.flush()

    def _prompt_input(self, label: str) -> str:
        if self.stdin is sys.stdin:
            return input(label)
        self.stdout.write(label)
        self.stdout.flush()
        line = self.stdin.readline()
        if line == "":
            raise EOFError
        return line.rstrip("\r\n")

    def _refresh_prompt(self) -> None:
        if self.dataset is None:
            self.prompt = "trama> "
            return
        name = self.dataset.source_path.name if self.dataset.source_path else "memoria"
        self.prompt = f"trama [{name}: {len(self.dataset)}]> "

    def emptyline(self) -> bool:
        """No repetir el último comando al pulsar Enter en vacío."""
        return False

    def postcmd(self, stop: bool, line: str) -> bool:
        """Deja una línea en blanco tras cada comando para facilitar la lectura."""
        stripped = line.strip()
        if stripped:
            cmd_name = stripped.split(maxsplit=1)[0].lower()
            if cmd_name not in {"clear", "cls"}:
                self.println()
        return stop

    def default(self, line: str) -> None:
        self.println(f"Comando desconocido: '{line}'. Escribe 'help' para ver opciones.")

    def do_help(self, arg: str) -> None:
        """Muestra la ayuda general por categorías o la ficha de un comando."""
        query = arg.strip().lower()
        if not query:
            self._print_help_overview()
            return

        topic = _HELP_INDEX.get(query)
        if topic is None:
            self.println(
                f"Error: no existe ayuda para '{arg.strip()}'. "
                "Escribe 'help' para ver los comandos."
            )
            return

        self.println(f"Uso: {topic.usage}")
        self.println()
        wrap_w = max(40, shutil.get_terminal_size((100, 30)).columns)
        self.println(
            textwrap.fill(
                topic.details,
                width=wrap_w,
                break_long_words=False,
                break_on_hyphens=False,
            )
        )
        if topic.aliases:
            self.println(f"Alias: {', '.join(topic.aliases)}")
        if topic.examples:
            self.println()
            self.println("Ejemplos:")
            for example in topic.examples:
                self.println(f"  {example}")

    def _print_help_overview(self) -> None:
        syntax_w = max(len(topic.short_syntax) for topic in _HELP_TOPICS)
        grouped: dict[str, list[_HelpTopic]] = {cat: [] for cat in _HELP_CATEGORIES}
        for topic in _HELP_TOPICS:
            grouped[topic.category].append(topic)

        self.println("Uso: <comando> [argumentos]")
        for category in _HELP_CATEGORIES:
            self.println()
            self.println(f"{category}:")
            for topic in grouped[category]:
                self.println(
                    f"  {topic.short_syntax.ljust(syntax_w)}  {topic.short_desc}"
                )
        self.println()
        self.println(
            "Operadores (filter/update/delete): =, !=, <, <=, >, >=, contains (vacío: null)"
        )
        self.println(
            "Campo virtual '#': filtra por nº de fila (ej. 'where # = 5')."
        )
        self.println(
            "Usa 'help <comando>' para más información sobre un comando concreto."
        )

    def complete_help(
        self, text: str, line: str, begidx: int, endidx: int
    ) -> list[str]:
        if len(_tokens_before(line, begidx)) != 1:
            return []
        return [topic.name for topic in _HELP_TOPICS if topic.name.startswith(text)]

    def do_files(self, arg: str) -> None:
        """Lista los ficheros soportados disponibles en el directorio actual (o ruta dada)."""
        target_dir = (
            Path(strip_matching_quotes(arg.strip())).expanduser()
            if arg.strip()
            else Path.cwd()
        )
        if not target_dir.is_dir():
            self.println(f"Error: directorio no válido: {target_dir}")
            return
        supported_exts = FormatRegistry.supported_extensions()
        entries = sorted(
            (
                p
                for p in target_dir.iterdir()
                if p.is_file() and p.suffix.lower() in supported_exts
            ),
            key=lambda p: p.name.lower(),
        )
        if not entries:
            exts_label = ", ".join(sorted(supported_exts))
            self.println(f"(no se encontraron ficheros soportados: {exts_label})")
            return
        for entry in entries:
            self.println(f"  {entry.name:<20} ({entry.stat().st_size} bytes)")

    def complete_files(self, text: str, line: str, begidx: int, endidx: int) -> list[str]:
        if len(_tokens_before(line, begidx)) != 1:
            return []
        return _complete_data_path(text, dirs_only=True)

    def do_load(self, arg: str) -> None:
        """Carga un fichero (.csv, .json o .xml) en memoria. Uso: load <ruta>"""
        raw_path = strip_matching_quotes(arg.strip())
        if not raw_path:
            self.println("Uso: load <ruta_al_fichero>")
            return
        try:
            self.dataset = load_dataset(raw_path)
            self._refresh_prompt()
            self.do_info("")
        except (
            FormatParseError,
            ValueError,
            FileNotFoundError,
            OSError,
        ) as exc:
            self.println(f"Error al cargar '{raw_path}': {exc}")

    do_open = do_load

    def complete_load(self, text: str, line: str, begidx: int, endidx: int) -> list[str]:
        if len(_tokens_before(line, begidx)) != 1:
            return []
        return _complete_data_path(text)

    complete_open = complete_load

    @_require_dataset
    def do_info(self, arg: str) -> None:
        """Muestra la ruta completa del fichero leído, formato, registros y campos."""
        assert self.dataset is not None
        ds = self.dataset
        self.println(f"Fichero   : {ds.full_path}")
        self.println(f"Formato   : {ds.source_format or '(en memoria)'}")
        self.println(f"Registros : {len(ds)}")
        fields_summary = (
            ", ".join(f"{col} ({ds.dtypes.get(col, 'any')})" for col in ds.fields)
            or "(ninguno)"
        )
        self.println(f"Campos ({len(ds.fields)}): {fields_summary}")

    @_require_dataset
    def do_show(self, arg: str) -> None:
        """Muestra el contenido completo en tabla o los primeros N registros. Uso: show [N]"""
        assert self.dataset is not None
        ds = self.dataset
        arg_clean = arg.strip()
        if not arg_clean:
            self.println(format_table(ds.fields, ds.records))
            return

        limit = int(arg_clean)
        if limit <= 0:
            raise ValueError("El límite debe ser un entero positivo.")
        subset = ds.records[:limit]
        self.println(format_table(ds.fields, subset))

    @_require_dataset
    def do_inspect(self, arg: str) -> None:
        """Muestra todos los campos de un registro concreto sin truncar. Uso: inspect <N>"""
        assert self.dataset is not None
        ds = self.dataset
        if len(ds) == 0:
            self.println("No hay registros en memoria.")
            return

        arg_clean = arg.strip()
        if not arg_clean:
            raise ValueError("Uso: inspect <número_de_registro>")

        try:
            index = int(arg_clean)
        except ValueError as exc:
            raise ValueError(
                f"Índice inválido '{arg_clean}'. Indica un entero entre 1 y {len(ds)}."
            ) from exc

        if not 1 <= index <= len(ds):
            raise ValueError(
                f"Registro #{index} fuera de rango (disponibles: 1..{len(ds)})."
            )

        self.println(
            format_record_detail(ds.fields, ds.records[index - 1], index, len(ds))
        )

    @_require_dataset
    def do_filter(self, arg: str) -> None:
        """Filtra registros con una condición simple. Uso: filter <campo> <op> <valor>"""
        assert self.dataset is not None
        if not arg.strip():
            raise ValueError("Uso: filter <campo> <op> <valor>")
        condition = FilterCondition.parse(arg)
        indexed = self.dataset.select_indexed(condition)
        self.println(
            format_table(
                self.dataset.fields,
                [rec for _, rec in indexed],
                indices=[idx for idx, _ in indexed],
            )
        )

    @_require_dataset
    def do_insert(self, arg: str) -> None:
        """Inserta un nuevo registro (en línea con campo=valor o guiado si se omite)."""
        assert self.dataset is not None
        ds = self.dataset
        if not ds.fields:
            raise ValueError("El esquema no tiene campos. Añade alguno primero con 'addcol'.")

        values: dict[str, Any] = {}
        if arg.strip():
            for raw_token in _split_raw_tokens(arg):
                if "=" not in raw_token:
                    raise ValueError(
                        f"Argumento inválido '{raw_token}'. Usa pares campo=valor."
                    )
                raw_key, raw_val = raw_token.split("=", 1)
                key = strip_matching_quotes(raw_key.strip())
                values[key] = _parse_cli_value(raw_val)
        else:
            self.println("Inserción interactiva (Enter = vacío, Ctrl+C = cancelar):")
            try:
                for col in ds.fields:
                    dtype = ds.dtypes.get(col, "any")
                    while True:
                        raw = self._prompt_input(f"  {col} ({dtype}): ")
                        try:
                            values[col] = ds.coerce_for_field(col, _parse_cli_value(raw))
                            break
                        except ValueError as exc:
                            self.println(f"  Error: {exc}")
            except (KeyboardInterrupt, EOFError):
                self.println("\nInserción cancelada.")
                return

        inserted = ds.insert(values)
        self._refresh_prompt()
        self.println(f"Registro insertado (#{len(ds)}):")
        self.println(
            format_table(ds.fields, [inserted], indices=[len(ds)], show_count=False)
        )

    @_require_dataset
    def do_delete(self, arg: str) -> None:
        """Borra uno o varios registros que cumplan el filtro. Uso: delete <campo> <op> <valor>"""
        assert self.dataset is not None
        if not arg.strip():
            raise ValueError("Uso: delete <campo> <op> <valor>")
        condition = FilterCondition.parse(arg)
        removed = self.dataset.delete(condition)
        self._refresh_prompt()
        self.println(
            f"Registros eliminados: {removed}. Quedan {len(self.dataset)} registros."
        )

    @_require_dataset
    def do_update(self, arg: str) -> None:
        """Actualiza un campo en registros filtrados. Uso: update <campo> = <valor> where <filtro>"""
        assert self.dataset is not None
        if arg.strip():
            assign_part, condition = _split_update_where(arg)
            target_field, raw_new_val = assign_part.split("=", 1)
            target_field = strip_matching_quotes(target_field.strip())
            new_val = _parse_cli_value(raw_new_val)
        else:
            try:
                target_field = strip_matching_quotes(
                    self._prompt_input("Campo a modificar: ").strip()
                )
                new_val = _parse_cli_value(
                    self._prompt_input("Nuevo valor (Enter o null = vacío): ")
                )
                where_expr = self._prompt_input("Filtro (ej. year >= 2000): ").strip()
            except (KeyboardInterrupt, EOFError):
                self.println("\nActualización cancelada.")
                return
            condition = FilterCondition.parse(where_expr)

        updated = self.dataset.update(target_field, new_val, condition)
        self.println(f"Registros actualizados: {updated}.")

    @_require_dataset
    def do_addcol(self, arg: str) -> None:
        """Añade un nuevo campo al esquema. Uso: addcol <nombre_campo> [valor_por_defecto]"""
        assert self.dataset is not None
        raw_tokens = _split_raw_tokens(arg)
        if not raw_tokens or len(raw_tokens) > 2:
            raise ValueError("Uso: addcol <nombre_campo> [valor_por_defecto]")
        name = strip_matching_quotes(raw_tokens[0])
        default = _parse_cli_value(raw_tokens[1]) if len(raw_tokens) == 2 else None
        self.dataset.add_field(name, default=default)
        self._refresh_prompt()
        self.println(
            f"Campo '{name}' añadido. Esquema ({len(self.dataset.fields)}): "
            f"{', '.join(self.dataset.fields)}"
        )

    @_require_dataset
    def do_dropcol(self, arg: str) -> None:
        """Suprime un campo existente del esquema. Uso: dropcol <nombre_campo>"""
        assert self.dataset is not None
        tokens = _split_tokens(arg)
        if len(tokens) != 1:
            raise ValueError("Uso: dropcol <nombre_campo>")
        name = tokens[0]
        self.dataset.drop_field(name)
        self._refresh_prompt()
        self.println(
            f"Campo '{name}' suprimido. Esquema ({len(self.dataset.fields)}): "
            f"{', '.join(self.dataset.fields) or '(ninguno)'}"
        )

    @_require_dataset
    def do_save(self, arg: str) -> None:
        """Guarda los datos en disco (mismo formato por defecto o uno nuevo).
        Uso: save [destino] [formato] | save --format <csv|json|xml>"""
        assert self.dataset is not None
        tokens = _split_tokens(arg) if arg.strip() else []
        fmt: str | None = None
        positional: list[str] = []

        idx = 0
        while idx < len(tokens):
            tok = tokens[idx]
            if tok in {"--format", "-f"}:
                if idx + 1 >= len(tokens):
                    raise ValueError(f"Falta el nombre del formato tras '{tok}'.")
                fmt = tokens[idx + 1]
                idx += 2
            elif tok.startswith("--format="):
                fmt = tok.split("=", 1)[1]
                idx += 1
            elif tok.startswith("-"):
                raise ValueError(f"Opción desconocida: '{tok}'")
            else:
                positional.append(tok)
                idx += 1

        if len(positional) == 0:
            dest: str | None = None
        elif len(positional) == 1:
            dest = positional[0]
        elif len(positional) == 2 and fmt is None:
            dest, fmt = positional
        else:
            raise ValueError(
                "Uso: save [destino] [formato] | save [--format <csv|json|xml>]"
            )

        target_path, strategy = resolve_save_target(self.dataset, path=dest, fmt=fmt)
        if (
            self.dataset.source_path is not None
            and target_path == self.dataset.source_path.resolve()
        ):
            try:
                answer = (
                    self._prompt_input(
                        f"¿Sobrescribir el fichero de origen '{target_path}'? [s/N]: "
                    )
                    .strip()
                    .lower()
                )
            except (KeyboardInterrupt, EOFError):
                self.println("\nGuardado cancelado.")
                return
            if answer not in {"s", "si", "sí", "y", "yes"}:
                self.println("Guardado cancelado.")
                return

        saved_path = strategy.save(self.dataset, target_path)
        self.println(
            f"Guardado en '{saved_path}' "
            f"(formato: {strategy.format_name}, {len(self.dataset)} registros)."
        )

    def _complete_condition(self, args: list[str], text: str) -> list[str]:
        if self.dataset is None:
            return []
        if len(args) == 0:
            return [
                col
                for col in (ROW_ID_FIELD, *self.dataset.fields)
                if col.startswith(text)
            ]
        if len(args) == 1:
            low = text.lower()
            return [op for op in _FILTER_OPS if op.startswith(low)]
        if len(args) == 2 and text and "null".startswith(text.lower()):
            return ["null"]
        return []

    def complete_filter(
        self, text: str, line: str, begidx: int, endidx: int
    ) -> list[str]:
        return self._complete_condition(_tokens_before(line, begidx)[1:], text)

    complete_delete = complete_filter

    def complete_update(
        self, text: str, line: str, begidx: int, endidx: int
    ) -> list[str]:
        if self.dataset is None:
            return []
        args = _tokens_before(line, begidx)[1:]
        lower_args = [tok.lower() for tok in args]
        if "where" in lower_args:
            after = args[lower_args.index("where") + 1 :]
            return self._complete_condition(after, text)

        if len(args) == 0:
            return [col for col in self.dataset.fields if col.startswith(text)]
        if len(args) == 1:
            if "=" in args[0]:
                if not args[0].endswith("=") and "where".startswith(text.lower()):
                    return ["where"]
                return []
            return ["="] if "=".startswith(text) else []
        if len(args) == 2 and args[1] == "=":
            return []
        return ["where"] if "where".startswith(text.lower()) else []

    def complete_dropcol(
        self, text: str, line: str, begidx: int, endidx: int
    ) -> list[str]:
        if self.dataset is None or len(_tokens_before(line, begidx)) != 1:
            return []
        return [col for col in self.dataset.fields if col.startswith(text)]

    def complete_insert(
        self, text: str, line: str, begidx: int, endidx: int
    ) -> list[str]:
        if self.dataset is None:
            return []
        used = {
            tok.split("=", 1)[0]
            for tok in _tokens_before(line, begidx)[1:]
            if "=" in tok
        }
        return [
            f"{col}="
            for col in self.dataset.fields
            if col not in used and col.startswith(text)
        ]

    def complete_save(self, text: str, line: str, begidx: int, endidx: int) -> list[str]:
        args = _tokens_before(line, begidx)[1:]
        if len(args) == 0:
            opts = ["--format"] if "--format".startswith(text) else []
            return [*opts, *_complete_data_path(text, dirs_only=True)]
        if args[-1] in {"--format", "-f"}:
            low = text.lower()
            return [fmt for fmt in FormatRegistry.supported_formats() if fmt.startswith(low)]
        if len(args) == 1:
            low = text.lower()
            return [
                opt
                for opt in (*FormatRegistry.supported_formats(), "--format")
                if opt.startswith(low)
            ]
        return []

    def do_clear(self, arg: str) -> None:
        """Limpia la pantalla de la terminal (alias: cls)."""
        self.stdout.write("\033[2J\033[H\033[3J")
        self.stdout.flush()

    do_cls = do_clear

    def do_exit(self, arg: str) -> bool:
        """Sale del programa."""
        self.println("Cerrando sesión. Saliendo...")
        return True

    do_quit = do_exit

    def do_EOF(self, arg: str) -> bool:
        """Sale del programa al recibir EOF (Ctrl+D / Ctrl+Z)."""
        self.println("")
        return self.do_exit(arg)


def _configure_utf8_stdio() -> None:
    """Fuerza UTF-8 en consola Windows para renderizar tablas Unicode y tildes sin errores."""
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="replace")


def main(argv: list[str] | None = None) -> int:
    """Inicia el REPL cargando un fichero opcional pasado por argumento."""
    _configure_utf8_stdio()
    args = sys.argv[1:] if argv is None else argv
    shell = DataShell()

    if args:
        shell.do_load(args[0])
        shell.println()

    try:
        shell.cmdloop()
    except KeyboardInterrupt:
        shell.println("\nInterrupción recibida. Saliendo...")
        shell.println()
    return 0

# Trama

Entorno interactivo minimalista en Python (100 % librería estándar, cero dependencias externas) para cargar, explorar, filtrar, manipular y convertir conjuntos de datos locales en formatos `csv`, `json` y `xml`.

## Arquitectura y Patrones de Diseño

- **Modelo de Datos Canónico (`src/trama/dataset.py`)**: `Dataset` actúa como modelo canónico intermedio (*Canonical Data Model*) al estilo de arquitecturas de integración de datos. En lugar de implementar `N * (N - 1)` conversores directos entre formatos, cada origen se traduce hacia y desde `Dataset` (`2N`), manteniendo en memoria colecciones nativas de Python (`list[dict[str, Scalar]]`, esquema ordenado `list[str]` y tipos homogéneos `dtypes` por columna) junto con el motor de filtrado `FilterCondition`. El esquema se calcula como unión ordenada de claves para admitir registros con campos opcionales y usa rutas inspiradas en XPath (`padre/hijo`, `@atributo`) para preservar la jerarquía de XML y JSON sin pérdida.
- **Almacenamiento orientado a filas (`list[dict]` vs `dict[str, list]`)**: Como la mayoría de las operaciones trabajan con registros completos (`load` y `save` en formatos orientados a filas como `csv`, `json` y `xml`, además de `show`, `inspect`, `insert` y `delete`), los datos se guardan por filas en lugar de por columnas. Así evitamos transponer datos en cada lectura y escritura, mantenemos cada fila íntegra de una pieza y aprovechamos las claves compartidas de los diccionarios de CPython. A cambio, las operaciones más columnares (`addcol`, `dropcol` y `update`) recorren la lista en `O(N)`, manteniendo igualmente el control de `dtypes` por columna.
- **Patrones (`src/trama/formats.py`)**:
  - **Strategy** (`FormatStrategy`): Desacopla el algoritmo de serialización y parseo del resto de la aplicación, permitiendo intercambiar el formato en tiempo de ejecución (conversión cruzada CSV <-> JSON <-> XML). `XmlFormat` y `JsonFormat` conservan jerarquías y atributos reconstruyendo el árbol XML o usando la convención BadgerFish (`#text`, `@attr`) al exportar a JSON.
  - **Template Method** (`load` / `save`): La clase base fija el flujo invariante (resolución de rutas, creación de directorios y apertura en UTF-8) y delega únicamente `_read_from_stream` y `_write_to_stream` en `CsvFormat`, `JsonFormat` y `XmlFormat`.
  - **Registry + Factory parametrizada con autorregistro** (`@FormatRegistry.register`): Mantiene un directorio central de estrategias indexado por nombre y extensión para resolverlas dinámicamente (`FormatRegistry.get` / `for_path`), evitando cadenas `if/elif` y cumpliendo el principio *Open/Closed*.
- **REPL interactivo (`src/trama/cli.py` + `src/trama/display.py`)**: Basado en `cmd.Cmd`, con autocompletado posicional con `Tab` (vía `readline`, incluido de serie en Linux/macOS y opcional en Windows con `pyreadline3`), prompt dinámico y renderizado columnar/vertical desacoplado en `display.py`. Los errores de parseo de cada formato se encapsulan en `FormatParseError` para mantener la capa CLI agnóstica de los parsers concretos.

### Diagrama de Clases (UML)

```mermaid
classDiagram
    direction TB

    namespace Interfaz {
        class DataShell {
            +Dataset dataset
            +do_load(arg)
            +do_info(arg)
            +do_show(arg)
            +do_inspect(arg)
            +do_filter(arg)
            +do_insert(arg)
            +do_update(arg)
            +do_delete(arg)
            +do_addcol(arg)
            +do_dropcol(arg)
            +do_save(arg)
        }

        class display {
            <<module>>
            +format_table(fields, records)
            +format_record_detail(fields, record, index, total)
        }
    }

    namespace Modelo {
        class Dataset {
            +list~str~ fields
            +list~Record~ records
            +dict~str, ColumnType~ dtypes
            +select(condition)
            +insert(values)
            +update(field, value, condition)
            +delete(condition)
            +add_field(name, default)
            +drop_field(name)
        }

        class FilterCondition {
            +str field
            +str op
            +str raw_target
            +parse(expr)$
            +validate_for_dtype(col_type)
            +matches(record, row_index)
        }
    }

    namespace Formatos {
        class FormatRegistry {
            +register(strategy_cls)$
            +get(fmt_or_ext)$
            +for_path(path)$
            +supported_formats()$
            +supported_extensions()$
        }

        class FormatStrategy {
            <<abstract>>
            +load(path) Dataset
            +save(dataset, path) Path
            #_read_from_stream(stream)*
            #_write_to_stream(dataset, stream)*
        }

        class CsvFormat {
            +str format_name
        }

        class JsonFormat {
            +str format_name
        }

        class XmlFormat {
            +str format_name
        }
    }

    DataShell --> Dataset : gestiona
    DataShell ..> display : renderiza
    DataShell ..> FilterCondition : parsea
    Dataset ..> FilterCondition : evalúa
    FormatRegistry --> FormatStrategy : registra
    FormatStrategy ..> Dataset : crea / serializa
    FormatStrategy <|-- CsvFormat
    FormatStrategy <|-- JsonFormat
    FormatStrategy <|-- XmlFormat
```

## Estructura del Proyecto

```text
trama/
├── .gitignore          # Exclusión de cachés, entornos virtuales y datos
├── pyproject.toml      # Metadatos PEP 621 y punto de entrada instalable (`trama`)
├── main.py             # Lanzador directo sin instalación previa (Python >= 3.12)
├── README.md           # Documentación del proyecto
├── src/
│   └── trama/
│       ├── __init__.py # Exportaciones públicas del paquete
│       ├── __main__.py # Permite ejecutar con `python -m trama`
│       ├── dataset.py  # Dataset, infer_scalar y FilterCondition
│       ├── display.py  # Formateador columnar y vista vertical de detalle
│       ├── formats.py  # FormatStrategy, FormatRegistry, FormatParseError y estrategias CSV/JSON/XML
│       └── cli.py      # DataShell (REPL), autocompletado posicional y `main()`
└── tests/
    └── test_trama.py   # Suite de pruebas unitarias e integración (unittest)
```

## Uso

Requiere **Python 3.12 o superior** (100 % librería estándar, sin dependencias externas).

### Ejecución directa (sin instalación)

```powershell
python main.py
# o cargando directamente un fichero al iniciar:
python main.py <fichero>
```

### Instalación como paquete CLI (opcional)

```powershell
pip install .
# en Windows, si se desea autocompletado con Tab mediante pyreadline3:
pip install ".[windows]"

trama [fichero]
# o como módulo:
python -m trama [fichero]
```

### Pruebas unitarias

```powershell
python -m unittest discover -s tests -v
```

### Comandos del REPL

| Categoría | Comando | Descripción |
| :--- | :--- | :--- |
| Exploración | `load <ruta>` / `info` | Carga el fichero y muestra ruta completa, formato, registros y campos |
| Exploración | `show [N]` | Muestra todo el contenido en memoria (o los primeros `N` registros) |
| Exploración | `inspect <N>` | Muestra en detalle y sin truncar todos los campos del registro N |
| Selección | `filter <campo> <op> <valor>` | Filtra por `=`, `!=`, `<`, `<=`, `>`, `>=` o `contains` (soporta `null` y `#` por fila) |
| Manipulación | `insert [campo=valor ...]` | Inserta un registro (en línea o mediante asistente interactivo) |
| Manipulación | `delete <campo> <op> <valor>` | Borra los registros que cumplen la condición de filtro |
| Manipulación | `update <c> = <v> where <filtro>` | Actualiza un campo para los registros filtrados (o guiado sin argumentos) |
| Esquema | `addcol <campo> [defecto]` | Añade un nuevo campo al esquema y a todos los registros |
| Esquema | `dropcol <campo>` | Suprime un campo del esquema y de todos los registros |
| Persistencia | `save [destino] [formato]` | Guarda en el formato de origen por defecto o exporta a otro formato (`--format`) |
| Sistema | `files` / `help` / `clear` (`cls`) / `exit` (`quit`) | Lista ficheros locales, ayuda, limpieza de pantalla y salida limpia |

## Alcance y Limitaciones

- **Filtros de una sola condición**: `filter`, `update` y `delete` evalúan una comparación simple por comando (`campo op valor`), dejando fuera expresiones compuestas con `AND` / `OR` o paréntesis para mantener el código ligero sin un parser gramatical.
- **Listas anidadas de objetos**: Las rutas tipo XPath cubren bien atributos y subobjetos anidados, pero un documento JSON o XML con arrays de varios subobjetos complejos dentro de un mismo registro escapa a lo que una vista tabular 2D permite editar con naturalidad.
- **Trabajo en memoria**: El programa carga el conjunto completo en colecciones nativas de Python pensando en exploración y edición local interactiva, no en procesamiento en *streaming* ni analítica masiva de millones de filas.

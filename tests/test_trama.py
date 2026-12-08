"""Suite de pruebas unitarias e integración autocontenidas para trama."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

_SRC_DIR = str(Path(__file__).resolve().parents[1] / "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from trama.cli import DataShell  # noqa: E402
from trama.dataset import Dataset, FilterCondition  # noqa: E402
from trama.display import format_record_detail, format_table  # noqa: E402
from trama.formats import (  # noqa: E402
    FormatParseError,
    FormatRegistry,
    load_dataset,
    resolve_save_target,
    save_dataset,
)

SAMPLE_CSV = """\
id_code,sepal_length,samples,species
007,5.1,10,Iris-setosa
012,4.9,20,Iris-setosa
105,7.0,15,Iris-versicolor
204,6.3,25,Iris-virginica
"""

SAMPLE_JSON = json.dumps(
    [
        {"name": "Spain", "code": "ES", "area": 505990},
        {"name": "Austria-Hungary", "code": None, "area": 676615},
        {"name": "Austrian Empire"},
        {"name": "Portugal", "code": "PT", "area": 92226},
    ],
    indent=2,
)

SAMPLE_XML = """\
<?xml version="1.0" encoding="UTF-8"?>
<collection>
    <movie favorite="True" title="Indiana Jones">
        <format multiple="No">DVD</format>
        <year>1981</year>
        <rating>PG</rating>
        <description>Archaeologist seeking
            a lost artifact.</description>
    </movie>
    <movie favorite="False" title="Batman Returns">
        <format multiple="Yes">Blu-ray</format>
        <year>1992</year>
        <rating>PG-13</rating>
        <description>Gotham City under threat.</description>
    </movie>
    <movie favorite="True" title="Alien">
        <format multiple="No">VHS</format>
        <year>1979</year>
        <rating>R</rating>
        <description></description>
    </movie>
</collection>
"""


class TramaTestCase(unittest.TestCase):
    """Base con directorio temporal aislado y fixtures sintéticos por test."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp_dir = Path(tmp.name)

        self.csv_path = self.tmp_dir / "samples.csv"
        self.json_path = self.tmp_dir / "countries.json"
        self.xml_path = self.tmp_dir / "movies.xml"

        self.csv_path.write_text(SAMPLE_CSV, encoding="utf-8")
        self.json_path.write_text(SAMPLE_JSON, encoding="utf-8")
        self.xml_path.write_text(SAMPLE_XML, encoding="utf-8")


class TestLoadAndRoundTrip(TramaTestCase):
    """Comprueba carga inicial y los 9 round-trips cruzados usando la API pública."""

    def test_load_csv_infers_dtypes_and_preserves_leading_zeros(self) -> None:
        ds = load_dataset(self.csv_path)
        self.assertEqual(len(ds), 4)
        self.assertEqual(ds.source_format, "csv")
        self.assertEqual(ds.fields, ["id_code", "sepal_length", "samples", "species"])
        self.assertEqual(
            ds.dtypes,
            {
                "id_code": "str",
                "sepal_length": "float",
                "samples": "int",
                "species": "str",
            },
        )
        self.assertEqual(ds.records[0]["id_code"], "007")

    def test_load_json_preserves_null_and_missing_keys(self) -> None:
        ds = load_dataset(self.json_path)
        self.assertEqual(len(ds), 4)
        self.assertEqual(ds.source_format, "json")
        self.assertEqual(ds.fields, ["name", "code", "area"])
        self.assertEqual(ds.dtypes["area"], "int")
        missing = ds.select(FilterCondition.parse("code = null"))
        self.assertEqual(
            [row["name"] for row in missing],
            ["Austria-Hungary", "Austrian Empire"],
        )

    def test_load_json_wrapped_object_and_native_bool(self) -> None:
        wrapped = self.tmp_dir / "wrapped.json"
        wrapped.write_text(
            json.dumps(
                {
                    "users": [
                        {"user": "ana", "active": True},
                        {"user": "luis", "active": False},
                    ]
                }
            ),
            encoding="utf-8",
        )
        ds = load_dataset(wrapped)
        self.assertEqual(ds.metadata.get("root_tag"), "users")
        self.assertEqual(ds.dtypes["active"], "bool")
        active = ds.select(FilterCondition.parse("active = true"))
        self.assertEqual([r["user"] for r in active], ["ana"])

    def test_load_xml_preserves_attributes_hierarchy_and_whitespace(self) -> None:
        ds = load_dataset(self.xml_path)
        self.assertEqual(len(ds), 3)
        self.assertEqual(ds.source_format, "xml")
        self.assertEqual(
            ds.fields,
            [
                "@favorite",
                "@title",
                "format",
                "format/@multiple",
                "year",
                "rating",
                "description",
            ],
        )
        self.assertEqual(ds.dtypes["year"], "int")
        self.assertEqual(ds.metadata["root_tag"], "collection")
        self.assertEqual(ds.metadata["record_tag"], "movie")
        self.assertEqual(
            ds.records[0]["description"],
            "Archaeologist seeking a lost artifact.",
        )
        self.assertIsNone(ds.records[2]["description"])

    def test_all_nine_cross_format_round_trips(self) -> None:
        sources = [self.csv_path, self.json_path, self.xml_path]
        targets = FormatRegistry.supported_formats()
        for src in sources:
            original = load_dataset(src)
            for target_fmt in targets:
                with self.subTest(source=src.name, target=target_fmt):
                    out_path = self.tmp_dir / f"rt_{src.stem}_to_{target_fmt}.{target_fmt}"
                    saved_path, fmt = save_dataset(original, path=out_path, fmt=target_fmt)
                    self.assertEqual(fmt, target_fmt)
                    reloaded = load_dataset(saved_path)
                    self.assertEqual(len(reloaded), len(original))
                    self.assertEqual(reloaded.fields, original.fields)
                    self.assertEqual(reloaded.dtypes, original.dtypes)
                    self.assertEqual(reloaded.records, original.records)


class TestOperationsAndSchema(TramaTestCase):
    """Verifica filtrado, operadores, CRUD, dtypes y cambios de esquema."""

    def test_filter_operators_and_crud(self) -> None:
        ds = load_dataset(self.csv_path)

        setosa = ds.select(FilterCondition.parse("species = Iris-setosa"))
        self.assertEqual(len(setosa), 2)

        non_setosa = ds.select(FilterCondition.parse("species != Iris-setosa"))
        self.assertEqual(len(non_setosa), 2)

        large = ds.select(FilterCondition.parse("sepal_length >= 6.3"))
        self.assertEqual(len(large), 2)

        matching_sub = ds.select(FilterCondition.parse("species contains versi"))
        self.assertEqual([r["id_code"] for r in matching_sub], ["105"])

        inserted = ds.insert(
            {
                "id_code": "301",
                "sepal_length": "5.5",
                "samples": "12",
                "species": "Iris-setosa",
            }
        )
        self.assertEqual(len(ds), 5)
        self.assertEqual(inserted["sepal_length"], 5.5)
        self.assertEqual(inserted["samples"], 12)

        updated = ds.update("species", "Iris-nueva", FilterCondition.parse("# = 5"))
        self.assertEqual(updated, 1)
        self.assertEqual(ds.records[-1]["species"], "Iris-nueva")

        removed = ds.delete(FilterCondition.parse("species = Iris-nueva"))
        self.assertEqual(removed, 1)
        self.assertEqual(len(ds), 4)

    def test_filter_distinguishes_null_from_quoted_null_literal(self) -> None:
        ds = Dataset.from_records(
            [
                {"name": "A", "code": None},
                {"name": "B", "code": "null"},
                {"name": "C", "code": "ES"},
            ]
        )
        null_rows = ds.select(FilterCondition.parse("code = null"))
        self.assertEqual([r["name"] for r in null_rows], ["A"])

        literal_rows = ds.select(FilterCondition.parse('code = "null"'))
        self.assertEqual([r["name"] for r in literal_rows], ["B"])

    def test_bool_column_filtering_and_validation(self) -> None:
        ds = Dataset.from_records(
            [
                {"name": "a", "flag": True},
                {"name": "b", "flag": False},
            ]
        )
        self.assertEqual(ds.dtypes["flag"], "bool")
        self.assertEqual(len(ds.select(FilterCondition.parse("flag = true"))), 1)
        self.assertEqual(len(ds.select(FilterCondition.parse("flag = 0"))), 1)
        with self.assertRaises(ValueError):
            ds.select(FilterCondition.parse("flag = quizas"))

    def test_schema_add_and_drop_field(self) -> None:
        ds = load_dataset(self.json_path)
        ds.add_field("continente", default="Europa")
        self.assertIn("continente", ds.fields)
        self.assertTrue(all(r["continente"] == "Europa" for r in ds.records))
        with self.assertRaises(ValueError):
            ds.add_field("continente")
        with self.assertRaises(ValueError):
            ds.add_field("#")
        ds.drop_field("continente")
        self.assertNotIn("continente", ds.fields)
        self.assertTrue(all("continente" not in r for r in ds.records))

    def test_dtype_validation_on_filter_and_update(self) -> None:
        ds = load_dataset(self.xml_path)
        with self.assertRaises(ValueError):
            ds.select(FilterCondition.parse("year >= texto"))
        with self.assertRaises(ValueError):
            ds.update("year", "no_es_numero", FilterCondition.parse("# = 1"))
        with self.assertRaises(KeyError):
            ds.select(FilterCondition.parse("campo_inexistente = 1"))


class TestDisplay(unittest.TestCase):
    """Valida el renderizado tabular y la vista vertical de detalle."""

    def test_format_table_handles_nulls_truncation_and_empty_schema(self) -> None:
        self.assertEqual(format_table([], []), "(sin campos definidos)")

        table = format_table(
            ["name", "score", "notes"],
            [
                {"name": "Ana", "score": 10, "notes": "Texto muy largo para truncar"},
                {"name": "Luis", "score": None, "notes": None},
            ],
            max_width=34,
        )
        self.assertIn("...", table)
        self.assertIn("-", table)
        self.assertTrue(table.endswith("(2 registros)"))

    def test_format_record_detail_shows_full_text_untruncated(self) -> None:
        long_desc = "Descripción extensa que debe aparecer íntegra sin truncarse."
        detail = format_record_detail(
            ["title", "description", "notes"],
            {"title": "Dune", "description": long_desc, "notes": None},
            index=1,
            total=3,
            max_width=50,
        )
        self.assertIn("Registro #1 de 3", detail)
        self.assertIn("Dune", detail)
        self.assertIn("íntegra", detail)
        self.assertIn("sin truncarse.", detail)
        self.assertIn("notes", detail)


class TestPersistenceErrorsAndRepl(TramaTestCase):
    """Valida guardado, resolución de formato, errores de parseo y consola REPL."""

    def test_resolve_save_target_rejects_mismatched_extension_and_format(self) -> None:
        ds = load_dataset(self.json_path)
        with self.assertRaises(ValueError):
            resolve_save_target(ds, path=self.tmp_dir / "salida.csv", fmt="xml")

        target, strategy = resolve_save_target(
            ds, path=self.tmp_dir / "salida", fmt="xml"
        )
        self.assertEqual(target.suffix, ".xml")
        self.assertEqual(strategy.format_name, "xml")

    def test_save_and_reload_disk_files(self) -> None:
        ds = load_dataset(self.json_path)
        out_xml = self.tmp_dir / "paises.xml"
        saved_path, fmt = save_dataset(ds, path=out_xml)
        self.assertEqual(fmt, "xml")
        self.assertTrue(saved_path.is_file())
        reloaded = load_dataset(saved_path)
        self.assertEqual(len(reloaded), 4)
        self.assertEqual(reloaded.records, ds.records)

    def test_malformed_and_invalid_structures_raise_format_parse_error(self) -> None:
        bad_json = self.tmp_dir / "roto.json"
        bad_json.write_text('[{"name": "ES",}', encoding="utf-8")
        with self.assertRaises(FormatParseError):
            load_dataset(bad_json)

        non_tabular_json = self.tmp_dir / "escalar.json"
        non_tabular_json.write_text('{"a": 1, "b": 2}', encoding="utf-8")
        with self.assertRaises(FormatParseError):
            load_dataset(non_tabular_json)

        bad_xml = self.tmp_dir / "roto.xml"
        bad_xml.write_text("<collection><movie></collection>", encoding="utf-8")
        with self.assertRaises(FormatParseError):
            load_dataset(bad_xml)

    def test_repl_null_handling_and_overwrite_guard(self) -> None:
        out = io.StringIO()
        shell = DataShell(stdin=io.StringIO("n\ns\n"), stdout=out)
        shell.do_load(str(self.json_path))
        self.assertIsNotNone(shell.dataset)
        assert shell.dataset is not None

        shell.do_update("code = null where # = 1")
        self.assertIsNone(shell.dataset.records[0]["code"])

        shell.do_update('code = "null" where # = 1')
        self.assertEqual(shell.dataset.records[0]["code"], "null")

        shell.do_filter('code = "null"')
        self.assertIn("(1 registro)", out.getvalue())

        # Primera respuesta ('n'): cancela sobrescritura sin tocar disco.
        shell.do_save("")
        self.assertIn("Guardado cancelado.", out.getvalue())
        self.assertEqual(load_dataset(self.json_path).records[0]["code"], "ES")

        # Segunda respuesta ('s'): confirma y persiste el cambio en el temporal.
        shell.do_save("")
        self.assertEqual(load_dataset(self.json_path).records[0]["code"], "null")

    def test_repl_commands_insert_schema_delete_inspect_and_export(self) -> None:
        out = io.StringIO()
        shell = DataShell(stdin=io.StringIO(), stdout=out)

        shell.do_files(str(self.tmp_dir))
        self.assertIn("movies.xml", out.getvalue())

        shell.do_load(str(self.xml_path))
        self.assertIsNotNone(shell.dataset)
        assert shell.dataset is not None

        shell.do_insert(
            '@favorite=True @title="Dune" format=Blu-ray format/@multiple=No '
            'year=2021 rating=PG-13 description="Sci-fi epic"'
        )
        self.assertEqual(len(shell.dataset), 4)
        self.assertEqual(shell.dataset.records[-1]["@title"], "Dune")
        self.assertEqual(shell.dataset.records[-1]["description"], "Sci-fi epic")

        shell.do_inspect("4")
        self.assertIn("Registro #4 de 4", out.getvalue())

        shell.do_addcol('idioma "EN"')
        self.assertIn("idioma", shell.dataset.fields)

        shell.do_dropcol("idioma")
        self.assertNotIn("idioma", shell.dataset.fields)

        shell.do_delete("@title = Dune")
        self.assertEqual(len(shell.dataset), 3)

        exported = self.tmp_dir / "exportado"
        shell.do_save(f'"{exported}" --format json')
        reloaded = load_dataset(exported.with_suffix(".json"))
        self.assertEqual(len(reloaded), 3)

    def test_supported_formats_and_extensions_registered(self) -> None:
        self.assertEqual(FormatRegistry.supported_formats(), ["csv", "json", "xml"])
        self.assertEqual(
            FormatRegistry.supported_extensions(),
            frozenset({".csv", ".json", ".xml"}),
        )


if __name__ == "__main__":
    unittest.main()

"""Tests for ruff-linter-odoo."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ruff_linter_odoo import Linter
from ruff_linter_odoo.config import Config

# Expected diagnostic counts from linting testing/resources/test_repo.
#
# Where the count differs from upstream pylint-odoo's reference run
# (commit 0a98430, tests/test_main.py EXPECTED_ERRORS) the reason is noted.
# The known, intentional divergences are:
#   * ODO008/027/028/029/030/031/032 also cover `_lt()` calls. Upstream skips
#     `_lt` because its checks are derived from pylint's logging checker,
#     which only recognizes `_` — a lazily-translated string has the same
#     bugs, so we check it too.
#   * The rules follow the Odoo guidelines, not the OCA ones. ODO009 only
#     requires `name` (upstream requires license), ODO011 also accepts a
#     version without the series prefix ("1.0"), and ODO018 compares versions
#     after prefixing the series like Odoo does. The OCA-only rules are gone:
#     W8150 relative import, C8101 required author, C8111 development_status,
#     C8103 deprecated description, E8104 maintainers, C8112 missing README.
#   * ODO036-ODO038 are Odoo-guideline rules with no upstream equivalent.
#   * `# pylint: disable=<symbol>` comments are not honored yet, so rules whose
#     fixtures carry one count those lines too (ODO046, ODO053, ODO058).
#   * ODO058 reports every extra class inheriting the same model in a module
#     (it works per file), upstream reports once per group.
EXPECTED_DIAGNOSTICS = {
    "ODO001": 1,  # print-used (upstream W8116: 1)
    "ODO002": 4,  # invalid-commit (upstream E8102: 4)
    "ODO003": 21,  # sql-injection (upstream E8103: 21)
    "ODO005": 4,  # odoo-exception-warning (upstream R8101: 4)
    "ODO006": 2,  # method-compute (upstream C8108: 2)
    "ODO007": 8,  # method-required-super (upstream W8106: 8)
    "ODO008": 63,  # translation-not-lazy (upstream W8301: 42 — we also check _lt)
    "ODO009": 2,  # manifest-required-key (upstream C8102: 1, Odoo requires name, not license)
    "ODO010": 1,  # license-allowed (upstream C8105: 1)
    "ODO011": 2,  # manifest-version-format (upstream C8106: 3, "1.0" is a valid Odoo version)
    "ODO012": 1,  # manifest-author-string (upstream E8101: 1)
    "ODO017": 1,  # manifest-data-duplicated (upstream W8125: 1)
    "ODO018": 3,  # manifest-behind-migrations (upstream E8145: 3)
    "ODO019": 3,  # manifest-external-assets (upstream W8162: 3)
    "ODO021": 2,  # website-manifest-key-not-valid-uri (upstream W8114: 2)
    "ODO022": 4,  # resource-not-exist (upstream F8101: 4)
    "ODO023": 16,  # translation-required (upstream C8107: 16)
    "ODO024": 33,  # translation-contains-variable (upstream W8115: 33)
    "ODO025": 30,  # translation-positional-used (upstream W8120: 30)
    "ODO026": 3,  # translation-field (upstream W8103: 3)
    "ODO027": 33,  # translation-format-interpolation (upstream W8302: 22 — we also check _lt)
    "ODO028": 4,  # translation-fstring-interpolation (upstream W8303: 3 — we also check _lt)
    "ODO029": 3,  # translation-format-truncated (upstream E8301: 2 — we also check _lt)
    "ODO030": 3,  # translation-too-few-args (upstream E8306: 2 — we also check _lt)
    "ODO031": 3,  # translation-too-many-args (upstream E8305: 2 — we also check _lt)
    "ODO032": 3,  # translation-unsupported-format (upstream E8300: 2 — we also check _lt)
    "ODO033": 112,  # prefer-env-translation (upstream W8161: 112)
    "ODO034": 2,  # method-inverse (upstream C8110: 2)
    "ODO035": 2,  # method-search (upstream C8109: 2)
    "ODO036": 3,  # module-level-translation (Odoo guidelines, _() in class-level field definitions)
    "ODO037": 0,  # route-type-json (Odoo guidelines, no 19.0 routes in the fixtures)
    "ODO038": 0,  # non-ascii-punctuation (Odoo guidelines, none in the fixtures)
    "ODO039": 1,  # missing-return (upstream W8110: 1)
    "ODO040": 0,  # prohibited-method-override (upstream W8107: 0, needs config)
    "ODO041": 2,  # renamed-field-parameter (upstream W8111: 2)
    "ODO042": 3,  # attribute-deprecated (upstream W8105: 3)
    "ODO043": 31,  # attribute-string-redundant (upstream W8113: 31)
    "ODO044": 1,  # deprecated-name-get (upstream E8146: 1)
    "ODO045": 2,  # deprecated-odoo-model-method (upstream W8160: 2)
    "ODO046": 19,  # no-write-in-compute (upstream E8135: 16, 3 pylint-disabled lines)
    "ODO047": 2,  # no-raise-unlink (upstream E8140: 2)
    "ODO048": 3,  # except-pass (upstream W8138: 3)
    "ODO049": 51,  # external-request-timeout (upstream E8106: 51)
    "ODO050": 3,  # context-overridden (upstream W8121: 3)
    "ODO051": 2,  # bad-builtin-groupby (upstream W8155: 2)
    "ODO052": 12,  # no-search-all (upstream W8163: 12)
    "ODO053": 2,  # no-wizard-in-models (upstream C8113: 1, 1 pylint-disabled class)
    "ODO054": 4,  # inheritable-method-string (upstream E8147: 4)
    "ODO055": 2,  # inheritable-method-lambda (upstream E8148: 2)
    "ODO056": 7,  # super-method-mismatch (upstream W8164: 7)
    "ODO057": 3,  # test-folder-imported (upstream E8130: 3)
    "ODO058": 4,  # consider-merging-classes-inherited (upstream R8180: 2, per class + 1 pylint-disabled)
    "ODO059": 1,  # invalid-email (upstream R8181: 1)
    "ODO060": 1,  # use-vim-comment (upstream W8202: 1)
    "ODO061": 6,  # manifest-superfluous-key (upstream C8116: 6)
    "ODO062": 0,  # category-allowed (upstream C8114: 0, needs config)
    "ODO063": 1,  # category-allowed-app (upstream C8117: 1)
    "ODO064": 6,  # manifest-required-key-app (upstream C8119: 5, license is not a required key here)
    "ODO065": 0,  # missing-odoo-file (upstream C8115: 0, needs config)
    "ODO066": 1,  # missing-odoo-file-app (upstream C8118: 1)
    # ODO067-ODO081: Odoo guidelines / security skills (odoo/odoo 20.0 skills/), no upstream
    "ODO067": 0,  # markup-unsafe-format
    "ODO068": 0,  # create-without-model-create-multi (fixtures import openerp, not odoo)
    "ODO069": 0,  # sql-constraints-deprecated
    "ODO070": 0,  # constraint-attribute-name
    "ODO071": 0,  # field-method-name-collision
    "ODO072": 1,  # shared-inverse
    "ODO073": 0,  # boolean-index
    "ODO074": 0,  # transient-log-access
    "ODO075": 14,  # relational-field-suffix
    "ODO076": 0,  # translation-manual-join
    "ODO077": 0,  # tagged-both-install
    "ODO078": 0,  # test-file-not-imported
    "ODO079": 6,  # manifest-depends-base
    "ODO080": 0,  # route-bearer-scope
    "ODO081": 0,  # request-in-models
    "ODO082": 0,  # orm-call-in-loop
    "ODO083": 0,  # csrf-disabled-on-get-and-post
}


class LintHelperMixin:
    """Helpers for linting inline source snippets."""

    def lint_source(self, source: str, filename: str = "module_file.py", config: Config | None = None) -> list:
        """Lint a source snippet written to a temporary file."""
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(source, encoding="utf-8")
            return Linter(config or Config()).lint_file(path)

    def lint_manifest(self, manifest_source: str, config: Config | None = None, extra_files: dict | None = None):
        """Lint a __manifest__.py inside a temporary module directory."""
        with tempfile.TemporaryDirectory() as tmpdir:
            module_dir = Path(tmpdir) / "my_module"
            module_dir.mkdir()
            for name, content in (extra_files or {}).items():
                file_path = module_dir / name
                file_path.parent.mkdir(parents=True, exist_ok=True)
                file_path.write_text(content, encoding="utf-8")
            manifest = module_dir / "__manifest__.py"
            manifest.write_text(manifest_source, encoding="utf-8")
            return Linter(config or Config()).lint_file(manifest)

    def codes(self, diagnostics: list) -> list:
        return [d.code for d in diagnostics]

    def assert_code(self, source: str, code: str, **kwargs):
        diagnostics = self.lint_source(source, **kwargs)
        self.assertIn(code, self.codes(diagnostics), f"Expected {code} in:\n{source}")

    def assert_no_code(self, source: str, code: str, **kwargs):
        diagnostics = self.lint_source(source, **kwargs)
        self.assertNotIn(code, self.codes(diagnostics), f"Did not expect {code} in:\n{source}")


class MainTest(LintHelperMixin, unittest.TestCase):
    """Main test suite for ruff-linter-odoo."""

    def setUp(self):
        """Set up test fixtures."""
        self.root_path_modules = Path(__file__).parent.parent / "testing" / "resources" / "test_repo"
        # Get all Python files in test repo (similar to pre-commit way)
        self.paths_modules = sorted(self.root_path_modules.rglob("*.py"))
        self.maxDiff = None

    def run_linter(self, paths: list[Path] | None = None, config: Config | None = None) -> list:
        """Run the linter on specified paths."""
        if paths is None:
            paths = self.paths_modules

        if config is None:
            config = Config()

        linter = Linter(config)
        all_diagnostics = []

        for path in paths:
            if not path.exists():
                raise OSError(f'Path "{path}" not found.')

            diagnostics = linter.lint_path(path)
            all_diagnostics.extend(diagnostics)

        return all_diagnostics

    def group_diagnostics_by_code(self, diagnostics: list) -> dict[str, int]:
        """Group diagnostics by code and return counts."""
        counts = {}
        for diag in diagnostics:
            counts[diag.code] = counts.get(diag.code, 0) + 1
        return counts

    def test_10_path_dont_exist(self):
        """Test if path doesn't exist."""
        path_unexist = Path("/tmp/____unexist______")
        with self.assertRaisesRegex(OSError, r'Path "[^"]+" not found.$'):
            self.run_linter([path_unexist])

    def test_20_expected_diagnostics(self):
        """Pin the exact per-rule diagnostic counts for the test repo."""
        diagnostics = self.run_linter()
        diagnostic_counts = self.group_diagnostics_by_code(diagnostics)
        # Zero-count rules do not appear in the Counter
        expected = {code: count for code, count in EXPECTED_DIAGNOSTICS.items() if count}
        self.assertDictEqual(diagnostic_counts, expected)

        # Verify all diagnostics have required fields
        for diag in diagnostics:
            self.assertIsNotNone(diag.code)
            self.assertIsNotNone(diag.message)
            self.assertIsNotNone(diag.filename)
            self.assertGreater(diag.line, 0)
            self.assertGreaterEqual(diag.column, 0)

    def test_30_config_enable_disable(self):
        """Test enabling and disabling specific checks."""
        baseline_counts = self.group_diagnostics_by_code(self.run_linter())
        test_code = sorted(baseline_counts.keys())[0]

        # Test disabling that specific check
        config = Config(disable=[test_code])
        filtered_counts = self.group_diagnostics_by_code(self.run_linter(config=config))
        self.assertNotIn(test_code, filtered_counts, f"Check {test_code} should be disabled")

        # Test enabling only that specific check
        config = Config(enable=[test_code])
        enabled_counts = self.group_diagnostics_by_code(self.run_linter(config=config))
        self.assertEqual(list(enabled_counts.keys()), [test_code])
        self.assertEqual(enabled_counts[test_code], baseline_counts[test_code])

    def test_40_linter_single_file(self):
        """Test linting a single file."""
        test_file = self.root_path_modules / "eleven_module" / "__init__.py"
        self.assertTrue(test_file.exists())

        diagnostics = self.run_linter([test_file])

        # All diagnostics should be from the same file
        for diag in diagnostics:
            self.assertIn(str(test_file.name), diag.filename)

    def test_50_linter_directory(self):
        """Test linting a directory."""
        test_dir = self.root_path_modules / "eleven_module"
        self.assertTrue(test_dir.exists())

        diagnostics = self.run_linter([test_dir])
        for diag in diagnostics:
            self.assertIn("eleven_module", diag.filename)

    def test_70_config_from_file(self):
        """Test loading configuration from pyproject.toml."""
        config_path = Path(__file__).parent.parent / "pyproject.toml"
        self.assertTrue(config_path.exists())

        config = Config.from_pyproject_toml(config_path)

        self.assertIsInstance(config, Config)
        self.assertIsInstance(config.valid_odoo_versions, list)
        self.assertIsInstance(config.exclude, list)

    def test_80_diagnostic_format(self):
        """Test diagnostic string format."""
        diagnostics = self.run_linter()
        self.assertTrue(diagnostics)

        # Should have format: filename:line:column: CODE message
        for diag in diagnostics[:5]:
            diag_str = str(diag)
            self.assertIn(diag.code, diag_str)
            self.assertIn(str(diag.line), diag_str)
            self.assertIn(":", diag_str)

    def test_90_exclude_patterns(self):
        """Test that exclude patterns work."""
        config = Config(exclude=[".git", "__pycache__", "migrations"])
        linter = Linter(config)

        self.assertTrue(linter._should_exclude(Path("/some/module/migrations/file.py")))
        self.assertFalse(linter._should_exclude(Path("/some/module/models.py")))

    def test_95_diagnostic_to_dict(self):
        """Test diagnostic serialization to dict."""
        diagnostics = self.run_linter()
        self.assertTrue(diagnostics)

        for diag in diagnostics[:5]:
            diag_dict = diag.to_dict()

            self.assertIsInstance(diag_dict, dict)
            self.assertIn("code", diag_dict)
            self.assertIn("message", diag_dict)
            self.assertIn("filename", diag_dict)
            self.assertIn("location", diag_dict)
            self.assertIn("level", diag_dict)
            self.assertIn("row", diag_dict["location"])
            self.assertIn("column", diag_dict["location"])


class NoqaTest(LintHelperMixin, unittest.TestCase):
    """Tests for ruff-style `# noqa` inline suppression."""

    def test_bare_noqa_suppresses_all(self):
        self.assert_no_code('print("x")  # noqa\n', "ODO001")

    def test_noqa_with_matching_code(self):
        self.assert_no_code('print("x")  # noqa: ODO001\n', "ODO001")

    def test_noqa_with_multiple_codes(self):
        self.assert_no_code('print("x")  # noqa: ODO002, ODO001\n', "ODO001")

    def test_noqa_with_other_code_does_not_suppress(self):
        self.assert_code('print("x")  # noqa: ODO002\n', "ODO001")

    def test_noqa_only_affects_its_line(self):
        source = 'print("a")  # noqa\nprint("b")\n'
        diagnostics = self.lint_source(source)
        self.assertEqual(self.codes(diagnostics), ["ODO001"])
        self.assertEqual(diagnostics[0].line, 2)

    def test_noqa_in_string_literal_is_ignored(self):
        self.assert_code('print("this mentions # noqa in a string")\n', "ODO001")


class PythonRulesTest(LintHelperMixin, unittest.TestCase):
    """One focused positive + negative test per Python-code rule."""

    def test_odo001_print_used(self):
        self.assert_code('print("hello")\n', "ODO001")
        self.assert_no_code('_logger.info("hello")\n', "ODO001")

    def test_odo002_invalid_commit(self):
        for cursor in ("cr", "self._cr", "self.cr", "self.env.cr"):
            self.assert_code(f"def method(self):\n    {cursor}.commit()\n", "ODO002")
        self.assert_no_code("def method(self):\n    self.env.cr2.commit()\n", "ODO002")
        self.assert_no_code("def method(self):\n    self.env.cr.commit2()\n", "ODO002")

    def test_odo003_sql_injection(self):
        self.assert_code(
            "def q(self, ids):\n    self._cr.execute('SELECT * FROM t WHERE id IN %s' % (tuple(ids),))\n",
            "ODO003",
        )
        self.assert_code(
            "def q(self, ids):\n    self.cr.execute('SELECT * FROM t WHERE id IN {}'.format(ids))\n",
            "ODO003",
        )
        self.assert_code(
            "def q(self, table):\n    self.cr.execute(f'SELECT * FROM {table}')\n",
            "ODO003",
        )
        self.assert_code(
            "def q(self, ids):\n    var = 'SELECT * FROM t WHERE id IN %s'\n    self._cr.execute(var % ids)\n",
            "ODO003",
        )
        # Parameterized query: fine
        self.assert_no_code(
            "def q(self, ids):\n    self._cr.execute('SELECT * FROM t WHERE id IN %s', (tuple(ids),))\n",
            "ODO003",
        )
        # Private attribute (self._table): fine
        self.assert_no_code(
            "def q(self, ids):\n    self._cr.execute('DELETE FROM %s WHERE id IN %%s' % self._table, (ids,))\n",
            "ODO003",
        )
        # psycopg2.sql composition: fine
        self.assert_no_code(
            "from psycopg2 import sql\n"
            "def q(self):\n"
            "    self._cr.execute(sql.SQL('SELECT * FROM {}').format(sql.Identifier(self._table)))\n",
            "ODO003",
        )

    def test_odo005_odoo_exception_warning(self):
        self.assert_code("from odoo.exceptions import Warning\n", "ODO005")
        self.assert_no_code("from odoo.exceptions import UserError\n", "ODO005")

    def test_odo006_method_compute(self):
        self.assert_code("name = fields.Char(compute='calc_name')\n", "ODO006")
        self.assert_no_code("name = fields.Char(compute='_compute_name')\n", "ODO006")

    def test_odo034_method_inverse(self):
        self.assert_code("name = fields.Char(inverse='set_name')\n", "ODO034")
        self.assert_no_code("name = fields.Char(inverse='_inverse_name')\n", "ODO034")

    def test_odo035_method_search(self):
        self.assert_code("name = fields.Char(search='find_name')\n", "ODO035")
        self.assert_no_code("name = fields.Char(search='_search_name')\n", "ODO035")

    def test_odo007_method_required_super(self):
        self.assert_code(
            "class MyModel(models.Model):\n    def create(self, vals):\n        return vals\n",
            "ODO007",
        )
        self.assert_no_code(
            "class MyModel(models.Model):\n    def create(self, vals):\n        return super().create(vals)\n",
            "ODO007",
        )
        # Plain functions (not methods) are fine
        self.assert_no_code("def create(vals):\n    return vals\n", "ODO007")

    def test_odo008_translation_not_lazy(self):
        self.assert_code("def m(self, name):\n    msg = _('Hello %s' % name)\n", "ODO008")
        self.assert_code("def m(self, name):\n    msg = _('Hello %s') % name\n", "ODO008")
        self.assert_code("def m(self, name):\n    msg = _lt('Hello %s') % name\n", "ODO008")
        self.assert_no_code("def m(self, name):\n    msg = _('Hello %s', name)\n", "ODO008")

    def test_odo023_translation_required(self):
        self.assert_code(
            "def m(self):\n    raise UserError('String without translation')\n",
            "ODO023",
        )
        self.assert_code(
            "def m(self):\n    raise UserError(f'missing translation {self.x}')\n",
            "ODO023",
        )
        self.assert_code(
            "def m(self):\n    self.message_post(body='Untranslated body')\n",
            "ODO023",
        )
        self.assert_no_code(
            "def m(self):\n    raise UserError(_('Translated'))\n",
            "ODO023",
        )
        self.assert_no_code(
            "def m(self):\n    self.message_post(body=_('Translated'))\n",
            "ODO023",
        )
        # Non-Odoo exceptions are not required to be translated
        self.assert_no_code(
            "def m(self):\n    raise ZeroDivisionError('Not an Odoo exception')\n",
            "ODO023",
        )

    def test_odo024_translation_contains_variable(self):
        self.assert_code("def m(self, name):\n    msg = _('Hello %s' % name)\n", "ODO024")
        self.assert_code("def m(self, name):\n    msg = _('Hello {}'.format(name))\n", "ODO024")
        self.assert_no_code("def m(self, name):\n    msg = _('Hello %s') % name\n", "ODO024")

    def test_odo025_translation_positional_used(self):
        self.assert_code("msg = _('%s %s')\n", "ODO025")
        self.assert_code("def m(self, a, b):\n    msg = _('%s %s' % (a, b))\n", "ODO025")
        self.assert_no_code("msg = _('%(a)s %(b)s')\n", "ODO025")
        self.assert_no_code("msg = _('%s')\n", "ODO025")

    def test_odo026_translation_field(self):
        self.assert_code("name = fields.Char(string=_('Name'))\n", "ODO026")
        self.assert_no_code("name = fields.Char(string='Name')\n", "ODO026")

    def test_odo027_translation_format_interpolation(self):
        self.assert_code("def m(self, name):\n    msg = _('Hello {}'.format(name))\n", "ODO027")
        self.assert_code("def m(self, name):\n    msg = _('Hello {}').format(name)\n", "ODO027")
        self.assert_no_code("def m(self, name):\n    msg = _('Hello %s', name)\n", "ODO027")

    def test_odo028_translation_fstring_interpolation(self):
        self.assert_code("def m(self, name):\n    msg = _(f'Hello {name}')\n", "ODO028")
        self.assert_no_code("def m(self, name):\n    msg = _('Hello %s', name)\n", "ODO028")

    def test_odo029_translation_format_truncated(self):
        self.assert_code("msg = _('truncated %s%', 'a')\n", "ODO029")
        self.assert_no_code("msg = _('fine %s', 'a')\n", "ODO029")

    def test_odo030_translation_too_few_args(self):
        self.assert_code("msg = _('%s %s', 'a')\n", "ODO030")
        self.assert_no_code("msg = _('%s %s', 'a', 'b')\n", "ODO030")

    def test_odo031_translation_too_many_args(self):
        self.assert_code("msg = _('%s', 'a', 'b')\n", "ODO031")
        self.assert_no_code("msg = _('%s %s', 'a', 'b')\n", "ODO031")

    def test_odo032_translation_unsupported_format(self):
        self.assert_code("msg = _('bad %y placeholder', 'a')\n", "ODO032")
        self.assert_no_code("msg = _('good %s placeholder', 'a')\n", "ODO032")

    def test_odo033_prefer_env_translation(self):
        self.assert_code("def m(self):\n    return _('Hello')\n", "ODO033")
        self.assert_no_code("def m(self):\n    return self.env._('Hello')\n", "ODO033")
        # Only relevant for Odoo >= 18.0
        config = Config(valid_odoo_versions=["16.0"])
        self.assert_no_code("def m(self):\n    return _('Hello')\n", "ODO033", config=config)

    def test_odo036_module_level_translation(self):
        self.assert_code("LABEL = _('Label')\n", "ODO036")
        self.assert_code("class M(models.Model):\n    name = fields.Char(string=_('Name'))\n", "ODO036")
        # Default values and decorator arguments run at definition time too
        self.assert_code("def m(self, label=_('Label')):\n    return label\n", "ODO036")
        self.assert_no_code("def m(self):\n    return _('Label')\n", "ODO036")
        self.assert_no_code("f = lambda self: _('Label')\n", "ODO036")
        # LazyTranslate is the sanctioned module-level form
        self.assert_no_code("_lt = LazyTranslate(__name__)\nLABEL = _lt('Label')\n", "ODO036")

    def test_odo037_route_type_json(self):
        bad = (
            "class C(http.Controller):\n"
            "    @http.route('/x', type='json', auth='user')\n"
            "    def x(self):\n"
            "        pass\n"
        )
        self.assert_code(bad, "ODO037")
        self.assert_code(bad.replace("@http.route", "@route"), "ODO037")
        self.assert_no_code(bad.replace("'json'", "'jsonrpc'"), "ODO037")
        # type='json' is only deprecated from 19.0
        self.assert_no_code(bad, "ODO037", config=Config(valid_odoo_versions=["18.0"]))

    def test_odo038_non_ascii_punctuation(self):
        self.assert_code("# totals \u2014 taxes may change\n", "ODO038")
        self.assert_code('def m(self):\n    """Return the total \u2026"""\n', "ODO038")
        self.assert_code("def m(self):\n    raise UserError(self.env._('Done \u2014 retry'))\n", "ODO038")
        self.assert_code("def m(self):\n    raise UserError('It\u2019s gone')\n", "ODO038")
        self.assert_no_code("# totals: taxes may change\n", "ODO038")
        # Data, not prose: ordinary string literals are not checked
        self.assert_no_code("SEPARATOR = ' \u2014 '\n", "ODO038")
        diagnostics = self.lint_source("x = 1  # a \u2014 b \u2014 c\n")
        self.assertEqual(self.codes(diagnostics), ["ODO038"])  # one diagnostic per comment


class ManifestRulesTest(LintHelperMixin, unittest.TestCase):
    """One focused positive + negative test per manifest rule."""

    GOOD_MANIFEST = "{'name': 'My Module', 'version': '16.0.1.0.0', 'author': 'Skysize', 'license': 'AGPL-3'}\n"

    def test_good_manifest_is_clean(self):
        self.assertEqual(self.codes(self.lint_manifest(self.GOOD_MANIFEST)), [])
        # Odoo only requires `name`; no README, author or development_status needed
        minimal = "{'name': 'My Module', 'description': 'Kept', 'maintainers': 'free form'}\n"
        self.assertEqual(self.codes(self.lint_manifest(minimal)), [])

    def test_odo009_manifest_required_key(self):
        self.assertEqual(self.codes(self.lint_manifest("{'version': '1.0'}\n")), ["ODO009"])
        self.assertNotIn("ODO009", self.codes(self.lint_manifest("{'name': 'My Module'}\n")))

    def test_odo010_license_allowed(self):
        bad = "{'name': 'x', 'version': '16.0.1.0.0', 'author': 'a', 'license': 'WTFPL'}\n"
        self.assertIn("ODO010", self.codes(self.lint_manifest(bad)))
        self.assertNotIn("ODO010", self.codes(self.lint_manifest(self.GOOD_MANIFEST)))
        self.assertNotIn("ODO010", self.codes(self.lint_manifest(bad.replace("WTFPL", "OPL-1"))))

    def test_odo011_manifest_version_format(self):
        for bad_version in ("1", "1.0.x", "v1.0", "19.0.1.0.0.0"):
            bad = f"{{'name': 'x', 'version': '{bad_version}'}}\n"
            self.assertIn("ODO011", self.codes(self.lint_manifest(bad)), bad_version)
        for good_version in ("1.0", "1.2.3", "19.0.1.0", "19.0.1.0.0"):
            good = f"{{'name': 'x', 'version': '{good_version}'}}\n"
            self.assertNotIn("ODO011", self.codes(self.lint_manifest(good)), good_version)

    def test_odo012_manifest_author_string(self):
        bad = "{'name': 'x', 'version': '16.0.1.0.0', 'author': ['a', 'b'], 'license': 'AGPL-3'}\n"
        self.assertIn("ODO012", self.codes(self.lint_manifest(bad)))
        self.assertNotIn("ODO012", self.codes(self.lint_manifest(self.GOOD_MANIFEST)))

    def test_odo017_manifest_data_duplicated(self):
        bad = (
            "{'name': 'x', 'version': '16.0.1.0.0', 'author': 'a', 'license': 'AGPL-3',"
            " 'data': ['views/a.xml', 'views/a.xml']}\n"
        )
        extra = {"views/a.xml": "<odoo/>"}
        self.assertIn("ODO017", self.codes(self.lint_manifest(bad, extra_files=extra)))
        good = "{'name': 'x', 'version': '16.0.1.0.0', 'author': 'a', 'license': 'AGPL-3', 'data': ['views/a.xml']}\n"
        self.assertNotIn("ODO017", self.codes(self.lint_manifest(good, extra_files=extra)))

    def test_odo018_manifest_behind_migrations(self):
        manifest = "{'name': 'x', 'version': '16.0.1.0.0', 'author': 'a', 'license': 'AGPL-3'}\n"
        extra = {"migrations/16.0.2.0.0/pre-migration.py": "# migration"}
        self.assertIn("ODO018", self.codes(self.lint_manifest(manifest, extra_files=extra)))
        extra_ok = {"migrations/16.0.1.0.0/pre-migration.py": "# migration"}
        self.assertNotIn("ODO018", self.codes(self.lint_manifest(manifest, extra_files=extra_ok)))
        # Bare versions are prefixed with the series on both sides, like Odoo
        bare = "{'name': 'x', 'version': '1.0'}\n"
        self.assertIn("ODO018", self.codes(self.lint_manifest(bare, extra_files={"migrations/1.1/post.py": "#"})))
        self.assertIn("ODO018", self.codes(self.lint_manifest(bare, extra_files={"migrations/19.0.1.1/post.py": "#"})))
        self.assertNotIn("ODO018", self.codes(self.lint_manifest(bare, extra_files={"migrations/1.0/post.py": "#"})))

    def test_odo019_manifest_external_assets(self):
        bad = (
            "{'name': 'x', 'version': '16.0.1.0.0', 'author': 'a', 'license': 'AGPL-3',"
            " 'assets': {'web.assets_backend': ['https://cdn.example.com/lib.js']}}\n"
        )
        self.assertIn("ODO019", self.codes(self.lint_manifest(bad)))
        good = (
            "{'name': 'x', 'version': '16.0.1.0.0', 'author': 'a', 'license': 'AGPL-3',"
            " 'assets': {'web.assets_backend': ['my_module/static/src/js/lib.js']}}\n"
        )
        extra = {"static/src/js/lib.js": "// js"}
        self.assertNotIn("ODO019", self.codes(self.lint_manifest(good, extra_files=extra)))

    def test_odo021_website_manifest_key_not_valid_uri(self):
        bad = "{'name': 'x', 'version': '16.0.1.0.0', 'author': 'a', 'license': 'AGPL-3', 'website': 'not a url'}\n"
        self.assertIn("ODO021", self.codes(self.lint_manifest(bad)))
        good = bad.replace("'not a url'", "'https://www.skysize.io'")
        self.assertNotIn("ODO021", self.codes(self.lint_manifest(good)))

    def test_odo022_resource_not_exist(self):
        manifest = (
            "{'name': 'x', 'version': '16.0.1.0.0', 'author': 'a', 'license': 'AGPL-3',"
            " 'data': ['views/missing.xml']}\n"
        )
        self.assertIn("ODO022", self.codes(self.lint_manifest(manifest)))
        extra = {"views/missing.xml": "<odoo/>"}
        self.assertNotIn("ODO022", self.codes(self.lint_manifest(manifest, extra_files=extra)))

    def test_odo059_invalid_email(self):
        bad = "{'name': 'x', 'support': 'not-an-email'}\n"
        self.assertIn("ODO059", self.codes(self.lint_manifest(bad)))
        self.assertNotIn("ODO059", self.codes(self.lint_manifest(bad.replace("not-an-email", "help@example.com"))))

    def test_odo061_manifest_superfluous_key(self):
        for key_value in ("'installable': True", "'auto_install': False", "'depends': []"):
            manifest = f"{{'name': 'x', {key_value}}}\n"
            self.assertIn("ODO061", self.codes(self.lint_manifest(manifest)), key_value)
        manifest = "{'name': 'x', 'installable': False, 'depends': ['base']}\n"
        self.assertNotIn("ODO061", self.codes(self.lint_manifest(manifest)))

    def test_odo062_category_allowed(self):
        manifest = "{'name': 'x', 'category': 'Custom'}\n"
        self.assertNotIn("ODO062", self.codes(self.lint_manifest(manifest)))
        config = Config(category_allowed=["Sales"])
        self.assertIn("ODO062", self.codes(self.lint_manifest(manifest, config=config)))

    def test_app_manifest_rules(self):
        """ODO063, ODO064, ODO066 apply to Odoo Apps modules (with a price)."""
        app = "{'name': 'x', 'price': 10, 'category': 'Custom'}\n"
        codes = self.codes(self.lint_manifest(app))
        self.assertIn("ODO063", codes)
        self.assertEqual(codes.count("ODO064"), 4)  # currency, images, license, support
        self.assertIn("ODO066", codes)
        complete = (
            "{'name': 'x', 'price': 10, 'category': 'Sales', 'currency': 'EUR', 'images': ['a.png'],"
            " 'license': 'OPL-1', 'support': 'help@example.com'}\n"
        )
        codes = self.codes(self.lint_manifest(complete, extra_files={"static/description/index.html": "<p/>"}))
        self.assertFalse({"ODO063", "ODO064", "ODO066"} & set(codes), codes)
        self.assertNotIn("ODO064", self.codes(self.lint_manifest("{'name': 'x'}\n")))

    def test_odo065_missing_odoo_file(self):
        config = Config(odoo_required_files=["README.rst"])
        self.assertIn("ODO065", self.codes(self.lint_manifest("{'name': 'x'}\n", config=config)))
        extra = {"README.rst": "x"}
        self.assertNotIn("ODO065", self.codes(self.lint_manifest("{'name': 'x'}\n", config=config, extra_files=extra)))

    def test_odo079_manifest_depends_base(self):
        self.assertIn("ODO079", self.codes(self.lint_manifest("{'name': 'x', 'depends': ['base', 'mail']}\n")))
        self.assertNotIn("ODO079", self.codes(self.lint_manifest("{'name': 'x', 'depends': ['mail']}\n")))


MODEL = "from odoo import fields, models\n\n\nclass M(models.Model):\n    _name = 'm'\n"


class ModelRulesTest(LintHelperMixin, unittest.TestCase):
    """One positive + negative test per model/call rule (ODO039-ODO060)."""

    def test_odo039_missing_return(self):
        self.assert_code(MODEL + "    def action(self):\n        super().action()\n", "ODO039")
        self.assert_no_code(MODEL + "    def action(self):\n        return super().action()\n", "ODO039")
        self.assert_no_code(MODEL + "    def __init__(self):\n        super().__init__()\n", "ODO039")

    def test_odo040_prohibited_method_override(self):
        source = MODEL + "    def action(self):\n        return super().action()\n"
        self.assert_code(source, "ODO040", config=Config(prohibited_method_override=["action"]))
        self.assert_no_code(source, "ODO040")

    def test_odo041_renamed_field_parameter(self):
        self.assert_code(MODEL + "    a = fields.Char(select=True)\n", "ODO041")
        self.assert_no_code(MODEL + "    a = fields.Char(index=True)\n", "ODO041")

    def test_odo042_attribute_deprecated(self):
        self.assert_code(MODEL + "    _defaults = {}\n", "ODO042")
        self.assert_no_code("class M(object):\n    _defaults = {}\n", "ODO042")

    def test_odo043_attribute_string_redundant(self):
        self.assert_code(MODEL + "    partner_name = fields.Char('Partner Name')\n", "ODO043")
        self.assert_code(MODEL + "    partner_name = fields.Char(string='Partner Name')\n", "ODO043")
        self.assert_code(MODEL + "    user_id = fields.Many2one('res.users', 'User Id')\n", "ODO043")
        self.assert_no_code(MODEL + "    partner_name = fields.Char('Customer')\n", "ODO043")
        self.assert_no_code(MODEL + "    name = fields.Char('Name', related='x.name')\n", "ODO043")

    def test_odo044_deprecated_name_get(self):
        self.assert_code(MODEL + "    def name_get(self):\n        return []\n", "ODO044")
        self.assert_no_code(MODEL + "    def _compute_display_name(self):\n        pass\n", "ODO044")

    def test_odo045_deprecated_odoo_model_method(self):
        source = MODEL + "    def fields_view_get(self):\n        return {}\n"
        self.assert_code(source, "ODO045")
        self.assert_no_code(source, "ODO045", config=Config(valid_odoo_versions=["15.0"]))

    def test_odo046_no_write_in_compute(self):
        head = MODEL + "    a = fields.Char(compute='_compute_a')\n\n    def _compute_a(self):\n"
        self.assert_code(head + "        self.write({'a': 1})\n", "ODO046")
        self.assert_code(head + "        for rec in self.filtered('b'):\n            rec.write({'a': 1})\n", "ODO046")
        self.assert_no_code(head + "        self.update({'a': 1})\n", "ODO046")
        self.assert_no_code(head + "        other = self._get()\n        other.write({'a': 1})\n", "ODO046")

    def test_odo047_no_raise_unlink(self):
        self.assert_code(MODEL + "    def unlink(self):\n        raise UserError(_('No'))\n", "ODO047")
        self.assert_no_code(MODEL + "    def write(self, vals):\n        raise UserError(_('No'))\n", "ODO047")

    def test_odo048_except_pass(self):
        self.assert_code("try:\n    x()\nexcept Exception:\n    pass\n", "ODO048")
        self.assert_no_code("try:\n    x()\nexcept Exception as e:\n    pass\n", "ODO048")
        self.assert_no_code("try:\n    x()\nexcept Exception:\n    log()\n", "ODO048")

    def test_odo049_external_request_timeout(self):
        self.assert_code("import requests\nrequests.get('https://x')\n", "ODO049")
        self.assert_code("from requests import post\npost('https://x')\n", "ODO049")
        self.assert_no_code("import requests\nrequests.get('https://x', timeout=10)\n", "ODO049")

    def test_odo050_context_overridden(self):
        self.assert_code("def m(self):\n    return self.with_context({'a': 1})\n", "ODO050")
        self.assert_no_code("def m(self, ctx):\n    return self.with_context(**ctx)\n", "ODO050")
        self.assert_no_code(
            "from odoo.tools import clean_context\n"
            "def m(self):\n    return self.with_context(clean_context(self.env.context))\n",
            "ODO050",
        )

    def test_odo051_bad_builtin_groupby(self):
        self.assert_code("import itertools\nitertools.groupby([])\n", "ODO051")
        self.assert_code("from itertools import groupby\ngroupby([])\n", "ODO051")
        self.assert_no_code("from odoo.tools import groupby\ngroupby([])\n", "ODO051")

    def test_odo052_no_search_all(self):
        self.assert_code(MODEL + "    def m(self):\n        return self.search([])\n", "ODO052")
        self.assert_code(
            MODEL + "    def m(self):\n        domain = []\n        return self.search(domain)\n", "ODO052"
        )
        self.assert_no_code(MODEL + "    def m(self):\n        return self.search([], limit=1)\n", "ODO052")
        self.assert_no_code(
            MODEL
            + "    def m(self):\n        domain = []\n        domain.append(1)\n        return self.search(domain)\n",
            "ODO052",
        )

    def test_odo053_no_wizard_in_models(self):
        source = "from odoo import models\n\n\nclass W(models.TransientModel):\n    _name = 'w'\n"
        self.assert_code(source, "ODO053", filename="models/wizard.py")
        self.assert_no_code(source, "ODO053", filename="wizard/wizard.py")
        settings = source.replace("_name = 'w'", "_inherit = 'res.config.settings'")
        self.assert_no_code(settings, "ODO053", filename="models/settings.py")

    def test_odo054_inheritable_method_string(self):
        self.assert_code(
            MODEL + "    def _compute_a(self):\n        pass\n\n    a = fields.Char(compute=_compute_a)\n", "ODO054"
        )
        self.assert_no_code(MODEL + "    a = fields.Char(compute='_compute_a')\n", "ODO054")

    def test_odo055_inheritable_method_lambda(self):
        self.assert_code(
            MODEL + "    def _default_a(self):\n        return 1\n\n    a = fields.Char(default=_default_a)\n",
            "ODO055",
        )
        self.assert_no_code(MODEL + "    a = fields.Char(default=lambda self: self._default_a())\n", "ODO055")

    def test_odo056_super_method_mismatch(self):
        self.assert_code(MODEL + "    def write(self, vals):\n        return super().create(vals)\n", "ODO056")
        self.assert_no_code(MODEL + "    def write(self, vals):\n        return super().write(vals)\n", "ODO056")

    def test_odo057_test_folder_imported(self):
        self.assert_code("from . import tests\n", "ODO057", filename="my_module/__init__.py")
        self.assert_no_code("from . import models\n", "ODO057", filename="my_module/__init__.py")
        self.assert_no_code("from . import tests\n", "ODO057", filename="my_module/other.py")

    def test_odo058_consider_merging_classes_inherited(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            module = Path(tmpdir) / "my_module"
            (module / "models").mkdir(parents=True)
            (module / "__manifest__.py").write_text("{'name': 'x'}\n")
            model = "from odoo import models\n\n\nclass A(models.Model):\n    _inherit = 'res.partner'\n"
            (module / "models" / "a.py").write_text(model)
            (module / "models" / "b.py").write_text(model)
            (module / "models" / "c.py").write_text(model.replace("_inherit", "_name = 'x'\n    _inherit"))
            linter = Linter(Config())
            diagnostics = [d for f in ("a.py", "b.py", "c.py") for d in linter.lint_file(module / "models" / f)]
        self.assertEqual([Path(d.filename).name for d in diagnostics if d.code == "ODO058"], ["b.py"])

    def test_odo060_use_vim_comment(self):
        self.assert_code("# vim:expandtab:smartindent\nx = 1\n", "ODO060")
        self.assert_no_code("# vim is an editor\nx = 1\n", "ODO060")


class GuidelinesRulesTest(LintHelperMixin, unittest.TestCase):
    """Rules from Odoo's official AI skills (ODO067-ODO081)."""

    def test_odo002_rollback(self):
        self.assert_code("def m(self):\n    self.env.cr.rollback()\n", "ODO002")

    def test_odo067_markup_unsafe_format(self):
        self.assert_code("from markupsafe import Markup\nMarkup(f'<p>{name}</p>')\n", "ODO067")
        self.assert_code("from markupsafe import Markup\nMarkup('<p>%s</p>' % name)\n", "ODO067")
        self.assert_code("from markupsafe import Markup\nMarkup('<p>' + name)\n", "ODO067")
        self.assert_no_code("from markupsafe import Markup\nMarkup('<p>{x}</p>').format(x=name)\n", "ODO067")
        self.assert_no_code("from markupsafe import Markup\nMarkup('<p>%s</p>') % name\n", "ODO067")

    def test_odo068_create_without_model_create_multi(self):
        body = "    def create(self, vals_list):\n        return super().create(vals_list)\n"
        self.assert_code(MODEL + "    @api.model\n" + body, "ODO068")
        self.assert_no_code(MODEL + "    @api.model_create_multi\n" + body, "ODO068")

    def test_odo069_sql_constraints(self):
        source = MODEL + "    _sql_constraints = []\n"
        self.assert_code(source, "ODO069")
        self.assert_no_code(source, "ODO069", config=Config(valid_odoo_versions=["18.0"]))

    def test_odo070_constraint_attribute_name(self):
        self.assert_code(MODEL + "    name_uniq = models.Constraint('UNIQUE(name)', 'Unique')\n", "ODO070")
        self.assert_code(MODEL + "    name_idx = models.Index('(name)')\n", "ODO070")
        self.assert_no_code(MODEL + "    _name_uniq = models.Constraint('UNIQUE(name)', 'Unique')\n", "ODO070")

    def test_odo071_field_method_name_collision(self):
        self.assert_code(MODEL + "    total = fields.Float()\n\n    def total(self):\n        return 1\n", "ODO071")
        self.assert_no_code(
            MODEL + "    total = fields.Float()\n\n    def _total(self):\n        return 1\n", "ODO071"
        )

    def test_odo072_shared_inverse(self):
        self.assert_code(
            MODEL + "    a = fields.Char(inverse='_inv')\n    b = fields.Char(inverse='_inv')\n", "ODO072"
        )
        self.assert_no_code(
            MODEL + "    a = fields.Char(inverse='_inv_a')\n    b = fields.Char(inverse='_inv_b')\n", "ODO072"
        )

    def test_odo073_boolean_index(self):
        self.assert_code(MODEL + "    flag = fields.Boolean(index=True)\n", "ODO073")
        self.assert_no_code(MODEL + "    code = fields.Char(index=True)\n", "ODO073")

    def test_odo074_transient_log_access(self):
        transient = "from odoo import models\n\n\nclass W(models.TransientModel):\n    _name = 'w'\n"
        self.assert_code(transient + "    _log_access = False\n", "ODO074")
        self.assert_no_code(MODEL + "    _log_access = False\n", "ODO074")

    def test_odo075_relational_field_suffix(self):
        self.assert_code(MODEL + "    partner = fields.Many2one('res.partner')\n", "ODO075")
        self.assert_code(MODEL + "    lines = fields.One2many('x', 'm_id')\n", "ODO075")
        self.assert_no_code(MODEL + "    partner_id = fields.Many2one('res.partner')\n", "ODO075")
        self.assert_no_code(MODEL + "    tag_ids = fields.Many2many('x')\n", "ODO075")

    def test_odo076_translation_manual_join(self):
        self.assert_code("def m(self, names):\n    self.env._('Missing: %s', ', '.join(names))\n", "ODO076")
        self.assert_no_code("def m(self, names):\n    self.env._('Missing: %s', names)\n", "ODO076")

    def test_odo077_tagged_both_install(self):
        self.assert_code("@tagged('at_install', 'post_install')\nclass T:\n    pass\n", "ODO077")
        self.assert_no_code("@tagged('at_install', '-post_install')\nclass T:\n    pass\n", "ODO077")

    def test_odo078_test_file_not_imported(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tests_dir = Path(tmpdir) / "tests"
            tests_dir.mkdir()
            (tests_dir / "__init__.py").write_text("from . import test_a\nfrom .test_b import TestB\n")
            for name in ("test_a", "test_b", "test_c"):
                (tests_dir / f"{name}.py").write_text("x = 1\n")
            linter = Linter(Config())
            flagged = [
                name
                for name in ("test_a", "test_b", "test_c")
                if "ODO078" in self.codes(linter.lint_file(tests_dir / f"{name}.py"))
            ]
        self.assertEqual(flagged, ["test_c"])

    def test_odo080_route_bearer_scope(self):
        head = "from odoo import http\n\n\nclass C(http.Controller):\n"
        bearer = head + "    @http.route('/x', auth='bearer')\n    def x(self):\n        pass\n"
        self.assert_code(bearer, "ODO080", config=Config(valid_odoo_versions=["20.0"]))
        self.assert_no_code(bearer, "ODO080")
        scoped = head + "    @http.route('/x', auth='user', bearer_scope='x')\n    def x(self):\n        pass\n"
        self.assert_code(scoped, "ODO080")

    def test_odo081_request_in_models(self):
        self.assert_code("from odoo.http import request\n", "ODO081", filename="models/res_partner.py")
        self.assert_code("from odoo import http\nx = http.request\n", "ODO081", filename="models/res_partner.py")
        self.assert_no_code("from odoo.http import request\n", "ODO081", filename="controllers/main.py")
        self.assert_no_code("from odoo.http import request\n", "ODO081", filename="models/ir_http.py")

    def test_odo082_orm_call_in_loop(self):
        loop = "def m(self, ids):\n    for i in ids:\n        "
        self.assert_code(loop + "self.env['res.partner'].search([('id', '=', i)])\n", "ODO082")
        self.assert_code(loop + "self.env['res.partner'].sudo().create({'name': i})\n", "ODO082")
        self.assert_code(
            "def m(self, ids):\n    Partner = self.env['res.partner']\n"
            "    for i in ids:\n        Partner.search_count([])\n",
            "ODO082",
        )
        self.assert_code(
            "def m(self, ids):\n    return [self.env['x'].search([('a', '=', i)]) for i in ids]\n", "ODO082"
        )
        self.assert_code(
            MODEL + "    def m(self, vals_list):\n        for vals in vals_list:\n            self.create(vals)\n",
            "ODO082",
        )
        # one batched call, a call outside the loop, a non-model receiver, a while batch loop, tests
        self.assert_no_code("def m(self, vals_list):\n    self.env['x'].create(vals_list)\n", "ODO082")
        self.assert_no_code("def m(self):\n    for r in self.env['x'].search([]):\n        r.name\n", "ODO082")
        self.assert_no_code(loop + "re.search('a', i)\n", "ODO082")
        self.assert_no_code(loop + "self.env['x'].browse(i)\n", "ODO082")
        self.assert_no_code("def m(self):\n    while True:\n        self.env['x'].search([], limit=100)\n", "ODO082")
        self.assert_no_code(loop + "self.env['x'].create({})\n", "ODO082", filename="tests/test_x.py")

    def test_odo083_csrf_disabled_on_get_and_post(self):
        def route(args):
            return f"from odoo import http\n\n\n@http.route('/x', {args})\ndef x():\n    pass\n"

        self.assert_code(route("type='http', csrf=False"), "ODO083")
        self.assert_code(route("csrf=False"), "ODO083")
        self.assert_code(route("csrf=False, methods=['GET', 'POST']"), "ODO083")
        self.assert_no_code(route("csrf=False, methods=['POST']"), "ODO083")
        self.assert_no_code(route("csrf=False, methods=['GET']"), "ODO083")
        self.assert_no_code(route("type='jsonrpc', csrf=False"), "ODO083")
        self.assert_no_code(route("type='http'"), "ODO083")


if __name__ == "__main__":
    unittest.main()

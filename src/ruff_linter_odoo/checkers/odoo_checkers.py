"""Odoo-specific linting checks.

The rules follow the official Odoo coding guidelines, not the OCA ones:
OCA-only conventions (relative imports, required author, README template,
development_status, maintainers, series-prefixed versions) are not checked.

Rule codes (ODO001, ODO002, ...) are stable: a removed rule leaves a gap,
it is never renumbered. Codes ported from pylint-odoo do not mirror its
message ids (C8101 and E8101 are different rules there, so a plain numeric
mapping would be ambiguous); the README documents the mapping.
"""

import ast
import io
import re
import tokenize
from collections import Counter
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse, urlsplit

from ..diagnostic import DiagnosticLevel
from ..visitor import BaseChecker

#: Method names that mark a string as translatable (odoo.tools.translate).
TRANSLATION_METHODS = ("_", "_lt")

#: Manifest keys holding lists of data file paths.
MANIFEST_DATA_KEYS = ["data", "demo", "demo_xml", "init_xml", "test", "update_xml"]

#: Cursor expressions whose commit()/execute() usage is checked.
CURSOR_EXPRESSIONS = (
    "cr",  # old api
    "self._cr",  # new api
    "self.cr",  # controllers and tests
    "self.env.cr",
)

#: Methods that must call super() when overridden.
METHOD_REQUIRED_SUPER = (
    "copy",
    "create",
    "default_get",
    "read",
    "setUp",
    "setUpClass",
    "tearDown",
    "tearDownClass",
    "unlink",
    "write",
)

#: Official Odoo coding guidelines, linked from rule messages.
GUIDELINES_URL = "https://www.odoo.com/documentation/19.0/contributing/development/coding_guidelines.html"

#: Non-ASCII punctuation and its ASCII replacement (Odoo guidelines: plain
#: ASCII punctuation in comments, docstrings and user-facing strings).
NON_ASCII_PUNCTUATION = {
    "\u2014": "a comma, colon, semicolon or parentheses",  # em dash
    "\u2013": "-",  # en dash
    "\u201c": '"',
    "\u201d": '"',
    "\u2018": "'",
    "\u2019": "'",
    "\u2026": "...",
}
NON_ASCII_PUNCTUATION_RE = re.compile("[" + "".join(NON_ASCII_PUNCTUATION) + "]")

# Based on https://github.com/python-validators/validators domain regex,
# same as upstream pylint-odoo misc.py
DOMAIN_RE = re.compile(
    r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9][a-z0-9-_]{0,61}[a-z]$",
    re.IGNORECASE,
)

#: Conversion types accepted by Python's %-formatting.
PRINTF_VALID_CONVERSIONS = "diouxXeEfFgGcrsa"

#: printf-style placeholder pattern (same source as upstream pylint-odoo):
#: https://github.com/translate/translate/blob/9de0d72437/translate/filters/checks.py#L50-L62
PRINTF_PATTERN = re.compile(
    r"""
        %(                          # initial %
        (?P<boost_ord>\d+)%         # boost::format style variable order, like %1%
        |
              (?:(?P<ord>\d+)\$|    # variable order, like %1$s
              \((?P<key>\w+)\))?    # Python style variables, like %(var)s
        (?P<fullvar>
            [+#-]*                  # flags
            (?:\d+)?                # width
            (?:\.\d+)?              # precision
            (hh\|h\|l\|ll)?         # length formatting
            (?P<type>[\w@]))        # type (%s, %d, etc.)
        )""",
    re.VERBOSE,
)


def get_func_name(func: ast.AST) -> str:
    """Return the called name for Name/Attribute nodes ('' otherwise)."""
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def get_str_value(node: ast.AST) -> Optional[str]:
    """Return the string value of a Constant or (best-effort) JoinedStr node."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(value.value if isinstance(value, ast.Constant) else "{}" for value in node.values)
    return None


def get_dotted_name(node: ast.AST) -> str:
    """Return 'self.env.cr' for an attribute chain of Names ('' if not one)."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return ""
    parts.append(node.id)
    return ".".join(reversed(parts))


def parse_printf(fmt: str) -> tuple[int, set[str], Optional[tuple[str, Optional[str]]]]:
    """Parse a %-format string.

    Returns (positional_count, named_keys, error) where error is None,
    ("truncated", None) for a string ending mid-specifier, or
    ("unsupported", char) for an invalid conversion character.
    """
    i = 0
    n = len(fmt)
    count = 0
    keys: set[str] = set()
    while i < n:
        if fmt[i] != "%":
            i += 1
            continue
        i += 1
        if i >= n:
            return count, keys, ("truncated", None)
        if fmt[i] == "%":
            i += 1
            continue
        key = None
        if fmt[i] == "(":
            end = fmt.find(")", i)
            if end < 0:
                return count, keys, ("truncated", None)
            key = fmt[i + 1 : end]
            i = end + 1
        while i < n and fmt[i] in "+-# 0":
            i += 1
        while i < n and (fmt[i].isdigit() or fmt[i] == "*"):
            i += 1
        if i < n and fmt[i] == ".":
            i += 1
            while i < n and (fmt[i].isdigit() or fmt[i] == "*"):
                i += 1
        while i < n and fmt[i] in "hlL":
            i += 1
        if i >= n:
            return count, keys, ("truncated", None)
        conversion = fmt[i]
        if conversion not in PRINTF_VALID_CONVERSIONS:
            return count, keys, ("unsupported", conversion)
        if key is not None:
            keys.add(key)
        else:
            count += 1
        i += 1
    return count, keys, None


def count_format_placeholders(fmt: str) -> int:
    """Count positional str.format() placeholders ('{}', '{0}', ...)."""
    import string as string_mod

    args: list[int] = []
    try:
        for _, name, _, _ in string_mod.Formatter().parse(fmt):
            if name is None:
                continue
            if not name:
                args.append(0)
            elif name.isdigit():
                args.append(int(name) + 1)
    except ValueError:
        return 0
    if not args:
        return 0
    return max(args) or len(args)


class InvalidURL(Exception):  # noqa: N818 - name kept aligned with upstream pylint-odoo
    """Raised by validate_url with a human-readable reason."""


def validate_url(url: str) -> bool:
    """Validate a website URL the same way upstream pylint-odoo does."""
    if not url:
        raise InvalidURL("Empty URL")
    if re.search(r"\s", url):
        raise InvalidURL("URL must not contain white spaces, they must be encoded")
    try:
        scheme, netloc, _path, _query, _fragment = urlsplit(url)
    except ValueError as ve_exc:
        raise InvalidURL(f"URL invalid: {str(ve_exc)}") from ve_exc
    if scheme not in ("https", "http"):
        raise InvalidURL("URL needs to start with 'http[s]://'")
    if not netloc:
        raise InvalidURL("Invalid URL domain not identified")
    if re.search(r"__+", netloc):
        raise InvalidURL(f"Domain section must not contain double underscore '__' because of security issues {netloc}")
    try:
        netloc = netloc.encode("idna").decode("utf-8")
    except UnicodeError as err:
        raise InvalidURL(f"Unable to encode/decode domain section {netloc}") from err
    if not DOMAIN_RE.match(netloc):
        raise InvalidURL(f"Domain '{netloc}' contains invalid characters")
    return True


def version2tuple(version: str) -> tuple[int, ...]:
    """Parse '19.0.1.0.0' into (19, 0, 1, 0, 0); raises ValueError if invalid."""
    return tuple(int(part) for part in version.split("."))


def newest_odoo_version(config) -> Optional[str]:
    """Newest configured Odoo series ('19.0'), None if none parses."""
    versions = []
    for version in config.valid_odoo_versions:
        try:
            versions.append((version2tuple(str(version)), str(version)))
        except ValueError:
            continue
    return max(versions)[1] if versions else None


def odoo_version_at_least(config, minimum: tuple[int, int]) -> bool:
    """True when the newest configured Odoo version is >= minimum."""
    newest = newest_odoo_version(config)
    return newest is None or version2tuple(newest) >= minimum


def full_module_version(version: str, series: str) -> str:
    """Prefix a module version with the series, like odoo.modules.adapt_version.

    '1.0' -> '19.0.1.0'; '19.0.1.0' stays as is.
    """
    if version == series or not version.startswith(series + "."):
        return f"{series}.{version}"
    return version


class PrintChecker(BaseChecker):
    """Check for print statements (should use logger instead)."""

    def visit_Call(self, node: ast.Call):
        """Check for print() calls."""
        if isinstance(node.func, ast.Name) and node.func.id == "print":
            self.add_diagnostic(
                "ODO001",
                "Print used. Use `logger` instead.",
                node,
                DiagnosticLevel.WARNING,
            )
        self.generic_visit(node)


class CommitChecker(BaseChecker):
    """Check for direct cr.commit() / cr.rollback() usage."""

    def visit_Call(self, node: ast.Call):
        """Check for cr.commit() and cr.rollback() calls."""
        if (
            isinstance(node.func, ast.Attribute)
            and node.func.attr in ("commit", "rollback")
            and get_dotted_name(node.func.value) in CURSOR_EXPRESSIONS
        ):
            self.add_diagnostic(
                "ODO002",
                f"Use of cr.{node.func.attr}() directly - More info {GUIDELINES_URL}#never-commit-the-transaction",
                node,
                DiagnosticLevel.ERROR,
            )
        self.generic_visit(node)


class SQLInjectionChecker(BaseChecker):
    """Check for potential SQL injection vulnerabilities.

    Port of pylint-odoo's sql-injection (E8103): flags cr.execute() /
    cr.executemany() whose query string is built with %, +, str.format()
    or f-strings from non-constant values. Constants, private attributes
    (self._table) and psycopg2.sql wrappers are allowed.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._psycopg2_imported_names: set[str] = set()
        self._function_stack: list[ast.AST] = []

    def visit_Module(self, node: ast.Module):
        """Collect names imported from psycopg2 before checking calls."""
        for stmt in ast.walk(node):
            if isinstance(stmt, ast.ImportFrom):
                if stmt.module and stmt.module.split(".")[0] == "psycopg2":
                    for alias in stmt.names:
                        self._psycopg2_imported_names.add(alias.asname or alias.name)
            elif isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    if alias.name.split(".")[0] == "psycopg2":
                        self._psycopg2_imported_names.add((alias.asname or alias.name).split(".")[0])
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef):
        self._function_stack.append(node)
        self.generic_visit(node)
        self._function_stack.pop()

    visit_AsyncFunctionDef = visit_FunctionDef  # noqa: N815 - ast.NodeVisitor naming

    def visit_Call(self, node: ast.Call):
        """Check for execute()/executemany() calls with risky formatting."""
        if self._is_sql_injection_risky(node):
            self.add_diagnostic(
                "ODO003",
                f"SQL injection risk. Use parameters if you can. - More info {GUIDELINES_URL}#no-sql-injection",
                node,
                DiagnosticLevel.ERROR,
            )
        self.generic_visit(node)

    def _is_sql_injection_risky(self, node: ast.Call) -> bool:
        if not (
            node.args
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("execute", "executemany")
            and get_dotted_name(node.func.value) in CURSOR_EXPRESSIONS
            # cr.execute("select * from %s" % foo, [bar]) -> probably a good
            # reason for string formatting
            and len(node.args) <= 1
            # ignore in test files, probably not accessible
            and not Path(self.filename).name.startswith("test_")
        ):
            return False
        first_arg = node.args[0]
        if self._node_risky(first_arg):
            return True
        # If the first parameter is a variable, check how it was built instead
        return any(self._node_risky(assigned) for assigned in self._assignation_nodes(first_arg))

    def _node_risky(self, node: ast.AST) -> bool:
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Mod, ast.Add)):
            if isinstance(node.right, ast.Tuple):
                # execute("..." % (self._table, thing))
                if not all(map(self._allowable, node.right.elts)):
                    return True
            elif isinstance(node.right, ast.Dict):
                # execute("..." % {'table': self._table})
                if not all(self._allowable(v) for v in node.right.values):
                    return True
            elif not self._allowable(node.right):
                # execute("..." % self._table)
                return True
            # 'SELECT ' + operator + ' FROM table' -> recurse into the left side
            if not self._allowable(node.left) and self._node_risky(node.left):
                return True

        # execute("...".format(self._table, table=self._table)); sql.SQL().format is OK
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format":
            if not all(map(self._allowable, node.args or [])):
                return True
            if not all(self._allowable(keyword.value) for keyword in (node.keywords or [])):
                return True

        # f-strings
        if isinstance(node, ast.JoinedStr):
            return not all(self._allowable(value) for value in node.values)

        return False

    def _allowable(self, node: ast.AST) -> bool:
        # sql.SQL or sql.Identifier is OK
        if self._is_psycopg2_sql(node):
            return True
        if isinstance(node, ast.FormattedValue):
            return self._allowable(node.value)
        if isinstance(node, ast.Call):
            node = node.func
        # self._thing is OK (mostly self._table), self._thing() also because
        # it's a common pattern of reports (self._select, self._group_by, ...)
        return (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.attr.startswith("_")
            # cr.execute('SELECT * FROM %s' % 'table') is OK: constants
            # can not be injected
            or isinstance(node, ast.Constant)
        )

    def _is_psycopg2_sql(self, node: ast.AST) -> bool:
        if isinstance(node, ast.Name):
            return any(self._is_psycopg2_sql(assigned) for assigned in self._assignation_nodes(node))
        if not isinstance(node, ast.Call) or not isinstance(node.func, (ast.Attribute, ast.Name)):
            return False
        dotted = get_dotted_name(node.func) or get_func_name(node.func)
        imported_name = dotted.split(".")[0]
        return imported_name in self._psycopg2_imported_names

    def _assignation_nodes(self, node: ast.AST):
        """Yield values assigned to this Name/Subscript in the current function."""
        if not isinstance(node, (ast.Name, ast.Subscript)) or not self._function_stack:
            return
        try:
            node_repr = ast.unparse(node)
        except Exception:  # defensive: unparse of synthetic nodes
            return
        for stmt in ast.walk(self._function_stack[-1]):
            if (
                isinstance(stmt, ast.Assign)
                and stmt.targets
                and isinstance(stmt.targets[0], (ast.Name, ast.Subscript))
                and ast.unparse(stmt.targets[0]) == node_repr
            ):
                yield stmt.value


class ImportChecker(BaseChecker):
    """Check for Odoo-specific import issues."""

    def visit_ImportFrom(self, node: ast.ImportFrom):
        """Check for the deprecated odoo.exceptions.Warning import."""
        if node.module == "odoo.exceptions":
            for alias in node.names:
                if alias.name == "Warning":
                    self.add_diagnostic(
                        "ODO005",
                        "`odoo.exceptions.Warning` is a deprecated alias to `odoo.exceptions.UserError` "
                        "use `from odoo.exceptions import UserError`",
                        node,
                        DiagnosticLevel.REFACTOR,
                    )
        self.generic_visit(node)


class MethodChecker(BaseChecker):
    """Check Odoo method naming conventions and required super() calls."""

    #: field keyword -> (code, expected method name prefix)
    FIELD_METHOD_KEYWORDS = {
        "compute": ("ODO006", "_compute_"),
        "inverse": ("ODO034", "_inverse_"),
        "search": ("ODO035", "_search_"),
    }

    def visit_ClassDef(self, node: ast.ClassDef):
        """Check methods that must call super()."""
        for method in node.body:
            if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)) and method.name in METHOD_REQUIRED_SUPER:
                self._check_method_super(method)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call):
        """Check compute/inverse/search method names in field definitions."""
        if (
            isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "fields"
        ):
            for keyword in node.keywords:
                spec = self.FIELD_METHOD_KEYWORDS.get(keyword.arg or "")
                value = get_str_value(keyword.value) if spec else None
                if spec and value is not None and not value.startswith(spec[1]):
                    self.add_diagnostic(
                        spec[0],
                        f'Name of {keyword.arg} method should start with "{spec[1]}"',
                        keyword.value,
                        DiagnosticLevel.CONVENTION,
                    )
        self.generic_visit(node)

    def _check_method_super(self, node: ast.FunctionDef):
        """Check if the method calls super()."""
        for child in ast.walk(node):
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Name) and child.func.id == "super":
                return
        self.add_diagnostic(
            "ODO007",
            f'Missing `super` call in "{node.name}" method.',
            node,
            DiagnosticLevel.WARNING,
        )


class TranslationChecker(BaseChecker):
    """Check for translation-related issues in odoo._ / odoo._lt calls."""

    def visit_Call(self, node: ast.Call):
        """Check translation calls."""
        func_name = get_func_name(node.func)

        # _('...').format(...) -> translation-format-interpolation
        if (
            func_name == "format"
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Call)
            and get_func_name(node.func.value.func) in TRANSLATION_METHODS
        ):
            self.add_diagnostic(
                "ODO027",
                "Use of str.format() on the result of odoo._. "
                'Pass the values as arguments to _() instead, e.g. `_("Total: %s", value)`',
                node,
                DiagnosticLevel.WARNING,
            )

        if func_name in TRANSLATION_METHODS and node.args:
            self._check_translation_call(node)

        # message_post(body='literal') -> translation-required
        if (
            func_name == "message_post"
            and isinstance(node.func, ast.Attribute)
            and Path(self.filename).resolve().parent.name != "tests"
        ):
            self._check_message_post(node)

        # fields.X(..., string=_('...')) -> translation-field
        if (
            isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "fields"
        ):
            for argument in list(node.args) + [kw.value for kw in node.keywords]:
                if isinstance(argument, ast.Call) and get_func_name(argument.func) in TRANSLATION_METHODS:
                    self.add_diagnostic(
                        "ODO026",
                        'Translation method _("string") in fields is not necessary.',
                        argument,
                        DiagnosticLevel.WARNING,
                    )

        self.generic_visit(node)

    def visit_BinOp(self, node: ast.BinOp):
        """Check _('...') % values -> interpolation after (outside) translation."""
        if (
            isinstance(node.op, ast.Mod)
            and isinstance(node.left, ast.Call)
            and get_func_name(node.left.func) in TRANSLATION_METHODS
            and self._odoo_version_at_least((14, 0))
        ):
            self.add_diagnostic(
                "ODO008",
                "Use of % interpolation on the result of odoo._. "
                'Pass the values as arguments to _() instead, e.g. `_("Total: %s", value)`',
                node,
                DiagnosticLevel.WARNING,
            )
        self.generic_visit(node)

    def _check_message_post(self, node: ast.Call):
        """Check message_post() body/subject values are translated."""
        for arg in list(node.args) + list(node.keywords):
            if isinstance(arg, ast.keyword):
                keyword = arg.arg or ""
                value = arg.value
            else:
                keyword = ""
                value = arg
            if keyword and keyword not in ("subject", "body"):
                continue
            as_string = ""
            # case: message_post(body='String')
            if isinstance(value, ast.JoinedStr) or (isinstance(value, ast.Constant) and isinstance(value.value, str)):
                as_string = ast.unparse(value)
            # case: message_post(body='String %s' % (...))
            elif (
                isinstance(value, ast.BinOp)
                and isinstance(value.op, ast.Mod)
                and (
                    isinstance(value.left, ast.JoinedStr)
                    or (isinstance(value.left, ast.Constant) and isinstance(value.left.value, str))
                )
                # The right part is translatable only if it is a
                # function or a list of functions
                and not (
                    isinstance(value.right, (ast.Call, ast.Tuple, ast.List))
                    and all(isinstance(child, ast.Call) for child in getattr(value.right, "elts", []))
                )
            ):
                as_string = ast.unparse(value.left)
            # case: message_post(body='String {...}'.format(...))
            elif (
                isinstance(value, ast.Call)
                and isinstance(value.func, ast.Attribute)
                and value.func.attr == "format"
                and (
                    isinstance(value.func.value, ast.JoinedStr)
                    or (isinstance(value.func.value, ast.Constant) and isinstance(value.func.value.value, str))
                )
            ):
                as_string = ast.unparse(value.func.value)
            if as_string:
                keyword_prefix = f"{keyword}=" if keyword else ""
                tl_method = "self.env._" if self._odoo_version_at_least((18, 0)) else "_"
                self.add_diagnostic(
                    "ODO023",
                    f'String parameter on "message_post" requires translation. '
                    f"Use {keyword_prefix}{tl_method}({as_string})",
                    node,
                    DiagnosticLevel.CONVENTION,
                )

    def visit_Raise(self, node: ast.Raise):
        """Check raise UserError('literal') -> translation-required."""
        expr = node.exc
        if isinstance(expr, ast.Call) and expr.args and get_func_name(expr.func) in self.config.odoo_exceptions:
            argument = expr.args[0]
            if (
                isinstance(argument, ast.Call)
                and isinstance(argument.func, ast.Attribute)
                and argument.func.attr == "format"
            ):
                argument = argument.func.value
            elif isinstance(argument, ast.BinOp):
                argument = argument.left
            if get_str_value(argument) is not None:
                exc_name = get_func_name(expr.func)
                tl_method = "self.env._" if self._odoo_version_at_least((18, 0)) else "_"
                self.add_diagnostic(
                    "ODO023",
                    f'String parameter on "{exc_name}" requires translation. Use {tl_method}({ast.unparse(argument)})',
                    node,
                    DiagnosticLevel.CONVENTION,
                )
        self.generic_visit(node)

    def _odoo_version_at_least(self, minimum: tuple[int, int]) -> bool:
        return odoo_version_at_least(self.config, minimum)

    def _check_translation_call(self, node: ast.Call):
        """Run all checks on a _(...) / _lt(...) call."""
        # prefer-env-translation (Odoo >= 18 only): bare _() instead of self.env._()
        if isinstance(node.func, ast.Name) and self._odoo_version_at_least((18, 0)):
            self.add_diagnostic(
                "ODO033",
                "Better using self.env._ More info at https://github.com/odoo/odoo/pull/174844",
                node,
                DiagnosticLevel.WARNING,
            )

        arg = node.args[0]

        # translation-fstring-interpolation: _(f"...")
        if isinstance(arg, ast.JoinedStr):
            self.add_diagnostic(
                "ODO028",
                "Use of f-string inside odoo._. The translation lookup happens on the "
                "interpolated string and will fail; pass the values as arguments to _() instead.",
                node,
                DiagnosticLevel.WARNING,
            )

        # translation-not-lazy + translation-contains-variable: _('...' % values)
        if isinstance(arg, ast.BinOp) and isinstance(arg.op, ast.Mod):
            if self._odoo_version_at_least((14, 0)):
                self.add_diagnostic(
                    "ODO008",
                    "Use of % interpolation inside odoo._. "
                    'Pass the values as arguments to _() instead, e.g. `_("Total: %s", value)`',
                    node,
                    DiagnosticLevel.WARNING,
                )
            wrong = f"{ast.unparse(arg.left)} % {ast.unparse(arg.right)}"
            right = f"_({ast.unparse(arg.left)}) % {ast.unparse(arg.right)}"
            self.add_diagnostic(
                "ODO024",
                f'Translatable term in "{wrong}" contains variables. Use {right} instead',
                node,
                DiagnosticLevel.WARNING,
            )
        # translation-format-interpolation + contains-variable: _('...'.format(...))
        elif (
            isinstance(arg, ast.Call)
            and isinstance(arg.func, ast.Attribute)
            and arg.func.attr == "format"
            and isinstance(arg.func.value, ast.Constant)
        ):
            self.add_diagnostic(
                "ODO027",
                "Use of str.format() inside odoo._. "
                'Pass the values as arguments to _() instead, e.g. `_("Total: %s", value)`',
                node,
                DiagnosticLevel.WARNING,
            )
            params = ", ".join(
                [ast.unparse(x) for x in arg.args] + [f"{kw.arg}={ast.unparse(kw.value)}" for kw in arg.keywords]
            )
            wrong = ast.unparse(arg)
            right = f"_({ast.unparse(arg.func.value)}).format({params})"
            self.add_diagnostic(
                "ODO024",
                f'Translatable term in "{wrong}" contains variables. Use {right} instead',
                node,
                DiagnosticLevel.WARNING,
            )

        # translation-positional-used: multiple positional placeholders.
        # Like upstream, this looks at the source text of the whole first
        # argument, so `_('%s %s' % (a, b))` also counts.
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            str2translate = arg.value
        else:
            try:
                str2translate = ast.unparse(arg)
            except Exception:  # defensive: unparse can fail on odd trees
                str2translate = ""
        positional_count, _positional_keys, _positional_error = parse_printf(str2translate.replace("%%", ""))
        format_count = count_format_placeholders(str2translate)
        if positional_count >= 2 or format_count >= 2:
            self.add_diagnostic(
                "ODO025",
                f"Translation method _({str2translate!r}) is using positional string printf formatting with "
                'multiple arguments. Use named placeholder `_("%(placeholder)s")` instead.',
                node,
                DiagnosticLevel.WARNING,
            )

        if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
            return
        fmt = arg.value
        printf_count, printf_keys, printf_error = parse_printf(fmt)

        # Format-string validity checks only apply when interpolation
        # arguments are supplied: _("...", arg1, ...)
        supplied_args = len(node.args) - 1
        if supplied_args <= 0:
            return
        if printf_error is not None:
            kind, char = printf_error
            if kind == "truncated":
                self.add_diagnostic(
                    "ODO029",
                    "odoo._ format string ends in middle of conversion specifier",
                    node,
                    DiagnosticLevel.ERROR,
                )
            else:
                self.add_diagnostic(
                    "ODO032",
                    f"Unsupported odoo._ format character {char!r} in format string {fmt!r}",
                    node,
                    DiagnosticLevel.ERROR,
                )
            return
        if printf_keys and not printf_count:
            # Named placeholders take a dict argument; skip the count checks.
            return
        if supplied_args > printf_count:
            self.add_diagnostic(
                "ODO031",
                "Too many arguments for odoo._ format string",
                node,
                DiagnosticLevel.ERROR,
            )
        elif supplied_args < printf_count:
            self.add_diagnostic(
                "ODO030",
                "Not enough arguments for odoo._ format string",
                node,
                DiagnosticLevel.ERROR,
            )


class ManifestChecker(BaseChecker):
    """Check Odoo manifest files."""

    def visit_Module(self, node: ast.Module):
        """Check the manifest file structure."""
        manifest_node = self._find_manifest_dict_node(node)
        if manifest_node is None:
            return

        manifest_dict = self._dict_to_python(manifest_node)
        self._key_nodes: dict[str, ast.AST] = {}
        self._value_nodes: dict[str, ast.AST] = {}
        for key, value in zip(manifest_node.keys, manifest_node.values):
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                self._key_nodes[key.value] = key
                self._value_nodes[key.value] = value

        self._check_required_keys(manifest_dict, node)
        self._check_license(manifest_dict, node)
        self._check_version_format(manifest_dict, node)
        self._check_author(manifest_dict, node)
        self._check_data_files(manifest_dict, node)
        self._check_behind_migrations(manifest_dict, node)
        self._check_external_assets(manifest_dict, node)
        self._check_website(manifest_dict, node)
        self._check_support_email(manifest_dict, node)
        self._check_depends_base()
        self._check_superfluous_keys()
        self._check_category_and_files(manifest_dict, node)

        self.generic_visit(node)

    def _key_node(self, key: str, default: ast.AST) -> ast.AST:
        """Node of the manifest key for diagnostics, or the given default."""
        return self._key_nodes.get(key, default)

    def _module_dir(self) -> Path:
        """Directory containing the manifest file."""
        return Path(self.filename).resolve().parent

    def _find_manifest_dict_node(self, node: ast.Module) -> Optional[ast.Dict]:
        """Find the manifest dictionary AST node."""
        for item in node.body:
            if isinstance(item, ast.Assign):
                if isinstance(item.value, ast.Dict):
                    for target in item.targets:
                        if isinstance(target, ast.Name):
                            return item.value
            elif isinstance(item, ast.Expr) and isinstance(item.value, ast.Dict):
                # Standalone dict (common in manifest files)
                return item.value
        return None

    def _dict_to_python(self, node: ast.Dict) -> dict[str, Any]:
        """Convert AST Dict to Python dict."""
        result = {}
        for key, value in zip(node.keys, node.values):
            if key is None:
                continue
            key_name = self._get_constant_value(key)
            if key_name:
                result[key_name] = self._get_constant_value(value)
        return result

    def _get_constant_value(self, node: ast.AST) -> Any:
        """Get constant value from AST node."""
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, (ast.List, ast.Tuple)):
            return [self._get_constant_value(elt) for elt in node.elts]
        if isinstance(node, ast.Dict):
            return self._dict_to_python(node)
        return None

    def _check_required_keys(self, manifest: dict[str, Any], node: ast.AST):
        """Check for required manifest keys."""
        for key in self.config.manifest_required_keys:
            if key not in manifest:
                self.add_diagnostic(
                    "ODO009",
                    f'Missing required key "{key}" in manifest file',
                    node,
                    DiagnosticLevel.CONVENTION,
                )

    def _check_license(self, manifest: dict[str, Any], node: ast.AST):
        """Check if license is allowed."""
        license_value = manifest.get("license")
        if license_value and license_value not in self.config.license_allowed:
            self.add_diagnostic(
                "ODO010",
                f'License "{license_value}" not allowed in manifest file.',
                self._key_node("license", node),
                DiagnosticLevel.CONVENTION,
            )

    def _check_version_format(self, manifest: dict[str, Any], node: ast.AST):
        """Check the version is x.y[.z], optionally prefixed by a valid Odoo series.

        Odoo prefixes a bare version with the running series at load time
        (odoo.modules.adapt_version), so '1.0' and '19.0.1.0' are both valid.
        """
        version = manifest.get("version")
        if version:
            valid_versions = "|".join(re.escape(str(v)) for v in self.config.valid_odoo_versions)
            pattern = rf"^(({valid_versions})\.)?\d+\.\d+(\.\d+)?$"
            if not re.match(pattern, str(version)):
                self.add_diagnostic(
                    "ODO011",
                    f'Wrong Version Format "{version}" in manifest file. Regex to match: "{pattern}"',
                    self._key_node("version", node),
                    DiagnosticLevel.CONVENTION,
                )

    def _check_author(self, manifest: dict[str, Any], node: ast.AST):
        """Check author field."""
        author = manifest.get("author")
        if author and not isinstance(author, str):
            self.add_diagnostic(
                "ODO012",
                "The author key in the manifest file must be a string (with comma separated values)",
                self._key_node("author", node),
                DiagnosticLevel.ERROR,
            )

    def _check_data_files(self, manifest: dict[str, Any], node: ast.AST):
        """Check duplicated and missing data files (data/demo/... keys)."""
        module_dir = self._module_dir()
        for key in MANIFEST_DATA_KEYS:
            if key not in manifest:
                continue
            value_node = self._value_nodes.get(key)
            resource_nodes: dict[str, list[ast.AST]] = {}
            if isinstance(value_node, (ast.List, ast.Tuple)):
                for elt in value_node.elts:
                    if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                        resource_nodes.setdefault(elt.value, []).append(elt)
            resources = [r for r in (manifest.get(key) or []) if isinstance(r, str)]
            for resource, coincidences in Counter(resources).items():
                nodes_for_resource = resource_nodes.get(resource) or [node]
                first_node = nodes_for_resource[0]
                if coincidences >= 2:
                    lines_str = ", ".join(str(getattr(n, "lineno", "?")) for n in nodes_for_resource[1:])
                    self.add_diagnostic(
                        "ODO017",
                        f'The file "{resource}" is duplicated in lines {lines_str} from manifest key "{key}"',
                        first_node,
                        DiagnosticLevel.WARNING,
                    )
                if not (module_dir / resource).is_file():
                    self.add_diagnostic(
                        "ODO022",
                        f'File "{key}": "{resource}" not found.',
                        first_node,
                        DiagnosticLevel.ERROR,
                    )

    def _check_behind_migrations(self, manifest: dict[str, Any], node: ast.AST):
        """Check the manifest version is not behind the migration scripts."""
        version = manifest.get("version")
        series = newest_odoo_version(self.config)
        if not version or not series:
            return
        migrations_dir = self._module_dir() / "migrations"
        if not migrations_dir.is_dir():
            return
        # Compare like Odoo does: both sides prefixed with the series
        try:
            version_tuple = version2tuple(full_module_version(str(version), series))
        except ValueError:
            return
        for migration_path in sorted(migrations_dir.iterdir(), reverse=True):
            if not migration_path.is_dir():
                continue
            try:
                migration_tuple = version2tuple(full_module_version(migration_path.name, series))
            except ValueError:
                continue
            if migration_tuple > version_tuple:
                self.add_diagnostic(
                    "ODO018",
                    f"Manifest version ({version}) is lower than migration scripts ({migration_path.name})",
                    self._key_node("version", node),
                    DiagnosticLevel.ERROR,
                )
                break

    def _check_external_assets(self, manifest: dict[str, Any], node: ast.AST):
        """Check no assets are loaded from external URLs."""
        assets_node = self._value_nodes.get("assets")
        if not isinstance(assets_node, ast.Dict):
            return

        def is_external_url(url: Any) -> bool:
            return isinstance(url, str) and bool(urlparse(url).scheme)

        for bundle_value in assets_node.values:
            for element in getattr(bundle_value, "elts", []):
                if isinstance(element, ast.Constant) and is_external_url(element.value):
                    self.add_diagnostic(
                        "ODO019",
                        f"Asset {element.value} should be distributed with module's source code. "
                        "More info at https://httptoolkit.com/blog/public-cdn-risks/",
                        element,
                        DiagnosticLevel.WARNING,
                    )
                elif isinstance(element, (ast.Tuple, ast.List)):
                    for entry in element.elts:
                        if isinstance(entry, ast.Constant) and is_external_url(entry.value):
                            self.add_diagnostic(
                                "ODO019",
                                f"Asset {entry.value} should be distributed with module's source code. "
                                "More info at https://httptoolkit.com/blog/public-cdn-risks/",
                                element,
                                DiagnosticLevel.WARNING,
                            )

    def _check_website(self, manifest: dict[str, Any], node: ast.AST):
        """Check the website key is a valid URI."""
        website = manifest.get("website") or ""
        if not isinstance(website, str):
            return
        msg = ""
        url_is_valid = False
        try:
            url_is_valid = validate_url(website)
        except InvalidURL as url_exc:
            msg = str(url_exc)
        if website and not url_is_valid:
            self.add_diagnostic(
                "ODO021",
                f'Website "{website}" in manifest key is not a valid URI. {msg}',
                self._key_node("website", node),
                DiagnosticLevel.WARNING,
            )

    def _check_support_email(self, manifest: dict[str, Any], node: ast.AST):
        support = manifest.get("support")
        if isinstance(support, str) and support and not EMAIL_RE.match(support):
            self.add_diagnostic(
                "ODO059",
                f'Invalid email "{support}"',
                self._key_node("support", node),
                DiagnosticLevel.REFACTOR,
            )

    def _check_depends_base(self):
        depends = self._value_nodes.get("depends")
        for element in getattr(depends, "elts", []):
            if get_str_value(element) == "base":
                self.add_diagnostic(
                    "ODO079",
                    "Don't list `base` in depends: it is added when depends is empty, "
                    "and upgrading base upgrades every module anyway",
                    element,
                    DiagnosticLevel.CONVENTION,
                )

    def _check_superfluous_keys(self):
        """Keys set to their default value: falsy, or True for active/installable."""
        for key, value_node in self._value_nodes.items():
            try:
                value = ast.literal_eval(value_node)
            except ValueError:
                continue
            if bool(value) == (key in MANIFEST_KEYS_VALUES_TRUE):
                self.add_diagnostic(
                    "ODO061",
                    f'Manifest superfluous key "{key}". It is the same as the default value: {value!r}. '
                    "Better remove it",
                    self._key_nodes[key],
                    DiagnosticLevel.CONVENTION,
                )

    def _check_category_and_files(self, manifest: dict[str, Any], node: ast.AST):
        """Category and required files; modules with a `price` are Odoo Apps store modules."""
        module_dir = self._module_dir()
        category = manifest.get("category")
        is_app = "price" in manifest
        if category and not is_app and self.config.category_allowed and category not in self.config.category_allowed:
            self.add_diagnostic(
                "ODO062",
                f'Category "{category}" not allowed in manifest file.',
                self._key_node("category", node),
                DiagnosticLevel.CONVENTION,
            )
        for subpath in self.config.odoo_required_files:
            if not (module_dir / subpath).is_file():
                self.add_diagnostic(
                    "ODO065",
                    f"Missing {module_dir.name}/{subpath} file",
                    node,
                    DiagnosticLevel.CONVENTION,
                )
        if not is_app:
            return
        for key in MANIFEST_REQUIRED_KEYS_APP:
            if key not in manifest and key not in self.config.manifest_required_keys:
                self.add_diagnostic(
                    "ODO064",
                    f'Missing required key "{key}" in manifest file for modules with price.',
                    node,
                    DiagnosticLevel.CONVENTION,
                )
        for subpath in ODOO_REQUIRED_FILES_APP:
            if not (module_dir / subpath).is_file():
                self.add_diagnostic(
                    "ODO066",
                    f"Missing {module_dir.name}/{subpath} file for modules with price",
                    node,
                    DiagnosticLevel.CONVENTION,
                )
        if category and category not in CATEGORY_ALLOWED_APP:
            self.add_diagnostic(
                "ODO063",
                f'Category "{category}" not allowed in manifest file for modules with price.',
                self._key_node("category", node),
                DiagnosticLevel.CONVENTION,
            )


class ModuleLevelTranslationChecker(BaseChecker):
    """Check _() is not called at module or class level (runs at import time)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._function_depth = 0

    def visit_FunctionDef(self, node: ast.FunctionDef):
        # Decorators and default values are evaluated at definition time
        for child in [*node.decorator_list, *node.args.defaults, *node.args.kw_defaults]:
            if child is not None:
                self.visit(child)
        self._function_depth += 1
        for child in node.body:
            self.visit(child)
        self._function_depth -= 1

    visit_AsyncFunctionDef = visit_FunctionDef  # noqa: N815 - ast.NodeVisitor naming

    def visit_Lambda(self, node: ast.Lambda):
        self._function_depth += 1
        self.generic_visit(node)
        self._function_depth -= 1

    def visit_Call(self, node: ast.Call):
        if not self._function_depth and isinstance(node.func, ast.Name) and node.func.id == "_":
            self.add_diagnostic(
                "ODO036",
                "_() called at module or class level runs at import time, without the user's language. "
                'Translate inside the method, or use `_lt = LazyTranslate(__name__)` and `_lt("...")`.',
                node,
                DiagnosticLevel.WARNING,
            )
        self.generic_visit(node)


class RouteChecker(BaseChecker):
    """Check controller route declarations."""

    def visit_FunctionDef(self, node: ast.FunctionDef):
        for decorator in node.decorator_list:
            if not (isinstance(decorator, ast.Call) and get_func_name(decorator.func) == "route"):
                continue
            for keyword in decorator.keywords:
                if (
                    keyword.arg == "type"
                    and get_str_value(keyword.value) == "json"
                    and odoo_version_at_least(self.config, (19, 0))
                ):
                    self.add_diagnostic(
                        "ODO037",
                        "type='json' is a deprecated alias of type='jsonrpc' since Odoo 19.0.",
                        keyword.value,
                        DiagnosticLevel.WARNING,
                    )
        self.generic_visit(node)

    visit_AsyncFunctionDef = visit_FunctionDef  # noqa: N815 - ast.NodeVisitor naming


class PunctuationChecker(BaseChecker):
    """Check comments, docstrings and user-facing strings use ASCII punctuation."""

    def visit_Module(self, node: ast.Module):
        try:
            tokens = list(tokenize.generate_tokens(io.StringIO(self.source_code).readline))
        except (tokenize.TokenError, SyntaxError):
            tokens = []
        for token in tokens:
            if token.type == tokenize.COMMENT:
                self._check_text(token.string, token.start[0], token.start[1])
        self._check_docstring(node)
        self.generic_visit(node)

    def visit_ClassDef(self, node: ast.ClassDef):
        self._check_docstring(node)
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef):
        self._check_docstring(node)
        self.generic_visit(node)

    visit_AsyncFunctionDef = visit_FunctionDef  # noqa: N815 - ast.NodeVisitor naming

    def visit_Call(self, node: ast.Call):
        """Translated terms and Odoo exception messages are user-facing."""
        func_name = get_func_name(node.func)
        if node.args and (func_name in TRANSLATION_METHODS or func_name in self.config.odoo_exceptions):
            argument = node.args[0]
            text = get_str_value(argument)
            if text is not None:
                self._check_text(text, argument.lineno, argument.col_offset)
        self.generic_visit(node)

    def _check_docstring(self, node: ast.AST):
        body = getattr(node, "body", None)
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            self._check_text(body[0].value.value, body[0].lineno, body[0].col_offset)

    def _check_text(self, text: str, line: int, column: int):
        found = sorted(set(NON_ASCII_PUNCTUATION_RE.findall(text)))
        if not found:
            return
        hints = "; ".join(f"{char!r} -> {NON_ASCII_PUNCTUATION[char]}" for char in found)
        location = ast.Constant(value=None, lineno=line, col_offset=column)
        self.add_diagnostic(
            "ODO038",
            f"Use plain ASCII punctuation in comments, docstrings and user-facing strings: {hints}",
            location,
            DiagnosticLevel.CONVENTION,
        )


#: Methods where a super() call without `return` is fine (missing-return).
NO_MISSING_RETURN = ("__init__", "_register_hook", "setUp", "setUpClass", "tearDown", "tearDownClass")

#: Index of the positional `string` argument per field type (default 0).
FIELDS_STRING_INDEX = {"Many2many": 4, "One2many": 2, "Many2one": 1, "Reference": 1, "Selection": 1}

#: Renamed field parameters: old -> new (odoo/fields.py since 10.0).
DEPRECATED_FIELD_PARAMETERS = {"digits_compute": "digits", "select": "index"}

#: Model class attributes from the old API.
ATTRIBUTE_DEPRECATED = ("_columns", "_defaults", "length")

#: Model methods deprecated since the given Odoo version.
DEPRECATED_ODOO_MODEL_METHODS = {"16.0": {"fields_view_get"}}

#: Calls that block forever without a `timeout` (resolved through imports).
EXTERNAL_REQUEST_TIMEOUT_METHODS = (
    "ftplib.FTP",
    "http.client.HTTPConnection",
    "http.client.HTTPSConnection",
    "odoo.addons.iap.models.iap.jsonrpc",
    "requests.delete",
    "requests.get",
    "requests.head",
    "requests.options",
    "requests.patch",
    "requests.post",
    "requests.put",
    "requests.request",
    "serial.Serial",
    "smtplib.SMTP",
    "suds.client.Client",
    "urllib.request.urlopen",
)

#: Receivers whose write() inside a compute method writes the computed records.
BROWSE_RECORD_ROOTS = (
    "self.browse",
    "self.copy",
    "self.env",
    "self.filtered",
    "self.filtered_domain",
    "self.mapped",
    "self.search",
    "self.sorted",
    "self",
)

ODOO_MODEL_BASES = ("Model", "AbstractModel", "TransientModel")
FRAME_NODES = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
SCOPE_NODES = (*FRAME_NODES, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
FUNCTION_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)
MANIFEST_FILES = ("__manifest__.py", "__openerp__.py")

#: Manifest keys whose default is True: `"installable": True` is superfluous.
MANIFEST_KEYS_VALUES_TRUE = ("active", "installable")

#: Odoo Apps store requirements for modules with a `price`.
MANIFEST_REQUIRED_KEYS_APP = ("currency", "images", "license", "support")
ODOO_REQUIRED_FILES_APP = ("static/description/index.html",)
CATEGORY_ALLOWED_APP = (
    "Accounting",
    "Discuss",
    "Document Management",
    "eCommerce",
    "Extra Tools",
    "Human Resources",
    "Industries",
    "Localization",
    "Manufacturing",
    "Marketing",
    "Point of Sale",
    "Productivity",
    "Project",
    "Purchases",
    "Sales",
    "Tutorial",
    "Warehouse",
    "Website",
)

EMAIL_RE = re.compile(r"^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$")


def enclosing(node: ast.AST, types: tuple) -> Optional[ast.AST]:
    """Nearest ancestor of one of the given types (needs set_parents)."""
    parent = getattr(node, "parent", None)
    while parent is not None and not isinstance(parent, types):
        parent = getattr(parent, "parent", None)
    return parent


def is_method(node: ast.AST) -> bool:
    """A function defined directly in a class body."""
    return isinstance(node, FUNCTION_NODES) and isinstance(enclosing(node, FRAME_NODES), ast.ClassDef)


def walk_own_scope(node: ast.AST):
    """Like ast.walk, without descending into nested functions and classes."""
    todo = list(ast.iter_child_nodes(node))
    while todo:
        child = todo.pop()
        yield child
        if not isinstance(child, (*FUNCTION_NODES, ast.Lambda, ast.ClassDef)):
            todo.extend(ast.iter_child_nodes(child))


def collect_imports(tree: ast.AST) -> dict[str, str]:
    """Map local names to what they import: {'r': 'requests', 'get': 'requests.get'}."""
    imports: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                imports[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return imports


def static_call_name(node: ast.Call, imports: dict[str, str]) -> Optional[str]:
    """Resolve a call through the module imports: requests.get(), get() -> 'requests.get'."""
    func = node.func
    lib_alias = func.value.id if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) else ""
    lib_original = imports.get(lib_alias) or lib_alias
    func_name = get_func_name(func)
    return f"{lib_original}.{func_name}" if lib_original else imports.get(func_name)


def odoo_model_base(node: ast.ClassDef, imports: dict[str, str]) -> Optional[ast.AST]:
    """The base node when the class inherits models.Model/AbstractModel/TransientModel from odoo."""
    for base in node.bases:
        root = base
        while isinstance(root, ast.Attribute):
            root = root.value
        if (
            isinstance(root, ast.Name)
            and imports.get(root.id, "").split(".")[0] == "odoo"
            and get_func_name(base) in ODOO_MODEL_BASES
        ):
            return base
    return None


def class_attribute_names(node: ast.ClassDef) -> dict[str, ast.AST]:
    """Names assigned in a class body -> assigned value."""
    names = {}
    for stmt in node.body:
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name):
                    names[target.id] = stmt.value
    return names


def find_manifest(path: Path) -> Optional[Path]:
    """Walk up from a file to the manifest of the Odoo module containing it."""
    for directory in path.resolve().parents:
        for name in MANIFEST_FILES:
            if (directory / name).is_file():
                return directory / name
    return None


class ModelChecker(BaseChecker):
    """Model, method and field definition checks."""

    def visit_Module(self, node: ast.Module):
        self.imports = collect_imports(node)
        self.generic_visit(node)

    def visit_ClassDef(self, node: ast.ClassDef):
        model_base = odoo_model_base(node, self.imports)
        attributes = class_attribute_names(node)
        is_model_like = any("Model" in ast.unparse(base) for base in node.bases)
        computes: set[str] = set()
        methods = {stmt.name for stmt in node.body if isinstance(stmt, FUNCTION_NODES)}

        for stmt in node.body:
            if not isinstance(stmt, ast.Assign) or not isinstance(stmt.targets[0], ast.Name):
                continue
            target = stmt.targets[0].id
            if is_model_like and target in ATTRIBUTE_DEPRECATED:
                self.add_diagnostic("ODO042", f'attribute "{target}" deprecated', stmt.targets[0])
            if isinstance(stmt.value, ast.Call) and get_dotted_name(stmt.value.func).startswith("fields."):
                self._check_field(stmt.value, target, methods, computes if model_base is not None else None)

        if model_base is not None:
            for compute in computes:
                self._check_no_write_in_compute(node, compute)
            inherit = get_str_value(attributes["_inherit"]) if "_inherit" in attributes else ""
            if (
                get_func_name(model_base) == "TransientModel"
                and Path(self.filename).resolve().parent.name.startswith("model")
                and not (inherit or "").startswith("res.config")
            ):
                self.add_diagnostic(
                    "ODO053",
                    f"No wizard class for model directory. Transient models go in the wizard/ directory. "
                    f"More info {GUIDELINES_URL}#directories",
                    model_base,
                    DiagnosticLevel.CONVENTION,
                )
        self._register_inherit(node, attributes)
        self.generic_visit(node)

    def _check_field(self, call: ast.Call, field_name: str, methods: set[str], computes: Optional[set[str]]):
        label = field_name.replace("_", " ").title()
        is_related = any(keyword.arg == "related" for keyword in call.keywords)
        string_index = FIELDS_STRING_INDEX.get(get_func_name(call.func), 0)
        for index, argument in enumerate(call.args):
            if not is_related and index == string_index and get_str_value(argument) == label:
                self._string_redundant(call)
        for keyword in call.keywords:
            value = keyword.value
            if keyword.arg == "string" and not is_related and get_str_value(value) == label:
                self._string_redundant(call)
            elif keyword.arg in DEPRECATED_FIELD_PARAMETERS:
                self.add_diagnostic(
                    "ODO041",
                    f'Field parameter "{keyword.arg}" is no longer supported. '
                    f'Use "{DEPRECATED_FIELD_PARAMETERS[keyword.arg]}" instead.',
                    call,
                )
            if keyword.arg == "compute" and computes is not None:
                name = value.id if isinstance(value, ast.Name) else get_str_value(value)
                if name:
                    computes.add(name)
            if isinstance(value, ast.Name) and value.id in methods:
                if keyword.arg in ("compute", "search", "inverse"):
                    self.add_diagnostic(
                        "ODO054",
                        f'Use string method name `"{value.id}"` to preserve inheritability.',
                        value,
                        DiagnosticLevel.ERROR,
                    )
                elif keyword.arg in ("default", "domain"):
                    self.add_diagnostic(
                        "ODO055",
                        f"Use `{keyword.arg}=lambda self: self.{value.id}()` to preserve inheritability.",
                        value,
                        DiagnosticLevel.ERROR,
                    )

    def _string_redundant(self, call: ast.Call):
        self.add_diagnostic(
            "ODO043",
            "The attribute string is redundant. String parameter equal to name of variable",
            call,
        )

    def _check_no_write_in_compute(self, cls: ast.ClassDef, method_name: str):
        for function in ast.walk(cls):
            if not isinstance(function, FUNCTION_NODES) or function.name != method_name:
                continue
            for call in ast.walk(function):
                if not isinstance(call, ast.Call) or get_func_name(call.func) != "write":
                    continue
                receiver = call.func.value if isinstance(call.func, ast.Attribute) else None
                is_self = isinstance(receiver, ast.Name) and receiver.id == "self"
                root = self._root_assignation_name(function, call)
                if is_self or root in BROWSE_RECORD_ROOTS or root.startswith("self.with_"):
                    self.add_diagnostic(
                        "ODO046",
                        "Compute method calling `write`. Use `update` instead.",
                        call,
                        DiagnosticLevel.ERROR,
                    )

    @staticmethod
    def _root_assignation_name(function: ast.AST, node: ast.AST) -> str:
        """Follow a receiver back to `self`: `for rec in self.filtered(f): rec.write()` -> 'self.filtered'.

        ponytail: last binding by line number inside the method, no real data
        flow; branches and loop-carried rebinding are approximated.
        """
        libname = ""
        for _ in range(50):
            if isinstance(node, ast.Call):
                node = node.func
            elif isinstance(node, ast.Subscript):
                node = node.value
            elif isinstance(node, ast.Attribute):
                libname = ast.unparse(node)
                node = node.value
            elif isinstance(node, ast.Name):
                if node.id == "self":
                    return libname or "self"
                binding = None
                for stmt in ast.walk(function):
                    if getattr(stmt, "lineno", 0) > node.lineno:
                        continue
                    if (
                        isinstance(stmt, ast.Assign)
                        and isinstance(stmt.targets[0], ast.Name)
                        and stmt.targets[0].id == node.id
                    ):
                        candidate = (stmt.lineno, stmt.value, None)
                    elif isinstance(stmt, ast.For) and isinstance(stmt.target, ast.Name) and stmt.target.id == node.id:
                        candidate = (stmt.lineno, stmt.iter, ast.unparse(stmt.iter))
                    else:
                        continue
                    if binding is None or candidate[0] >= binding[0]:
                        binding = candidate
                if binding is None:
                    return libname
                node = binding[1]
                libname = binding[2] or libname
            else:
                return libname
        return libname

    def _register_inherit(self, node: ast.ClassDef, attributes: dict[str, ast.AST]):
        """consider-merging-classes-inherited: same _inherit twice in one module.

        ponytail: reported as each later class is linted (one diagnostic per
        extra class), not once per group like upstream, so it works with
        per-file linting.
        """
        inherit = get_str_value(attributes["_inherit"]) if "_inherit" in attributes else None
        if not inherit or "_name" in attributes:
            return
        manifest = find_manifest(Path(self.filename))
        if manifest is None:
            return
        inherit_node = next(
            stmt
            for stmt in node.body
            if isinstance(stmt, ast.Assign)
            and isinstance(stmt.targets[0], ast.Name)
            and stmt.targets[0].id == "_inherit"
        )
        location = f"{self.filename}:{inherit_node.lineno}:{inherit_node.col_offset}"
        seen = self.shared.setdefault("inherits", {}).setdefault((manifest, inherit), [])
        if location in seen:
            return
        if seen:
            self.add_diagnostic(
                "ODO058",
                f'Consider merging classes inherited to "{inherit}" from {", ".join(seen)}.',
                inherit_node,
                DiagnosticLevel.REFACTOR,
            )
        seen.append(location)

    def visit_FunctionDef(self, node: ast.FunctionDef):
        if is_method(node):
            self._check_method(node)
        self.generic_visit(node)

    visit_AsyncFunctionDef = visit_FunctionDef  # noqa: N815 - ast.NodeVisitor naming

    def _check_method(self, node: ast.FunctionDef):
        cls = node.parent
        if isinstance(cls, ast.ClassDef) and odoo_model_base(cls, self.imports) is not None:
            newest = newest_odoo_version(self.config)
            for version, methods in DEPRECATED_ODOO_MODEL_METHODS.items():
                if node.name in methods and newest and version2tuple(version) <= version2tuple(newest):
                    self.add_diagnostic(
                        "ODO045",
                        f"{node.name} has been deprecated by Odoo. Please look for alternatives.",
                        node,
                    )
        if node.name == "name_get":
            self.add_diagnostic(
                "ODO044",
                "'name_get' is deprecated. Use '_compute_display_name' instead. "
                "More info at https://github.com/odoo/odoo/pull/122085.",
                node,
                DiagnosticLevel.ERROR,
            )

        there_is_super = any(
            isinstance(child, ast.Call) and isinstance(child.func, ast.Name) and child.func.id == "super"
            for child in ast.walk(node)
        )
        if not there_is_super:
            return
        for child in ast.walk(node):
            if (
                isinstance(child, ast.Attribute)
                and child.attr == node.name
                and child.attr in self.config.prohibited_method_override
                and isinstance(child.value, ast.Call)
                and get_func_name(child.value.func) == "super"
            ):
                self.add_diagnostic("ODO040", f'Prohibited override of "{node.name}" method.', node)
        own_scope = list(walk_own_scope(node))
        if (
            node.name not in NO_MISSING_RETURN
            and not any(isinstance(child, ast.Return) for child in own_scope)
            and not any(isinstance(child, (ast.Yield, ast.YieldFrom)) for child in own_scope)
        ):
            self.add_diagnostic("ODO039", f"Missing `return` (`super` is used) in method {node.name}.", node)


class CallChecker(BaseChecker):
    """Checks on calls that need the module imports or the enclosing scope."""

    def visit_Module(self, node: ast.Module):
        self.imports = collect_imports(node)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call):
        call_name = static_call_name(node, self.imports)
        func_source = ast.unparse(node.func)

        if call_name in EXTERNAL_REQUEST_TIMEOUT_METHODS and not any(kw.arg == "timeout" for kw in node.keywords):
            self.add_diagnostic(
                "ODO049",
                f"Use of external request method `{call_name}` without timeout. It could wait for a long time",
                node,
                DiagnosticLevel.ERROR,
            )

        if (
            get_func_name(node.func) == "with_context"
            and isinstance(node.func, ast.Attribute)
            and node.args
            # with_context(**ctx) is a keyword in the AST
            and not node.keywords
            # self.with_context(clean_context(self.env.context)) is fine
            and not (
                isinstance(node.args[0], ast.Call)
                and static_call_name(node.args[0], self.imports) == "odoo.tools.clean_context"
            )
        ):
            self.add_diagnostic(
                "ODO050",
                "Context overridden using dict. Better using kwargs "
                f"`with_context(**{ast.unparse(node.args[0])})` or `with_context(key=value)`",
                node,
            )

        if func_source.endswith("groupby") and (
            func_source == "itertools.groupby"
            or (not func_source.endswith("tools.groupby") and call_name == "itertools.groupby")
        ):
            self.add_diagnostic(
                "ODO051",
                "Used builtin function `itertools.groupby`. Prefer `odoo.tools.groupby` instead. "
                "More info about https://github.com/odoo/odoo/issues/105376",
                node,
            )

        scope = enclosing(node, SCOPE_NODES)
        if (
            isinstance(scope, FUNCTION_NODES)
            and isinstance(scope.parent, ast.ClassDef)
            and odoo_model_base(scope.parent, self.imports) is not None
            and get_func_name(node.func) in ("search", "search_read")
            and self._is_search_all(node, scope)
        ):
            self.add_diagnostic(
                "ODO052",
                f"Using an empty domain `{get_func_name(node.func)}([])` without a `limit` will load all records, "
                "may impact performance.",
                node,
            )

        self._check_super_mismatch(node)
        self.generic_visit(node)

    def _is_search_all(self, node: ast.Call, scope: ast.AST) -> bool:
        domain = node.args[0] if node.args else next((kw.value for kw in node.keywords if kw.arg == "domain"), None)
        if domain is None:
            return False
        limit_or_count = (
            any(kw.arg in ("limit", "count") for kw in node.keywords)
            or len(node.args) >= 3
            or (get_func_name(node.func) == "search" and len(node.args) >= 5)
        )
        if limit_or_count:
            return False
        if isinstance(domain, ast.List):
            return not domain.elts
        if not isinstance(domain, ast.Name):
            return False
        # domain = []; ...; search(domain): the last assignment before the call
        # must be an empty list, not extended in between
        assignments = [
            stmt
            for stmt in walk_own_scope(scope)
            if isinstance(stmt, (ast.Assign, ast.AugAssign))
            and stmt.lineno <= node.lineno
            and any(
                isinstance(t, ast.Name) and t.id == domain.id
                for t in (stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target])
            )
        ]
        if not assignments:
            return False
        last = max(assignments, key=lambda stmt: stmt.lineno)
        if not (isinstance(last, ast.Assign) and isinstance(last.value, ast.List) and not last.value.elts):
            return False
        return not any(
            isinstance(call, ast.Call)
            and last.lineno <= call.lineno <= node.lineno
            and isinstance(call.func, ast.Attribute)
            and isinstance(call.func.value, ast.Name)
            and call.func.value.id == domain.id
            and call.func.attr in ("append", "extend", "insert")
            for call in walk_own_scope(scope)
        )

    def _check_super_mismatch(self, node: ast.Call):
        if not (
            isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Call)
            and get_func_name(node.func.value.func) == "super"
        ):
            return
        frame = enclosing(node, FRAME_NODES)
        if not isinstance(frame, FUNCTION_NODES) or not isinstance(enclosing(frame, FRAME_NODES), ast.ClassDef):
            return
        called, defined = node.func.attr, frame.name
        if called != defined and "queue" not in defined and "cache" not in defined:
            self.add_diagnostic("ODO056", f"`super().{called}` mismatch but defined method is `{defined}`", node)


class MiscChecker(BaseChecker):
    """except-pass, no-raise-unlink, test-folder-imported, use-vim-comment."""

    def visit_Module(self, node: ast.Module):
        try:
            tokens = list(tokenize.generate_tokens(io.StringIO(self.source_code).readline))
        except (tokenize.TokenError, SyntaxError):
            tokens = []
        for token in tokens:
            if token.type == tokenize.COMMENT and token.string.strip("# ").lower().startswith("vim:"):
                location = ast.Constant(value=None, lineno=token.start[0], col_offset=token.start[1])
                self.add_diagnostic("ODO060", "Use of vim comment", location)
        self.generic_visit(node)

    def visit_Try(self, node: ast.Try):
        for handler in node.handlers:
            if not handler.name and len(handler.body) == 1 and isinstance(handler.body[0], ast.Pass):
                self.add_diagnostic(
                    "ODO048",
                    "pass into block except. If you really need to use the pass consider logging that exception",
                    handler,
                )
        self.generic_visit(node)

    def visit_Raise(self, node: ast.Raise):
        function = enclosing(node, FUNCTION_NODES)
        cls = getattr(function, "parent", None)
        if (
            function is not None
            and function.name == "unlink"
            and isinstance(cls, ast.ClassDef)
            and {"_name", "_inherit"} & set(class_attribute_names(cls))
        ):
            self.add_diagnostic(
                "ODO047",
                "No exceptions should be raised inside unlink() functions. Use @api.ondelete instead",
                node,
                DiagnosticLevel.ERROR,
            )
        self.generic_visit(node)

    def visit_Import(self, node: ast.Import):
        self._check_test_folder(node, [alias.name.split(".")[0] for alias in node.names])

    def visit_ImportFrom(self, node: ast.ImportFrom):
        # from .tests import test_file / from . import tests
        packages = node.module.split(".")[:1] if node.module else [alias.name for alias in node.names]
        self._check_test_folder(node, packages)

    def _check_test_folder(self, node: ast.AST, packages: list[str]):
        path = Path(self.filename)
        if path.name == "__init__.py" and isinstance(node.parent, ast.Module) and "tests" in packages:
            self.add_diagnostic(
                "ODO057",
                f"Test folder imported in module {path.resolve().parent.name}",
                node,
                DiagnosticLevel.ERROR,
            )


#: ORM methods that hit the database once per call (ODO082).
#: browse() is left out: it does not query by itself.
ORM_LOOP_METHODS = ("create", "search", "search_count", "search_read", "_read_group", "read_group")

#: Recordset methods that only change the environment, looked through by ODO082.
ENV_WRAPPERS = ("sudo", "with_context", "with_company", "with_user", "with_env")


def strip_env_wrappers(node: ast.AST) -> ast.AST:
    """self.env['x'].sudo().with_context(a=1) -> self.env['x']."""
    while isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ENV_WRAPPERS:
        node = node.func.value
    return node


def is_env_subscript(node: ast.AST) -> bool:
    """self.env['x'], env['x'], request.env['x']."""
    return isinstance(node, ast.Subscript) and get_dotted_name(node.value).split(".")[-1] == "env"


#: Field types whose name should end in `_id` / `_ids`.
RELATIONAL_SUFFIXES = {"Many2one": "_id", "One2many": "_ids", "Many2many": "_ids"}

#: models.X declarations that are only picked up on `_`-prefixed attributes.
MODEL_DECLARATIONS = ("Constraint", "Index", "UniqueIndex")


def is_markup_call(node: ast.Call) -> bool:
    return get_func_name(node.func) == "Markup"


def is_unsafe_string_build(node: ast.AST) -> bool:
    """f-string, '...' % x or '...' + x: formatting happens before Markup escapes."""
    if isinstance(node, ast.JoinedStr):
        return any(isinstance(value, ast.FormattedValue) for value in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Mod, ast.Add)):
        return get_str_value(node.left) is not None or get_str_value(node.right) is not None
    return False


class GuidelinesChecker(BaseChecker):
    """Checks from the Odoo coding guidelines and security notes (odoo/odoo skills/)."""

    def visit_Module(self, node: ast.Module):
        self.imports = collect_imports(node)
        self._check_test_file_imported(node)
        self.generic_visit(node)

    # --- calls -------------------------------------------------------------

    def visit_Call(self, node: ast.Call):
        if is_markup_call(node) and node.args and is_unsafe_string_build(node.args[0]):
            self.add_diagnostic(
                "ODO067",
                "Markup() built with an f-string, % or +: the values are inserted before escaping (XSS). "
                'Use Markup("<p>{x}</p>").format(x=value) or Markup("<p>%s</p>") % value.',
                node,
                DiagnosticLevel.ERROR,
            )
        if get_func_name(node.func) in TRANSLATION_METHODS:
            for argument in [*node.args[1:], *(kw.value for kw in node.keywords)]:
                if (
                    isinstance(argument, ast.Call)
                    and isinstance(argument.func, ast.Attribute)
                    and argument.func.attr == "join"
                    and get_str_value(argument.func.value) is not None
                ):
                    self.add_diagnostic(
                        "ODO076",
                        'Pass the list itself to _(): it is formatted per language ("a, b and c"), '
                        "a manual join is not",
                        argument,
                    )
        if get_func_name(node.func) == "tagged":
            tags = {get_str_value(arg) for arg in node.args}
            if {"at_install", "post_install"} <= tags:
                self.add_diagnostic(
                    "ODO077",
                    "Test tagged both at_install and post_install runs twice. "
                    "Keep the default post_install, or use ('at_install', '-post_install')",
                    node,
                )
        if get_func_name(node.func) == "route":
            self._check_route_bearer(node)
            self._check_route_csrf(node)
        self.generic_visit(node)

    def _check_route_csrf(self, node: ast.Call):
        keywords = {kw.arg: kw.value for kw in node.keywords if kw.arg}
        if get_constant(keywords.get("csrf")) is not False:
            return
        if get_str_value(keywords.get("type", ast.Constant(value="http"))) != "http":
            return
        methods = keywords.get("methods")
        allowed = {(get_str_value(elt) or "").upper() for elt in getattr(methods, "elts", [])}
        # Odoo never checks CSRF on GET/HEAD/OPTIONS/TRACE: csrf=False only matters
        # for the other methods. A GET-only route is fine, a POST-only one is a webhook.
        safe = {"GET", "HEAD", "OPTIONS", "TRACE"}
        if methods is None or not allowed or (allowed & safe and allowed - safe):
            self.add_diagnostic(
                "ODO083",
                "csrf=False on an http route that accepts GET and POST: a cross-site form can POST to it "
                "without a token. Restrict it with methods=['POST'] (webhooks) or keep CSRF on.",
                node,
                DiagnosticLevel.ERROR,
            )

    # --- ORM calls in loops ------------------------------------------------------

    def visit_For(self, node: ast.For):
        if not self._is_test_file():
            for child in node.body:
                self._check_loop_calls(child)
        self.generic_visit(node)

    visit_AsyncFor = visit_For  # noqa: N815 - ast.NodeVisitor naming

    def visit_ListComp(self, node: ast.AST):
        if not self._is_test_file():
            elements = [node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]
            for element in elements:
                self._check_loop_calls(element)
        self.generic_visit(node)

    visit_SetComp = visit_GeneratorExp = visit_DictComp = visit_ListComp  # noqa: N815

    def _is_test_file(self) -> bool:
        return "tests" in Path(self.filename).resolve().parts

    def _check_loop_calls(self, root: ast.AST):
        # nested loops visit the same call twice
        reported = self.__dict__.setdefault("_orm_loop_reported", set())
        nodes = [root, *walk_own_scope(root)]
        for call in nodes:
            if not (
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Attribute)
                and call.func.attr in ORM_LOOP_METHODS
                and (self.filename, call.lineno, call.col_offset) not in reported
                and self._is_model_receiver(call.func.value, call)
            ):
                continue
            reported.add((self.filename, call.lineno, call.col_offset))
            self.add_diagnostic(
                "ODO082",
                f"ORM call `{call.func.attr}` in a loop runs one query per iteration. "
                "Batch it: one call for the whole collection (create(vals_list), a single search, _read_group).",
                call,
            )

    def _is_model_receiver(self, node: ast.AST, call: ast.AST) -> bool:
        """self.env['x'], a variable assigned from it, or self in a model class (through sudo()/with_*())."""
        node = strip_env_wrappers(node)
        if is_env_subscript(node):
            return True
        if not isinstance(node, ast.Name):
            return False
        function = enclosing(call, FUNCTION_NODES)
        if node.id == "self":
            cls = getattr(function, "parent", None)
            return isinstance(cls, ast.ClassDef) and odoo_model_base(cls, self.imports) is not None
        return function is not None and any(
            isinstance(stmt, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == node.id for t in stmt.targets)
            and is_env_subscript(strip_env_wrappers(stmt.value))
            for stmt in walk_own_scope(function)
        )

    def _check_route_bearer(self, node: ast.Call):
        keywords = {kw.arg: kw.value for kw in node.keywords if kw.arg}
        is_bearer = get_str_value(keywords.get("auth", ast.Constant(value=None))) == "bearer"
        if is_bearer and "bearer_scope" not in keywords and odoo_version_at_least(self.config, (20, 0)):
            self.add_diagnostic("ODO080", "auth='bearer' routes require bearer_scope", node, DiagnosticLevel.ERROR)
        elif "bearer_scope" in keywords and not is_bearer:
            self.add_diagnostic("ODO080", "bearer_scope is only valid with auth='bearer'", node, DiagnosticLevel.ERROR)

    # --- imports -------------------------------------------------------------

    def visit_ImportFrom(self, node: ast.ImportFrom):
        if node.module == "odoo.http" and any(alias.name == "request" for alias in node.names):
            self._check_request_in_models(node)

    def visit_Attribute(self, node: ast.Attribute):
        if (
            node.attr == "request"
            and isinstance(node.value, ast.Name)
            and self.imports.get(node.value.id) in ("odoo.http", "openerp.http")
        ):
            self._check_request_in_models(node)
        self.generic_visit(node)

    def _check_request_in_models(self, node: ast.AST):
        path = Path(self.filename).resolve()
        # ir.http is the request dispatcher: request is always there
        if path.parent.name == "models" and path.name != "ir_http.py":
            self.add_diagnostic(
                "ODO081",
                "Don't use odoo.http.request in models: it is absent in crons, RPC, tests and the shell. "
                "Pass what the model needs from the controller.",
                node,
            )

    # --- classes ---------------------------------------------------------------

    def visit_ClassDef(self, node: ast.ClassDef):
        model_base = odoo_model_base(node, self.imports)
        if model_base is not None:
            self._check_model(node, get_func_name(model_base))
        self.generic_visit(node)

    def _check_model(self, node: ast.ClassDef, model_type: str):
        methods = {stmt.name: stmt for stmt in node.body if isinstance(stmt, FUNCTION_NODES)}
        inverses: dict[str, list[str]] = {}
        for stmt in node.body:
            if not isinstance(stmt, ast.Assign) or not isinstance(stmt.targets[0], ast.Name):
                continue
            name = stmt.targets[0].id
            value = stmt.value
            if name == "_sql_constraints" and odoo_version_at_least(self.config, (19, 0)):
                self.add_diagnostic(
                    "ODO069",
                    "_sql_constraints is deprecated since 19.0 (ignored on master). "
                    'Declare `_name_check = models.Constraint("CHECK (...)", "message")` instead.',
                    stmt.targets[0],
                )
            if name == "_log_access" and model_type == "TransientModel" and get_constant(value) is False:
                self.add_diagnostic(
                    "ODO074",
                    "Keep _log_access enabled on a TransientModel: the vacuum cleans records up by write_date",
                    stmt.targets[0],
                )
            if not isinstance(value, ast.Call):
                continue
            dotted = get_dotted_name(value.func)
            if dotted.startswith("models.") and value.func.attr in MODEL_DECLARATIONS and not name.startswith("_"):
                self.add_diagnostic(
                    "ODO070",
                    f"models.{value.func.attr} must be assigned to an attribute starting with `_` "
                    f"(`_{name}`), otherwise it is ignored",
                    stmt.targets[0],
                    DiagnosticLevel.ERROR,
                )
            if not dotted.startswith("fields."):
                continue
            field_type = value.func.attr
            keywords = {kw.arg: kw.value for kw in value.keywords if kw.arg}
            if name in methods:
                self.add_diagnostic(
                    "ODO071",
                    f'Field "{name}" and method "{name}" share a name: one overrides the other',
                    stmt.targets[0],
                    DiagnosticLevel.ERROR,
                )
            if field_type == "Boolean" and get_constant(keywords.get("index")) is True:
                self.add_diagnostic(
                    "ODO073",
                    "index=True on a Boolean field: a low-cardinality index wastes space and slows every write",
                    keywords["index"],
                )
            suffix = RELATIONAL_SUFFIXES.get(field_type)
            if suffix and not name.endswith(suffix):
                self.add_diagnostic(
                    "ODO075",
                    f'{field_type} field "{name}" should end with "{suffix}"',
                    stmt.targets[0],
                    DiagnosticLevel.CONVENTION,
                )
            inverse = get_str_value(keywords.get("inverse", ast.Constant(value=None)))
            if inverse:
                inverses.setdefault(inverse, []).append(name)
                if len(inverses[inverse]) == 2:
                    self.add_diagnostic(
                        "ODO072",
                        f'Inverse method "{inverse}" shared by fields {", ".join(inverses[inverse])}: '
                        "while it runs the sibling fields read as False",
                        stmt.targets[0],
                    )
        create = methods.get("create")
        if create is not None and odoo_version_at_least(self.config, (12, 0)):
            decorators = {get_func_name(decorator) for decorator in create.decorator_list}
            if "model_create_multi" not in decorators:
                self.add_diagnostic(
                    "ODO068",
                    "Decorate create() with @api.model_create_multi and accept a list of vals",
                    create,
                )

    # --- tests -------------------------------------------------------------------

    def _check_test_file_imported(self, node: ast.Module):
        path = Path(self.filename).resolve()
        if path.parent.name != "tests" or not path.name.startswith("test_") or path.suffix != ".py":
            return
        init = path.parent / "__init__.py"
        try:
            init_tree = ast.parse(init.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, UnicodeDecodeError):
            init_tree = ast.Module(body=[], type_ignores=[])
        imported = set()
        for stmt in ast.walk(init_tree):
            if isinstance(stmt, ast.ImportFrom):
                if stmt.module:
                    imported.add(stmt.module.split(".")[0])  # from .test_x import ...
                else:
                    imported.update(alias.name for alias in stmt.names)  # from . import test_x
        if path.stem not in imported:
            location = ast.Constant(value=None, lineno=1, col_offset=0)
            self.add_diagnostic(
                "ODO078",
                f"{path.name} is not imported from tests/__init__.py: its tests never run",
                location,
            )


def get_constant(node: Optional[ast.AST]) -> Any:
    """Value of a Constant node, None otherwise."""
    return node.value if isinstance(node, ast.Constant) else None

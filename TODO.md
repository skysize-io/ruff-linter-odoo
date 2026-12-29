# ruff-linter-odoo — Work Plan

State as of 2026-07-14: 35 of ~63 upstream pylint-odoo rules implemented, per-rule
counts pinned against `testing/resources/test_repo` (validated against upstream's
reference numbers from commit `0a98430`), `# noqa` support in, metadata fixed,
stale branches deleted. `ruff check`, `ruff format --check` and all 51 tests pass.

The original v1-usable checklist is DONE except the PyPI registration (manual step):

1. [x] Metadata correct, stale branches gone (items 1, 3)
2. [x] Tests assert real counts, one focused test per rule (item 2)
3. [x] 4a (manifest checks) + the translation family from 4b ported
4. [x] `# noqa` support
5. [x] Dogfood against webapp-odoo custom modules — 23 justified findings, no
       false-positive storm, no crashes (see "Dogfood notes" below)

---

## 1. Fix package metadata — DONE 2026-07-14

- [x] `authors` → Skysize
- [x] `[project.urls]` → github.com/skysize-io/ruff-linter-odoo (also formatters.py SARIF URL)
- [x] License: AGPL-3.0-or-later confirmed (upstream pylint-odoo is AGPLv3+, this is a
      derived work). The LICENSE file was wrongly MIT (GitHub repo template) — replaced
      with the full AGPL text; attribution note added to the README Credits/License.
- [x] Remaining OCA references removed (the odoo-community.org CONTRIBUTING links in
      rule messages are intentional — they match upstream message text)
- [x] Bonus: requires-python >= 3.9 (ast.unparse), stale `src/pylint_odoo` pycache and
      broken pbr `ChangeLog` removed, README CONTRIBUTING.md dead link fixed

## 2. Make the test suite honest — DONE 2026-07-14

- [x] Real per-rule counts pinned in `tests/test_main.py` `EXPECTED_DIAGNOSTICS`
      (assertDictEqual, not assertIn). Counts cross-checked against upstream commit
      `0a98430` EXPECTED_ERRORS; all match except three documented divergences:
      * OCA008/027/028/029/030/031/032 also cover `_lt()` (upstream skips it due to a
        pylint-internals artifact; lazily-translated strings have the same bugs)
      * OCA009 defaults to 4 required manifest keys (upstream: license only)
      * OCA013 has no default required author (upstream: OCA) — opt-in via config
- [x] One focused positive + negative test per rule (PythonRulesTest, ManifestRulesTest)
- [x] OCA008 naming aligned: OCA008 is now genuinely translation-not-lazy
      (`_('%s' % x)` and `_('%s') % x`); f-strings moved to OCA028
      (translation-fstring-interpolation)

## 3. Repo housekeeping — DONE 2026-07-14 (except manual PyPI step)

- [x] Three stale `claude/*` remote branches deleted (verified all commits
      patch-identical to main via `git cherry` first)
- [x] Version dropped to 0.5.0 (35/63 rules)
- [ ] **Manual step**: register github.com/skysize-io/ruff-linter-odoo as a trusted
      publisher on PyPI before tagging a release. Name `ruff-linter-odoo` was still
      free on both pypi.org and test.pypi.org as of 2026-07-14.

## 4. Port the remaining rules

35 rules implemented: OCA001–OCA035. Mapping table lives in README.md
("Available Checks"). 4c decision (2026-07-14): codes stay sequential; upstream ids
are only unique with their letter prefix (C8101 ≠ E8101), so mirroring the numbers
would be ambiguous. Migration mapping is documented in the README table.

Reference implementation for everything below: `git show 0a98430:src/pylint_odoo/checkers/odoo_addons.py`
(plus `custom_logging.py`, `vim_comment.py`). Port into
`src/ruff_linter_odoo/checkers/odoo_checkers.py`; register the code, add a README table
row + upstream mapping, pin the count in EXPECTED_DIAGNOSTICS, and add focused tests.

### 4a. Manifest checks — DONE 2026-07-14
- [x] manifest-deprecated-key (C8103) → OCA015
- [x] manifest-maintainers-list (E8104) → OCA016
- [x] manifest-data-duplicated (W8125) → OCA017
- [x] manifest-behind-migrations (E8145) → OCA018
- [x] manifest-external-assets (W8162) → OCA019
- [x] missing-readme (C8112) → OCA020
- [x] website-manifest-key-not-valid-uri (W8114) → OCA021
- [x] resource-not-exist (F8101) → OCA022
- [x] category-allowed / category-allowed-app (C8114/C8117) and the other `-app` variants
      (manifest-required-key-app C8119, missing-odoo-file C8115/C8118) → ODO062-ODO066
      (2026-12-29), plus manifest-superfluous-key (C8116) → ODO061

### 4b. Python AST checks (remaining)
- [x] translation family — DONE 2026-07-14: translation-required (C8107) → OCA023
      (raise + message_post), translation-contains-variable (W8115) → OCA024,
      translation-positional-used (W8120) → OCA025, translation-field (W8103) → OCA026,
      translation-format-interpolation (W8302) → OCA027,
      translation-fstring-interpolation (W8303) → OCA028,
      translation-format-truncated (E8301) → OCA029,
      translation-too-few/many-args (E8306/E8305) → OCA030/OCA031,
      translation-unsupported-format (E8300) → OCA032,
      prefer-env-translation (W8161) → OCA033 (gated to Odoo >= 18)
- [x] method-inverse (C8110) → OCA034, method-search (C8109) → OCA035 (2026-07-14,
      same shape as method-compute which was also reworked to upstream kwarg semantics)
- [x] Bonus fidelity fixes while porting (2026-07-14): sql-injection is now the full
      upstream port (cursor chains, +/%/format/f-string, variable assignment tracking,
      psycopg2.sql + self._table exemptions — 21/21 fixture parity); invalid-commit
      covers self._cr/self.cr/self.env.cr; method-required-super uses the full
      10-method list; odoo-addons-relative-import resolves the real module name by
      walking up to the manifest (+ Import form, migrations/tests exemptions)

- [x] Port completed 2026-12-29: every remaining non-OCA rule is in, ODO039-ODO066
      (mapping in the README table). Per-rule counts pinned against the fixtures; all
      match upstream except where a fixture line carries a `# pylint: disable` comment
      (ODO046, ODO053, ODO058, see item 5), ODO058 reporting per extra class instead of
      per group, and ODO064 counting `license` (not a required key here).
      The app-store rules (category-allowed-app, manifest-required-key-app,
      missing-odoo-file-app) were ported too: they only fire on manifests with a `price`.
      Not ported: development-status-allowed (C8111), OCA-only like the removed rules.

Note: upstream also relied on pylint built-ins for some checks; anything not in the
list above that we care about (e.g. eval-used) is ruff's own job — the README now
documents that ruff-linter-odoo runs *alongside* plain ruff, not instead of it.

### 4c. Code numbering — DECIDED 2026-07-14
Sequential OCA0xx, mapping documented in the README (see rationale above and in the
odoo_checkers.py module docstring).

## 4d. Rules from Odoo's official AI skills (odoo/odoo 20.0 `skills/`) — 2026-12-29

Precise, low-noise checks taken from odoo-guidelines / odoo-security:
- [x] ODO002 also covers `cr.rollback()`
- [x] ODO067 `Markup()` built from an f-string, `%` or `+` (XSS: formats before escaping)
- [x] ODO068 `create` override without `@api.model_create_multi` (Odoo >= 12)
- [x] ODO069 `_sql_constraints` (ignored since 19.0, use `models.Constraint`)
- [x] ODO070 `models.Constraint/Index/UniqueIndex` attribute without a leading `_`
- [x] ODO071 field and method sharing a name
- [x] ODO072 one `inverse` method shared by several fields
- [x] ODO073 `index=True` on a Boolean field
- [x] ODO074 `_log_access = False` on a TransientModel
- [x] ODO075 Many2one not `_id`, One2many/Many2many not `_ids`
- [x] ODO076 `", ".join(...)` passed to `_()` (pass the list, it is formatted per language)
- [x] ODO077 `@tagged` with both `at_install` and `post_install` (class runs twice)
- [x] ODO078 `tests/test_*.py` not imported from `tests/__init__.py` (silently skipped)
- [x] ODO079 `base` listed in manifest `depends`
- [x] ODO080 `auth='bearer'` without `bearer_scope` (Odoo >= 20), `bearer_scope` without bearer auth
- [x] ODO081 `odoo.http.request` used in a `models/` file

- [x] ODO082 ORM call on a model in a `for` loop / comprehension. Only `self.env[...]`,
      a variable assigned from it, or `self` in a model; sudo()/with_*() looked through.
      `while` loops (bounded batches), `browse` (no query by itself) and tests/ skipped.
- [x] ODO083 `csrf=False` on an http route accepting GET and POST. Odoo never checks
      CSRF on GET/HEAD/OPTIONS/TRACE, so GET-only and POST-only (webhook) routes pass.

Judged not worth it (2026-12-29, no hits in webapp-odoo or too noisy):
`.search().filtered()`, hand-built `'|'`/`'&'` domains, builtin `open()`,
`.sudo().write(post)` in controllers, `==` on tokens, Monetary without currency
(the ORM already raises). XML rules (t-raw, t-esc, csrf_token in forms, ir.access
grants) are worth it but need an XML pass: separate project.

## 5. Feature gaps (nice-to-have, after rules)

- [x] `# noqa` support — ruff-style, tokenizer-based (comments only, not string
      literals): bare `# noqa` and `# noqa: OCA001, OCA002` (2026-07-14)
- [ ] Respect `# pylint: disable=<symbol>` comments for the ported rules — webapp-odoo
      already carries these (e.g. paas/controllers/auth.py:12); honoring them would
      make migration from pylint-odoo seamless
- [ ] Per-directory/per-file `disable` in config (config.py exists, verify granularity)
- [ ] `--output-format json` — verified wired into the CLI (`--format json|sarif|github`)
- [ ] Autofix for the mechanical rules (odoo-exception-warning, translation-not-lazy)
      — only after the rule set stabilizes

## Dogfood notes (webapp-odoo, 2026-07-14)

`ruff-linter-odoo check paas/ website_skysize/ --no-config` → 23 findings, all justified:
- 14× OCA004 (odoo.addons.paas absolute self-imports — real style issue; one site
  already carries a pylint-disable comment for it, see item 5)
- 8× OCA002 (cr.commit() in message_queue.py / res_partner.py / resources_history.py —
  deliberate per-message commits in the billing queue lanes; suppress with
  `# noqa: OCA002` if desired)
- 2× OCA023 (ValidationError with machine-readable error-code strings in auth.py —
  arguably fine untranslated)

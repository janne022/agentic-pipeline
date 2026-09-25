"""G0 V0 tier: the four static UI rules `frontend-ux` promises.

Scope honesty (D-A6): every rule sees only the ADDED lines of a CHANGED
`.ts/.tsx/.js/.jsx/.mjs/.cjs` file. A control or a list view that predates the
diff is invisible; nothing here claims whole-repo analysis. Severity is
WARNING (D-A2) so these heuristics cannot break CI on first contact.
"""

import json

from hermes_pipeline.g0 import g0_scan
from hermes_pipeline.runner import run_checks
from test_g0_diff import make_diff


def ui_diff(added, path="web/src/RecipeForm.tsx", removed=()):
    return make_diff([(path, list(added), list(removed))])


def findings(result, rule):
    return [v for v in result.violations + result.warnings if v.rule == rule]


def nine_controls(prefix="<form onSubmit={save}>", suffix="</form>"):
    body = [f'<input name="f{i}" />' for i in range(9)]
    return [prefix, *body, suffix]


class TestUiFieldCount:
    def test_nine_controls_in_one_form_warn(self):
        res = g0_scan(ui_diff(nine_controls()), stacks=["node"])
        hits = findings(res, "ui-field-count")
        assert len(hits) == 1
        hit = hits[0]
        assert hit.gate == "g0"
        assert hit.path == "web/src/RecipeForm.tsx"
        assert hit.line == 1  # the region's opening line
        assert "9" in hit.evidence and "8" in hit.evidence

    def test_exactly_eight_controls_is_not_a_warning(self):
        body = [f'<input name="f{i}" />' for i in range(8)]
        res = g0_scan(ui_diff(["<form>", *body, "</form>"]), stacks=["node"])
        assert not findings(res, "ui-field-count")

    def test_each_region_is_counted_separately(self):
        added = ["<form>"]
        added += [f'<input name="a{i}" />' for i in range(5)]
        added += ["</form>", "<form>"]
        added += [f'<input name="b{i}" />' for i in range(5)]
        added += ["</form>"]
        res = g0_scan(ui_diff(added), stacks=["node"])
        assert not findings(res, "ui-field-count")

    def test_dialog_role_is_a_form_like_region(self):
        res = g0_scan(
            ui_diff(nine_controls(prefix='<div role="dialog">', suffix="</div>")),
            stacks=["node"],
        )
        assert findings(res, "ui-field-count")

    def test_named_dialog_component_is_a_form_like_region(self):
        res = g0_scan(
            ui_diff(nine_controls(prefix="<ConfirmDialog>", suffix="</ConfirmDialog>")),
            stacks=["node"],
        )
        assert findings(res, "ui-field-count")

    def test_select_and_textarea_count(self):
        body = ['<input />'] * 3 + ['<select />'] * 3 + ["<textarea />"] * 3
        res = g0_scan(ui_diff(["<form>", *body, "</form>"]), stacks=["node"])
        hits = findings(res, "ui-field-count")
        assert len(hits) == 1 and "9" in hits[0].evidence

    def test_pragma_with_reference_suppresses(self):
        added = nine_controls()
        added[0] += "  {/* g0:allow:ui-field-count t_2bd01f66 */}"
        res = g0_scan(ui_diff(added), stacks=["node"])
        assert not findings(res, "ui-field-count")
        assert any("ui-field-count" in n for n in res.notes)

    def test_pragma_without_reference_is_still_pragma_no_reference(self):
        added = nine_controls()
        added[0] += "  {/* g0:allow:ui-field-count */}"
        res = g0_scan(ui_diff(added), stacks=["node"])
        assert any(r.rule == "pragma-no-reference" for r in res.violations)

    def test_python_file_is_never_scanned(self):
        diff = make_diff([("src/form.py", ["x = 1"] * 9, [])])
        assert not findings(g0_scan(diff, stacks=["python"]), "ui-field-count")


class TestUiNativeConfirm:
    def test_window_confirm_warns(self):
        res = g0_scan(
            ui_diff(["if (!window.confirm('Delete?')) return;"], path="web/a.tsx"),
            stacks=["node"],
        )
        assert findings(res, "ui-native-confirm")

    def test_bare_alert_warns(self):
        res = g0_scan(ui_diff(["alert('saved');"], path="web/a.tsx"), stacks=["node"])
        assert findings(res, "ui-native-confirm")

    def test_qualified_alert_is_out_of_scope(self):
        """`window.alert(` is documented as a deliberate miss: the rule covers
        the bare global call exactly as the skill lists it."""
        res = g0_scan(
            ui_diff(["window.alert('saved');"], path="web/a.tsx"), stacks=["node"]
        )
        assert not findings(res, "ui-native-confirm")

    def test_shadowed_confirm_helper_is_not_flagged(self):
        res = g0_scan(
            ui_diff(["const confirm = useConfirm();", "confirm();"], path="web/a.tsx"),
            stacks=["node"],
        )
        assert not findings(res, "ui-native-confirm")

    def test_comment_line_is_not_flagged(self):
        res = g0_scan(
            ui_diff(["// never call window.confirm( in product UI"], path="web/a.tsx"),
            stacks=["node"],
        )
        assert not findings(res, "ui-native-confirm")

    def test_pragma_with_reference_suppresses(self):
        res = g0_scan(
            ui_diff(
                [
                    "if (!window.confirm('Delete?')) return;"
                    "  // g0:allow:ui-native-confirm t_1"
                ],
                path="web/a.tsx",
            ),
            stacks=["node"],
        )
        assert not findings(res, "ui-native-confirm")

    def test_markdown_file_is_never_scanned(self):
        diff = make_diff([("docs/a.md", ["window.confirm("], [])])
        assert not findings(g0_scan(diff, stacks=[]), "ui-native-confirm")


class TestUiIconButtonNoLabel:
    def test_icon_only_button_warns(self):
        res = g0_scan(
            ui_diff(
                [
                    "<button type=\"button\" onClick={remove}>",
                    "  <TrashIcon className=\"size-4\" />",
                    "</button>",
                ]
            ),
            stacks=["node"],
        )
        hits = findings(res, "ui-icon-button-no-label")
        assert len(hits) == 1 and hits[0].line == 1

    def test_single_line_icon_only_button_warns(self):
        res = g0_scan(
            ui_diff(["<button onClick={x}><TrashIcon /></button>"]), stacks=["node"]
        )
        assert findings(res, "ui-icon-button-no-label")

    def test_aria_label_silences(self):
        res = g0_scan(
            ui_diff(
                [
                    '<button type="button" aria-label="Delete recipe" onClick={remove}>',
                    "  <TrashIcon />",
                    "</button>",
                ]
            ),
            stacks=["node"],
        )
        assert not findings(res, "ui-icon-button-no-label")

    def test_aria_labelledby_silences(self):
        res = g0_scan(
            ui_diff(
                [
                    '<button type="button" aria-labelledby="del-label" onClick={x}>',
                    "  <TrashIcon />",
                    "</button>",
                ]
            ),
            stacks=["node"],
        )
        assert not findings(res, "ui-icon-button-no-label")

    def test_sr_only_text_silences(self):
        res = g0_scan(
            ui_diff(
                [
                    "<button type=\"button\" onClick={remove}>",
                    '  <TrashIcon />',
                    '  <span className="sr-only">Delete recipe</span>',
                    "</button>",
                ]
            ),
            stacks=["node"],
        )
        assert not findings(res, "ui-icon-button-no-label")

    def test_visible_text_child_silences(self):
        res = g0_scan(
            ui_diff(
                [
                    "<button type=\"button\" onClick={x}>",
                    "  <TrashIcon /> Save",
                    "</button>",
                ]
            ),
            stacks=["node"],
        )
        assert not findings(res, "ui-icon-button-no-label")

    def test_icon_plus_conditional_child_is_ambiguous_and_silent(self):
        res = g0_scan(
            ui_diff(
                [
                    "<button type=\"button\" onClick={x}>",
                    "  <TrashIcon />",
                    "  {done ? <CheckIcon /> : null}",
                    "</button>",
                ]
            ),
            stacks=["node"],
        )
        assert not findings(res, "ui-icon-button-no-label")

    def test_non_icon_component_name_is_a_documented_miss(self):
        res = g0_scan(
            ui_diff(
                [
                    "<button type=\"button\" onClick={x}>",
                    "  <Trash2 />",
                    "</button>",
                ]
            ),
            stacks=["node"],
        )
        assert not findings(res, "ui-icon-button-no-label")

    def test_pragma_with_reference_suppresses(self):
        res = g0_scan(
            ui_diff(
                [
                    '<button type="button" onClick={x}> {/* g0:allow:ui-icon-button-no-label t_1 */}',
                    "  <TrashIcon />",
                    "</button>",
                ]
            ),
            stacks=["node"],
        )
        assert not findings(res, "ui-icon-button-no-label")
        assert any("ui-icon-button-no-label" in n for n in res.notes)


class TestUiListNoEmptyState:
    def test_mapped_list_without_empty_state_warns(self):
        res = g0_scan(
            ui_diff(
                [
                    "export function RecipeList({ recipes }) {",
                    "  return <ul>{recipes.map((r) => <li>{r.title}</li>)}</ul>;",
                    "}",
                ]
            ),
            stacks=["node"],
        )
        hits = findings(res, "ui-list-no-empty-state")
        assert len(hits) == 1 and hits[0].line == 2

    def test_named_list_component_without_empty_state_warns(self):
        res = g0_scan(
            ui_diff(
                [
                    "export function ShoppingList({ items }) {",
                    "  return <ul>{items.map(renderItem)}</ul>;",
                    "}",
                ]
            ),
            stacks=["node"],
        )
        assert findings(res, "ui-list-no-empty-state")

    def test_length_check_silences(self):
        res = g0_scan(
            ui_diff(
                [
                    "export function RecipeList({ recipes }) {",
                    "  if (recipes.length === 0) return <EmptyState />;",
                    "  return <ul>{recipes.map((r) => <li>{r.title}</li>)}</ul>;",
                    "}",
                ]
            ),
            stacks=["node"],
        )
        assert not findings(res, "ui-list-no-empty-state")

    def test_empty_component_reference_silences(self):
        res = g0_scan(
            ui_diff(
                [
                    "export function RecipeList({ recipes }) {",
                    "  return recipes.length ? <ul>{recipes.map(renderItem)}</ul> :",
                    "    <EmptyRecipeList onAdd={openAdd} />;",
                    "}",
                ]
            ),
            stacks=["node"],
        )
        assert not findings(res, "ui-list-no-empty-state")

    def test_plain_array_map_without_jsx_is_not_a_list_view(self):
        res = g0_scan(
            ui_diff(["const titles = recipes.map((r) => r.title);"], path="web/a.ts"),
            stacks=["node"],
        )
        assert not findings(res, "ui-list-no-empty-state")

    def test_file_without_list_render_is_silent(self):
        res = g0_scan(ui_diff(["export const label = 'Pasta';"]), stacks=["node"])
        assert not findings(res, "ui-list-no-empty-state")

    def test_pragma_with_reference_suppresses(self):
        res = g0_scan(
            ui_diff(
                [
                    "export function RecipeList({ recipes }) {",
                    "  return <ul>{recipes.map((r) => <li>{r.title}</li>)}</ul>;"
                    " // g0:allow:ui-list-no-empty-state t_1",
                    "}",
                ]
            ),
            stacks=["node"],
        )
        assert not findings(res, "ui-list-no-empty-state")
        assert any("ui-list-no-empty-state" in n for n in res.notes)


PROBE_TSX = [
    "export function RecipeEditor({ recipe, onDelete }) {",
    '  return <form role="dialog">',
    '    <input name="title" />',
    '    <input name="qty" />',
    '    <input name="unit" />',
    '    <input name="note" />',
    '    <select name="aisle" />',
    '    <select name="shelf" />',
    '    <textarea name="body" />',
    '    <input name="price" />',
    '    <input name="store" />',
    "    <button type=\"button\" onClick={onDelete}>",
    "      <TrashIcon />",
    "    </button>",
    "    <button type=\"button\" onClick={ask}>",
    "      {window.confirm('Delete this recipe?') ? onDelete() : null}",
    "    </button>",
    "  </form>;",
    "}",
    "",
    "export function RecipeList({ recipes }) {",
    "  return <ul>{recipes.map((r) => <li>{r.title}</li>)}</ul>;",
    "}",
]


class TestWarningSeverity:
    def test_probe_diff_warns_on_all_four_rules_without_violating(self):
        res = g0_scan(ui_diff(PROBE_TSX), stacks=["node"])
        assert not res.violations
        for rule in (
            "ui-field-count",
            "ui-native-confirm",
            "ui-icon-button-no-label",
            "ui-list-no-empty-state",
        ):
            assert findings(res, rule), rule

    def test_gate_status_is_warn_and_check_exits_zero(self, tmp_path):
        """D-A2: advisory warnings must not turn `hpipe check` red."""
        diff = ui_diff(PROBE_TSX + ["<ul>{recipes.map(renderItem)}</ul>"])
        (tmp_path / ".hermes").mkdir()
        code = run_checks(tmp_path, diff=diff, pr_body=None)
        artifact = json.loads((tmp_path / ".hermes/artifacts/last-check.json").read_text())
        g0 = next(g for g in artifact["gates"] if g["name"] == "g0-laziness")
        assert g0["status"] == "WARN", g0
        assert not g0["violations"]
        assert all(line.startswith("GATE:g0:ui-") for line in g0["warnings"])
        assert code == 0

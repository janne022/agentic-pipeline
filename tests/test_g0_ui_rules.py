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

    def test_controls_after_the_closing_tag_are_not_counted(self):
        """A region's controls are the ones strictly inside it.

        Controls that share the closing line but sit after `</form>` belong to
        whatever comes next; counting them both inflates the number in the
        evidence and can push a compliant form over the threshold.
        """
        added = ["<form>"]
        added += [f'<input name="f{i}" />' for i in range(7)]
        added += ['</form><input name="a" /><input name="b" /><input name="c" />']
        res = g0_scan(ui_diff(added), stacks=["node"])
        assert not findings(res, "ui-field-count")

    def test_one_line_open_and_close_counts_only_what_is_inside(self):
        """`<form></form><input />` holds zero controls, not nine."""
        added = ["<form></form>" + "<input />" * 9]
        res = g0_scan(ui_diff(added), stacks=["node"])
        assert not findings(res, "ui-field-count")

    def test_controls_before_the_closing_tag_on_that_line_are_counted(self):
        added = ["<form>"]
        added += [f'<input name="f{i}" />' for i in range(7)]
        added += ['<input name="a" /><input name="b" /></form>']
        hits = findings(g0_scan(ui_diff(added), stacks=["node"]), "ui-field-count")
        assert len(hits) == 1 and "9 input/select/textarea" in hits[0].evidence

    def test_one_line_region_counts_the_controls_between_the_tags(self):
        added = ["<form>" + "<input />" * 9 + "</form><input />"]
        hits = findings(g0_scan(ui_diff(added), stacks=["node"]), "ui-field-count")
        assert len(hits) == 1 and "9 input/select/textarea" in hits[0].evidence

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
    def test_children_wrapper_named_list_is_silent(self):
        """A `*List`-named component that renders {children} is not a list.

        `StaggerList`-style animation wrappers are the real-world case: the
        name matches `*List`, but nothing is mapped, so there is no collection
        and no empty state to provide.
        """
        res = g0_scan(
            ui_diff(
                [
                    "export function StaggerList({ children, className }: {"
                    " children: ReactNode; className?: string }) {",
                    "  return <div className={className}>{children}</div>",
                    "}",
                ],
                path="web/src/components/animations.tsx",
            ),
            stacks=["node"],
        )
        assert not findings(res, "ui-list-no-empty-state")

    def test_named_list_that_renders_children_over_a_container_is_silent(self):
        res = g0_scan(
            ui_diff(
                [
                    "export function StaggerList({ children }) {",
                    "  return (",
                    "    <ul>",
                    "      {children}",
                    "    </ul>",
                    "  )",
                    "}",
                ]
            ),
            stacks=["node"],
        )
        assert not findings(res, "ui-list-no-empty-state")

    def test_multi_line_map_inside_a_named_list_warns(self):
        """The JSX of a mapped list often sits on the line after `.map(`."""
        res = g0_scan(
            ui_diff(
                [
                    "export function RecipeList({ recipes }) {",
                    "  return (",
                    "    <ul>",
                    "      {recipes.map((r) => (",
                    "        <li key={r.id}>{r.title}</li>",
                    "      ))}",
                    "    </ul>",
                    "  )",
                    "}",
                ]
            ),
            stacks=["node"],
        )
        hits = findings(res, "ui-list-no-empty-state")
        assert len(hits) == 1
        assert hits[0].line == 4  # the `.map(` line, where the render starts

    def test_synthetic_array_receiver_is_silent(self):
        """`Array.from({ length: 4 }).map(…)` renders placeholders, not a list.

        A skeleton row is never empty, so there is no dead end to warn about.
        """
        res = g0_scan(
            ui_diff(
                [
                    "export function MetricsBar({ metrics }) {",
                    "  return (",
                    "    <div className=\"grid\">",
                    "      {Array.from({ length: 4 }).map((_, i) => (",
                    "        <Skeleton key={i} className=\"h-32\" />",
                    "      ))}",
                    "    </div>",
                    "  )",
                    "}",
                ]
            ),
            stacks=["node"],
        )
        assert not findings(res, "ui-list-no-empty-state")

    def test_constant_receiver_is_silent(self):
        res = g0_scan(
            ui_diff(
                [
                    "const OPTIONS = [{ value: 'light' }, { value: 'dark' }];",
                    "export function ThemeToggle() {",
                    "  return (",
                    "    <ToggleGroup>",
                    "      {OPTIONS.map((o) => (",
                    '        <ToggleGroupItem key={o.value} value={o.value}>',
                    "          <Icon />",
                    "        </ToggleGroupItem>",
                    "      ))}",
                    "    </ToggleGroup>",
                    "  )",
                    "}",
                ]
            ),
            stacks=["node"],
        )
        assert not findings(res, "ui-list-no-empty-state")

    def test_ternary_null_empty_path_silences(self):
        """`{counters ? (<dl>…</dl>) : null}` is the idiom the rule must honour."""
        res = g0_scan(
            ui_diff(
                [
                    "export function PipelineView({ counters }) {",
                    "  return (",
                    "    <section>",
                    "      {counters ? (",
                    "        <dl>",
                    "          {counters.map((c) => (",
                    "            <div key={c.label}>{c.value}</div>",
                    "          ))}",
                    "        </dl>",
                    "      ) : null}",
                    "    </section>",
                    "  )",
                    "}",
                ]
            ),
            stacks=["node"],
        )
        assert not findings(res, "ui-list-no-empty-state")

    def test_filtered_collection_still_warns(self):
        """A `.filter(…)` can return nothing — that IS the R6 dead end.

        The "cannot be empty" exclusions must not swallow a real collection.
        """
        res = g0_scan(
            ui_diff(
                [
                    "export function SearchResults({ items, term }) {",
                    "  const rows = items.filter((i) => i.title.includes(term));",
                    "  return (",
                    "    <ul>",
                    "      {rows.map((r) => (",
                    "        <li key={r.id}>{r.title}</li>",
                    "      ))}",
                    "    </ul>",
                    "  )",
                    "}",
                ]
            ),
            stacks=["node"],
        )
        assert findings(res, "ui-list-no-empty-state")

    def test_underscore_prefixed_filtered_collection_still_warns(self):
        """A receiver's spelling must not decide whether R6 applies.

        The doc claims a `.filter(…)` result still fires. An underscore-prefixed
        binding is the same dead end with a different name, so it fires too.
        """
        res = g0_scan(
            ui_diff(
                [
                    "export function SearchResults({ items, term }) {",
                    "  const _rows = items.filter((i) => i.title.includes(term));",
                    "  return <ul>{_rows.map((r) => <li key={r.id}>{r.title}</li>)}</ul>;",
                    "}",
                ]
            ),
            stacks=["node"],
        )
        assert findings(res, "ui-list-no-empty-state")

    def test_underscore_prefixed_constant_stays_quiet(self):
        """`_ROWS` is a module CONSTANT, not a collection a person can empty.

        This is the case the removed blanket `_.map(` clause was standing in
        for; it must stay quiet on its own merits, not by naming convention.

        The binding is a FUNCTION CALL on purpose. A literal like
        `const _ROWS = [1, 2, 3]` is also silenced by `_fixed_binding`, which
        would leave this assertion green even with the CONSTANT check deleted
        — a test that cannot fail proves nothing. Calling `selectRows()` is not
        a provably-non-empty assignment, so the only thing that can keep this
        quiet is the CONSTANT branch itself.
        """
        res = g0_scan(
            ui_diff(
                [
                    "const _ROWS = selectRows();",
                    "export function Grid() {",
                    "  return <ul>{_ROWS.map((n) => <li key={n}>{n}</li>)}</ul>;",
                    "}",
                ]
            ),
            stacks=["node"],
        )
        assert not findings(res, "ui-list-no-empty-state")

    def test_lowercase_call_binding_still_warns(self):
        """The fixture above is quiet because `_ROWS` is CONSTANT, not `_`.

        The same call binding spelled `rows` has no such claim, so the rule
        must fire: without this the pair above would pass under a pattern that
        silenced every receiver regardless of case.
        """
        res = g0_scan(
            ui_diff(
                [
                    "const rows = selectRows();",
                    "export function Grid() {",
                    "  return <ul>{rows.map((n) => <li key={n}>{n}</li>)}</ul>;",
                    "}",
                ]
            ),
            stacks=["node"],
        )
        assert findings(res, "ui-list-no-empty-state")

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

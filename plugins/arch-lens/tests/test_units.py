from __future__ import annotations

import ast
import unittest

from arch_lens.config import PlanConfig, glob_to_regex
from arch_lens.data_model import diff_tables, extract_tables, parse_migration
from arch_lens.plan import parse_changes, parse_flows, same_file
from arch_lens.python_ast import pep758_compat
from arch_lens.sketches import scope_to_host


class Globs(unittest.TestCase):
    def test_double_star_slash_spans_zero_or_more_directories(self):
        pattern = glob_to_regex("backend/**/views.py")
        self.assertTrue(pattern.match("backend/views.py"))
        self.assertTrue(pattern.match("backend/shop/orders/views.py"))
        self.assertFalse(pattern.match("backend/shop/orders/views_old.py"))

    def test_single_star_stays_inside_one_segment(self):
        pattern = glob_to_regex("**/views/*.py")
        self.assertTrue(pattern.match("shop/views/orders.py"))
        self.assertFalse(pattern.match("shop/views/v2/orders.py"))


class Pep758(unittest.TestCase):
    def test_bare_multi_exception_clauses_become_parseable_on_older_interpreters(self):
        source = "try:\n    pass\nexcept ValueError, KeyError:\n    pass\n"
        ast.parse(pep758_compat(source))
        self.assertIn("except (ValueError, KeyError):", pep758_compat(source))


class PlanParsing(unittest.TestCase):
    PLAN = """# X

## Changes by layer

| Layer | Files |
|---|---|
| backend services | `orders/services.py` |
| web | `app/src/button.ts` |

## Public interface

`orders/services.py`

```python
def refund_order(order_id: int) -> Refund: ...
# orders/models.py
class Refund: ...
```
"""

    def test_prefixes_qualify_paths_by_the_layer_column(self):
        files, _ = parse_changes(self.PLAN, PlanConfig(prefixes={"backend": "backend/shop/", "web": "web/"}))
        self.assertEqual(files, {"backend/shop/orders/services.py", "web/app/src/button.ts"})

    def test_a_bare_filename_matches_on_basename_and_a_path_on_segments(self):
        self.assertTrue(same_file("backend/shop/orders/views.py", "orders/views.py"))
        self.assertFalse(same_file("backend/shop/orders/views.py", "serializers/views.py"))
        self.assertTrue(same_file("backend/shop/orders/views.py", "views.py"))
        self.assertFalse(same_file("backend/shop/myorders/views.py", "orders/views.py"))


    def test_a_row_that_deletes_is_not_a_planned_change(self):
        plan = (
            "## Changes by layer\n\n| Layer | Files | Change |\n|---|---|---|\n"
            "| services | `orders/services.py` | new `cancel` |\n| services | `orders/legacy.py` | delete |\n"
        )
        self.assertEqual(parse_changes(plan, PlanConfig()), ({"orders/services.py"}, {"orders/legacy.py"}))


    def test_a_one_line_caption_labels_its_diagram(self):
        diagram = "```mermaid\nsequenceDiagram\n  A->>B: hi\n```\n"
        plan = f"## Flows\n\n{diagram}\n**Cancel an order**\n\n{diagram}"
        self.assertEqual([f["label"] for f in parse_flows(plan)], ["Flows", "Cancel an order"])


class DataModel(unittest.TestCase):
    BEFORE = """
class Row(Base):
    __tablename__ = "rows"
    id: Mapped[int] = mapped_column(primary_key=True)
    note: Mapped[str | None] = mapped_column(String(10))
    old: Mapped[int]
"""

    def changes(self, after: str, **options) -> dict:
        tables = diff_tables(extract_tables(self.BEFORE, "a.py"), extract_tables(after, "b.py"), **options)
        return {c["name"]: c["status"] for t in tables for c in t["columns"]}

    def test_a_model_that_only_moved_is_no_change(self):
        self.assertEqual(self.changes(self.BEFORE), {})

    def test_nullability_and_dropped_columns_are_seen(self):
        after = self.BEFORE.replace("str | None", "str").replace("    old: Mapped[int]\n", "")
        self.assertEqual(self.changes(after), {"id": "same", "note": "changed", "old": "dropped"})

    def test_a_type_written_only_as_an_annotation_is_compared_too(self):
        after = self.BEFORE.replace("old: Mapped[int]", "old: Mapped[str]")
        self.assertEqual(self.changes(after)["old"], "changed")

    def test_a_plan_does_not_drop_what_it_leaves_out(self):
        after = 'class Row(Base):\n    __tablename__ = "rows"\n    extra: Mapped[int]\n'
        self.assertEqual(self.changes(after, partial=True), {"extra": "added"})

    def test_a_migration_that_does_not_parse_is_still_listed(self):
        migration = parse_migration("def upgrade(:", "x/0001.py", "added")
        self.assertEqual((migration["path"], migration["upgrade"]), ("x/0001.py", []))


class Sketches(unittest.TestCase):
    def test_root_rules_are_retargeted_only_inside_style(self):
        svg = '<svg><style>:root[data-theme="dark"] { } :root { }</style><text>:root</text></svg>'
        self.assertEqual(scope_to_host(svg), '<svg><style>:host([data-theme="dark"]) { } :host { }</style><text>:root</text></svg>')


if __name__ == "__main__":
    unittest.main()

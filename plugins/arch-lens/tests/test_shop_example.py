"""End to end over the example shop: a real git repository, the real CLI, the emitted model.

Run with `python3 -m unittest discover tests`. The TypeScript assertions need node and npm
(the example installs TypeScript into its web/ folder); they are skipped without them.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "examples"))

from build_demo import build_shop_repo, run_arch_lens  # noqa: E402

PLAN = "docs/plans/add-refunds.md"
RECONCILE = "python -m shop.commands.reconcile_refunds"


class ShopExample(unittest.TestCase):
    stdout: dict[int, str] = {}

    @classmethod
    def setUpClass(cls):
        cls.scratch = tempfile.TemporaryDirectory()
        cls.repo = build_shop_repo(Path(cls.scratch.name) / "shop")
        cls.typescript_available = (cls.repo / "web" / "node_modules" / "typescript").is_dir()
        cls.built = cls._model("--plan", PLAN)
        cls.plan_only = cls._model("--plan", PLAN, "--plan-only")

    @classmethod
    def tearDownClass(cls):
        cls.scratch.cleanup()

    @classmethod
    def _model(cls, *args: str) -> dict:
        out = Path(cls.scratch.name) / f"model-{len(args)}.json"
        completed = run_arch_lens(cls.repo, *args, "--json", str(out), "--out", str(out.with_suffix(".html")))
        if completed.returncode != 0:
            raise AssertionError(completed.stderr)
        cls.stdout[len(args)] = completed.stdout
        return json.loads(out.read_text())

    def node(self, model: dict, suffix: str) -> dict:
        return next(n for n in model["nodes"] if n["path"].endswith(suffix))

    def edges_between(self, model: dict, source_suffix: str, target_suffix: str) -> list[dict]:
        source, target = self.node(model, source_suffix), self.node(model, target_suffix)
        return [e for e in model["edges"] if e["f"] == source["id"] and e["t"] == target["id"]]

    # ------------------------------------------------------------------ as-built

    def test_the_delta_is_measured_against_the_merge_base(self):
        changed = sorted(n["path"] for n in self.built["nodes"] if n["build"] == "changed")
        expected = [
            "backend/shop/commands/reconcile_refunds.py",
            "backend/shop/orders/models.py",
            "backend/shop/orders/money.py",
            "backend/shop/orders/services.py",
            "backend/shop/orders/views.py",
            "backend/shop/payments/__init__.py",
            "backend/shop/payments/gateway.py",
            "backend/shop/payments/ledger.py",
            "backend/shop/payments/orm.py",
            "backend/shop/payments/services.py",
            "backend/shop/payments/sql_ledger.py",
            "web/api/src/client.ts",
            "web/api/src/payments.ts",
            "web/app/src/refundButton.ts",
        ]
        self.assertEqual(changed, expected)
        self.assertEqual(self.built["base"], "main")

    def test_files_land_in_the_lane_of_the_layer_their_path_matches(self):
        self.assertEqual(self.node(self.built, "orders/views.py")["layer"], "views")
        self.assertEqual(self.node(self.built, "payments/gateway.py")["layer"], "adapters")
        self.assertEqual(self.node(self.built, "orders/money.py")["layer"], "other")
        self.assertEqual(self.node(self.built, "app/src/refundButton.ts")["layer"], "web app")

    def test_only_the_upward_import_is_a_layer_violation(self):
        violations = [e for e in self.built["edges"] if e.get("violation")]
        self.assertEqual(self.built["violations"], 1)
        self.assertEqual(violations, self.edges_between(self.built, "orders/models.py", "orders/services.py"))
        self.assertEqual(violations[0]["label"], "REFUND_WINDOW_DAYS")

    def test_a_layer_without_rank_is_exempt_from_the_check(self):
        enqueue = self.edges_between(self.built, "orders/services.py", "orders/tasks.py")
        self.assertEqual(len(enqueue), 1)
        self.assertNotIn("violation", enqueue[0])

    def test_untouched_modules_the_delta_imports_appear_as_reused(self):
        self.assertEqual(self.node(self.built, "orders/serializers.py")["build"], "reused")
        self.assertFalse(any(n["path"].endswith("core/http.py") for n in self.built["nodes"]))

    def test_a_violation_is_named_on_stdout(self):
        self.assertIn(
            "violation  backend/shop/orders/models.py -> backend/shop/orders/services.py (models -> services): REFUND_WINDOW_DAYS",
            self.stdout[2],
        )

    # ------------------------------------------------------------------ flows

    def test_the_refund_flow_walks_view_service_gateway_database_and_queue(self):
        flow = next(f for f in self.built["flows"] if f["label"] == "POST RefundView")
        calls = [(s["kind"], s["call"]) for s in flow["steps"]]
        self.assertEqual(
            calls,
            [
                ("http", "POST"),
                ("fn", "refund_order"),
                ("orm", "Order.objects.get"),
                ("fn", "refund"),
                ("http", "POST payments.example.com/v1/refunds"),
                ("fn", "to_cents"),
                ("orm", "Refund.objects.create"),
                ("queue", "notify_customer (enqueue)"),
                ("queue", "deliver"),
            ],
        )
        http = next(s for s in flow["steps"] if s["call"].startswith("POST payments"))
        self.assertEqual(http["wire"], "{charge, amount, reason}")

    def test_flows_that_touch_no_changed_module_are_dropped(self):
        labels = {f["label"] for f in self.built["flows"] if f["source"] == "python"}
        self.assertEqual(labels, {"POST RefundView", "POST OrderView", "GET OrderView", RECONCILE})

    def test_a_command_flow_crosses_the_port_to_its_only_implementation(self):
        flow = next(f for f in self.built["flows"] if f["label"] == RECONCILE)
        part = {key: value["label"] for key, value in flow["parts"].items()}
        self.assertEqual(
            [(part[s["f"]], part[s["t"]], s["kind"], s["call"]) for s in flow["steps"] if not s.get("ctl")],
            [
                ("nightly job", "reconcile_refunds.py", "cli", RECONCILE),
                ("reconcile_refunds.py", "services.py", "fn", "run"),
                ("services.py", "ledger.py", "fn", "unsettled"),
                ("ledger.py", "sql_ledger.py", "impl", "SqlRefundLedger.unsettled"),
                ("sql_ledger.py", "Postgres", "orm", "session.scalars"),
                ("services.py", "services.py", "fn", "_is_paid_out"),
                ("services.py", "gateway.py", "fn", "refund_status"),
                ("gateway.py", "payment gateway", "http", "GET payments.example.com/v1/refunds/{refund_id}"),
                ("services.py", "ledger.py", "fn", "settle"),
                ("ledger.py", "sql_ledger.py", "impl", "SqlRefundLedger.settle"),
                ("sql_ledger.py", "Postgres", "orm", "session.execute"),
                ("sql_ledger.py", "Postgres", "orm", "session.commit"),
            ],
        )

    def test_an_import_lands_on_the_deepest_module_it_names(self):
        self.assertEqual(len(self.edges_between(self.built, "payments/services.py", "payments/gateway.py")), 1)
        port = self.edges_between(self.built, "payments/services.py", "payments/__init__.py")
        self.assertEqual([e["label"] for e in port], ["RefundLedger"])

    # ------------------------------------------------------------------ data model

    def test_the_data_model_compares_tables_with_the_merge_base(self):
        tables = {t["name"]: t for t in self.built["data_model"]["tables"]}
        self.assertEqual({name: t["status"] for name, t in tables.items()}, {"payments": "changed", "refund_entries": "new"})
        payments = {c["name"]: c for c in tables["payments"]["columns"]}
        self.assertEqual(payments["gateway_ref"]["status"], "renamed")
        self.assertEqual(payments["gateway_ref"]["before"]["name"], "charge_ref")
        self.assertEqual(payments["refunded_cents"]["status"], "added")
        self.assertEqual(payments["id"]["status"], "same")
        self.assertEqual([c["name"] for c in tables["refund_entries"]["constraints"]], ["ix_refund_entries_open"])

    def test_a_migration_lists_its_operations_with_helpers_expanded(self):
        [migration] = self.built["data_model"]["migrations"]
        self.assertEqual((migration["revision"], migration["revises"]), ("0002_refund_entries", "0001_payments"))
        self.assertEqual(
            [operation.split()[0] for operation in migration["upgrade"]],
            ["alter_column", "add_column", "create_table", "create_index"],
        )
        self.assertFalse([n for n in self.built["nodes"] if "alembic" in n["path"]])

    def test_the_planned_table_is_shown_before_and_after_it_is_built(self):
        self.assertEqual([(t["name"], t["plan"]) for t in self.built["data_model"]["planned"]], [("refund_entries", "built")])
        self.assertEqual([(t["name"], t["plan"]) for t in self.plan_only["data_model"]["planned"]], [("refund_entries", None)])
        self.assertEqual(self.plan_only["data_model"]["tables"], [])
        [planned] = self.plan_only["data_model"]["planned"]
        self.assertEqual([c["name"] for c in planned["constraints"]], ["ix_refund_entries_open"])

    # ------------------------------------------------------------------ plan overlay

    def test_a_planned_deletion_is_neither_missing_nor_unplanned(self):
        self.assertEqual(self.built["deletions"], [{"path": "backend/shop/payments/manual_refunds.py", "plan": "planned"}])

    def test_the_plan_overlay_names_the_unplanned_and_the_missing(self):
        status = {n["path"]: n["plan"] for n in self.built["nodes"] if n["plan"]}
        self.assertEqual(status["backend/shop/orders/money.py"], "unplanned")
        self.assertEqual(status["backend/shop/orders/emails.py"], "missing")
        self.assertEqual(status["web/app/src/refundButton.ts"], "planned")
        self.assertEqual(sum(1 for s in status.values() if s == "planned"), 13)

    def test_the_plan_flows_travel_with_the_as_built_view(self):
        self.assertEqual([f["label"] for f in self.built["plan_flows"]], ["Refund an order"])

    # ------------------------------------------------------------------ plan only

    def test_plan_only_has_the_planned_flows_and_no_code(self):
        self.assertEqual({n["build"] for n in self.plan_only["nodes"]}, {"missing"})
        self.assertEqual(self.plan_only["edges"], [])
        self.assertEqual(self.plan_only["flows"], [])
        self.assertEqual([f["label"] for f in self.plan_only["plan_flows"]], ["Refund an order"])

    # ------------------------------------------------------------------ typescript

    def test_typescript_edges_are_resolved_calls_through_the_checker(self):
        if not self.typescript_available:
            self.skipTest("TypeScript not installed in the example (needs npm)")
        port = self.edges_between(self.built, "app/src/refundButton.ts", "api/src/payments.ts")
        self.assertEqual([(e["kind"], e["label"]) for e in port], [("port", "PaymentMethod.confirmRefund()")])
        call = self.edges_between(self.built, "app/src/refundButton.ts", "api/src/client.ts")
        self.assertEqual([(e["kind"], e["label"]) for e in call], [("call", "refundOrder()")])
        backend = self.edges_between(self.built, "api/src/client.ts", "external:shop backend (HTTP)")
        self.assertEqual([e["kind"] for e in backend], ["call"])

    def test_typescript_flows_start_from_the_uncalled_changed_function(self):
        if not self.typescript_available:
            self.skipTest("TypeScript not installed in the example (needs npm)")
        flows = [f for f in self.built["flows"] if f["source"] == "typescript"]
        self.assertEqual([f["label"] for f in flows], ["refundButton.ts · requestRefund"])
        self.assertIn("«port» PaymentMethod.confirmRefund", flows[0]["mermaid"])
        self.assertIn("alt ", flows[0]["mermaid"])


@unittest.skipUnless(shutil.which("git"), "needs git")
class NoPlanNoTypeScript(unittest.TestCase):
    def test_a_python_only_run_without_a_plan_has_no_overlay(self):
        with tempfile.TemporaryDirectory() as scratch:
            repo = build_shop_repo(Path(scratch) / "shop", install_typescript=False)
            config = repo / "arch-lens.toml"
            config.write_text(config.read_text().split("[typescript]")[0])
            out = Path(scratch) / "model.json"
            completed = run_arch_lens(repo, "--json", str(out), "--out", str(Path(scratch) / "page.html"))
            self.assertEqual(completed.returncode, 0, completed.stderr)
            model = json.loads(out.read_text())
            self.assertFalse(model["has_plan"])
            self.assertTrue(all(n["plan"] is None for n in model["nodes"]))
            self.assertEqual(model["slug"], "feature/add-refunds")

    def test_sketches_and_slug_reach_the_page(self):
        with tempfile.TemporaryDirectory() as scratch:
            repo = build_shop_repo(Path(scratch) / "shop", install_typescript=False)
            config = repo / "arch-lens.toml"
            config.write_text(config.read_text().split("[typescript]")[0])
            sketch = Path(scratch) / "idea.svg"
            sketch.write_text('<?xml version="1.0"?><svg viewBox="0 0 9 9"><style>:root { --ink: red } __DATA__</style></svg>')
            out, page = Path(scratch) / "model.json", Path(scratch) / "page.html"
            completed = run_arch_lens(repo, "--slug", "my page", "--sketch", f"The idea={sketch}", "--json", str(out), "--out", str(page))
            self.assertEqual(completed.returncode, 0, completed.stderr)
            model = json.loads(out.read_text())
            self.assertEqual(model["slug"], "my page")
            self.assertEqual(model["sketches"][0]["title"], "The idea")
            self.assertTrue(model["sketches"][0]["svg"].startswith("<svg"))
            self.assertIn(":host { --ink", model["sketches"][0]["svg"])
            self.assertEqual(page.read_text().count("my page"), 2)  # the title and the model, once each

    def test_a_config_with_retired_keys_still_loads_and_says_so(self):
        with tempfile.TemporaryDirectory() as scratch:
            repo = build_shop_repo(Path(scratch) / "shop", install_typescript=False)
            config = repo / "arch-lens.toml"
            text = config.read_text().split("[typescript]")[0].replace("[[layers]]", '[[layers]]\ncolor = "#123456"', 1)
            config.write_text(text + "[[externals]]\nlabel = 'Gateway'\nall = ['GATEWAY_URL']\n")
            completed = run_arch_lens(repo, "--findings", "review.json", "--out", str(Path(scratch) / "page.html"))
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertIn("no longer used, ignored: [[externals]], layers.color", completed.stderr)
            self.assertIn("--findings is no longer used", completed.stderr)

    def test_a_missing_sketch_is_an_error(self):
        with tempfile.TemporaryDirectory() as scratch:
            repo = build_shop_repo(Path(scratch) / "shop", install_typescript=False)
            completed = run_arch_lens(repo, "--sketch", "nope.svg")
            self.assertEqual(completed.returncode, 2)
            self.assertIn("sketch not found: nope.svg", completed.stderr)


if __name__ == "__main__":
    unittest.main()

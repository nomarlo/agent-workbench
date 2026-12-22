"""Flows on small repositories written by each test: a real git branch and the real CLI."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "examples"))

from build_demo import run_arch_lens  # noqa: E402

CONFIG = """
[project]
base = "main"
[python]
root = "."
packages = ["app"]
[python.flows]
"""
PORT = """
from abc import ABC, abstractmethod

class Sender(ABC):
    @abstractmethod
    def send_it(self): ...
"""
VIEWS = """
from app.port import Sender

def notify(sender: Sender):
    sender.send_it()
"""


def sender(name: str, body: str) -> str:
    return f"from app.port import Sender\n\nclass {name}(Sender):\n    def send_it(self):\n        {body}\n"


class Flows(unittest.TestCase):
    def flow(self, base: dict[str, str], feature: dict[str, str], flows_config: str = "") -> dict:
        with tempfile.TemporaryDirectory() as scratch:
            repo = Path(scratch) / "repo"
            repo.mkdir()

            def commit(files: dict[str, str]):
                for path, text in files.items():
                    (repo / path).parent.mkdir(parents=True, exist_ok=True)
                    (repo / path).write_text(text)
                self.git(repo, "add", "-A")
                self.git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "x")

            self.git(repo, "init", "-qb", "main")
            commit({"arch-lens.toml": CONFIG + flows_config, "app/__init__.py": "", **base})
            self.git(repo, "checkout", "-qb", "feature")
            commit(feature)
            out = Path(scratch) / "model.json"
            completed = run_arch_lens(repo, "--json", str(out), "--out", str(Path(scratch) / "page.html"))
            self.assertEqual(completed.returncode, 0, completed.stderr)
            [flow] = json.loads(out.read_text())["flows"]
            return flow

    @staticmethod
    def git(repo: Path, *args: str):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

    @staticmethod
    def calls(flow: dict) -> list[str]:
        return [step["call"] for step in flow["steps"] if not step.get("ctl")]

    @staticmethod
    def notes(flow: dict) -> list[str]:
        return [step["text"] for step in flow["steps"] if step.get("ctl") == "note"]

    def test_only_the_implementation_the_branch_changes_is_followed(self):
        flow = self.flow(
            {"app/port.py": PORT, "app/views.py": VIEWS, "app/mail.py": sender("Mail", "pass"), "app/sms.py": sender("Sms", "pass")},
            {"app/sms.py": sender("Sms", "requests.post('https://sms.example.com/v1')")},
        )
        self.assertEqual(self.calls(flow), ["request", "send_it", "Sms.send_it", "POST sms.example.com/v1"])

    def test_several_changed_implementations_draw_one_and_name_the_rest(self):
        flow = self.flow(
            {"app/port.py": PORT, "app/views.py": VIEWS},
            {"app/mail.py": sender("Mail", "pass"), "app/sms.py": sender("Sms", "pass")},
        )
        self.assertEqual(self.calls(flow), ["request", "send_it", "Mail.send_it"])
        self.assertEqual(self.notes(flow), ["implementations: Mail · Sms (drawn: Mail)"])

    def test_untouched_implementations_are_named_and_none_is_picked(self):
        flow = self.flow(
            {"app/port.py": PORT, "app/views.py": VIEWS, "app/mail.py": sender("Mail", "pass"), "app/sms.py": sender("Sms", "pass")},
            {"app/views.py": VIEWS + "    sender.send_it()\n"},
        )
        self.assertNotIn("Mail.send_it", self.calls(flow))
        self.assertIn("implementations: Mail · Sms", self.notes(flow))

    def test_a_published_message_goes_on_in_the_consumer_that_takes_it(self):
        flow = self.flow(
            {"app/messages.py": "class Paid:\n    pass\n"},
            {
                "app/views.py": "from app.messages import Paid\n\ndef pay(publisher):\n    publisher.publish(Paid())\n",
                "app/worker.py": "from app.messages import Paid\nfrom app.mail import thank\n\n"
                "@broker.subscriber('paid')\ndef on_paid(message: Paid):\n    thank()\n",
                "app/mail.py": "def thank():\n    pass\n",
            },
            'entry_paths = ["**/views.py"]\ndecorated_paths = []\n',
        )
        self.assertEqual(self.calls(flow), ["request", "publish", "deliver → on_paid", "thank"])

    def test_the_step_budget_is_spent_on_the_entrypoint_before_the_depths(self):
        deep = "from app.deeper import " + ", ".join(f"d{i}" for i in range(9)) + "\n\ndef first():\n"
        flow = self.flow(
            {"app/deeper.py": "".join(f"def d{i}():\n    pass\n" for i in range(9))},
            {
                "app/deep.py": deep + "".join(f"    d{i}()\n" for i in range(9)) + "\ndef last():\n    pass\n",
                "app/views.py": "from app.deep import first, last\n\ndef handle():\n    first()\n    last()\n",
            },
            "max_steps = 6\n",
        )
        self.assertEqual(self.calls(flow), ["request", "first", "d0", "d1", "d2", "last"])
        self.assertTrue(flow["truncated"])


if __name__ == "__main__":
    unittest.main()

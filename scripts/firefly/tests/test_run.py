import contextlib
import http.client
import io
import json
import os
import random
import stat
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from helpers import TOKEN, FakeFirefly, load, row

fi = load("firefly-import")


class Base(unittest.TestCase):
    def setUp(self):
        self.api = FakeFirefly()
        self.addCleanup(self.api.close)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name) / "firefly-import"
        for name, value in (("BASE_DIR", self.base), ("port_forward", self.api.forward)):
            patch = mock.patch.object(fi, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def call(self, command, data=None, token=TOKEN):
        body = data if isinstance(data, str) else "" if data is None else json.dumps(data)
        stdin = io.TextIOWrapper(io.BytesIO((token + "\n" + body).encode()))
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", stdin), contextlib.redirect_stdout(out):
            code = fi.main([], {"SSH_ORIGINAL_COMMAND": command})
        self.output = out.getvalue()
        return code

    def logs(self):
        return "".join(p.read_text() for p in (self.base / "logs").iterdir())

    def ready(self):
        self.assertEqual(self.call("--bootstrap"), 0, getattr(self, "output", ""))
        self.api.writes.clear()

    def summary(self):
        return dict(part.split("=") for part in self.output.strip().splitlines()[-1].split()[1:])


class Bootstrap(Base):
    def test_creates_everything_once(self):
        self.ready()
        self.assertEqual(len(self.api.accounts), 13)
        self.assertEqual(len(self.api.categories), 12)
        self.assertEqual(len(self.api.budgets), 4)
        card = next(a for a in self.api.accounts if a["account_number"] == "2409")
        self.assertEqual((card["type"], card["account_role"], card["credit_card_type"]),
                         ("asset", "ccAsset", "monthlyFull"))
        self.assertEqual(self.call("--bootstrap"), 0)
        self.assertEqual(self.api.writes, [])

    def test_dry_run_writes_nothing(self):
        self.assertEqual(self.call("--bootstrap --dry-run"), 0)
        self.assertIn("would create", self.output)
        self.assertEqual(self.api.writes, [])

    def test_keeps_an_existing_account(self):
        self.api.accounts = [{"id": "50", "type": "asset", "name": "My own name", "account_role": "defaultAsset",
                              "account_number": "000111226938"}]
        self.ready()
        self.assertEqual(len(self.api.accounts), 13)
        self.assertEqual(self.api.accounts[0]["name"], "My own name")

    def test_stops_on_a_liability_with_the_same_key(self):
        self.api.accounts = [{"id": "50", "type": "liabilities", "name": "Discover", "account_number": "2409"}]
        self.assertEqual(self.call("--bootstrap"), 2)
        self.assertEqual(self.api.writes, [])


class Import(Base):
    def setUp(self):
        super().setUp()
        self.ready()

    def test_import_is_idempotent(self):
        rows = [row(), row(external_id="p2", direction="in", kind="refund"), row(external_id="p3", pending=True),
                row(external_id="p4", date="2026-11-30"), row(external_id="p5", category="Nonsense")]
        self.assertEqual(self.call("--format json --month 2026-12", rows), 0)
        self.assertEqual(self.summary(), {"created": "2", "duplicate": "0", "pending": "1", "out-of-month": "1",
                                          "flagged": "1", "failed": "0"})
        buy, refund = self.api.transactions
        self.assertEqual((buy["type"], buy["destination_name"], buy["external_id"]),
                         ("withdrawal", "Sample Shop", "plaid-1"))
        self.assertIn("budget_id", buy)
        self.assertEqual(sorted(buy["tags"]), ["finance-bot", "personal"])
        self.assertEqual((refund["type"], refund["source_name"]), ("deposit", "Sample Shop"))
        self.assertIn("refund", refund["tags"])
        self.assertTrue(all(b["error_if_duplicate_hash"] for _, _, b in self.api.writes))
        self.api.writes.clear()
        self.assertEqual(self.call("--format json --month 2026-12", rows), 0)
        self.assertEqual((self.summary()["created"], self.summary()["duplicate"]), ("0", "2"))
        self.assertEqual(self.api.writes, [])

    def test_dry_run_posts_nothing(self):
        self.assertEqual(self.call("--dry-run --format json", [row()]), 0)
        self.assertIn("would create", self.output)
        self.assertEqual(self.api.writes, [])

    def test_one_bad_row_blocks_the_file(self):
        self.assertEqual(self.call("--format json", [row(), row(external_id="p2", amount="x")]), 2)
        self.assertEqual(self.api.writes, [])

    def test_transfer_across_a_month_end(self):
        out = row(external_id="out", kind="transfer", transfer_account="2409", date="2026-12-31", category=None)
        back = row(external_id="in", source_account="2409", kind="transfer", transfer_account="6938",
                   direction="in", date="2027-01-02", category=None)
        self.assertEqual(self.call("--format json --month 2026-12", [out, back]), 0)
        for _ in range(2):
            self.assertEqual(self.call("--format json --month 2027-01", [out, back]), 0)
            self.assertEqual((self.summary()["created"], self.summary()["duplicate"]), ("0", "1"))
        (only,) = self.api.transactions
        self.assertEqual((only["type"], only["external_id"], only["internal_reference"]), ("transfer", "out", "in"))

    def test_second_payment_in_the_same_direction_is_not_swallowed(self):
        first = row(external_id="a", kind="transfer", transfer_account="2409", date="2026-12-30")
        self.call("--format json", [first])
        self.call("--format json", [{**first, "external_id": "b", "date": "2027-01-02"}])
        self.assertEqual(len(self.api.transactions), 2)

    def leg(self, name, direction, day):
        here, there = ("6938", "2409") if direction == "out" else ("2409", "6938")
        return row(external_id=name, kind="transfer", source_account=here, transfer_account=there,
                   direction=direction, date=day)

    def test_equal_transfers_split_across_runs_are_all_joined(self):
        self.call("--format json", [self.leg("a", "out", "2026-12-31"), self.leg("b", "out", "2026-12-31")])
        backs = [self.leg("c", "in", "2027-01-02"), self.leg("d", "in", "2027-01-02")]
        self.assertEqual(self.call("--format json", backs), 0)
        self.assertEqual(self.summary()["duplicate"], "2")
        self.assertEqual({t["internal_reference"] for t in self.api.transactions}, {"c", "d"})

    def test_waiting_half_wins_over_a_later_pair(self):
        self.call("--format json", [self.leg("outA", "out", "2026-12-31")])
        self.call("--format json", [self.leg("inA", "in", "2027-01-02"), self.leg("outB", "out", "2027-01-05")])
        self.call("--format json", [self.leg("inB", "in", "2027-01-07")])
        self.assertEqual([(t["external_id"], t["internal_reference"]) for t in self.api.transactions],
                         [("outA", "inA"), ("outB", "inB")])

    def joined(self):
        return sorted((t["external_id"], t["internal_reference"]) for t in self.api.transactions)

    def test_early_side_does_not_strand_a_later_one(self):
        self.call("--format json", [self.leg("H1", "out", "2026-12-01"), self.leg("H2", "out", "2026-12-06")])
        self.call("--format json", [self.leg("L1", "in", "2026-12-05"), self.leg("L2", "in", "2026-12-09")])
        self.assertEqual(self.joined(), [("H1", "L1"), ("H2", "L2")])

    def test_waiting_half_does_not_split_a_same_day_pair(self):
        self.call("--format json", [self.leg("outA", "out", "2026-12-15")])
        self.call("--format json", [self.leg("outB", "out", "2026-12-20"), self.leg("inB", "in", "2026-12-20")])
        self.call("--format json", [self.leg("inA", "in", "2026-12-14")])
        self.assertEqual(self.joined(), [("outA", "inA"), ("outB", "inB")])

    def test_random_split_runs_keep_every_side_once(self):
        picker = random.Random(7)
        for _ in range(25):
            self.api.transactions = []
            legs = [self.leg("%s%d" % (d, n), d, "2026-12-%02d" % picker.randint(1, 20))
                    for n in range(4) for d in ("out", "in")]
            picker.shuffle(legs)
            runs = [legs[:3], legs[3:5], legs[5:], legs]
            for number, part in enumerate(runs):
                self.assertEqual(self.call("--format json", part), 0)
                if number == 3:
                    self.assertEqual((self.summary()["created"], self.summary()["duplicate"]), ("0", "8"))
            sides = [x for pair in self.joined() for x in pair if not x.startswith("missing:")]
            self.assertEqual(sorted(sides), sorted(r["external_id"] for r in legs))

    def test_dry_run_predicts_the_real_run(self):
        self.call("--format json", [self.leg("a", "out", "2026-12-31")])
        backs = [self.leg("c", "in", "2027-01-02"), self.leg("d", "in", "2027-01-02")]
        self.call("--dry-run --format json", backs)
        predicted = self.summary()
        self.call("--format json", backs)
        self.assertEqual(self.summary(), predicted)
        self.assertEqual((predicted["created"], predicted["duplicate"]), ("1", "1"))

    def test_truncated_reply_is_an_api_error(self):
        api = fi.Firefly("http://127.0.0.1:1", TOKEN)
        reply = mock.MagicMock()
        reply.__enter__.return_value.read.side_effect = http.client.IncompleteRead(b"")
        with mock.patch.object(api, "_opener") as opener, self.assertRaises(fi.ApiError):
            opener.open.return_value = reply
            api.call("GET", "/x")

    def test_duplicate_hash_is_skipped_but_other_422_fails(self):
        def error(text):
            return 422, {"message": text, "errors": {"transactions.0.description": [text]}}
        self.api.fail_next = error("Duplicate of transaction #7.")
        self.assertEqual(self.call("--format json", [row()]), 0)
        self.assertEqual(self.summary()["duplicate"], "1")
        self.api.fail_next = error("Internal exception: boom")
        self.assertEqual(self.call("--format json", [row()]), 1)
        self.assertEqual(self.summary()["failed"], "1")

    def test_lost_reply_is_checked_again(self):
        self.api.drop_after_store = True
        self.assertEqual(self.call("--format json", [row()]), 0)
        self.assertEqual(self.summary()["created"], "1")

    def test_missing_accounts_ask_for_bootstrap(self):
        self.api.accounts = []
        self.assertEqual(self.call("--format json", [row()]), 2)
        self.assertIn("--bootstrap", self.output)

    def test_bad_token(self):
        self.assertEqual(self.call("--format json", [row()], token="wrong-token-0123456789-abc"), 2)
        self.assertNotIn("wrong-token", self.output + self.logs())

    def test_private_log_without_secrets(self):
        self.call("--format json", [row(description="PRIVATE TEXT", merchant="PRIVATE SHOP")])
        text = self.logs()
        self.assertIn("plaid-1", text)
        for secret in (TOKEN, "PRIVATE"):
            self.assertNotIn(secret, text)
        self.assertNotIn(TOKEN, self.output)
        for path in (self.base / "logs").iterdir():
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_only_one_run_at_a_time(self):
        with fi.run_lock():
            self.assertEqual(self.call("--format json", [row()]), 2)
        self.assertIn("another run", self.output)

    def test_closed_stdout_does_not_stop_the_import(self):
        broken = mock.Mock(**{"write.side_effect": BrokenPipeError, "flush.side_effect": BrokenPipeError})
        stdin = io.TextIOWrapper(io.BytesIO((TOKEN + "\n" + json.dumps([row()])).encode()))
        with mock.patch.object(sys, "stdin", stdin), mock.patch.object(sys, "stdout", broken):
            self.assertEqual(fi.main([], {"SSH_ORIGINAL_COMMAND": "--format json"}), 0)
        self.assertEqual(len(self.api.transactions), 1)


class PortForward(unittest.TestCase):
    def kubectl(self, body):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.pid = Path(temp.name) / "pid"
        path = Path(temp.name) / "kubectl"
        path.write_text("#!%s\nimport os, sys, time\nopen(%r, 'w').write(str(os.getpid()))\n%s"
                        % (sys.executable, str(self.pid), textwrap.dedent(body)))
        path.chmod(0o755)
        patch = mock.patch.object(fi, "KUBECTL", str(path))
        patch.start()
        self.addCleanup(patch.stop)

    def assertGone(self):
        with self.assertRaises(ProcessLookupError):
            os.kill(int(self.pid.read_text()), 0)

    def test_closed_after_an_error(self):
        api = FakeFirefly()
        self.addCleanup(api.close)
        self.kubectl("print('Forwarding from 127.0.0.1:%s -> 8080', flush=True)\ntime.sleep(60)"
                     % api.server.server_port)
        with self.assertRaises(ValueError):
            with fi.port_forward() as url:
                self.assertEqual(url, api.url)
                raise ValueError
        self.assertGone()

    def test_reports_a_kubectl_failure(self):
        self.kubectl("print('error: no such context', flush=True)\nsys.exit(1)")
        with self.assertRaises(fi.RunError) as caught:
            with fi.port_forward():
                pass
        self.assertIn("no such context", str(caught.exception))


if __name__ == "__main__":
    unittest.main()

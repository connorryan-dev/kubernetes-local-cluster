"""The modes that fix balances and transfers. Amounts and IDs are made up."""
import datetime
import json
import unittest

from helpers import TOKEN, row
from test_run import Base, fi

OPEN, SYNC, CONVERT = "--set-opening-balances", "--sync-balances", "--convert-transfers"
SECRET = "731.19"  # an amount that must never reach the log


def opening(account="6938", date="2026-01-01", amount="100.00", **more):
    return {"account": account, "date": date, "amount": amount, **more}


def balance(account="0027", date="2026-12-01", balance="1000.00", **more):
    return {"account": account, "date": date, "balance": balance, **more}


def convert(external_id="plaid-1", transfer_account="0027", **more):
    return {"external_id": external_id, "transfer_account": transfer_account, **more}


class Parser(unittest.TestCase):
    def test_each_mode_alone_or_with_dry_run(self):
        for mode in fi.MODES:
            for args in ([mode], [mode, "--dry-run"], ["--dry-run", mode]):
                options = fi.parse_options(args)
                self.assertEqual((options.mode, options.dry_run), (mode, "--dry-run" in args))
        self.assertEqual(fi.parse_options(["--format", "json"]).mode, "--format")

    def test_rejects_everything_else(self):
        for mode in fi.MODES:
            others = [[mode, m] for m in fi.MODES] + [[m, mode] for m in fi.MODES]
            for args in others + [[mode, "--format", "json"], [mode, "--month", "2026-12"], [mode, "x"],
                                  [mode + "=1"], [mode[:-1]], [mode.upper()], [mode, "--"]]:
                with self.subTest(args=args), self.assertRaises(fi.InputError):
                    fi.parse_options(args)
        with self.assertRaises(fi.InputError):
            fi.parse_options(["--dry-run"])

    def test_rejects_shell_syntax(self):
        for tail in ("; id", " && id", " | sh", " $(id)", " `id`", "\nid", " > x", " 'a'", " ../x"):
            with self.subTest(tail=tail), self.assertRaises(fi.InputError):
                fi.requested_args([], {"SSH_ORIGINAL_COMMAND": SYNC + tail})


class Modes(Base):
    def setUp(self):
        super().setUp()
        self.ready()

    def account(self, key):
        return next(a for a in self.api.accounts if a["account_number"] == key)

    def shown(self, key, day="9999-12-31"):
        return self.api.account(self.account(key), day)

    def ok(self, command, rows, **counts):
        self.assertEqual(self.call(command, rows), 0, self.output)
        self.assertCounts(**counts)

    def fails(self, command, rows, reason, **counts):
        self.assertEqual(self.call(command, rows), 1, self.output)
        self.assertIn(reason, self.output)
        self.assertCounts(**(counts or {"failed": 1}))

    def assertCounts(self, **counts):
        wanted = {k.replace("_", "-"): str(v) for k, v in counts.items()}
        self.assertEqual({k: v for k, v in self.summary().items() if v != "0"}, wanted, self.output)

    def assertRejected(self, command, rows, reason):
        with self.subTest(rows=str(rows)[:80]):
            self.assertEqual(self.call(command, rows), 2, self.output)
            self.assertIn(reason, self.output)
            self.assertEqual(self.api.writes, [])


class Validation(Modes):
    def test_bad_rows_stop_the_whole_file(self):
        tomorrow = (datetime.date.today() + datetime.timedelta(days=1)).isoformat()
        cases = (
            (OPEN, opening(account="9999"), "account"), (OPEN, opening(account=None), "account"),
            (OPEN, opening(amount="-1.00"), "amount"), (OPEN, opening(amount="1.001"), "amount"),
            (OPEN, opening(amount="1e3"), "amount"), (OPEN, opening(amount="NaN"), "amount"),
            (OPEN, opening(date="2026-02-30"), "date"), (OPEN, opening(date=tomorrow), "date"),
            (OPEN, opening(balance="1"), "unknown field"),
            (SYNC, balance(account="6938"), "account"), (SYNC, balance(account="7825"), "account"),
            (SYNC, balance(balance="-1"), "balance"), (SYNC, balance(balance=None), "balance"),
            (SYNC, balance(date=tomorrow), "date"),
            (CONVERT, convert(external_id=""), "external_id"), (CONVERT, convert(external_id='x" type:"a'), "external_id"),
            (CONVERT, convert(transfer_account="nope"), "transfer_account"),
        )
        good = {OPEN: opening("9441"), SYNC: balance("6770"), CONVERT: convert("other")}
        for command, bad, reason in cases:
            self.assertRejected(command, [good[command], bad], "row 2: " + reason)

    def test_duplicate_rows(self):
        self.assertRejected(OPEN, [opening(), opening(date="2026-01-02")], "row 2: duplicate")
        self.assertRejected(SYNC, [balance(), balance(balance="2")], "row 2: duplicate")
        self.assertRejected(CONVERT, [convert(), convert(transfer_account="6770")], "row 2: duplicate")

    def test_wrong_shape(self):
        for mode in (OPEN, SYNC, CONVERT):
            self.assertRejected(mode, None, "not valid JSON")
            self.assertRejected(mode, {"rows": []}, "must be an array")
            self.assertRejected(mode, ["x"], "must be an object")
            self.assertRejected(mode, [{}] * (fi.MAX_ROWS + 1), "more than")

    def test_input_is_not_repeated_in_errors(self):
        self.assertRejected(OPEN, [opening(account="PRIVATE", PRIVATE="1")], "row 1")
        self.assertNotIn("PRIVATE", self.output + self.logs())


class ListAccounts(Modes):
    def test_lists_known_and_unknown(self):
        self.api.accounts += [
            {"id": "90", "type": "asset", "name": "Cash wallet", "account_role": "cashWalletAsset",
             "include_net_worth": False},
            {"id": "91", "type": "asset", "name": "PNC 000123456789", "account_number": "000123456789",
             "opening_balance": "10000.00", "opening_balance_date": "2026-12-28"},
            {"id": "92", "type": "liabilities", "name": "Car loan"}]
        self.assertEqual(self.call("--list-accounts"), 0)
        lines = self.output.splitlines()

        def line(text):
            return next(x for x in lines if text in x)
        self.assertRegex(line("Fidelity Brokerage"), r"asset/savingAsset \| 0027 \| 0\.00 \| - \| - \| yes")
        self.assertRegex(line("Cash wallet"), r"unknown \| .* \| no")
        self.assertRegex(line("PNC *"), r"unknown \| 10000\.00 \| 10000\.00 \| 2026-12-28 \| yes")
        self.assertIn("liabilities", line("Car loan"))
        self.assertNotIn("000123456789", self.output + self.logs())
        self.assertIn("known=13 unknown=3", lines[-1])
        self.assertEqual(self.api.writes, [])

    def test_two_accounts_with_one_key_are_both_shown(self):
        self.api.accounts.append({"id": "90", "type": "asset", "name": "Copy", "account_number": "116938"})
        self.assertEqual(self.call("--list-accounts --dry-run"), 0)
        self.assertEqual(self.output.count("| 6938 |"), 2)


class OpeningBalances(Modes):
    def test_sets_once_and_reports_old_and_new(self):
        self.ok(OPEN, [opening(amount=SECRET)], changed=1)
        self.assertIn("none -> %s on 2026-01-01" % SECRET, self.output)
        self.api.writes.clear()
        self.ok(OPEN, [opening(amount=SECRET)], unchanged=1)
        self.assertEqual(self.api.writes, [])
        self.ok(OPEN, [opening(date="2026-01-02", amount="5")], changed=1)
        self.assertIn("%s on 2026-01-01 -> 5.00 on 2026-01-02" % SECRET, self.output)
        self.assertNotIn(SECRET, self.logs())
        self.assertNotIn(TOKEN, self.output + self.logs())

    def test_owed_on_a_card_is_negative(self):
        for key in ("2409", "6673", "apple_card", "1804"):
            self.ok(OPEN, [opening(key, amount="310")], changed=1)
            self.assertEqual(self.shown(key)["current_balance"], "-310.00")
            self.ok(OPEN, [opening(key, amount="310.00")], unchanged=1)

    def test_only_the_opening_balance_is_sent(self):
        self.ok(OPEN, [opening()], changed=1)
        ((method, _, body),) = self.api.writes
        self.assertEqual((method, body), ("PUT", {"opening_balance": "100.00",
                                                  "opening_balance_date": "2026-01-01 00:00:00"}))

    def test_dry_run(self):
        self.ok("--dry-run " + OPEN, [opening()], changed=1)
        self.assertIn("would change", self.output)
        self.assertEqual(self.api.writes, [])

    def test_zero(self):
        self.ok(OPEN, [opening(amount="0")], unchanged=1)
        self.call(OPEN, [opening()])
        self.fails(OPEN, [opening(amount="0")], "clear it in Firefly")

    def test_liability_missing_account_and_other_currency_fail_alone(self):
        self.account("2409")["type"] = "liabilities"
        self.account("9441")["currency_code"] = "EUR"
        self.api.accounts.remove(self.account("6946"))
        self.assertEqual(self.call(OPEN, [opening("2409"), opening("6946"), opening("9441"), opening()]), 1)
        self.assertCounts(changed=1, failed=3)
        for reason in ("liability", "--bootstrap", "USD"):
            self.assertIn(reason, self.output)

    def test_an_ignored_update_is_a_failure(self):
        self.api.ignore_updates = True
        self.fails(OPEN, [opening()], "did not apply")


class SyncBalances(Modes):
    def setUp(self):
        super().setUp()
        self.call(OPEN, [opening("0027", amount="900")])
        self.api.writes.clear()

    def test_gain_once(self):
        self.ok(SYNC, [balance(balance=SECRET), balance("0027", "2026-12-02", "1000")], adjusted=2)
        loss, gain = self.api.transactions
        self.assertEqual((loss["type"], loss["amount"], loss["destination_name"], loss["external_id"]),
                         ("withdrawal", "168.81", "Market value adjustment", "sync-0027-2026-12-01"))
        self.assertEqual((gain["type"], gain["amount"], gain["source_name"], gain["category_name"]),
                         ("deposit", "268.81", "Market value adjustment", "Investment gains"))
        self.assertIn("before=900.00 adjustment=-168.81 after=731.19", self.output)
        self.assertEqual(self.shown("0027")["current_balance"], "1000.00")
        self.api.writes.clear()
        self.ok(SYNC, [balance(balance=SECRET), balance("0027", "2026-12-02", "1000")], unchanged=2)
        self.assertEqual(self.api.writes, [])
        self.assertNotIn(SECRET, self.logs())

    def test_uses_the_balance_on_that_date(self):
        self.call("--format json", [row(source_account="0027", direction="in", date="2026-12-20", amount="50")])
        self.ok(SYNC, [balance(balance="900", date="2026-12-19")], unchanged=1)
        self.ok(SYNC, [balance(balance="950", date="2026-12-20")], unchanged=1)

    def test_dry_run_carries_earlier_adjustments(self):
        rows = [balance(date="2026-12-02", balance="1010"), balance(balance="1000")]
        self.ok("--dry-run " + SYNC, rows, adjusted=2)
        self.assertIn("before=1000.00 adjustment=+10.00 after=1010.00", self.output)
        self.assertEqual(self.api.writes, [])

    def test_needs_an_opening_balance(self):
        self.fails(SYNC, [balance("6770")], "opening balance")
        self.fails(SYNC, [balance(date="2025-12-31")], "before the opening balance")
        self.assertEqual(self.api.writes, [])

    def test_changed_balance_on_an_adjusted_date_fails(self):
        self.ok(SYNC, [balance()], adjusted=1)
        self.api.writes.clear()
        self.fails(SYNC, [balance(balance="1001")], "later date")
        self.assertEqual(self.api.writes, [])
        self.ok(SYNC, [balance(balance="1001", date="2026-12-02")], adjusted=1)

    def test_an_earlier_date_cannot_shift_a_later_adjustment(self):
        self.ok(SYNC, [balance(date="2026-06-30", balance="1200")], adjusted=1)
        self.api.writes.clear()
        for prefix in ("--dry-run ", ""):
            self.fails(prefix + SYNC, [balance(date="2026-03-31", balance="1100")], "later adjustment")
        self.ok(SYNC, [balance(date="2026-03-31", balance="900")], unchanged=1)
        self.assertEqual(self.api.writes, [])

    def test_opening_balance_is_fixed_once_synced(self):
        self.ok(SYNC, [balance()], adjusted=1)
        self.api.writes.clear()
        self.fails(OPEN, [opening("0027", amount="950")], "already synced")
        self.ok(OPEN, [opening("0027", amount="900")], unchanged=1)
        self.assertEqual(self.api.writes, [])

    def test_account_that_started_at_zero(self):
        rows = [balance("6770", "2026-11-01", "10", from_zero=True), balance("6770", "2026-12-01", "15")]
        self.fails(SYNC, rows[1:], "from_zero")
        self.fails(SYNC, [{**rows[1], "from_zero": False}], "from_zero")
        for prefix in ("--dry-run ", ""):
            self.ok(prefix + SYNC, rows, adjusted=2)
        self.ok(SYNC, rows, unchanged=2)
        self.assertRejected_from_zero()

    def assertRejected_from_zero(self):
        self.api.writes.clear()
        self.assertRejected(SYNC, [balance(from_zero="maybe")], "from_zero")

    def test_lost_reply_is_checked(self):
        self.api.drop_after_store = True
        self.ok(SYNC, [balance()], adjusted=1)

    def test_firefly_error_fails(self):
        self.api.fail_next = (422, {"message": "nope"})
        self.fails(SYNC, [balance()], "nope")


class ConvertTransfers(Modes):
    def setUp(self):
        super().setUp()
        self.call("--format json", [row(source_account="6946", category="Transfers", amount=SECRET)])
        self.api.writes.clear()

    def test_converts_once_and_keeps_the_rest(self):
        (old,) = self.api.transactions
        self.ok(CONVERT, [convert()], converted=1)
        (new,) = self.api.transactions
        self.assertEqual((new["type"], new["source_id"], new["destination_id"], new["category_name"]),
                         ("transfer", self.account("6946")["id"], self.account("0027")["id"], "Transfers"))
        for field in ("date", "amount", "description", "external_id", "tags"):
            self.assertEqual(new[field], old[field])
        self.api.writes.clear()
        self.ok(CONVERT, [convert()], skipped=1)
        self.ok(CONVERT, [convert(transfer_account="6770")], skipped=1)
        self.assertIn("different account", self.output)
        self.assertEqual(self.api.writes, [])
        self.assertNotIn(SECRET, self.logs())

    def test_a_later_import_of_the_other_side_joins(self):
        self.ok(CONVERT, [convert()], converted=1)
        other = row(external_id="fid", source_account="0027", kind="transfer", transfer_account="6946",
                    direction="in", amount=SECRET, date="2026-12-07", category=None)
        self.assertEqual(self.call("--format json", [other]), 0)
        self.assertCounts(duplicate=1)
        self.assertEqual(len(self.api.transactions), 1)

    def test_dry_run(self):
        self.ok("--dry-run " + CONVERT, [convert()], converted=1)
        self.assertIn("would convert", self.output)
        self.assertEqual(self.api.writes, [])

    def test_not_found_is_an_error(self):
        self.fails(CONVERT, [convert("nothing"), convert()], "not-found", not_found=1, converted=1)

    def test_refuses_what_it_cannot_convert(self):
        (tx,) = self.api.transactions
        cases = (({"type": "deposit"}, "only a withdrawal"), ({"reconciled": True}, "reconciled"),
                 ({"source_id": self.account("0027")["id"]}, "same account"))
        for change, reason in cases:
            with self.subTest(reason=reason):
                self.api.transactions = [{**tx, **change}]
                self.fails(CONVERT, [convert()], reason)
        self.api.transactions = [tx, {**tx, "external_id": "part-2"}]
        self.fails(CONVERT, [convert()], "split")
        self.api.transactions = [tx, {**tx, "id": "77"}]
        self.fails(CONVERT, [convert()], "more than one")
        self.assertEqual(self.api.writes, [])

    def test_refuses_when_the_other_side_is_already_there(self):
        side = dict(source_account="0027", direction="in", amount=SECRET, date="2026-12-08", category=None)
        for extra in ({}, {"kind": "transfer", "transfer_account": "6946"}):
            with self.subTest(extra=extra):
                self.api.transactions = self.api.transactions[:1]
                self.assertEqual(self.call("--format json", [row(external_id="fid", **side, **extra)]), 0)
                self.api.writes.clear()
                self.fails(CONVERT, [convert()], "other side")
                self.assertEqual(self.api.writes, [])

    def test_equal_neighbours_and_adjustments_are_not_the_other_side(self):
        self.call(OPEN, [opening("0027", amount="1")])
        self.ok(SYNC, [balance(date="2026-12-04", balance="732.19")], adjusted=1)
        self.call("--format json", [row(external_id="p2", source_account="6946", amount=SECRET)])
        self.ok(CONVERT, [convert(), convert("p2")], converted=2)

    def test_an_ignored_update_is_a_failure(self):
        self.api.ignore_updates = True
        self.fails(CONVERT, [convert()], "did not apply")

    def test_refuses_once_the_target_was_synced_past_that_date(self):
        self.call(OPEN, [opening("0027", amount="1")])
        self.ok(SYNC, [balance(date="2026-12-06")], adjusted=1)
        self.api.writes.clear()
        for prefix in ("--dry-run ", ""):
            self.fails(prefix + CONVERT, [convert()], "already synced")
        self.assertEqual(self.api.writes, [])

    def test_two_matching_accounts_fail_only_that_row(self):
        self.api.accounts.append({**self.account("6770"), "id": "90"})
        self.call("--format json", [row(external_id="p2", source_account="6946", amount="3")])
        self.fails(CONVERT, [convert(), convert("p2", "6770")], "more than one", converted=1, failed=1)

    def test_missing_target_account(self):
        self.api.accounts.remove(self.account("0027"))
        self.fails(CONVERT, [convert()], "--bootstrap")


if __name__ == "__main__":
    unittest.main()

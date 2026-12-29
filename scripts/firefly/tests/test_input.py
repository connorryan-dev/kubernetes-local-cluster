import json
import random
import unittest

from helpers import TOKEN, load, row

fi = load("firefly-import")


def parse(rows, fmt="json"):
    return fi.parse_rows(json.dumps(rows) if fmt == "json" else rows, fmt)


class Arguments(unittest.TestCase):
    def test_accepts_the_allowlist(self):
        o = fi.parse_options("--dry-run --format json --month 2026-12".split())
        self.assertEqual((o.dry_run, o.mode, o.fmt, o.month), (True, "--format", "json", "2026-12"))
        self.assertEqual(fi.parse_options(["--bootstrap"]).mode, "--bootstrap")

    def test_rejects_everything_else(self):
        for bad in ["", "ls", "--format", "--format xml", "--format=json", "--month 2026-13 --format json",
                    "--month 2026-1 --format json", "--format json extra", "--format json --format csv",
                    "--dry-run --dry-run --format json", "--dry-run", "--bootstrap --format json",
                    "--bootstrap --month 2026-12", "--form json", "-- --bootstrap"]:
            with self.subTest(bad), self.assertRaises(fi.InputError):
                fi.parse_options(bad.split())

    def test_ssh_command_wins_over_argv(self):
        env = {"SSH_ORIGINAL_COMMAND": "--dry-run --format csv"}
        self.assertEqual(fi.requested_args(["--bootstrap"], env), (["--dry-run", "--format", "csv"], True))
        self.assertEqual(fi.requested_args(["--bootstrap"], {}), (["--bootstrap"], False))

    def test_ssh_command_rejects_shell_syntax(self):
        for bad in ["--bootstrap; rm -rf /", "$(id)", "`id`", "--format json|sh", "--format json\n--bootstrap",
                    "scp -t /tmp", "--format 'json'", "a" * 500]:
            with self.subTest(bad), self.assertRaises(fi.InputError):
                fi.parse_options(fi.requested_args([], {"SSH_ORIGINAL_COMMAND": bad})[0])


class Stdin(unittest.TestCase):
    def test_first_line_is_the_token(self):
        self.assertEqual(fi.split_input((TOKEN + "\r\n[]\n").encode(), None), (TOKEN, "[]\n"))

    def test_environment_token_leaves_stdin_alone(self):
        self.assertEqual(fi.split_input(b"[]", TOKEN), (TOKEN, "[]"))

    def test_bad_token_is_not_echoed(self):
        for bad in [b"", b"short\n[]", b"has spaces in it and is long enough\n[]"]:
            with self.assertRaises(fi.InputError) as caught:
                fi.split_input(bad, None)
            self.assertNotIn("spaces in it", str(caught.exception))

    def test_size_limit(self):
        import io
        with self.assertRaises(fi.InputError):
            fi.read_limited(io.BytesIO(b"x" * (fi.MAX_BYTES + 1)))
        self.assertEqual(fi.read_limited(io.BytesIO(b"abc")), b"abc")


class Rows(unittest.TestCase):
    def assertRejected(self, data, text, fmt="json"):
        with self.assertRaises(fi.InputError) as caught:
            parse(data, fmt)
        self.assertIn(text, str(caught.exception))

    def test_json_and_csv_agree(self):
        header = "source_account,external_id,date,amount,direction,description,merchant,category,pending\n"
        line = "6938,plaid-1,2026-12-05,12.34,out,Sample purchase,Sample Shop,Shopping,false\n"
        self.assertEqual(parse([row()]), parse(header + line, "csv"))

    def test_json_numbers_keep_their_digits(self):
        self.assertEqual(parse([row(amount=1234567.1)])[0].amount, "1234567.10")

    def test_each_bad_field(self):
        cases = [("source_account", "9999"), ("source_account", None), ("external_id", None),
                 ("external_id", "has space"), ("date", "12/05/2026"), ("date", "2026-02-30"),
                 ("amount", "-5"), ("amount", "0"), ("amount", "1.234"), ("amount", "1e3"), ("amount", "NaN"),
                 ("direction", "debit"), ("description", None), ("description", "x" * 1001),
                 ("merchant", "x" * 256), ("kind", "gift"), ("pending", "maybe"), ("pending", None),
                 ("currency", "EUR"), ("transfer_account", "6946")]
        for field, value in cases:
            with self.subTest(field=field, value=value):
                self.assertRejected([row(**{field: value})], "row 1: " + field)

    def test_reports_every_bad_row_without_values(self):
        with self.assertRaises(fi.InputError) as caught:
            parse([row(amount="secret-value"), row(external_id="b"), row(external_id="c", date="nope")])
        text = str(caught.exception)
        self.assertIn("row 1: amount", text)
        self.assertIn("row 3: date", text)
        self.assertNotIn("secret-value", text)

    def test_unknown_fields_are_not_repeated(self):
        self.assertRejected([row(typo="x")], "row 1: unknown field")
        line = "6938,p1,2026-12-05,5.00,out,ZELLE ACCT 000123456789,,,false\n"
        for text in ("", line, line * 2, "date,date\n", "amount\n1,2\n"):
            with self.subTest(text), self.assertRaises(fi.InputError) as caught:
                fi.parse_rows(text, "csv")
            self.assertNotIn("ZELLE", str(caught.exception))

    def test_transfer_and_refund_rules(self):
        self.assertRejected([row(kind="transfer")], "transfer_account")
        self.assertRejected([row(kind="transfer", transfer_account="6938")], "transfer_account")
        self.assertRejected([row(kind="refund")], "direction")

    def test_file_level_errors(self):
        self.assertRejected([row(), row()], "duplicate external_id")
        self.assertRejected({}, "array")
        self.assertRejected(["x"], "object")
        self.assertRejected([row()] * (fi.MAX_ROWS + 1), "rows")
        for bad in ["{", "[" * 100000]:
            with self.assertRaises(fi.InputError):
                fi.parse_rows(bad, "json")
        self.assertRejected("source_account,date\n6938,2026-12-05,extra\n", "columns", "csv")

    def test_apple_ids(self):
        apple = row(source_account="apple_card", external_id=None)
        first, second, other = parse([apple, apple, {**apple, "amount": "9.99"}])
        self.assertEqual(len({first.external_id, second.external_id, other.external_id}), 3)
        self.assertTrue(first.external_id.startswith("apple-"))
        self.assertEqual([r.external_id for r in parse([{**apple, "amount": "9.99"}, apple, apple])],
                         [other.external_id, first.external_id, second.external_id])
        self.assertRejected([{**apple, "external_id": "x"}], "external_id")
        self.assertRejected([{k: v for k, v in apple.items() if k != "merchant"}], "merchant")


class Pairing(unittest.TestCase):
    def legs(self, *specs):
        rows = [row(external_id=i, source_account=s, transfer_account=t, direction=d, date=day, kind="transfer")
                for i, s, t, d, day in specs]
        return fi.pair_transfers(parse(rows))

    def test_pairs_both_sides(self):
        (t,) = self.legs(("in", "2409", "6938", "in", "2026-12-07"), ("out", "6938", "2409", "out", "2026-12-05"))
        self.assertEqual((t.out_leg.external_id, t.in_leg.external_id), ("out", "in"))
        self.assertEqual((t.from_key, t.to_key), ("6938", "2409"))

    def test_finds_the_most_pairs_with_the_smallest_gap(self):
        def best(outs, ins):
            if not outs:
                return 0, 0
            options = [best(outs[1:], ins)]
            for i, day in enumerate(ins):
                if abs(day - outs[0]) <= fi.TRANSFER_DAYS:
                    count, gap = best(outs[1:], ins[:i] + ins[i + 1:])
                    options.append((count + 1, gap - abs(day - outs[0])))
            return max(options)
        picker = random.Random(3)
        for _ in range(200):
            outs, ins = ([picker.randint(1, 20) for _ in range(picker.randint(0, 4))] for _ in range(2))
            found = self.legs(*[("o%d" % n, "6938", "2409", "out", "2026-12-%02d" % d) for n, d in enumerate(outs)],
                              *[("i%d" % n, "2409", "6938", "in", "2026-12-%02d" % d) for n, d in enumerate(ins)])
            gaps = [fi.days_apart(t.out_leg.date, t.in_leg.date) for t in found if t.out_leg and t.in_leg]
            self.assertEqual((len(gaps), -sum(gaps)), best(outs, ins), (outs, ins))

    def test_too_far_apart_or_same_direction_stay_single(self):
        self.assertEqual(len(self.legs(("a", "6938", "2409", "out", "2026-12-01"),
                                       ("b", "2409", "6938", "in", "2026-12-07"))), 2)
        self.assertEqual(len(self.legs(("a", "6938", "2409", "out", "2026-12-01"),
                                       ("b", "6938", "2409", "out", "2026-12-01"))), 2)

    def test_two_equal_payments_make_two_transfers(self):
        found = self.legs(("a", "6938", "2409", "out", "2026-12-01"), ("b", "6938", "2409", "out", "2026-12-04"),
                          ("c", "2409", "6938", "in", "2026-12-02"), ("d", "2409", "6938", "in", "2026-12-05"))
        self.assertEqual([(t.out_leg.external_id, t.in_leg.external_id) for t in found], [("a", "c"), ("b", "d")])


if __name__ == "__main__":
    unittest.main()

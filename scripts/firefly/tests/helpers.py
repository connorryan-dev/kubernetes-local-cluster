"""Shared test helpers: load the extension-less scripts and fake the Firefly API."""
import contextlib
import importlib.machinery
import importlib.util
import json
import re
import sys
import threading
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

SCRIPTS = Path(__file__).resolve().parent.parent
TOKEN = "test-token-0123456789-abcdefghij"


def load(name):
    module_name = name.replace("-", "_")
    loader = importlib.machinery.SourceFileLoader(module_name, str(SCRIPTS / name))
    spec = importlib.util.spec_from_loader(module_name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    sys.dont_write_bytecode = True
    loader.exec_module(module)
    return module


def row(**changes):
    base = {
        "source_account": "6938",
        "external_id": "plaid-1",
        "date": "2026-12-05",
        "amount": "12.34",
        "direction": "out",
        "description": "Sample purchase",
        "merchant": "Sample Shop",
        "category": "Shopping",
        "pending": False,
    }
    return {k: v for k, v in {**base, **changes}.items() if v is not None}


class FakeFirefly:
    """Just enough of the API to exercise the script. State is plain lists."""

    def __init__(self):
        self.accounts, self.categories, self.budgets, self.transactions = [], [], [], []
        self.writes = []
        self.fail_next = None  # (status, body): returned instead of storing
        self.drop_after_store = False  # store, then answer 502 (lost reply)
        self.ignore_updates = False  # answer 200 to a PUT but change nothing, as Firefly sometimes does
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.url = "http://127.0.0.1:%d" % self.server.server_port
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    @contextlib.contextmanager
    def forward(self, *_args, **_kwargs):
        yield self.url

    def count(self, query):
        ext, ref = query.get("external_identifier"), query.get("internal_reference")
        return sum((ext is not None and t.get("external_id") == ext[0])
                   + (ref is not None and t.get("internal_reference") == ref[0])
                   for t in self.transactions)

    def get(self, path, query):
        if path == "/health":
            return 200, {}
        if path == "/api/v1/about/user":
            return 200, {"data": {}}
        if path == "/api/v1/search/transactions/count":
            return 200, {"count": self.count(query)}
        if path == "/api/v1/accounts":
            kind = query["type"][0]
            wanted = {"asset": "asset", "liabilities": "liabilities"}[kind]
            day = query.get("date", ["9999-12-31"])[0]
            return 200, self.page([self.account(a, day) for a in self.accounts if a["type"] == wanted], query)
        if path == "/api/v1/search/transactions":
            wanted = re.fullmatch(r'external_id_is:"([A-Za-z0-9_-]+)"', query["query"][0]).group(1)
            # Only the matching part of a split, so the script can't rely on seeing the others here.
            return 200, self.groups([t for t in self.transactions if t.get("external_id") == wanted])
        match = re.fullmatch(r"/api/v1/transactions/(\d+)", path)
        if match:
            return 200, {"data": self.groups([t for t in self.transactions if t["id"] == match.group(1)])["data"][0]}
        if path == "/api/v1/categories":
            return 200, self.page(self.categories, query)
        if path == "/api/v1/budgets":
            return 200, self.page(self.budgets, query)
        match = re.fullmatch(r"/api/v1/accounts/(\d+)/transactions", path)
        if match:
            found = [t for t in self.transactions if query["type"][0] in ("all", t["type"])
                     and match.group(1) in (t.get("source_id"), t.get("destination_id"))
                     and query["start"][0] <= t["date"][:10] <= query["end"][0]]
            return 200, self.groups(found)
        return 404, {"message": "not found"}

    @staticmethod
    def groups(transactions):
        base = {"source_id": None, "destination_id": None, "internal_reference": None, "reconciled": False}
        ids = list(dict.fromkeys(t["id"] for t in transactions))
        data = [{"id": i, "attributes": {"transactions": [{**base, **t} for t in transactions if t["id"] == i]}}
                for i in ids]
        return {"data": data, "meta": {"pagination": {"total_pages": 1}}}

    def account(self, a, day):
        """The account as the API shows it, with its balance at the end of a day."""
        opening, start = a.get("opening_balance"), (a.get("opening_balance_date") or "")[:10]
        total = Decimal(opening) if opening and start <= day else Decimal(0)
        for t in self.transactions:
            if t["date"][:10] <= day:
                total += Decimal(t["amount"]) * ((t.get("destination_id") == a["id"]) - (t.get("source_id") == a["id"]))
        return {"account_number": None, "account_role": None, "currency_code": "USD", "include_net_worth": True,
                **a, "current_balance": "%.2f" % total, "opening_balance": opening,
                "opening_balance_date": start + "T00:00:00-05:00" if start else None}

    @staticmethod
    def page(items, query):
        size, page = 2, int(query.get("page", ["1"])[0])  # small pages on purpose
        data = [{"id": i["id"], "attributes": i} for i in items[(page - 1) * size:page * size]]
        return {"data": data, "meta": {"pagination": {"total_pages": max(1, -(-len(items) // size))}}}

    def post(self, path, body):
        store = {"/api/v1/accounts": self.accounts, "/api/v1/categories": self.categories,
                 "/api/v1/budgets": self.budgets}.get(path)
        if store is not None:
            store.append({**body, "id": str(len(store) + 1)})
            return 200, {"data": {}}
        if path == "/api/v1/transactions":
            if self.fail_next:
                answer, self.fail_next = self.fail_next, None
                return answer
            item = body["transactions"][0]
            self.transactions.append({**item, "id": str(len(self.transactions) + 1),
                                      "transaction_journal_id": str(len(self.transactions) + 100)})
            return (502, {"message": "lost"}) if self.drop_after_store else (200, {"data": {}})
        return 404, {}

    def put(self, path, body):
        group = path.rsplit("/", 1)[1]
        if self.ignore_updates:
            return 200, {"data": {}}
        if path.startswith("/api/v1/accounts/"):
            self.accounts = [{**a, **body} if a["id"] == group else a for a in self.accounts]
            return 200, {"data": {}}
        change = body["transactions"][0]
        self.transactions = [{**t, **change} if t["id"] == group else t for t in self.transactions]
        return 200, {"data": {}}

    def _handler(fake):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def answer(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def authorized(self, path):
                if path == "/health" or self.headers.get("Authorization") == "Bearer " + TOKEN:
                    return True
                self.answer(401, {"message": "Unauthenticated"})
                return False

            def do_GET(self):
                url = urlparse(self.path)
                if self.authorized(url.path):
                    self.answer(*fake.get(url.path, parse_qs(url.query)))

            def write(self, method):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.authorized(self.path):
                    fake.writes.append((self.command, self.path, body))
                    self.answer(*method(self.path, body))

            def do_POST(self):
                self.write(fake.post)

            def do_PUT(self):
                self.write(fake.put)

        return Handler

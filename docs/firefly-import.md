# Firefly III: monthly import and backups

The Finance bot (a Linux box on the tailnet) sends a month of transactions to the Mac mini over
SSH. `scripts/firefly/firefly-import` checks them and posts them to Firefly III through a
temporary port-forward on `127.0.0.1`. Firefly is never exposed.

## Access

### Firefly token

In Firefly, open **Options > Profile > OAuth** and create a **Personal Access Token**. Firefly
tokens have no scopes: this one can do everything your user can, including delete. Keep it only in
the Finance bot's own secret store. It is sent as the first line of stdin and is never stored on
the mini. To revoke it, delete it on the same page.

### SSH key

The bot's key is one line in `/Users/connor/.ssh/authorized_keys` on the mini:

```
command="/Users/connor/bin/firefly-import",no-pty,no-port-forwarding,no-agent-forwarding,no-X11-forwarding ssh-ed25519 AAAA... grokbot-box-finance
```

It can only run the import script. A shell, `scp` and tunnels are refused. Don't loosen these
options. To revoke the key, run this on the mini:

```bash
sed -i '' '/grokbot-box-finance/d' ~/.ssh/authorized_keys
```

## Install or update the script

The script is installed as a copy, so changing a checkout never changes what the bot's key runs.
From the root of a reviewed checkout on the MacBook:

```bash
ssh connor@100.123.24.88 'mkdir -p /Users/connor/bin'
scp scripts/firefly/firefly-import connor@100.123.24.88:/Users/connor/bin/firefly-import.new
ssh connor@100.123.24.88 'cd /Users/connor/bin && chmod 755 firefly-import.new && mv firefly-import.new firefly-import'
```

It needs only the mini's `/usr/bin/python3` and `/opt/homebrew/bin/kubectl`.

## Running it

From the bot, always with a dry run first:

```bash
send() { printf '%s\n' "$FIREFLY_TOKEN"; cat "$1"; }

send transactions.json | ssh connor@100.123.24.88 --dry-run --format json --month 2026-12
send transactions.json | ssh connor@100.123.24.88 --format json --month 2026-12
```

One-time setup of accounts, categories and budgets. It is safe to repeat and never changes what
already exists:

```bash
printf '%s\n' "$FIREFLY_TOKEN" | ssh connor@100.123.24.88 --dry-run --bootstrap
printf '%s\n' "$FIREFLY_TOKEN" | ssh connor@100.123.24.88 --bootstrap
```

By hand on the mini, the token can come from the environment instead:

```bash
read -rs FIREFLY_TOKEN && export FIREFLY_TOKEN
/Users/connor/bin/firefly-import --dry-run --format csv < transactions.csv
unset FIREFLY_TOKEN
```

| Option | Meaning |
|---|---|
| `--format json` or `--format csv` | Import transactions from stdin |
| `--month YYYY-MM` | Skip rows outside this month |
| `--bootstrap` | Create missing accounts, categories and budgets |
| `--dry-run` | Show what would happen and write nothing to Firefly |

The last line is a summary:

```
summary: created=41 duplicate=0 pending=2 out-of-month=3 flagged=1 failed=0
```

| Exit code | Meaning |
|---|---|
| 0 | Nothing failed. Check `flagged`: those rows were **not** imported |
| 1 | At least one row or request failed. Fix the cause and run the same file again |
| 2 | Bad arguments, input, token or setup. No transactions were posted |

Logs are in `/Users/connor/firefly-import/logs/` on the mini. They hold row numbers, transaction
IDs and results, but no token and no descriptions.

## Input

A JSON array of objects, or a CSV file with a header, up to 5 MB and 5,000 rows. One invalid row
rejects the whole file.

| Field | Required | Value |
|---|---|---|
| `source_account` | yes | Account key from the table below |
| `external_id` | yes, but empty for `apple_card` | Plaid `transaction_id` |
| `date` | yes | `YYYY-MM-DD` |
| `amount` | yes | Positive, at most 2 decimals, such as `12.34` |
| `direction` | yes | `out` when money leaves the account or a card is charged, `in` when it arrives |
| `description` | yes | Up to 1,000 characters |
| `merchant` | `apple_card` only | Up to 255 characters. Defaults to the description |
| `category` | no | One of the categories below. Any other value flags the row |
| `kind` | no | `normal` (default), `refund` or `transfer` |
| `transfer_account` | for `transfer` | Key of the other account |
| `pending` | yes | `true` or `false` |
| `currency` | no | `USD` |

```json
[
  {"source_account": "6938", "external_id": "plaidExample1", "date": "2026-12-05", "amount": "54.10",
   "direction": "out", "description": "GROCERY STORE 123", "merchant": "Grocery Store",
   "category": "Groceries", "pending": false},
  {"source_account": "6938", "external_id": "plaidExample2", "date": "2026-12-20", "amount": "300.00",
   "direction": "out", "description": "CARD PAYMENT", "kind": "transfer", "transfer_account": "2409",
   "pending": false}
]
```

**Plaid signs are the other way round:** a positive Plaid amount is money going out, so it becomes
`direction: out`.

Categories: Groceries, Dining, Transport, Subscriptions, Utilities, Software/SaaS, Cloud,
Shopping, Travel, Health, Income, Transfers. Spending in Groceries, Dining, Shopping and
Software/SaaS also goes to the budget of the same name.

### Apple Card

Convert the Wallet export:

| Wallet column | Field |
|---|---|
| Transaction Date | `date` |
| Description | `description` |
| Merchant | `merchant` |
| Amount (USD) | `amount` without the sign, and `direction` |
| Type | `kind`: payments are `transfer`, refunds are `refund` |

The export has no IDs, so the script makes one from the date, amount, direction, merchant and the
row's position among identical rows. **Always export whole months.** If part of a day is missing,
two identical purchases can be mistaken for one.

### Transfers, refunds and pending rows

- **Transfers between your own accounts**, including card payments, need `kind: transfer`. Send
  both sides when you have them. The script joins sides with the same amount up to 5 days apart
  into one transfer, even when they arrive in different months.
- **Refunds** become deposits from the merchant with the tag `refund`.
- **Pending rows** are skipped, because Plaid gives the posted transaction a new ID. They are
  imported by a later run, once posted. On the 1st some of last month is still pending, so also
  send the month before that again.

### Running a month again

This is safe. Each ID is looked up in Firefly first, including on deleted transactions, so a
transaction you delete in Firefly stays deleted. Edits you make in Firefly are never overwritten.

## Accounts

| Key | Firefly account | Type | Tag |
|---|---|---|---|
| `6938` | PNC Spend | Asset | personal |
| `6946` | PNC Reserve | Asset, savings | personal |
| `2409` | Discover it | Asset, credit card | personal |
| `6673` | Venture | Asset, credit card | personal |
| `apple_card` | Apple Card | Asset, credit card | personal |
| `1804` | Mercury Credit | Asset, credit card | business |
| `5748` | Mercury Checking | Asset | business |
| `9441` | Mercury Savings | Asset, savings | business |
| `7825` | Individual Cash Account | Asset | personal |

Accounts are matched by account number, then by name, so you can rename them if you keep the
number. Every imported transaction has the tag `finance-bot` plus `personal` or `business`.

Credit cards are asset accounts, not liabilities, because Firefly has no transfers between an
asset and a liability. A card payment would be a withdrawal and count as spending twice.

Bootstrap sets no opening balances. Enter them in Firefly, or balances will be off.

## Backups

| Copy | Where | How |
|---|---|---|
| Live database | NAS Postgres | |
| Weekly dump | Mini, PVC `firefly-backup`, newest 12 | CronJob `firefly-backup`, Sundays 04:00 |
| Off-mini copy | MacBook, `~/Library/Application Support/firefly-backups/`, newest 26 | launchd, Sundays 10:00 and at login |
| First manual dump | Mini, `/Users/connor/firefly-backups/` | Copied by hand on 2026-12-28 |

Attachments are not in the dumps. `APP_KEY` isn't either: it is in the MacBook login Keychain, see
[secrets.md](secrets.md).

Install the MacBook copy from the repo root:

```bash
mkdir -p ~/.local/bin
install -m 755 scripts/firefly/pull-backups ~/.local/bin/firefly-pull-backups
cp scripts/firefly/com.connorryan.firefly-backup-pull.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.connorryan.firefly-backup-pull.plist
```

It uses your own SSH access to the mini and only reads there. A failed run is normal while
travelling; you get a notification when the newest copy is over 9 days old or a copy is damaged.
The log is `~/Library/Logs/firefly-backup-pull.log`.

### Restore

This replaces everything in the `firefly` database. The NAS Postgres also hosts the Bentra
databases, so check the database name. Take a dump of the current state first.

```bash
flux --context kind-desktop suspend kustomization apps
kubectl --context kind-desktop -n firefly scale deployment/firefly --replicas=0

PGPASSWORD="$(security find-generic-password -s firefly-iii -a DB_PASSWORD -w)" \
  pg_restore --clean --if-exists --no-owner --exit-on-error \
  -h 192.168.0.183 -p 5433 -U firefly -d firefly firefly-YYYYMMDD-HHMMSS.dump

kubectl --context kind-desktop -n firefly scale deployment/firefly --replicas=1
flux --context kind-desktop resume kustomization apps
```

`pg_restore` must be version 17 or newer, and the MacBook must be on the home network.

## Possible later option

The Firefly III Data Importer can pull bank data through SimpleFIN without the bot. It is not
set up here.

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

From the bot, always with a dry run first. The `--` before the options is needed, or `ssh` reads
them as its own:

```bash
send() { printf '%s\n' "$FIREFLY_TOKEN"; cat "$1"; }

send transactions.json | ssh connor@100.123.24.88 -- --dry-run --format json --month 2026-12
send transactions.json | ssh connor@100.123.24.88 -- --format json --month 2026-12
```

One-time setup of accounts, categories and budgets. It is safe to repeat and never changes what
already exists:

```bash
printf '%s\n' "$FIREFLY_TOKEN" | ssh connor@100.123.24.88 -- --dry-run --bootstrap
printf '%s\n' "$FIREFLY_TOKEN" | ssh connor@100.123.24.88 -- --bootstrap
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
| `--list-accounts` | Show accounts and balances, see [below](#fixing-balances-and-transfers) |
| `--set-opening-balances` | Set opening balances from stdin |
| `--sync-balances` | Match investment accounts to their real balance |
| `--convert-transfers` | Turn withdrawals into transfers |
| `--dry-run` | Show what would happen and write nothing to Firefly |

Use exactly one mode per run. The last line is a summary:

```
summary: created=41 duplicate=0 pending=2 out-of-month=3 flagged=1 failed=0
```

| Exit code | Meaning |
|---|---|
| 0 | Nothing failed. Check `flagged`: those rows were **not** imported |
| 1 | At least one row or request failed, or an ID was not found. Fix the cause and run the same file again |
| 2 | Bad arguments, input, token or setup. No transactions were posted |

Logs are in `/Users/connor/firefly-import/logs/` on the mini. They hold row numbers, transaction
IDs, account keys and results, but no token, descriptions or balances.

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
| `0027` | Fidelity Brokerage | Asset, savings | personal |
| `6770` | Fidelity Roth IRA | Asset, savings | personal |
| `9253` | Kroger 401(k) | Asset, savings | personal |
| `3948` | YipIt 401(k) | Asset, savings | personal |

Firefly has no account type for investments. The savings role only affects grouping and keeps them
apart from checking accounts.

Accounts are matched by account number, then by name, so you can rename them if you keep the
number. Every imported transaction has the tag `finance-bot` plus `personal` or `business`.

Credit cards are asset accounts, not liabilities, because Firefly has no transfers between an
asset and a liability. A card payment would be a withdrawal and count as spending twice.

Bootstrap sets no opening balances. Use `--set-opening-balances`, or balances will be off.

## Fixing balances and transfers

These modes take a JSON array on stdin after the token, never CSV. One invalid row rejects the
whole file. Running the same file again changes nothing.

```bash
{ printf '%s\n' "$FIREFLY_TOKEN"; cat balances.json; } | ssh connor@100.123.24.88 -- --dry-run --set-opening-balances
{ printf '%s\n' "$FIREFLY_TOKEN"; cat balances.json; } | ssh connor@100.123.24.88 -- --set-opening-balances
```

When setting up, use this order, because each step changes the balances the next one reads:
`--bootstrap`, `--convert-transfers`, `--set-opening-balances`, `--sync-balances`. Take a
[backup](#backups) first: a converted transaction loses its original payee.

### `--list-accounts`

Read-only, and needs only the token:

```bash
printf '%s\n' "$FIREFLY_TOKEN" | ssh connor@100.123.24.88 -- --list-accounts
```

Lists asset and liability accounts with their type, key, current balance, opening balance and
whether they count in net worth. Accounts the script doesn't know have the key `unknown`. Payees
are left out.

### `--set-opening-balances`

```json
[
  {"account": "6938", "date": "2026-01-01", "amount": "1234.56"},
  {"account": "2409", "date": "2026-01-01", "amount": "310.00"}
]
```

`amount` is never negative. For a credit card it is the amount **owed**, which the script stores as
a negative balance. The amount is the balance before any transaction on that date.

If an account's imported history starts later than that date, use the real balance today minus the
current balance in `--list-accounts`, taken while no opening balance is set. For a card, that is
the amount owed today plus the balance shown (which is negative when money is owed).

Firefly ignores an opening balance of 0, so to remove one, clear it in Firefly.

### `--sync-balances`

```json
[{"account": "0027", "date": "2026-12-28", "balance": "50000.00"}]
```

Only for `0027`, `6770`, `9253` and `3948`, whose value also moves with the market. The script
compares `balance` with Firefly at the end of that date and posts the difference to or from
"Market value adjustment", with the category "Investment gains" and the ID `sync-<account>-<date>`.

- The account needs an opening balance first. If it really started at 0, add `"from_zero": true` to
  every row for that account instead.
- Always import a period before syncing it, and sync dates in order. A transaction imported later
  for an already synced date counts twice until you sync a newer date.
- There is one adjustment per account and date, and a deleted one is not posted again. To correct a
  balance, sync a later date. Rows older than the newest adjustment fail if they would change it.
- Once an account is synced, changing its opening balance or converting an older withdrawal into it
  fails. Delete its adjustments in Firefly first, then sync a later date.
- Gains count as income and losses as spending in Firefly's reports. Payroll contributions to a
  401(k) look like gains unless they are imported as transactions.

### `--convert-transfers`

```json
[{"external_id": "plaidExample1", "transfer_account": "0027"}]
```

Turns a withdrawal into a transfer from its account to `transfer_account`, with the category
Transfers. The date, amount, description, ID and tags stay the same. Existing transfers are skipped.
Deposits, split or reconciled transactions fail, and so does a withdrawal whose other side is
already in the target account.

To avoid needing this, import such payments with `kind: transfer`.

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

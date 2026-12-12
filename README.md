# OmniScore

**Multi-Tenant Customer Valuation, Segmentation & Campaign Targeting Service**
Database Systems I (Fall 2026) — term project.

A subscribing company uploads its own customer and transaction data as CSV, maps its column
headers to the system's canonical fields, scores those customers with its own weighting
model, and receives action segments back.

```
upload CSV  →  map columns  →  validate  →  score  →  targeting decision
 datasets     column_mappings   (BR-04)    score_runs   v_customer_target
```

The output is one row per customer answering three questions:

| Question | Columns |
|---|---|
| How valuable is this person? | `uvs`, `segment_name` |
| How often to advertise, with what budget? | `ad_frequency_per_month`, `budget_tier` |
| What to advertise? | `focus_category_label`, `focus_affinity` |

`advertisable` folds in the two hard gates — missing marketing consent, or a segment with
no budget. A row where it is false never reaches an exported list.

The system names the **category**, not the individual product: the subscriber knows its own
catalogue. A product layer was built and deliberately rejected (change log CL-11, in the
final report).

## Two levels of "customer"

| Term | Meaning |
|---|---|
| **client** | The subscribing company. Uploads data, receives results. |
| **customer** | A person inside the client's uploaded dataset. The thing being scored. |

## Layout

```
sql/                        run in this order: 01 -> 04 -> 02, then 03 / 05 at will
  01_schema_ddl.sql         creates database `omniscore` (utf8mb4): 12 tables, 12 triggers,
                            1 procedure, 2 generated-column unique keys, 22 FK, 54 CHECK
  02_data_seed.sql          persona-based demo data (GENERATED -- see scripts/generate_seed.py)
  03_business_queries.sql   15 queries: JOINs, HAVING, subqueries, CTEs, window functions,
                            recursive CTE, gapless-numbering audit -- each labelled
  04_views.sql              9 views -- every derived value, KVKK masking, the output view
  05_constraint_tests.sql   29 deliberate violations; ends in ROLLBACK, leaves no trace
engine/                     scoring engine -- runs with or without the web app
  db.py                     PyMySQL connection wrapper, MySQL error numbers
  features.py               reads the view layer (no arithmetic)
  scoring.py valuation.py segments.py   pure functions: churn, propensity, RFM, UVS, segment
  run.py                    opens a run under the BR-08 quota lock (FOR UPDATE), writes scores
app/                        FastAPI + Jinja2 + HTMX client (Lab 2 endpoint map)
  main.py                   app, routers, lifespan
  db.py                     connection pool (health-checked)
  service.py                TIER-2 INTERFACE -- the only module that runs SQL
  errors.py                 MySQL error number + constraint name -> Turkish message
  ingest.py                 CSV parsing, column transform rules
  routes/                   aboneler · veri_yukleme · musteriler · skorlama · model · dashboard · api
  templates/ static/vendor/ HTML; Tailwind, HTMX, Chart.js vendored (no CDN at demo time)
scripts/
  reset_db.sh               clean install: schema -> views -> seed -> first engine run
  generate_seed.py          writes sql/02_data_seed.sql (random.seed(42))
  race_demo.py              BR-08 control experiment: without lock vs FOR UPDATE
  uat_env.sh  uat_run.py    UAT: start 3 app instances, run 12 scenarios over HTTP
  gen_data_dictionary.py  gen_erd.py   documentation generated from the live schema
docs/                       created by the scripts above (data dictionary, ERD, UAT report)
```

The design documentation — traceability matrix, normalization proofs, ERD, schema evolution
log, AI audit — is in the submitted final report, `Squad_11_FinalReport.pdf`.

## Running it

The database is **MySQL 8.4 (InnoDB, utf8mb4)**. Either use an installed MySQL server with
MySQL Workbench, or the container below; the application only needs a connection string.

### Option A — MySQL Workbench (as at the defence)

1. Open a connection to your MySQL 8.x server (`root`, port 3306).
2. *File → Open SQL Script* → `sql/01_schema_ddl.sql` → execute all (⚡). It drops and
   recreates the `omniscore` database, so it is safe to run repeatedly.
3. Same for `sql/04_views.sql`, then `sql/02_data_seed.sql`.
4. Optional: `sql/03_business_queries.sql` (result tabs), `sql/05_constraint_tests.sql`
   (last result grid: **29 passed, 0 failed**).

All scripts run with Workbench's default *safe updates* mode on.

### Option B — container + script

```bash
# once
docker run -d --name omniscore-mysql -e MYSQL_ROOT_PASSWORD=omni -e TZ=Europe/Istanbul \
    -p 127.0.0.1:3306:3306 mysql:8.4 \
    --character-set-server=utf8mb4 --collation-server=utf8mb4_0900_as_cs
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

# clean install -- the sequence run at the defence (stops at the first error)
scripts/reset_db.sh                      # 01 -> 04 -> 02 -> python -m engine.run
```

`reset_db.sh` runs exactly the documented sequence by hand:

```bash
export MYSQL_PWD=omni
M="docker exec -i -e MYSQL_PWD omniscore-mysql mysql -uroot --default-character-set=utf8mb4"
$M < sql/01_schema_ddl.sql
$M < sql/04_views.sql
$M < sql/02_data_seed.sql
.venv/bin/python -m engine.run           # first scoring run for every subscriber
```

### Application

```bash
.venv/bin/uvicorn app.main:app --reload  # UI: http://localhost:8000   API contract: /docs
```

Another server: `export OMNISCORE_DSN=mysql://user:password@host:3306/omniscore`.

### Verification

```bash
$M --table < sql/05_constraint_tests.sql # 29 / 29 PASS, row counts unchanged
$M --table < sql/03_business_queries.sql # 15 queries; Q15 must report GAPLESS
.venv/bin/python scripts/race_demo.py    # unlocked 5006/5000 vs locked 4988/5000
scripts/uat_env.sh && .venv/bin/python scripts/uat_run.py   # 12 / 12 -> docs/uat_report.md
scripts/uat_env.sh stop && scripts/reset_db.sh              # UAT changes data: rebuild after
```

### Demo switches

| Variable | Effect |
|---|---|
| `OMNISCORE_DSN` | Database connection string (default `mysql://root:omni@127.0.0.1:3306/omniscore`). |
| `OMNISCORE_RUN_HOLD=4` | Keeps every run `running` for 4 s, so BR-09 and the two-tab quota race can be shown live. |

The seed leaves subscriber 3 (Sayfa Kitabevi, free plan) with exactly **30 rows** of quota after
the first engine run, and it has 18 customers: one more run fits, two do not. Open the scoring
screen for that subscriber in two tabs and press the button in both.

Regenerate the documentation after any schema change:

```bash
.venv/bin/python scripts/gen_data_dictionary.py
.venv/bin/python scripts/gen_erd.py
```

## What the database refuses, and what the user sees

The application never shows a raw MySQL error. `app/errors.py` reads the error number and the
constraint name from the message and chooses a Turkish sentence; the number and name stay in
small print so a message can be traced to its DDL line.

| MySQL error | Meaning | Example in the UI |
|---|---|---|
| 1062 | duplicate key | same `external_ref` twice (BR-01); a second running score run (BR-09) |
| 1451 | row is referenced | deleting a segment that historical scores point at |
| 1452 | no parent row | a transaction for a customer that does not exist |
| 3819 | CHECK violated | model weights that do not sum to 1.000 (BR-12) |
| 1644 | trigger `SIGNAL` | validating a dataset with unmapped mandatory fields (BR-04); editing an export document (BR-16) |

## Design rules this schema follows

- **No stored calculated fields** (Conger, *Hands-On Database* 2nd ed., p.55). Order totals,
  lifetime value, margin, quota consumption — and even the export document number — are views
  or `VIRTUAL` generated columns. The one exception, `customer_scores`, is a run-stamped
  snapshot: a November score cannot be recomputed from today's data, so it is a measurement,
  not a derivation.
- **Every rule at the lowest tier that can hold it.** 16 business rules: 8 plain constraints,
  3 triggers, 4 views / calculation policy with database backing, 1 row lock
  (traceability matrix in the final report).
- **CASCADE loses data, RESTRICT protects it.** CASCADE for derived and personal data,
  RESTRICT for audit trails, legal records and lookup tables.
- **Personal data is minimised.** No national ID, no card number is stored; lists show masked
  names and e-mails; an exported file carries only a SHA-256 of the e-mail (BR-15). Every export
  is an immutable, gaplessly numbered legal record (BR-16).

## Status

| Milestone | Deliverable | State |
|---|---|---|
| M1 | Business rules, entity dictionary, ERD, Assignment 1 report | done |
| M2 | Normalization proofs, DDL, Lab 2 ERD report | done |
| M3 | Seed data, business queries, scoring engine, FastAPI app, constraint tests, UAT | done |
| Lab 3 | MySQL 8.4 migration, KVKK masking, gapless legal numbering, 15 queries, final report | done — 29/29 constraint tests, 12/12 UAT |
| Defence | Live walkthrough in MySQL Workbench + app | Monday 14 December 2026, 09:00 |

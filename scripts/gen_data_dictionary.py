#!/usr/bin/env python3
"""Veri sozlugunu CANLI semadan uretir -> docs/data_dictionary.md

Amac: DDL ile dokuman arasinda sapma imkansiz olsun. Semayi degistirince
bu betigi tekrar calistir; elle duzenleme yapma.

Kullanim:  .venv/bin/python scripts/gen_data_dictionary.py
Gereksinim: MySQL 'omniscore' veritabani guncel (scripts/reset_db.sh).
"""
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from engine import db  # noqa: E402

# Tablo basina: mimari amac + birincil anahtar gerekcesi (elle yazilan tek kisim)
NARRATIVE = {
 "clients": (
   "The subscribing company (tenant root). Every other row in the database belongs, "
   "directly or transitively, to exactly one client. This table is also the lock target "
   "that serialises the monthly quota check (BR-08).",
   "SURROGATE. The natural candidate is `company_name`, but a company can be renamed, and "
   "a primary key that changes has to be propagated to every child row."),
 "datasets": (
   "One CSV upload batch: the unit of ingestion and the audit anchor. Every customer and "
   "transaction records which upload produced it; every scoring run records which dataset "
   "it scored.",
   "SURROGATE. `(client_id, dataset_name)` is a natural candidate but is wide and would "
   "have to be carried into four child tables."),
 "column_mappings": (
   "How one upload's CSV headers were interpreted. Every subscriber names its columns "
   "differently (`musteri_mail`, `email_address`, `E-Posta`); recording the mapping makes "
   "ingestion reproducible and auditable instead of a one-off import script.",
   "SURROGATE, with the real business rule carried by two UNIQUE constraints (BR-03)."),
 "categories": (
   "The subscriber's own category tree. Category affinity feeds the propensity score, so "
   "categories must be queryable rather than a free-text label. `parent_category_id` makes "
   "this a RECURSIVE (unary) 1:N relationship.",
   "SURROGATE. `slug` is unique only within a client, so the natural candidate is the "
   "composite `(client_id, slug)` — too wide for a child foreign key."),
 "customers": (
   "The people being scored. Re-uploading the same person next month must update this row, "
   "not duplicate it — which is what `uq_customers_external` enforces (BR-01).",
   "SURROGATE. The natural candidate `(client_id, external_ref)` is the subscriber's own "
   "identifier and is outside our control."),
 "transactions": (
   "The behavioural ledger: the single source of truth from which every score is derived. "
   "Gross, cost, discount and refund are values the subscriber supplies; the net amount is "
   "NOT stored. `channel_label` is the multi-channel dimension — a subscriber selling "
   "through a marketplace, its own web store and physical shops has one dashboard per "
   "channel and none of them can answer *what is this person worth in total*. It is a "
   "free-text column rather than a lookup table because it is the subscriber's own "
   "vocabulary and serves only as a reporting breakdown; categories earn a table because "
   "they feed the affinity score and need a parent/child tree.",
   "SURROGATE, because `external_ref` is the subscriber's identifier and we cannot "
   "guarantee its format."),
 "scoring_models": (
   "Per-subscriber weights and thresholds. Thresholds are a business decision, not an "
   "engineering one: changing a VIP boundary must be an UPDATE, not a code deployment. "
   "`model_id` is stamped onto every run, so a historical score can always be traced to "
   "the parameters that produced it.",
   "SURROGATE."),
 "segments": (
   "The action buckets of one scoring model, and the advertising decision each one "
   "implies. A customer must land in exactly one segment; `priority` resolves overlap "
   "deterministically — the lowest matching priority wins, which is why high churn risk "
   "outranks a high RFM score. `ad_frequency_per_month` and `budget_tier` are what turn a "
   "label into an instruction: the whole point of the system is to replace guesswork about "
   "how often to advertise to someone with a number held as data.",
   "SURROGATE."),
 "score_runs": (
   "One execution of the scoring engine. Gives scores a time dimension and records quota "
   "consumption. Without it, a customer's score would be a derived value and storing it "
   "would violate Conger's rule.",
   "SURROGATE."),
 "export_documents": (
   "The legal record of every audience export (KVKK art. 12 / GDPR art. 5(2), accountability). "
   "Each export receives a gapless, sequential document number per subscriber per year "
   "(`EXP-2026-000001`), assigned by trigger inside the inserting transaction while the "
   "subscriber's `clients` row is held `FOR UPDATE`. Documents are immutable: UPDATE and DELETE "
   "are refused by trigger (BR-16). Only the row count is stored, never a copy of the exported "
   "personal data (data minimisation).",
   "SURROGATE. The natural key `(client_id, doc_year, doc_seq)` is kept as `uq_exports_number`; "
   "`document_no` is its human-readable rendering. `AUTO_INCREMENT` is deliberately NOT the "
   "document number: InnoDB burns a value on every rolled-back insert, which would leave gaps."),
 "export_document_segments": (
   "The segments one export document contained. An export selects several segments and a segment "
   "appears in many exports: an M:N relationship, resolved here instead of a comma-separated "
   "`segment_codes` text column (which would break 1NF). Immutable like its document; a trigger "
   "checks that each segment belongs to the scoring model of the document's run.",
   "COMPOSITE `(document_id, segment_id)` — the pair is the fact. A surrogate key would allow the "
   "same segment twice on one document."),
 "customer_scores": (
   "The run-stamped score snapshot. Resolves the M:N relationship between `score_runs` and "
   "`customers` and carries the scores as its own attributes (an associative entity). "
   "NOT a Conger violation: a score from 1 November cannot be recomputed from today's data "
   "— transactions were added, refunds posted and thresholds changed since. A value that "
   "cannot be recomputed is a measurement, not a derivation.",
   "COMPOSITE `(run_id, customer_id)` — naturally unique, and that uniqueness IS business "
   "rule BR-10: one score per customer per run. A surrogate key would have permitted the "
   "same customer to appear twice in one run."),
}

ORDER = ["clients", "datasets", "column_mappings", "categories", "customers",
         "transactions", "scoring_models", "segments", "score_runs", "customer_scores",
         "export_documents", "export_document_segments"]

MODULES = {"clients": "A — Subscriber", "datasets": "B — Data intake",
           "categories": "C — Uploaded data", "scoring_models": "D — Scoring",
           "export_documents": "E — Compliance"}


def tidy(defn):
    """information_schema.CHECK_CONSTRAINTS ciktisini okunur hale getirir."""
    t = defn.replace("`", "").replace("_utf8mb4", "").replace("\\'", "'")
    t = re.sub(r"\s+", " ", t).strip()
    # Fazla dis parantezleri soy
    while t.startswith("(") and t.endswith(")"):
        depth = 0
        balanced = True
        for i, ch in enumerate(t):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and i != len(t) - 1:
                    balanced = False
                    break
        if not balanced:
            break
        t = t[1:-1].strip()
    return t


def q(sql):
    with db.connect() as conn:
        return list(conn.execute(sql, dict_rows=True).fetchall())


def sql_type(r):
    t = r["column_type"].upper()
    if t == "TINYINT(1)":
        t = "BOOLEAN"
    extra = (r["extra"] or "").upper()
    if "AUTO_INCREMENT" in extra:
        t += " AUTO_INCREMENT"
    if "VIRTUAL GENERATED" in extra or "STORED GENERATED" in extra:
        t += " GENERATED (VIRTUAL)"
    return t


def default_of(r):
    d = r["col_default"]
    if d is None:
        return None
    if r["column_type"] == "tinyint(1)":
        return "TRUE" if d == "1" else "FALSE"
    if d == "curdate()":
        return "CURRENT_DATE"
    return d


cols = q("""
  SELECT c.TABLE_NAME AS table_name, c.ORDINAL_POSITION AS ordinal_position,
         c.COLUMN_NAME AS column_name, c.COLUMN_TYPE AS column_type,
         c.IS_NULLABLE AS is_nullable, c.COLUMN_DEFAULT AS col_default, c.EXTRA AS extra,
         c.COLUMN_COMMENT AS col_comment, c.GENERATION_EXPRESSION AS gen_expr
    FROM information_schema.COLUMNS c
    JOIN information_schema.TABLES t ON t.TABLE_NAME = c.TABLE_NAME
                                    AND t.TABLE_SCHEMA = c.TABLE_SCHEMA
   WHERE c.TABLE_SCHEMA = DATABASE() AND t.TABLE_TYPE = 'BASE TABLE'
   ORDER BY c.TABLE_NAME, c.ORDINAL_POSITION""")
for r in cols:
    r["sql_type"] = sql_type(r)
    r["col_default"] = default_of(r)
    if r["gen_expr"]:
        expr = tidy(r["gen_expr"])
        r["col_comment"] = (f"Generated: `{expr}`. " + (r["col_comment"] or "")).strip()

pks = q("""
  SELECT TABLE_NAME AS table_name, COLUMN_NAME AS column_name
    FROM information_schema.KEY_COLUMN_USAGE
   WHERE TABLE_SCHEMA = DATABASE() AND CONSTRAINT_NAME = 'PRIMARY'
   ORDER BY TABLE_NAME, ORDINAL_POSITION""")

fk_cols = q("""
  SELECT k.TABLE_NAME AS table_name, k.CONSTRAINT_NAME AS conname,
         k.COLUMN_NAME AS column_name, k.REFERENCED_TABLE_NAME AS ref_table,
         k.REFERENCED_COLUMN_NAME AS ref_column, rc.DELETE_RULE AS on_delete
    FROM information_schema.KEY_COLUMN_USAGE k
    JOIN information_schema.REFERENTIAL_CONSTRAINTS rc
      ON rc.CONSTRAINT_SCHEMA = k.TABLE_SCHEMA AND rc.CONSTRAINT_NAME = k.CONSTRAINT_NAME
   WHERE k.TABLE_SCHEMA = DATABASE() AND k.REFERENCED_TABLE_NAME IS NOT NULL
   ORDER BY k.TABLE_NAME, k.CONSTRAINT_NAME, k.ORDINAL_POSITION""")
# One entry per FOREIGN KEY constraint. A composite tenant FK
# (customer_id, client_id) -> customers (customer_id, client_id) is listed under
# its first column; the client_id part is noted, not counted as a second FK.
fks, _seen = [], {}
for r in fk_cols:
    if r["conname"] in _seen:
        _seen[r["conname"]]["tenant"] = True
        continue
    r["tenant"] = False
    _seen[r["conname"]] = r
    fks.append(r)

uqs = q("""
  SELECT tc.TABLE_NAME AS table_name, tc.CONSTRAINT_NAME AS conname,
         CONCAT('UNIQUE (', GROUP_CONCAT(k.COLUMN_NAME ORDER BY k.ORDINAL_POSITION
                                         SEPARATOR ', '), ')') AS def
    FROM information_schema.TABLE_CONSTRAINTS tc
    JOIN information_schema.KEY_COLUMN_USAGE k
      ON k.TABLE_SCHEMA = tc.TABLE_SCHEMA AND k.TABLE_NAME = tc.TABLE_NAME
     AND k.CONSTRAINT_NAME = tc.CONSTRAINT_NAME
   WHERE tc.TABLE_SCHEMA = DATABASE() AND tc.CONSTRAINT_TYPE = 'UNIQUE'
   GROUP BY tc.TABLE_NAME, tc.CONSTRAINT_NAME
   ORDER BY tc.TABLE_NAME, tc.CONSTRAINT_NAME""")

cks = q("""
  SELECT tc.TABLE_NAME AS table_name, tc.CONSTRAINT_NAME AS conname,
         cc.CHECK_CLAUSE AS def
    FROM information_schema.TABLE_CONSTRAINTS tc
    JOIN information_schema.CHECK_CONSTRAINTS cc
      ON cc.CONSTRAINT_SCHEMA = tc.TABLE_SCHEMA AND cc.CONSTRAINT_NAME = tc.CONSTRAINT_NAME
   WHERE tc.TABLE_SCHEMA = DATABASE() AND tc.CONSTRAINT_TYPE = 'CHECK'
   ORDER BY tc.TABLE_NAME, tc.CONSTRAINT_NAME""")

triggers = q("""SELECT TRIGGER_NAME FROM information_schema.TRIGGERS
                 WHERE TRIGGER_SCHEMA = DATABASE()""")

pk_of = {}
for r in pks:
    pk_of.setdefault(r["table_name"], []).append(r["column_name"])
fk_of = {}
for r in fks:
    fk_of.setdefault(r["table_name"], []).append(r)
uq_of = {}
for r in uqs:
    uq_of.setdefault(r["table_name"], []).append(r)
ck_of = {}
for r in cks:
    ck_of.setdefault(r["table_name"], []).append(r)
col_of = {}
for r in cols:
    col_of.setdefault(r["table_name"], []).append(r)

L = []
w = L.append
w("# OmniScore — Data Dictionary\n")
w(f"**Database Designer deliverable.** {len(ORDER)} relational entities, MySQL 8.4 (InnoDB, utf8mb4).\n")
w("> ⚙️ **Generated from the live schema** by `scripts/gen_data_dictionary.py`. Do not edit")
w("> by hand: change `sql/01_schema_ddl.sql`, re-apply it, and regenerate. This is what")
w("> keeps the DDL, the ERD and this document from drifting apart.\n")
w("**Legend** — `PK` primary key · `FK` foreign key · `U` part of a UNIQUE constraint\n")
w("---\n")

for i, tname in enumerate(ORDER, 1):
    if tname in MODULES:
        w(f"\n## Module {MODULES[tname]}\n")
    purpose, pkwhy = NARRATIVE[tname]
    pkcols = pk_of.get(tname, [])
    fkcols = {r["column_name"] for r in fk_of.get(tname, [])}
    uqcols = set()
    for r in uq_of.get(tname, []):
        inner = r["def"][r["def"].find("(") + 1:r["def"].rfind(")")]
        uqcols.update(c.strip() for c in inner.split(","))

    w(f"\n### {i}. `{tname}`\n")
    w(f"**Architectural purpose.** {purpose}\n")
    w(f"**Primary key.** `{', '.join(pkcols)}` — {pkwhy}\n")
    w("| Column | SQL type | Null | Default | Key | Notes |")
    w("|---|---|---|---|---|---|")
    for c in col_of[tname]:
        keys = []
        if c["column_name"] in pkcols: keys.append("PK")
        if c["column_name"] in fkcols: keys.append("FK")
        if c["column_name"] in uqcols: keys.append("U")
        note = ""
        for r in fk_of.get(tname, []):
            if r["column_name"] == c["column_name"]:
                note = f"→ `{r['ref_table']}.{r['ref_column']}` ON DELETE **{r['on_delete']}**"
                if r["tenant"]:
                    note += " · composite with `client_id` (same subscriber)"
        # Kolon yorumu varsa (sema icinde COMMENT ON COLUMN ile yazilmis) onu da tasi.
        cmt = " ".join((c.get("col_comment") or "").split())
        if cmt:
            note = f"{note}<br>{cmt}" if note else cmt
        dflt = (c["col_default"] or "").replace("::character varying", "") \
                                       .replace("::text", "").replace("'", "`")
        if len(dflt) > 24: dflt = dflt[:24] + "…"
        w(f"| `{c['column_name']}` | {c['sql_type']} | "
          f"{'YES' if c['is_nullable'] == 'YES' else 'NO'} | {dflt or '—'} | "
          f"{' '.join(keys) or '—'} | {note} |")
    if uq_of.get(tname):
        w("\n**Unique constraints**\n")
        for r in uq_of[tname]:
            w(f"- `{r['conname']}` — {r['def']}")
    if ck_of.get(tname):
        w("\n**Check constraints**\n")
        for r in ck_of[tname]:
            w(f"- `{r['conname']}` — `{tidy(r['def'])}`")
    w("")

w("\n---\n")
w("## Derived attributes — not stored, by design\n")
w("Conger, *Hands-On Database* 2nd ed., p.55: a value that can be recomputed from existing")
w("data is never stored as a static column. The following would be the obvious columns to")
w("add, and are deliberately absent.\n")
w("| Value one might expect to store | Where it actually lives |")
w("|---|---|")
for a, b in [
    ("`transactions.net_amount`", "`v_transaction_totals.net_amount`"),
    ("`transactions.margin_amount`", "`v_transaction_totals.margin_amount`"),
    ("`customers.lifetime_value`", "`v_customer_ltv.net_ltv`"),
    ("`customers.ltv_rank`", "`v_customer_ltv.ltv_percentile` (ranked within the client)"),
    ("`customers.transaction_count`", "`v_customer_rfm.frequency`"),
    ("`customers.last_order_date`", "`v_customer_ltv.last_transaction_at`"),
    ("`customers.avg_days_between_orders`", "`v_purchase_gaps.avg_gap_days`"),
    ("`customers.churn_threshold`", "`v_purchase_gaps.churn_cliff_p90`"),
    ("`customers.top_category`", "`v_category_affinity` (max `affinity_weight`) — the interest signal"),
    ("`customers.should_advertise`", "`v_customer_target.advertisable` — consent and budget gates combined"),
    ("`customers.avg_margin`", "`v_customer_margin.avg_margin_rate`"),
    ("**`clients.rows_used`**", "**`v_client_quota_usage.rows_used`** — a counter can drift, a derivation cannot"),
]:
    w(f"| {a} | {b} |")
w("\n**The one exception** is `customer_scores`. The distinguishing test is: *if I delete")
w("this value, can I recover it exactly from current data?* An order total — yes, so it is")
w("derived. A score from 1 November — no: transactions were added, refunds posted and")
w("thresholds changed since. A value that cannot be recomputed is a measurement, and the")
w("`run_id` in the primary key is exactly what turns the table into a time series.\n")

w("\n## How vocabularies are stored\n")
w("Three different treatments, chosen by who owns the vocabulary and what it is used for.\n")
w("| Kind | Treatment | Examples | Why |")
w("|---|---|---|---|")
w("| System-defined, fixed | `VARCHAR` + `CHECK IN (...)` | `status`, `plan_name`, "
  "`target_entity`, `transform_rule` | We define the values, so we can enforce them. A "
  "named `CHECK` is easier to extend and to test than a native `ENUM`, whose values change "
  "only through `ALTER TABLE` and cannot be dropped safely. |")
w("| Subscriber-defined, needs hierarchy and joins | lookup table | `categories` | Feeds "
  "the affinity score, needs a parent/child tree and must join to `transactions`. |")
w("| Subscriber-defined, reporting dimension only | free-text `VARCHAR` | `channel_label` "
  "| A `CHECK` would force our vocabulary onto the subscriber's data and break ingestion "
  "the first time someone uploads `Trendyol` or `magaza`. |")
w("")
w("\n## Referential action policy\n")
w("| Child → Parent | ON DELETE | Rationale |")
w("|---|---|---|")
RAT = {
 ("datasets","clients"): "Subscriber data leaves with the subscriber (processor role).",
 ("column_mappings","datasets"): "A mapping has no meaning without its upload (existence dependency).",
 ("categories","clients"): "Subscriber data leaves with the subscriber.",
 ("categories","categories"): "A category with children cannot vanish; the tree must be re-parented explicitly.",
 ("customers","clients"): "Subscriber data leaves with the subscriber.",
 ("customers","datasets"): "The upload that introduced a person is an audit trail.",
 ("transactions","clients"): "Subscriber data leaves with the subscriber.",
 ("transactions","customers"): "We are a processor, not the system of record; behaviour leaves with the person (KVKK erasure).",
 ("transactions","categories"): "A category still referenced by history cannot be deleted.",
 ("transactions","datasets"): "Audit trail.",
 ("scoring_models","clients"): "Subscriber data leaves with the subscriber.",
 ("segments","scoring_models"): "A segment has no meaning without its model.",
 ("score_runs","clients"): "Subscriber data leaves with the subscriber.",
 ("score_runs","datasets"): "A run must always be able to say which data produced it.",
 ("score_runs","scoring_models"): "A run must always be able to say which parameters produced it.",
 ("customer_scores","score_runs"): "A score has no meaning without its run.",
 ("customer_scores","customers"): "Derived personal data; KVKK erasure.",
 ("customer_scores","segments"): "A segment definition historical scores point at cannot be deleted.",
 ("export_documents","clients"): "A legal record outlives the subscriber's convenience (BR-16).",
 ("export_documents","score_runs"): "The record must always be able to say which scores left the system.",
 ("export_document_segments","export_documents"): "Lines of an immutable document are immutable too.",
 ("export_document_segments","segments"): "A segment named in a legal record cannot disappear.",
}
for r in sorted(fks, key=lambda x: (ORDER.index(x["table_name"]), x["conname"])):
    key = (r["table_name"], r["ref_table"])
    col = f"({r['column_name']}, client_id)" if r["tenant"] else r["column_name"]
    w(f"| `{r['table_name']}.{col}` → `{r['ref_table']}` | "
      f"**{r['on_delete']}** | {RAT.get(key,'')} |")
w("\n**Principle:** CASCADE loses data, RESTRICT protects it. CASCADE for derived and")
w("personal data; RESTRICT for audit trails and lookup tables. No `SET NULL` anywhere —")
w("every foreign key in this schema is `NOT NULL`, so a nulled reference would be a lie.\n")

w("\n## Summary\n")
w(f"- **{len(ORDER)}** base tables · **9** views · **{len(triggers)}** triggers · "
  "**2** generated-column unique keys (`ux_models_one_default`, `ux_runs_one_active`)")
w(f"- **{len(pks)}** primary-key columns · **{len(fks)}** foreign keys, "
  f"**{sum(r['tenant'] for r in fks)}** of them composite tenant keys · "
  f"**{len(uqs)}** unique constraints · **{len(cks)}** check constraints")
w(f"- Relationships: **2** M:N, each resolved by a junction table (`customer_scores`, "
  f"`export_document_segments`) · **{len(fks) - 4}** 1:N, including **1** recursive (`categories`) "
  "· **0** 1:1 (deliberate)")

pathlib.Path("docs").mkdir(exist_ok=True)
pathlib.Path("docs/data_dictionary.md").write_text("\n".join(L) + "\n", encoding="utf-8")
print(f"docs/data_dictionary.md yazildi: {len(L)} satir, {len(ORDER)} tablo")

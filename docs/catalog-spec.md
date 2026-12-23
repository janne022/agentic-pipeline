---
doc_id: catalog-spec
kind: feature
title: "Catalog spec — the decision-keyed package and idiom catalog"
status: current
covers:
  - src/agentic_pipeline/catalog/__init__.py
file_hashes:
  - 769061f07ee9 src/agentic_pipeline/catalog/__init__.py
fingerprint: sha256:7bb85878a61213f51e7c182ab6fce3e2453b79480987e0b1040c11bbfff94962
---

# Catalog spec — the decision-keyed package and idiom catalog

Status: specification. As built, only part of it exists: the three entries under
`src/agentic_pipeline/catalog/entries/` (not migrated, see §3.12) and the loader in
`src/agentic_pipeline/catalog/__init__.py`, which checks the pinned-URL form of
`repo_example.ref` and of `/blob/` evidence URLs and runs the `secrets` detectors.
There is no `apipe catalog` command, seed manifest, validator or query, `apipe deps
scan` has no `--lockfile` option (§8.8), and its `route` has no `stdlib` value (§6.4).
Everything else here is a requirement; the check results in §3.14, §5.8, §8.16 and §12
are from the revision that introduced them and were run with scripts that are not in
this repository. The worked examples in §8 are illustrations: `py-request-check` and
`dotnet-http-client` are not entries in the corpus.
Card: `t_9e20fcd3` (spec half) · sibling: `t_57cd00ba` (`apipe deps scan`, evidence half) · behaviour half: `t_be0c5375`
Repository: **`janne022/agentic-pipeline`**, file `docs/catalog-spec.md` (§1 says why this repo and not a separate one).
Registry values in §2 and §8.5 were measured 2026-09-25 and are reproducible per §8.5.

---

## How to read this document: terms and conformance language

**Normative language.** `MUST` / `MUST NOT` are requirements an implementation is
tested against. `SHOULD` marks a recommendation whose cost is stated. Everything
else is explanation, and a sentence that contradicts a rule table is a defect in
the sentence.

**Terms, each with exactly one meaning.** No synonyms: where an older draft said
"library" or "option", this document says *candidate*.

| term | meaning |
|---|---|
| **decision** | the problem an entry is keyed on. The entry's stable key is its `slug`. |
| **entry** | one JSON file: one decision, its median answer, its current answer and its alternatives. |
| **candidate** | one answer inside an entry. Two are required (`median_answer`, `current_answer`); `alternatives[]` holds the rest. |
| **median answer** | what a competent model reaches for first. Not a recommendation — it is why the entry exists. |
| **current answer** | what a competent engineer picks now, with the reason. |
| **supersession** (the mapping, the idiom edge) | the authored claim that the median answer is wrong *for this decision*, and what replaces it. |
| **evidence item** | one fetched reading: a `url`, a `measured_at`, a `kind`, and either a `value` or a `content_head`. |
| **seed artifact** | the corpus tree plus its generated `seed/manifest.json`; a read is a pure function of it and the request. |
| **snapshot** | one seed artifact, dated by `manifest.snapshot_at`. |
| **`as_of`** | the date every staleness window is measured against: the request's, else the snapshot's. |
| **fact bucket** | per candidate fact: `fresh` / `stale` / `unknown` / `unattributed`, plus `not-applicable`. |
| **entry `state`** | the derived `verified` / `stale` / `unverified`, computed by the one `state(scope)` statement in §3.6. Never authored. |
| **unknown** | determined to be undetermined ("nobody checked"). Never a stand-in for permissive, free, or `false`. |
| **not-applicable** | there is nothing to determine — a runtime/stdlib candidate has no licence to declare. Not the same as unknown. |
---

## 0. What problem this solves, in one paragraph

When a feature is being designed, an agent needs to answer *"what is the
sensible way to do this here?"* before it writes a line. Today that answer
lives in model weights, and the model reaches for whatever idiom is most
frequent in its training data — which is systematically the **median** answer,
not the current one. `moment` is the median answer for date arithmetic in
JavaScript; `date-fns` or `dayjs` is the current one. Nothing in the repo
records that difference, so the agent re-derives the median every single time
and the median is a moving target that no review can catch.

This catalog is a **committed, offline, filterable store of decisions** — not a
package list. Each entry answers: *here is the problem, here is what the median
answer is, here is what the current answer is, here is why, here is what it
costs you, here is when you should not use it.* The superseded-idiom mapping is
the load-bearing part. Everything else is scaffolding around it.

---

## 1. Decision: where the catalog lives

**Decision: the catalog lives in `agentic-pipeline`, not in a separate repo.**

Layout, mirroring the vendored-runner precedent already in this codebase
(`.apipe/pipeline/*.py` is a vendored copy of `src/agentic_pipeline/*.py`):

| what | path in `agentic-pipeline` | role |
|---|---|---|
| schema + loader + query | `src/agentic_pipeline/catalog/` | **code** (follow-up card) |
| curated entries | `src/agentic_pipeline/catalog/entries/<ecosystem>/<slug>.json` | **data**, shipped as package data |
| optional per-repo pin | `<repo>/.apipe/catalog/` | a frozen snapshot, same vendoring idea |

Read resolution order: repo-pinned snapshot first, then the bundled corpus.

**Why this repo:**

1. **It must be readable offline at read time.** A catalog that is only in a
   git repo the agent has to clone is a catalog that is unavailable exactly
   when it is needed. Shipping it as package data of `agentic-pipeline` means
   `uv add agentic-pipeline` brings the corpus with it, zero network, zero
   extra tooling.
2. **The governance is the deliverable.** Janne's rule is that he reviews a new
   dependency. A catalog entry is a dependency decision by another route, so it
   must pass the same PR review, cooldown, `g0`, and `pr-checklist` gates the
   toolkit already enforces. Those gates exist **here**. A separate repo would
   need a second copy of all of them before its first entry.
3. **The change rate justifies nothing more.** Entries change at the pace of
   "a handful per quarter" — the same order of magnitude as the skills in this
   repo. A separate repo would add a release cadence, a version constraint, and
   a cross-repo dependency for no cadence gain.
4. **Code and data have the same reviewers.** The schema, the validator, and
   the entries that must satisfy the schema are reviewed by the same person in
   the same diff. Splitting them across repos means a schema change lands
   without the entries that would have caught it.

**What this decision explicitly rejects:** a standalone `agentic-pipeline-catalog` repo.
If the corpus ever outgrows one package's release cadence — say it needs
per-entry provenance from independent contributors, or sub-minute incremental
updates — split it then, with the entries moving first and the schema staying.

**Consequence for `apipe`:** the bundled corpus is package data, so
`apipe catalog` must work from an installed wheel with **no network and no
repo checkout**. A test must install the built wheel into a clean venv and run
`apipe catalog list` from it.

---

## 2. The key is the decision, not the library

This is the design decision everything else follows from, and it is falsifiable.

**Falsification, measured 2026-09-25 against `registry.npmjs.org` and
`api.npmjs.org` (re-verify with §8):**

| package | weekly downloads | unpacked size | declared license | `deprecated` |
|---|---|---|---|---|
| `date-fns` 4.4.0 | **73,978,665** | 10,902,084 B | MIT | *(absent)* |
| `dayjs` 1.11.23 | 51,325,671 | 681,693 B | MIT | *(absent)* |
| `luxon` 3.7.2 | 27,979,622 | 4,592,735 B | MIT | *(absent)* |
| `moment` 2.31.0 | 26,772,079 | 4,497,001 B | MIT | *(absent)* |

A catalog ranked by popularity puts `date-fns` first — 10.9 MB unpacked, larger
than `moment` itself. **Popularity ranking picks the wrong answer for the
problem it claims to answer.** The median is not a package either; it is a
property of model weights, and the only way to name it is to write it down.

So every entry carries a **pair**, not a winner:

- `median_answer` — what a competent model reaches for first. Always required.
  It is the whole reason the entry exists, and it is the one thing the catalog
  knows that no registry does.
- `current_answer` — what a competent engineer picks in 2026, with the reason.

`entry_kind` records what kind of record the entry is: `idiom` when the median
is actively wrong for this decision (`median_answer.still_reasonable: false`),
`package` when the median is the current answer **or** is still defensible, and
`stdlib` when the right answer is the standard library (§3.1). It is **not** a
statement that the two names are equal or differ: `dotnet-json` is `package`
with a median that differs from its current answer, because `Newtonsoft.Json`
is still maintained and still a reasonable choice for that decision.

---

## 3. Entry schema

### 3.0 The one rule, and where the card's field list lands

**Every fact about a package lives inside the object that names that package.**
An entry is a *decision*; its `median_answer`, `current_answer` and
`alternatives[]` are *candidates*; licence, cost, downloads, maintainers,
deprecation, release date, size, compatibility and the repo example are facts
about a candidate, so they live on the candidate. Nothing in this contract is
allowed to be a package fact at entry scope, because an entry-level copy is read
as being true of every candidate including the median one, and the shipped
corpus already demonstrates that failure (`F1`).

That single rule is what makes this contract different from the shipped one, and
it is the whole reason the entry exists: metadata that cannot be attributed to
one candidate must not be attachable to the entry.

Mapping of the field list this card names onto the schema below — stated so the
integrator does not have to guess which names were renamed:

| card's name | contract name | note |
|---|---|---|
| `decision` | `decision` (entry) + `slug` (identity) | the *stable key is `slug`*; `decision` is the human-readable problem statement, one sentence, present tense |
| `median_answer`, `current_answer`, `alternatives` | same, as candidate objects | |
| `license` | `candidate.license` | was entry scope; moved (F1) |
| `cost` | `candidate.cost` | was entry scope; moved (F1) |
| `downloads` **+** `measured_at` | `candidate.popularity` (`value` + `measured_at`) | **there is no bare `downloads` field** — a count without a state, a source and a threshold is the number §3.5 forbids rendering |
| `maintainers`, `deprecated`, `last_release`, `works_in`, `repo_example` | same names, on the candidate | were entry scope (F1, F2) |
| `do_not_use_when` | entry-level **and** per-candidate | two fields, not one; the precedence rule is §3.1 |
| `advisories` | **refused** | not a field at any scope; §3.8 and the routing rule |
| evidence state | derived: `state`, `stale_facts[]`, `unknown_facts[]`, `unattributed_facts[]` | never authored; §3.6 |

New in this section, because the shipped schema cannot express them:
`candidate.subject` (§3.2), `candidate.unpacked_size` (§3.2), the three derived
accounting lists (§3.6), and `superseded.to[]` cross-entry references (§3.5).

---

### 3.1 Entry scope

One JSON object per file at
`src/agentic_pipeline/catalog/entries/<ecosystem>/<slug>.json`, UTF-8, LF.
The entry object is **closed**: a key not in this table or in §3.2 (on a
candidate) is a validation error (V4). Optional keys are marked; everything else
is required. **Required means the key is present; `null` is a permitted value
where the nullability column says so.** A required field is not a field that
must have a value.

| field | type | values | null? | notes |
|---|---|---|---|---|
| `schema_version` | int | `1` | no | Bump only on a breaking change; a loader refuses a version it does not know. |
| `slug` | string | `^[a-z0-9]+(-[a-z0-9]+)*$` | no | **The stable key.** MUST equal the filename stem. MUST be unique across the whole corpus, which is what makes `slug`-ascending order a total order. Never reused for a different decision. |
| `ecosystem` | enum | `npm` \| `pypi` \| `nuget` | no | MUST equal the parent directory name. |
| `entry_kind` | enum | `idiom` \| `package` \| `stdlib` | no | What kind of record this is. `idiom` = the median is actively wrong here (`median_answer.still_reasonable: false`); `package` = the median is the current answer or still defensible; `stdlib` = the right answer is the standard library. This field does **not** mean "the two names are equal". |
| `decision` | string | non-empty | no | The problem, one sentence, present tense: `"Parse and format dates and times in a browser app"`. Not a package name, not a topic. |
| `context` | string[] | may be `[]` | no | Where the decision arises. Stored sorted, deduped (V21). |
| `tags` | string[] | may be `[]` | no | Lowercase `snake_case` search terms. Stored sorted, deduped (V21). |
| `median_answer` | candidate | §3.2 | no | What a competent model reaches for first, and why. |
| `current_answer` | candidate | §3.2 | no | What a competent engineer picks now. MAY be the same candidate as the median (then `entry_kind: package`). |
| `alternatives` | candidate[] | may be `[]` | no | Same shape as `current_answer` minus nothing. Stored ascending by `name`, case-folded (V21). |
| `superseded` | object \| null | §3.5 | **yes** | `null` exactly when `median_answer.still_reasonable` is `true` (V9). |
| `do_not_use_when` | string[] | may be `[]` | no | The **decision-level floor**: conditions under which the whole decision is wrong. Rendered once as `avoid when:`. Per-candidate lists are separate fields (§3.2). |
| `provenance` | object | §3.7 | no | Who wrote this, on what evidence run, and which merge admitted it. |
| `updated_at` | date | `YYYY-MM-DD` | no | Last authoring change. Never a measurement date. |
| `reviewed_at` | date | `YYYY-MM-DD` | **yes** | `null` until the review gate passes; `null` together with `reviewed_by` (V25). |
| `reviewed_by` | string | non-empty | **yes** | Same pairing as `reviewed_at`. |

**Derived fields MUST NOT be authored.** `state`, `stale_facts`,
`unknown_facts`, `unattributed_facts` (§3.6) are computed at load. The shipped
corpus carries a hand-written `entry_state` (`F6`); a loader MUST recompute it
and MUST ignore the hand-written value.

`do_not_use_when` precedence, stated once as the shipped spec states it and not
restated: per-candidate lists are rendered next to their candidate, median
first; the entry-level list is the floor, rendered once; a narrower
per-candidate statement wins for the candidate it is attached to; a per-candidate
list that the floor would *widen* is an authoring defect, not something a
renderer resolves.

---

### 3.2 Candidate scope

A candidate is one answer to the decision. Three required objects
(`median_answer`, `current_answer`) and zero or more `alternatives[]`, all
closed (V4), all with the same shape, plus:

| field | type | values | null? | notes |
|---|---|---|---|---|
| `name` | string | non-empty, unique within the entry | no | Package name, a runtime built-in (`Intl.DateTimeFormat`), or `stdlib:<module list>`. |
| `subject` | enum | `package` \| `runtime` \| `stdlib` | no | **New field, and it is load-bearing.** `package` = a dependency you would add; `runtime` = a built-in of the runtime; `stdlib` = the standard library. When `subject != package`, the registry-shaped fields of this candidate (`license`, `cost`, `popularity`, `unpacked_size`, `maintainers`, `last_release`, `repo_example`) MUST be `null` (V3) — there is no registry entry to describe, and a licence-free runtime MUST NOT be reported as `permissive`. |
| `version_floor` | string | semver-ish, or `null` | **yes** | Oldest version the entry claims to be true for. `null` = not pinned. Never `latest`. |
| `why` | string | non-empty | no | One or two sentences. For the median: *why the model reaches for it* (a training-data fact), not a quality judgement. |
| `when_to_pick` | string | non-empty | **yes** | Required (non-null) on `current_answer` and every alternative; `null` is permitted on `median_answer` only (V8). |
| `still_reasonable` | bool | `true` \| `false` | no | **`median_answer` only** (V8); absent from `current_answer` and alternatives. `false` ⇒ `superseded` required (§3.5). |
| `do_not_use_when` | string[] | may be `[]` | no | Per-candidate advice about *this* candidate. An empty list on the median of an `idiom` entry is an authoring defect. |
| `license` | object | §3.3 | **yes** | `null` iff `subject != package` (V3). Never a licence string. |
| `cost` | object | §3.3 | **yes** | Same nullability rule. |
| `popularity` | object | §3.4 | **yes** | Its `value` is the download figure; its `measured_at` is when that figure was read. |
| `unpacked_size` | object | §3.4 | **yes** | New field: the size figure the median-vs-current argument usually rests on. |
| `deprecated` | bool | `true` \| `false` | **yes** | `null` = **not measured**. Never `false` as a stand-in for "we did not look" (V18). |
| `deprecated_note` | string | non-empty, or `null` | **yes** | Required non-empty iff `deprecated` is `true`; `null` otherwise. |
| `deprecated_measured_at` | date | `YYYY-MM-DD` | **yes** | Required iff `deprecated` is non-null; `null` otherwise. Never `updated_at`. |
| `maintainers` | string[] | may be `[]` | no | `[]` means **not recorded**, never "no maintainers" — a published package always has a publisher, so there is no field for the other reading. |
| `last_release` | date | `YYYY-MM-DD` | **yes** | Release date of the version `version_floor` names, or the latest known. `null` = unknown. |
| `works_in` | object | §3.4 | no | `null`-able members; required even for a `stdlib` candidate (a stdlib answer still has a runtime floor). |
| `repo_example` | object | §3.4 | **yes** | `null` is allowed; a fabricated example is not. Per candidate, because an example of `dayjs` sitting at entry scope next to `moment` is the metadata leak this contract exists to stop (F2). |

**Every candidate fact key must be present on every candidate.** Omitting
`license` from `alternatives[2]` because it is "the same as the current answer"
is a V6 failure, not an optimisation: the reader cannot tell omission from
ignorance. If two candidates genuinely share a value (same vendor, same licence),
the author writes it twice. Duplication is recoverable; a wrong attribution is
not.

---

### 3.3 `license` and `cost` — candidate facts, hard filters

#### 3.3.1 `license`

| field | type | values | null? | notes |
|---|---|---|---|---|
| `spdx_ids` | string[] | SPDX ids, verbatim as declared | may be `[]` | `[]` means *no declared id* — never "assume MIT" (V13). |
| `declared_source` | enum \| null | `registry-metadata` \| `trove-classifier` \| `nuspec` \| `repo-license-file` \| `human` | **yes** | `null` iff `spdx_ids` is `[]` (V13). |
| `class` | enum | `permissive` \| `weak-copyleft` \| `strong-copyleft` \| `source-available` \| `public-domain` \| `proprietary` \| `unknown` | no | Curated enum. `unknown` is a first-class answer. |
| `commercial_use` | enum | `permitted` \| `permitted-with-conditions` \| `prohibited` \| `unknown` | no | Independent of `class`; forced to `unknown` when `class` is `unknown` (V13). |
| `verified` | enum | `verified` \| `unverified` \| `conflicting` | no | `declared` is not `verified`; see below. |
| `evidence` | object[] | §3.3.3 | may be `[]` | `verified` requires ≥1 `repo-license-file` item (V13). |

The three licence states and their mechanical rules:

- `verified` — cross-checked against a file at a pinned commit. Requires
  `declared_source: repo-license-file`, non-empty `spdx_ids`, and ≥1
  `repo-license-file` evidence item. A `verified` licence is a claim about a file
  at a commit, so it expires like any other measured fact (§3.6).
- `conflicting` — two authoritative sources disagree. The loader MUST set it
  automatically when `declared_source: trove-classifier` disagrees with
  `registry-metadata`, and MUST NOT accept it hand-overridden to `verified`.
- `unverified` — self-reported, or absent. The default, and a correct state to
  ship.

**Unknown is never permissive, and the rule is checkable (V13, V14):**

1. `class: unknown` ⇒ `spdx_ids: []`, `declared_source: null`,
   `commercial_use: unknown`, `verified != verified`.
2. `class` other than `unknown`, `proprietary` or `public-domain` ⇒
   `spdx_ids` non-empty.
3. Every id in `spdx_ids` that appears in the curated id→class map ⇒ `class`
   MUST equal the mapped class. Any id outside the map ⇒ `class: unknown`, never
   a guessed value. The map is small and closed (MIT, BSD-2/3-Clause, ISC,
   Apache-2.0, 0BSD, Unlicense, CC0-1.0, MPL-2.0, LGPL-2.1/3.0-only, EPL-2.0,
   GPL-2.0/3.0-only, AGPL-3.0-only, SSPL-1.0, FSL-1.1-Apache-2.0,
   Elastic-2.0); an id nobody mapped is an id nobody classified.
4. The `--license-class permissive` predicate is `class == "permissive"`. An
   unknown licence fails it. There is no fallback, no "closest match", and no
   rendering of unknown as a licence name.
5. A `null` licence is **not** an unknown one when the candidate is not a
   package: `subject: runtime` / `stdlib` has nothing to declare, so a licence
   filter does not constrain it (§8.5.2). Unknown means *ask*; not-applicable
   means *there is nothing to ask*. The distinction has to be carried by
   `subject`, never by an assumed licence.

`proprietary` and `public-domain` are the two classes that may be determined
without an SPDX id — a EULA grants nothing that has an id, and a waived public
domain has no id either. Both still need a determined `class` written by a human.

#### 3.3.2 `cost`

| field | type | values | null? | notes |
|---|---|---|---|---|
| `model` | enum | `free` \| `free-self-hosted` \| `freemium` \| `paid` \| `proprietary-service` \| `unknown` | no | The bill, not the licence. |
| `self_hostable` | bool | | **yes** | `null` when unknown; MUST be `null` when `model` is `unknown` (V15). `false` is a hard signal on a private stack. |
| `free_tier` | string | verbatim-ish limit (`"5,000 errors/month"`) | **yes** | `null` = no free tier, or not known. |
| `paid_from` | string | `"$26/mo + usage"` | **yes** | `null` when there is no paid tier. |
| `notes` | string | may be `""` | no | Where the pricing lives. |
| `verified_at` | date | `YYYY-MM-DD` | **yes** | **Required iff `verification == "verified"`; `null` otherwise.** Must equal the `measured_at` of the `pricing-page` item that supports it (§3.3.3, §4.2). |
| `verification` | enum | `verified` \| `unverified` | no | Default `unverified`. |
| `evidence` | object[] | §3.3.3 | may be `[]` | `verified` requires ≥1 `pricing-page` item. |

The `verified_at` rule is a correction of the shipped spec's §3.4, which
requires `verified_at` "for every model other than `unknown`" while also making
`unverified` the default verification — together those make
`{model: free, verification: unverified}` unwritable, so an author either invents
a date or lies about having read the pricing page (F4). `verified_at` is the
*measurement source* of a verified cost, so it is required exactly when there is
a measurement.

Licence and cost are **two separate predicates**, and both are filters:
`license.class: permissive` answers "may I use this", `cost.model: free` answers
"does it cost money". A package can be `free` and `strong-copyleft`, or
`permissive` and `paid`. Neither filter may stand in for the other.

#### 3.3.3 `evidence` items — one closed shape, used everywhere

`license.evidence[]`, `cost.evidence[]`, `superseded.evidence[]`: one object, closed key set (V19).

| key | type | values | null? | notes |
|---|---|---|---|---|
| `kind` | enum | `registry` \| `registry-metadata` \| `downloads` \| `trove-classifier` \| `nuspec` \| `repo-license-file` \| `repo-example` \| `pricing-page` | no | Closed, 8 values. `repo-license-file` is the only kind that can support `license.verified: verified`; `pricing-page` is the only kind that can support `cost.verification: verified`. |
| `url` | string | an address, **with the 40-hex commit segment for anything read from a git host** | no | MUST be a URL. `janne022/repo@sha:path` is not a URL (F3). |
| `measured_at` | date | `YYYY-MM-DD` | no | When *this item* was read. Not the entry's `updated_at`. |
| `fields` | string[] | dotted paths, may be `[]` | no | `"versions.2.31.0.dist.unpackedSize"`. May be `[]` only when `value` or `content_head` carries the payload. |
| `value` | any | scalar, verbatim as returned | yes | Mutually exclusive with `content_head`. |
| `content_head` | string | first ~80 chars of a fetched text file | yes | What makes a licence item checkable by eye. Mutually exclusive with `value`. |

---

### 3.4 `popularity`, `unpacked_size`, `works_in`, `repo_example`

| field | type | values | null? | notes |
|---|---|---|---|---|
| `popularity.state` | enum | `popular` \| `below-threshold` \| `unverified` | no | Identical vocabulary to the evidence scanner's three states; do not invent a fourth. |
| `popularity.value` | string | the figure as stated: `"51325671"`, `"26.8M/week"` | **yes** | `null` means the figure is **unknown**. A stated figure with no attribution is allowed and MUST carry `state: unverified` (V16). |
| `popularity.source` | string | `"npm:downloads/point/last-week"`, `"shields:pypi/dm"` | **yes** | Required non-null iff `state != unverified` (V16). |
| `popularity.threshold` | string | the policy that produced `state` | **yes** | Same attribution rule as `source`. |
| `popularity.measured_at` | date | | **yes** | When the figure was read. Same attribution rule. |
| `popularity.evidence_ref` | string | `"<repo>#<slug>@<measured_at>"` | **yes** | Points at the record the evidence scanner owns. Required when attributed; the catalog stores no second copy of the measurement. |
| `unpacked_size.stated` | string | `"4.4MB"`, `"666KB"` | **yes** | The figure as supplied. |
| `unpacked_size.bytes` | int | | **yes** | Exact bytes, when they were measured from a registry document. |
| `unpacked_size.source` | string | | **yes** | Required iff `state == verified`. |
| `unpacked_size.measured_at` | date | | **yes** | Required iff `state == verified`. |
| `unpacked_size.state` | enum | `verified` \| `unverified` | no | `verified` requires a source **and** a date **and** at least one of `stated`/`bytes` (V17). |
| `works_in.ecosystem` | enum | same three ecosystems | no | |
| `works_in.runtime` | string | `"node >= 18, browser"` | **yes** | `null` = not determined. |
| `works_in.frameworks` | string[] | may be `[]` | no | |
| `works_in.verified_at` | date | | **yes** | `null` = not determined; makes `works_in` an unattributed fact (§3.6), not an error. |
| `repo_example.repo` | string | `"owner/name"` | no | |
| `repo_example.path` | string | repo-relative | no | |
| `repo_example.ref` | string | `https://<host>/<owner>/<repo>/blob/<40-hex>/<path>` | no | The pinned-URL form, and a loader MUST reject anything else — a bare SHA is both rottable and a literal this repo's own secrets gate refuses. |
| `repo_example.measured_at` | date | | no | When the example was last confirmed to exist at that ref. Required when the object is non-null (V20). |
| `repo_example.note` | string | non-empty | no | What it demonstrates, and what it does not. |

**A stated figure with no attribution is not a fabrication and not a
measurement.** It is the third state the shipped schema lacked: `unverified`
with a `value`, `source: null`, `measured_at: null`. That is exactly the shape
the worked example in §8 needs, and it is why the "no invented timestamp or
source" constraint is satisfiable rather than a conflict with the schema.

---

### 3.5 `superseded` — the idiom edge, in both directions

#### 3.5.1 The rule (authored, one place only)

```
superseded == null   ⟺   median_answer.still_reasonable == true
superseded != null   ⟸   median_answer.still_reasonable == false
```

Governed by `still_reasonable`, **not** by "the names differ": in the shipped
`dotnet-json` entry the median (`Newtonsoft.Json`) differs from the current
answer (`System.Text.Json`) and is still a defensible choice, so a non-null
`superseded` there would be a false claim. `still_reasonable` is the flag that
marks "the median is actively wrong for this decision".

| field | type | values | null? | notes |
|---|---|---|---|---|
| `superseded.from` | string | | no | **The source idiom/package.** MUST equal `median_answer.name` (V10). |
| `superseded.to` | string[] | non-empty | no | **The replacement(s).** Each element resolves either to a candidate `name` in this entry, or to a cross-entry reference `"<slug>#<candidate name>"` (V11). |
| `superseded.reason` | string | non-empty | no | Why the median is wrong *for this decision*. MUST NOT rest on a deprecation flag: if `upstream_deprecated` is `false`, a `reason` containing a deprecation claim is rejected (V12). |
| `superseded.evidence` | object[] | §3.3.3, may be `[]` | no | The evidence reference for the edge. |
| `superseded.upstream_deprecated` | bool | | no | What the registry says. `false` is the common case. |
| `superseded.upstream_deprecated_note` | string | non-empty when `upstream_deprecated` is `false` | no | What the argument rests on instead of deprecation. |
| `superseded.history` | object[] | may be `[]` | no | **Required key, `[]` for a first write.** Append-only: every retired edge, verbatim, with `changed_at` / `changed_by` / `changed_because`. The live slot is the only thing a read serves; `explain --history` serves these. Never edit, reorder or delete a row (§4.5.3). |

`superseded.to[]` holds **candidate names, not package names** — a package, a
runtime built-in (`Intl.DateTimeFormat`) or a stdlib value
(`stdlib:datetime + zoneinfo`) are all valid, and an implementer MUST validate
against the entry's own candidate names rather than against a registry, which
would reject all three and refuse "do not add a package" as an answer.

An entry that changes its mind does not overwrite the old edge: the previous
`from`/`to`/`reason`/`evidence` move into `superseded.history[]` in the same
revision that writes the new live edge, and `superseded` becomes `null` if the
claim is withdrawn — the shape and the rules are §4.5.3, which is the only
place they are stated.

**Why `evidence` may be `[]` here, deviating from the shipped rule "at least
one item".** Requiring ≥1 item means requiring a `measured_at` (V19), and this
card explicitly forbids inventing a measurement timestamp or source. The honest
resolution is not to lower the requirement but to make the absence *visible*:
an empty `evidence` makes the edge an unattributed fact, so the entry computes to
`unverified` (§3.6) and cannot hide behind a green state. A schema that cannot
represent "asserted, not yet evidenced" pushes authors to fabricate the evidence
it demands.

#### 3.5.2 The reverse direction — derived, never authored

An agent that encounters `moment` in an existing lockfile and has no decision in
hand needs the reverse lookup: *which decisions say this package/idiom is
superseded, by what, and why.* That is a derived index, computed from the
forward edges, and it is **not a field**:

```
build_index(corpus):
  for each entry E and each element N of E.superseded.to (when E.superseded != null):
      (slug, candidate) = N.split("#", 1) if "#" in N else (E.slug, N)
      emit { superseded_name: E.superseded.from,
             decision:       slug,
             replacement:    candidate,
             reason_at:      slug + "#superseded.reason",
             evidence_at:    slug + "#superseded.evidence" }
  sort by (decision, superseded_name, replacement)   # deterministic

lookup(name) = [row for row in index if row.superseded_name == name]
```

Two rules make the two directions consistent by construction, and they are the
reason the reverse is computed rather than stored:

1. **`lookup(name)` is exact and cannot disagree with the forward edges**, because
   it is a projection of them. An authored `superseded_by` field could disagree,
   and the shipped spec already learned this lesson once: a rule stated in two
   places gets corrected in one of them.
2. **Every cross-entry reference must resolve offline** (V11): a `to[]` element
   `"<slug>#<name>"` whose slug is not in the corpus, or whose candidate name is
   not a candidate of that entry, is a validation error. The corpus is local, so
   this is a load-time check with no network.

Reverse lookup answers "is this name superseded, by what, and where is the
reason" **inside one decision's entry**, which is what makes the `evidence`
reference (§3.5.1) reachable from the name an agent actually has in hand.

---

### 3.6 Evidence state: `verified`, `stale`, `unverified` — computed, never authored

Every required fact in the entry is in exactly one of four conditions, and the
whole state model is which bucket a fact lands in:

| condition | meaning | example |
|---|---|---|
| **attributed & fresh** | has a source and a `measured_at` inside its window | `license.verified: verified` with a dated `repo-license-file` item |
| **stale** | attributed, but older than its window | popularity read 47 days ago (30d window) |
| **unknown** | `null`: nobody determined it | `license.class: unknown`, `deprecated: null`, `last_release: null`, `maintainers: []` |
| **unattributed** | has a stated value but no source/date | `popularity.value: "26.8M/week"` with `source: null` |

```
state(scope) =
    "unverified"  if unknown_facts(scope) or unattributed_facts(scope) is non-empty
    "unverified"  if (entry scope) reviewed_at / reviewed_by is null
    "unverified"  if (entry scope) updated_at > reviewed_at
    "stale"       if stale_facts(scope) is non-empty
    "verified"    otherwise
precedence: unverified > stale > verified
```

Derived, and therefore **never authored**: `state`, `stale_facts[]`,
`unknown_facts[]`, `unattributed_facts[]`. The dotted paths in the three lists
are what makes a green state auditable — a consumer that needs a licence reads
the field, and a consumer that wants to know how much of the entry is actually
known reads `unknown_facts`.

**Which paths appear in the lists.** One fact is one of nine per-candidate
paths — `license`, `cost`, `popularity`, `unpacked_size`, `deprecated`,
`last_release`, `works_in`, `repo_example`, `maintainers` — prefixed
`median_answer.`, `current_answer.` or `alternatives[i].`, plus the entry-level
paths `superseded` and `reviewed_at`. A result's `fact_states` renders the eight
*filterable* ones (§8.6); the two accounting lists may name more, because
`maintainers: []` is a real unknown that no filter reads. An `evidence[]` array
is not itself a fact: the claim it supports is the fact, and an empty array
surfaces through that claim's own bucket (§3.3.3, §3.5.1).

Windows, each with a named measurement source:

| fact | measured from | stale after |
|---|---|---|
| `popularity` | `popularity.measured_at` | 30d |
| `deprecated` | `deprecated_measured_at` | 30d |
| `license` | the **oldest** `measured_at` among its evidence items | 180d |
| `cost` | `cost.verified_at` | 90d |
| `unpacked_size` | `unpacked_size.measured_at` | 180d |
| `last_release` | `last_release` itself (a fact date, not a measurement date) | 365d |
| `works_in` | `works_in.verified_at` | 180d |
| `superseded` | the **oldest** `measured_at` among its evidence items | 180d |
| `repo_example` | `repo_example.measured_at` | 365d |

Every window is measured against **`as_of`** — the request's date, else the
seed manifest's `snapshot_at` (§5.0), which is recorded rather than read from a
clock. Two of these rows are settled here rather than inherited: `works_in`
180 d (compatibility is filterable, so a filter over a two-year-old claim is a
filter over a guess) and `superseded` 180 d (the edge is the field a reader
acts on). An edge with **no** evidence item is not stale — it has no date to
age, so it is unattributed and the entry computes to `unverified` (§3.5.1,
P5).

`updated_at` is never a substitute for any of these: it moves when an author
edits prose, which says nothing about when a registry fact was last read.

**The statement above is the only place the order is written down.** A `stale`
entry is served as stale (labelled with the fact and its age) and an entry
carrying unknowns is served as `unverified` with them enumerated — and an entry
that is both computes `unverified` while still carrying its non-empty
`stale_facts[]`, because `unverified` is the weaker promise and a `stale` label
must not hide an undetermined fact. Every other section cites this statement
instead of restating an order; §5.8's combined fixture is the case that keeps the
two apart. Three consequences worth stating because they are choices, not
accidents:

- **`unknown` facts are legitimate values, and they are not errors.** A
  `verified` entry is one whose facts are all attributed and reviewed; an
  `unknown` licence is a determined "nobody checked", and no consumer may read it
  as MIT, permissive, or absent.
- **A candidate cannot be laundered by its neighbours.** Because every fact is
  candidate-scoped, a well-evidenced `current_answer` cannot make a bare
  `median_answer` look verified. The `unknown_facts` paths name the candidate.
- **A fact flip forces `stale` immediately**, regardless of dates, when the
  previous committed revision of that entry recorded a different
  `license.spdx_ids` or a different `deprecated`. The prior value comes from the
  entry's own history; a first write cannot flip anything.

---

### 3.7 `provenance` — who wrote it, on what run

| field | type | values | null? | notes |
|---|---|---|---|---|
| `seeded_by` | string | a handle (`janne`, `backend-worker`) | no | Not a display name. |
| `admission` | string | a PR URL on the catalog repo | **yes** | The merge that admitted this entry's *current* content. **`null` exactly while `reviewed_at` is `null`** — a proposal has no merge yet — and non-null once the review pair is set; a re-approval updates it (§4.1). One value, not an array: the list of every admission an entry ever had is the git history of this field. |
| `seeded_at` | date | `YYYY-MM-DD` | no | The entry's origin. Never changes. |
| `evidence_run` | string | repo-relative path + anchor, or a run id | no | Where the measurement run is recorded, so a re-verifier can re-run it exactly. |
| `source_card` | string | a kanban card id | **yes** | `null` when an agent found the need on its own. |

---

### 3.8 `advisories` — refused, with a route

The card's field list names `advisories`. It is **not a field at any scope**,
and an implementer must not add it back. An advisory is a property of a specific
**version** in a specific repo's lockfile; an entry is version-free
(`version_floor`, never `latest`) and repo-free (`works_in`, not a dependency
list). Storing it means one of three wrong things: a versionless "this package is
vulnerable" claim, a pinned snapshot that silently ages, or a second advisory
client in the toolkit. The need is met by routing instead: `apipe catalog show`
ends with a line naming the per-version scan command that owns advisories for the
lockfile. The owner is the evidence scanner's card, not the catalog's.

---

### 3.9 Deterministic ordering

Identical snapshots MUST produce byte-identical files and identical result
order, so the contract fixes both:

1. **`alternatives[]` stored ascending by `name`, case-folded.** Without this,
   two authors reach two files for the same data and every diff is noise.
2. **`context[]` and `tags[]` stored sorted and deduped.**
3. **Entry order in any result: `slug` ascending.** `slug` is unique corpus-wide
   (§3.1), so this is a total order with no tie-break needed — and it carries no
   recommendation. There is **no `score`, no `rank`, and no default
   "best"-ordering**; a ranked list invites taking #1 without the reasoning that
   made it #1, and the shipped measurements show why ranking picks the wrong
   answer (the most-downloaded JS date library is also the largest).
4. **Reverse-index order:** `(decision, superseded_name, replacement)` ascending.
5. **Serialization:** 2-space indent, LF, one trailing newline, keys in the
   order of the tables above. Nothing in the contract depends on file order or
   key order, but fixing them makes a corpus diff reviewable.

---

### 3.10 Validation rules

Numbered so a test can name them. `validate(entry) -> [error]`, empty means the
entry is a valid seed. V1–V25 were exercised by `validate_entry_contract.py`
(scratch, card `t_dd42f52f`, §3.14) against the worked example and six mutations
of it; the clauses V25 and V26 gained with this integration — the review pair's
all-`null`-or-all-set shape, and `superseded.history[]` — are exercised by
`check_spec_integration.py` (§12) against the same example.

| id | rule |
|---|---|
| V1 | `schema_version == 1`. |
| V2 | `slug` matches `^[a-z0-9]+(-[a-z0-9]+)*$` and equals the filename stem. |
| V3 | `ecosystem` ∈ `{npm, pypi, nuget}` and equals the parent directory; `entry_kind` ∈ its enum; `subject` ∈ its enum; `subject != package` ⇒ the seven registry-shaped candidate fields are `null`. |
| V4 | Entry object and every candidate object are **closed** — no key outside the contract. |
| V5 | Every required entry-scope key is present. |
| V6 | Every required candidate key is present on every candidate, `median_answer` and `current_answer` included. |
| V7 | Every enum field carries an allowed value. |
| V8 | `still_reasonable` present on `median_answer` only, bool; `when_to_pick` non-null on `current_answer` and `alternatives[]`. |
| V9 | `superseded == null` ⟺ `median_answer.still_reasonable == true`. |
| V10 | `superseded.from == median_answer.name`. |
| V11 | Every `superseded.to[]` element resolves to a candidate name in this entry, or to `"<slug>#<name>"` whose slug and candidate exist in the corpus. |
| V12 | `superseded.to` non-empty; `reason` non-empty and carrying no deprecation claim when `upstream_deprecated` is `false`; `upstream_deprecated` a bool; its note non-empty when `false`. |
| V13 | Licence: closed enums; `declared_source` `null` iff `spdx_ids` is `[]`; `class: unknown` ⇒ no ids, `null` source, `commercial_use: unknown`, `verified != verified`; a determined class needs ids (except `proprietary`/`public-domain`); every id known to the map agrees with `class`, an unmapped id forces `unknown`; `verified` ⇒ `repo-license-file` source + ≥1 such evidence item. |
| V14 | The permissive predicate is `class == "permissive"`; an unknown licence fails it. |
| V15 | Cost: enums; `verified_at` a date **iff** `verification == verified`, and equal to the `measured_at` of the `pricing-page` item in `cost.evidence[]` that supports it; `model: unknown` ⇒ `self_hostable: null`. |
| V16 | Popularity: three states; `source`, `threshold`, `measured_at`, `evidence_ref` non-null iff attributed; an unverified state carries `null` source and date (a `value` is permitted). |
| V17 | `unpacked_size`: state enum; `verified` needs value + source + date; `unverified` carries `null` source and date. |
| V18 | `deprecated` bool or `null`; `deprecated_note` non-empty iff `true`; `deprecated_measured_at` a date iff `deprecated` is non-null, else `null`. |
| V19 | Evidence items: closed key set, known `kind`, non-empty `url` that is a URL, dated `measured_at`, list `fields`, `value`/`content_head` mutually exclusive. |
| V20 | `repo_example` key set exactly; `ref` matches the pinned-URL form; `measured_at` present. |
| V21 | Storage order: `alternatives[]` by case-folded `name`; `context[]` and `tags[]` sorted and deduped. |
| V22 | Candidate `name`s unique within the entry; no name appears in both `superseded.from` and `superseded.to`. |
| V23 | `slug` unique corpus-wide (corpus-level check). |
| V24 | Derived fields (`state`, `stale_facts`, `unknown_facts`, `unattributed_facts`, and any authored `entry_state`) are ignored and recomputed, never read. |
| V25 | `provenance` keys present, `seeded_at` and `updated_at` dates, `reviewed_at`/`reviewed_by`/`admission` all `null` or all set (the review pair and the merge URL move together). `updated_at > reviewed_at` is **not** a validation error: it is the review-freshness input of §3.6's `state(scope)`, so an entry edited after its approval loads and serves as `unverified` until it is re-approved (P13). |
| V26 | `superseded.history[]`: each row carries `from`/`to`/`reason`/`evidence`/`upstream_deprecated`/`upstream_deprecated_note`/**`changed_at`/`changed_by`/`changed_because`**; `history[].from` values are unique; none equals `superseded.from` (one `from` in one slot, §4.5.3). The append-only prefix rule needs the previous revision and is enforced in CI, not at load. |

---

### 3.11 Worked example — `moment` → `dayjs`, supplied figures only

The comparison figures below are **as supplied** (26.8M vs 51.3M weekly
downloads; 4.4MB vs 666KB unpacked): no measurement date and no source is
recorded for them, because none was supplied, and the contract forbids inventing
either. They are therefore stored as `value` present with `state: unverified`,
`source: null`, `measured_at: null` — and the entry computes to `unverified`,
with `unknown_facts`/`unattributed_facts` naming exactly which facts are not
yet evidenced. That is the point of the example: the schema has a shape for
"asserted, not yet measured", so an author never has to fake the missing half.

```json
{
  "schema_version": 1,
  "slug": "js-date-formatting",
  "ecosystem": "npm",
  "entry_kind": "idiom",
  "decision": "Parse and format dates and times in a browser app",
  "context": ["browser", "node", "react"],
  "tags": ["date", "datetime", "i18n", "timezone"],
  "median_answer": {
    "name": "moment",
    "subject": "package",
    "version_floor": "2.29.0",
    "why": "The most frequent date library in JavaScript tutorials and Stack Overflow answers up to ~2022, so it is what a model emits first.",
    "when_to_pick": null,
    "still_reasonable": false,
    "do_not_use_when": [
      "Default use in new code: its objects mutate on use and it carries a global locale, which is where the timezone bugs come from."
    ],
    "license": {
      "spdx_ids": [],
      "declared_source": null,
      "class": "unknown",
      "commercial_use": "unknown",
      "verified": "unverified",
      "evidence": []
    },
    "cost": {
      "model": "unknown",
      "self_hostable": null,
      "free_tier": null,
      "paid_from": null,
      "notes": "",
      "verified_at": null,
      "verification": "unverified"
    },
    "popularity": {
      "state": "unverified",
      "value": "26.8M/week",
      "source": null,
      "threshold": null,
      "measured_at": null,
      "evidence_ref": null
    },
    "unpacked_size": {
      "stated": "4.4MB",
      "bytes": null,
      "source": null,
      "measured_at": null,
      "state": "unverified"
    },
    "deprecated": null,
    "deprecated_note": null,
    "deprecated_measured_at": null,
    "maintainers": [],
    "last_release": null,
    "works_in": {
      "ecosystem": "npm",
      "runtime": null,
      "frameworks": ["react"],
      "verified_at": null
    },
    "repo_example": null
  },
  "current_answer": {
    "name": "dayjs",
    "subject": "package",
    "version_floor": "1.11.0",
    "why": "Moment-compatible API on an immutable model, a much smaller unpacked tree, and a drop-in path for most moment call sites.",
    "when_to_pick": "Existing code already calls moment() and the migration cost is not worth paying; you want the smallest possible bundle addition.",
    "do_not_use_when": [
      "You want a tree-shakeable per-function API — that is date-fns."
    ],
    "license": {
      "spdx_ids": ["MIT"],
      "declared_source": "human",
      "class": "permissive",
      "commercial_use": "permitted",
      "verified": "unverified",
      "evidence": []
    },
    "cost": {
      "model": "free",
      "self_hostable": true,
      "free_tier": null,
      "paid_from": null,
      "notes": "",
      "verified_at": null,
      "verification": "unverified"
    },
    "popularity": {
      "state": "unverified",
      "value": "51.3M/week",
      "source": null,
      "threshold": null,
      "measured_at": null,
      "evidence_ref": null
    },
    "unpacked_size": {
      "stated": "666KB",
      "bytes": null,
      "source": null,
      "measured_at": null,
      "state": "unverified"
    },
    "deprecated": null,
    "deprecated_note": null,
    "deprecated_measured_at": null,
    "maintainers": [],
    "last_release": null,
    "works_in": {
      "ecosystem": "npm",
      "runtime": null,
      "frameworks": ["react"],
      "verified_at": null
    },
    "repo_example": null
  },
  "alternatives": [],
  "do_not_use_when": [
    "You need duration or interval arithmetic with a human-editable locale — that is the one case moment still wins.",
    "You are starting a new codebase with no moment-shaped legacy and want no date library at all — Intl.DateTimeFormat covers display-only formatting with zero dependencies."
  ],
  "superseded": {
    "from": "moment",
    "to": ["dayjs"],
    "reason": "The median answer is a mutable, globally-configured object model; the current answer is immutable and ships a far smaller unpacked tree at higher weekly downloads. Comparison figures as supplied (see the provenance note below): moment 26.8M/week and 4.4MB unpacked against dayjs 51.3M/week and 666KB.",
    "evidence": [],
    "history": [],
    "upstream_deprecated": false,
    "upstream_deprecated_note": "No registry field was read for this example, so no source or measurement date is recorded and the block computes to unattributed. `false` records only that this argument does not rest on a deprecation flag."
  },
  "provenance": {
    "seeded_by": "backend-worker",
    "seeded_at": "2026-09-29",
    "evidence_run": "docs/catalog-spec.md §3.11 (this example; no registry was read for it)",
    "source_card": "t_dd42f52f",
    "admission": null
  },
  "updated_at": "2026-09-29",
  "reviewed_at": null,
  "reviewed_by": null
}
```

Validation of that file by the integration check (§12), run live on **this
document** — the block below is compared byte-for-byte on every run, so the
prose and the run cannot drift apart:

```
$ python3 check_spec_integration.py docs/catalog-spec.md
VALIDATION PASSED (V1-V26)
  derived state: unverified
  derived stale_facts: []
  derived unknown_facts: [current_answer.deprecated, current_answer.last_release, current_answer.maintainers, current_answer.repo_example, median_answer.cost, median_answer.deprecated, median_answer.last_release, median_answer.license, median_answer.maintainers, median_answer.repo_example]
  derived unattributed_facts: [current_answer.cost, current_answer.license, current_answer.popularity, current_answer.unpacked_size, current_answer.works_in, median_answer.popularity, median_answer.unpacked_size, median_answer.works_in, superseded.evidence]
  derived reviewed: False
  fixture lapsed+unknown: state=unverified, stale_facts=['current_answer.works_in']

  rejected: M1 still_reasonable flipped true under a non-null superseded
  rejected: M2 moment licence hand-set permissive with no declared id
  rejected: M3 current_answer loses its license block
  rejected: M4 cost marked verified with no verified_at (and no pricing-page item)
  rejected: M5 licence hoisted to entry scope
  rejected: M6 popularity attributed with no measured_at
  rejected: M7 a history row missing changed_because
FAILED: 0
```

What the example demonstrates, and what it deliberately does not:

- the supersession edge in the forward direction (`from: moment`, `to: [dayjs]`)
  and, from the same data, the reverse row `moment → js-date-formatting#dayjs`;
- `median_answer.still_reasonable: false` with a non-null `superseded`, i.e. the
  rule that marks this an `idiom` entry;
- `moment.license.class: unknown` sitting next to `dayjs`'s declared `MIT`: the
  two licence states are distinguishable and neither is assumed, and the
  `--license-class permissive` filter would return `dayjs` and exclude `moment`;
- `deprecated: null` (not measured) rather than `false`;
- **not** a verified entry: nothing in the file claims to have read a registry,
  a licence file, or a pricing page. Turning it into a `verified` entry requires
  evidence items with real URLs and dates, and a completed review — which is the
  next author's job, not this section's.

---

### 3.12 Findings against the shipped corpus and spec

Measured, not read: the three entries as they exist on `origin/main` of
`agentic-pipeline`, checked against the §3.10 rules by the same script
(`drift_check.py`, scratch, §3.14).

| id | finding | evidence |
|---|---|---|
| F1 | **Candidate metadata is at entry scope, so one candidate's facts apply to all of them.** `js-date-formatting` declares `license` (MIT, dayjs's), `maintainers` (`["iamkun"]`) and `last_release` at the entry, while `moment`, `luxon` and `date-fns` are candidates with no licence of their own. The entry reads as "moment is MIT, maintained by iamkun". | `src/agentic_pipeline/catalog/entries/npm/js-date-formatting.json:137` (`license`), `:176` (`maintainers`), `:179` (`last_release`) |
| F2 | **`repo_example` is entry scope**, so it is attributable to no candidate. `py-date-arithmetic`'s example demonstrates `current_answer` (`stdlib`), not the median; and it carries no `measured_at`, which the shipped §3.6 requires — so the example cannot age. | `.../pypi/py-date-arithmetic.json:145-149` |
| F3 | **An evidence `url` that is not a URL.** `superseded.evidence[1].url` is `"janne022/skafferi@c15ab9ab…:services/core/src/…/check.py"`. It violates the shipped §3.2.2 (`url` is "the exact address") and is **silently unvalidated**: the shipped loader's `entry_refs()` only validates URLs containing `/blob/`, so this item passes load without any check. | `.../pypi/py-date-arithmetic.json:76`; loader `src/agentic_pipeline/catalog/__init__.py::entry_refs` |
| F4 | **`cost.verified_at` is unsatisfiable with `verification: unverified`.** Shipped §3.4 requires `verified_at` for every model other than `unknown` while defaulting `verification` to `unverified`, so `{model: free, verification: unverified}` demands a measurement date that does not exist — an author must invent one or claim a verification they did not do. This contract requires `verified_at` iff `verification == verified` (V15). | shipped spec §3.4 |
| F5 | **`deprecated_measured_at` is required by the shipped §3.5 and absent from every shipped entry**, so the deprecation fact has no age and cannot go stale. Under this section it is an `unknown` fact and the entry computes to `unverified`. | all three corpus files; §3.5 of the shipped spec |
| F6 | **A hand-written `entry_state` on every shipped entry**, one of which is `"verified"` while its own `reviewed_at` is `"2026-09-25"` and its `deprecated` fact has no measurement date. A derived field that can be written by hand is a self-assessment. | `.../npm/js-date-formatting.json` (`entry_state: "verified"`), `.../pypi/py-date-arithmetic.json` (`"unverified"`) |
| F7 | **Storage order is not fixed**: `context` is unsorted in the npm and pypi entries (`["react","node","browser"]`, `["python","fastapi","backend"]`) and `tags` are unsorted in the pypi and nuget entries (`["date","datetime","timezone","expiry","parsing","iso8601"]`, `["json","serialization","dto","api"]`), so identical data can produce different files. | `.../npm/js-date-formatting.json` `context`; `.../pypi/py-date-arithmetic.json` `context`+`tags`; `.../nuget/dotnet-json.json` `tags` |

The three entries as shipped violate §3.10 at 5–7 rules each (V4 closed entry,
V6 candidate completeness, V21 ordering, plus the V18 attribute). Making them
conform is a migration job for the implementation card, not a re-argument: the
data itself (decision, median, current, supersession, measured values) is
unchanged.

---

### 3.13 The open items this contract used to leave, and how they are ruled

Ruled at integration (§11.3 lists every ruling in one place):

1. **The shipped corpus is migrated, the contract is not relaxed.** F1/F2 are
   the defect the entry exists to prevent, and relaxing the scope would leave
   the same leak for `alternatives[]`. The migration of the three shipped
   entries is the implementation card's first job (§3.12).
2. **The `advisories` routing text is §8.8's sentence**, and it is emitted on
   every read; §6.3 points at it rather than quoting a second copy.
3. **`unpacked_size` stays a first-class field, separate from `popularity`.**
   Each fact keeps its own window and its own attribution, and the median-vs-
   current argument rests on size *and* downloads (§3.4).
4. **The `stdlib` route addition in the evidence scanner's schema is required
   of that card's implementer**, as §6.4 states — one enum value plus a test.

---

### 3.14 The check behind this contract

`validate_entry_contract.py` (scratch, card `t_dd42f52f`'s workspace, attached to
it) implements V1–V25 and the state derivation over the pre-integration example
and re-validates six mutations of it — all rejected, exit 0. The integrated
example, which carries the two required keys this integration introduced, is
validated by `check_spec_integration.py` (§3.11's transcript, §12), which also
re-runs the mutations against V26. `drift_check.py` runs the same
rules against the three files on `origin/main` and prints the per-file violation
count and recomputed state behind §3.12.

Both scripts are scratch evidence for card `t_dd42f52f` (attached to it, not
shipped in the repo), not deliverables and not repo code: the implementation
card writes the real validator, and its tests must cover §3 *and* §3.6 *and*
the rendered shapes *and* the repo's own gates — a check that covers only the
schema passes a document whose prose contradicts it.

Third check, because this spec's sibling hit it: this section and the example were
run through this repo's **real** `secrets` gate as added diff lines
(`gate_check.py`, scratch), which is how the gate is invoked — it scans a diff,
not a tree. **0 violations.** The mechanism is worth knowing when the integrator
merges this: the high-entropy rule requires a `'` or `"` delimiter
(`src/agentic_pipeline/secrets.py`, `_match_line`), so a commit SHA written in
backticks inside spec prose is clean, while the same SHA as a JSON string value
is a violation — which is why `repo_example.ref` is a URL in the corpus and the
prose here never writes a bare SHA into a JSON block.

---

## 4. Provenance, admission and the audit trail

**A catalog nobody curates is a catalog of lies within two releases.** §4 is the
answer to *who put this here, on what evidence, and who said it was true* — and
it is answerable **from the shipped entry alone**, because the alternative (a
reader digging through `git log` for a file that three later commits have moved)
is an audit trail that only exists for people who already know the history.

### 4.0 Three roles, and why they are three

An entry is a dependency decision by another route, so it passes the same
supply-chain gate Janne applies to a new package: somebody proposes, somebody
checks, somebody approves. The three are recorded separately, and a validator
rejects an entry that collapses them.

| role | who | may write | may **not** write | recorded as |
|---|---|---|---|---|
| **author** | any agent or human working a card, or an agent that found the need unprompted | `decision`, `context`, `tags`, `median_answer`, `current_answer`, `alternatives[]`, `do_not_use_when`, `cost` prose, `works_in`, `repo_example`, and every `superseded` field | `reviewed_by`, `reviewed_at`, anything claiming `verified` that was not measured, any evidence item it did not fetch | `provenance.seeded_by`, `provenance.seeded_at`, `provenance.source_card` |
| **evidence validator** | *a re-run, not a person*: `apipe catalog seed --recheck` fetches every evidence item's `url` again and compares `value` / `content_head` byte-for-byte | nothing. It reports | — | `provenance.evidence_run` names the runnable artifact a validator re-runs |
| **approver** | a human reviewer on the approval PR (shipped §4.2's rule; in practice Janne) | exactly `provenance.admission`, `reviewed_at`, `reviewed_by` | every other field, in that revision | `reviewed_by`, `reviewed_at`, `provenance.admission` |

**P1 — the validator is the re-run.** "Who validated the evidence" has an answer
that does not depend on trusting anyone: `provenance.evidence_run` MUST name an
artifact that re-produces the measurement (the `seed` invocation, a script path
with an anchor, or the CI run id). An entry whose `evidence_run` names nothing
runnable is invalid, not merely under-documented. This is the same principle as
`t_57cd00ba`'s committed snapshot and the skafferi tripwires: the fact lives in a
re-runnable artifact, never in a prose claim about one.

**P2 — the approval is its own revision.** The revision that sets
`reviewed_by` / `reviewed_at` MUST change nothing else about the entry (plus
`provenance.admission`, which the approval records). A review that arrives in the
same diff as the content it reviews is not a review — there is no revision the
reviewer could have read that the author did not also write.

**P3 — approval is not authorship.** `reviewed_by` MUST NOT equal
`provenance.seeded_by` unless the seed and the approval are in different
revisions (P2 makes that automatically true for anything the same actor did in
one pass). For an agent-authored entry the two are always different actors.

### 4.1 The admission record

`provenance` (entry contract §3.7) gains one field, additive, `null`-free:

| field | type | values | null? | notes |
|---|---|---|---|---|
| `provenance.admission` | string | a PR URL on the catalog repo | **yes** | The PR that merged this entry's *current* content into the corpus. A re-approval (P2) **updates** it to the merge that carried the content the current `reviewed_*` pair refers to; it never points at an older merge than `updated_at`. One value, not an array — the list of every admission an entry ever had is the git history of this field, and an array of merges would be a second, silently drifting copy of `git log`. |

**Nullability is paired, not free.** `admission` is `null` exactly while
`reviewed_at` is `null`: a proposal has been merged as a proposal (or not merged
at all) and has no admitted revision to name, and the moment the review pair is
set the approval revision also names the merge. `V25` checks the three fields
move together — which is also why the §3.11 example carries `admission: null`
next to `reviewed_at: null` rather than a placeholder URL.

Everything a maintainer needs for "who admitted this entry" is then on the file:
`seeded_by` (who wrote it), `evidence_run` (what re-proves it), `admission` (the
merge that accepted it), `reviewed_by`/`reviewed_at` (who signed it off, and
when). The three shipped entries have none of these yet and need migration; they
already need migration for the entry contract's own findings (`F1`–`F7`), so this
adds a row to that job, not a new job.

### 4.2 The evidence requirement per fact class

This is the table the card asks for, and it is the table a reviewer checks. Every
row is a *rule*: an entry whose claim has no row-satisfying evidence is either
`unverified` (permitted, labelled) or invalid (not permitted) — never silently
served.

| fact class | who may write it | evidence kind(s) that support it | retrieval date | where the reference lives | owner | admissible without evidence? |
|---|---|---|---|---|---|---|
| **package metadata** (registry document and its named fields) | author | `registry`, `registry-metadata` | `evidence[].measured_at` | `license.evidence[]`, and the candidate field itself | catalog | yes → `unverified` |
| **licence cross-check** | author (fetches), approver (accepts) | **`repo-license-file` only** — URL with the 40-hex commit segment, plus `content_head` | `evidence[].measured_at` (oldest item drives the window) | `license.evidence[]` | catalog | yes → `license.verified: unverified`; **no** for `verified` |
| **cost / pricing** | author (human only — no registry carries pricing) | `pricing-page` (**new kind**, §5.7) | `cost.verified_at`, which MUST equal that item's `measured_at` | `cost.evidence[]` (**new**; same closed shape as §3.3.3) | catalog | yes → `cost.verification: unverified`; **no** for `verified` |
| **release data** (`last_release`) | author | `registry` / `registry-metadata` (`time.<version>`) | the field itself is a **fact date**, not a measurement date | evidence item on the candidate | catalog | yes → `null` = unknown |
| **maintenance data** (`deprecated`) | author | `registry` / `registry-metadata` (`versions.<v>.deprecated`) | `deprecated_measured_at` | evidence item on the candidate | catalog | yes → `null` = **not measured** (never `false`) |
| **advisories** | **nobody** — refused at every scope (§6.3, entry contract §3.8) | none possible; the *route* is the answer | — | `routes[]` names the owner | **`t_57cd00ba`** (`deps scan`, per version, per lockfile) | an advisory claim in the corpus is a **validation error**, not an unverified fact |
| **downloads / popularity** | **`t_57cd00ba` only** | the deps-scan record | `popularity.measured_at`, which MUST equal the referenced record's | `popularity.evidence_ref` = `<repo>#<slug>@<measured_at>` — a pointer, never a copy | `t_57cd00ba` | yes → `state: unverified` with `source`, `threshold`, `measured_at`, `evidence_ref` all `null` (`value` is left as it is — V16, §6.2) |
| **compatibility** (`works_in`) | author | `registry-metadata` (`engines`, `peerDependencies`, `requires_python`) **or** a real `repo-example` | `works_in.verified_at` | evidence item on the candidate | catalog | yes → `null` = not determined (an unattributed fact, not an error) |
| **real-repository example** (`repo_example`) | author | `repo-example` at a pinned-commit URL | `repo_example.measured_at` | the object's own `ref` | catalog | yes → the object is `null` |
| **superseded-idiom mapping** | author | `superseded.evidence[]` (§3.3.3 shape) | each item's `measured_at` (oldest drives the window) | `superseded.evidence[]` | catalog | **yes for a proposal, no for an approval** — see P5 |

**P4 — one fact, one retrieval date, and it is never `updated_at`.** Every row
above names the field the age is computed from. `updated_at` moves when an author
edits prose and says nothing about when a registry fact was read; a validator
MUST reject any computation that uses it as a measurement date (the shipped §5.1
already says this of six facts; this generalises it to every row).

**P5 — an unevidenced supersession edge may be proposed, never approved.** The
entry contract permits `superseded.evidence: []` so that an author is never
forced to invent a timestamp or a URL (§3.5.1), and the shipped §4.2 requires
≥1 `repo-license-file` item on an approved entry with a non-null `superseded`.
Both are right for their half of the lifecycle, and the reconciliation is the
admission rule rather than a schema change:

- `evidence: []` ⇒ the edge is an **unattributed** fact ⇒ the entry computes to
  `unverified` (entry contract §3.6) ⇒ it may be merged as a **proposal**;
- an **approval** (P2's revision) of an entry with a non-null `superseded`
  requires ≥1 evidence item on the edge, and that item MUST be a
  `repo-license-file` or `repo-example` (the median being actively wrong is a
  claim about code that exists, and registry metadata cannot support it).

That is the whole difference between "asserted" and "admitted": the proposal may
say *moment → dayjs* with a reason and no source; the corpus may not ship it as a
settled answer.

**P6 — advisories are the one row with no admissible evidence, and that is
deliberate.** An advisory is a property of a version in a lockfile; an entry is
version-free (`version_floor`, never `latest`) and repo-free. A claim like "this
package is vulnerable" is false by being timeless, so no evidence can support it
here — the row exists so a reader learns the *route* instead of assuming the
catalog checked. `t_57cd00ba` owns it, and its retrieval date is the deps-scan
record's, not an entry field.

### 4.3 Declared package metadata is not licence verification

The rule, stated for a reviewer who will ask "but the registry says MIT":

> **A registry's declared licence is self-reported by the package and unverified
> by anything. It can produce `license.verified: unverified` and nothing else.**

Three measured facts make the rule non-negotiable, and none of them are
hypothetical (all three inherited from the shipped spec's own §8, measured
2026-09-25, `t_9e20fcd3`; not re-measured here):

1. **A registry field is a claim, and can be stale or simply never updated.**
   `moment` still reports `MIT` in its registry document and carries **no
   `deprecated` field**, while the argument against it is an API model and a
   4.4 MB unpacked tree — neither of which is in the licence field. A licence
   field answers a licence question, not the question the catalog is asked.
2. **The declaration can be ambiguous even on its own terms.** `pypi.org` reports
   `python-dateutil` as `info.license = "Dual License"` while its trove
   classifiers name **both** Apache and BSD. Two authoritative fields of the same
   document disagree, and that is a first-class state (`conflicting`), not an
   author's problem to resolve by picking the friendlier one (§3.3.1).
3. **The declared value can be structurally absent.** NuGet's search API exposes
   only a `licenseUrl` HTML link; the SPDX expression lives in the `.nupkg`
   nuspec. A reader who trusts the surface API's declaration gets nothing at all.

The mechanical form:

- `declared_source: registry-metadata` (or `trove-classifier`, or `nuspec`) can
  **never** yield `license.verified: verified`;
- `verified` requires ≥1 `repo-license-file` item: a `LICENSE` file fetched at a
  **pinned commit URL**, with `content_head` quoting its first line — the shipped
  template (§3.2.2) is the canonical example, and `content_head` is what makes it
  checkable by eye rather than a belief about what the file means;
- `conflicting` is **set by the loader** when two authoritative sources disagree
  and cannot be hand-overridden to `verified` (§3.3.1);
- `class: unknown` is a correct, shippable answer, is never rendered as a licence
  name, and never satisfies `--license-class permissive` (§3.3.1, query surface
  §8.5).
- **A `verified` licence expires like any other measured fact** (180 d from its
  oldest evidence item, §5.2): it is a claim about a file at a commit, and a
  commit is a point in time.

### 4.4 The admission checklist

The order `apipe catalog verify` checks, so a failing entry names the first rule
it broke rather than a pile:

1. **shape** — entry contract §3.10 `V1`–`V25` (closed keys, enums, candidate
   completeness, storage order);
2. **evidence completeness** — every claim with a P-rule above has its row's
   evidence and its row's retrieval date; `provenance.evidence_run` names a
   runnable artifact (P1);
3. **attribution** — `superseded.from == median_answer.name` (§3.10 `V10`) and
   every `superseded.to[]` element resolves to a candidate in this entry or a
   resolvable `<slug>#<name>` (§3.10 `V11`), offline;
4. **ownership** — no popularity value and no advisory field exists in the entry
   (the §6.2/§6.3 refusals, checked as absence);
5. **review pair** — `reviewed_at`/`reviewed_by`/`admission` all `null` or all
   set. Whether the approval still covers the content is not checked here: the
   `updated_at > reviewed_at` comparison is an input of §3.6's `state(scope)`, so
   an entry edited after its approval is admitted and served as `unverified`
   (§5.5 P13);
6. **freshness** — no fact outside its window against `as_of`, else the entry is
   `stale` and `--max-staleness-days` decides whether that fails the build;
7. **manifest** — the corpus on disk matches the committed manifest (§5.0);
8. **CI-only**: on an approval PR, a human approving review exists and
   `reviewed_by` names its author (shipped §4.2 — unchanged).

### 4.5 Correcting, updating and retiring — the audit trail

**A correction never erases what it corrected.** Three operations are allowed,
and each has exactly one shape.

**4.5.1 Correcting prose.** `why`, `when_to_pick`, `do_not_use_when`,
`context`, `tags`, `decision` may be rewritten in a normal revision with
`updated_at` bumped. This is not a free pass: it clears the review pair's effect
(§5.5), because the approval covered the words that were there.

**4.5.2 Correcting a fact.** A fact's **value** may not be edited without a new
measurement: a changed value MUST arrive with a fresh evidence item (new `url`
re-read, new `measured_at`) in the same revision, or it is a fabrication with a
new date on it. Re-reading the *same* source is the normal case (a licence re-read
180 days later); the entry then carries two items and the oldest drives the
window, which is why a re-read of one item never resets the whole fact (shipped
§5.1, generalised per fact class).

**4.5.3 Updating a supersession mapping — the history move.** This is the rule
the card exists for. A mapping is never edited in place and is never deleted:

```json
"superseded": {
  "from": "moment",
  "to": ["dayjs"],
  "reason": "…the current argument…",
  "evidence": ["…"],
  "upstream_deprecated": false,
  "upstream_deprecated_note": "…",
  "history": [
    {
      "from": "moment",
      "to": ["luxon"],
      "reason": "…the argument as it stood when this row was written…",
      "evidence": ["…as it stood…"],
      "upstream_deprecated": false,
      "upstream_deprecated_note": "…as it stood…",
      "changed_at": "2026-09-29",
      "changed_by": "planner",
      "changed_because": "superseded rather than deleted: luxon is a valid alternative but dayjs is the drop-in path the median's call sites need; retained here so a reader of the old mapping can see what replaced it and why."
    }
  ]
}
```

Rules 2–6 are intra-entry and checkable offline; rule 1 needs the entry's previous
revision, which only a git checkout has:

1. **`history` is append-only.** A revision may add items; it may never edit,
   reorder or remove one. A validator rejects a revision whose history is not a
   prefix of the previous revision's — enforced in CI, where the parent revision
   is present (`git show HEAD^:<path>`, offline); a wheel-install read can
   enforce the intra-entry rules below and cannot enforce this one, which is
   stated here rather than left as an assumption.
2. **One `from` value may occupy the live slot or the history, never both.**
   `history[].from` values are unique and none equals `superseded.from`.
3. **The live slot is the only thing a read serves.** `explain` returns live
   rows; `explain --history <name>` returns retired rows, each tagged
   `changed_at` + `changed_because`, so a name that *was* a replacement still
   resolves to the decision that changed its mind.
4. **A move is atomic in one revision**: the new live edge and the moved history
   row are written together. There is never a revision in which a mapping is
   absent (which would read as "no longer superseded") or duplicated (which would
   read as two answers).
5. **Removing a supersession claim** (the median turned out to be defensible
   after all) uses the same move: the edge goes to `history` with its
   `changed_because`, `superseded` becomes `null`, and
   `median_answer.still_reasonable` flips to `true` — the two must move together
   (`V9`), so the removal is a claim with evidence like any other.
6. **Every mapping change requires an approval revision** (§5.5): the mapping is
   the catalog's whole reason to exist, so it is the one prose-free field a
   proposal cannot settle.

**4.5.4 Retrieving a decision — the tombstone.** A decision that should no longer
be recommended is **retired, not deleted**: the file becomes
`entries/<ecosystem>/<slug>.retired.json` with a `retired` block
(`{retired_at, retired_by, reason, replaced_by}`), and the git rename is the
audit trail. Rules:

- a retired entry **still answers `explain`** — its mappings remain live rows, so
  a name in a lockfile is never silently un-superseded by a retirement;
- `match` excludes it, and `show <slug>` serves it as a **reason rather than an
  answer**: no candidate results, `empty.reason: decision_retired`, with the
  `retired` block and `replaced_by` attached (**new reason value**, query surface
  §8.2's enum gains it);
- the tombstone is **never deleted**, and a retired slug is **never reused** for
  a different decision (`slug` is the stable key, §3.1);
- retiring is not a fourth entry state: the derived three-state vocabulary
  (`verified` / `stale` / `unverified`) is untouched, because retirement is a
  property of the *file*, not of the evidence. Collapsing it into `state` would
  be the "three states, never collapsed" failure in a new costume.

---

## 5. Refresh, the seed artifact, and the lifecycle states

### 5.0 The seed artifact and its manifest

**Decision: the seed artifact is the corpus tree plus one generated manifest, and
the manifest is the only thing that dates a snapshot.**

| what | path | role |
|---|---|---|
| the corpus | `src/agentic_pipeline/catalog/entries/<ecosystem>/<slug>.json` | the entries (unchanged from §1) |
| the manifest | `src/agentic_pipeline/catalog/seed/manifest.json` | **new**: the snapshot's index, its date, and its digests |
| a repo pin | `<repo>/.apipe/catalog/` (§1) | a frozen copy of both, imported offline |

An artifact that is only a directory of files cannot answer "which snapshot is
this, and is it the one I reviewed"; a manifest can, in one line, without a
second copy of any fact. **The manifest carries no fact values and no derived
state** — no popularity, no advisory, no `state` — because a second copy of a
fact is a second answer to the same question, and §6.2/§6.3 exist to forbid that.

<!-- check:manifest -->
```json
{
  "manifest_version": 1,
  "catalog_version": 1,
  "snapshot_at": "2026-09-29",
  "generated_by": "planner",
  "generator": "apipe catalog seed --manifest",
  "corpus_hash": "sha256:9ea41e8c59…",
  "entries": [
    {"slug": "js-date-formatting",  "ecosystem": "npm",   "path": "src/agentic_pipeline/catalog/entries/npm/js-date-formatting.json",  "sha256": "sha256:ee5904b614…", "seeded_at": "2026-09-25"},
    {"slug": "dotnet-json",         "ecosystem": "nuget", "path": "src/agentic_pipeline/catalog/entries/nuget/dotnet-json.json",      "sha256": "sha256:74cbe8692b…", "seeded_at": "2026-09-25"},
    {"slug": "py-date-arithmetic",  "ecosystem": "pypi",  "path": "src/agentic_pipeline/catalog/entries/pypi/py-date-arithmetic.json", "sha256": "sha256:8fa6c956e7…", "seeded_at": "2026-09-25"}
  ],
  "evidence_snapshot": {
    "path": ".apipe/deps",
    "snapshot_at": "2026-09-29",
    "recorded_by": "apipe deps scan --refresh"
  }
}
```

Rules:

1. **`snapshot_at` is the reference date every staleness window is measured
   against** (§5.1). It is *recorded* by the generator and *read* by every
   consumer — this is the answer to `Q-F1`, which asks where `as_of` comes from
   when the request does not supply one.
2. **The manifest is generated, never hand-edited.** `generator` names the
   command; a `verify` failure whose cause is a hand-edited digest is a defect in
   the process, not a puzzle. Regenerating is offline (`seed --manifest`, §5.1)
   because hashing files needs no network.
3. **`entries[]` is exactly the corpus, both ways.** A corpus file that is not
   listed, a listed path that does not exist, or a listed digest that does not
   match the file is a `verify` failure. This covers an entry edited without a
   manifest regeneration, an entry added in a PR that forgot the manifest, and a
   file deleted behind the manifest's back — one rule, three tripwires.
4. **The digest carries its algorithm as a prefix** (`sha256:<64 lower-case
   hex>`). A digest whose algorithm is implicit is a digest that silently means
   something else after a change; and, in passing, an unprefixed 64-hex literal
   inside a JSON string is exactly the shape this repo's `secrets` gate reports
   as high-entropy, which is why the prefix is not cosmetic.
5. **`evidence_snapshot` is a pointer, never a copy.** It names
   `t_57cd00ba`'s committed record directory and *its* date; the catalog reads
   popularity through `popularity.evidence_ref` and stores nothing of its own. If
   the pointer is absent, every popularity-dependent entry is `unverified` — the
   §6.2 downgrade, not a fetch.
6. **`entries[].seeded_at` is the entry's origin date**, copied from
   `provenance.seeded_at`, and it is a *display* field here: it indexes the
   snapshot, it does not measure anything, and no window is computed from it.
7. **A pin's manifest is the pin's date.** A repo-pinned snapshot answers reads
   with its own `snapshot_at`, so a pinned answer is a frozen answer *with a
   visible date* — which is what makes §5.1's single clock read necessary.

### 5.1 The offline/deterministic split (D-E2, preserved)

| command | network? | writes | note |
|---|---|---|---|
| `list`, `show`, `match`, `explain` | **never** | nothing | the read surface; a pure function of (manifest + corpus, request) |
| `verify` | **never** | nothing | the CI gate; shape, evidence, attribution, ownership, review pair, freshness, manifest |
| `seed <slug>` | yes | one entry | scaffold from live registry facts; the only way an entry is created |
| `seed <slug> --refresh` | yes | one entry | re-measure lapsed facts on an existing entry — including `deprecated`, whose named writer this is (shipped §6.2) |
| `seed --recheck [<slug>|--all]` | yes | **nothing** | re-fetch every evidence item's `url` and compare `value`/`content_head`; exit 1 on drift or rot. The evidence validator of §4.0 |
| `seed --manifest` | **never** | the manifest | pure function of the corpus tree |
| `import <artifact> [--into <dir>]` | **never** | the corpus + manifest | verifies `corpus_hash` and every listed digest, refuses a mismatch, refuses to run at read time |

**P7 — reads never touch the network, and CI never touches a third party.**
This is `t_57cd00ba`'s D-E2 restated for the catalog, and it is the reason the
manifest is committed rather than fetched. `seed --recheck` is a network command
and therefore MUST NOT be wired into the required CI gate: the gate is `verify`,
which is offline. A human or an agent runs recheck; CI never depends on
`npmjs.org` being up.

**P8 — a failed `seed` writes nothing.** No partial entry, no field marked
`verified` by a fetch that errored, no `measured_at` invented for a measurement
that did not happen, and no popularity value at all. D-E2's rule that a network
failure is never a finding and never a popularity applies verbatim, and it is
enforced by the write being a single atomic file replacement after a fully
successful run.

**P9 — the clock may decide whether a snapshot is admitted; it may never decide
what the data says.** Exactly one place reads a wall clock:
`verify --max-snapshot-age-days N` (default 180) compares `snapshot_at` to today
and exits 1 when the snapshot itself is old. It reads no entry, rewrites no
`state`, and reports `snapshot_age_days`. Everything else — every `state`, every
`stale_facts` entry, every `maintenance` verdict — is computed against `as_of`
(request value, else `snapshot_at`). Without this single exception a pinned
snapshot could serve a three-year-old answer as fresh forever; with it, the
exception is one number in one exit code and never a value in a result.

### 5.2 Windows — the refresh schedule

Adopted from the entry contract §3.6, with the two rows this card must settle
(and the reference date from §5.0):

| fact | measured from | stale after | refresh with | who |
|---|---|---|---|---|
| `popularity` | `popularity.measured_at` | 30 d | `apipe deps scan --refresh` | **`t_57cd00ba`** — the catalog never refreshes it |
| `deprecated` | `deprecated_measured_at` | 30 d | `apipe catalog seed <slug> --refresh` | catalog |
| `cost` | `cost.verified_at` | 90 d | `seed <slug> --refresh` (human re-reads the pricing page) | catalog |
| `license` | **oldest** `measured_at` among its evidence items | 180 d | `seed <slug> --refresh` | catalog |
| `unpacked_size` | `unpacked_size.measured_at` | 180 d | `seed <slug> --refresh` | catalog |
| `works_in` | `works_in.verified_at` | **180 d — decided here** | `seed <slug> --refresh` | catalog |
| `superseded` | **oldest** `measured_at` among its evidence items | **180 d — decided here** | approval revision (§4.5.3) | catalog |
| `last_release` | `last_release` itself (a fact date) | 365 d | `seed <slug> --refresh` | catalog |
| `repo_example` | `repo_example.measured_at` | 365 d | `seed <slug> --refresh` | catalog |

- **`works_in` 180 d** settles `Q-F6`: compatibility is filterable
  (`runtime`, `framework`), and a filter over a two-year-old compatibility claim
  is a filter over a guess. It gets the licence's window for the licence's
  reason — runtime floors move at release cadence, not at weekly cadence.
- **`superseded` 180 d** is new here: the edge is the field a reader acts on, so
  an edge whose evidence has aged is as dangerous as a licence that has. An edge
  with **no** evidence item is not stale, it is unattributed — the entry is
  `unverified` (P5), because there is no date to age.
- A window is never measured from `updated_at`, and **an entry with no
  measurement at all cannot be stale** — it is `unverified`. Stale and unverified
  are different admissions of ignorance and must not be swapped.

### 5.3 Refresh triggers

| # | trigger | what it refreshes | command | network |
|---|---|---|---|---|
| T1 | a window lapsed (`state: stale`, `stale_facts[]` names it) | the lapsed facts | `seed <slug> --refresh` | yes |
| T2 | `verify --max-staleness-days N` fails in CI | the entries it names, fact by fact | same | yes |
| T3 | `verify` fails on `snapshot_age_days > N` | the whole snapshot: re-measure every lapsed entry, then re-date the snapshot | `seed <slug> --refresh` per entry, then `seed --manifest` | yes, then no |
| T4 | `t_57cd00ba` advanced its snapshot | `popularity.evidence_ref` and the manifest's `evidence_snapshot` | `apipe deps scan --refresh`, then the catalog only re-points / downgrades | yes, in the scanner |
| T5 | a registry fact actually changed (a licence, a release) | the candidates whose claims it touches | `seed --recheck` (find it) → `seed <slug> --refresh` (fix it) | yes |
| T6 | the corpus `schema_version` bumps | every entry | migration in the same PR as the schema change | no |
| T7 | a mapping is wrong or the replacement died | the edge, via the history move (§4.5.3) | approval revision | no |

**P10 — there is no polling and no subscription.** The catalog refreshes when a
human or an agent runs one of T1–T7, or when CI fails. It has no timer, no
watcher, no "last checked" background job, and **an advisory published against a
pinned version is not a catalog trigger** — advisories belong to `t_57cd00ba`,
per version, per lockfile, and a catalog that reacted to them would be storing
them again by another route.

### 5.4 What each state is, and what an agent sees

The vocabulary is the entry contract's (§3.6) — three states, never collapsed —
and the read surface must show the label (query surface §8.6). What this section
adds is what the state *means for the agent holding it*:

| derived `state` | how it is computed | what the read emits | what the agent may do | what the agent may not do |
|---|---|---|---|---|
| `verified` | §3.6 `state(scope)` — the fully attributed, reviewed, un-edited case | the full result, with `fact_states` all `fresh` | act on it, present it as the current answer, and cite `evidence_run` in the PR that adopts it | skip the supply-chain ask — a verified entry is a *catalogued* decision, not a decision taken for this repo |
| `stale` | §3.6 `state(scope)` — a fact outside its window, and no unknown or unattributed fact | result labelled `stale`, with `stale_facts[]` naming each fact and its age; the value is still matched and still shown | use the value, **say how old it is**, and route the refresh (T1/T2) | present it as current, or let a filter hide the stale label |
| `unverified` | §3.6 `state(scope)` — an unknown or unattributed fact, the review pair `null`, or `updated_at > reviewed_at` | result labelled `unverified`, with both accounting lists enumerating the dotted paths | present the options, state that a fact is undetermined, ask before adopting | present it as a settled recommendation, or claim a licence/cost it does not have |
| `conflicting` (fact-level, licence) | two authoritative sources disagree (loader-set) | emitted verbatim; fails `license_verified: ["verified"]` | treat the licence as unresolved and ask | resolve it by picking the friendlier declaration |
| retired (file-level) | the file is a tombstone (§4.5.4) | excluded from `match`; `show` returns `empty.reason: decision_retired` with the `retired` block and `replaced_by` | use `explain` to find what replaced a mapping | treat its absence as "never considered" |

**P11 — no state is ever hidden by omission.** Every read reports the entry's
state and the two accounting lists, even when they are empty, and the only filter
that reads state is the one that *selects* on it (query surface §8.6 rule 3).
This is a lifecycle rule rather than a rendering preference: **the catalog's
honest answer to "is this current?" is a date and a list, not a silence.**

**P12 — an unverified entry still answers.** The median answer is usually
unattributed, and hiding unattributed entries would hide exactly the thing that
stops the median being re-copied. `unverified` is a correct, shippable, *useful*
answer; it is simply not a recommendation.

### 5.5 Review requirements — what a change costs

| change | may a proposal PR make it (self-merged) | fresh approval required | evidence that must accompany it | effect if the approval does not follow |
|---|---|---|---|---|
| prose: `decision`, `why`, `when_to_pick`, `do_not_use_when`, `context`, `tags` | yes | **yes in effect** (see P13) | none | entry computes `unverified` until re-approved |
| `median_answer` — any field, including `still_reasonable` and the `name` | yes, as a proposal | **yes** | flipping `still_reasonable` to `false` requires the `superseded` edge with ≥1 item (P5), and the reason must not rest on a deprecation flag (`V12`) | `unverified` |
| `current_answer` / `alternatives[]` — names or `when_to_pick` | yes, as a proposal | **yes** | a new/changed candidate carries the full candidate fact set (`V6`); any `verified` claim carries its own evidence (§4.2) | `unverified` |
| `license` — `spdx_ids`, `class`, `commercial_use`, `verified` | yes, as a proposal | **yes** | `verified` needs ≥1 `repo-license-file` item with its URL and `measured_at`; a **changed value** needs a fresh item, never an edited one (§4.5.2) | `unverified`; a value flip also forces `stale` immediately (entry contract §3.6) |
| `cost` — `model`, `free_tier`, `paid_from`, `verification` | yes, as a proposal | **yes** | `verification: verified` needs ≥1 `pricing-page` item, and `cost.verified_at` MUST equal its `measured_at` | `unverified` |
| `deprecated` flag | yes, as a proposal | **yes** | `deprecated_measured_at` plus the registry item that carried the field — including when the answer is `false` (a `false` with no measurement is exactly the "not abandoned" claim the shipped §3.2.1 forbids inventing) | `unverified` |
| `superseded` edge (`from`, `to[]`, `reason`, `evidence`, `history`) | **no** — never self-merged | **always** | the move shape of §4.5.3, ≥1 item at approval (P5) | rejected by `verify` |
| `provenance.*`, `updated_at` | no (approval revision only, P2) | — | — | — |

**P13 — one comparison, not a path allow-list.** `updated_at <= reviewed_at` is
the review-freshness input of §3.6's `state(scope)`, and it is a **computed
state**, never a `validate()` refusal: a revision that changes content after the
approval stays loadable and serves as `unverified` until it is re-approved. Any
content change after the approval therefore re-opens the review, including a
typo fix in a sentence.

That is deliberately blunt, and the alternative is why: "which edits escape
review" can only be answered by classifying a diff into reviewed and unreviewed
paths, and a path allow-list is a rule stated in two places that gets corrected
in one of them. The mechanical form of the same safety is a single date
comparison that no author can accidentally satisfy, and a reviewer who fixes a
typo simply re-approves a one-line revision. The cost is a review; the cost of
the alternative is a catalog that drifts from its reviews one "harmless" edit at
a time.

### 5.6 Unknown and conflicting evidence

**P14 — three different silences, three different values.** `null` ("nobody
determined it"), `false`/`[]` ("determined, and the answer is no/none"), and a
stated value with no source ("asserted, not measured") are distinct, and no
consumer may collapse them. `license.class: unknown` is not MIT, `deprecated:
null` is not `false`, `maintainers: []` is not "no maintainers", and
`popularity.value` with `source: null` is not a measurement.

**P15 — unknown never satisfies a filter, and never blocks a read.** A hard
filter (licence class, commercial use, licence verified, cost model, free tier,
runtime, framework, maintenance, deprecation) does not match an undetermined
value (query surface §8.5.1). The consequence is a *funnel* with a stated reason,
never a crash and never a guess: "no candidate meets `license_class=permissive`"
is a correct answer, and the entry is still shown as the reason it was excluded.

**P16 — unknown is not "not applicable".** A candidate whose `subject` is
`runtime` or `stdlib` has **no licence to declare** and is unconstrained by
licence and cost filters; it must never be reported as "not permissive"
(query surface §8.5.2). The two absences differ in what the agent should do:
`unknown` means "ask", `not-applicable` means "there is nothing here to ask".

**P17 — a conflict is recorded, not resolved by picking the friendlier half.**
When two authoritative sources disagree, both items are kept and the fact is
`conflicting` (licence) or `unverified` with both items listed (any other fact).
Precedence is allowed only with a rule and a recorded loser: a *more specific*
source wins (a `LICENSE` file at a commit over a registry declaration; a nuspec
over a search-API `licenseUrl`), and the losing item stays in `evidence[]` with
its date. Same-kind-same-date disagreement has no winner: it is `conflicting`,
and `--license-verified verified` excludes it.

**P18 — an unresolved conflict never becomes an approval.** `conflicting` cannot
be hand-overridden to `verified` (§3.3.1); an approval revision that sets
`reviewed_by` on an entry whose licence is `conflicting` is rejected by `verify`.
Otherwise the one field most likely to sink a company is the one field whose
ambiguity gets admin-ed away.

### 5.7 Decisions this section makes, and the amendments it required

Settled here (so the integrator rules nothing twice):

| # | decision |
|---|---|
| D-P1 | `provenance.admission` (one PR URL, updated by each re-approval) is required from `schema_version: 1` forward (§4.1) |
| D-P2 | the approval is its own revision (P2) and `updated_at <= reviewed_at` is the single review-freshness input to §3.6's `state(scope)` (P13) |
| D-P3 | the evidence validator is the re-run (`seed --recheck`), named by `provenance.evidence_run` (P1) |
| D-P4 | a `superseded` edge may be proposed with `evidence: []`, and an approval requires ≥1 `repo-license-file` / `repo-example` item (P5) |
| D-P5 | `superseded.history[]`: append-only, one `from` per slot, live-or-history never both, removal is a move (§4.5.3) |
| D-P6 | retirement is a tombstone with `empty.reason: decision_retired`; the three-state enum is untouched (§4.5.4) |
| D-P7 | the seed artifact is (corpus + generated `seed/manifest.json`); `snapshot_at` is the staleness reference (`Q-F1`) (§5.0) |
| D-P8 | manifest digests are `sha256:<64 hex>`; the manifest carries no fact and no derived state (§5.0) |
| D-P9 | `works_in` and `superseded` get 180-day windows (`Q-F6`) (§5.2) |
| D-P10 | refresh is pull-only: no timer, no subscription, no advisory trigger (P10) (§5.3) |
| D-P11 | one clock read exists, in `verify --max-snapshot-age-days`, and it never writes a value (P9) (§5.1) |

The amendments this section required of its siblings — `provenance.admission` and
the review-freshness comparison in §3.6/`V25`, `cost.evidence[]` and the
`pricing-page` kind in §3.3.2/§3.3.3, `superseded.history[]` in §3.5, the two
180 d windows and the `as_of` sentence in §3.6, `decision_retired` and
`explain --history` in §8.2/§8.9, and `--max-snapshot-age-days` in §8.15 — **are
applied in this document**, not left as instructions to a reader. §11.3 records
the rulings this integration made on top of them.

### 5.8 The check behind this section

`check_provenance_lifecycle.py` (scratch workspace of card `t_a497fad7`, attached
to it, extended for `t_c9d86dbc`) implements the
rules that a document can get wrong about itself: it parses the manifest example
out of **this file**, recomputes the corpus digests from `origin/main` (so the
example cannot rot against the corpus it indexes), computes the derived state for
six fixture entries against an `as_of` taken from this section's own
`manifest.snapshot_at` — including the combined lapsed-and-unknown fixture that
tells §3.6's order apart from the stale-first reading — and then re-runs eight
mutations of the accepted shapes —
each with a positive control, because a rule that only ever matches is not a
rule. It is scratch evidence, not a deliverable, and not repo code: the
implementation card writes the real validator, whose tests must cover the
manifest, the review-pair comparison, the history move **and** the tombstone
route — a test that covers only the schema passes a document whose prose
contradicts it.

<!-- check:output -->
```


  manifest example, read out of the draft
    snapshot_at (the staleness reference) = 2026-09-29
    entries = 3, corpus_hash = sha256:9ea41e8c59…
    ok   dotnet-json        sha256:74cbe8692b… == sha256:74cbe8692b… (origin/main)
    ok   js-date-formatting sha256:ee5904b614… == sha256:ee5904b614… (origin/main)
    ok   py-date-arithmetic sha256:8fa6c956e7… == sha256:8fa6c956e7… (origin/main)
    ok   corpus_hash == sha256:9ea41e8c59… (recomputed rollup)
    ok   manifest acceptable (0 problems)
  
  derived state, computed against as_of = 2026-09-29 (windows: popularity 30d, deprecated 30d, cost 90d, license 180d, unpacked_size 180d, works_in 180d, superseded 180d, last_release 365d, repo_example 365d)
    A-known-but-old          state=stale  stale=popularity (47d)
    B-licence-unknown        state=unverified  unknown=license
    C-not-reviewed           state=unverified
    D-fresh-reviewed         state=verified
    E-edited-after           state=unverified
    F-lapsed-and-unknown     state=unverified  stale=popularity (47d)  unknown=license
  
  mutations re-run, every one must be rejected
    ok   M1 manifest digest tampered - digest mismatch vs origin/main bytes
    ok   M2 history row edited in place - revision 2 history is not a prefix of revision 1
    ok   M3 entry deleted behind the manifest's back - corpus_hash no longer matches the listed entries (rule 3)
    ok   M4 declared metadata claimed as verified licence - verified needs >=1 repo-license-file item (P-rule, §4.3)
    ok   M5 content and review pair in one revision - the approval revision must change nothing else (P2)
    ok   M6 a failed seed wrote a measured value - a network failure writes nothing (P8)
    ok   M7 an advisory claim in an entry - refused at every scope; the route is the answer (P6)
    ok   M8 edited after approval still verified - updated_at > reviewed_at => unverified (P13)
  
  FAILED: 0


```

### 5.9 Acceptance walkthrough — the four questions in the card

| question | answer, from the shipped artifact |
|---|---|
| **who admitted this entry?** | `provenance.seeded_by` (author) + `provenance.admission` (the merge) + `reviewed_by`/`reviewed_at` (approver) — three actors, none inferable from the others (§4.0, §4.1) |
| **what evidence supports it?** | `license.evidence[]`, the candidate's own evidence items, `superseded.evidence[]`, and `popularity.evidence_ref` pointing at the owner's record — each with a `measured_at` and, where it is a file, a `content_head` (§4.2, §4.3) |
| **is it current?** | the derived `state` + `stale_facts[]` compared against `as_of`, which is the manifest's `snapshot_at` recorded in every response; `verify --max-staleness-days` is the CI form of the same question (§5.2, §5.4) |
| **how is a superseded mapping safely updated or removed?** | the history move: the old edge is appended to `superseded.history[]` verbatim with `changed_because`, the new edge lands in the live slot in the same revision, the live slot is what reads serve and `explain --history` serves the retired row; removal is the same move with `still_reasonable` flipping to `true` (§4.5.3) |

---

## 6. Relationship to `t_57cd00ba` (`apipe deps scan`)

### 6.1 The division of labour

| | `t_57cd00ba` — `apipe deps scan` | the catalog |
|---|---|---|
| scope | **this repo's** actual dependency decisions | **cross-repo** judgement |
| record | `.apipe/deps/<slug>.json` | `entries/<ecosystem>/<slug>.json` |
| owns | popularity, thresholds, OSV advisories, chosen version, route, who decided | the decision key, median vs current, cost, `do_not_use_when`, `works_in`, `repo_example` |
| network | `--refresh` only | `seed` only, authoring-time |
| writes to | `.apipe/artifacts/last-deps-scan.json` | the bundled corpus |
| verdict | `popular` / `below-threshold` / `unverified` | *no verdict — it presents options* |

### 6.2 The overlap, named and killed

Both need downloads. Both need a measurement date. Both need "is this package
known at all". **The catalog therefore has no `--refresh`, no registry client,
and no download-count logic of its own.** It is a *consumer* of
`t_57cd00ba`'s output.

Concretely, and this is the rule a future reader must not accidentally break:

- `popularity.evidence_ref` is **required** for any `popularity.state` other
  than `unverified`, and MUST name a `t_57cd00ba` record.
- If the referenced record is absent, or its `measured_at` is older than the
  popularity window, the loader **downgrades** `popularity.state` to
  `unverified` and sets `source`, `threshold`, `measured_at` and `evidence_ref`
  to `null`. `value` is left as it is — V16 permits an unverified popularity to
  carry a `value` (§3.11's example does), and §3.6 reads the fact from the value
  that is there.
- `apipe deps scan --refresh` is the **only** writer of popularity facts, in
  both files. It is also what advances `popularity.evidence_ref` for a
  catalog entry — the two stay in step because one writes both.
- The **deprecation-claim rule** (§3.5.1, `V12`) is a genuine overlap, and the split
  is: the catalog owns `deprecated` (it is a per-entry editorial fact, cheap,
  and it changes rarely), while `deps scan` owns advisories. The catalog's
  loader checks the claim against its own `deprecated` field; it never queries.
- **`deprecated` has a named writer, which an earlier draft omitted.** Its
  30-day window (§5.2) is measured from `deprecated_measured_at` (§3.2), and
  the only thing that advances it is **`apipe catalog seed <slug> --refresh`** —
  the same authoring-time network path as §5.1, run against an *existing* entry.
  A 20-entry corpus therefore does not silently rot on `deprecated`: it goes
  `stale` at 30 days and `apipe catalog verify --max-staleness-days 30` fails
  the build, naming the entries whose `deprecated_measured_at` lapsed. This
  keeps the §6.2 split intact — `deps scan` still writes popularity only, and
  the catalog still writes `deprecated` only — while making the owner of that
  field explicit instead of implied.

### 6.3 Why `advisories` is deliberately not a catalog field

The card's per-entry field list included `advisories`. **It is refused, on
purpose, and an implementer must not "helpfully" add it back.**

An advisory is a property of a **specific version** in a **specific repo's
lockfile**. A catalog entry is version-free by design (`version_floor`, never
`latest`) and repo-free by design (`works_in`, not a dependency list). Storing
advisories on an entry would mean one of three wrong things: a versionless
advisory claim ("this package is vulnerable" — false, and alarming), a pinned
advisory snapshot that silently ages, or a second advisory client in the
toolkit. All three are the "second copy of the evidence" the card forbids.

Instead, the *need* is met by routing, not storage. The canonical route sentence
is §8.8's, and it is emitted as a `routes[]` entry on **every** read as well as
on the refusal of an advisory filter:

```
advisories: not evaluated here - run `apipe deps scan --lockfile <path>` for the version you pin.
```

That is the honest answer and it points at the owner.

### 6.4 Reconciliation item for the implementer

`t_57cd00ba`'s record schema defines `route: package | self_implemented`. This
spec introduces `entry_kind: stdlib` and repeatedly lands on "use the standard
library" as the correct answer — §8.11's `stdlib:dataclasses` candidate and the two
runtime candidates of §8.12 are three, and for date
arithmetic in Python it is the *most* common correct answer for the exact
questions this catalog will be asked.

**Decision: the `deps scan` route enum gains `stdlib`.** Rationale: the two
routes there are presented to Janne as a genuine either/or, and "use the
stdlib" is neither — it is a third option that is usually cheaper than both.
An implementer of either card MUST make this change, and MUST record it as a
schema-version bump (`route` is a closed enum; adding a value is breaking for
consumers that switch exhaustively). If `t_57cd00ba` has already landed when
this is implemented, that change is a one-line addition plus a test.

---

## 7. What the catalog is not

### 7.1 Not an installer, not a live proxy

The catalog never writes a lockfile, never runs a package manager, never edits
`package.json` / `pyproject.toml` / `*.csproj`. A recommendation is not
permission to install — the `dependency-adoption` rule, and
`t_be0c5375`'s hard block, are the authority there. Reads are offline
(`uv run apipe catalog …` works from a wheel with no network); the only network
path is the `seed` family (§5.1), at authoring time, and it refuses to run under
CI.

### 7.2 Not a package mirror

`stdlib` candidates are first-class and some of the most useful (§3.2, §8.11,
§8.12). "Add a package" is not a foregone conclusion, and a catalog that can
only return packages will push the agent toward a dependency whenever one
plausibly exists.

### 7.3 Not an auto-rank — and no `score` field

**There is no `score`, no `rank`, and no default ordering by "best".** A number
at the top of a list is read as *the answer*, and the reasoning that produced it
is one scroll away and unread. §2's table is the proof: a popularity ranking
puts `date-fns` — 10.9 MB, larger than the package it would replace — at the top
of the list for a problem it fits worse than `dayjs` does.

Output order is therefore **fixed and uninformative**: entry `slug`, ascending.
Deterministic, reviewable, and carrying no recommendation. If an agent or a
human wants to know which to pick, that is what `current_answer.why` and
`when_to_pick` are for, and what the `t_be0c5375` question to Janne is for.

The only ordering the catalog will ever emit is a *tier* the user asked for:
`--cost`, `--license-class` and `--license-commercial-use` **narrow** the result
set, and a narrowing that empties it says so — it never falls back to
"here's the closest thing anyway".

---

## 8. Query surface

### 8.0 The read contract, in one rule

**A catalog read is a pure function of (corpus snapshot, request).**

Two consequences, both load-bearing, both new relative to the shipped §8:

1. **Wall-clock is never read.** Staleness and maintenance are computed against
   an `as_of` date that comes from the request or from the corpus snapshot's
   manifest — `manifest.snapshot_at`, recorded by `seed --manifest` and read,
   never re-derived (§5.0) — never from `date.today()`. Without this, the same corpus returns
   different `state` labels on different days, and *"identical snapshots return
   identical results"* is false by construction (finding Q-F1).
2. **Nothing is ordered by anything but a total key.** Every ordering rule in
   §8.7 is a total order, so two runs over one snapshot produce byte-identical
   responses. Determinism is a property of the read, not of the reader's luck.

The read is offline. There is no fallback to a registry, no `--nearest`, no
"closest entry anyway": an unmatched need is an empty result with a reason and a
seed instruction, which is a correct answer (§8.4).

---

### 8.1 The request envelope

The machine interface is a JSON request on stdin; the CLI verbs of §8.15 are
sugar over the same object. The object is **closed** — an unknown key is a
request error, not an ignored field (the entry contract makes the same choice
at V4, and for the same reason: a silently dropped key is a silently dropped
filter).

```json
{
  "request_version": 1,
  "verb": "match",
  "need": "date arithmetic in a react app",
  "slug": null,
  "name": null,
  "history": false,
  "as_of": null,
  "filters": {
    "ecosystem": ["npm"],
    "context": [],
    "tag": [],
    "state": [],
    "subject": [],
    "license_class": [],
    "license_commercial_use": [],
    "license_verified": [],
    "cost_model": [],
    "has_free_tier": [],
    "runtime": [],
    "framework": [],
    "maintenance": [],
    "deprecation": [],
    "advisories": []
  },
  "limit": 20
}
```

| key | type | null? | notes |
|---|---|---|---|
| `request_version` | int | no | `1`. Bumped only on a breaking change. |
| `verb` | enum | no | `match` \| `list` \| `show` \| `explain`. |
| `need` | string | yes | Required iff `verb: match`. Scored per §8.3. |
| `slug` | string | yes | Required iff `verb: show`. |
| `name` | string | yes | Required iff `verb: explain` (the reverse lookup, §8.9). |
| `history` | bool | no | `explain` only; default `false`. `true` also serves the retired edges of `superseded.history[]` (§8.9, §4.5.3). |
| `as_of` | date | yes | `null` ⇒ the snapshot's `snapshot_at`. See §8.0. |
| `filters` | object | no | May be `{}`. Every value is a **list**; every list is a **union**; the lists are **ANDed** together. An empty list is "no constraint". |
| `limit` | int | no | Max results. `0` = no limit. Never changes order. |

One uniform filter shape (`list` per key, union within, conjunction across) is
chosen over per-filter scalar/flag shapes because it is one validation rule
instead of eleven, and because a filter with a list value can express "either
`free` or `free-self-hosted`" without inventing a second construct.

---

### 8.2 The response envelope

```json
{
  "response_version": 1,
  "verb": "match",
  "snapshot": {
    "catalog_version": 1,
    "snapshot_at": "2026-09-29",
    "as_of": "2026-09-29",
    "entries": 3
  },
  "query": {
    "need": "date arithmetic in a react app",
    "tokens": ["date", "arithmetic", "in", "a", "react", "app"],
    "filters": { "…": "the request's filters, normalised" }
  },
  "filters_applied": [
    {"id": "need", "scope": "entry", "stage": 1, "in": 3, "out": 3, "emptied_set": false},
    {"id": "ecosystem=npm", "scope": "entry", "stage": 2, "in": 3, "out": 1, "emptied_set": false},
    {"id": "license_class=permissive", "scope": "candidate", "stage": 3,
     "in": 1, "out": 1, "emptied_set": false},
    {"id": "cost_model=free", "scope": "candidate", "stage": 4,
     "in": 1, "out": 1, "emptied_set": false}
  ],
  "results": ["…one result object, §8.2.1…"],
  "empty": null,
  "routes": ["advisories: …"]
}
```

| key | type | notes |
|---|---|---|
| `snapshot` | object | `catalog_version` (the corpus `schema_version`), `snapshot_at` (the seed artifact's date), `as_of` (what the read used), `entries`. |
| `query.tokens` | string[] | The matcher's own tokenisation of `need`, echoed so a surprising result is debuggable without re-deriving §8.3. |
| `filters_applied` | object[] | The funnel: **one row per filter, in canonical stage order** (see below). `scope` is `entry` or `candidate`. `in`/`out` are entry counts carried through the funnel, so `in` of a row is the `out` of the one before it. The first row whose `out` reaches 0 with a non-empty `in` carries `emptied_set: true`. Later rows still report `0 of 0`, because "this filter emptied the set" and "the set was already empty" are different facts. |
| `results` | result[] | §8.2.1, ordered per §8.7. |
| `empty` | object \| null | `null` when non-empty. Otherwise `{"reason": …, "filter": …}` with `reason` ∈ `no_entry_matches_need` \| `filter_emptied_set` \| `corpus_empty` \| `unsupported_filter` \| `name_not_superseded` \| `decision_retired`, and `filter` naming the stage that emptied the set (or the unsupported filter). `decision_retired` comes with the tombstone's `retired` block and `replaced_by` attached, so a withdrawn decision is a reason rather than an absence (§4.5.4). |
| `routes` | string[] | Always non-empty. Currently one line: the advisories route (§8.8). |

#### 8.2.1 A result

```json
{
  "slug": "js-date-formatting",
  "ecosystem": "npm",
  "entry_kind": "idiom",
  "decision": "…",
  "context": ["browser", "node", "react"],
  "tags": ["date", "datetime", "formatting", "i18n", "timezone"],
  "need_overlap": 10,
  "state": "unverified",
  "stale_facts": [],
  "unknown_facts": ["median_answer.license", "…"],
  "unattributed_facts": ["alternatives[1].license", "…"],
  "median_answer": {"…": "a candidate, §8.2.2"},
  "current_answer": {"…": "a candidate, §8.2.2"},
  "alternatives": [{"…": "candidates, §8.2.2"}],
  "superseded": {
    "from": "moment",
    "to": ["dayjs"],
    "reason": "…",
    "upstream_deprecated": false,
    "upstream_deprecated_note": "…"
  },
  "provenance": {"seeded_by": "…", "seeded_at": "…", "reviewed_at": "…"}
}
```

`state`, `stale_facts`, `unknown_facts` and `unattributed_facts` are the entry
contract's derived fields (§3.6) — computed at load, never authored. The dotted
paths are the audit trail: a consumer that wants to know *how much* of what it
was handed is actually known reads `unknown_facts`, and the path names the
candidate, so a well-evidenced `current_answer` cannot make a bare
`median_answer` look verified.

**Canonical stage order** for `filters_applied` (a JSON object has no meaningful
key order, so the funnel order must be fixed by rule, not by the request's key
order): `need`, then the entry-scoped filters in §8.4's table order
(`ecosystem`, `context`, `tag`, `state`), then the candidate-scoped filters in
the same table order (`subject`, `license_class`, `license_commercial_use`,
`license_verified`, `cost_model`, `has_free_tier`, `runtime`, `framework`,
`maintenance`, `deprecation`, `advisories`). Filters absent from the request
contribute no row.

#### 8.2.2 A candidate, as the query surface renders it

Every candidate of a returned entry is emitted — median, current answer and all
alternatives — with the contract's fields verbatim plus exactly three
query-surface keys:

| added key | type | notes |
|---|---|---|
| `meets_filters` | bool | A **filter verdict**, not a recommendation. §8.4. |
| `excluded_by` | string[] | One `id` per filter that failed, in the request's filter order. `[]` when `meets_filters` is `true`. |
| `fact_states` | object | §8.6: the §3.6 bucket of each filterable fact. **All eight keys always present.** |

`meets_filters` says only "the hard filters you named do not rule this out".
Whether a candidate is the *current* answer, and why the median is not, is
carried by the entry's `superseded` edge and by each candidate's own
`do_not_use_when` — never by a score (§7.3: no `score`, no `rank`, no
"best"). A reader who takes `meets_filters: true` as "adopt this" has read the
wrong field, which is why the text render of §8.15 prints `do not` under every
candidate including the ones that meet.

**`…` is the elision marker.** The worked examples of §8.10–§8.12 are abbreviated
renders, and no abbreviation is silent: a key whose value the render abbreviates
is emitted with `…`, and an object with keys left out carries a trailing `…`
entry. A required key of §3.4 / V16 / V17 is therefore present with its value or
present with `…`, never simply absent — "the contract's fields verbatim" above is
a claim about the key set, and only the values may be elided.

---

### 8.3 Text/decision matching

**Adopted unchanged from the shipped §8 steps 1–6**, restated here as the
normative rule so the integrator does not have to keep two copies in sync:

1. `need.casefold()`, then `re.findall(r"[a-z0-9_]+", …)`. **No stopword list.**
   Underscore is a word character, so a `snake_case` tag stays reachable.
2. Entry side: `decision` matched against its whitespace-split words; `tags` and
   `context` compared case-folded.
3. Score `+3` per distinct token matching a `tags` value exactly, `+2` per
   distinct token among the `decision` words, `+1` per distinct token in any
   `context` value. Whole tokens only — `date` must not match `update`.
4. Sort by score descending, then `slug` ascending (§8.7). Equal scores are
   reported as ties, never broken by a hidden key.
5. Zero-score entries are excluded, and `--nearest` does not exist.
6. Empty result reports the reason and the seed instruction.

Three worked scores, computed by §8.16 rather than asserted:
`js-date-formatting` = **10** for `"date arithmetic in a react app"`;
`py-request-check` = **16** for `"validate request data in a fastapi
service"`; `dotnet-http-client` = **10** for `"http client in a dotnet
service"`. The token list is echoed in `query.tokens`.

---

### 8.4 The hard filters

Two scopes, and the scoping is the load-bearing decision of this section:

- **Entry-scoped filters** (`need`, `ecosystem`, `context`, `tag`, `state`)
  narrow the set of entries. `state` is the entry's derived state (§8.6).
- **Candidate-scoped filters** are evaluated **per candidate against that
  candidate alone** — facts are never pooled across the candidates of one entry.
  An entry is returned iff **at least one of its candidates meets all**
  candidate-scoped filters. Every candidate of a returned entry is still
  emitted (§8.2.2), so the excluded median and its reason survive the filter.

The pooling ban is the same rule as the entry contract's *"a candidate cannot be
laundered by its neighbours"* (§3.6), read at the query layer: if `moment`'s
unknown licence came from one candidate and `dayjs`'s `free` cost from another,
a pooled predicate would admit the entry for a licence answer `moment` does not
have (`M2`, §8.16).

| filter | scope | reads | matches when | empty/unknown behaviour |
|---|---|---|---|---|
| `ecosystem` | entry | `entry.ecosystem` | exact membership | — |
| `context` | entry | `entry.context[]` | case-folded membership | — |
| `tag` | entry | `entry.tags[]` | case-folded membership | — |
| `state` | entry | derived entry `state` | exact (`verified`/`stale`/`unverified`) | selects only; never rewrites a label (§8.6) |
| `subject` | candidate | `candidate.subject` | exact (`package`/`runtime`/`stdlib`) | — |
| `license_class` | candidate | `candidate.license.class` | exact; **`unknown` never matches** | not applicable to `subject != package` (F2, §8.5) |
| `license_commercial_use` | candidate | `candidate.license.commercial_use` | exact; `unknown` never matches | as above |
| `license_verified` | candidate | `candidate.license.verified` | exact (`verified`/`unverified`/`conflicting`) | as above |
| `cost_model` | candidate | `candidate.cost.model` | exact; `unknown` never matches | as above |
| `has_free_tier` | candidate | `candidate.cost` | `[true]`: `free_tier` is a non-empty string. `[false]`: `verification == "verified"` **and** `free_tier` is `null` **and** `model` ∈ {`freemium`, `paid`, `proprietary-service`}. `model` ∈ {`free`, `free-self-hosted`}: **not applicable** — the whole thing is free, so a free-*tier* question does not constrain it (F2). | `unverified` cost, or `model: unknown`, matches neither (Q-F2, settled in §11.3) |
| `runtime` | candidate | `candidate.works_in.runtime` | `need`-tokenisation of the string ∩ request values | requires `works_in.verified_at` non-null |
| `framework` | candidate | `candidate.works_in.frameworks[]` | case-folded membership | requires `works_in.verified_at` non-null |
| `maintenance` | candidate | **derived** (below) | exact (`active`/`dormant`/`moved-away`) | `unknown` never matches |
| `deprecation` | candidate | `candidate.deprecated` | `[deprecated]` ⇒ `true`; `[not-deprecated]` ⇒ `false` | **`null` matches neither** |
| `advisories` | — | nothing | **cannot be evaluated** | request rejected, with the route (§8.8) |

`maintenance` is a **derived predicate, not a field** (§8.4.1); the entry
contract's derived-field rule applies unchanged: never authored, always
computed.

**Filters are conjunctive and never silently relaxed.** `--license-class
permissive` excludes `unknown`; that is the point. A filter that would empty the
set names itself in `empty.filter` and in the funnel, and a filter that is
*widened* to avoid an empty result is a defect, not a convenience.

#### 8.4.1 `maintenance(candidate, as_of)`

```
subject != package                     -> "not-applicable"
deprecated is True                     -> "moved-away"
deprecated is None or last_release None -> "unknown"
as_of - last_release <= 365d            -> "active"
otherwise                               -> "dormant"
```

Two facts, one predicate: a package nobody measured the deprecation flag for is
`unknown`, not `active`, and a package last released in 2020 is `dormant`
whether or not anyone wrote a deprecation note. The 365-day window is the
contract's `last_release` window (§3.6), reused rather than re-chosen.

---

### 8.5 Unknown values: three rules

#### 8.5.1 F1 — no filter matches an undetermined value

A filter matches only a **determined** value. `null`, an `unknown` enum member,
`[]` standing for "not recorded", and `verified: unverified` facts never satisfy
an explicit filter. Corollaries, each with its own check in §8.16:

- `license_class: ["permissive"]` **excludes** `license.class: "unknown"`. An
  unknown licence is not MIT, is not permissive, and is not "close enough":
  if a package's terms nobody has determined were allowed to pass a permissive
  filter, the filter would be a lie in exactly the case it exists for.
- `deprecation: ["not-deprecated"]` **excludes** `deprecated: null`. "Nobody
  looked" is not "not deprecated".
- `framework: ["react"]` excludes a candidate whose `works_in` is unattributed
  (`verified_at: null`) — the answer to "does it work on React" is *not
  recorded*, and handing it back under a React filter would invent it.

The exclusion *reason* is part of the answer: `excluded_by` names the filter, and
the text render (§8.15) spells out which kind of failure it was, because
"excluded: nobody determined its licence" and "excluded: copyleft" are different
facts and an agent that cannot tell them apart cannot explain either.

#### 8.5.2 F2 — unknown is not the same as not-applicable

A candidate with `subject: runtime` or `subject: stdlib` (the entry contract's
§3.2) has no registry to read: its `license`, `cost`, `popularity`,
`unpacked_size`, `deprecation`, `last_release` and `repo_example` are `null` **by
construction**, not by neglect. A licence or cost filter therefore **does not
constrain it**: it renders `fact_states.license: "not-applicable"` and
`meets_filters: true`.

Without this rule the schema's own best answers disappear under the exact filter
a user asked for. `IHttpClientFactory` needs no licence because it is not a
dependency; `Intl.DateTimeFormat` and `stdlib:datetime + zoneinfo` likewise. A
`--license-class permissive` query that silently drops them hands back a
*package* instead of the platform, which is the opposite of what "may I use
this" was asking. The contract's rule that a licence-free runtime must never be
*reported* as permissive (§3.2) is untouched: nothing here makes it permissive,
it makes it *unconstrained*.

**This is a settled decision** (Q-F3; §3.3.1 rule 5 states the same rule from
the contract's side, and §11.3 records it). §3.3.1 rule 4 — *"the predicate is
`class == permissive`; an unknown licence fails it"* — would read the other way
if a `null` licence were treated as an unknown one. It is not: unknown is a
*determined* "nobody checked" (F1), while a runtime has nothing to check (F2).
Two states, two behaviours, and the response labels which is which.

#### 8.5.3 F3 — free cost and permissive licensing are separate predicates

`license_class` answers *"may I use this, and on what terms"*.
`cost_model` answers *"does it cost money"*. Neither implies the other, in
either direction:

- **free and not permissive**: `SSPL-1.0` / `Elastic-2.0` server software is
  free to self-host (`cost.model: free-self-hosted`) and is `source-available`,
  not `permissive`. A query that names only `cost_model` will return it; a query
  that names only `license_class` will return something else; a query that names
  both gets it right.
- **permissive and not free**: a client SDK for a paid service is commonly MIT.
  The PR #12 review measured `sentry-sdk` declaring MIT via PEP 639
  `license_expression` — a permissive licence on a client for a paid service.
  The two axes are independent, and the pair is common enough that collapsing
  them would be a routine error, not an edge case.

There is no `--free-and-permissive` composite flag and no implication in either
direction, because the two questions are asked by different people: the licence
question is a legal one, the cost question is a budget one. A request that wants
both names both (§8.10 is such a request).

---

### 8.6 Evidence state in the results

Five rules, and they are the difference between a catalog that is honest and one
that is merely formatted:

1. **Every returned candidate carries `fact_states`, with all eight keys
   present.** The bucket vocabulary is the entry contract's §3.6, at fact
   granularity: `fresh` (attributed, inside its window), `stale`, `unknown`
   (`null` / `unknown` / `[]`-means-not-recorded), `unattributed` (a stated
   value with no source or date), plus `not-applicable` (F2 only). The bucket
   **key** is the §3.6 fact path — `deprecated` — while the request filter that
   reads that same fact keeps the concept id `deprecation` (§8.4, §8.15): the
   two spellings name one fact and the difference is deliberate. An empty
   object or an omitted key is a defect: "no unknowns" and "not reported" must
   be distinguishable.
2. **The entry carries the derived `state` and the three accounting lists** —
   `stale_facts`, `unknown_facts`, `unattributed_facts`, dotted paths, computed
   by the entry contract's one `state(scope)` statement (§3.6). No order is
   stated or implied here: §3.6 holds it, and this section only reads it.
3. **No filter may suppress a label.** `state` is the only filter that reads
   evidence state, it *selects*, and it never rewrites: a `state: ["verified"]`
   query returns only verified entries — an `unverified` entry is absent, not
   quietly upgraded. The reverse is also true: asking without a `state` filter
   does not hide the labels.
4. **A stale fact is still matched on its value.** A licence read 200 days ago is
   still a `permissive` licence; it is labelled `stale`, and the value is not
   withheld. Staleness is visible, not disqualifying — except under an explicit
   `state: ["stale"]`/`["verified"]` filter, where it is exactly the selection
   criterion.
5. **`unverified` and `conflicting` are correct, shippable labels.** An
   `unverified` entry is not a failure; a response that conceals that it is
   unverified is. `license.verified: "conflicting"` is emitted verbatim and
   fails `license_verified: ["verified"]`.

The three list keys are emitted even when empty, for the same reason as rule 1.

---

### 8.7 Deterministic ordering and tie-breaking

Identical `(snapshot, request)` ⇒ byte-identical response. The rules:

1. **`as_of` is snapshot-derived**, never wall-clock (§8.0).
2. **Result order**:
   - `match`: `need_overlap` **descending**, then `slug` **ascending**.
   - `list`: `slug` ascending.
   - `show`: one entry.
   - `explain`: `(decision, superseded_name, replacement)` ascending (§8.9).
   `slug` is unique corpus-wide (entry contract §3.1), so every one of these is
   a *total* order — no tie-break is ever required at the end of the chain, and
   a permutation of the corpus on disk cannot change the order (checked, §8.16).
3. **Nothing else orders.** Not popularity, not release date, not licence, not
   `state`. There is no `score`, `rank` or `best` field in the response, and no
   `--sort` flag. `need_overlap` exists as a text-overlap count and is rendered
   only as the tie annotation (`= 3` for equal scores), never as a
   recommendation — §7.3's reason (the most-downloaded JS date library is also
   the largest) applies to the ordering rule exactly as it applies to a `score`
   field.
4. **Candidates inside a result** are emitted in the entry's own fixed order:
   `median_answer`, `current_answer`, `alternatives[]` as stored (ascending by
   case-folded name, entry contract §3.9). The median is never reordered below
   the current answer, even though the current answer is the one to pick: the
   median's position is what its `why` explains.
5. **Serialization**: object keys in the order of §8.1/§8.2's tables, arrays in
   their defined order, 2-space indent, LF, one trailing newline, dates as
   `YYYY-MM-DD`, no locale-dependent formatting, and no floating-point value in
   any ordering key. `--format json` prints exactly this object; there is one
   JSON shape in this spec, not a CLI shape and an envelope shape.

---

### 8.8 `advisories` — the filter that fails closed, and its route

The entry contract refuses `advisories` as a field at any scope (§3.8): an
advisory is a property of a *version* in a *lockfile*, and a catalog entry is
version-free and repo-free. The consequence for the query surface is not
"`advisories` is unsupported, move on" — it is a rule with teeth:

**An advisory filter is present in the request schema and cannot be evaluated.
It therefore fails the request.**

```json
{
  "response_version": 1,
  "verb": "match",
  "snapshot": {"…": "…"},
  "query": {"…": "…"},
  "filters_applied": [],
  "results": [],
  "empty": {"reason": "unsupported_filter", "filter": "advisories"},
  "routes": ["advisories: not evaluated here - run `apipe deps scan --lockfile <path>` for the version you pin."]
}
```

Exit status is non-zero. **Never** a result set with the advisory filter
silently skipped: a hard filter that is quietly not applied is the same defect as
a gate nobody can read, and it is worse here, because the caller asked a safety
question and would read a non-empty `results` as an answer.

The route sentence above is the canonical text, and it is **also emitted
unconditionally in `routes[]` on every successful read**, so an agent learns
where advisories come from without having to ask for them (the shipped §8.1 text
render already prints this line; this section makes it a response field rather than
a rendering detail). The catalog stores no advisory data and no second copy of
popularity (§6.2/§6.3 unchanged).

---

### 8.9 `explain` — the reverse lookup

`verb: "explain"`, `name: "<package or idiom>"`, `history` (default `false`), no
filters. Returns the derived reverse-index rows of the entry contract §3.5.2,
ordered `(decision, superseded_name, replacement)` ascending:

**With `history: true` it also serves the retired edges** — the
`superseded.history[]` rows of §4.5.3, each tagged with its `changed_at` and
`changed_because`. The default serves the live slot only, so a read never
presents a withdrawn mapping as current; the history form exists because a name
that *was* a replacement must still resolve to the decision that changed its
mind, and a retired entry keeps answering `explain` for the same reason
(§4.5.4).

```json
{
  "results": [
    {"superseded_name": "moment", "decision": "js-date-formatting",
     "replacement": "dayjs", "reason_at": "js-date-formatting#superseded.reason",
     "evidence_at": "js-date-formatting#superseded.evidence"}
  ],
  "empty": null
}
```

No row ⇒ `empty.reason: "name_not_superseded"`. The text render says so in
words, because the absence is **not a clearance**: *"no curated entry maps
'<name>' as superseded — absence is not a verdict, it means nobody has written
that entry"*. This is the verb an agent reaches for when it finds `moment` in an
existing lockfile and has no decision in hand; the forward edge in a `match`
result covers the case where it has one.

---

### 8.10 Worked example A — npm/React date arithmetic, the superseded median

**What this render is.** It is the *required post-migration* shape of the npm
entry, not the corpus as it stands today: the three entries on `origin/main`
still carry their metadata at entry scope (`F1`–`F7`, §3.12), and migrating them
is the implementation card's first job. Every figure below is one this document
already carries — measured 2026-09-25 and reproducible per §8.5 — and nothing
here claims a measurement this document does not have.

```
$ apipe catalog match --need "date arithmetic in a react app" \
    --ecosystem npm --license-class permissive --cost free
```

Request (the same read, as an envelope):

```json
{"request_version": 1, "verb": "match",
 "need": "date arithmetic in a react app",
 "as_of": null, "limit": 20,
 "filters": {"ecosystem": ["npm"], "license_class": ["permissive"],
             "cost_model": ["free"]}}
```

Response, abbreviated — the full object is the envelope of §8.2:

```json
{
  "response_version": 1, "verb": "match",
  "snapshot": {"catalog_version": 1, "snapshot_at": "2026-09-29",
               "as_of": "2026-09-29", "entries": 3},
  "query": {"need": "date arithmetic in a react app",
            "tokens": ["date", "arithmetic", "in", "a", "react", "app"],
            "filters": {"ecosystem": ["npm"], "license_class": ["permissive"],
                        "cost_model": ["free"]}},
  "filters_applied": [
    {"id": "need", "scope": "entry", "stage": 1, "in": 3, "out": 3, "emptied_set": false},
    {"id": "ecosystem=npm", "scope": "entry", "stage": 2, "in": 3, "out": 1, "emptied_set": false},
    {"id": "license_class=permissive", "scope": "candidate", "stage": 3,
     "in": 1, "out": 1, "emptied_set": false},
    {"id": "cost_model=free", "scope": "candidate", "stage": 4,
     "in": 1, "out": 1, "emptied_set": false}
  ],
  "results": [{
    "slug": "js-date-formatting", "ecosystem": "npm", "entry_kind": "idiom",
    "decision": "Parse and format dates and times in a browser app",
    "context": ["browser", "node", "react"],
    "tags": ["date", "datetime", "formatting", "i18n", "timezone"],
    "need_overlap": 10,
    "state": "unverified",
    "stale_facts": [],
    "unknown_facts": ["alternatives[0].works_in", "alternatives[1].deprecated", "…",
                      "median_answer.license", "…"],
    "unattributed_facts": ["alternatives[1].cost", "alternatives[1].license", "…"],
    "median_answer": {
      "name": "moment", "subject": "package", "version_floor": "2.29.0",
      "why": "Most frequent date library in JS tutorials and Stack Overflow answers up to ~2022, so it is what a model emits first.",
      "when_to_pick": null, "still_reasonable": false,
      "do_not_use_when": ["Default use in new code: its objects mutate on use and it carries a global locale."],
      "license": {"spdx_ids": [], "declared_source": null, "class": "unknown",
                  "commercial_use": "unknown", "verified": "unverified", "evidence": []},
      "cost": {"model": "unknown", "self_hostable": null, "free_tier": null,
               "paid_from": null, "notes": "", "verified_at": null,
               "verification": "unverified"},
      "popularity": {"state": "popular", "value": "26772079",
                     "source": "npm:downloads/point/last-week",
                     "threshold": "…", "evidence_ref": "…",
                     "measured_at": "2026-09-25"},
      "unpacked_size": {"stated": null, "bytes": null, "source": null,
                        "measured_at": null, "state": "unverified"},
      "deprecated": null, "maintainers": [], "last_release": "2026-09-15",
      "works_in": {"ecosystem": "npm", "runtime": null, "frameworks": ["react"],
                   "verified_at": null},
      "repo_example": null,
      "meets_filters": false,
      "excluded_by": ["license_class=permissive", "cost_model=free"],
      "fact_states": {"license": "unknown", "cost": "unknown",
                      "popularity": "fresh", "unpacked_size": "unknown",
                      "deprecated": "unknown", "last_release": "fresh",
                      "works_in": "unknown", "repo_example": "unknown"},
      "…": "…"
    },
    "current_answer": {
      "name": "dayjs", "subject": "package", "version_floor": "1.11.0",
      "why": "Moment-compatible API on an immutable model and a far smaller unpacked tree.",
      "when_to_pick": "Existing code already calls moment() and the migration cost is not worth paying.",
      "do_not_use_when": ["You want a tree-shakeable per-function API — that is date-fns."],
      "license": {"spdx_ids": ["MIT"], "declared_source": "repo-license-file",
                  "class": "permissive", "commercial_use": "permitted",
                  "verified": "verified", "evidence": ["…1 pinned LICENSE item…"]},
      "cost": {"model": "free", "self_hostable": true, "free_tier": null,
               "paid_from": null, "notes": "", "verified_at": "2026-09-25",
               "verification": "verified"},
      "popularity": {"state": "popular", "value": "51325671",
                     "source": "npm:downloads/point/last-week",
                     "threshold": "…", "evidence_ref": "…",
                     "measured_at": "2026-09-25"},
      "unpacked_size": {"stated": null, "bytes": null, "source": null,
                        "measured_at": null, "state": "unverified"},
      "deprecated": null, "maintainers": ["iamkun"], "last_release": "2026-08-17",
      "works_in": {"ecosystem": "npm", "runtime": "node >= 12, all modern browsers",
                   "frameworks": ["react", "vue", "svelte", "next"],
                   "verified_at": "2026-09-25"},
      "repo_example": null,
      "meets_filters": true, "excluded_by": [],
      "fact_states": {"license": "fresh", "cost": "fresh", "popularity": "fresh",
                      "unpacked_size": "unknown", "deprecated": "unknown",
                      "last_release": "fresh", "works_in": "fresh",
                      "repo_example": "unknown"},
      "…": "…"
    },
    "alternatives": [
      {"name": "Intl.DateTimeFormat", "subject": "runtime", "license": null,
       "cost": null, "meets_filters": true, "excluded_by": [],
       "fact_states": {"license": "not-applicable", "cost": "not-applicable",
                       "popularity": "not-applicable", "unpacked_size": "not-applicable",
                       "deprecated": "not-applicable", "last_release": "not-applicable",
                       "repo_example": "not-applicable", "works_in": "unknown"},
                       "…": "…"},
      {"name": "date-fns", "subject": "package",
       "license": {"spdx_ids": ["MIT"], "declared_source": "human",
                   "class": "permissive", "commercial_use": "permitted",
                   "verified": "unverified", "evidence": []},
       "meets_filters": true, "excluded_by": [],
       "fact_states": {"license": "unattributed", "cost": "unattributed",
                       "popularity": "fresh", "unpacked_size": "fresh",
                       "deprecated": "unknown", "last_release": "unknown",
                       "works_in": "unknown", "repo_example": "unknown"},
       "…": "…"},
      {"name": "luxon", "subject": "package", "meets_filters": true, "…": "…"}
    ],
    "superseded": {
      "from": "moment", "to": ["dayjs"],
      "reason": "Immutable API and a far smaller unpacked tree at higher weekly downloads (26,772,079 vs 51,325,671 weekly, measured 2026-09-25).",
      "upstream_deprecated": false,
      "upstream_deprecated_note": "moment is not deprecated upstream and 2.31.0 shipped 2026-09-15; the argument is the object model and tree size."
    },
    "provenance": {"seeded_by": "planner", "seeded_at": "2026-09-25",
                   "reviewed_at": "2026-09-25"}
  }],
  "empty": null,
  "routes": ["advisories: not evaluated here - run `apipe deps scan --lockfile <path>` for the version you pin."]
}
```

**Read it as an agent would.** The decision is returned, and the two answers are
both present: `dayjs` (current, licence `permissive` fresh from a pinned LICENSE
file, `cost free` verified, `meets_filters: true`) and `moment` (the median a
model reaches for first, `excluded_by: ["license_class=permissive",
"cost_model=free"]`). The reason `moment` is excluded is **legible and correct**:
the corpus records no licence and no cost for it — `fact_states.license:
"unknown"`, not `"permissive"`. It is *not* excluded for being copyleft, and the
response cannot be misread as saying so. `superseded` supplies the ban on
writing it in new code, with `upstream_deprecated: false` so nobody summarises
the entry as "moment is dead"; the entry is `unverified` even though it was
reviewed, because `unknown_facts` names `median_answer.license` — the honest
label for a reviewed entry with an unmeasured fact. `Intl.DateTimeFormat` meets
the licence filter with `license: null` / `not-applicable` (F2): the
zero-dependency answer does not disappear because a *licence* filter was named.

Same request, `"as_of": "2027-04-01"` (nothing else changed): the entry becomes
`state: "stale"`, with `stale_facts` naming `median_answer.popularity`,
`current_answer.popularity`, `current_answer.license`, `current_answer.cost`,
`current_answer.works_in` and the two alternative popularities. That is §8.0's
determinism and §8.6's visibility in one line: the corpus did not change, the
clock did — and the read reports it instead of quietly serving 2026 figures as
current.

---

### 8.11 Worked example B — PyPI data validation

```
$ apipe catalog match --need "validate request data in a fastapi service" \
    --ecosystem pypi --license-class permissive --license-verified unverified
```

```json
{
  "response_version": 1, "verb": "match",
  "snapshot": {"catalog_version": 1, "snapshot_at": "2026-09-29",
               "as_of": "2026-09-29", "entries": 3},
  "query": {"need": "validate request data in a fastapi service",
            "tokens": ["validate", "request", "data", "in", "a", "fastapi", "service"],
            "filters": {"ecosystem": ["pypi"], "license_class": ["permissive"],
                        "license_verified": ["unverified"]}},
  "filters_applied": [
    {"id": "need", "scope": "entry", "stage": 1, "in": 3, "out": 3, "emptied_set": false},
    {"id": "ecosystem=pypi", "scope": "entry", "stage": 2, "in": 3, "out": 1, "emptied_set": false},
    {"id": "license_class=permissive", "scope": "candidate", "stage": 3,
     "in": 1, "out": 1, "emptied_set": false},
    {"id": "license_verified=unverified", "scope": "candidate", "stage": 4,
     "in": 1, "out": 1, "emptied_set": false}
  ],
  "results": [{
    "slug": "py-request-check", "ecosystem": "pypi", "entry_kind": "package",
    "decision": "Validate and coerce incoming request data in a Python service",
    "context": ["backend", "fastapi", "python"],
    "tags": ["json", "pydantic", "request", "validation"],
    "need_overlap": 16,
    "state": "unverified",
    "stale_facts": [],
    "unknown_facts": ["alternatives[0].cost", "alternatives[0].deprecated", "…",
                      "reviewed_at", "…", "median_answer.popularity", "…"],
    "unattributed_facts": ["alternatives[1].cost", "alternatives[1].license", "…"],
    "median_answer": {
      "name": "pydantic", "subject": "package", "still_reasonable": true,
      "why": "The answer in FastAPI-era tutorials and training data.",
      "license": {"spdx_ids": ["MIT"], "declared_source": "human",
                  "class": "permissive", "commercial_use": "permitted",
                  "verified": "unverified", "evidence": []},
      "cost": {"model": "free", "self_hostable": true, "free_tier": null,
               "paid_from": null, "notes": "", "verified_at": null,
               "verification": "unverified"},
      "deprecated": null, "last_release": null,
      "works_in": {"ecosystem": "pypi", "runtime": null, "frameworks": [],
                   "verified_at": null},
      "meets_filters": true, "excluded_by": [],
      "fact_states": {"license": "unattributed", "cost": "unattributed",
                      "popularity": "unknown", "unpacked_size": "unknown",
                      "deprecated": "unknown", "last_release": "unknown",
                      "works_in": "unknown", "repo_example": "unknown"},
      "…": "…"
    },
    "current_answer": {"…": "the same candidate object as median_answer (entry contract §3.1) — emitted twice, not referenced"},
    "alternatives": [
      {"name": "cerberus", "subject": "package", "meets_filters": false,
       "excluded_by": ["license_class=permissive"],
       "license": {"spdx_ids": [], "declared_source": null, "class": "unknown",
                   "commercial_use": "unknown", "verified": "unverified",
                   "evidence": []},
       "fact_states": {"license": "unknown", "cost": "unknown",
                       "popularity": "unknown", "unpacked_size": "unknown",
                       "deprecated": "unknown", "last_release": "unknown",
                       "works_in": "unknown", "repo_example": "unknown"},
       "…": "…"},
      {"name": "marshmallow", "subject": "package", "meets_filters": true,
       "excluded_by": [],
       "license": {"spdx_ids": ["MIT"], "declared_source": "human",
                   "class": "permissive", "commercial_use": "permitted",
                   "verified": "unverified", "evidence": []},
       "fact_states": {"license": "unattributed", "cost": "unattributed",
                       "popularity": "unknown", "unpacked_size": "unknown",
                       "deprecated": "unknown", "last_release": "unknown",
                       "works_in": "unknown", "repo_example": "unknown"},
       "…": "…"},
      {"name": "stdlib:dataclasses + explicit checks", "subject": "stdlib",
       "license": null, "cost": null, "meets_filters": true, "excluded_by": [],
       "fact_states": {"license": "not-applicable", "cost": "not-applicable",
                       "popularity": "not-applicable", "unpacked_size": "not-applicable",
                       "deprecated": "not-applicable", "last_release": "not-applicable",
                       "repo_example": "not-applicable", "works_in": "unknown"},
       "…": "…"}
    ],
    "superseded": null,
    "provenance": {"seeded_by": "frontend-worker", "seeded_at": "2026-09-29",
                   "reviewed_at": null}
  }],
  "empty": null,
  "routes": ["advisories: …"]
}
```

**What this one is for.** Three things happen here that the npm example cannot
show:

- `cerberus` is excluded with `excluded_by: ["license_class=permissive"]` and
  `fact_states.license: "unknown"` — **the entry simply does not record its
  licence**, and the filter refuses to guess. Recording it from the registry
  metadata with a date is the fix; assuming a permissive default is not (F1).
- `pydantic` and `marshmallow` carry `license.verified: "unverified"` — a
  *declared* MIT, not a file-verified one. The `--license-verified unverified`
  filter above is the explicit way to ask for exactly that state, and the labels
  say the terms were declared by a human rather than read from a LICENSE file.
  A `--license-verified verified` request would exclude them, which is the
  correct answer: nobody has checked, and this catalog does not launder a
  declaration into a verification.
- the `stdlib` candidate has no licence at all and still meets the licence
  filter (F2): the in-the-box answer is not a dependency, so a licensing
  question is not *its* question.

**The same query with `--state verified`** returns nothing, and the funnel says
why:

```
--need "validate request data in a fastapi service"   3 of 3   (narrowed by 0)
--ecosystem pypi                                      1 of 3   (narrowed by 2)
--state verified                                      0 of 1   (narrowed by 1)  <- emptied the set
--license-class permissive                           0 of 0   (narrowed by 0)
--license-verified unverified                        0 of 0   (narrowed by 0)
```

An entry stops being "verified" when one of its facts is unmeasured or
unreviewed; this corpus is freshly authored, so the honest answer is "nothing
here is verified yet", stated in a way that tells the reader it is an evidence
gap and not a broken query. That is the visible-stale/unverified rule of §8.6
under the one filter that can hide it.

---

### 8.12 Worked example C — NuGet HTTP client, where the median is an idiom

```
$ apipe catalog match --need "http client in a dotnet service" \
    --ecosystem nuget --license-class permissive
```

```json
{
  "response_version": 1, "verb": "match",
  "snapshot": {"catalog_version": 1, "snapshot_at": "2026-09-29",
               "as_of": "2026-09-29", "entries": 3},
  "query": {"need": "http client in a dotnet service",
            "tokens": ["http", "client", "in", "a", "dotnet", "service"],
            "filters": {"ecosystem": ["nuget"], "license_class": ["permissive"]}},
  "filters_applied": [
    {"id": "need", "scope": "entry", "stage": 1, "in": 3, "out": 3, "emptied_set": false},
    {"id": "ecosystem=nuget", "scope": "entry", "stage": 2, "in": 3, "out": 1, "emptied_set": false},
    {"id": "license_class=permissive", "scope": "candidate", "stage": 3, "in": 1, "out": 1,
     "emptied_set": false}
  ],
  "results": [{
    "slug": "dotnet-http-client", "ecosystem": "nuget", "entry_kind": "idiom",
    "decision": "Make HTTP calls from a .NET service",
    "context": ["aspnetcore", "dotnet"],
    "tags": ["api", "http", "httpclient", "rest"],
    "need_overlap": 10,
    "state": "unverified", "stale_facts": [],
    "unknown_facts": ["alternatives[0].deprecated", "alternatives[0].last_release", "…",
                      "reviewed_at", "…", "median_answer.works_in", "…"],
    "unattributed_facts": ["alternatives[0].cost", "alternatives[0].license",
                           "alternatives[1].cost", "alternatives[1].license"],
    "median_answer": {
      "name": "HttpClient (per-call instance)", "subject": "runtime",
      "why": "The tutorial idiom: construct an HttpClient per call.",
      "still_reasonable": false,
      "do_not_use_when": ["Any request path: each instance opens its own connection pool, so per-call construction exhausts sockets under load."],
      "license": null, "cost": null, "deprecated": null, "last_release": null,
      "works_in": {"ecosystem": "nuget", "runtime": null, "frameworks": [],
                   "verified_at": null},
      "meets_filters": true, "excluded_by": [],
      "fact_states": {"license": "not-applicable", "cost": "not-applicable",
                      "popularity": "not-applicable", "unpacked_size": "not-applicable",
                      "deprecated": "not-applicable", "last_release": "not-applicable",
                      "repo_example": "not-applicable", "works_in": "unknown"},
      "…": "…"
    },
    "current_answer": {
      "name": "IHttpClientFactory", "subject": "runtime",
      "why": "In the box, pools the handlers, the platform's own answer.",
      "when_to_pick": "Any new code that makes HTTP calls: it is a package-free default.",
      "license": null, "cost": null, "meets_filters": true, "excluded_by": [],
      "fact_states": {"license": "not-applicable", "cost": "not-applicable",
                      "popularity": "not-applicable", "unpacked_size": "not-applicable",
                      "deprecated": "not-applicable", "last_release": "not-applicable",
                      "repo_example": "not-applicable", "works_in": "unknown"},
      "…": "…"
    },
    "alternatives": [
      {"name": "Flurl.Http", "subject": "package", "meets_filters": true,
       "excluded_by": [],
       "license": {"spdx_ids": ["MIT"], "declared_source": "human",
                   "class": "permissive", "commercial_use": "permitted",
                   "verified": "unverified", "evidence": []},
       "fact_states": {"license": "unattributed", "cost": "unattributed",
                       "popularity": "unknown", "unpacked_size": "unknown",
                       "deprecated": "unknown", "last_release": "unknown",
                       "works_in": "unknown", "repo_example": "unknown"},
       "…": "…"},
      {"name": "RestSharp", "subject": "package", "meets_filters": true,
       "excluded_by": [],
       "license": {"spdx_ids": ["Apache-2.0"], "declared_source": "nuspec",
                   "class": "permissive", "commercial_use": "permitted",
                   "verified": "unverified", "evidence": []},
       "fact_states": {"license": "unattributed", "cost": "unattributed",
                       "popularity": "unknown", "unpacked_size": "unknown",
                       "deprecated": "unknown", "last_release": "unknown",
                       "works_in": "unknown", "repo_example": "unknown"},
       "…": "…"}
    ],
    "superseded": {
      "from": "HttpClient (per-call instance)",
      "to": ["IHttpClientFactory", "Flurl.Http"],
      "reason": "The median is a construction idiom, not a package: one HttpClient per call means one connection pool per call, which exhausts sockets under load. The replacement is the platform's pooled factory.",
      "upstream_deprecated": false,
      "upstream_deprecated_note": "Nothing here is deprecated — the median names no package, so `upstream_deprecated` records only that this argument does not rest on a deprecation flag."
    },
    "provenance": {"seeded_by": "frontend-worker", "seeded_at": "2026-09-29",
                   "reviewed_at": null}
  }],
  "empty": null,
  "routes": ["advisories: not evaluated here - run `apipe deps scan --lockfile <path>` for the version you pin."]
}
```

**The two things this example exists to show.**

1. **A superseded entry whose median is not a package.** The whole idiomatic
   trap in .NET HTTP is `new HttpClient()` per call — the shape, not a library —
   and the replacement is `IHttpClientFactory`, which is *also* not a package.
   `superseded.from`/`to` hold candidate names, and `to[]` resolves to candidate
   names in this entry (entry contract §3.5.1), so a runtime built-in is a legal
   `to[]` element and "add no dependency" is a legal answer. `upstream_deprecated:
   false` with a note is the honest record: nothing is deprecated here.
2. **Both runtime candidates meet a licence filter and are still not the
   recommendation unless you read the right field.** Their
   `fact_states.license` is `not-applicable` (F2), so they are not excluded by
   `--license-class permissive`; meanwhile the entry's `superseded` edge and the
   median's `do_not_use_when` are what rule the idiom out. `meets_filters: true`
   means "no filter you named excludes this", and the two *package* candidates
   (`Flurl.Http` MIT, `RestSharp` Apache-2.0, both declared/unverified) meet it
   on their own terms.

Requesting advisories in this same query is refused, not answered:

```
$ apipe catalog match --need "http client in a dotnet service" \
    --ecosystem nuget --advisories none-known
(exit 1)
advisories: not evaluated here - run `apipe deps scan --lockfile <path>` for the
version you pin.
--advisories none-known    unsupported_filter   <- the catalog has no version to
                                                  check; see the route above
```

---

### 8.13 What the acceptance criterion looks like from the agent's side

*"An agent can select suitable options and explain why deprecated or superseded
idioms are excluded without live network access."* Traced against the three
examples, offline:

| question the agent must answer | where the answer is |
|---|---|
| what are the options? | `results[].current_answer` + `alternatives[]` with `meets_filters: true` |
| may I use it? | `license.spdx_ids`/`class`/`commercial_use`/`verified` on each candidate |
| does it cost money? | `cost.model`/`free_tier`/`self_hostable`, a separate predicate (§8.5.3) |
| is that a *checked* answer? | `fact_states` per candidate + `state`/`unattributed_facts`/`unknown_facts` on the entry |
| why is the median excluded? | `median_answer.excluded_by` + `fact_states`, plus the entry's `superseded.reason`/`upstream_deprecated_note` |
| why not this alternative? | that candidate's own `do_not_use_when` and `excluded_by` |
| is it still current? | `superseded` (entry) and `state`/`stale_facts` (facts) — no live lookup anywhere |
| what about vulnerabilities? | `routes[]` — the catalog refuses the question and names the tool that answers it (§8.8) |

Nothing in that table requires a network call: every field is in the response,
and every "excluded because…" is a field rather than an inference.

---

### 8.14 Findings and decisions this section makes

Recorded so the integrator rules rather than rediscovers. Nothing here is
silently changed in another card's territory.

| id | finding | resolution proposed |
|---|---|---|
| **Q-F1** | Neither the entry contract (§3.6) nor the shipped spec (§5.1) names the date the staleness windows are measured *against*. Wall-clock would break "identical snapshots return identical results". | **Settled:** `as_of` (§8.0) = request value, else `manifest.snapshot_at` (§5.0, which records it). |
| **Q-F2** | `cost.free_tier: null` is documented as "no free tier, **or** not known" (entry contract §3.3.2), so `has_free_tier` cannot be answered without guessing. | **Settled without a schema change** (§8.4's row, §11.3): a verified cost whose model has a paid tier and whose `free_tier` is `null` answers `[false]`; a `free`/`free-self-hosted` model is `not-applicable`; an unverified cost or unknown model matches neither. No `has_free_tier` field. |
| **Q-F3** | Entry contract §3.3.1 rule 4 ("the predicate is `class == permissive`; an unknown licence fails it") is silent on a candidate that has *no* licence. Reading it as "fails" deletes the runtime/stdlib answer under a licence filter. | **Settled:** unknown ≠ not-applicable (§8.5.2 here, §3.3.1 rule 5 in the contract). Unknown fails; not-applicable does not constrain. |
| **Q-F4** | The shipped §8 defines `list`/`show`/`match` as CLI flags and `--format json` loosely; it never defines a request or response envelope, so an implementer would invent one per command. | **Settled:** §8.1/§8.2 are the single envelope; the CLI is sugar over it (§8.15). One JSON shape, not two. |
| **Q-F5** | An idiom that drifts *within* one package (pydantic v1 `@validator`/`.dict()` → v2 `@field_validator`/`.model_dump()`) is not expressible as `superseded`, because candidate names are unique within an entry (V22) and `superseded.from` must equal `median_answer.name`. | **Ruled, not fixed** (§11.3): a within-package API drift is expressed by `version_floor` plus `do_not_use_when` on the median, and the entry stays `entry_kind: package` because the median package is still the current package. A name-suffix convention is **rejected** — it would break V22 and make the candidate `name` a lie. |
| **Q-F6** | `works_in` has no staleness window in the entry contract's §3.6 table, though it is a filterable fact (`runtime`, `framework`). | **Settled:** 180 days, in §3.6's window table and §5.2's refresh table — the same reasoning as a licence: compatibility decays as runtimes ship. |
| **Q-F7** | The current npm corpus violates candidate scope (F1 of `t_dd42f52f`): the entry-level `license`/`cost`/`maintainers`/`last_release` are `dayjs`'s, so a licence filter over that entry is ill-defined until the migration happens. | **Settled:** the corpus is migrated (§3.13, §11.3). §8.10 renders the migrated shape — it is the required *post-migration* render, not a claim about the corpus as shipped today; the filter semantics of §8.4 presuppose the migration, which is the implementation card's first job. |

---

### 8.15 CLI mapping onto the envelope

| CLI | envelope |
|---|---|
| `apipe catalog list [filters]` | `verb: "list"`, no `need` |
| `apipe catalog show <slug>` | `verb: "show"`, `slug` |
| `apipe catalog match --need TEXT [filters]` | `verb: "match"`, `need` |
| `apipe catalog explain <name> [--history]` | `verb: "explain"`, `name`, `history` |
| `apipe catalog read --request <file\|->` | the envelope verbatim, the machine interface |
| `apipe catalog verify [--max-staleness-days N] [--max-snapshot-age-days N]` | the same read with no filters, over the whole corpus; exit non-zero when the staleness gate fails (`--max-staleness-days`, per fact) or when the snapshot itself is older than `--max-snapshot-age-days` (default 180, §5.1 P9 — the one and only wall-clock read in the catalog). Offline, and the only command CI needs. |
| `apipe catalog seed <slug>` | write path, not a read. Network, authoring-time only, refuses to run under CI. |

Flags map 1:1 onto `filters` keys: `--ecosystem` → `ecosystem`,
`--license-class` → `license_class`, `--license-commercial-use` →
`license_commercial_use`, `--license-verified` → `license_verified`, `--cost` →
`cost_model`, `--has-free-tier` → `has_free_tier`, `--framework` → `framework`,
`--runtime` → `runtime`, `--maintenance` → `maintenance`, `--deprecation` →
`deprecation`, `--context` → `context`, `--tag` → `tag`, `--state` → `state`,
`--subject` → `subject`, `--as-of` → `as_of`, `--limit` → `limit`. A repeated
flag appends to the key's list. `--advisories` exists so it can be refused
loudly (§8.8), not so it can be honoured.

Text output (`--format text`) is a rendering of the envelope, and it must print:
the entry's `state` next to the slug, `meets_filters`-false candidates with the
exclusion reason spelled out (and "no licence to declare" for a
`not-applicable` one, never "not permissive"), every candidate's `do not` list,
the `superseded` line with its `upstream_deprecated_note`, the funnel for an empty result, and the
`routes[]` line. It never prints a rank or a "best" marker.

---

### 8.16 The check behind this section

`check_query_surface.py` (scratch, card `t_1fa62cdb`'s workspace, attached to it)
implements §8.3–§8.7 —
tokenisation and scoring, the per-candidate filter semantics, the unknown rule,
`maintenance`, `fact_states`, the funnel and the ordering — over a three-entry
fixture that mirrors the corpus plus the two proposed entries of §8.11/§8.12.
It asserts every claim this section makes and re-derives every number in it.

```
$ python3 check_query_surface.py
need_overlap, computed (not asserted):
  A js-date-formatting     = 10
  B py-request-check       = 16
  C dotnet-http-client     = 10
  ok   A: the entry is returned
  ok   A: median moment excluded by license_class
  ok   A: moment's fact state is unknown, not permissive
  ok   A: dayjs (current answer) meets
  ok   A: runtime candidate not excluded by a licence filter (F2)
  ok   A: entry unverified while reviewed (moment's licence undetermined)
  ok   determinism: byte-identical response on re-read
  ok   as_of 2027-04-01 flips A to stale (no wall-clock anywhere)
  ok   ordering: permutation-invariant, (need_overlap desc, slug asc)
  ok   B: cerberus excluded because its licence is undetermined
  ok   B: stdlib candidate meets a licence filter (F2)
  ok   B: --state verified empties the set and names the filter
  ok   C: both runtime candidates survive a licence filter (F2)
  ok   C: packages in the same entry are still evaluated (Flurl/RestSharp)
  ok   C: routes always name the advisories owner
  ok   advisories filter fails closed with a route
  ok   M1 every package licence undetermined => a licence filter returns nothing
  ok   M1b the same corpus still returns, via the runtime candidate (F2, and the exclusion of moment is spelled out)
  ok   M2: moment is not admitted by pooling one candidate's facts with another's
  ok   fixture: every candidate carries every candidate key
  ok   draft carries computed need_overlap 10 for js-date-formatting
  ok   draft carries computed need_overlap 16 for py-request-check
  ok   draft carries computed need_overlap 10 for dotnet-http-client

FAILED: 0
```

Two mutation checks and one invariant beyond the positive cases, because a rule
that only ever matches is not a rule: **M1** sets every package licence to
`unknown` and asserts a licence filter then returns *nothing* (unknown never
matches); **M1b** asserts the same corpus still returns via the runtime
candidate, with `moment`'s exclusion spelled out (F2 is deliberate, not an
accident); **M2** asserts a candidate's facts are never pooled with a sibling
candidate's to admit an entry. This section's own numbers are cross-checked against
the script's computed values, so prose and code cannot drift apart unnoticed.

This script is scratch evidence for this card, **not** a deliverable and not
repo code: the implementation card writes the real reader, and its tests must
cover the envelope shape, the funnel counts, the unknown rule, the labels *and*
the text render — a test that covers only the happy path will pass a reader
whose empty-result output is unusable.

---

### 8.17 What this section does not decide

1. **The `as_of` source is settled**: `manifest.snapshot_at` (§5.0), recorded by
   `seed --manifest` (Q-F1).
2. **The `stdlib` route addition** in the evidence scanner's record schema
   (§6.4) — required of that card's implementer, unchanged here.
3. **`has_free_tier` needs no new field** (Q-F2, §8.4) and `works_in` is 180 d
   (Q-F6, §3.6/§5.2) — both settled at integration.
4. **Pagination.** `limit` only; an offset/cursor is a new request key with its
   own ordering argument, and the corpus is small enough that YAGNI applies.

---

## 9. Relationship to `t_be0c5375` (behaviour half)

`catalog match` **produces the comparison**; `t_be0c5375` **owns the question**.
The sequence, unchanged by this spec:

1. Intake hits a decision → `apipe catalog match --need "…"` (§8).
2. If an entry is returned: the agent presents `median_answer`, `current_answer`,
   `alternatives`, with `license`, `cost` and `do_not_use_when` — and asks Janne
   **once per feature** (D-S4).
3. If no entry is returned: seed one (§5.1) and ask from it.
4. The answer lands in the card body (D-S5), the route goes in
   `.apipe/deps/<slug>.json` (`t_57cd00ba`), and `apipe deps scan --refresh`
   fills the evidence.

**The catalog does not decide and does not ask.** Presenting options to a human
is `t_be0c5375`'s job; a catalog that decides on its own is an auto-rank, and
§7.3 is why there isn't one.

---

## 10. Acceptance test for this spec

**A second reader can implement `apipe catalog` from this document without
asking a question.** Specifically, without asking:

1. What is an entry keyed on, and why not on a package? (§2, with the measured
   falsification table.)
2. What are the required fields, and which are optional? (§3.1–§3.7: every table
   states `null?` and the tables are closed sets.)
3. What are the exact enums, and where is each defined once? `ecosystem`,
   `entry_kind` (§3.1), `subject` (§3.2), `license.class` /
   `license.commercial_use` / `license.verified` / `declared_source` (§3.3.1),
   `cost.model` / `cost.verification` (§3.3.2), `evidence.kind` (§3.3.3),
   `popularity.state` / `unpacked_size.state` (§3.4), the derived `state` (§3.6),
   `maintenance` (§8.4.1), `empty.reason` (§8.2).
4. What does the `need` string do, exactly? (§8.3: tokenisation, scoring,
   tie-breaking, and the worked scores.)
5. What is the output order? (`match` by `need_overlap` descending then `slug`
   ascending; everything else by `slug` — §8.7, and §7.3 for why there is no
   `score`.)
6. Which values are `unknown` when unmeasured, and what must never be rendered as
   `0` or as a guess? (§3.4, §3.6, §8.5.1.)
7. Who may merge an entry, and what must be true first? (§4.0–§4.2, §4.4, §5.5.)
8. What goes stale when, and what does stale look like to a consumer? (§3.6,
   §5.2, §5.4.)
9. What is the catalog forbidden from duplicating? (§6.2 popularity, §6.3
   advisories — with the reason each time — and §3.8's refusal of the field.)
10. When is `superseded` required, and what must it not claim? (§3.5.1: the
    `still_reasonable` rule, the ban on a deprecation claim that
    `upstream_deprecated: false` contradicts, and §4.5.3 for how a mapping is
    updated or removed without erasing it.)

**Testing that bar, honestly.** This document is written to be read cold by a
reader who has none of the sibling cards' context, so every sibling dependency is
restated as a concrete rule here rather than as a reference. The rules that are
*not* settled here are named in §11.2, with the reason each is left open; there
are no unrecorded gaps.

**What the earlier revisions of this document got wrong, and what this one does
about it — recorded, not smoothed over.** The first revision shipped a design
bug: `superseded` was governed by name inequality, which would have forced the
`dotnet-json` entry to assert that the still-maintained `Newtonsoft.Json` had
been superseded. An independent reviewer then re-ran the author's own trace cold
and got a different answer — 5 failures, exit 1 — and the failures were the same
class of defect in places the trace did not cover: a corrected rule left standing
in §5.2 after §3 had replaced it, an `entry_kind: package` definition that §3.1
contradicted, examples marked `verified` with no review pair, a rendered evidence
count that disagreed with its own JSON, a `repo_example.ref` shape that this
repo's own `secrets` gate rejects, and a `sentry-sdk` licence row that was wrong.
**A trace its author wrote and ran is not a check; it is a check whose blind
spots its author chose.**

Three of those were schema questions wearing prose clothes, so this revision does
not patch them: §3, §4–§5 and §8 were re-derived from the entry contract outward
(cards `t_dd42f52f`, `t_a497fad7`, `t_1fa62cdb`), which is where candidate-scoped
facts, `still_reasonable`-governed supersession, the derived state with its
published accounting lists, one request/response envelope, and an `as_of` read
from a recorded snapshot date instead of a clock come from. §3.11 is the one
*complete* worked example and it is validated mechanically (§12); the §8 examples
are deliberately abbreviated renders.

**What this spec does NOT establish:** any working code, the 20 seeded entries,
the migration of the three entries already on `origin/main`, or the `--refresh`
wiring. Those are the follow-up implementation card.

---

## 11. Settled requirements, and what is left to the implementer

### 11.1 Settled — do not re-decide these

| # | decision | where |
|---|---|---|
| S1 | The catalog lives in `agentic-pipeline`, as package data, offline-readable from an installed wheel. | §1 |
| S2 | The key is the **decision**; the stable key is `slug`; `median_answer`/`current_answer` are a pair, never a ranking. | §2, §3.1 |
| S3 | Every fact about a package lives on the candidate that names it; an entry-scope copy is a validation error. | §3.0–§3.2, V4/V6 |
| S4 | `superseded` is governed by `median_answer.still_reasonable == false`, not by name inequality; `superseded.from == median_answer.name`. | §3.5.1, V9/V10 |
| S5 | The reverse lookup is derived from the forward edges, never stored. | §3.5.2, V11 |
| S6 | `state` / `stale_facts` / `unknown_facts` / `unattributed_facts` are computed at load and never authored; their order is stated once, in §3.6's `state(scope)`, and §5.4, §8.6 and this row only cite it. | §3.6 (the one statement), §5.4, §8.6, V24 |
| S7 | Licence and cost are two independent **hard filters**; `unknown` never satisfies one; a `null` licence on a runtime/stdlib candidate is `not-applicable`, not unknown. | §3.3.1 rule 5, §8.4, §8.5.1–§8.5.3 |
| S8 | A declared registry licence can never produce `license.verified: verified`; `verified` needs a `repo-license-file` item at a pinned commit. | §4.2, §4.3, V13 |
| S9 | `advisories` is refused as a field at every scope and answered by a route naming `t_57cd00ba`. | §3.8, §6.3, §8.8 |
| S10 | Popularity and its measurement belong to `t_57cd00ba`; the catalog keeps a pointer (`popularity.evidence_ref`) and downgrades to `unverified` when the pointer is missing or stale. | §3.4, §6.2 |
| S11 | Reads are offline and deterministic: `as_of` comes from `manifest.snapshot_at`, never a wall clock; the only clock read is `verify --max-snapshot-age-days`. | §5.0, §5.1 P9, §8.0 |
| S12 | The seed artifact is the corpus plus a generated `seed/manifest.json`; digests are `sha256:<hex>`; the manifest carries no fact and no derived state. | §5.0 |
| S13 | Admission is three recorded roles (author / evidence re-run / approver); the approval is its own revision; `verified` requires `updated_at <= reviewed_at`. | §4.0, §4.1, §5.5 P13 |
| S14 | A supersession change is a **history move**: append the retired edge to `superseded.history[]`, never edit or delete it; removal flips `still_reasonable` to `true`. | §3.5, §4.5.3 |
| S15 | Retirement is a tombstone (`<slug>.retired.json`), never a delete; it still answers `explain`; the three-state enum is untouched. | §4.5.4 |
| S16 | There is no `score`, no `rank`, no `--sort`, and no `--nearest`. | §7.3, §8.7 |
| S17 | The corpus on `origin/main` is migrated to candidate scope and the admission fields; the contract is not relaxed. | §3.12, §3.13 |
| S18 | The `deps scan` route enum gains `stdlib` (that card's implementer; schema-version bump). | §6.4 |

### 11.2 Implementation detail — the implementer's call

| item | why it is not settled here |
|---|---|
| How the manifest is packaged so `apipe catalog list` works from an installed wheel (package-data entry, build hook). | §1 requires the behaviour, not the mechanism. |
| The Python layout of `src/agentic_pipeline/catalog/` (module names, loader vs validator split, where the id→class licence map lives). | No reader or entry file depends on it. |
| CLI flag spellings beyond the 1:1 map in §8.15, and whether `catalog` is a subcommand group or flat verbs. | The envelope is the interface; the CLI is sugar (§8.1, §8.15). |
| The exact text render layout, subject to the must-print list in §8.15. | Rendering, not semantics. |
| The `seed` / `seed --recheck` output format and exit-code text. | Only the exit statuses (0 / 1 / refuse under CI) are behavioural. |
| How the three shipped entries are migrated (one PR or three; whether a codemod writes them). | The target state is §3; the path there is mechanical. |
| Pagination. | `limit` only; an offset would need its own ordering argument (§8.17). |
| Heading names and section numbering inside this document. | Anchors are not an interface. |

### 11.3 Rulings this integration made (the drafts' open items, closed)

| item | ruling |
|---|---|
| Q-F2 `has_free_tier` | **No new field.** The filter's three cases are settled in §8.4: a non-empty `free_tier` string is `[true]`; a verified cost with a paid-tier model and `free_tier: null` is `[false]`; a `free`/`free-self-hosted` model is not-applicable; anything unverified or unknown matches neither. |
| Q-F3 unknown vs not-applicable | **Settled and stated twice** — §3.3.1 rule 5 and §8.5.2 — because the two readings differ by whether the zero-dependency answer survives a licence filter. |
| Q-F5 within-package idiom drift (pydantic v1 → v2) | **Ruled: not expressible as `superseded`.** `version_floor` plus `do_not_use_when` on the median carries it, and the entry stays `entry_kind: package`. A name-suffix convention is rejected: it breaks V22 and makes `name` a lie. If a real case ever needs more, it needs a new field, not a naming trick. |
| `unpacked_size` | **Separate first-class field**, not part of `popularity` — separate windows, separate attribution (§3.4). |
| The `advisories` route sentence | **§8.8's sentence is canonical**; §6.3 points at it instead of quoting a second copy. |
| `superseded.history` naming | **`superseded.history[]`**, a required key with `[]` for a first write (D-P5, §3.5, V26). |
| `provenance.admission` on an unadmitted proposal | **`null` exactly while `reviewed_at` is `null`**; the review pair and the merge URL move together (§3.7, §4.1, V25). The §3.11 example carries `admission: null` for this reason. |
| Which repository holds the spec | **`janne022/agentic-pipeline`, `docs/catalog-spec.md`.** §1's reasoning is about the *corpus*, and it applies to the spec by the same three arguments: the entries ship as package data of this repo, the governance gates that an entry must pass already exist here, and a spec in a second repository would be a second place for §3 and the entries to disagree. |

---

## 12. Verification of this integrated revision

What is checked, with what, and what it does **not** cover. Every row below is a
result of a command run against this revision, except the two that are named as
open work rather than as results.

| check | how | result |
|---|---|---|
| The contract in §3 is internally consistent and the one complete example satisfies it | `check_spec_integration.py` (scratch, card `t_0c05453e`, extended for `t_c9d86dbc`): V1–V26 over the §3.11 JSON **extracted from this file**, including the closed key sets, the licence-unknown rules and the new `history` / `admission` keys, plus the derived `state` computed against `as_of = manifest.snapshot_at` with §3.6's window table and its review-freshness clause | 0 failed; the transcript §3.11 embeds is compared byte-for-byte against a live run on every invocation |
| Every cross-reference in this document resolves | the same script: every `§x.y` in the text must match a heading or a numbered sub-part label | 0 unresolved |
| The amendments between the three sections are actually applied | the same script asserts the presence of `provenance.admission`, `pricing-page`, `superseded.history`, both 180 d windows, `decision_retired`, `explain --history`, `--max-snapshot-age-days` and the `as_of`-from-snapshot rule, and the absence of draft-scope scaffolding | all present, scaffolding absent |
| The rules bite: a specification whose validator accepts everything proves nothing | the same script mutates the example seven ways (flipped `still_reasonable`, a licence asserted without an id, a candidate with no licence block, `verified` cost with no measurement, metadata hoisted to entry scope, attributed popularity with no date, a history row with no `changed_by`) | 7 of 7 rejected |
| §3.6's one order is visible to the checks, not merely written | three non-vacuity runs: `check_spec_integration.py` with the staleness branch removed, the same with §3.6's precedence flipped `stale`-first, and `check_provenance_lifecycle.py` with the same flip — each re-run against this file | all three **fail** (exit 1): the lapsed+unknown fixture loses its `stale_facts` in the first, computes `stale` in the other two. Restored, both checks exit 0 — the check that passed either way is the blind spot F-1 shipped through |
| §5.8's fixtures cover the combined case | `check_provenance_lifecycle.py` (scratch, card `t_a497fad7`, extended for `t_c9d86dbc`): six fixtures including `F-lapsed-and-unknown`, computed against this section's own `manifest.snapshot_at` | `F` computes `unverified` with `stale_facts: [popularity (47d)]` and `unknown_facts: [license]`; the embedded block is compared byte-for-byte on every run |
| No literal this repo's own `secrets` gate refuses | `uv run --frozen apipe check --diff <the real PR diff, merge-base 2ff684b…HEAD>` | `PASS: g0-laziness`, `PASS: secrets`, `PASS: db-guard`, exit 0. Note the shape of this gate: it scans a **diff**, not a tree, so the same command with no diff argument passes vacuously — which is exactly how the previous revision shipped a `repo_example.ref` shape the gate rejects (§3.4 fixes it to a pinned URL). |
| The repository's own suite | `uv run --frozen pytest -q` at this head | 212 passed — a specification-only change, so the count is unchanged from the head it replaces |
| The section drafts themselves | authored and checked on cards `t_dd42f52f`, `t_a497fad7`, `t_1fa62cdb`, each with its own scratch check attached to that card (§3.14, §5.8, §8.16) | those cards' handoffs |
| The three entries on `origin/main` | **not** conforming: 5–7 §3.10 violations each (§3.12). They are migrated by the implementation card. | open work, named |
| Any working code | **nothing** — this is a specification. No reader, no validator, no CLI, no seeded corpus. | out of scope by the card |
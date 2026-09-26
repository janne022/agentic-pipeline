# Catalog spec — the decision-keyed package and idiom catalog

Status: specification. No code in this PR.
Card: `t_9e20fcd3` (spec half) · sibling: `t_57cd00ba` (`hpipe deps scan`, evidence half) · behaviour half: `t_be0c5375`
Verified against `origin/main` at `2ff684b`.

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

**Decision: the catalog lives in `hermes-pipeline`, not in a separate repo.**

Layout, mirroring the vendored-runner precedent already in this codebase
(`.hermes/pipeline/*.py` is a vendored copy of `src/hermes_pipeline/*.py`):

| what | path in `hermes-pipeline` | role |
|---|---|---|
| schema + loader + query | `src/hermes_pipeline/catalog/` | **code** (follow-up card) |
| curated entries | `src/hermes_pipeline/catalog/entries/<ecosystem>/<slug>.json` | **data**, shipped as package data |
| optional per-repo pin | `<repo>/.hermes/catalog/` | a frozen snapshot, same vendoring idea |

Read resolution order: repo-pinned snapshot first, then the bundled corpus.

**Why this repo:**

1. **It must be readable offline at read time.** A catalog that is only in a
   git repo the agent has to clone is a catalog that is unavailable exactly
   when it is needed. Shipping it as package data of `hermes-pipeline` means
   `uv add hermes-pipeline` brings the corpus with it, zero network, zero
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

**What this decision explicitly rejects:** a standalone `hermes-catalog` repo.
If the corpus ever outgrows one package's release cadence — say it needs
per-entry provenance from independent contributors, or sub-minute incremental
updates — split it then, with the entries moving first and the schema staying.

**Consequence for `hpipe`:** the bundled corpus is package data, so
`hpipe catalog` must work from an installed wheel with **no network and no
repo checkout**. A test must install the built wheel into a clean venv and run
`hpipe catalog list` from it.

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

When they are equal, the entry is **not an idiom entry** — it is a package
reference, and it says so in `entry_kind: package` instead of `entry_kind: idiom`.

---

## 3. Entry schema

File: `entries/<ecosystem>/<slug>.json`, one JSON object, UTF-8, LF, no trailing
newline variance. `slug` is `^[a-z0-9]+(-[a-z0-9]+)*$` and MUST equal the
`slug` field inside the file.

### 3.1 Identity — required

| field | type | required | notes |
|---|---|---|---|
| `schema_version` | int | yes | `1`. Bumped only on a breaking field change; the loader refuses a version it does not know. |
| `slug` | string | yes | Stable identity. Never reused for a different decision. |
| `ecosystem` | enum | yes | `npm` \| `pypi` \| `nuget`. Matches `t_57cd00ba` D-E4 exactly. |
| `entry_kind` | enum | yes | `idiom` (the median is actively wrong — §3.2.1 row 3) \| `package` (the median is either the current answer, or still a defensible one — §3.2.1 rows 1 and 2) \| `stdlib` (the correct answer is the standard library — see §7.2). **`package` does NOT mean "median and current are equal"** — a previous draft said that, and it made §8.3's own `dotnet-json` example invalid, because there the median ≠ current and the median is still the right call. `entry_kind` records *what kind of record this is*, not whether the two names differ; that distinction is `still_reasonable`, and §3.2.1 is the single table that assigns both. |
| `decision` | string | yes | **The key.** One sentence, present tense, the *problem*: `"Parse and format dates and times in a browser app"`. Not `"about dates"`, not a package name. |
| `context` | string[] | yes | Where this decision arises: `["react", "node", "browser"]`. Free vocabulary, but every value SHOULD be a term that also appears in some repo's manifest or stack list. |
| `tags` | string[] | yes | Normalised search terms, lowercase, `snake_case`, no spaces: `["date", "timezone", "formatting", "i18n"]`. These are what `match --need` hits. |

### 3.2 The idiom pair — required

| field | type | required | notes |
|---|---|---|---|
| `median_answer` | object | yes | `{name, why, still_reasonable, do_not_use_when}` — see below. **`still_reasonable` is required and is the flag that governs `superseded`** (§3.2.1). `true` ⇒ the median is still a defensible answer. `false` ⇒ it is actively wrong and `superseded` becomes required. |
| `current_answer` | object | yes | Same shape. For `entry_kind: stdlib`, `name` is e.g. `"stdlib:datetime + zoneinfo"` and `ecosystem` stays as the ecosystem the decision arises in. |
| `alternatives` | object[] | yes | May be `[]`. Same shape minus `still_reasonable`, plus `when_to_pick`. |
| `superseded` | object \| null | yes | `null` when `median_answer.still_reasonable` is `true`. Required when it is `false` — see §3.2.1 for the mechanical rule and the four cases. |
| `do_not_use_when` | string[] | yes | May be `[]`, but **an empty list on an `idiom` entry is a defect**: every idiom has a case where it is wrong. At least one concrete condition. |

`median_answer` / `current_answer` / `alternatives[]` element shape:

| field | type | required | notes |
|---|---|---|---|
| `name` | string | yes | Package name, or `stdlib:…` for a standard-library answer. |
| `version_floor` | string \| null | yes | The oldest version this entry claims to be true for. `null` = "not pinned to a version". Never a `latest`. |
| `why` | string | yes | One or two sentences. For `median_answer` this is *why the model reaches for it* — the training-data reason, not a quality judgement. |
| `when_to_pick` | string | yes | The positive case. Required on `current_answer` and `alternatives[]`. |
| `do_not_use_when` | string[] | optional | Per-candidate override of the entry-level list. **Precedence: the per-candidate list wins, and the entry-level list still applies as a floor — a renderer prints both, the candidate's first.** |

**Precedence between the two `do_not_use_when` lists — they are not the same
field and they can disagree.** §8.1's `js-date-formatting` is the case in point:
the entry-level list says *"moment still wins duration/interval arithmetic with
a human-editable locale, and that is a reason to keep it"*, while
`median_answer.do_not_use_when` says *"Always."* Both are on the same object and
a reader could apply either.

The rule, stated so a renderer has no choice:

1. `current_answer.do_not_use_when` and `alternatives[].do_not_use_when` are
   **per-candidate advice** about that candidate. They are rendered next to that
   candidate.
2. `median_answer.do_not_use_when` is **per-candidate advice about the median**,
   rendered next to the median. It is NOT a global override: an entry whose median
   has a surviving niche says so in `median_answer.do_not_use_when`, and the
   entry-level list is where the *decision-level* conditions live.
3. The entry-level `do_not_use_when` is the **union floor** — a condition under
   which the whole decision is wrong regardless of candidate. It is rendered
   once, as `avoid when:`.
4. **Contradiction resolution: the narrower, more specific statement wins for
   the candidate it is attached to.** `median_answer.do_not_use_when: "Always."`
   plus an entry-level "moment still wins X" is read as *"always except X"* — the
   entry-level list names the exception, and the exception is a **narrowing**,
   never a widening. A renderer MUST print the exception, not drop it.
5. **The rendering order is fixed, so an implementer does not choose.** For each
   candidate (the median first, then `current_answer`, then each entry in
   `alternatives[]`): print that candidate's own `do_not_use_when` list **first**,
   then — once, after the last candidate — the entry-level list as the floor,
   labelled `avoid when:`. Where a per-candidate item is narrowed by the
   entry-level list, print the **surviving exception on the candidate's own
   line**, immediately after that candidate's list, and mark it as the
   narrowing; the `avoid when:` floor line never restates it. Concretely: the
   entry-level item that names the exception is *consumed by* the candidate's
   `except:` line (it is printed there, as the narrowing), and the floor prints
   the entry-level items that remain — the ones that are not the narrowing. The
   exception is therefore never folded into the floor and never printed twice.
   Worked instance — §8.1's `js-date-formatting`: the median prints its own
   `Always. … use dayjs or date-fns` list, then the surviving exception as its
   own `except:` line, then `current` and each alternative print their own
   lists, and the entry-level floor prints once at the end as `avoid when:`,
   carrying the entry-level list's remaining item ("You are starting a new
   codebase with no moment-shaped legacy … Intl.DateTimeFormat covers
   display-only formatting with zero dependencies") — the floor is
   decision-level and never carries per-candidate content.
6. If the two genuinely cannot be reconciled (the entry-level list *widens* the
   advice), `hpipe catalog verify` exits non-zero: it is an authoring defect, not
   something to resolve by picking one.

This is why the canonical §8.1 wording is "Always. … use dayjs or date-fns"
paired with an explicit "moment still wins that specific case" exception — the
two are written to be reconcilable, and rule 4 is how.

#### 3.2.1 `superseded` — the required mapping

**The rule, stated so a loader can check it mechanically:**

```
superseded == null   ⟺   median_answer.still_reasonable == true
superseded != null   ⟸   median_answer.still_reasonable == false
```

When non-null, `superseded.from` MUST equal `median_answer.name`, and
`current_answer.name` MUST appear in `superseded.to`.

**Why `still_reasonable` and not "the names differ" — this is a corrected
rule, not a subtlety.** A first draft of this spec made `superseded` mandatory
whenever `median_answer.name != current_answer.name`. That is wrong, and the
worked examples in §8 prove it: in `dotnet-json` the median is
`Newtonsoft.Json` and the current answer is `System.Text.Json`, but Newtonsoft
is maintained, MIT, at 9.3G downloads, and is genuinely still the right call
for JObject/JToken work and older target frameworks. Forcing a `superseded`
block there would make the catalog assert something false to fill in a field.
The distinction the field is actually tracking is:

| case | `still_reasonable` | `superseded` | `entry_kind` | example |
|---|---|---|---|---|
| median **is** the current answer | `true` | `null` | `package` | a plain package reference — e.g. `slf4j` for "log in a JVM service" |
| median still defensible, but not first | `true` | `null` | `package` | `dotnet-json` (§8.3) — a preference shift, not a supersession |
| median is **actively wrong** | **`false`** | **required** | `idiom` | `js-date-formatting` (§8.1) — moment → dayjs |
| median is a dependency you should not add | `false` | **required** | `stdlib` | `py-date-arithmetic` (§8.2) — `stdlib` beats `python-dateutil` for arithmetic |

**This table is the normative one: it assigns `entry_kind`, `still_reasonable`
and `superseded` together, so no implementer ever has to combine two rules and
get a third answer.** Rows 1 and 2 are both `package` — the enum has no value for
"preference shift", because a preference shift *is* a package reference that
happens to have a `current_answer` that differs. `entry_kind` and
`still_reasonable` answer different questions: *what kind of record is this*
(idiom mapping / package reference / standard-library answer) versus *is the
median still a defensible answer for this decision*.

The third row is the one the catalog exists for, and `still_reasonable: false`
is the flag that marks it. The fourth is why `entry_kind: stdlib` is a real
value: "do not add the package" is the most valuable thing a catalog can say,
and a schema that only records *which* package is better cannot say it.

The block itself, field by field:

| field | type | required | notes |
|---|---|---|---|
| `superseded.from` | string | yes | MUST equal `median_answer.name` exactly. The loader rejects the entry otherwise. |
| `superseded.to` | string[] | yes | May not be `[]`. **Element type: a candidate `name` exactly as it appears in `current_answer.name` or some `alternatives[].name`** — see the note below, because that is a wider set than "package names". |
| `superseded.reason` | string | yes | Why the median is wrong *for this decision*. **MUST NOT rest on a deprecation flag** (the mechanical check is just below). |
| `superseded.evidence` | object[] | yes | At least one item. Shape and `kind` enum: §3.2.2. |
| `superseded.upstream_deprecated` | bool | yes | What the registry actually says. `false` is the common and unremarkable case. |
| `superseded.upstream_deprecated_note` | string | yes | May be `""` only when `upstream_deprecated: true` and `deprecated_note` carries the message. Required non-empty when `upstream_deprecated: false`, and it MUST say what the argument rests on *instead*. |

**`superseded.to[]` holds candidate names, not package names.** The three
worked examples in §8 put a package (`dayjs`), a runtime built-in
(`Intl.DateTimeFormat`) and a standard-library value
(`stdlib:datetime + zoneinfo`) in it. An implementer MUST validate each element
against the set `{current_answer.name} ∪ {a.name for a in alternatives[]}` — so
the field is checkable — and MUST NOT validate it against a registry or a
package-index resolver, which would reject all three examples and refuse
"don't add a package, use the runtime" as an answer. This is a deliberate
consequence of §7.2: a catalog that could only name packages would push the
agent toward a dependency whenever one plausibly exists.

**Rule: `reason` MUST NOT rest on a deprecation flag.** The flag is one input
among several and it is frequently absent for the packages that most need
replacing. The loader **MUST** reject an entry whose `superseded.reason`
contains a deprecation claim that `upstream_deprecated: false` contradicts.
This is a mechanical check, not a style note — see §6.2.

#### 3.2.2 `evidence` — the audit trail, and its closed `kind` enum

`evidence` entries are objects with **exactly** these keys. The shape is closed:
a key outside this table is a loader error, because an evidence item nobody can
interpret is not evidence.

| key | type | required | meaning |
|---|---|---|---|
| `kind` | enum | yes | What produced this item. Closed, 7 values — see the table below. |
| `url` | string | yes | The exact address, **including the 40-hex commit segment** for anything read from a git host. A branch URL is invalid: the point of an evidence item is that it does not rot. |
| `measured_at` | date | yes | When *this* item was read. Not the entry's `updated_at`. |
| `fields` | string[] | yes | What was read, as a dotted path with its value, e.g. `"versions.2.31.0.dist.unpackedSize"`. May be `[]` only when `value` or `content_head` carries the payload. |
| `value` | any | no | The measured value, verbatim as the source returned it, when it is a single scalar. Mutually exclusive with `content_head` on one item. |
| `content_head` | string | no | The first ~80 characters of a fetched text file, for licence texts and code snippets. This is what makes a `repo-license-file` item checkable by eye. Mutually exclusive with `value`. |

**`kind` is a closed enum.** A previous draft left it open, which is not
compatible with a schema whose entire purpose is an audit trail: an open enum
means two authors can record the same measurement under two names and neither
validator can tell. The 7 values are exactly those used by the examples in §8:

| `kind` | what it is | which ecosystems |
|---|---|---|
| `registry` | the registry's package document: `registry.npmjs.org/<pkg>`, `pypi.org/pypi/<pkg>/json` | npm, pypi |
| `registry-metadata` | one named field of that document, cited separately because it is the field the claim rests on (`info.license`, `info.license_expression`) | npm, pypi |
| `downloads` | a download-count endpoint, distinct from the registry document because it is a different API with a different cadence | npm, pypi |
| `trove-classifier` | one or more PyPI trove classifiers, cited separately because classifiers are the *weakest* carrier (§3.3) | pypi |
| `nuspec` | the `<license>` element inside a `.nupkg`; the only SPDX source NuGet exposes (§8.3) | nuget |
| `repo-license-file` | a `LICENSE` file read at a pinned commit — the **only** kind that can support `license.verified: verified` (§3.3.2) | all |
| `repo-example` | a code file read at a pinned commit in a real repository — the `repo_example` evidence | all |

Note the deliberate near-duplication: `registry` and `registry-metadata` are
separate values because §3.3.2's `conflicting` rule requires the loader to
compare the metadata field against the classifier field, and it can only do that
if they are separately addressable. `repo-license-file` and `repo-example` are
separate because only the former is a licence claim.

**The canonical `superseded` block.** This is the template an author copies, and
it is deliberately a *complete, §4.2-satisfying* block rather than a fragment —
an earlier draft shipped one with no `repo-license-file` item, which failed the
very rule §4.2 imposes on approved entries, so every author who copied it
produced an entry the gate rejected:

```json
"superseded": {
  "from": "moment",
  "to": ["dayjs", "date-fns"],
  "reason": "Immutable API and a 6.6x smaller unpacked tree at higher weekly downloads. Measured 2026-09-25: moment 2.31.0 = 4,497,001 B unpacked / 26,772,079 weekly downloads; dayjs 1.11.23 = 681,693 B / 51,325,671; date-fns 4.4.0 = 10,902,084 B / 73,978,665.",
  "evidence": [
    {"kind": "registry", "url": "https://registry.npmjs.org/moment", "measured_at": "2026-09-25", "fields": ["versions.2.31.0.dist.unpackedSize = 4497001", "time.2.31.0 = 2026-09-15T01:07:26.131Z"]},
    {"kind": "registry", "url": "https://registry.npmjs.org/dayjs", "measured_at": "2026-09-25", "fields": ["versions.1.11.23.dist.unpackedSize = 681693"]},
    {"kind": "downloads", "url": "https://api.npmjs.org/downloads/point/last-week/moment", "measured_at": "2026-09-25", "fields": [], "value": 26772079},
    {"kind": "downloads", "url": "https://api.npmjs.org/downloads/point/last-week/dayjs", "measured_at": "2026-09-25", "fields": [], "value": 51325671},
    {"kind": "repo-license-file", "url": "https://github.com/moment/moment/blob/791a476ce6640408aa2f8521a25a8e21ea66ae30/LICENSE", "measured_at": "2026-09-26", "fields": [], "content_head": "Copyright (c) OpenJS Foundation and other contributors  Permission is hereby granted, free of charge"}
  ],
  "upstream_deprecated": false,
  "upstream_deprecated_note": "registry.npmjs.org versions.2.31.0 has NO `deprecated` field and 2.31.0 shipped 2026-09-15. moment is not abandoned; this entry must not claim it is. The argument is the API model and tree size, both measured above."
}
```

The `repo-license-file` pin is **measured, not invented**: `791a476ce6640408
aa2f8521a25a8e21ea66ae30` is the newest commit touching `moment/moment`'s
`LICENSE` as of 2026-09-26 (committed 2026-08-17), and `content_head` is its
verbatim first line. That text is the MIT grant, written without the word "MIT" —
which is exactly why `content_head` is in the evidence shape and `kind` is not
sufficient on its own: an author must quote what the file says, not what they
believe it means.

### 3.3 Licence — required, and the reason it is three fields

Janne asked for "what license they are using" **as a selection criterion**, so
it must be filterable. The measurements show why one field is not enough:

| ecosystem | what the registry actually carries | measured 2026-09-25 |
|---|---|---|
| npm | `versions[<v>].license` (SPDX string) + top-level `license` | `moment` → `MIT` |
| pypi | `info.license` **and** `info.license_expression` **and** trove classifiers — three places, and they disagree | `arrow` → `info.license` is `null`, classifier says `Apache Software License`. `httpx` → `BSD-3-Clause`. `python-dateutil` → `info.license` is the string `Dual License` with `info.license_expression` `null` and **two conflicting classifiers** (`Apache Software License` *and* `BSD License`). `sentry-sdk` → `info.license` is `null` and it has **no classifier at all**, but `info.license_expression` is **`MIT`** (see the correction below). |
| nuget | the search API returns only a `licenseUrl` pointing at a nuget.org web page. The SPDX expression exists **only inside the `.nupkg`'s nuspec** as `<license type="expression">` | `newtonsoft.json` 13.0.4 → `MIT`; `log4net` 3.4.0 → `Apache-2.0`; `system.text.json` 10.0.12 → `MIT`. |

**Which PyPI carrier is authoritative — a correction, and it is the one place
this table previously reported a registry fact wrongly.** An earlier draft of
this row read two nulls on `sentry-sdk` and concluded it had no licence. Both
nulls were true and the conclusion was false: `sentry-sdk` declares **MIT** in
`info.license_expression`, the PEP 639 field. Re-measured 2026-09-26, at the
version this spec cites and on the current release:

```
$ GET https://pypi.org/pypi/sentry-sdk/2.70.0/json
info.license            = None
info.license_expression = 'MIT'        ← PEP 639, present
trove License classifiers = []           ← 0 of them
```

**The rule, stated so an implementer does not repeat the mistake: for PyPI, read
`info.license_expression` FIRST and treat it as authoritative when present. It
is the SPDX field the packaging standards define (PEP 639) and PyPI has
published it since 2024; a project that adopts PEP 639 and drops its trove
classifier is *more* precisely licensed than one that only has a classifier, not
less.** Read order for a PyPI entry: `info.license_expression` → `info.license`
(only if it is a recognised SPDX id, not free text) → trove classifiers. Record
which one you used in `license.declared_source` (§3.3). Two nulls and no
classifier means *unknown*, not *unlicensed* — and that is a state the schema can
express.

**The same correction applies to the cost table in §3.4**, which repeated the
`null (no classifier)` claim about `sentry-sdk` and is fixed there too.

**Licence is per-artifact, not per-vendor.** npm `sentry` (the CLI) 0.45.0
declares `FSL-1.1-Apache-2.0`; npm `@sentry/browser` 11.0.0 declares `MIT`.
Same vendor, same day, different terms. A vendor-level answer is a wrong answer.

So:

| field | type | required | notes |
|---|---|---|---|
| `license` | object | yes | Never `null`. An entry with no licence knowledge uses the `unknown` state (§3.3.2). |
| `license.spdx_ids` | string[] | yes | May be `[]`. Verbatim declared value(s), unsorted-as-published. `[]` ⇒ unknown, never "assume MIT". |
| `license.declared_source` | enum | yes | `registry-metadata` \| `trove-classifier` \| `nuspec` \| `repo-license-file` \| `human`. Where the value came from. `trove-classifier` is **not** sufficient to be `verified`. |
| `license.class` | enum | yes | Closed, curated. See §3.3.1. |
| `license.commercial_use` | enum | yes | `permitted` \| `permitted-with-conditions` \| `prohibited` \| `unknown`. Closed, curated. |
| `license.verified` | enum | yes | `verified` \| `unverified` \| `conflicting`. See §3.3.2. |
| `license.evidence` | object[] | yes | Same shape as §3.2.1 `evidence`. A `verified` licence **MUST** carry at least one `repo-license-file` item pinned to a commit SHA. |

#### 3.3.1 `license.class` — the closed enum

Curated, never scraped. No registry computes "permissive" for you, and the
`python-dateutil` classifier conflict proves a scraped answer would be a guess.

| value | covers |
|---|---|
| `permissive` | MIT, BSD-2/3, ISC, Apache-2.0, 0BSD, Unlicense-adjacent public domain waived by the author |
| `weak-copyleft` | LGPL, MPL-2.0, CDDL, EPL |
| `strong-copyleft` | GPL-2.0/3.0, AGPL-3.0, SSPL, OSL |
| `source-available` | FSL, BUSL, Elastic License 2.0, "fair source" — **not** OSI-approved; the distinction is the point of this class |
| `public-domain` | CC0, Unlicense, WTFPL |
| `proprietary` | Commercial EULA, no grant |
| `unknown` | Not determined. A first-class answer, never a default. |

`source-available` exists because npm `sentry` 0.45.0 declares
`FSL-1.1-Apache-2.0`, which is not OSI-approved, and collapsing it into
`strong-copyleft` or `permissive` would make a filter on
`--license-class permissive` return a lie.

#### 3.3.2 `license.verified` — declared is not verified

The declared field is self-reported by whoever published the package and is
unverified by construction. `moment` still declares `MIT` with **no**
deprecation marker; a registry that told you it was finished would be wrong.

| value | meaning | how to reach it |
|---|---|---|
| `verified` | The declared value was **cross-checked against a file in the source repository at a pinned ref**, or against a canonical licence text. | `declared_source: repo-license-file` **and** ≥1 `repo-license-file` evidence item with a commit SHA **and** `spdx_ids` non-empty. |
| `conflicting` | Two authoritative sources disagree. `python-dateutil` is in this state: metadata `Dual License` vs. `Apache` **and** `BSD` classifiers. | Loader **MUST** set this automatically when `declared_source: trove-classifier` disagrees with `registry-metadata`, and it **MUST NOT** be hand-overridden to `verified`. |
| `unverified` | Self-reported only, or absent. | Default. A correct, shippable state. |

**A `verified` licence is a claim about a file at a commit, not about a
package's reputation.** A licence change upstream invalidates it; the freshness
rule in §5 handles that.

### 3.4 Cost — required, and the reason it is 100% human-authored

**No package registry carries pricing. Measured 2026-09-25, all of these are
MIT or licence-free clients to a *paid service*:**

| package | registry licence | what it actually costs |
|---|---|---|
| npm `@sentry/browser` 11.0.0 | `MIT` | Sentry the service: freemium, paid tiers |
| npm `bugsnag` 2.4.3 | `MIT` | Bugsnag the service: freemium, paid tiers |
| pypi `algoliasearch` 4.47.0 | `MIT` | Algolia the service: paid, with a free tier |
| pypi `sentry-sdk` 2.70.0 | `info.license_expression` = `MIT` (PEP 639); `info.license` is `null` and there is no classifier | Sentry the service: freemium |

The registry says `MIT` and is telling the truth — about the *client*. The bill
is somewhere else entirely, and it is a decision Janne has to make per project
(this VM runs a private Tailscale stack, where a hosted-only SaaS SDK is a
non-starter regardless of its free tier).

| field | type | required | notes |
|---|---|---|---|
| `cost` | object | yes | Never `null`. |
| `cost.model` | enum | yes | `free` \| `free-self-hosted` \| `freemium` \| `paid` \| `proprietary-service` \| `unknown`. Closed. |
| `cost.self_hostable` | bool \| null | yes | `null` when unknown. `false` is a hard signal for a private stack. |
| `cost.free_tier` | string \| null | yes | The actual limit, verbatim-ish: `"5,000 errors/month"`. `null` = no free tier, or unknown — and if unknown, `model` is `unknown`. |
| `cost.paid_from` | string \| null | yes | `"$26/mo + usage"`. `null` when there is no paid tier. |
| `cost.notes` | string | yes | May be `""`. Where the pricing lives, and as-of when. |
| `cost.verified_at` | date | yes | **Required for every `model` other than `unknown`.** Pricing pages change without notice; a cost with no date is a rumour. |
| `cost.verification` | enum | yes | `verified` (read the vendor's own pricing page at a dated ref) \| `unverified`. Default `unverified`. |

**The `free` in Janne's question has two meanings and the schema must not
conflate them:** `license.class: permissive` answers "may I use this legally",
`cost.model: free` answers "does this cost money". A package can be `free` and
`strong-copyleft` (GPL); a package can be `permissive` and `paid`. Both
questions get asked independently, so both are filterable.

### 3.5 Ecosystem facts — required, but **cached, not owned**

| field | type | required | notes |
|---|---|---|---|
| `popularity` | object | yes | See below. |
| `popularity.state` | enum | yes | `popular` \| `below-threshold` \| `unverified`. **Identical vocabulary to `t_57cd00ba` D-E3** — do not invent a fourth. |
| `popularity.value` | string \| null | yes | Verbatim as the source returned it: `"357M/month"`, `"26772079"`. `null` iff `state: unverified`. |
| `popularity.source` | string | yes | `"shields:pypi/dm"`, `"npm:downloads/point/last-week"`, `"nuget:azuresearch.totalDownloads"`. |
| `popularity.threshold` | string \| null | yes | The policy that produced `state`. Copied verbatim from `t_57cd00ba` D-E5. `null` iff `unverified`. |
| `popularity.measured_at` | date \| null | yes | `null` iff `unverified`. |
| `popularity.evidence_ref` | string \| null | yes | **Required for `popular`/`below-threshold`.** Points at the `t_57cd00ba` record that owns this fact: `"<repo>#<slug>@<measured_at>"`. See §6.1. |
| `deprecated` | bool | yes | `true` \| `false`. Registry-deprecation only; see §3.2.1. npm sets `versions[<v>].deprecated` with a human message and it is genuinely useful: `request` 2.88.2 → `"request has been deprecated, see https://github.com/request/request/issues/3142"`, `node-sass` 9.0.0 → `"Node Sass is no longer supported. Please use \`sass\` or \`sass-embedded\` instead."`, `left-pad` 1.3.0 → `"use String.prototype.padStart()"`. |
| `deprecated_note` | string | yes | The upstream message verbatim, or `""`. Required non-empty when `deprecated: true`. |
| `deprecated_measured_at` | date | yes | **When `deprecated` was last read**, and the measurement source for its 30-day window (§5.1). `null` only if `deprecated` is `null`, which the schema does not allow — so this is always a date. `updated_at` is **not** a substitute: it moves when an author edits prose. Refreshed only by `hpipe catalog seed --refresh` (§6.2). |
| `maintainers` | string[] | yes | May be `[]`. NuGet's `verified` publisher flag is the closest available signal (`log4net` is `verified: false` yet ASF-owned, so it is evidence, not proof). |
| `last_release` | date \| null | yes | Release date of the version `version_floor` names, or the latest known. `null` when unknown. |
| `works_in` | object | yes | `{"ecosystem": "npm", "runtime": "node >=18, browser", "frameworks": ["react", "svelte"], "verified_at": "2026-09-25"}`. Every array may be `[]`. |
| `repo_example` | object \| null | yes | See §3.6. |

**`unverified` is never rendered as a number.** No `0`, no `none`, no
`0 downloads`. Same rule as `t_57cd00ba` D-E3, and it applies to every field
in this section.

### 3.6 `repo_example` — a real snippet, or `null`

| field | type | required | notes |
|---|---|---|---|
| `repo_example` | object \| null | yes | `null` is allowed. A fabricated example is not. |
| `repo_example.repo` | string | yes | `"janne022/skafferi"`. |
| `repo_example.path` | string | yes | Repo-relative. |
| `repo_example.ref` | string | yes | **The full pinned-URL form — see §3.6.1.** The normative rule is the prose in §3.6.1, not the regex here; the regex below is only an illustration of it. MUST be an `https://` URL of the form `https://<host>/<owner>/<repo>/blob/<40-hex>/<path>`. **A floating branch name is invalid** — the example must not rot silently. |
| `repo_example.measured_at` | date | yes | When the example was last confirmed to exist at that ref. The measurement source for its 365-day window (§5.1); `updated_at` is not a substitute. |
| `repo_example.note` | string | yes | What it demonstrates, and what it does *not*. |

#### 3.6.1 `repo_example.ref` is a URL, and that is load-bearing

**This is a corrected shape, and the reason is a collision with this repo's own
`secrets` gate.** The first draft required `ref` to be a **bare 40-hex commit
SHA**. That shape is rejected by `hermes_pipeline.secrets` on the line that
carries it, so the first entry anyone wrote would fail the gate.

Measured 2026-09-26, from `src/hermes_pipeline/secrets.py` and the diff of this
PR against its base:

```
$ scan_secrets(git diff 2ff684b..b6499b0 -- docs/catalog-spec.md README.md)
violations: 1
  GATE:secrets:high-entropy:docs/catalog-spec.md:815: "ref": "c15ab9ab...2d"
```

**The mechanism, precisely, so nobody rediscovers it as a bug.** `secrets.py:121`
matches a **quote-delimited** `[A-Za-z0-9+/=_-]{20,}` literal whose Shannon
entropy is ≥ 3.5. All four pinned SHAs this spec carries are above that
threshold as bare literals (measured 2026-09-26: dayjs LICENSE **3.8037**,
moment LICENSE **3.5649**, Newtonsoft LICENSE **3.5971**, skafferi `c15ab9ab`
**3.6964**), so *every one of them* trips the rule if written bare. The other
three pins in this document are safe for one reason only: they sit **inside a
URL**, where the surrounding `https://…` characters mean the literal is not
quote-delimited on both sides, so the regex does not match.

| SHA | entropy | bare literal | inside a URL |
|---|---|---|---|
| dayjs `436bde0b…` | 3.8037 | **matches** | no match |
| moment `791a476c…` | 3.5649 | **matches** | no match |
| Newtonsoft `52fa3aef…` | 3.5971 | **matches** | no match |
| skafferi `c15ab9ab…` | 3.6964 | **matches** | no match |

**Resolution: `ref` carries the pinned URL, and the pin is extracted from it.**
The anti-rot guarantee is *strengthened*, not weakened — the URL states the
commit, the path and the host, so it is checkable by opening it, and a loader
rejects a `ref` whose 40-hex segment is absent. A bare SHA asserted the same
commit with nothing to open.

**The normative rule is this sentence, not the regex.** A `repo_example.ref` MUST
be an `https://` URL with this shape, and a loader MUST reject anything else:

```
https://<host>/<owner>/<repo>/blob/<40-hex>/<path>
```

That is: exactly three path segments after the host (`owner`, `repo`, `blob`),
then the 40-hex commit, then a non-empty path. The commit segment is what makes
it non-rotting; a branch name in its place is invalid.

The illustration below is **derived from the rule above, and an implementer
who needs a regex should generate it from the shape, not transcribe it** — the
first draft's regex allowed only two segments after the host and therefore
rejected every pinned URL this document itself ships, which is the same defect
class as B1 reintroduced by B1's own fix:

```
^https://[^/]+/[^/]+/[^/]+/blob/[0-9a-f]{40}/.+$
```

**Note for a regex author: the `2,3` quantifier form does not work here.** A
tempting shorter spelling, `^(https://[^/]+){2,3}/blob/…`, requires the literal
`https://` to repeat two or three times and therefore matches no URL at all
(measured: `re.fullmatch` returns `None` for the §8.2 pin). Segments must be
counted as *path* segments, not as repetitions of the scheme.

**The pragma escape hatch is not available here, and an implementer must not
look for one.** The gate honours `g0:allow:secrets <reference>` on a line
(measured: 0 violations, 1 note), but a corpus file is **JSON**, which has no
comment syntax — `json.loads('{"a": 1}  # g0:allow:secrets t_x')` fails with
`Extra data: line 1 column 11`. The pragma also does not carry to the next line
(measured: line 1 still flagged, line 2 noted). So the only conforming shape
for a JSON corpus file is one the gate does not flag, which is the URL.

**This spec does not propose changing `secrets.py`.** An earlier draft offered
that as one of three options; it is the wrong one here. The gate's scope is
leaked credentials in code and data, a pinned public commit URL is not that
shape, and weakening or special-casing a gate to make a document merge is not a
decision a spec card makes. If the corpus ever needs a bare SHA field, that is a
change to `secrets.py` with its own card and its own review.

**The example must be load-bearing, not decorative.** It exists so an agent can
see the candidate in a codebase that already depends on it. A snippet from a
tutorial repo teaches nothing and rots fast.

**Measured precedent (2026-09-25, `janne022/skafferi`):** the expiry logic in
`services/core/src/skafferi/features/shopping/check.py` is
`datetime.now(_UTC) + timedelta(days=days)` with `zoneinfo`-style UTC — the
stdlib answer, no package. The HTTP call in
`services/core/src/skafferi/features/barcode/service.py::lookup_off` is
`httpx.get(url, timeout=10.0)` guarded by `except (httpx.HTTPError, ValueError)`.
Both are real, and the first is the reference example for a `stdlib` entry.

### 3.7 Provenance and state — required

| field | type | required | notes |
|---|---|---|---|
| `entry_state` | enum | yes | `verified` \| `stale` \| `unverified`. Carries over from `t_57cd00ba` D-E3. **Derived, never authored** — see §5.2. It MAY appear in a committed entry for reviewability; the loader recomputes it and ignores a hand-written value. |
| `provenance` | object | yes | Never `null`. Field table below. |
| `updated_at` | date | yes | Last **content** change by an author. Distinct from every `measured_at` / `verified_at` in the entry, which are when a fact was read. |
| `reviewed_at` | date \| null | yes | `null` until §4.2 review passes. |
| `reviewed_by` | string \| null | yes | `null` until §4.2. A loader **MUST** reject an entry with a non-`null` `reviewed_by` and a `null` `reviewed_at`. |

`provenance` — the answer to "who wrote this and on what evidence", which §4
made a required section and the schema had left implicit:

| field | type | required | notes |
|---|---|---|---|
| `provenance.seeded_by` | string | yes | Who ran `catalog seed` and wrote the human-authored fields. A GitHub handle, not a display name. |
| `provenance.seeded_at` | date | yes | When the entry was first seeded. **Never changes** — it is the entry's origin, not its last edit. |
| `provenance.evidence_run` | string | yes | Where the measurement run is recorded, so a re-verifier can re-run it exactly. A repo-relative path plus anchor: `"docs/catalog-spec.md#8.5"`, or the CI run id for a seeded entry. |
| `provenance.source_card` | string \| null | yes | The kanban card that asked for the entry, when there was one. `null` for an entry an agent found the need for on its own. |

### 3.8 Rejected schema alternatives

| rejected | why |
|---|---|
| key on package name | §2. Ranking by popularity picks `date-fns` for a problem where `dayjs` fits better. Loses the median, which is the only thing the catalog knows that a registry does not. |
| free-text blob per entry | Unfilterable. "What is free and what license" must be a query, not a read. |
| single `license` string | §3.3. `python-dateutil` cannot be one string. `sentry` proves vendor-level answers are wrong. |
| a `score` / `rank` field | §7.3. A number invites `#1` without the reasoning. |
| `advisories` on the entry | **Deliberately absent.** The card's field list suggested it; it is refused on purpose. See §6.3. |
| `install_command` | Duplicates the manifest `conventions:` block (card `t_ef540eb0`) and drifts from it. Point at the manifest instead. |

---

## 4. Provenance rule

**A catalog nobody curates is a catalog of lies within two releases.** These are
the rules that make it not be that.

### 4.1 How an entry gets in

1. Someone (agent or human) hits a decision the catalog does not cover. `hpipe
   catalog match --need "…"` returns **zero** entries — a first-class result
   meaning "this needs fresh research", not "there are no options".
2. `hpipe catalog seed <slug>` scaffolds an entry from live registry facts.
   **This is the only network path in the whole catalog**, and it is
   authoring-time, not read-time — the same deterministic-CI split as
   `t_57cd00ba` D-E2. Every field it fills carries `measured_at`/`verified_at`
   from that run; nothing it fills may claim `verified`.
3. The author fills what no registry knows: `median_answer`, `superseded.reason`,
   `cost`, `do_not_use_when`, `works_in`, and a real `repo_example`. This is
   the expensive part and it is the part with value.
4. `hpipe catalog verify` runs locally, zero network: schema, enum closure,
   `superseded` completeness, the deprecation-claim rule (§3.2.1), licence
   state derivation (§3.3.2), freshness (§5.2), and the `reviewed_by`/
   `reviewed_at` pairing.
5. It goes in as a PR to `hermes-pipeline`.

### 4.2 What makes it valid — the human gate

**A catalog entry PR is reviewed by Janne, like any dependency decision.** It
must not self-merge, and the state of an entry is decided by **which of two
concrete on-disk locations it is merged from**, not by a label or a branch name.

The staged layout, relative to the corpus root of §1
(`src/hermes_pipeline/catalog/entries/<ecosystem>/<slug>.json`):

| state | where it lives before merge | after merge | `entry_state` | review required |
|---|---|---|---|---|
| **proposed** | `src/hermes_pipeline/catalog/entries/<ecosystem>/<slug>.json` on a `catalog-proposal/*` branch | `entries/<ecosystem>/<slug>.json` | derived → `unverified` | none; may self-merge as a proposal, and every consumer surfaces it as provisional |
| **approved** | the same file, opened as a PR from a `catalog-approval/*` branch whose title carries `catalog: approve` | `entries/<ecosystem>/<slug>.json` | derived → `verified` once `reviewed_by`/`reviewed_at` are set | **a human approval on the PR** |

**`catalog/proposed/*` and `catalog/approved/*` are NOT paths and NOT branch
names — the earlier draft used them as if they were, which left the rule that
decides whether an entry merges as a proposal or as an approved answer
undefined.** The concrete markers are the branch prefix and the PR title token
above, both of which a CI check can read without parsing prose.

- `hpipe catalog verify` **MUST** exit non-zero for an entry whose PR title
  carries `catalog: approve` and which lacks a human approval on that PR, or
  whose `reviewed_by`/`reviewed_at` are `null`. An entry that quietly recommends
  a package is a dependency decision that skipped the reviewer, which is
  precisely what the supply-chain policy exists to prevent.
- A `catalog-proposal/*` PR **MUST NOT** be able to reach `verified`: the loader
  derives `entry_state` (§5.2), and `verified` requires the review pair, which
  only the approval flow sets. The branch prefix is a convenience for humans; the
  review pair is the rule.
- Every **approved** entry with a non-null `superseded` **MUST** carry ≥1
  `repo-license-file` evidence item (the canonical template in §3.2.2 does).

### 4.3 What makes an entry stale, and what removes it

Removal is a **tombstone, not a deletion**: the file moves to
`entries/<ecosystem>/<slug>.retired.json` with a `retired` block
(`{retired_at, retired_by, reason, replaced_by}`). Deleted history is how a
catalog becomes untrustworthy twice — once by lying, once by hiding that it
lied. A tombstone also lets `hpipe catalog match` answer "we considered this and
rejected it" instead of silently re-proposing it.

---

## 5. Freshness and staleness

### 5.1 Windows

| fact | measured from | stale after | on stale |
|---|---|---|---|
| `popularity` | `popularity.measured_at` (owned by `t_57cd00ba`) | 30 days | `entry_state: stale` |
| `license` | `license.evidence[].measured_at` — the **oldest** item, so a re-read of one item does not reset the whole licence | 180 days | `entry_state: stale` |
| `cost.verified_at` | `cost.verified_at` | 90 days | `entry_state: stale` |
| `last_release` | `last_release` itself — it is a **fact date, not a measurement date**: it is measured from the registry's own publication timestamp for the version `version_floor` names, and ages only when the entry's claim about "latest known" goes stale | 365 days | `entry_state: stale` |
| `deprecated` | `deprecated_measured_at` (§3.5) | 30 days | `entry_state: stale` |
| `repo_example.ref` | `repo_example.measured_at` (§3.6) | 365 days | `repo_example` → `null` + entry stale |

**Every window has a named measurement source, and two of them needed new
fields.** An earlier draft gave six windows and three measurement sources, so an
implementer had to invent a `*_measured_at` for `license`, `deprecated` and
`repo_example.ref` — or, worse, reuse `updated_at` and get a different staleness
verdict on the same corpus depending on which they chose. `updated_at` is
**not** a valid substitute for any of these: it moves when an author edits
prose, which says nothing about when a registry fact was last read.
`deprecated_measured_at` and `repo_example.measured_at` are therefore required
date fields on those two objects (§3.5, §3.6); `license` needs no new field
because §3.2.2 already gives every evidence item a `measured_at`.

**A stale entry is served as stale.** `hpipe catalog match` prints
`STALE (popularity 47d old)` next to the entry and the CI check
`hpipe catalog verify --max-staleness-days 90` exits 1. Silently serving a
year-old licence answer is the failure mode this whole design exists to avoid.

### 5.2 `entry_state` is derived, never authored

`verified` requires: schema valid, every non-`unknown` factual field inside its
window, the `superseded` requirement of §3.2.1 satisfied for this entry (i.e.
non-null exactly when `median_answer.still_reasonable` is `false`), and
`reviewed_by` + `reviewed_at` both set. Anything else is `stale` if a window has
lapsed, else `unverified`. **The loader MUST ignore any hand-written
`entry_state` and recompute it** — otherwise the field is a self-assessment, and
a self-assessment is exactly what Janne's rule about registries and model weights
is aimed at.

**Why the `superseded` clause is a reference and not a restatement.** A previous
draft of this section said "`superseded` complete when `median ≠ current`". That
was the rule §3.2.1 replaced, and keeping it made the two sections
**unsatisfiable together**: §3.2.1 requires `superseded: null` on `dotnet-json`
(its `still_reasonable: true`) while this clause required the block to be
complete (its median ≠ current). A loader cannot satisfy both, and no entry
could. A rule stated in two places is a rule that will be corrected in one place
and not the other — which is exactly what happened.

**So: `superseded` has exactly one normative definition, §3.2.1, and every other
section references it. If you are adding a field that depends on it, reference
§3.2.1; do not restate the condition.**

`entry_state` is **derived, never authored**, and is therefore not part of the
on-disk contract an author writes. It is written by `hpipe catalog verify` and
is a *derived column*, like a build artifact: it is recomputed on load, it MAY
appear in a committed entry for reviewability, and a hand-written value that
disagrees with the recomputation is **ignored, not an error**. (The earlier draft
called hand-setting it "a loader error"; that was too strong and made the three
worked examples in §8 invalid under the derivation rule, since two of them carry
`reviewed_at: null` and therefore cannot be `verified` by §5.2. An example that
violates the document's own rules teaches the wrong rule.)

A **fact flip** is an independent invalidation trigger, checked by comparing
against the last recorded value: licence `spdx_ids` changed, `deprecated`
flipped, upstream `median_answer` release stopped shipping. The last recorded
value is the previous committed revision of that entry — `git log -p` on the
entry path, or the loader's own previous run's output when the entry is
generated — and **there is no fact flip when there is no prior version**, since
a first write cannot flip a value that was never recorded. Licence change and
`deprecated` flip force `stale` immediately, regardless of the date windows.

---

## 6. Relationship to `t_57cd00ba` (`hpipe deps scan`)

### 6.1 The division of labour

| | `t_57cd00ba` — `hpipe deps scan` | the catalog |
|---|---|---|
| scope | **this repo's** actual dependency decisions | **cross-repo** judgement |
| record | `.hermes/deps/<slug>.json` | `entries/<ecosystem>/<slug>.json` |
| owns | popularity, thresholds, OSV advisories, chosen version, route, who decided | the decision key, median vs current, cost, `do_not_use_when`, `works_in`, `repo_example` |
| network | `--refresh` only | `seed` only, authoring-time |
| writes to | `.hermes/artifacts/last-deps-scan.json` | the bundled corpus |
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
  `unverified` and clears `value`, `threshold` and `measured_at`.
- `hpipe deps scan --refresh` is the **only** writer of popularity facts, in
  both files. It is also what advances `popularity.evidence_ref` for a
  catalog entry — the two stay in step because one writes both.
- The **deprecation-claim rule** (§3.2.1) is a genuine overlap, and the split
  is: the catalog owns `deprecated` (it is a per-entry editorial fact, cheap,
  and it changes rarely), while `deps scan` owns advisories. The catalog's
  loader checks the claim against its own `deprecated` field; it never queries.
- **`deprecated` has a named writer, which an earlier draft omitted.** Its
  30-day window (§5.1) is measured from `deprecated_measured_at` (§3.5), and
  the only thing that advances it is **`hpipe catalog seed <slug> --refresh`** —
  the same authoring-time network path as §4.1, run against an *existing* entry.
  A 20-entry corpus therefore does not silently rot on `deprecated`: it goes
  `stale` at 30 days and `hpipe catalog verify --max-staleness-days 30` fails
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

Instead, the *need* is met by routing, not storage. `hpipe catalog show` ends
with:

```
advisories: not evaluated here — advisories are per-version.
            Before pinning, run:  hpipe deps scan --refresh
```

That is the honest answer and it points at the owner.

### 6.4 Reconciliation item for the implementer

`t_57cd00ba`'s record schema defines `route: package | self_implemented`. This
spec introduces `entry_kind: stdlib` and repeatedly lands on "use the standard
library" as the correct answer — the §3.6 skafferi example is one, and for date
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
(`uv run hpipe catalog …` works from a wheel with no network); the only network
path is `hpipe catalog seed`, at authoring time.

### 7.2 Not a package mirror

`entry_kind: stdlib` entries are first-class and some of the most useful
(§3.6). "Add a package" is not a foregone conclusion, and a catalog that can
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

```
hpipe catalog list    [--ecosystem E] [--cost M] [--license-class C]
                      [--license-commercial-use U] [--state S]
                      [--context T] [--tag T] [--format text|json]
hpipe catalog show    <slug> [--format text|json]
hpipe catalog match   --need TEXT [--ecosystem E] [--cost M] [--license-class C]
                      [--license-commercial-use U] [--context T] [--format text|json]
hpipe catalog verify  [--max-staleness-days N]   # zero network, always
hpipe catalog seed    <slug>                     # the only network path
```

`list` and `match` are **offline and deterministic** — same corpus, same
bytes, same order, every time. `verify` is offline by construction and is the
only command CI needs. `seed` is authoring-time only and MUST refuse to run
under CI.

`--need` matching, fully specified so two implementers write the same thing:

1. **Normalise.** Lowercase the string (Unicode-aware, e.g. `str.casefold()`),
   then split it into tokens on **runs of characters that are not `[a-z0-9_]`**.
   Equivalently: `re.findall(r"[a-z0-9_]+", need.casefold())`.
   - **No stopword list. None.** `and`, `in`, `a` are ordinary tokens. A
     stopword list is a maintenance liability and a silent behaviour change: it
     makes the score depend on a list nobody reviews, and the entries that lose
     points are exactly the ones phrased in prose. Stopwords also cost almost
     nothing to keep — a token that matches no tag, no `decision` word and no
     `context` value contributes 0 and cannot change the order.
   - **Underscore is a word character, not punctuation.** This is load-bearing:
     step 2 matches `tags` **exactly**, and §3.1 mandates `snake_case` tags, so
     splitting `_` into a space would make a tag like `date_time` permanently
     unreachable — the schema would contain a field that can never score. An
     earlier draft said "strip punctuation to spaces", which did exactly that.
   - A need containing `_` therefore tokenises to a single token, and matches a
     `snake_case` tag of the same name.
2. **Case rule for the entry side: lowercase `decision`, `context` and `tags`
   before comparing.** Both sides are compared lowercase, so a tag authored as
   `Date_Time` still matches `date_time`. (The schema mandates lowercase
   `snake_case` tags in §3.1; this step makes the *matcher* robust to an entry
   that predates the rule rather than silently scoring it 0.) `decision` is
   matched against its **whitespace-split words**, not as a single string, so a
   three-word decision contributes up to `+2` per matching word.
3. Score each entry: `+3` per distinct token matching a `tags` value exactly;
   `+2` per distinct token appearing among the `decision` words; `+1` per
   distinct token appearing in any `context` value. Tokens are matched **whole**,
   never as substrings or stems — `date` must not match `update`, and
   `format` must not match `formatting`. A `+1` context match is capped at `+1`
   per token even if the token appears in several `context` values.
4. Sort by score **descending**, then `slug` **ascending** as the tiebreak.
   Equal scores are reported **as ties**, and `text` output prints them as
   `= 3` / `= 2` so the tie is visible rather than implied.
5. Zero-score entries are **excluded** — and `--nearest` is deliberately not
   offered. A search that returns the closest unrelated entry teaches the agent
   that the catalog has an answer.
6. Empty result prints: `no curated entry for: "<need>"` plus the seed
   instruction, and names the filter that emptied the set (§8.4). That is a
   real, actionable, correct answer.

**Worked numbers, so the rule above is checkable rather than merely stated.**
For the §8.1 need `"parse and format dates in a react app"`, step 1 yields
**8** tokens — `parse and format dates in a react app` — and the corpus scores
`js-date-formatting` **15**, `py-date-arithmetic` **10**, `dotnet-json` **6**.
An earlier draft asserted 5 tokens and did not show the arithmetic; the 5-token
reading came from silently dropping `and`/`in`/`a`, which is the stopword policy
this spec now declines to have.

Filters are **conjunctive and never silently relaxed**. `--license-class
permissive` excludes `unknown`; that is the point — an unknown licence is not a
permissive one. A filter that would empty the set says which filter emptied it.

**`--cost M` and `--license-class C` are EXACT matches against the enum, never
prefix or family matches.** `--cost free` matches `cost.model == "free"` and
**nothing else** — in particular it does **not** match `free-self-hosted`. This
is stated because the enum has a `free*` prefix pair, and a reader who assumed a
family would return a different result set from the same command. A
`--cost-family free` flag does not exist in this spec; if an implementer wants
it, it is a new flag with its own documented semantics, not a widening of
`--cost`. Rationale: `free` and `free-self-hosted` are different answers to
Janne's question — "does it cost money" versus "can I run it on my own box" —
and a private-stack consumer (this VM runs one) needs the second to be
askable without the first silently swallowing it. `--license-class` behaves the
same way: `--license-class permissive` is exactly `permissive`, not
"permissive or public-domain".

### 8.1 Worked example 1 — npm, and it is the superseded-idiom case

```
$ hpipe catalog match --need "parse and format dates in a react app" \
    --context react --license-class permissive --cost free
```

*Query:* tokens `parse and format dates in a react app` (8, no stopword removal
— §8 step 1); `--context react` requires `react` ∈ `context`; both remaining
filters are conjunctive. This entry scores **15** against the §8 rule; the
`py-date-arithmetic` entry scores 10 and is then removed by `--ecosystem npm`.

*Returns (illustrative entry, real measured numbers — see §8.5):*

```json
{
  "schema_version": 1,
  "slug": "js-date-formatting",
  "ecosystem": "npm",
  "entry_kind": "idiom",
  "decision": "Parse and format dates and times in a browser app",
  "context": ["react", "node", "browser"],
  "tags": ["date", "datetime", "formatting", "i18n", "timezone"],
  "median_answer": {
    "name": "moment",
    "version_floor": "2.29.0",
    "why": "By far the most frequent date library in JavaScript tutorials, Stack Overflow answers and training data up to ~2022, so it is what a model emits first by default.",
    "still_reasonable": false,
    "do_not_use_when": ["Always. Its mutable global locale and moment objects mutate on use, which is the source of a long tail of timezone bugs; use dayjs or date-fns."]
  },
  "current_answer": {
    "name": "dayjs",
    "version_floor": "1.11.0",
    "why": "Moment-compatible API on an immutable model, 6.6x smaller unpacked tree, and higher weekly downloads. Drop-in for most moment call sites.",
    "when_to_pick": "Existing code already calls moment() and the migration cost is not worth paying; you want the smallest possible bundle addition.",
    "do_not_use_when": ["You need locale data beyond the default — dayjs locales are separately loaded and not bundled.", "You want a tree-shakeable per-function API — that is date-fns."]
  },
  "alternatives": [
    {
      "name": "date-fns",
      "version_floor": "4.0.0",
      "why": "Immutable, tree-shakeable, per-function imports.",
      "when_to_pick": "You want to import only the functions you use and care about bundle size; you are building a new codebase with no moment-shaped legacy.",
      "do_not_use_when": ["Unpacked tree is 10.9 MB — the largest of the three; and a drop-in moment replacement is not possible."]
    },
    {
      "name": "luxon",
      "version_floor": "3.0.0",
      "why": "Strongest timezone/IANA story of the three.",
      "when_to_pick": "Timezone correctness across DST and zones is the primary requirement.",
      "do_not_use_when": ["You do not need IANA zone maths; the API surface is larger for the common case."]
    },
    {
      "name": "Intl.DateTimeFormat",
      "version_floor": null,
      "why": "Built into every modern runtime; zero dependencies, locale-correct by construction.",
      "when_to_pick": "Formatting for display only, with no arithmetic, parsing or duration maths.",
      "do_not_use_when": ["You need parsing, durations, or arithmetic — it does none of those."]
    }
  ],
  "do_not_use_when": [
    "You need duration or interval arithmetic with a human-editable locale — moment still wins that specific case, and that is a reason to keep it, not to adopt it fresh.",
    "You are starting a new codebase with no moment-shaped legacy and do not want a date library at all — Intl.DateTimeFormat covers display-only formatting with zero dependencies."
  ],
  "superseded": {
    "from": "moment",
    "to": ["dayjs", "date-fns", "Intl.DateTimeFormat"],
    "reason": "Immutable API and a 6.6x smaller unpacked tree at higher weekly downloads. Measured 2026-09-25 from registry.npmjs.org and api.npmjs.org: moment 2.31.0 = 4,497,001 B unpacked / 26,772,079 weekly downloads; dayjs 1.11.23 = 681,693 B / 51,325,671; date-fns 4.4.0 = 10,902,084 B / 73,978,665; luxon 3.7.2 = 4,592,735 B / 27,979,622.",
    "evidence": [
      {"kind": "registry", "url": "https://registry.npmjs.org/moment", "measured_at": "2026-09-25", "fields": ["versions.2.31.0.dist.unpackedSize", "time.2.31.0"]},
      {"kind": "registry", "url": "https://registry.npmjs.org/dayjs", "measured_at": "2026-09-25", "fields": ["versions.1.11.23.dist.unpackedSize", "time.1.11.23"]},
      {"kind": "registry", "url": "https://registry.npmjs.org/date-fns", "measured_at": "2026-09-25", "fields": ["versions.4.4.0.dist.unpackedSize"]},
      {"kind": "downloads", "url": "https://api.npmjs.org/downloads/point/last-week/moment", "measured_at": "2026-09-25", "value": 26772079},
      {"kind": "downloads", "url": "https://api.npmjs.org/downloads/point/last-week/dayjs", "measured_at": "2026-09-25", "value": 51325671},
      {"kind": "downloads", "url": "https://api.npmjs.org/downloads/point/last-week/date-fns", "measured_at": "2026-09-25", "value": 73978665},
      {"kind": "repo-license-file", "url": "https://github.com/iamkun/dayjs/blob/436bde0bcded312781cbe45dc2b0ef079a36d8e3/LICENSE", "measured_at": "2026-09-25", "fields": ["MIT"], "content_head": "MIT License  Copyright (c) 2018-present, iamkun"}
    ],
    "upstream_deprecated": false,
    "upstream_deprecated_note": "registry.npmjs.org versions.2.31.0 has NO `deprecated` field and 2.31.0 shipped 2026-09-15. moment is not abandoned and this entry does not claim it is; declared licence is still MIT. The argument is the API model and tree size, both measured above."
  },
  "license": {
    "spdx_ids": ["MIT"],
    "declared_source": "repo-license-file",
    "class": "permissive",
    "commercial_use": "permitted",
    "verified": "verified",
    "evidence": [{"kind": "repo-license-file", "url": "https://github.com/iamkun/dayjs/blob/436bde0bcded312781cbe45dc2b0ef079a36d8e3/LICENSE", "measured_at": "2026-09-25", "fields": ["MIT"], "content_head": "MIT License  Copyright (c) 2018-present, iamkun"}]
  },
  "cost": {
    "model": "free",
    "self_hostable": true,
    "free_tier": null,
    "paid_from": null,
    "notes": "",
    "verified_at": "2026-09-25",
    "verification": "verified"
  },
  "popularity": {
    "state": "popular",
    "value": "51325671",
    "source": "npm:downloads/point/last-week",
    "threshold": ">= 1000000/week",
    "measured_at": "2026-09-25",
    "evidence_ref": "janne022/hermes-pipeline#js-date-formatting@2026-09-25"
  },
  "deprecated": false,
  "deprecated_note": "",
  "maintainers": ["iamkun"],
  "last_release": "2026-08-17",
  "works_in": {"ecosystem": "npm", "runtime": "node >= 12, all modern browsers", "frameworks": ["react", "vue", "svelte", "next"], "verified_at": "2026-09-25"},
  "repo_example": null,
  "entry_state": "verified",
  "provenance": {"seeded_by": "planner", "seeded_at": "2026-09-25", "evidence_run": "docs/catalog-spec.md#8.5", "source_card": "t_9e20fcd3"},
  "updated_at": "2026-09-25",
  "reviewed_at": "2026-09-25",
  "reviewed_by": "janne"
}
```

**This is the only one of the three examples that can be `verified`**, and the
reason is its review fields, not its measurements: it is the only one carrying
both `reviewed_at` and `reviewed_by`, which §5.2 requires. Note that it earns
`verified` with `repo_example: null` — a real entry does not need a repo example
to be trustworthy, it needs *evidence*, and this one has seven measured items
plus a pinned licence file.

*Text output shape* (`--format text`):

```
js-date-formatting  npm  [idiom]  VERIFIED
  decision : Parse and format dates and times in a browser app
  median   : moment 2.29.0+        (most frequent in training data; not recommended)
    do not : Always. Its mutable global locale and moment objects mutate on use,
             which is the source of a long tail of timezone bugs; use dayjs or
             date-fns.
    except : You need duration or interval arithmetic with a human-editable
             locale — moment still wins that specific case, and that is a reason
             to keep it, not to adopt it fresh.
  current  : dayjs 1.11.0+         MIT/free/published
    do not : You need locale data beyond the default — dayjs locales are
             separately loaded and not bundled.
    do not : You want a tree-shakeable per-function API — that is date-fns.
  also     : date-fns, luxon, Intl.DateTimeFormat
    do not : Unpacked tree is 10.9 MB — the largest of the three; and a drop-in
             moment replacement is not possible.
    do not : You do not need IANA zone maths; the API surface is larger for the
             common case.
    do not : You need parsing, durations, or arithmetic — it does none of those.
  superseded: moment -> dayjs, date-fns, Intl.DateTimeFormat
  why      : immutable API, 6.6x smaller tree, higher weekly downloads
  note     : moment is NOT deprecated upstream and 2.31.0 shipped 2026-09-15;
             do not describe it as abandoned.
  avoid when: You are starting a new codebase with no moment-shaped legacy and
              do not want a date library at all — Intl.DateTimeFormat covers
              display-only formatting with zero dependencies.
  evidence : 7 items, measured 2026-09-25
  advisories: not evaluated here — run `hpipe deps scan --refresh` for the version you pin.
```

**Note the ordering:** `median` above `current`, the median's own `do not` list
first and then the surviving `except` — exactly the per-candidate order §3.2
rule 5 requires — a `do not` list under every candidate, and the entry-level
floor printed once at the end as `avoid when:`, never restating the exception.
The `note` after `median` that prevents the entry from being summarised as
"moment is dead" is unchanged. The entry is honest about its own strongest
counter-argument, because an entry that oversells will be corrected into
uselessness the first time someone checks.

### 8.2 Worked example 2 — pypi, the licence mess

*Query:* `hpipe catalog match --need "timezone aware dates python service" --ecosystem pypi --license-class permissive`

Returns `py-date-arithmetic`:

```json
{
  "schema_version": 1,
  "slug": "py-date-arithmetic",
  "ecosystem": "pypi",
  "entry_kind": "stdlib",
  "decision": "Compute and format timezone-aware dates in a Python service",
  "context": ["python", "fastapi", "backend"],
  "tags": ["date", "datetime", "timezone", "expiry", "parsing", "iso8601"],
  "median_answer": {
    "name": "python-dateutil",
    "version_floor": "2.8.0",
    "why": "The near-universal answer in Python tutorials and model output, and the most-installed of the three at 875M/month measured 2026-09-25.",
    "still_reasonable": false,
    "do_not_use_when": ["You only need now()/timedelta()/isoformat() arithmetic on aware datetimes — the stdlib does that with no dependency, and this is the most common reason it gets added anyway."]
  },
  "current_answer": {
    "name": "stdlib:datetime + zoneinfo",
    "version_floor": null,
    "why": "Since 3.9 zoneinfo reads the system tz database via the IANA keys, so zone correctness needs no dependency at all. Most 'date arithmetic' in a service is now(), timedelta() and isoformat().",
    "when_to_pick": "The operation is now/timedelta/isoformat on aware datetimes — which is most expiry, timestamp and scheduling code.",
    "do_not_use_when": ["You need date parsing of arbitrary human input — reach for dateutil.parser or arrow there."]
  },
  "alternatives": [
    {"name": "arrow", "version_floor": "1.3.0", "why": "Cleaner human-readable parsing and formatting.", "when_to_pick": "Parsing human-entered dates, or human-facing output with a library-chosen format.", "do_not_use_when": ["Arithmetic only — it adds a dependency for what datetime already does."]},
    {"name": "pendulum", "version_floor": "3.0.0", "why": "Timezone-first API with sane defaults.", "when_to_pick": "Timezone conversion is the dominant operation.", "do_not_use_when": ["Plain arithmetic on aware datetimes — the stdlib is smaller and has no maintenance risk."]}
  ],
  "superseded": {
    "from": "python-dateutil",
    "to": ["stdlib:datetime + zoneinfo"],
    "reason": "For arithmetic on aware datetimes the median answer adds a dependency for behaviour the standard library already provides. zoneinfo has read the system IANA tz database since 3.9, so timezone correctness needs no package either. Measured 2026-09-25: python-dateutil 2.9.0.post0 last released 2024-03-01, and janne022/skafferi has no date library in its uv workspace at all while doing exactly this arithmetic.",
    "evidence": [
      {"kind": "registry", "url": "https://pypi.org/pypi/python-dateutil/json", "measured_at": "2026-09-25", "fields": ["info.version = 2.9.0.post0", "urls[0].upload_time_iso_8601 = 2024-03-01T18:36:18"]},
      {"kind": "repo-example", "url": "janne022/skafferi@c15ab9ab356fe4b14346c15d5f62da0ad1f2b02d:services/core/src/skafferi/features/shopping/check.py", "measured_at": "2026-09-25", "fields": ["datetime.now(_UTC) + timedelta(days=days)"]}
    ],
    "upstream_deprecated": false,
    "upstream_deprecated_note": "python-dateutil 2.9.0.post0 carries no deprecation marker and is still the most-installed of the three at 875M/month. It is NOT abandoned. The argument is that you should not add it for arithmetic at all, which is a narrower and more useful claim than 'it is deprecated'."
  },
  "do_not_use_when": [
    "Adding a dependency for now()/timedelta()/isoformat() arithmetic — see current_answer.",
    "Parsing human-entered dates with the stdlib alone — it is a documented anti-pattern."
  ],
  "license": {
    "spdx_ids": [],
    "declared_source": "trove-classifier",
    "class": "unknown",
    "commercial_use": "unknown",
    "verified": "conflicting",
    "evidence": [
      {"kind": "registry-metadata", "url": "https://pypi.org/pypi/python-dateutil/json", "measured_at": "2026-09-25", "fields": ["info.license = 'Dual License'"]},
      {"kind": "trove-classifier", "url": "https://pypi.org/pypi/python-dateutil/json", "measured_at": "2026-09-25", "fields": ["License :: OSI Approved :: Apache Software License", "License :: OSI Approved :: BSD License"]}
    ]
  },
  "cost": {"model": "free", "self_hostable": true, "free_tier": null, "paid_from": null, "notes": "", "verified_at": "2026-09-25", "verification": "verified"},
  "popularity": {"state": "popular", "value": "875M/month", "source": "shields:pypi/dm", "threshold": ">= 100000/month", "measured_at": "2026-09-25", "evidence_ref": "janne022/hermes-pipeline#py-date-arithmetic@2026-09-25"},
  "deprecated": false,
  "deprecated_note": "",
  "maintainers": ["dateutil"],
  "last_release": "2024-03-01",
  "works_in": {"ecosystem": "pypi", "runtime": "python >= 3.9 for zoneinfo", "frameworks": [], "verified_at": "2026-09-25"},
  "repo_example": {
    "repo": "janne022/skafferi",
    "path": "services/core/src/skafferi/features/shopping/check.py",
    "ref": "https://github.com/janne022/skafferi/blob/c15ab9ab356fe4b14346c15d5f62da0ad1f2b02d/services/core/src/skafferi/features/shopping/check.py",
    "note": "Expiry is `datetime.now(_UTC) + timedelta(days=days)` on aware datetimes — the stdlib answer, with no date library in the workspace. Demonstrates the current_answer; it does NOT demonstrate parsing, which is where a library earns its place."
  },
  "entry_state": "unverified",
  "provenance": {"seeded_by": "planner", "seeded_at": "2026-09-25", "evidence_run": "docs/catalog-spec.md#8.5", "source_card": "t_9e20fcd3"},
  "updated_at": "2026-09-25",
  "reviewed_at": null,
  "reviewed_by": null
}
```

**`entry_state: unverified` on this example, and the value does not matter.**
§5.2 derives it: `reviewed_at` and `reviewed_by` are both `null`, so `verified`
is unreachable and the entry cannot be `stale` either (no window has lapsed in a
document read the same week). An earlier draft shipped this example as
`entry_state: "verified"` with both review fields `null` — a state §5.2 says
cannot exist, in the document whose §10 asks an implementer to trust its rules.
The loader recomputes the field (§5.2) and ignores whatever is written here, so
this is presentational; it is written correctly so the example is not a
counter-example to the document it lives in.

**The `ref` is a URL, not a bare SHA** — see §3.6.1 for why, which is a collision
with this repo's own `secrets` gate. The commit is real and the quoted line is
real; both were re-verified 2026-09-26 against the private repo with an
authenticated read, because an unauthenticated request to a private repository
returns 404 and would have looked like a fabricated pin.

**Why this example earns its place:** the most-installed Python date library
**cannot be filtered on its licence.** `pypi.org/pypi/python-dateutil/json`
returns `info.license = "Dual License"` with two *conflicting* trove classifiers
(Apache **and** BSD) as of 2026-09-25. A one-field `license: "MIT"` schema
answers "permissive" here and is wrong twice over. The entry therefore lands in
`class: unknown` / `verified: conflicting`, and `--license-class permissive`
**excludes it** — which is the correct answer, because nobody has yet determined
the terms from an authoritative file.

That is the whole argument for §3.3 in one entry: a licence filter that cannot
say "unknown" is a licence filter that lies.

**On the classification (`still_reasonable: false`, so `superseded` is
required):** `python-dateutil` is not deprecated and is still the most-installed
of the three. What is false is the *reason to add it for arithmetic* — the
stdlib does that job. This is the fourth case in §3.2.1's table, and it is the
reason `entry_kind: stdlib` exists: a schema that could only record *which
package is better* would have had to describe this entry as "python-dateutil is
superseded by the standard library", which is a claim about a maintained
package that a reader would rightly distrust. `still_reasonable` is scoped to
**this decision**, not to the package.

### 8.3 Worked example 3 — nuget, where the licence is in the archive

*Query:* `hpipe catalog match --need "json serialization dotnet service" --ecosystem nuget`

Returns `dotnet-json`:

```json
{
  "schema_version": 1,
  "slug": "dotnet-json",
  "ecosystem": "nuget",
  "entry_kind": "package",
  "decision": "Serialize and deserialize JSON in a .NET service",
  "context": ["dotnet"],
  "tags": ["json", "serialization", "dto", "api"],
  "median_answer": {
    "name": "Newtonsoft.Json",
    "version_floor": "12.0.0",
    "why": "The default answer in .NET tutorials and model output for over a decade; 9.30G total downloads measured 2026-09-25.",
    "still_reasonable": true,
    "do_not_use_when": ["New net6.0+ code with plain POCOs — System.Text.Json is in the box, so Newtonsoft means taking a dependency for the slower path."]
  },
  "current_answer": {
    "name": "System.Text.Json",
    "version_floor": "8.0.0",
    "why": "In the box, maintained by Microsoft, and markedly faster. It is the right default for new .NET code.",
    "when_to_pick": "New code targeting net6.0+ with POCOs — no dependency needed at all.",
    "do_not_use_when": ["You need Newtonsoft's dynamic JObject/JToken model, custom converters with its converter ecosystem, or you must target netstandard2.0/net4x where System.Text.Json is awkward."]
  },
  "alternatives": [
    {"name": "Newtonsoft.Json", "version_floor": "12.0.0", "why": "Mature, extremely broad converter and attribute support, dynamic JToken model.", "when_to_pick": "Existing code with JsonConvert/JObject, unusual types, or an older target framework.", "do_not_use_when": ["New net6.0+ code with plain POCOs — you take a dependency for the slower path."]}
  ],
  "superseded": null,
  "do_not_use_when": ["Reaching for Newtonsoft by default in new .NET code — System.Text.Json is in the box and the median answer here is a decade-old habit, not a current judgement."],
  "license": {
    "spdx_ids": ["MIT"],
    "declared_source": "nuspec",
    "class": "permissive",
    "commercial_use": "permitted",
    "verified": "verified",
    "evidence": [
      {"kind": "nuspec", "url": "https://api.nuget.org/v3-flatcontainer/newtonsoft.json/13.0.4/newtonsoft.json.13.0.4.nupkg", "measured_at": "2026-09-25", "fields": ["metadata.license type=expression -> MIT", "metadata.licenseUrl -> https://licenses.nuget.org/MIT"]},
      {"kind": "repo-license-file", "url": "https://github.com/JamesNK/Newtonsoft.Json/blob/52fa3aef1f2cadcd3a3f874251eddc98d3efbbaa/LICENSE.md", "measured_at": "2026-09-25", "fields": ["MIT"], "content_head": "The MIT License (MIT)  Copyright (c) 2007 James Newton-King"}
    ]
  },
  "cost": {"model": "free", "self_hostable": true, "free_tier": null, "paid_from": null, "notes": "", "verified_at": "2026-09-25", "verification": "verified"},
  "popularity": {"state": "popular", "value": "9295863623", "source": "nuget:azuresearch.totalDownloads", "threshold": ">= 1000000 total", "measured_at": "2026-09-25", "evidence_ref": "janne022/hermes-pipeline#dotnet-json@2026-09-25"},
  "deprecated": false,
  "deprecated_note": "",
  "maintainers": ["dotnetfoundation", "jamesnk", "newtonsoft"],
  "last_release": "2025-09-16",
  "works_in": {"ecosystem": "nuget", "runtime": "net6.0+, netstandard2.0", "frameworks": ["aspnetcore"], "verified_at": "2026-09-25"},
  "repo_example": null,
  "entry_state": "unverified",
  "provenance": {"seeded_by": "planner", "seeded_at": "2026-09-25", "evidence_run": "docs/catalog-spec.md#8.5", "source_card": "t_9e20fcd3"},
  "updated_at": "2026-09-25",
  "reviewed_at": null,
  "reviewed_by": null
}
```

**`entry_state: unverified`, derived** — same rule as §8.2: `reviewed_at` and
`reviewed_by` are both `null`, so §5.2 cannot reach `verified`. Note what this
example *is*: a well-measured licence (`verified: verified`, with a pinned
`repo-license-file` item) on an entry that has not passed the human gate. Those
are different things, and the schema keeps them apart — `license.verified` is
about a fact, `entry_state` is about the entry.

**The NuGet-specific finding that shapes the schema:** the NuGet *search* API
returns only `licenseUrl` — a `nuget.org` HTML page, not an SPDX identifier
(`https://www.nuget.org/packages/Newtonsoft.Json/13.0.4/license`). The
expression is only inside the `.nupkg`, in the nuspec as
`<license type="expression">`. Verified 2026-09-25 by downloading the flat
container nupkg: `newtonsoft.json` 13.0.4 → `MIT`, `system.text.json` 10.0.12
→ `MIT`, `log4net` 3.4.0 → `Apache-2.0`.

So a NuGet entry's licence is **not** obtainable from the index and requires an
archive read. That is why `declared_source` has a `nuspec` value at all, and why
§6.4's rule — the catalog has no registry client of its own — needs this
explicit carve-out: the nuspec read is a **`seed`-time** operation, performed
once, recorded as evidence, and thereafter read from the file. The bundled
catalog never opens an archive.

An unknown NuGet package is detectable two ways, both verified 2026-09-25:
`azuresearch-usnc.nuget.org/query?q=packageid:…` returns `totalHits: 0`, and
`api.nuget.org/v3/registration5-gz-semver2/…/index.json` returns HTTP 404
`BlobNotFound`. Two more NuGet traps, both measured, both worth the
implementer's time:

- The registration response is **gzip-encoded** and a naive JSON client gets a
  `UnicodeDecodeError` at byte 0 (`0x8b`). Decompress before parsing.
- **The search index carries no date field at all.** Its 19 keys are
  `@id, @type, authors, description, iconUrl, id, licenseUrl, owners,
  packageTypes, projectUrl, registration, summary, tags, title,
  totalDownloads, verified, version, versions, vulnerabilities` — no `published`,
  no `lastUpdated`, and asking for them returns `null`, not an error. `last_release`
  for a NuGet entry therefore **requires** the registration API, and the last
  page of that API may be a link rather than inline items (`system.text.json`
  returns 2 pages, the second a link that must be followed). Worse, the newest
  leaf is often a **pre-release**: `newtonsoft.json`'s last leaf is
  `14.0.1-beta2` and `log4net`'s is `3.4.1-preview.1`. A naive
  "take the last leaf" implementation reports a preview as `last_release`.
  Filter on a prerelease-free version and pin a real SHA-256
  (`newtonsoft.json` 53 stable versions, latest `13.0.4` published
  **2025-09-16**; `system.text.json` 105 stable, `10.0.12` published
  **2026-09-08**; `log4net` 31 stable, `3.4.0` published **2026-08-21**).

### 8.4 Worked example 4 — the filter that must come back empty

```
$ hpipe catalog match --need "expiry calculation" --ecosystem pypi \
    --license-class permissive --cost free
no curated entry for: "expiry calculation"
--need "expiry calculation"               1 of 3   (narrowed by 2)
--ecosystem pypi                          1 of 1   (narrowed by 0)
--license-class permissive                0 of 1   (narrowed by 1)  <- emptied the set
--cost free                               0 of 0   (narrowed by 0)
Nothing has been recommended because nothing matched. To research this decision:
  hpipe catalog seed <slug>
```

**The rule this demonstrates, and how to read the counts.** §8 and §7.3 promise
*"a filter that would empty the set says which filter emptied it"*, and an empty
result that does not say why is indistinguishable from a broken query. So the
output is a **per-filter funnel**: for each stage, in the order given on the
command line, `matched of <the count the previous stage left>`, plus how many
that stage removed. The **first stage whose count reaches 0 is the one that
emptied the set**, and it is marked as above; every later stage still prints its
own `0 of 0`, because "the set was already empty" and "this filter emptied it"
are different facts and a reader needs both.

Two things this fixes from an earlier draft, which printed
`--ecosystem npm matched 0 of 0 entries` — an empty corpus, where **no filter
emptied anything**, so the example did not demonstrate the rule it existed to
demonstrate:

- The `0 of 0` was vacuous. Here `--need` matches 1 of the 3 entries
  (`py-date-arithmetic`, whose tags contain `expiry`), so the funnel has real
  counts to narrow, and the emptying stage is a real one:
  `--license-class permissive` takes 1 → 0 because the entry's licence is
  `unknown` (§8.2) — an unknown licence is not a permissive one.
- The narrative is the one a user actually hits: a plausible decision, a
  matching set, and a licence filter that legitimately rules all of it
  out. That is a **correct and useful** empty result, not a missing entry — which
  is exactly the distinction the line has to carry.

### 8.5 Reproducing every number in this document

`docs/catalog-spec.md` cites registry values as measured facts. Re-verify with
stdlib `urllib` (no dependencies, matching `t_57cd00ba` D-E8):

| fact | how |
|---|---|
| npm versions, licences, `deprecated`, `dist.unpackedSize`, release dates | `GET https://registry.npmjs.org/<pkg>` → `dist-tags.latest`, `versions[<v>]` |
| npm weekly downloads | `GET https://api.npmjs.org/downloads/point/last-week/<pkg>` |
| PyPI version, `info.license`, `info.license_expression`, classifiers | `GET https://pypi.org/pypi/<pkg>/json` |
| PyPI monthly downloads | `GET https://img.shields.io/pypi/dm/<pkg>.json` |
| NuGet version, `totalDownloads`, owners, `verified`, `licenseUrl` | `GET https://azuresearch-usnc.nuget.org/query?q=packageid:<id>&prerelease=false` |
| NuGet SPDX expression | `GET https://api.nuget.org/v3-flatcontainer/<id>/<ver>/<id>.<ver>.nupkg`, read `<license type="expression">` from the nuspec |
| unknown-package detection | shields returns `"package not found"` / `"package not found or too new"`; nuget search returns `totalHits: 0`; nuget registration returns 404 |

Measured 2026-09-25 from the intake VM. **The 30-day popularity window (§5.1)
means these are snapshots.** An implementer MUST NOT hardcode them; the corpus
files are the source of truth, and `hpipe catalog seed --refresh` is how they
get updated.

---

## 9. Relationship to `t_be0c5375` (behaviour half)

`catalog match` **produces the comparison**; `t_be0c5375` **owns the question**.
The sequence, unchanged by this spec:

1. Intake hits a decision → `hpipe catalog match --need "…"` (§8).
2. If an entry is returned: the agent presents `median_answer`, `current_answer`,
   `alternatives`, with `license`, `cost` and `do_not_use_when` — and asks Janne
   **once per feature** (D-S4).
3. If no entry is returned: seed one (§4.1) and ask from it.
4. The answer lands in the card body (D-S5), the route goes in
   `.hermes/deps/<slug>.json` (`t_57cd00ba`), and `hpipe deps scan --refresh`
   fills the evidence.

**The catalog does not decide and does not ask.** Presenting options to a human
is `t_be0c5375`'s job; a catalog that decides on its own is an auto-rank, and
§7.3 is why there isn't one.

---

## 10. Acceptance test for this spec

**A second reader can implement `hpipe catalog` from this document without
asking a question.** Specifically, without asking:

1. What is an entry keyed on, and why not on a package? (§2, with the measured
   falsification table.)
2. What are the required fields, and which are optional? (§3.1–3.7, every table
   states required.)
3. What is the exact enums? `ecosystem` (§3.1), `license.class` (§3.3.1),
   `license.commercial_use` (§3.3), `cost.model` (§3.4), `popularity.state`
   (§3.5), `entry_state` (§3.7), `entry_kind` (§3.1).
4. What does `--need` do to a string, exactly? (§8 steps 1–5, scored and
   tiebroken.)
5. What is the output order? (§7.3: `slug` ascending, always.)
6. Which fields are `unknown` when unmeasured, and must never render as `0`?
   (§3.3.2, §3.5, §8.4.)
7. Who may merge an entry, and what must be true first? (§4.2.)
8. What goes stale when, and what does stale look like to a consumer? (§5.)
9. What is the catalog forbidden from duplicating? (§6.2 popularity, §6.3
   advisories — with the reason each time.)
10. When is `superseded` required, and what must it not claim? (§3.2.1 — the
   `still_reasonable` rule, and the ban on a deprecation claim that
   `upstream_deprecated: false` contradicts.)

**Testing that bar, honestly:** this document is written to be read cold by a
reader who has none of the sibling cards' context, so every sibling dependency
is restated as a concrete rule here rather than as a reference — `t_57cd00ba`'s
three popularity states, its threshold policy and its `.hermes/deps/<slug>.json`
record all appear in full, because a schema that only makes sense next to
another card is not implementable. The two genuine open questions that remain
are both **recorded decisions with a recommendation**, not gaps: §6.4's `stdlib`
route addition, and §1's "split the repo if the cadence changes". Neither stops
an implementer.

**What the self-check found — including the part that was wrong.** The rules in
§3 were exercised against the worked examples in §8 by a mechanical trace
(extract every JSON entry from this document, check it against the §3 field
tables and the §3/§5 invariants, then report). The first run found a **design
bug**: the first draft made `superseded` mandatory whenever
`median_answer.name != current_answer.name`, which would have forced
`dotnet-json` to assert that Newtonsoft.Json has been superseded — false, it is
maintained, MIT, at 9.3G downloads. The rule is now governed by
`median_answer.still_reasonable` (§3.2.1, four cases). Four incomplete examples
were also fixed (missing `schema_version`, `context`, `tags`, entry-level
`do_not_use_when`).

**And then an independent reviewer re-ran the trace cold and got a different
answer: 5 failures, exit 1.** The defects were concentrated in the two places
this section's own list predicts — a §3-versus-§8 mismatch (§8.1's rendered
evidence count vs its JSON), and **a correction applied in one section and not
in the section that depends on it** (§3.2.1's `still_reasonable` rule replaced,
but §5.2 kept the old condition, making the two unsatisfiable together). B1–B7
in the review are that result, plus the `secrets`-gate collision and the
`sentry-sdk` licence row, both measured.

**The lesson is the point, so it is recorded rather than smoothed over: a trace
I wrote and ran myself is not a check, it is a check whose blind spots I chose.**
Its first pass covered §3 and the invariants but not §5, not the rendered text,
and not the gate that actually runs on the diff — so it reported clean on a tree
that failed all three. **The trace is worth keeping only if it is run cold, by
someone who did not write it, and if its own coverage is stated.** The
implementation card MUST make this a real test, and that test MUST cover §3
*and* §5 *and* the rendered-output shapes *and* the gate: a trace that checks
only the schema will pass a spec whose prose contradicts it, which is exactly
what happened here.

**What this spec does NOT establish:** any working code, the 20 seeded entries,
or the `--refresh` wiring. Those are the follow-up implementation card.

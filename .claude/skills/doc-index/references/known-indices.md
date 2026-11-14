# Known documentation indexes

**Measured 2026-09-25** with `curl -sSL -m 20 -o /dev/null -w "http=%{http_code} bytes=%{size_download} type=%{content_type}\n" <url>`.
These are measurements, not promises. If a row disagrees with what you just measured, trust
your measurement and update the row — that is the point of the `Measured` column, not a way
to mark the table wrong.

The failure rows are the load-bearing ones. A table of successes only tells you what to try;
this table tells you what not to re-probe.

| Site | `llms.txt` | Index links | `llms-full.txt` | Redirect |
|---|---|---|---|---|
| `https://react.dev` | 200, 14 476 B, text/plain | 179, all `.md` | 404 | none |
| `https://ui.shadcn.com` | 200, 12 260 B, text/plain | 111, **0 `.md`** — all HTML | 404 | none |
| `https://docs.astral.sh/uv` | 200, 5 145 B, text/plain | 56, all `.md` | 404 | none |
| `https://modelcontextprotocol.io` | 200, 48 711 B, text/plain | 354, all `.md` | **200** | none |
| `https://vitest.dev` | 200, 11 773 B, text/plain | 117, all `.md` (root-relative) | **200** | none |
| `https://hermes-agent.nousresearch.com/docs` | 200, 44 490 B, text/plain | 240, **0 `.md`** — all HTML | **200** | none |
| `https://docs.anthropic.com` | 301 → 200 | 0 (not followed) | — | **301 → `https://platform.claude.com/docs/`** |
| `https://platform.claude.com/docs` | 200, 69 098 B, text/plain | HTML, not `.md` | **200** | none |
| `https://fastapi.tiangolo.com` | **404**, 89 598 B, `text/html` | — | 404 | none |
| `https://docs.python.org/3` | **404**, 9 548 B, `text/html` | — | 404 | none |
| `https://playwright.dev` | **404**, 11 940 B, `text/html` | — | 404 | none |

## What the failure rows teach

**A 404 is a large HTML page.** The `fastapi` row is 89 598 bytes of `text/html`. A fetch
that ignores the status code hands you an error page, you grep it for doc links, find nothing,
and conclude the project has undocumented APIs. It has documentation — at a different path.

**`llms-full.txt` is the thing that makes "take 1–3 pages" enforceable.** Four of the sites
above serve a single concatenated corpus: `modelcontextprotocol.io` at 2 503 175 B, `vitest.dev`
at 1 373 320 B, the Hermes docs at 5 290 077 B, and the Claude platform docs at 38 577 308 B.
Fetching one of those to answer a signature question is the exact failure mode this skill
exists to prevent. Where it exists, it is a last resort, not a starting point.

**Redirect-following is not optional.** The Anthropic docs 301 to a different host *and* path.
Without `-L` you record "no index" for a site that has a large one.

**`.md` is a per-site property, and the answer is not what the index advertises.** The index
tells you what the site's *listing* links to; it does not always tell you what the server will
serve. Measured both ways on the same URL:

| URL | HTML variant | `.md` variant |
|---|---|---|
| `https://ui.shadcn.com/docs/components/button` | 200, `text/html`, 941 977 B | 200, `text/markdown`, **12 418 B** |
| `https://react.dev/reference/react/useState` | 200, `text/html`, 438 424 B | 200, `text/plain`, **39 162 B** |
| `https://hermes-agent.nousresearch.com/docs/developer-guide/adding-tools` | 200, `text/html`, 82 351 B | **404** |

So: the Hermes docs advertise 240 links and serve markdown for **none** of them — appending
`.md` there is a 404. shadcn advertises 111 links and serves markdown for **all** of them —
and the markdown is roughly **75× smaller** (12 KB against 942 KB), which is the difference
between a page in your context and a page that evicts it.

The rule that survives measurement: **follow the index's URL as written, and if the response
is a large HTML page, try the `.md` variant once before reading it.** Never assume `.md` is
present — and never assume it is absent because the index did not advertise it. One request
settles it; guessing either way is how a 942 KB page lands in your context.

**The size gap is shell versus prose, not two encodings of one document.** On that site, two
different doc paths return **byte-identical** HTML (`md5 2df826b0…` for both
`/docs/components/button` and `/docs/components/base/button`), and their `.md` variants are
likewise byte-identical to each other (`md5 4dd69643…`). So the 75× ratio is a client-rendered
app shell plus its assets against a page of prose — not a formatting preference. Two
consequences, and the second is the one that bites:

- The prose is what you want in context; the bundle is mostly not documentation. Reading the
  HTML is how a 942 KB payload evicts the context you needed.
- **A 200 still means the page exists.** A path that does not exist 404s (`35 008 B` of error
  HTML, a different md5), so the bundle being shared does not make status codes useless — but
  never infer a page's content from its HTML size, and never assume two paths that answer 200
  are two different documents.

**A `.tsx` example is a third content form, and it has no `.md` sibling.** Example URLs on that
same site serve raw source (`text/plain`), and appending `.md` returns 404. The `.md` rule
covers pages, not source files: for code, fetch what the index names and read it as-is.

**Root-relative links need a host.** `vitest.dev` writes its links as `/config.md`, not as
absolute URLs. Resolving one without prepending the host fails to resolve at all.

## Sites not measured

Anything absent from the table above is simply unmeasured. Probe it with the procedure in
`SKILL.md` and add the row — including the 404s, which save the next agent a run.

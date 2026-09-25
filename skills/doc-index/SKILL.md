---
name: doc-index
description: "Read a library's own docs before implementing."
version: 0.1.0
author: Janne (janne022), Hermes Agent
license: MIT
platforms: [linux, macos]
metadata:
  hermes:
    tags: [documentation, research, libraries, references, workflow]
    related_skills: [pipeline-worker]
---

# Doc Index Skill

Most libraries publish a machine-readable index of their own documentation. Read it
before you implement against the library, then fetch only the few pages your task
actually touches. The index is a map, not a library: taking a whole site's docs into
context is the failure mode, not the shortcut.

## When to Use

- Before writing code against a library, framework, SDK, or HTTP API you have not used in this session.
- Before guessing an API's shape, a config key, a supported version, or a migration path.
- When a task names a library whose current docs you believe you know but have not confirmed.
- Don't use for: a library you have already read the relevant docs from this session, or a one-line signature you can read from the installed source faster than from the web.

## Prerequisites

`curl` on `PATH` (or the browser tool). No API key, no account, no install step.

## Procedure

1. **Name the need, not the site.** Write down the one question you need answered — "how do I configure a proxy", "what's the signature of the client constructor". Completion criterion: one sentence naming a question, not a library.
2. **Try the index.** `terminal(command="curl -sSL -m 20 -o /dev/null -w 'http=%{http_code} type=%{content_type}\\n' <site>/llms.txt")` — follow redirects, always. Completion criterion: you have the status code and the content type, and you know whether the body is a real index or an error page.
3. **Read the index as a table of contents.** If it returned a real index, pull it and find the one or two sections that answer the question from step 1. Completion criterion: you have named the specific pages you will fetch, before fetching anything.
4. **Take 1–3 pages.** Fetch only those. An index that lists hundreds of links is telling you where to look, not asking you to read them. Completion criterion: the fetched set is the pages step 3 named, and each one maps to the question from step 1.
5. **If there is no index, fall back — do not stall.** Use the fallback ladder in the routing table below, in order. Completion criterion: you got the answer from one of the named fallbacks, or you recorded that the docs are unreachable.
6. **Implement from what you read**, and cite the page you used in the PR body or task comment. Completion criterion: the claim "I checked the docs" is backed by a URL you can point at.

## Routing

| Need | Index to pull | Take |
|---|---|---|
| Anything not covered by the rows below | `<site>/llms.txt` | 1–3 pages |
| A site's own agent tooling (a skills installer, a docs CLI) | Run it first — it reads the project's own config, which an index cannot know | 0 pages |
| A page that answers 200 but is a client-rendered shell | Fetch the same URL with `.md`; if that 404s, the site has no markdown for it | 1 page |
| A site that ships no index | Fallback ladder: source in the installed package → docs route in the source tree → the search engine | 1–3 pages |
| A question about a specific version | The versioned docs path, not the default branch docs | 1 page |

**A project's own CLI beats the index, and it will hand you a URL the index never advertised.**
That is the point: an index is written once for everyone, while the CLI reads *this* project's
configuration. When the two disagree about a path, the CLI is the more correct one — the index
cannot know a value that lives in your `components.json`.

**The reference list in this table is not the feature list.** It tells you where to look;
the pages that answer the question are yours to choose, and the index is not permission to
read a site.

## References

- `references/known-indices.md` — which documentation sites ship an index, measured, with the
  failure cases recorded. Read it to skip re-probing a site that has none.
- `references/fetching.md` — the transport: the tool that fails and looks broken, the one that
  works, and the assertions that keep a fetch honest.

## Pitfalls

- **The obvious tool fails.** The web extraction tool runs on a search-only backend here and
  hard-fails on a direct URL fetch, with an error that reads like a network problem. Use the
  fetch path in `references/fetching.md` instead of rediscovering this.
- **A missing index looks like a large HTML page, not a small error.** Trusting the body
  without checking status and content type makes you grep an error page and conclude the
  project has no documentation.
- **`.md` availability is a per-site property, and the index does not tell you the answer.**
  Some sites serve raw markdown at the indexed URLs, some serve HTML, and the index is not
  always honest about which. Where markdown does exist it can be an order of magnitude smaller
  than the HTML — so follow the URL as written, and if you get a large HTML page, try the `.md`
  variant once before reading it. `references/known-indices.md` has both outcomes measured.
- **An index that redirects to a different host is a false negative without redirect-following.**
  Always follow redirects, and record where it landed — the target is often the better index.
- **Staleness cuts both ways.** `references/known-indices.md` is a measurement, not a promise.
  If a row disagrees with what you just measured, trust your measurement and update the row.

## Verification

- You fetched the index and know its status and content type.
- The pages you read are the ones your question named — not the whole site.
- If the site had no index, you used a named fallback rather than guessing.
- You can name the URL behind any API claim you made.

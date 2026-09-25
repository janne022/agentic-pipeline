# Fetching an index

## The tool that looks broken

`web_extract` **cannot** fetch these URLs on this host. It runs on the `ddgs` search-only
backend and hard-fails on a direct URL fetch with:

```
DuckDuckGo (ddgs) is a search-only backend and cannot extract URL content.
Set web.extract_backend to firecrawl, tavily, keenable, exa, or parallel.
```

The error reads like a network fault, so the natural reaction is to retry it or to conclude the
site is down. It is neither. Two independent agents hit this before it was written down here.
Do not spend a run rediscovering it: reach for the transport below first.

## The transport that works

`curl`, with redirects followed and the response *measured* before it is trusted:

```bash
curl -sSL -m 20 -o /dev/null \
  -w 'http=%{http_code} bytes=%{size_download} type=%{content_type} redirect=%{redirect_url}\n' \
  https://example.com/llms.txt
```

Run it through the `terminal` tool: `terminal(command="curl -sSL -m 20 -o /dev/null -w '...\\n' <url>", timeout=30)`.
The browser tool also works and is the fallback when `curl` is unavailable.

## Three assertions that keep a fetch honest

**1. `-L` is mandatory.** A 301 to another host is a false negative without it. One of the
sites in `known-indices.md` redirects to a different host *and* path, and the post-redirect
index is the large one — the un-followed one is the empty answer.

**2. Assert the content type before you trust the body.** An index is `text/plain`. Anything
else is not the index — assert the `content-type` header (curl exposes it as `%{content_type}`):

```bash
curl -sSL -m 20 -o /dev/null -w '%{http_code} %{content_type}\n' https://example.com/llms.txt
# want: 200 text/plain
```

**3. Treat a 404 body as absent, never as content.** This is the trap that costs the most. The
missing-index case on this stack returns a **large HTML error page** — one measured at
89 598 bytes. A script that pipes the body into a grep for links finds no links, and the
conclusion "this library ships no documentation" is wrong. Branch on the status code *first*:

```bash
code=$(curl -sSL -m 20 -o /tmp/idx.txt -w '%{http_code}' https://example.com/llms.txt)
[ "$code" = 200 ] || { echo "no index (http=$code) — use the fallback ladder"; exit 0; }
head -20 /tmp/idx.txt
```

## Resolving links out of an index

Indices are inconsistent about link form, and the two habits below prevent most bad fetches:

- **Root-relative** (`/config.md`) — prepend the site's host. At least one index in
  `known-indices.md` writes every link this way, so skipping this yields a 404 that reads as
  "no config docs".
- **Absolute** (`https://host/path`) — use as-is.
- **Markdown vs HTML** — follow the URL exactly as the index writes it. Whether the `.md`
  variant exists is a per-site property, and the index does not reliably advertise it: one
  site in `known-indices.md` lists 240 links and serves markdown for **none** of them (the
  `.md` 404s), another lists 111 and serves markdown for **all** of them at roughly 1/75th the
  bytes. So when a page comes back as a large HTML document, try the `.md` variant once before
  reading it — that single request is often the difference between 12 KB and 942 KB.

## Budget

An index is a map. Fetching one is cheap; fetching the corpus behind it is not. Where a site
serves an all-in-one `llms-full.txt`, treat it as a last resort — the measured sizes in
`known-indices.md` range into the tens of megabytes, which is the whole context window spent
to answer one question.

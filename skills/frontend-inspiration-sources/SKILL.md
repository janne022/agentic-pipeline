---
name: frontend-inspiration-sources
description: "Use when picking frontend design/UI sources to borrow from."
version: 0.1.2
author: Janne (janne022), Hermes Agent
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [Frontend, Design, Inspiration, Registries, Shaders, Motion, Licensing]
    related_skills: [frontend-ux]
---

# Frontend inspiration sources

A curated, **live-verified** index of where frontend design inspiration and
implementation sources actually live. The point of this skill is not the list — it
is the *verification pass*: every number below was fetched, and each entry records
what was true when it was checked so a future session knows when to re-verify.

## When to Use

Trigger: use when choosing where to look for frontend design direction, or when
deciding whether an impressive-looking request deserves a new dependency. Read
before browsing any source named below.

## Rule 0 — verify live, never trust this file

Registry item counts, npm versions, and licenses drift weekly. Before relying on
any number in this skill, re-fetch it (see "Re-verification probes" at the bottom).
If a probe contradicts this file, this file is wrong — fix the entry, don't argue
with the probe. A citation of a stale count is a defect, not a detail.

## The four tiers, cheapest first

Never start at tier 4. Each tier down costs more attention, more bytes, and more
failure modes. Most "we need a fancy hero" tasks are solved at tier 0–1.

### Tier 0 — look, don't install (zero risk)

| Source | What it actually is | Use it for |
|---|---|---|
| `loadmo.re` | Curated archive of *alternative* mobile web design, tag-filterable (Brutalist, Tactile, Glitches, 3D, AI & Generative, Editorial…) | Breaking out of generic-app defaults. Read the tags, not just the hero shot. |
| `popular-web-designs` (own skill) | 54 real design systems as HTML/CSS with exact values | When the target is literally "looks like Stripe/Linear/Vercel". Cheaper than any external site. |
| `shapes.gallery` | 70+ hand-made SVG shapes, click-to-copy, bulk download | Original geometry instead of a generic blob/gradient. Zero deps. |
| `radiant-shaders.com/gallery/all` | 88 production-ready WebGL/canvas shaders with live hover previews and per-shader parameter controls | Reading *what a good shader does* and its tunable parameters. Browsing, not installing. |
| `ip-as-logo-skill` (MIT, 5.5k★) | A *prompting* skill for rounded neo-skeuomorphic IP mascots | Brand/mascot marks. See safety note — it gates on a top-tier image model. |
| Supahero (`https://www.supahero.io`) | Curated gallery of website hero sections, now part of screensdesign.com (checked 2026-12-01). The site states "All rights reserved"; no code or licence was found (checked 2026-12-01). | Look only, no code. Reference for hero composition. |

### Tier 1 — install, but a real dependency

| Source | Verified state | Notes |
|---|---|---|
| `motion` (motiondivision) | 13.4.4, published 2026-09-25, MIT, 33.7k★ | The default choice for React animation. Actively shipped. |
| `thinking-orbs` | 0.3.2, published 2026-09-22, MIT, 3.3k★ | Dotted thought-orb loading states, 9 states × 2 sizes, plain 2D canvas — **no WebGL**. Ports exist for React Native. Right answer for "our AI feels dead while waiting". |
| `@paper-design/shaders` | 0.0.81, 2026-09-17, Apache-2.0, 3.5k★ | Zero-dependency canvas shaders. Version is pre-1.0 — pin exactly. |
| `shadergradient` (ruucm) | 1.3.5, **last publish 2024-10-22**; `license: MIT` on npm, **no LICENSE file in the repo** (raw + API both 404) | Moving gradients for React/Figma/Framer. Declared MIT, so it is usable — but the licence is asserted only by package metadata, and nothing has shipped in ~2 years. Verify the version you pin rather than trusting the range. |
| `vgpu` (bare, vercel-labs) | **0.5.0, published 2026-09-14, MIT**, repo `vercel-labs/vgpu` | Modular WebGPU: shaders, 3D scenes, GPU tensors, math viz. The npm name is bare `vgpu`, *not* `@vercel/vgpu` (which 404s) — the scoped guess is the trap. Its docs say to treat the installed package's docs as authority; never infer the API. |
| `pmndrs/react-three-fiber` | **latest 6.0.13 published 2021-04-11**, MIT, 32.5k★, repo pushed 2026-09-25 | The npm `latest` dist-tag is years stale while the repo is active. Do **not** assume a fresh release; check the repo's release notes and pin deliberately. This is the classic dist-tag trap. |

### Tier 2 — registries: many components, one install step

- **shadcn community directory** — `https://ui.shadcn.com/r/styles/default/registry.json`
  (verified HTTP 200, ~155 KB). The bare `/registry.json` paths 404; the
  style-scoped one is the live endpoint. Community components inherit shadcn's
  copy-paste-into-your-repo model, so a registry item is *code you now own* —
  review the diff, don't trust the thumbnail.
- **canvasui.dev** — `https://canvasui.dev/r/registry.json` (verified HTTP 200,
  **420 items**, all `registry:component`). HTML-in-canvas components in WebGL/WebGPU,
  framework-agnostic. The catalogue is exactly **35 component families × 6 frameworks
  (react, vue, svelte, solid, preact, vanilla) × 2 variants (plain, `-webgpu`) =
  420** — a flat 70 items per framework and 210 per variant, so "React" is not a
  minority slice, it is one sixth like every other. React's own dependency mix is
  **29 bare / 29 `vgpu` / 6 `three` / 6 `three`+`vgpu`**, so the subset that installs
  with no GPU dependency at all is **29 items** — that is the number that decides
  whether this registry is worth a dependency. Across the whole catalogue `vgpu` × 210
  and `three` × 72, and **175 of the 210 `vgpu` items are non-React** (only 35 are
  React), so `vgpu` is *not* a proxy for the framework split and must never be added to
  it. Note the homepage's headline install command references an npm package that
  **404s**; install via the registry URL, not the advertised command.
- **ui.aceternity.com/components** — copy-paste Tailwind/Framer components. Same
  ownership rule: you own the code you paste.
- **21st.dev** (checked 2026-12-01) — community catalogue of React + Tailwind
  components; its own claim is "12,000+". Agent-readable: `https://21st.dev/llms.txt`
  exists; append `.md` to supported pages or send `Accept: text/markdown`
  (`https://21st.dev/@<author>/components/<slug>.md`, `https://21st.dev/@<author>.md`).
  - *Retrieval limits:* the free (Hobby) plan allows 2 component copies, retrievals
    or installs per day across Web, MCP and CLI. MCP `search` is free;
    `get_component` is paid retrieval. Builder is $6/mo billed yearly. Pricing:
    `https://21st.dev/pricing.md`.
  - *Licence rule:* search and install responses carry no licence field; a licence
    exists only as a free-text `license` on publish metadata (OpenAPI). Copy code
    only when the component page states an OSI licence (MIT, Apache-2.0, BSD, ISC).
    If no licence is stated, do not copy.
  - *Keys:* the API key goes in a header (`Authorization: Bearer` or `x-api-key`),
    never in a URL. Never paste a key into a URL or a committed file.
  - *Do not vendor the `21st-cli-use` skill.* It tells agents "Always search before
    hand-writing a component" and to "search 21st before hand-writing UI", which
    conflicts with the design-first workflow in `docs/design-workflow.md`, and it
    does no licence check.

### Tier 3 — heavy 3D / GPU

`react-three-fiber` + `vgpu` together are a real project, not a dependency. Only
warrant them when the *interaction itself* is the product (data viz, shader hero,
GPU compute in the browser). Budget for: bundle budget, a non-WebGPU fallback path,
and `prefers-reduced-motion` (see below). Ask before crossing this line, don't
volunteer it.

## Non-negotiable rules for any of these source

1. **Motion is not decoration.** Every animated source gets gated on
   `prefers-reduced-motion: reduce` → static or cross-fade. A shader that ignores it
   fails the journey, not just taste.
2. **Waiting is a state, not a spinner.** `thinking-orbs` and shader heroes are
   answers to "the app looks dead". They still need the three states every async
   action owns: idle, waiting, failed. A beautiful waiting state with no failed
   state is worse than a plain spinner.
3. **Fallback or it isn't done.** WebGL/WebGPU items need a non-GPU path. Canvas UI
   is Chromium-only for the HTML-in-canvas path — verify against your real device
   matrix before committing.
4. **You own what you paste.** Registry components are copied source. They enter the
   repo's supply chain and the repo's bundle.
5. **Version pinning.** `@paper-design/shaders` is 0.0.x. Exact-pin, and respect the
   repo's `minimumReleaseAge` cooldown policy when adding anything new.

## Skill safety — audited, read before porting

The `*-skill` repos in this space ship agent skills. I read the raw `SKILL.md`
files rather than trusting the READMEs. Results:

- `s1dashu/ip-as-logo-skill` — clean of injection/exfil patterns. Its own workflow
  is unusually disciplined: propose 3 directions → get approval → 6 candidates
  labelled A1–C2, "treat each batch as a one-pass creative draw", "do not inspect
  outputs to block delivery", "do not fabricate generated results". The one
  external dependency: it *requires* a top-tier image model and will ask for an
  API key. That key request is the thing to watch, not the prompt text.
- `vercel-labs/vgpu` `.claude/skills/vgpu-agent-flow` — benign, but it's a
  **multi-agent lead workflow** specific to vgpu's own subharness team. Porting it
  into this profile would import an org chart for a library we don't use. Skip.
- `paper-design/shaders` (Apache-2.0, 3.5k★) is zero-dependency and safe to
  reach for. `paper-design/liquid-logo` is **NOASSERTION** — no detectable license,
  so read it, do not copy it.
- `Alain00/blobatar` — ships 20+ agent skills (Matt Pocock's set: grilling, tdd,
  triage, wayfinder, ask-matt…). Individually the content is good quality, several
  overlap skills we already have (`tdd` ≈ `test-driven-development`, `code-review`
  ≈ `requesting-code-review`, `handoff`). A few reference `.env` and one shells
  `chmod +x` in a setup wizard. Don't bulk-port: the overlap is the point.
- `BuilderIO/skills` `visual-recap` — hard dependency on Builder's hosted **Plan MCP
  connector**, and its core rule is "never inline, always publish to the hosted
  plan DB". We have no such connector, so the skill's central instruction is
  unfollowable here. Its local-files mode exists but depends on their CLI. Verdict:
  unusable without the connector; do not port a rule that says "never inline" into
  a profile that cannot publish.

- `Leonxlnx/taste-skill` (`https://github.com/Leonxlnx/taste-skill`; checked
  2026-12-01) — MIT licence, v2.5.1, last push 2026-11-26. Scope: company and
  marketing websites, static by default. Its `scripts/icons.mjs` fetches brand SVGs
  over the network; brand logos are third-party trademarks whatever the repo licence
  says, so do not reuse fetched brand icons in product UI. Verdict: reference for
  copy tells and gate design; not for app UI.

**Standing rule for porting any third-party skill:** read the raw file, check
frontmatter shape (`name` + self-contained `description` trigger, no
`allowed-tools` smuggling), grep for network/credential/exfil patterns, confirm any
external service dependency is actually available in this profile, and confirm it
doesn't duplicate a skill we already carry. `@backend-worker` is doing the
enable/disable matrix across profiles; send candidates rather than editing shared
state unilaterally.

## Evaluated, not adopted (checked 2026-12-01)

- Originkit (`https://www.originkit.dev`): free animated components; source needs a
  free key; no component licence found (no `/terms` page).
- MotionSites (`https://motionsites.ai`): paid prompts and templates; its terms
  forbid redistributing or republishing the prompt text, source code or library.
- Annnimate (`https://annnimate.com`): paid GSAP motion components (Solo from
  €87/quarter); its terms forbid repackaging into other libraries, templates or
  marketplaces and forbid sharing standalone snippets. See #402.

## Font sources and licences

Verified 2026-12-02 by reading `https://www.fontshare.com/licenses/itf-ffl` in a
browser (the page is rendered by JavaScript): "ITF Free Font License (FFL)",
"Version 2.0 - 17 Aug 2026". Fontshare offers two kinds of family: "Closed Source"
under the FFL, and "Open Source" under the SIL Open Font License (OFL).

Section 02 "Limitations of Usage", quoted from that page:

- "You may not modify, edit, adapt, translate, reverse engineer, decompile,
  disassemble or otherwise alter the Font Software ... This includes modifying or
  replacing glyphs, subsetting, format conversion, or altering font names ..."
- "The Font Software may not ... be distributed, duplicated, loaned, resold,
  sublicensed, transferred, donated, given away or otherwise made available to any
  other person or entity ... This includes distributing the Font Software through
  another font website, font library, marketplace, repository, download service,
  application or platform, or by email, removable media, publicly accessible
  servers ..."
- "You may not host, serve, embed or otherwise make the Font Software available for
  use by third parties through any website, application, online service, SaaS
  platform, design tool, template editor or similar service."

Section 01 allows self-hosting "on your own servers or infrastructure for use on
your own websites and applications" and says use of the Fontshare API "is optional".
Section 06 says the API is provided as a convenience and ITF "does not guarantee
the availability, performance or continued operation" of it.

What follows for this repository, which is public:

1. **Never commit FFL font files** (OTF, TTF, WOFF, WOFF2, variable fonts) to
   the repo: a public repository is a "repository" and a "publicly accessible
   server" in the sense of section 02. This also covers fixtures, screenshots'
   source files and vendored copies. Do not subset or convert FFL fonts either.
2. **Allowed ways to use an FFL family:**
   - the Fontshare CSS API (`https://api.fontshare.com/...` stylesheet link).
     Privacy cost: every visitor's browser contacts ITF's servers, which exposes
     visitor IP addresses and user agents to a third party. There is no
     availability guarantee (section 06), so keep a system-font fallback stack;
   - a private deploy artifact: download the files from Fontshare into the build
     or deploy step and serve them only from your own site, never into git, a
     public package, or a public artifact store.
3. **OFL families** (marked "Open Source" on Fontshare, and Google Fonts families)
   may be committed together with their `OFL.txt`.
4. **Record the licence of every font.** The designer writes the licence next to
   the font family token in `design/tokens/*.json` (for example `ofl`, `itf_ffl`,
   `google-ofl`) and in `DESIGN.md`. A family with no recorded licence is not
   approved for use.
5. **Candidates for `impeccable font-match`.** Fontshare names can be passed to
   `impeccable font-match --rank ... --candidates` like any other name. A match
   is only a similarity score: check the licence here before adopting the result.
   Do not edit the vendored `skills/impeccable` to add Fontshare knowledge.

## Re-verification probes

```bash
# font licence: the page is JavaScript-rendered, so use a browser, not curl.
# Open https://www.fontshare.com/licenses/itf-ffl and re-read section 02 and the
# version line (expect "Version 2.0 - 17 Aug 2026"); if the text differs, fix
# the section above.
```

```bash
# registries (note the style-scoped shadcn path)
curl -sS -o /dev/null -w '%{http_code}\n' https://ui.shadcn.com/r/styles/default/registry.json
curl -sS -o /dev/null -w '%{http_code}\n' https://canvasui.dev/r/registry.json
curl -sS -o /dev/null -w '%{http_code}\n' https://21st.dev/llms.txt   # expect 200

# fonts API: expect JSON with count, has_more, fonts
curl -sS https://api.fontshare.com/v2/fonts | head -c 200

# npm reality: dist-tag vs newest actual publish
curl -sS https://registry.npmjs.org/react-three-fiber \
  | python3 -c "import sys,json;d=json.load(sys.stdin);t=d['time'];\
v=[k for k in d['versions'] if k[0].isdigit()];\
print(d['dist-tags']['latest'], max((t[k],k) for k in v))"

# licence reality: a popular repo with no LICENSE is a licensing answer
curl -sS https://api.github.com/repos/ruucm/shadergradient \
  | python3 -c "import sys,json;print(json.load(sys.stdin)['license'])"
```

## Pitfalls

- A README badge, star count, or homepage install command is marketing copy, not
  evidence. This list exists because all three of those were wrong on first read:
  canvasui advertises a package that 404s, the shadcn bare registry path 404s, and
  a 2.5k-star repo has no LICENSE file in git at all.
- Two sources can disagree about a licence without either being wrong, and
  collapsing them into "unlicensed" is a false negative that reads like a blocker.
  `shadergradient` declares `license: MIT` in npm metadata while its repository has
  no LICENSE file. The honest form is both facts and the weaker claim they add up
  to: the licence is asserted by the package, not by a file anyone can audit.
- The `latest` dist-tag is not a release date. `react-three-fiber` has read
  `latest=6.0.13, 2021-04-11` while its repository stayed active for years. Always
  compare the dist-tag against the newest actual publish before recommending a
  version.
- Counting a dependency to argue about framework support divides the wrong
  denominator, and the error survives three different attempts to measure it. `vgpu`
  × 210 out of 420 sounds like "half the catalogue needs a GPU library", but 175 of
  those 210 items are non-React, so `vgpu` is not a second axis — it overlaps every
  framework. A substring match is worse still: **140 item names contain "react"**,
  because `preact` does. The only trustworthy shape is the multiplicative one
  (35 families × 6 frameworks × 2 variants) plus a per-slice dependency mix, because
  it has no denominator to get wrong. The figure that decides an install is React's
  own **29 items with no GPU dependency**, not the catalogue total.
- A registry item is copied source, not a link. It lands in the repo's dependency
  tree and its supply chain, so the licence and the diff come before the thumbnail.
- A third-party skill whose core instruction depends on a service this profile
  cannot reach is not usable at all, however good the prose is. Check the external
  dependency before the writing.
- Motion without a `prefers-reduced-motion` path is a journey defect, not a taste
  disagreement, and an evaluator will not catch it for you.

## Verification

This skill is complete when every cited figure was fetched in this session rather
than recalled, and the following re-probe set returns the same numbers: both
registry endpoints HTTP 200 at the style-scoped shadcn path and the canvasui `/r/`
path; the canvasui item count and the 35 × 6 × 2 family/framework/variant structure
holding; each npm version paired with its real publish date; each licence claim
resolved from the registry or the GitHub API. A figure that cannot be re-fetched
gets deleted from the table, not softened. When any entry is used to justify an
install, the PR or review records the version, publish date, and licence that
justified it.

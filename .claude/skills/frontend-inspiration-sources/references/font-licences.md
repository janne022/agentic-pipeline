# Font licences: detail

Read this when choosing, adding or auditing a font family. The short rule is in
`SKILL.md`, section "Font sources and licences".

## What was verified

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

## What follows for this repository, which is public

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

## Re-verification

```bash
# font licence: the page is JavaScript-rendered, so use a browser, not curl.
# Open https://www.fontshare.com/licenses/itf-ffl and re-read section 02 and the
# version line (expect "Version 2.0 - 17 Aug 2026"); if the text differs, fix
# this file and the short section in SKILL.md.
```

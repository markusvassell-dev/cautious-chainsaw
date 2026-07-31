# Branding

The dashboard uses the Element Accounting brand. Everything lives in two files:

| What | Where |
|---|---|
| Colours, typography, component styling | `frontend/src/theme.ts` |
| The logo (mark + wordmark) | `frontend/src/components/Logo.tsx` |
| Standalone asset and favicon | `frontend/public/logo.svg` |

## The palette

From the firm's palette export (`Palette.pdf`):

| Name | Hex | Used for |
|---|---|---|
| Corduroy | `#5D7164` | Primary. Buttons, links, the logo, success. |
| Beryl Green | `#DBE1BC` | The selected row in the sidebar; highlight bands. |
| Zorba | `#A4998D` | Borders, chips, the "ACCOUNTING" wordmark. |
| Silk | `#BCB2AA` | Lighter borders and dividers. |
| Japonica | `#C87A56` | The accent — warnings and secondary actions. |

## Two decisions worth knowing about

**Not every brand colour can carry text.** Measured against white:

| Colour | Contrast | Verdict |
|---|---|---|
| Corduroy `#5D7164` | 5.23:1 | Passes AA. Safe as ink and as a button fill. |
| Japonica `#C87A56` | 3.29:1 | **Fails AA** for normal text, as ink *or* as a fill. |
| Zorba `#A4998D` | 2.79:1 | Decorative only. |
| Beryl `#DBE1BC` | 1.35:1 | A background tint, nothing more. |

So Japonica appears as an accent that is not load-bearing, and a darkened
`#A85B36` (4.98:1) is used wherever text actually sits on the accent. The same
applies to `info`, which is a darkened Zorba `#7A7065` rather than MUI's blue —
blue was the one colour on screen belonging to no part of the palette.

**Error red is deliberately not replaced.** The palette has no colour that reads
as "stop", and "Pause everything" and a failed upload have to look like what they
are. Brand consistency is not worth a reviewer missing a failure on a screen that
approves financial work.

## Replacing the logo with the official artwork

The mark in `Logo.tsx` and `public/logo.svg` is a **recreation**, rebuilt from the
supplied logo image using the exact palette hexes — elementaccounting.ca blocks
automated requests, so the official file could not be fetched. The colours and
proportions are right; the curves are not the designer's.

To swap in the real thing:

1. Replace `frontend/public/logo.svg` with the official SVG. That fixes the
   favicon and the standalone asset immediately.
2. In `Logo.tsx`, either paste the official path data over the shapes in
   `LogoMark`, or replace the whole `<Box component="svg">` with
   `<img src="/logo.svg" alt="Element Accounting" />`.

Nothing else changes — every screen imports the logo from that one file.

The wordmark is HTML text rather than SVG paths, so it inherits the app's font
and is readable by a screen reader. If the official wordmark uses a specific
typeface, add the webfont and set it on the two `Typography` elements in `Logo`.
No webfont is currently fetched: the dashboard should not need a third-party CDN
to be reachable in order to render legibly.

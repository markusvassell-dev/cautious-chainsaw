/**
 * The Element Accounting logo.
 *
 * **This is a recreation, not the official artwork.** elementaccounting.ca blocks
 * automated requests, so the mark below was rebuilt from the supplied logo image
 * using the exact palette hexes. It is faithful — circular rule, layered peaks,
 * the same five colours — but the curves are mine, not the designer's.
 *
 * To use the real thing: drop the official file at `public/logo.svg` and point
 * `LogoMark` at it with an `<img>`, or paste its path data over the shapes here.
 * Nothing else in the app needs to change; every screen imports from this file.
 *
 * The mark is SVG rather than a raster asset so it stays sharp on the sidebar at
 * 32px and on the login card at 72px, and the wordmark is real text rather than
 * paths so it inherits the page's font and can be read by a screen reader.
 */

import { Box, Stack, Typography } from '@mui/material';

import { BRAND } from '../theme';

/** The circular mountain mark on its own. */
export function LogoMark({ size = 40, title }: { size?: number; title?: string }) {
  return (
    <Box
      component="svg"
      viewBox="0 0 512 512"
      sx={{ width: size, height: size, display: 'block', flexShrink: 0 }}
      role={title ? 'img' : 'presentation'}
      aria-label={title}
      aria-hidden={title ? undefined : true}
      focusable="false"
    >
      {title && <title>{title}</title>}
      <defs>
        {/* The clip radius is a little larger than the ring's inner edge (228 − 13
            = 215). Matching it exactly leaves a hairline of white between the
            scene and the ring at the bottom, which is visible at 40px. */}
        <clipPath id="element-logo-ring">
          <circle cx="256" cy="256" r="217" />
        </clipPath>
      </defs>

      <g clipPath="url(#element-logo-ring)">
        {/* The sunlit face, showing as a pale ridge to the right of the summit. */}
        <path d="M212 168 L474 473 L286 473 Z" fill={BRAND.beryl} />

        {/* A lower peak in warm grey, off to the right. */}
        <path d="M338 268 L515 473 L214 473 Z" fill={BRAND.zorba} />

        {/* The main peak. Its apex sits about a third of the way down, which is
            what keeps the open space above it that the mark depends on. */}
        <path d="M203 162 L366 473 L44 473 Z" fill={BRAND.corduroy} />

        {/* Foothills, layered across the lower left and drawn over the peaks
            rather than behind them — in the original they cross in front. */}
        <path d="M-5 473 L-5 402 C 92 380, 205 420, 300 473 Z" fill={BRAND.zorba} />
        <path d="M-5 473 L-5 432 C 88 412, 196 440, 268 473 Z" fill={BRAND.beryl} />
        <path d="M-5 473 L-5 456 C 74 444, 158 456, 214 473 Z" fill={BRAND.silk} />
      </g>

      {/* The ring itself, drawn last so it sits cleanly over the clipped scene. */}
      <circle
        cx="256"
        cy="256"
        r="228"
        fill="none"
        stroke={BRAND.corduroy}
        strokeWidth="26"
      />
    </Box>
  );
}

/**
 * The full lockup: mark plus wordmark.
 *
 * `compact` drops the "ACCOUNTING" line, for the app bar where vertical space is
 * tight and the word would shrink below legibility.
 */
export default function Logo({
  size = 40,
  compact = false,
}: {
  size?: number;
  compact?: boolean;
}) {
  return (
    <Stack direction="row" alignItems="center" spacing={1.25}>
      <LogoMark size={size} title="Element Accounting" />
      <Box>
        <Typography
          component="span"
          sx={{
            display: 'block',
            fontSize: size * 0.62,
            lineHeight: 1.05,
            fontWeight: 300,
            letterSpacing: '0.005em',
            color: BRAND.corduroy,
          }}
        >
          Element
        </Typography>
        {!compact && (
          <Typography
            component="span"
            sx={{
              display: 'block',
              fontSize: size * 0.235,
              lineHeight: 1.5,
              fontWeight: 400,
              // The original sets this very wide; it is the detail that makes the
              // lockup recognisable at a glance.
              letterSpacing: '0.42em',
              color: BRAND.zorba,
              // Letter-spacing adds a trailing gap that visually de-centres the
              // word against the mark above it.
              marginRight: '-0.42em',
            }}
          >
            ACCOUNTING
          </Typography>
        )}
      </Box>
    </Stack>
  );
}

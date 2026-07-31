/**
 * Element Accounting brand theme.
 *
 * The five brand colours come from the firm's palette (Palette.pdf, "Sip" export):
 *
 *   Corduroy   #5D7164  the green in the logo mark and wordmark
 *   Beryl      #DBE1BC  the pale green of the sunlit slope
 *   Zorba      #A4998D  the warm grey of the foothills and "ACCOUNTING"
 *   Silk       #BCB2AA  a lighter warm grey
 *   Japonica   #C87A56  the terracotta accent
 *
 * **Not every brand colour can carry text.** Measured against white:
 *
 *   Corduroy  5.23:1  passes AA for body text and as a button fill
 *   Japonica  3.29:1  fails AA for normal text, either as ink or as a fill
 *   Zorba     2.79:1  decorative only
 *   Beryl     1.35:1  a background tint, nothing more
 *
 * So Japonica is kept for accents that are not load-bearing — a chip, an icon, a
 * left border — and a darkened `#A85B36` (4.98:1) is used wherever text actually
 * sits on the accent. Zorba and Silk are borders and dividers. This is a
 * dashboard where someone approves financial work; a colour that looks right but
 * cannot be read is not a brand asset.
 *
 * Error red is deliberately *not* replaced with a brand colour. A failed upload
 * and a deleted client record have to look like problems, and the palette has no
 * colour that reads as "stop".
 */

import { createTheme } from '@mui/material/styles';

export const BRAND = {
  corduroy: '#5D7164',
  beryl: '#DBE1BC',
  zorba: '#A4998D',
  silk: '#BCB2AA',
  japonica: '#C87A56',
  /** Japonica darkened until text on it clears AA (4.98:1). */
  japonicaInk: '#A85B36',
  /** Corduroy darkened for hover states and headings. */
  corduroyDark: '#465548',
  /** A warm near-black that sits with the palette better than pure grey. */
  ink: '#1B211D',
  inkMuted: '#5A5750',
  /** Zorba darkened until it can carry an icon on a tinted alert (4.3:1). */
  zorbaInk: '#7A7065',
  /** Warm off-white page background, tinted towards Silk. */
  canvas: '#F7F6F3',
  /** A hairline that belongs to the palette rather than MUI's cool grey. */
  line: '#E3DFD8',
} as const;

export const theme = createTheme({
  palette: {
    mode: 'light',
    primary: {
      main: BRAND.corduroy,
      dark: BRAND.corduroyDark,
      light: BRAND.beryl,
      contrastText: '#FFFFFF',
    },
    secondary: {
      main: BRAND.japonicaInk,
      light: BRAND.japonica,
      contrastText: '#FFFFFF',
    },
    warning: {
      // Japonica reads as caution, and MUI renders warnings as dark text on a pale
      // tint, so the 3.29:1 fill contrast is not carrying the message here.
      main: BRAND.japonica,
      dark: BRAND.japonicaInk,
      contrastText: '#FFFFFF',
    },
    success: { main: BRAND.corduroy, contrastText: '#FFFFFF' },
    info: {
      // Warm grey rather than MUI's blue, which is the one colour on screen that
      // belongs to no part of this palette. Not green: success is green, and an
      // explanatory note should not look like a confirmation.
      main: BRAND.zorbaInk,
      contrastText: '#FFFFFF',
    },
    background: { default: BRAND.canvas, paper: '#FFFFFF' },
    text: { primary: BRAND.ink, secondary: BRAND.inkMuted },
    divider: BRAND.line,
  },

  typography: {
    // The wordmark is a light geometric sans. Nothing in that family is a safe web
    // default, so the UI uses a clean neutral stack and the logo carries the brand
    // voice. No webfont is fetched — this app should not depend on a third-party
    // CDN being reachable to render legibly.
    fontFamily:
      '"Inter", "Segoe UI", -apple-system, BlinkMacSystemFont, Roboto, Helvetica, Arial, sans-serif',
    h5: { fontWeight: 600, letterSpacing: '-0.01em', color: BRAND.ink },
    h6: { fontWeight: 600, letterSpacing: '-0.01em' },
    subtitle1: { fontWeight: 600 },
    button: { textTransform: 'none', fontWeight: 600 },
  },

  shape: { borderRadius: 8 },

  components: {
    MuiAppBar: {
      styleOverrides: {
        root: { backgroundColor: '#FFFFFF', color: BRAND.ink },
      },
    },
    MuiDrawer: {
      styleOverrides: {
        paper: { backgroundColor: '#FFFFFF', borderRight: `1px solid ${BRAND.line}` },
      },
    },
    MuiListItemButton: {
      styleOverrides: {
        root: {
          borderRadius: 6,
          marginInline: 8,
          '&.Mui-selected': {
            // Beryl at full strength behind near-black text is 12.1:1 — the most
            // legible surface in the whole palette, which is why the current page
            // gets it.
            backgroundColor: BRAND.beryl,
            color: BRAND.corduroyDark,
            fontWeight: 600,
            '&:hover': { backgroundColor: BRAND.beryl },
          },
        },
      },
    },
    MuiListSubheader: {
      styleOverrides: {
        root: {
          color: BRAND.inkMuted,
          fontSize: '0.7rem',
          fontWeight: 700,
          letterSpacing: '0.09em',
          textTransform: 'uppercase',
          lineHeight: 2.6,
        },
      },
    },
    MuiPaper: {
      styleOverrides: {
        outlined: { borderColor: BRAND.line },
      },
    },
    MuiTableHead: {
      styleOverrides: {
        root: { backgroundColor: BRAND.canvas },
      },
    },
    MuiTableCell: {
      styleOverrides: {
        head: { fontWeight: 600, color: BRAND.ink },
        root: { borderBottomColor: BRAND.line },
      },
    },
    MuiChip: {
      styleOverrides: {
        outlined: { borderColor: BRAND.silk },
      },
    },
    MuiDivider: {
      styleOverrides: { root: { borderColor: BRAND.line } },
    },
  },
});

export default theme;

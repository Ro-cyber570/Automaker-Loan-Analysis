# FilingSignal Design System (MASTER)

Generated via `ui-ux-pro-max` (`--design-system`, `--stack nextjs`) and tailored for an institutional financial research terminal.

## Aesthetic & Hierarchy
- **Style**: Dark Mode (OLED) institutional financial terminal — moderate-to-high information density, minimal animation, strong visual hierarchy, progressive disclosure.
- **Typography**: `Fira Sans` (UI/headings) + `Fira Code` (tabular numeric figures, CIKs, accessions, ratios, deltas) with `font-variant-numeric: tabular-nums`.
- **Accessibility**: `>= 4.5:1` text contrast, visible `:focus-visible` outlines, keyboard-operable controls, `prefers-reduced-motion` respected, responsive across `375px`, `768px`, `1024px`, `1440px`.

## Color Tokens
- `--color-background`: `#020617` (deep slate canvas)
- `--color-card`: `#0E1223` (elevated panel surface)
- `--color-muted`: `#1A1E2F` (secondary/hover surface)
- `--color-border`: `#334155` (hairline 1px structural borders)
- `--color-foreground`: `#F8FAFC` (primary text)
- `--color-muted-foreground`: `#94A3B8` (secondary labels/metadata)
- `--color-primary`: `#0F172A` / `--color-accent`: `#22C55E` (positive / verified)
- `--color-destructive`: `#EF4444` (negative / shortfall / rejected)
- `--color-warning`: `#F59E0B` (review / partial / pending)

## Layout & Interaction Rules
1. **Overview**: Compact KPI strip, focused trend chart (manageable default series count), scannable review-signal rows (`Company | Metric | Numeric Delta | Period | Status`), and expandable secondary filters.
2. **Company Explorer (500-company scale)**: Fast searchable ticker/name, sector filter, sorting, and server-side pagination; fetch full historical series only for selected companies; never compute universe-wide ranks from a paginated slice.
3. **Investigation Center**: Company-centric list, compact status summary (`Verified`, `Confirmed`, `Partial`, `Insufficient`, `Rejected`, `Pending`), collapsed quarterly rows expanding only on selection, concise 1–2 sentence conclusion + arithmetic breakdown + cited SEC evidence only, and single global daily-processing notice.
4. **Anti-Patterns to Avoid**: Excess prose, repeated subtitles/instructions, unstyled raw XBRL concept dumps, slow animations, unpaginated 10,000-row payloads.

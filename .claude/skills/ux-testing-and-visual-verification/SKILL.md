---
name: ux-testing-and-visual-verification
description: Verify every UI and UX change in a real browser across viewports, states, and user flows using automated DOM checks and visual screenshot inspection.
---

# UX Testing and Visual Verification

Run this workflow whenever designing, editing, or reviewing frontend views, components, styles, or interactive prototypes. Never mark a UI or UX change done from code inspection alone.

## 1. Scope Checks to the UI Change

- **Throwaway prototypes and mockups:** Smoke-test the changed interactions in a real browser, check for console or runtime errors, and inspect one desktop screenshot and one mobile screenshot (~390px wide).
- **Production UI and UX changes:** Run the full real-browser verification loop across every affected route, viewport, theme, and interactive state.

## 2. Real-Browser Verification Matrix

Test affected routes in a real browser (such as Playwright or headless Chromium) across:

- **Viewports:** Standard desktop (e.g. `1280x800`) and narrow mobile (e.g. `390x844`), plus any custom breakpoints the component targets.
- **Themes and preferences:** Every supported color scheme (such as Light and Dark) and reduced-motion mode if animations were added or changed.
- **UI states:** Populated state, empty state, loading state, error state, and edge-case content (long titles, narrow columns, many items).

## 3. Automated DOM and Runtime Invariants

Assert these programmatically on every checked route and viewport:

- **Clean browser runtime:** Zero console errors, zero uncaught page errors, and zero broken assets or unexpected 4xx/5xx responses triggered by the UI.
- **Zero unintended horizontal overflow:** Verify `document.documentElement.scrollWidth <= window.innerWidth` on every viewport. Keep wide tables or code blocks inside their own scrollable wrappers.
- **Scroll and layout stability:** Record `window.scrollY` (and any inner container scroll position) before and after clicking filters, tabs, toggles, accordions, or list items. Interactions must not jump the viewport or shift neighboring controls unexpectedly.
- **Mobile touch targets:** Verify primary buttons, links, and list rows meet comfortable touch-target sizes (~44px minimum height) on mobile viewports.
- **Keyboard and focus behavior:** Tab through changed forms, menus, and dialogs. Confirm focus order matches visual order, focus indicators stay visible without being clipped by overflow containers, and `Esc` closes open modals or popovers cleanly.

## 4. End-to-End UX Interaction Checks

Exercise the interface the way a real user will:

- Walk through the primary user flow end to end (open view, filter or search, fill and submit forms, trigger validation errors, save, reload to confirm UI state).
- Test boundary interactions on overlays: opening, interacting inside, resizing the viewport while open, and closing via button, backdrop click, and `Esc`.
- Verify dynamic controls (dependent dropdowns, inline editors, pagination, live updates) update in place without breaking layout or losing user input.

## 5. Visual Screenshot Inspection

Capture and inspect screenshots for every affected route, viewport, and theme. Check specifically for:

- **Clipping and truncation:** Text colliding with icons, dropdown arrows, borders, or container edges; clipped charts, labels, or shadows.
- **Alignment and spacing rhythm:** Misaligned headers, form labels, buttons, or multi-column rows; inconsistent gaps or cramped padding.
- **Readability and contrast:** Low-contrast text, badges, placeholders, disabled states, or borders in every supported theme.
- **Visual hierarchy and crowding:** Overlapping elements, awkward wrapping on mobile, or dense controls that should stack or open in a dialog.

## 6. Iterate Until Clean and Report Evidence

- If any automated invariant or screenshot check fails, fix the root cause and re-verify the affected routes and viewports until clean.
- Summarize what you visually and interactively verified: routes, viewports, themes, states, and user flows checked, plus anything you could not verify in the browser.

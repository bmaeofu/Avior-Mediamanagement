import { onBeforeUnmount, onMounted } from "vue";

const OPEN = "v-overlay--active";
const FOCUSABLE = "button, a[href], input, select, textarea, [tabindex]";

/**
 * Returns the focus to the control that opened a dialog once it closes. Most
 * dialogs open from code, not from a Vuetify activator, so Vuetify cannot do it.
 * Covers every dialog, including one opened from a menu or another dialog.
 */
export function useDialogFocusReturn(): void {
  // The overlay is stored with the control: a clicked button may already be
  // detached from its dialog when the dialog closes.
  const trail: { control: HTMLElement; overlay: Element | null }[] = [];

  function remember(event: Event): void {
    const target = event.target instanceof Element ? event.target : null;
    // Safari does not focus a clicked button, so clicks count as well.
    const control = target?.closest<HTMLElement>(FOCUSABLE);
    if (!control || trail.at(-1)?.control === control) return;
    trail.push({ control, overlay: control.closest(".v-overlay") });
    if (trail.length > 20) trail.shift();
  }

  function restore(closed: Element): void {
    const focused = document.activeElement;
    if (focused && focused !== document.body && !closed.contains(focused)) return;
    // Controls inside closed dialogs and menus are gone; skip back past them.
    const opener = trail.findLast(
      ({ overlay }) => !overlay || (overlay !== closed && overlay.classList.contains(OPEN)),
    );
    opener?.control.focus({ preventScroll: true });
  }

  const observer = new MutationObserver((changes) => {
    for (const { target, oldValue } of changes) {
      const overlay = target as Element;
      if (!overlay.classList.contains("v-dialog") || overlay.classList.contains(OPEN)) continue;
      if (oldValue?.split(/\s+/).includes(OPEN)) restore(overlay);
    }
  });

  onMounted(() => {
    document.addEventListener("focusin", remember);
    document.addEventListener("click", remember, true);
    observer.observe(document.body, {
      subtree: true,
      attributeFilter: ["class"],
      attributeOldValue: true,
    });
  });
  onBeforeUnmount(() => {
    document.removeEventListener("focusin", remember);
    document.removeEventListener("click", remember, true);
    observer.disconnect();
  });
}

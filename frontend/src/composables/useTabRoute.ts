import { nextTick, onBeforeUnmount, onMounted, watch, type ComputedRef, type Ref } from "vue";
import { NAV_TABS, type NavTab } from "./useCoreData";

/** The tab named by a location hash such as `#timers`, or null. */
export function tabFromHash(hash: string): string | null {
  const value = hash.replace(/^#/, "");
  return NAV_TABS.some((tab) => tab.value === value) ? value : null;
}

/**
 * Keeps the active tab in the address (`#timers`), so a reload stays on the tab
 * and the browser's Back button returns to the previous one.
 */
export function useTabRoute(deps: {
  activeTab: Ref<string>;
  visibleTabs: ComputedRef<readonly NavTab[]>;
  session: Ref<unknown>;
}) {
  const { activeTab, visibleTabs, session } = deps;
  let started = false;

  function write(method: "pushState" | "replaceState", tab: string | null): void {
    // A consumed `?goto=` link must not win over the tab on the next reload.
    const search = window.location.search.includes("goto=") ? "" : window.location.search;
    window.history[method](null, "", `${window.location.pathname}${search}${tab ? `#${tab}` : ""}`);
  }

  function allowedTab(): string | null {
    const wanted = tabFromHash(window.location.hash);
    return wanted && visibleTabs.value.some((tab) => tab.value === wanted) ? wanted : null;
  }

  /** Opens the tab from the address once the cached state is in place. */
  function start(): void {
    const wanted = allowedTab();
    if (wanted) activeTab.value = wanted;
    write("replaceState", activeTab.value);
    started = true;
  }

  watch(activeTab, async () => {
    if (!started) return;
    // The unsaved-configuration guard may put the tab back in the same tick.
    await nextTick();
    if (!started || tabFromHash(window.location.hash) === activeTab.value) return;
    write("pushState", activeTab.value);
    window.scrollTo(0, 0);
  });

  watch(session, (value) => {
    if (value) return;
    started = false;
    // Signing out returns to the overview; an expired session keeps its tab.
    setTimeout(() => {
      if (!session.value && activeTab.value === "overview") write("replaceState", null);
    });
  });

  async function onPopState(): Promise<void> {
    if (!started) return;
    const wanted = allowedTab();
    if (wanted) activeTab.value = wanted;
    await nextTick();
    if (tabFromHash(window.location.hash) !== activeTab.value) write("pushState", activeTab.value);
  }

  onMounted(() => window.addEventListener("popstate", onPopState));
  onBeforeUnmount(() => window.removeEventListener("popstate", onPopState));

  return { start };
}

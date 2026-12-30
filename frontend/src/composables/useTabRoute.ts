import { nextTick, onBeforeUnmount, onMounted, watch, type ComputedRef, type Ref } from "vue";
import { NAV_TABS, type NavTab } from "./useCoreData";

/** The sub-tabs of one tab; the first value is the default and stays out of the address. */
export interface TabSection {
  current: Ref<string>;
  values: readonly string[];
}

/** The tab named by a location hash such as `#timers` or `#timers/caps`, or null. */
export function tabFromHash(hash: string): string | null {
  const value = hash.replace(/^#/, "").split("/")[0];
  return NAV_TABS.some((tab) => tab.value === value) ? value : null;
}

/** The sub-tab named by a hash such as `#timers/caps`; the default if it names none. */
export function sectionFromHash(hash: string, values: readonly string[]): string {
  const value = hash.split("/")[1];
  return value && values.includes(value) ? value : values[0];
}

/**
 * Keeps the active tab and its sub-tab in the address (`#timers/caps`), so a
 * reload stays there. The browser's Back button returns to the previous tab;
 * changing only the sub-tab adds no history entry.
 */
export function useTabRoute(deps: {
  activeTab: Ref<string>;
  visibleTabs: ComputedRef<readonly NavTab[]>;
  session: Ref<unknown>;
  sections: Record<string, TabSection>;
}) {
  const { activeTab, visibleTabs, session, sections } = deps;
  let started = false;

  function write(method: "pushState" | "replaceState", tab: string | null): void {
    // A consumed `?goto=` link must not win over the tab on the next reload.
    const search = window.location.search.includes("goto=") ? "" : window.location.search;
    const section = tab ? sections[tab] : undefined;
    const suffix =
      section && section.current.value !== section.values[0] ? `/${section.current.value}` : "";
    window.history[method](null, "", `${window.location.pathname}${search}${tab ? `#${tab}${suffix}` : ""}`);
  }

  function allowedTab(): string | null {
    const wanted = tabFromHash(window.location.hash);
    return wanted && visibleTabs.value.some((tab) => tab.value === wanted) ? wanted : null;
  }

  /** Opens the tab and sub-tab the address names, if the role may open the tab. */
  function openFromAddress(): void {
    const wanted = allowedTab();
    if (!wanted) return;
    const section = sections[wanted];
    if (section) section.current.value = sectionFromHash(window.location.hash, section.values);
    activeTab.value = wanted;
  }

  /** Opens the tab from the address once the cached state is in place. */
  function start(): void {
    openFromAddress();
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

  watch(
    Object.values(sections).map((section) => section.current),
    () => {
      // Together with a tab change, the watcher above writes both.
      if (!started || tabFromHash(window.location.hash) !== activeTab.value) return;
      write("replaceState", activeTab.value);
    },
  );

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
    openFromAddress();
    await nextTick();
    if (tabFromHash(window.location.hash) !== activeTab.value) write("pushState", activeTab.value);
  }

  onMounted(() => window.addEventListener("popstate", onPopState));
  onBeforeUnmount(() => window.removeEventListener("popstate", onPopState));

  return { start };
}

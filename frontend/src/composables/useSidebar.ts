import { onBeforeUnmount, onMounted, ref } from "vue";

const STORAGE_KEY = "avior-sidebar";
/** Below this width the sidebar is a drawer instead of a column. */
const DRAWER_QUERY = "(max-width: 900px)";

function storedCollapsed(): boolean {
  try {
    return localStorage.getItem(STORAGE_KEY) === "collapsed";
  } catch {
    return false;
  }
}

const collapsed = ref(storedCollapsed());
const drawerOpen = ref(false);
const isDrawer = ref(typeof window !== "undefined" && Boolean(window.matchMedia?.(DRAWER_QUERY).matches));

function toggleSidebar(): void {
  if (isDrawer.value) {
    drawerOpen.value = !drawerOpen.value;
    return;
  }
  collapsed.value = !collapsed.value;
  try {
    localStorage.setItem(STORAGE_KEY, collapsed.value ? "collapsed" : "open");
  } catch {
    // The choice then lasts for this visit only.
  }
}

/** The sidebar state shared by the menu button in the header and the sidebar. */
export function useSidebar() {
  return { collapsed, drawerOpen, isDrawer, toggleSidebar };
}

/** Follows the window width; call once, from the sidebar itself. */
export function useSidebarBreakpoint(): void {
  const query = window.matchMedia(DRAWER_QUERY);
  const update = (): void => {
    isDrawer.value = query.matches;
    drawerOpen.value = false;
  };
  onMounted(() => {
    update();
    query.addEventListener("change", update);
  });
  onBeforeUnmount(() => query.removeEventListener("change", update));
}

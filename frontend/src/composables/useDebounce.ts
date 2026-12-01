import { onScopeDispose, ref, watch, type Ref, type WatchSource } from "vue";

/**
 * Mirrors `source` into a ref that updates only after `delayMs` of quiet.
 * Automatically clears any pending timer when the enclosing effect scope ends.
 */
export function useDebouncedRef<T>(source: WatchSource<T>, delayMs = 180): Ref<T> {
  const initial = typeof source === "function" ? (source as () => T)() : (source as Ref<T>).value;
  const debounced = ref(initial) as Ref<T>;
  let timer: ReturnType<typeof setTimeout> | null = null;

  watch(source, (next) => {
    if (timer !== null) clearTimeout(timer);
    if (delayMs <= 0) {
      debounced.value = next;
      return;
    }
    timer = setTimeout(() => {
      timer = null;
      debounced.value = next;
    }, delayMs);
  });

  onScopeDispose(() => {
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
  });

  return debounced;
}

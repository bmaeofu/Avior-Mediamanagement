import { computed, ref } from "vue";
import { t } from "../i18n";

export interface AppNotice {
  open: boolean;
  message: string;
  color: "success" | "error" | "warning" | "info";
  timeout: number;
}

export interface ConfirmOptions {
  title: string;
  message: string;
  confirmLabel?: string;
  cancelLabel?: string;
  color?: string;
  persistent?: boolean;
}

export interface ConfirmState {
  open: boolean;
  title: string;
  message: string;
  confirmLabel: string;
  cancelLabel: string;
  color: string;
  persistent: boolean;
  loading: boolean;
}

/**
 * Centralized snackbar notifications, per-area API error map, and a single
 * reusable ConfirmDialog state replacing the 7 duplicated dialogs in App.vue.
 */
export function useAppNotifications() {
  const notice = ref<AppNotice>({
    open: false,
    message: "",
    color: "success",
    timeout: 4500,
  });

  // Backwards-compatible aliases matching App.vue's snackbar bindings
  const actionSnackbar = computed({
    get: () => notice.value.open,
    set: (value: boolean) => {
      notice.value = { ...notice.value, open: value };
    },
  });
  const actionMessage = computed(() => notice.value.message);
  const actionError = computed(() => notice.value.color === "error");

  function showNotice(
    message: string,
    color: "success" | "error" | "warning" | "info" = "success",
    timeout = 4500,
  ): void {
    notice.value = { open: true, message, color, timeout };
  }

  function confirmAction(message: string, failed = false): void {
    showNotice(message, failed ? "error" : "success");
  }

  function dismissNotice(): void {
    notice.value = { ...notice.value, open: false };
  }

  // Per-area API error map
  const apiErrors = ref<Record<string, string>>({});

  const problemList = computed(() =>
    Object.entries(apiErrors.value).map(([area, message]) => ({ area, message })),
  );

  function setError(area: string, message: string): void {
    if (apiErrors.value[area] === message) return;
    apiErrors.value = { ...apiErrors.value, [area]: message };
  }

  function clearError(area: string): void {
    if (!(area in apiErrors.value)) return;
    const next = { ...apiErrors.value };
    delete next[area];
    apiErrors.value = next;
  }

  function clearAllErrors(): void {
    if (!Object.keys(apiErrors.value).length) return;
    apiErrors.value = {};
  }

  // Shared ConfirmDialog state
  const confirmState = ref<ConfirmState>({
    open: false,
    title: "",
    message: "",
    confirmLabel: "Confirm",
    cancelLabel: "Cancel",
    color: "primary",
    persistent: false,
    loading: false,
  });

  let pendingResolve: ((accepted: boolean) => void) | null = null;

  function askConfirm(options: ConfirmOptions): Promise<boolean> {
    if (pendingResolve) {
      pendingResolve(false);
      pendingResolve = null;
    }
    confirmState.value = {
      open: true,
      title: options.title,
      message: options.message,
      confirmLabel: options.confirmLabel ?? t("Confirm"),
      cancelLabel: options.cancelLabel ?? t("Cancel"),
      color: options.color ?? "primary",
      persistent: options.persistent ?? false,
      loading: false,
    };
    return new Promise<boolean>((resolve) => {
      pendingResolve = resolve;
    });
  }

  function confirmAccept(): void {
    confirmState.value = { ...confirmState.value, open: false, loading: false };
    const resolve = pendingResolve;
    pendingResolve = null;
    resolve?.(true);
  }

  function confirmCancel(): void {
    confirmState.value = { ...confirmState.value, open: false, loading: false };
    const resolve = pendingResolve;
    pendingResolve = null;
    resolve?.(false);
  }

  return {
    notice,
    showNotice,
    dismissNotice,
    confirmAction,
    actionSnackbar,
    actionMessage,
    actionError,
    apiErrors,
    problemList,
    setError,
    clearError,
    clearAllErrors,
    confirmState,
    askConfirm,
    confirmAccept,
    confirmCancel,
  };
}

export type AppNotifications = ReturnType<typeof useAppNotifications>;

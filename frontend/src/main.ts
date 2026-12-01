import { createApp } from "vue";
import { createVuetify } from "vuetify";
import { de, en } from "vuetify/locale";
import { locale as uiLocale } from "./i18n";
import "@mdi/font/css/materialdesignicons.css";
import "vuetify/styles";
import "./styles/tokens.css";
import "./styles/app.css";
import "./styles/tables.css";
import App from "./App.vue";

const initialTheme =
  typeof document !== "undefined" && document.documentElement.dataset.theme === "dark"
    ? "aviorDark"
    : "aviorLight";

const vuetify = createVuetify({
  locale: {
    locale: uiLocale.value,
    fallback: "en",
    messages: { de, en },
  },
  theme: {
    defaultTheme: initialTheme,
    themes: {
      aviorLight: {
        dark: false,
        colors: {
          background: "#fafafa",
          surface: "#ffffff",
          "surface-variant": "#f4f4f6",
          "on-background": "#111827",
          "on-surface": "#111827",
          primary: "#007aff",
          secondary: "#4b5563",
          info: "#007aff",
          success: "#1e8e3e",
          warning: "#b25c00",
          error: "#d70015",
        },
      },
      aviorDark: {
        dark: true,
        colors: {
          background: "#121417",
          surface: "#1d2127",
          "surface-variant": "#252a32",
          "on-background": "#f1f5f9",
          "on-surface": "#f1f5f9",
          primary: "#8ab4f8",
          secondary: "#b0bccb",
          info: "#8ab4f8",
          success: "#81c995",
          warning: "#f5c27b",
          error: "#f28b82",
        },
      },
    },
  },
  defaults: {
    VBtn: {
      rounded: "pill",
      variant: "tonal",
    },
    VCard: {
      rounded: "lg",
      elevation: 0,
    },
    VChip: {
      rounded: "pill",
      density: "comfortable",
    },
    VTextField: {
      variant: "outlined",
      density: "compact",
      color: "primary",
    },
    VSelect: {
      variant: "outlined",
      density: "compact",
      color: "primary",
    },
    VCombobox: {
      variant: "outlined",
      density: "compact",
      color: "primary",
    },
    VAutocomplete: {
      variant: "outlined",
      density: "compact",
      color: "primary",
    },
    VTextarea: {
      variant: "outlined",
      density: "compact",
      color: "primary",
    },
    VAlert: {
      variant: "tonal",
      density: "comfortable",
      rounded: "lg",
    },
    VBtnToggle: {
      rounded: "pill",
      density: "compact",
      variant: "outlined",
    },
    VDialog: {
      scrollable: true,
    },
    VTooltip: {
      openDelay: 250,
    },
  },
});

const app = createApp(App);
// A failed render must not stay invisible: log it with the phase Vue reports.
app.config.errorHandler = (error, _instance, info) => {
  console.error("[vue]", info, error);
};
app.use(vuetify).mount("#app");

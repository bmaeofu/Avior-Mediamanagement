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
          background: "#eef2f6",
          surface: "#ffffff",
          "surface-variant": "#e6ebf2",
          "on-background": "#0f172a",
          "on-surface": "#0f172a",
          primary: "#005fcc",
          secondary: "#334155",
          info: "#005fcc",
          success: "#137333",
          warning: "#9a4d00",
          error: "#b91c1c",
        },
      },
      aviorDark: {
        dark: true,
        colors: {
          background: "#0f1216",
          surface: "#1a1f27",
          "surface-variant": "#232a35",
          "on-background": "#f8fafc",
          "on-surface": "#f8fafc",
          primary: "#60a5fa",
          secondary: "#b4c0d0",
          info: "#60a5fa",
          success: "#4ade80",
          warning: "#fbbf24",
          error: "#f87171",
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

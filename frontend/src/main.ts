import { createApp } from "vue";
import { createVuetify } from "vuetify";
import { de, en } from "vuetify/locale";
import { locale as uiLocale } from "./i18n";
import "@mdi/font/css/materialdesignicons.css";
import "vuetify/styles";
import App from "./App.vue";

const vuetify = createVuetify({
  locale: {
    locale: uiLocale.value,
    fallback: "en",
    messages: { de, en },
  },
  theme: {
    defaultTheme: "timerLight",
    themes: {
      timerLight: {
        dark: false,
        colors: {
          background: "#f3f6f3",
          surface: "#ffffff",
          primary: "#176b58",
          secondary: "#44746c",
          info: "#356b8c",
          success: "#217a51",
          warning: "#9a5b12",
          error: "#b42318",
        },
      },
    },
  },
  defaults: {
    VBtn: { rounded: "lg" },
    VCard: { rounded: "xl", elevation: 0 },
    VTextField: { variant: "outlined", density: "comfortable" },
    VSelect: { variant: "outlined", density: "comfortable" },
  },
});

const app = createApp(App);
// A failed render must not stay invisible: log it with the phase Vue reports.
app.config.errorHandler = (error, _instance, info) => {
  console.error("[vue]", info, error);
};
app.use(vuetify).mount("#app");

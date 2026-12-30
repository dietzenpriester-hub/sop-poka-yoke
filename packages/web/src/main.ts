import { createApp } from "vue";
import { createPinia } from "pinia";
import ElementPlus from "element-plus";
import "element-plus/dist/index.css";
import zhCn from "element-plus/es/locale/lang/zh-cn";

import "./styles/global.css";
import App from "./App.vue";
import router from "./router";
import { setUnauthorizedHandler } from "@/api/index";
import { useAuthStore } from "@/stores/auth";

const app = createApp(App);
const pinia = createPinia();

app.use(pinia);
app.use(router);
app.use(ElementPlus, { locale: zhCn });

setUnauthorizedHandler((seq) => {
  const auth = useAuthStore();
  if (!auth.handleUnauthorized(seq)) return;
  const current = router.currentRoute.value;
  if (current.name === "login") return;
  void router.replace({ name: "login", query: { redirect: current.fullPath } });
});

app.mount("#app");

import { createElement } from "react";
import { createRoot } from "react-dom/client";
import App from "./app";
import { observeProductTheme } from "./product-theme";

const stopTheme = observeProductTheme();
const root = createRoot(document.getElementById("root")!);
root.render(createElement(App));
if (import.meta.hot)
  import.meta.hot.dispose(() => {
    stopTheme();
    root.unmount();
  });

import { createElement } from "react";
import { createRoot } from "react-dom/client";
import App from "./app";

const root = createRoot(document.getElementById("root")!);
root.render(createElement(App));
if (import.meta.hot) import.meta.hot.dispose(() => root.unmount());

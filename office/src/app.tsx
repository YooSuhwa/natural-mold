import { lazy, Suspense } from "react";
import { IntlProvider } from "use-intl";
import Studio from "./studio";
import ko from "./messages/ko.json";
import en from "./messages/en.json";
import "./style.css";

const locale = navigator.language.startsWith("en") ? "en" : "ko";
document.documentElement.lang = locale;
const Measurement = lazy(() => import("./measurement"));
export default function App() {
  return (
    <IntlProvider locale={locale} messages={locale === "ko" ? ko : en}>
      {new URLSearchParams(location.search).has("measure") ? (
        <Suspense>
          <Measurement />
        </Suspense>
      ) : (
        <Studio />
      )}
    </IntlProvider>
  );
}

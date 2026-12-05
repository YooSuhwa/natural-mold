import { lazy, Suspense } from "react";
import { IntlProvider } from "use-intl";

import ko from "./messages/ko.json";
import en from "./messages/en.json";
import appearanceKo from "./messages/appearance-ko.json";
import appearanceEn from "./messages/appearance-en.json";
import "./style.css";

const cookie = document.cookie
  .split(";")
  .map((value) => value.trim())
  .find((value) => value.startsWith("moldy_locale="));
const locale = cookie === "moldy_locale=en" ? "en" : "ko";
const messages =
  locale === "ko"
    ? { ...ko, appearanceEditor: appearanceKo }
    : { ...en, appearanceEditor: appearanceEn };
const Studio = lazy(() => import("./studio"));
const RoomRoster = lazy(() => import("./room-roster"));
const roomId =
  /^\/office\/rooms\/([\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12})\/?$/i.exec(
    location.pathname,
  )?.[1];
document.documentElement.lang = locale;
const Measurement = lazy(() => import("./measurement"));
export default function App() {
  return (
    <IntlProvider locale={locale} messages={messages}>
      <Suspense>
        {roomId ? (
          <RoomRoster roomId={roomId} />
        ) : new URLSearchParams(location.search).has("measure") ? (
          <Measurement />
        ) : (
          <Studio />
        )}
      </Suspense>
    </IntlProvider>
  );
}

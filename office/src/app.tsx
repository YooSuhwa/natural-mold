import { lazy, Suspense } from "react";
import {
  createRootRoute,
  createRoute,
  createRouter,
  Outlet,
  RouterProvider,
} from "@tanstack/react-router";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { IntlProvider } from "use-intl";

import { OfficeAccessBoundary, OfficeNotice } from "./office-access-boundary";
import {
  directorySearch,
  OfficeDirectory,
  OfficeHome,
  OfficeRoom,
} from "./office-directory";
import ko from "./messages/ko.json";
import en from "./messages/en.json";
import appearanceKo from "./messages/appearance-ko.json";
import appearanceEn from "./messages/appearance-en.json";
import directoryKo from "./messages/directory-ko.json";
import directoryEn from "./messages/directory-en.json";
import realRoomKo from "./messages/real-room-ko.json";
import realRoomEn from "./messages/real-room-en.json";
import realRoomPeopleKo from "./messages/real-room-people-ko.json";
import realRoomPeopleEn from "./messages/real-room-people-en.json";
import collaborationKo from "./messages/collaboration-ko.json";
import collaborationEn from "./messages/collaboration-en.json";
import "./style.css";

const locale = document.cookie
  .split(";")
  .some((cookie) => cookie.trim() === "moldy_locale=en")
  ? "en"
  : "ko";
const messages =
  locale === "ko"
    ? {
        ...ko,
        appearanceEditor: appearanceKo,
        directory: directoryKo,
        realRoom: realRoomKo,
        realRoomPeople: realRoomPeopleKo,
        collaboration: collaborationKo,
      }
    : {
        ...en,
        appearanceEditor: appearanceEn,
        directory: directoryEn,
        realRoom: realRoomEn,
        realRoomPeople: realRoomPeopleEn,
        collaboration: collaborationEn,
      };
document.documentElement.lang = locale;
const Studio = lazy(() => import("./studio"));
const Measurement = lazy(() => import("./measurement"));
const client = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 0,
      gcTime: 0,
      retry: false,
      refetchOnWindowFocus: false,
    },
  },
});

const root = createRootRoute({
  component: Outlet,
  notFoundComponent: () => <OfficeNotice message="roomUnavailable" roomList />,
});
function StudioPage() {
  return new URLSearchParams(location.search).has("measure") ? (
    <Measurement />
  ) : (
    <Studio />
  );
}
const studioRoute = createRoute({
  getParentRoute: () => root,
  path: "studio",
  component: StudioPage,
});
const homeRoute = createRoute({
  getParentRoute: () => root,
  path: "/",
  component: () => {
    // Existing demo bookmarks keep their fixture, pose or renderer when the product home opens.
    const params = new URLSearchParams(location.search);
    if (
      ["measure", "render", "pose", "studioRoom"].some((key) => params.has(key))
    )
      return <StudioPage />;
    return (
      <OfficeAccessBoundary>
        {(scope) => <OfficeHome scope={scope} />}
      </OfficeAccessBoundary>
    );
  },
});
const listRoute = createRoute({
  getParentRoute: () => root,
  path: "rooms",
  validateSearch: directorySearch,
  component: () => {
    const search = listRoute.useSearch();
    return (
      <OfficeAccessBoundary>
        {(scope) => <OfficeDirectory scope={scope} search={search} />}
      </OfficeAccessBoundary>
    );
  },
});
const roomRoute = createRoute({
  getParentRoute: () => root,
  path: "rooms/$roomId",
  component: () => {
    const { roomId } = roomRoute.useParams();
    return (
      <OfficeAccessBoundary room>
        {(scope) => <OfficeRoom scope={scope} roomId={roomId} />}
      </OfficeAccessBoundary>
    );
  },
});
const router = createRouter({
  routeTree: root.addChildren([homeRoute, listRoute, roomRoute, studioRoute]),
  basepath: "/office",
  parseSearch: (search) => Object.fromEntries(new URLSearchParams(search)),
  stringifySearch: (search) => {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(search))
      if (value != null) params.set(key, String(value));
    const serialized = params.toString();
    return serialized ? "?" + serialized : "";
  },
});
declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router;
  }
}

export default function App() {
  return (
    <IntlProvider locale={locale} messages={messages}>
      <QueryClientProvider client={client}>
        <Suspense fallback={<OfficeNotice message="loading" />}>
          <RouterProvider router={router} />
        </Suspense>
      </QueryClientProvider>
    </IntlProvider>
  );
}

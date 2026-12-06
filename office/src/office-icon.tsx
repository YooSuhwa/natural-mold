const paths = {
  chat: "M20 11.5a7.5 7.5 0 0 1-7.5 7.5H5l1.45-3.1A7.5 7.5 0 1 1 20 11.5ZM9 11.5h.01m3.49 0h.01m3.49 0h.01",
  globe: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18ZM3 12h18m-9-9a15 15 0 0 1 0 18m0-18a15 15 0 0 0 0 18",
  route: "M5 18v-3a3 3 0 0 1 3-3h6a3 3 0 0 0 3-3V5m-4 4 4-4 4 4M3 18h4",
  history: "M3 12a9 9 0 1 1 2.2 5.9M3 12V6m0 6h6m3-4v4l2.5 1.5",
  up: "m6 15 6-6 6 6",
  down: "m6 9 6 6 6-6",
  send: "m3.5 4 17 8-17 8 3.4-8L3.5 4ZM7 12h13",
  close: "m6 6 12 12M18 6 6 18",
  news: "M20 20H6a2 2 0 0 1-2-2V5h13v13a2 2 0 0 0 4 0V9h-4M8 9h5m-5 4h5m-5 3h3",
  stamp: "M4 19h16v2H4zM5 16a2 2 0 0 1 2-2h3v-2.5a3.5 3.5 0 1 1 4 0V14h3a2 2 0 0 1 2 2v1H5z",
  question: "M6 19l-3 2 1-5a8 8 0 1 1 2 3Zm3-11a3 3 0 1 1 4 2.8c-.7.3-1 1.2-1 2.2m0 3h.01",
  code: "m8 6-6 6 6 6m8-12 6 6-6 6m-2-15-4 18",
} as const;

export function OfficeIcon({ name }: { name: keyof typeof paths }) {
  return <svg aria-hidden="true" viewBox="0 0 24 24" className="office-ui-icon" fill="none"
    stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round">
    <path d={paths[name]} />
  </svg>;
}

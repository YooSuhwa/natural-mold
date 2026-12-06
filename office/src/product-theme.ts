// Next's ThemeProvider saves "light", "dark", or "system" on the shared origin.
export function observeProductTheme() {
  const preference = window.matchMedia("(prefers-color-scheme: dark)");
  function apply() {
    let theme: string | null = null;
    try {
      theme = window.localStorage.getItem("theme");
    } catch {
      // System preference still works when browser storage is unavailable.
    }
    document.documentElement.classList.toggle(
      "dark",
      theme === "dark" || (theme !== "light" && preference.matches),
    );
  }
  function changed(event: StorageEvent) {
    if (event.key === null || event.key === "theme") apply();
  }
  apply();
  preference.addEventListener("change", apply);
  window.addEventListener("storage", changed);
  window.addEventListener("pageshow", apply);
  return () => {
    preference.removeEventListener("change", apply);
    window.removeEventListener("storage", changed);
    window.removeEventListener("pageshow", apply);
  };
}

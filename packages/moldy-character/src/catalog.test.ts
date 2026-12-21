import { describe, expect, it } from "vitest";
import { appearanceOptions, defaultAppearance, tints } from "./appearance";
import aliases from "../catalog/aliases.json";
import { itemsFor } from "./catalog";
import { CATALOG_ITEMS, EMPLOYEE_TINTS, ITEM_LABELS } from "./catalog.generated";

const PORTED = {
  top: ["top-clover", "top-ginkgo", "top-fern", "top-lotus-leaf", "top-maple", "top-bells", "top-sunflower", "top-tulip", "top-lavender", "top-cherries", "top-mandarin", "top-acorn", "top-peach", "top-strawberry", "top-windkey", "top-paper-crane", "top-pinwheel", "top-shell", "top-mushroom", "top-feather"],
  head: ["tassel-square"],
  face: ["halfmoon", "labshield", "lapidary", "stage-mic"],
  neck: ["library-pass", "film-camera", "field-binoculars", "postal-satchel", "watercolour-apron", "clinic-stethoscope", "pocket-watch"],
  hand: ["field-journal", "fountain-pen", "paint-palette", "pocket-cassette", "wooden-stamp", "folding-rule", "tape-cutter", "trail-map", "sealed-letter", "pocket-compass", "stage-mic", "brass-bell", "sand-timer"],
} as const;

const MADE = {
  top: [],
  head: [],
  face: [],
  neck: ["coin-pouch"],
  hand: ["chart-board", "calculator", "globe", "padlock", "smartphone", "clipboard", "desk-calendar", "megaphone", "folded-newspaper", "laptop"],
} as const;

const GENERAL = {
  top: [],
  head: ["sailor-cup", "ribbon-boater", "velvet-topper", "silk-alice", "sleeping-tassel", "field-cap", "rain-bucket", "ranger-hat", "polar-aviator", "swim-cap", "skate-helmet", "midnight-wizard", "paper-skiff", "towel-coils", "hare-bonnet", "dragon-bonnet"],
  face: ["aviator", "cateye", "browline", "honeycomb", "swim-goggles", "peach-petals", "orbital", "gingham-patch", "kitten-paint", "butterfly-clip"],
  neck: ["berry-kerchief", "tideline-collar", "petal-collar", "river-pearls", "desert-bolo", "comet-medal", "poppy-pin", "moon-locket", "climb-carabiner", "scallop-pendant", "honey-sling"],
  hand: ["paper-fan", "watering-can", "tulip-bouquet", "potted-succulent", "firefly-jar", "camp-lantern", "small-ukulele", "soft-serve", "wood-tambourine", "picnic-basket"],
} as const;

describe("generated catalog", () => {
  it("keeps the office choices and their order and adds the ported items after them", () => {
    expect(appearanceOptions).toEqual({
      shape: ["normal", "tall", "chubby", "mini"],
      top: ["sprout", "flower", "antenna", ...PORTED.top, ...MADE.top, ...GENERAL.top, "none"],
      head: ["none", "mailcap", "headphones", "hardhat", "beret", "crown", "ribbon", "beanie", "party", "chef", ...PORTED.head, ...MADE.head, ...GENERAL.head],
      face: ["none", "glasses", "sunglasses", "monocle", "heart", ...PORTED.face, ...MADE.face, ...GENERAL.face],
      neck: ["none", "bowtie", "scarf", "tie", "bell", ...PORTED.neck, ...MADE.neck, ...GENERAL.neck],
      hand: ["none", "book", "mug", "wrench", "magnifier", "pencil", "pea-pod-cushion", "leaf-coaster", ...PORTED.hand, ...MADE.hand, ...GENERAL.hand],
    });
    expect(tints).toEqual([
      "#5fd6b4", "#4cc3c9", "#8fd36a", "#7cbcf0", "#b49ce0", "#ffaf85", "#f6a3c6", "#f0d264", "#9aa3ad",
    ]);
    expect(EMPLOYEE_TINTS).toEqual(["#68c9a6", "#74b8ca", "#a9bd76", "#dba877", "#b098ce", "#efa8ad"]);
    expect(defaultAppearance("00000000-0000-0000-0000-000000000000")).toMatchObject({ tint: "#dba877", neck: "none" });
    expect(defaultAppearance("00000000-0000-0000-0000-000000000003")).toMatchObject({ tint: "#68c9a6", neck: "bowtie" });
  });

  it("lists the 27 office items and the ported, new and general items per slot with Korean names and categories", () => {
    const ported = Object.values(PORTED).flat().length;
    const made = Object.values(MADE).flat().length;
    const general = Object.values(GENERAL).flat().length;
    expect(CATALOG_ITEMS).toHaveLength(27 + ported + made + general);
    expect(CATALOG_ITEMS.filter((item) => item.source === "office")).toHaveLength(27);
    for (const slot of ["top", "head", "face", "neck", "hand"] as const) {
      const items = itemsFor(slot);
      expect(items.map((item) => item.id)).toEqual(appearanceOptions[slot].filter((id) => id !== "none"));
      for (const item of items) {
        const studio = (PORTED[slot] as readonly string[]).includes(item.id);
        const made = (MADE[slot] as readonly string[]).includes(item.id);
        const general = (GENERAL[slot] as readonly string[]).includes(item.id);
        expect(item).toMatchObject(
          studio
            ? { category: slot === "top" ? "marker" : "work", source: "studio" }
            : made
              ? { category: "work", source: "new" }
              : general
                ? { category: "general", source: "studio" }
                : { category: "office", source: "office", review: null },
        );
        if (studio) expect(item.review).toMatch(slot === "top" ? /^5c-[1-3]$/ : /^5b-[1-4]$/);
        if (made) expect(item.review).toMatch(/^5d-[1-2]$/);
        if (general) expect(item.review).toMatch(/^5e-[1-6]$/);
        expect(ITEM_LABELS[slot][item.id as keyof (typeof ITEM_LABELS)[typeof slot]]).toEqual({
          ko: item.ko, category: item.category,
        });
      }
    }
  });

  it("maps every duplicated studio item to an office item in the same slot", () => {
    expect(aliases.map((alias) => alias.slot + "/" + alias.id)).toEqual([
      "head/ribbed-beanie", "head/post-cap", "head/party-fanfare", "face/heartwire",
      "face/watchmaker", "neck/regimental-tie", "neck/gingko-bell", "hand/field-loupe",
    ]);
    for (const alias of aliases)
      expect(Object.keys(ITEM_LABELS[alias.slot as keyof typeof ITEM_LABELS])).toContain(alias.target);
  });
});

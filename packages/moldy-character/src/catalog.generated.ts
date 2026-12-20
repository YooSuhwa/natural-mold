export const APPEARANCE_OPTIONS = {
  shape: ["normal", "tall", "chubby", "mini"],
  top: ["sprout", "flower", "antenna", "none"],
  head: ["none", "mailcap", "headphones", "hardhat", "beret", "crown", "ribbon", "beanie", "party", "chef", "tassel-square"],
  face: ["none", "glasses", "sunglasses", "monocle", "heart", "halfmoon", "labshield", "lapidary", "stage-mic"],
  neck: ["none", "bowtie", "scarf", "tie", "bell"],
  hand: ["none", "book", "mug", "wrench", "magnifier", "pencil", "pea-pod-cushion", "leaf-coaster"],
} as const;

export const CATALOG_ITEMS = [
  { slot: "top", id: "sprout", ko: "새싹", en: "Sprout", category: "office", source: "office", review: null, hidden: false },
  { slot: "top", id: "flower", ko: "꽃", en: "Flower", category: "office", source: "office", review: null, hidden: false },
  { slot: "top", id: "antenna", ko: "안테나", en: "Antenna", category: "office", source: "office", review: null, hidden: false },
  { slot: "head", id: "mailcap", ko: "우편모자", en: "Postal cap", category: "office", source: "office", review: null, hidden: false },
  { slot: "head", id: "headphones", ko: "헤드폰", en: "Headphones", category: "office", source: "office", review: null, hidden: false },
  { slot: "head", id: "hardhat", ko: "안전모", en: "Hard hat", category: "office", source: "office", review: null, hidden: false },
  { slot: "head", id: "beret", ko: "베레모", en: "Beret", category: "office", source: "office", review: null, hidden: false },
  { slot: "head", id: "crown", ko: "왕관", en: "Crown", category: "office", source: "office", review: null, hidden: false },
  { slot: "head", id: "ribbon", ko: "리본", en: "Ribbon", category: "office", source: "office", review: null, hidden: false },
  { slot: "head", id: "beanie", ko: "털모자", en: "Beanie", category: "office", source: "office", review: null, hidden: false },
  { slot: "head", id: "party", ko: "고깔모자", en: "Party hat", category: "office", source: "office", review: null, hidden: false },
  { slot: "head", id: "chef", ko: "셰프모자", en: "Chef’s hat", category: "office", source: "office", review: null, hidden: false },
  { slot: "head", id: "tassel-square", ko: "학사모", en: "Graduation cap", category: "work", source: "studio", review: "5b-1", hidden: false },
  { slot: "face", id: "glasses", ko: "동그란 안경", en: "Round glasses", category: "office", source: "office", review: null, hidden: false },
  { slot: "face", id: "sunglasses", ko: "선글라스", en: "Sunglasses", category: "office", source: "office", review: null, hidden: false },
  { slot: "face", id: "monocle", ko: "외눈 안경", en: "Monocle", category: "office", source: "office", review: null, hidden: false },
  { slot: "face", id: "heart", ko: "하트 안경", en: "Heart glasses", category: "office", source: "office", review: null, hidden: false },
  { slot: "face", id: "halfmoon", ko: "반달 독서경", en: "Half-moon reading glasses", category: "work", source: "studio", review: "5b-1", hidden: false },
  { slot: "face", id: "labshield", ko: "실험실 보안경", en: "Lab safety goggles", category: "work", source: "studio", review: "5b-1", hidden: false },
  { slot: "face", id: "lapidary", ko: "세공사 루페", en: "Jeweller’s loupe", category: "work", source: "studio", review: "5b-1", hidden: false },
  { slot: "face", id: "stage-mic", ko: "무대용 헤드 마이크", en: "Headset microphone", category: "work", source: "studio", review: "5b-1", hidden: false },
  { slot: "neck", id: "bowtie", ko: "보타이", en: "Bow tie", category: "office", source: "office", review: null, hidden: false },
  { slot: "neck", id: "scarf", ko: "목도리", en: "Scarf", category: "office", source: "office", review: null, hidden: false },
  { slot: "neck", id: "tie", ko: "넥타이", en: "Tie", category: "office", source: "office", review: null, hidden: false },
  { slot: "neck", id: "bell", ko: "방울", en: "Bell", category: "office", source: "office", review: null, hidden: false },
  { slot: "hand", id: "book", ko: "책", en: "Book", category: "office", source: "office", review: null, hidden: false },
  { slot: "hand", id: "mug", ko: "머그컵", en: "Mug", category: "office", source: "office", review: null, hidden: false },
  { slot: "hand", id: "wrench", ko: "렌치", en: "Wrench", category: "office", source: "office", review: null, hidden: false },
  { slot: "hand", id: "magnifier", ko: "돋보기", en: "Magnifier", category: "office", source: "office", review: null, hidden: false },
  { slot: "hand", id: "pencil", ko: "연필", en: "Pencil", category: "office", source: "office", review: null, hidden: false },
  { slot: "hand", id: "pea-pod-cushion", ko: "완두 꼬투리 쿠션", en: "Pea pod cushion", category: "office", source: "office", review: null, hidden: false },
  { slot: "hand", id: "leaf-coaster", ko: "두 잎 펠트 컵받침", en: "Felt leaf coaster", category: "office", source: "office", review: null, hidden: false },
] as const;

export const ITEM_LABELS = {
  "top": {
    "sprout": { ko: "새싹", category: "office" },
    "flower": { ko: "꽃", category: "office" },
    "antenna": { ko: "안테나", category: "office" },
  },
  "head": {
    "mailcap": { ko: "우편모자", category: "office" },
    "headphones": { ko: "헤드폰", category: "office" },
    "hardhat": { ko: "안전모", category: "office" },
    "beret": { ko: "베레모", category: "office" },
    "crown": { ko: "왕관", category: "office" },
    "ribbon": { ko: "리본", category: "office" },
    "beanie": { ko: "털모자", category: "office" },
    "party": { ko: "고깔모자", category: "office" },
    "chef": { ko: "셰프모자", category: "office" },
    "tassel-square": { ko: "학사모", category: "work" },
  },
  "face": {
    "glasses": { ko: "동그란 안경", category: "office" },
    "sunglasses": { ko: "선글라스", category: "office" },
    "monocle": { ko: "외눈 안경", category: "office" },
    "heart": { ko: "하트 안경", category: "office" },
    "halfmoon": { ko: "반달 독서경", category: "work" },
    "labshield": { ko: "실험실 보안경", category: "work" },
    "lapidary": { ko: "세공사 루페", category: "work" },
    "stage-mic": { ko: "무대용 헤드 마이크", category: "work" },
  },
  "neck": {
    "bowtie": { ko: "보타이", category: "office" },
    "scarf": { ko: "목도리", category: "office" },
    "tie": { ko: "넥타이", category: "office" },
    "bell": { ko: "방울", category: "office" },
  },
  "hand": {
    "book": { ko: "책", category: "office" },
    "mug": { ko: "머그컵", category: "office" },
    "wrench": { ko: "렌치", category: "office" },
    "magnifier": { ko: "돋보기", category: "office" },
    "pencil": { ko: "연필", category: "office" },
    "pea-pod-cushion": { ko: "완두 꼬투리 쿠션", category: "office" },
    "leaf-coaster": { ko: "두 잎 펠트 컵받침", category: "office" },
  },
} as const;

export const TINT_PRESETS = ["#5fd6b4", "#4cc3c9", "#8fd36a", "#7cbcf0", "#b49ce0", "#ffaf85", "#f6a3c6", "#f0d264", "#9aa3ad"] as const;

export const EMPLOYEE_TINTS = ["#68c9a6", "#74b8ca", "#a9bd76", "#dba877", "#b098ce", "#efa8ad"] as const;

export const INCOMPATIBLE: Readonly<Record<string, readonly string[]>> = {
  "head/headphones": ["face/stage-mic"],
  "face/stage-mic": ["head/headphones"],
};

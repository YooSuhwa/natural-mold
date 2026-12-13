import { parse } from "kordoc";
import sharp from "sharp";

export const office = new Set([
  "docx",
  "hwp",
  "hwp3",
  "hwpx",
  "ppt",
  "pptx",
  "xlsx",
  "xls",
  "odt",
  "hwpml",
]);
const marker = /!\[image\]\((image_\d+\.\w+)\)/g;
const limit = 8;

export async function preview(bytes) {
  const image = await sharp(bytes, { limitInputPixels: 40000000 })
    .rotate()
    .resize(1440, 1440, { fit: "inside", withoutEnlargement: true })
    .flatten({ background: "white" })
    .jpeg({ quality: 86 })
    .toBuffer();
  if (image.length > 2097152) throw new Error("Image too large");
  return { text: image.toString("base64"), warnings: 0 };
}

export function locations(result, figure = 0) {
  const items = [];
  for (const page of result.ocrLines ?? []) {
    if (!page.width || !page.height) continue;
    const pct = (v, size) =>
      Math.max(0, Math.min(100, Math.round((100 * v) / size)));
    const lines = page.lines
      .map((line, index) => ({ ...line, row: index + 1 }))
      .filter((line) => !line.dropped && line.box && line.text.trim());
    lines.sort(
      (a, b) =>
        Number(b.confidence < 0.85) - Number(a.confidence < 0.85) ||
        Number(/\d/.test(b.text)) - Number(/\d/.test(a.text)) ||
        a.row - b.row,
    );
    for (const { box, confidence, row } of lines.slice(0, 3)) {
      items.push({
        page: page.pageNumber,
        figure,
        row,
        confidence: pct(confidence, 1),
        x: pct(box.x, page.width),
        y: pct(box.y, page.height),
        w: pct(box.w, page.width),
        h: pct(box.h, page.height),
      });
    }
  }
  return items.slice(0, 24);
}

function images(result) {
  const byName = new Map(
    (result.images ?? []).map((img) => [img.filename, img]),
  );
  const ordered = new Map();
  for (const [, name] of result.markdown.matchAll(marker)) {
    if (!byName.has(name) || ordered.has(name)) continue;
    ordered.set(name, { image: byName.get(name), number: ordered.size + 1 });
  }
  return ordered;
}

export async function renderFigure(data, number, region) {
  if (!Number.isInteger(number) || number < 1 || number > limit)
    throw new Error("Invalid figure");
  const result = await parse(data, { images: true, ocr: false });
  if (!result.success || !office.has(result.fileType))
    throw new Error("Invalid document");
  const selected = [...images(result).values()][number - 1];
  if (!selected) throw new Error("Missing figure");
  if (region === undefined) return preview(selected.image.data);
  if (![1, 2, 3, 4, 5].includes(region)) throw new Error("Invalid region");
  const image = sharp(selected.image.data, { limitInputPixels: 40000000 });
  const { width, height } = await image.metadata();
  const w = Math.ceil(width * 0.52),
    h = Math.ceil(height * 0.52);
  const left =
    region === 5
      ? Math.floor((width - w) / 2)
      : region % 2 === 1
        ? 0
        : width - w;
  const top =
    region === 5 ? Math.floor((height - h) / 2) : region <= 2 ? 0 : height - h;
  const detail = await image
    .extract({ left, top, width: w, height: h })
    .resize(1280, 1280, { fit: "inside" })
    .png()
    .toBuffer();
  return preview(detail);
}

export async function documentBody(result, ocrEnabled) {
  const ocr = [];
  const notes = new Map();
  let budget = 20 * 1024 ** 2;
  for (const [name, { image, number }] of images(result)) {
    let note = "[그림 " + number + "]";
    if (ocrEnabled && number <= limit && image.data.length <= budget) {
      budget -= image.data.length;
      try {
        const scan = await parse(image.data, {
          ocr: true,
          ocrLines: true,
          images: false,
          pages: "1",
        });
        if (scan.success && scan.fileType === "image") {
          const text = scan.markdown.replace(marker, "").trim();
          if (text) {
            note += " [OCR · 숫자는 원본 대조 필요]\n" + text.slice(0, 4000);
            if (text.length > 4000) note += "\n[그림 글자 일부만 표시]";
            ocr.push(...locations(scan, number));
          }
        }
      } catch {
        note += " [자동 인식 실패]";
      }
    }
    notes.set(name, note);
  }
  const text = result.markdown.replace(
    marker,
    (raw, name) => notes.get(name) ?? raw,
  );
  return {
    text: text.slice(0, 2000000),
    ocr,
    warnings: (result.warnings ?? []).length + Number(text.length > 2000000),
  };
}

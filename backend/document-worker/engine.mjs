import { readFileSync } from "node:fs";
import { parse } from "kordoc";

const suffix = process.argv[2];
const pages = process.argv.slice(3).map(Number);
const data = readFileSync(0);
if (
  data.length > 20 * 1024 ** 2 ||
  pages.length > 8 ||
  pages.some((n) => !Number.isInteger(n) || n < 1 || n > 100000)
) {
  throw new Error("Invalid input");
}

function clean(markdown) {
  return markdown.replace(/!\[image\]\(image_\d+\.\w+\)/g, "").trim();
}

async function renderPage() {
  if (pages.length !== 1) throw new Error("Expected one page");
  const result = await parse(data, {
    pages: String(pages[0]),
    images: false,
    ocr: false,
    pageImages: true,
  });
  const page = result.pageImages?.find((p) => p.pageNumber === pages[0]);
  if (!result.success || result.fileType !== "pdf" || !page)
    throw new Error("Invalid PDF page");
  const { default: sharp } = await import("sharp");
  const jpeg = await sharp(page.data)
    .resize(1440, 1440, {
      fit: "inside",
      withoutEnlargement: true,
    })
    .flatten({ background: "white" })
    .jpeg({ quality: 86 })
    .toBuffer();
  if (jpeg.length > 2097152) throw new Error("Page too large");
  return { text: jpeg.toString("base64"), warnings: 0 };
}

async function read() {
  if (suffix === ".preview") return renderPage();
  const pdf = suffix === ".pdf";
  const result = await parse(data, {
    images: false,
    ocr: suffix === ".image" || (pdf && pages.length > 0),
    ...(pages.length ? { pages: pages.join(",") } : {}),
  });
  const expected = suffix === ".hml" ? "hwpml" : suffix.slice(1);
  if (
    !result.success ||
    (result.fileType !== expected &&
      !(suffix === ".hwp" && result.fileType === "hwp3"))
  ) {
    throw new Error("Unexpected document type");
  }
  const warnings = result.warnings ?? [];
  if (suffix === ".image") {
    if (warnings.some((w) => w.code === "OCR_FAILED")) process.exit(78);
    return {
      text: clean(result.markdown).slice(0, 50000),
      warnings: warnings.length,
    };
  }
  if (!pdf) {
    const text = result.markdown.slice(0, 2000000);
    return {
      text,
      warnings: warnings.length + Number(text.length < result.markdown.length),
    };
  }
  if (pages.length && warnings.some((w) => w.code === "OCR_FAILED"))
    process.exit(78);
  const native = {};
  for (const { pageNumber, markdown } of result.pages ?? []) {
    if (pages.length && !pages.includes(pageNumber)) continue;
    const text = clean(markdown);
    if (text) native[pageNumber] = text;
  }
  return { text: JSON.stringify(native), warnings: 0 };
}

const output = JSON.stringify(await read());
if (Buffer.byteLength(output) > 32 * 1024 ** 2)
  throw new Error("Result too large");
process.stdout.write(output);

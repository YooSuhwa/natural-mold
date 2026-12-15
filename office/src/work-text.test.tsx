import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { WorkText } from "./work-text";

describe("WorkText", () => {
  it("keeps quantity and price ranges legible in the same sentence", () => {
    const range = "예비 화분 1~2개(3,000~6,000원)";
    const html = renderToStaticMarkup(<WorkText text={range} />);
    expect(html).toContain(range);
    expect(html).not.toContain("<del>");
  });

  it("keeps explicit deletions and ranges in result tables", () => {
    const html = renderToStaticMarkup(
      <WorkText text={"| Before | After |\n| --- | --- |\n| ~~3~~ | 1~2 (3,000~6,000) |"} />,
    );
    expect(html).toContain("<table>");
    expect(html).toContain("<del>3</del>");
    expect(html).toContain("1~2 (3,000~6,000)");
  });
});

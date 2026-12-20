import type { Recipe } from "../../recipe-builder";
import { foldedFacet, grown } from "../shapes";

export const studio = "top/topPaperCrane";

export const recipe: Recipe = (tools) => {
  const g = grown(tools, [0, 0.95, 0], 1.2);
  const pearl = "#F5D1A9",
    pale = "#DA977E",
    wing = "#4B9290",
    fold = "#4E827C",
    blue = "#78A99E";
  function paper(a: number[], b: number[], c: number[], color: string) {
    const broaden = (p: number[]) => [p[0] * 1.22, p[1], p[2]];
    foldedFacet(g, broaden(a), broaden(b), broaden(c), color);
  }
  const left = [-0.066, 1.012, 0.061],
    right = [0.113, 1.058, 0.076],
    back = [0.025, 1.098, -0.115];
  const keel = [0.025, 0.952, 0.017],
    breast = [-0.101, 1.096, 0.05],
    shoulder = [0.018, 1.126, 0.002];
  paper(left, right, keel, pale);
  paper(breast, right, left, pearl);
  paper(breast, shoulder, right, "#F7BB99");
  paper(right, back, keel, blue);
  const nearTip = [-0.159, 1.299, 0.16],
    nearFold = [-0.05, 1.135, 0.122];
  paper(left, nearFold, nearTip, wing);
  paper(nearFold, shoulder, nearTip, "#F2AB86");
  paper(left, shoulder, nearFold, fold);
  const farTip = [0.218, 1.246, -0.186],
    farFold = [0.129, 1.135, -0.149];
  paper(back, farTip, farFold, fold);
  paper(farFold, farTip, shoulder, blue);
  paper(back, farFold, shoulder, wing);
  const tail = [0.266, 1.198, 0.035],
    tailRidge = [0.112, 1.105, -0.012];
  paper(right, tail, tailRidge, pearl);
  paper(tailRidge, tail, back, pale);
  const neck = [-0.166, 1.218, 0.063],
    poll = [-0.171, 1.239, 0.06],
    beak = [-0.253, 1.184, 0.083];
  paper(breast, shoulder, poll, pearl);
  paper(breast, poll, neck, "#D69377");
  paper(neck, poll, beak, "#9A6250");
};

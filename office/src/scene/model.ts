import * as T from "three";
import { MoldyKit } from "../characters/moldy";
import { timberGrain } from "./interior";

const timberColors = ["#b97842", "#e2aa6d", "#815631", "#ad845b", "#90613e", "#ad7041"];

export class ModelKit extends MoldyKit {
  private grain?: T.CanvasTexture;

  protected override createPaint(color: string) {
    const timber = timberColors.includes(color);
    if (!timber && color !== "#b89453") return super.createPaint(color);
    if (timber) this.grain ??= timberGrain();
    return new T.MeshStandardMaterial({
      color,
      roughness: color === "#b89453" ? 0.37 : 0.59,
      metalness: color === "#b89453" ? 0.52 : 0,
      map: timber ? this.grain : null,
    });
  }
}

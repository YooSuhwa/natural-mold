import type { Recipe } from "../../recipe-builder";

export const studio = "hand/field-journal";

export const recipe: Recipe = (g) => {
  const centre = [-0.124, 0.092];
  const cover = "#498b80",
    edge = "#366f68",
    paper = "#f5e7c9";
  g.box([centre[0], centre[1], 0.225], [0.188, 0.222, 0.017], 0.015, cover, "fabric");
  g.box([-0.117, 0.093, 0.256], [0.176, 0.207, 0.024], 0.018, paper, "matte");
  g.box([centre[0], centre[1], 0.292], [0.188, 0.222, 0.016], 0.014, cover, "fabric");
  g.box([-0.297, 0.092, 0.259], [0.019, 0.219, 0.049], 0.017, edge, "fabric");
  g.box([0.008, 0.092, 0.313], [0.013, 0.217, 0.007], 0.006, "#e0af72", "fabric");
  g.plate([-0.19, -0.138, 0.265], [[-0.017, 0.043], [0.017, 0.043], [0.017, -0.042], [0.001, -0.026], [-0.017, -0.042]], 0.012, 0.004, "#d77969", "fabric");
  g.box([-0.181, 0.19, 0.312], [0.069, 0.034, 0.005], 0.005, "#f1dfbc", "matte");
  g.rod([-0.225, 0.193, 0.319], [-0.148, 0.193, 0.319], 0.004, 0.004, edge, "matte");
};

import type { MeshBasicMaterial } from "three";

export type Weather = "clear" | "rain";

/** Animate the shared window surface in UV space so rain stays behind its frame. */
export function windowRain(material: MeshBasicMaterial) {
  const enabled = { value: false };
  const seconds = { value: 0 };
  const brightness = { value: 1 };
  material.onBeforeCompile = (shader) => {
    shader.uniforms.rainEnabled = enabled;
    shader.uniforms.rainSeconds = seconds;
    shader.uniforms.rainBrightness = brightness;
    shader.fragmentShader = shader.fragmentShader
      .replace(
        "#include <map_pars_fragment>",
        `#include <map_pars_fragment>
      uniform bool rainEnabled;
      uniform float rainSeconds;
      uniform float rainBrightness;

      float rainHash(vec2 index) {
        return fract(sin(dot(index, vec2(27.17, 93.71))) * 1234.567);
      }

      // Two scales of windblown streaks recede into the valley.
      float fallingRain(vec2 uv, float density, float speed) {
        vec2 grid = vec2(uv.x - uv.y * .028, uv.y) * vec2(density, density / 12.);
        float lane = floor(grid.x);
        grid.y += rainSeconds * speed + rainHash(vec2(lane, 2.)) * 17.;
        vec2 index = floor(grid);
        vec2 cell = fract(grid);
        float seed = rainHash(index);
        float dx = abs(cell.x - (.18 + .64 * seed));
        float edge = min(.15, max(.027, fwidth(grid.x) * .72));
        float line = 1. - smoothstep(.018, .018 + edge, dx);
        return line * smoothstep(.15, .29, cell.y) * (1. - smoothstep(.3, .68, cell.y))
          * smoothstep(.20, .85, seed);
      }

      vec3 wetGlass(vec2 uv) {
        float distant = fallingRain(uv, 103., 4.8);
        float nearRain = fallingRain(uv + .13, 67., 3.8);
        // Each bead creeps down its own vertical track and refracts the painted landscape.
        vec2 grid = uv * vec2(69., 8.);
        float lane = floor(grid.x);
        float speed = .07 + .21 * rainHash(vec2(lane, 9.));
        grid.y += rainSeconds * speed;
        vec2 cell = fract(grid);
        float seed = rainHash(floor(grid));
        vec2 local = (cell - vec2(.24 + .52 * seed, .38 + .22 * seed)) / vec2(.115, .092);
        float r = length(local);
        float aa = clamp(fwidth(r), .08, .6);
        float bead = (1. - smoothstep(.84 - aa, .84 + aa, r)) * smoothstep(.48, .78, seed);
        vec2 displaced = clamp(uv - local * bead * vec2(.0021, .013), vec2(.001), vec2(.999));
        vec3 landscape = texture2D(map, displaced).rgb;
        vec3 light = vec3(.78, .89, .96) * rainBrightness;
        float glint = 1. - smoothstep(.11, .48 + aa, length(local - vec2(-.25,.28)));
        landscape = mix(landscape, landscape * .69 + light * (.14 + .64 * glint), bead);
        return mix(landscape, light, .25 * distant + .45 * nearRain);
      }`,
      )
      .replace(
        "#include <map_fragment>",
        `#include <map_fragment>
       if (rainEnabled) diffuseColor.rgb = wetGlass(vMapUv);`,
      );
  };
  return {
    set(weather: Weather, night: boolean) {
      enabled.value = weather === "rain";
      brightness.value = night ? 0.43 : 1;
    },
    tick(delta: number) {
      if (enabled.value) seconds.value += delta;
    },
  };
}

/* Draw the wardrobe mesh into the existing SVG portrait when WebGL is unavailable.
 * Coordinates below fit the original 120 × 132 portrait, including its raised right palm. */
(function (global) {
  'use strict';
  var registry = global.MoldyWardrobe;
  if (!registry) return;
  var rasterScale = 4, width = 120 * rasterScale, height = 132 * rasterScale;
  var scale = 47, slope = 0.069, cache = new Map(), bodyDepth;

  function jellyDepth() {
    if (bodyDepth) return bodyDepth;
    bodyDepth = new Float32Array(width * height).fill(-Infinity);
    for (var py = 0; py < height; py++) {
      var v = (91.8 - (py + .5) / rasterScale) / scale;
      for (var px = 0; px < width; px++) {
        var x = ((px + .5) / rasterScale - 60) / scale;
        var z = .55;
        // The view is tilted slightly down, so height depends on the distance along the ray.
        for (var step = 0; step < 4; step++) {
          var y = v + slope * z;
          var t = Math.max(0, Math.min(1, (y + .35) / .622));
          var radius = .795 - .09 * t, dy = y + .35 - .622 * t;
          var z2 = radius * radius - dy * dy - x * x;
          if (z2 <= 0 || y < -.586) { z = -Infinity; break; }
          z = Math.sqrt(z2);
        }
        bodyDepth[py * width + px] = z - .026; // allow flush enamel and thin straps through the skin
      }
    }
    return bodyDepth;
  }

  function gripDepthAt(px, py) {
    var x = ((px + .5) / rasterScale - 91.1) / 7.2;
    var y = ((py + .5) / rasterScale - 92.2) / 8;
    var d = 1 - x * x - y * y;
    return d <= 0 ? -Infinity : .74 + .122 * Math.sqrt(d);
  }

  function albedo(mesh, i, result) {
    var o = i * 3, n = mesh.normals, nx = n[o], ny = n[o + 1], nz = n[o + 2];
    if (ny * .069 + nz < 0) { nx = -nx; ny = -ny; nz = -nz; }
    var finish = mesh.materials[i], ndl = nx * -.47 + ny * .68 + nz * .56;
    var half = Math.max(0, nx * -.264 + ny * .413 + nz * .871);
    var diff = .78 + .26 * Math.max(0, ndl) + .09 * Math.min(0, ndl);
    var gloss = .06 * Math.pow(half, 21), rim = Math.max(0, 1 - Math.abs(nz));
    if (finish === 1 || finish === 6) gloss = .20 * Math.pow(half, 28) + .055 * Math.pow(rim, 3);
    if (finish === 2) {
      diff = .64 + .32 * Math.max(0, ndl) + .18 * Math.exp(-Math.pow((nx + .5 * ny + .21) * 2.9, 2));
      gloss = .26 * Math.pow(half, 14) + .08 * rim * rim;
    }
    if (finish === 3 || finish === 7) gloss *= .33;
    if (finish === 5) gloss = .065 * Math.pow(half, 14) + .034 * rim;
    if (finish === registry.FINISH.uncoated) {
      // Paper and the ink printed on it share a diffuse surface across the fold.
      diff = .82 + .20 * Math.max(0, ndl) + .11 * Math.min(0, ndl);
      gloss = .018 * (1 - Math.abs(ndl));
    }
    for (var c = 0; c < 3; c++) {
      var base = mesh.colors[o + c];
      result[o + c] = Math.min(1, base * diff + gloss * (1 - base * .32)) * 255;
    }
  }

  function bake(slot, item, mount) {
    var mesh = registry.mesh(slot, item.id);
    if (!mesh || !mesh.positions.length) return '';
    var source = mesh.positions, projected = new Float32Array(source.length);
    var color = new Float32Array(source.length), isHand = slot === 'hand', hasLens = false;
    var xlo = width, ylo = height, xhi = 0, yhi = 0;
    for (var i = 0; i < source.length; i += 3) {
      var x = source[i], y = source[i + 1], z = source[i + 2];
      if (mount === 'chef') {
        var dx = .80 * (x - .02), dy = .80 * (y - .95);
        x = -.30 + .9553 * dx - .2955 * dy;
        y = .905 + .2955 * dx + .9553 * dy;
        z *= .80;
      } else if (mount === 'headphones') {
        z += .18; y += .012;
      }
      var sx = ((isHand ? 86.96 : 60) + scale * x) * rasterScale;
      var sy = ((isHand ? 90.8 : 91.8) - scale * (y - slope * z)) * rasterScale;
      projected[i] = sx; projected[i + 1] = sy; projected[i + 2] = z + (isHand ? .52 : 0);
      xlo = Math.min(xlo, sx); xhi = Math.max(xhi, sx);
      ylo = Math.min(ylo, sy); yhi = Math.max(yhi, sy);
      albedo(mesh, i / 3, color);
      if (mesh.materials[i / 3] === 6) hasLens = true;
    }
    var left = Math.max(0, Math.floor(xlo) - 1), top = Math.max(0, Math.floor(ylo) - 1);
    var w = Math.min(width, Math.ceil(xhi) + 1) - left, h = Math.min(height, Math.ceil(yhi) + 1) - top;
    if (w <= 0 || h <= 0) return '';
    var canvas = document.createElement('canvas');
    canvas.width = w; canvas.height = h;
    var ctx = canvas.getContext('2d');
    if (!ctx) return '';
    var image = ctx.createImageData(w, h), pixels = image.data;
    var opaqueZ = new Float32Array(w * h), jelly = jellyDepth();
    for (var row = 0; row < h; row++) {
      var src = (top + row) * width + left;
      opaqueZ.set(jelly.subarray(src, src + w), row * w);
      if (isHand) for (var col = 0; col < w; col++) {
        var j = row * w + col;
        opaqueZ[j] = Math.max(opaqueZ[j], gripDepthAt(col + left, row + top));
      }
    }
    // Opaque frames survive behind clear lenses. Only the nearest glass surface tints a pixel.
    var under = null, lensZ = null;
    for (var pass = 0; pass < (hasLens ? 2 : 1); pass++) {
      if (pass) { under = pixels.slice(); lensZ = opaqueZ.slice(); }
      var depth = pass ? lensZ : opaqueZ;
      for (var t = 0; t < projected.length; t += 9) {
        if ((mesh.materials[t / 3] === 6) !== !!pass) continue;
        var alpha = 1;
        if (pass) {
          var bright = Math.max(mesh.colors[t], mesh.colors[t + 1], mesh.colors[t + 2]);
          var lightness = Math.max(0, Math.min(1, (bright - .18) / .67));
          var facing = mesh.normals[t + 1] * .069 + mesh.normals[t + 2];
          if (facing < -.01) continue;
          alpha = .31 - .15 * lightness * lightness * (3 - 2 * lightness) + .18 * Math.pow(1 - Math.min(1, Math.max(0, facing)), 3);
        }
        var ax = projected[t] - left, ay = projected[t + 1] - top;
        var bx = projected[t + 3] - left, by = projected[t + 4] - top;
        var cx = projected[t + 6] - left, cy = projected[t + 7] - top;
        var area = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy);
        if (Math.abs(area) < .0001) continue;
        var x0 = Math.max(0, Math.ceil(Math.min(ax, bx, cx) - .5)), x1 = Math.min(w - 1, Math.floor(Math.max(ax, bx, cx) - .5));
        var y0 = Math.max(0, Math.ceil(Math.min(ay, by, cy) - .5)), y1 = Math.min(h - 1, Math.floor(Math.max(ay, by, cy) - .5));
        for (var yy = y0; yy <= y1; yy++) {
          for (var xx = x0; xx <= x1; xx++) {
            var u = ((by - cy) * (xx + .5 - cx) + (cx - bx) * (yy + .5 - cy)) / area;
            var v = ((cy - ay) * (xx + .5 - cx) + (ax - cx) * (yy + .5 - cy)) / area;
            var q = 1 - u - v;
            if (u < -.0001 || v < -.0001 || q < -.0001) continue;
            var at = yy * w + xx;
            var tz = u * projected[t + 2] + v * projected[t + 5] + q * projected[t + 8];
            if (tz <= depth[at]) continue;
            depth[at] = tz;
            var offset = 4 * at;
            var backAlpha = pass ? under[offset + 3] / 255 * (1 - alpha) : 0;
            var combined = alpha + backAlpha;
            for (var ch = 0; ch < 3; ch++) {
              var value = u * color[t + ch] + v * color[t + 3 + ch] + q * color[t + 6 + ch];
              pixels[offset + ch] = pass ? (value * alpha + under[offset + ch] * backAlpha) / combined : value;
            }
            pixels[offset + 3] = combined * 255;
          }
        }
      }
    }
    ctx.putImageData(image, 0, 0);
    return '<image data-wardrobe-slot="' + slot + '" x="' + left / rasterScale + '" y="' + top / rasterScale +
      '" width="' + w / rasterScale + '" height="' + h / rasterScale + '" href="' + canvas.toDataURL('image/png') + '"/>';
  }

  registry.svgPart = function (slot, look) {
    var item = registry.get(slot, look[slot]);
    if (!item) return '';
    var mount = slot === 'top' && (look.hat === 'chef' || look.hat === 'headphones') ? look.hat : '';
    var key = slot + '/' + item.id + '/' + mount;
    if (!cache.has(key)) cache.set(key, bake(slot, item, mount));
    return cache.get(key);
  };
})(window);

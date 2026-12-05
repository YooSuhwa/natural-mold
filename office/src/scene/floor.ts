import * as T from "three";

/** One textured slab keeps the plank seams and growth rings at every camera angle. */
export function woodFloor() {
  const canvas = document.createElement("canvas");
  canvas.width = 2048;
  canvas.height = 1024;
  const ctx = canvas.getContext("2d")!;
  const wood = ["#a25e34", "#ae6536", "#ad6134", "#b36c40", "#ab623a"];
  let seed = 17;
  const random = () => {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    return seed / 4294967296;
  };
  ctx.fillStyle = "#764326";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  for (let row = 0; row < 32; row++) {
    let x = -(row % 3) * 119;
    while (x < canvas.width) {
      const width = 290 + Math.floor(random() * 200);
      const top = row * 32;
      ctx.save();
      ctx.beginPath();
      ctx.rect(x, top, width - 2, 30.6);
      ctx.clip();
      ctx.fillStyle = wood[Math.floor(random() * wood.length)];
      ctx.fillRect(x, top, width, 32);
      ctx.fillStyle = "rgba(255,201,136,.32)";
      ctx.fillRect(x, top + 0.4, width, 1.4);
      const knot = x + random() * width;
      for (let i = 0; i < 13; i++) {
        const y = top + i * 2.7;
        ctx.strokeStyle =
          i % 3 === 0 ? "rgba(83,37,18,.11)" : "rgba(241,183,115,.10)";
        ctx.beginPath();
        ctx.moveTo(x, y);
        for (let dx = 0; dx <= width; dx += 8) {
          const d = (x + dx - knot) / 40;
          ctx.lineTo(
            x + dx,
            y +
              Math.sin(dx / 70 + i * 0.2) * 0.9 +
              Math.exp(-d * d) * Math.sin(i * 0.43) * 5,
          );
        }
        ctx.stroke();
      }
      ctx.restore();
      x += width;
    }
  }
  const map = new T.CanvasTexture(canvas);
  map.colorSpace = T.SRGBColorSpace;
  map.anisotropy = 4;
  const material = new T.MeshStandardMaterial({ map, roughness: 0.82 });
  const geometry = new T.PlaneGeometry(28, 18);
  const mesh = new T.Mesh(geometry, material);
  mesh.rotation.x = -Math.PI / 2;
  mesh.position.y = 0.015;
  mesh.receiveShadow = true;
  return {
    mesh,
    dispose() {
      geometry.dispose();
      material.dispose();
      map.dispose();
    },
  };
}

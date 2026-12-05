// Locate the rendered object in the current camera. Every selection uses a real pointer event.
export async function observeOfficeObjects(page) {
  await page.addInitScript(() => {
    const hook = window.__THREE_DEVTOOLS__ ??= new EventTarget()
    let world
    hook.addEventListener('observe', ({ detail: scene }) => {
      if (!scene.isScene) return
      const original = scene.onAfterRender
      scene.onAfterRender = function (renderer, rendered, camera, ...rest) {
        original.call(this, renderer, rendered, camera, ...rest)
        if (camera.isPerspectiveCamera && renderer.domElement.isConnected) {
          world = { scene: this, camera, canvas: renderer.domElement }
        }
      }
    })
    window.officeObjectCount = ({ kind, id }) => {
      if (!world?.canvas.isConnected) return null
      let count = 0
      world.scene.traverse(node => {
        const tag = node.userData.officeRoomObject
        if (tag?.kind === kind && tag.id === id && node.getObjectByProperty('isMesh', true)) count++
      })
      return count
    }
    window.officeObjectPoints = ({ kind, id }) => {
      if (!world) return []
      const { scene, camera, canvas } = world
      const rect = canvas.getBoundingClientRect()
      const points = []
      const view = camera.getWorldPosition(camera.position.clone())
      scene.traverseVisible((mesh) => {
        if (!mesh.isMesh || !mesh.geometry?.attributes.position) return
        let tagged = mesh
        while (tagged && !tagged.userData.officeRoomObject) tagged = tagged.parent
        const target = tagged?.userData.officeRoomObject
        if (target?.kind !== kind || target.id !== id) return
        mesh.geometry.computeBoundingBox()
        const { min, max } = mesh.geometry.boundingBox
        const center = mesh.position.clone().addVectors(min, max).multiplyScalar(0.5)
        const samples = [center, center.clone().lerp(max, 0.45), center.clone().lerp(min, 0.45)]
        for (const local of samples) {
          const point = mesh.localToWorld(local)
          const distance = point.distanceTo(view)
          const p = point.project(camera)
          if (p.z < -1 || p.z > 1) continue
          const x = Math.round(rect.left + (p.x + 1) * rect.width / 2)
          const y = Math.round(rect.top + (1 - p.y) * rect.height / 2)
          if (document.elementFromPoint(x, y) === canvas) points.push({ x, y, distance })
        }
      })
      const unique = new Set()
      return points.sort((a, b) => a.distance - b.distance).filter(({ x, y }) => {
        const key = x + ',' + y
        if (unique.has(key)) return false
        unique.add(key)
        return true
      })
    }
  })
}

export async function pickOfficeObject(page, target, isSelected) {
  await page.waitForFunction(target => window.officeObjectPoints?.(target).length > 0, target, { timeout: 45_000 })
  const points = await page.evaluate(target => window.officeObjectPoints(target), target)
  for (const { x, y } of points.slice(0, 30)) {
    const unobstructed = await page.evaluate(({ x, y }) => document.elementFromPoint(x, y)?.tagName === 'CANVAS', { x, y })
    if (!unobstructed) continue
    await page.mouse.click(x, y)
    if (await isSelected()) return { x, y }
  }
  throw new Error('Canvas pointer could not select ' + target.kind + ' ' + target.id)
}

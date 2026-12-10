(() => {
  const canvas = document.querySelector('canvas')
  const parentOrigin = window.location.origin
  const reply = (type) => window.parent.postMessage({ type }, parentOrigin)

  if (!canvas || !window.Moldy || matchMedia('(prefers-reduced-motion: reduce)').matches) {
    reply('moldy-login-unavailable')
    return
  }

  const aborter = new AbortController()
  const options = { signal: aborter.signal }
  let model
  let resize
  let ready = false
  let handAt = -Infinity

  function dispose() {
    aborter.abort()
    resize?.disconnect()
    model?.destroy()
  }

  try {
    model = new window.Moldy(canvas, { follow: false, maxDpr: 1.5, onDemand: true })
    if (!model.gl) throw new Error('WebGL2 unavailable')
    model.s.armL.x = model.s.armL.t = 0.12
    model.s.armR.x = model.s.armR.t = 0.07
    model.loginPosture = {
      beat: (now) => {
        const phase = (now - handAt) / 360
        return phase >= 0 && phase < 1 && !model.eyesCovered ? Math.sin(Math.PI * phase) ** 2 : 0
      },
    }

    resize = new ResizeObserver(() => model.requestLoginFrames(150))
    resize.observe(canvas)
    window.addEventListener('message', (event) => {
      if (event.source !== window.parent || event.origin !== parentOrigin) return
      const { type, pose, x, y } = event.data ?? {}
      if (type !== 'moldy-login-pose') return
      const covered = pose === 'covered' || pose === 'revealed'
      model.setEyesCovered(covered, pose === 'revealed')
      model.follow = pose === 'email'
      if (pose === 'email' && Number.isFinite(x) && Number.isFinite(y)) {
        const clamp = (value) => Math.max(-1, Math.min(1, value))
        const bounds = canvas.getBoundingClientRect()
        model.lookAt(bounds.width * (0.5 + 2 * clamp(x)), bounds.height * (0.45 + 2 * clamp(y)))
        handAt = performance.now()
      } else {
        model.lookAt(null)
      }
      model.requestLoginFrames(540)
    }, options)
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) model.pauseLoginFrames()
      else model.requestLoginFrames(400)
    }, options)
    canvas.addEventListener('webglcontextlost', () => {
      reply('moldy-login-unavailable')
      dispose()
    }, options)
    window.addEventListener('pagehide', dispose, { once: true, ...options })
    requestAnimationFrame(() => {
      if (aborter.signal.aborted || ready) return
      ready = true
      reply('moldy-login-ready')
    })
  } catch {
    dispose()
    reply('moldy-login-unavailable')
  }
})()

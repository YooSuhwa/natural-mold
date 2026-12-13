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
  let restTimer
  let reactionTimer
  let finished = false

  function drawFor(ms) {
    if (model.onDemandUntil < performance.now() + ms) model.requestLoginFrames(ms)
  }

  // Keep the palms on the card edge as the shoulders move. Release each
  // contact independently as the corresponding arm rises to wave or jump.
  function restPalm(hand, sign, raised) {
    hand[0] = sign * 0.68
    hand[1] = -0.46
    hand[2] = 0.7
    hand[3] = Math.max(0, Math.min(1, (0.68 - raised) * 2))
  }

  function rest() {
    clearTimeout(restTimer)
    if (finished || document.hidden || model.eyesCovered) return
    if (model.visible && performance.now() >= model.onDemandUntil) {
      // Sample the model's breathing at low frequency between interactions.
      if (model.nextBlink < 0.1) model.nextBlink = 0
      drawFor(model.nextBlink === 0 || model.blinkAt ? 380 : 30)
    }
    restTimer = setTimeout(rest, 160)
  }

  function react(reaction) {
    if (finished) return
    clearTimeout(reactionTimer)
    if (reaction === 'success') {
      finished = true
      model.setEyesCovered(false, false)
      model.setState('done')
      drawFor(1500)
    } else if (reaction === 'failure') {
      model.setExpr('surprised')
      reactionTimer = setTimeout(() => {
        model.setExpr('neutral')
        drawFor(360)
      }, 820)
      drawFor(900)
    }
  }

  function dispose() {
    clearTimeout(restTimer)
    clearTimeout(reactionTimer)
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
        restPalm(model.officeHands[0], -1, model.s.armL.x)
        restPalm(model.officeHands[1], 1, model.s.armR.x)
        const phase = (now - handAt) / 360
        return phase >= 0 && phase < 1 && !model.eyesCovered ? Math.sin(Math.PI * phase) ** 2 : 0
      },
    }

    resize = new ResizeObserver(() => drawFor(250))
    resize.observe(canvas)
    window.addEventListener('message', (event) => {
      if (event.source !== window.parent || event.origin !== parentOrigin) return
      const { type, pose, x, y } = event.data ?? {}
      if (type === 'moldy-login-reaction') return react(event.data.reaction)
      if (type !== 'moldy-login-pose' || finished) return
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
      drawFor(660)
      rest()
    }, options)
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) {
        clearTimeout(restTimer)
        model.pauseLoginFrames()
      } else {
        drawFor(400)
        rest()
      }
    }, options)
    canvas.addEventListener('webglcontextlost', () => {
      reply('moldy-login-unavailable')
      dispose()
    }, options)
    window.addEventListener('pagehide', dispose, { once: true, ...options })
    requestAnimationFrame(() => {
      if (aborter.signal.aborted || ready) return
      ready = true
      model.play('wave')
      drawFor(2050)
      rest()
      reply('moldy-login-ready')
    })
  } catch {
    dispose()
    reply('moldy-login-unavailable')
  }
})()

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
  const strokeDuration = 360
  let handAt = -Infinity
  let lastBeat = -Infinity
  let direction = 1
  let restTimer
  let reactionTimer
  let finished = false
  let lastFailure = -Infinity

  function drawFor(ms) {
    if (model.onDemandUntil < performance.now() + ms) model.requestLoginFrames(ms)
  }

  function typingImpulse(now) {
    const gap = now - lastBeat
    if (gap < 88) return
    if (model.gesture?.key === 'wave') model.setState('idle')
    lastBeat = now
    if (now - handAt >= strokeDuration) handAt = now
    direction *= -1
    const strength = Math.max(0.4, Math.min(1, gap / 240))
    const { squash, tilt } = model.s
    squash.v = Math.max(-0.87, squash.v - 0.69 * strength)
    tilt.v = Math.max(-0.37, Math.min(0.37, tilt.v + 0.29 * strength * direction))
  }

  // Portrait coordinates are larger than Office coordinates. Solve once per
  // frame and pass the circle to the distance shader, not once per pixel.
  const joints = [[-0.615, 0.224, 0.27], [0.615, 0.224, 0.27]]
  const arcs = [new Float32Array(4), new Float32Array(4)]
  function poseArm(palm, index, cover, peek) {
    const side = index ? 1 : -1
    const joint = joints[index]
    const sweep = Math.sin(Math.PI * cover)
    const glance = index ? peek : 0
    let x = palm[0] * (1 - cover) + (0.02 + side * 0.216 + 0.21 * glance) * cover + side * 0.075 * sweep - joint[0]
    const y = palm[1] * (1 - cover) + (0.584 - 0.24 * glance) * cover - 0.035 * sweep - joint[1]
    const z = palm[2] * (1 - cover) + (0.705 - 0.065 * glance) * cover + 0.21 * sweep - joint[2]
    // A rig reset can briefly place a palm directly on its joint.
    if (Math.hypot(x, y, z) < 1e-6) x = side * 0.32
    const distance = Math.hypot(x, y, z)
    const length = 0.765
    const chord = Math.min(distance, length - 0.008)
    const scale = chord / distance
    palm[0] = joint[0] + x * scale
    palm[1] = joint[1] + y * scale
    palm[2] = joint[2] + z * scale
    let lo = 0, hi = Math.PI
    for (let pass = 0; pass < 19; pass++) {
      const a = (lo + hi) / 2
      if (length * Math.sin(a) > chord * a) lo = a
      else hi = a
    }
    const angle = (lo + hi) / 2
    const radius = length / (2 * angle)
    const down = -0.78 - 0.08 * cover
    const depth = -1.16 + 1.45 * cover
    const projection = (side * x + down * y + depth * z) / (distance * distance)
    const bx = side - projection * x, by = down - projection * y, bz = depth - projection * z
    const unit = radius / Math.hypot(bx, by, bz)
    const arc = arcs[index]
    arc[0] = bx * unit
    arc[1] = by * unit
    arc[2] = bz * unit
    arc[3] = radius * Math.cos(angle)
  }

  function restPalm(hand, sign, raised, lift) {
    hand[0] = sign * 0.71
    hand[1] = -0.066 - sign * 0.018 + lift
    hand[2] = 0.536
    hand[3] = Math.max(0, Math.min(1, (0.71 - raised) * 1.8))
  }

  function rest() {
    clearTimeout(restTimer)
    if (finished || document.hidden || model.eyesCovered) return
    if (model.visible && performance.now() >= model.onDemandUntil) {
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
      handAt = -Infinity
      model.setEyesCovered(false, false)
      canvas.animate([{ transform: 'scale(1)' }, { transform: 'scale(.90)' }], {
        duration: 190, easing: 'ease-out', fill: 'forwards',
      })
      model.setState('done')
      drawFor(1500)
    } else if (reaction === 'failure') {
      const now = performance.now()
      model.setExpr(now - lastFailure > 4500 ? 'surprised' : 'neutral')
      lastFailure = now
      reactionTimer = setTimeout(() => {
        model.setExpr('neutral')
        drawFor(360)
      }, 490)
      drawFor(870)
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
      joints, arcs, poseArm,
      beat: (now) => {
        const phase = (now - handAt) / strokeDuration
        const beat = phase >= 0 && phase < 1 && !model.eyesCovered ? Math.sin(Math.PI * phase) ** 2 : 0
        restPalm(model.officeHands[0], -1, model.s.armL.x, 0.16 * beat)
        restPalm(model.officeHands[1], 1, model.s.armR.x, -0.035 * beat)
        return beat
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
      model.follow = (pose === 'email' || pose === 'typing') && Number.isFinite(x) && Number.isFinite(y)
      if (model.follow) {
        const clamp = (value) => Math.max(-1, Math.min(1, value))
        const bounds = canvas.getBoundingClientRect()
        model.lookAt(bounds.width * (0.5 + 2 * clamp(x)), bounds.height * (0.45 + 2 * clamp(y)))
        if (pose === 'typing') typingImpulse(performance.now())
      } else {
        handAt = lastBeat = -Infinity
        model.lookAt(null)
      }
      // Let the 690 ms cover and 630 ms release settle even after the greeting.
      drawFor(covered ? 860 : 790)
      rest()
    }, options)
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) {
        clearTimeout(restTimer)
        handAt = lastBeat = -Infinity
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

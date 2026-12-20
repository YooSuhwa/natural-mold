  var EXPRS = {
    neutral:   [0, 0, 1.00, 0, 0, 0],
    happy:     [1, 1, 1.00, 0, 1, 0],
    wink:      [0, 1, 1.00, 0, 0, 0],
    focus:     [0, 0, 0.88, 1, 3, 0],
    think:     [0, 0, 0.94, 0, 4, 0],
    surprised: [0, 0, 1.22, 0, 2, 0],
    nervous:   [0, 0, 1.00, 0, 5, 1],
    sad:       [0, 0, 0.94, -1, 6, 0],
    error:     [3, 3, 1.00, 0, 5, 0],
    sleep:     [2, 2, 1.00, 0, 7, 0],
    loading:   [4, 4, 1.00, 0, 3, 0]
  };

  var STATES = {
    idle:  { expr: 'neutral', motion: 'breathe' },
    think: { expr: 'think',   motion: 'tilt' },
    work:  { expr: 'focus',   motion: 'work' },
    listen:{ expr: 'neutral', motion: 'listen' },
    answer:{ expr: 'neutral', motion: 'explain' },
    wait:  { expr: 'nervous', motion: 'wave' },
    done:  { expr: 'happy',   motion: 'hop' },
    error: { expr: 'error',   motion: 'shake' },
    sleep: { expr: 'sleep',   motion: 'sleep' }
  };

  var GESTURES = [
    { key: 'wave', label: '손 인사', duration: 1600 },
    { key: 'finger_heart', label: '손가락 하트', duration: 2850, face: { name:'wink', start:.40, end:.77 } },
    { key: 'cover_eyes', label: '눈 가리기', duration: 4950 },
    { key: 'nod', label: '끄덕이기', duration: 920 },
    { key: 'hop', label: '폴짝', duration: 1120 },
    { key: 'bow', label: '꾸벅 인사', duration: 1650 },
    { key: 'sway', label: '리듬 타기', duration: 2100 },
    { key: 'stretch', label: '기지개', duration: 2260 },
    { key: 'peek', label: '빼꼼', duration: 1720 },
    { key: 'cheer', label: '만세', duration: 1670 },
    { key: 'shiver', label: '부르르', duration: 1250 },
    { key: 'doze', label: '꾸벅 졸기', duration: 2440 },
    { key: 'droop', label: '풀이 죽기', duration: 2350, face: { name:'sad', start:.17, end:.85 } },
    { key: 'hesitate', label: '망설이기', duration: 2460, face: { name:'think', start:.13, end:.83 } },
    { key: 'sigh', label: '한숨 쉬기', duration: 2580, face: { name:'sleep', start:.34, end:.82 } },
    { key: 'sheepish', label: '머쓱해하기', duration: 2220, face: { name:'nervous', start:.20, end:.81 } }
  ];

    'uniform vec4 uOfficeTraits;',

    '  if(uOfficeTraits.w>0.){vec3 cheek=p-vec3(0.,.172,.008);',
    '    float cheekHeight=(p.y-.07)/.36;cheek.x/=1.+.12*exp(-cheekHeight*cheekHeight);',

    '    float side=p.x*p.x/max(.0001,dot(p.xz,p.xz));',
    '    float fullness=.164*smoothstep(-.59,.16,p.y)*side;',
    '    float contour=mix(d-fullness,sdEll(cheek,vec3(.805,.812,.739)),smoothstep(.03,.29,p.y));',
    '    float juvenile=smax(contour,sole,.25);',
    '    return mix(mature,juvenile,uOfficeTraits.w);}',

    '  vec3 goal=vec3(side*.783,.096-.032*uOfficeTraits.w,.95);',

    '  float age=uOfficeTraits.w, frames=uFace>0?1.:0.;',

    '        if(uOfficeTraits.w>0.){float age=uOfficeTraits.w;fp.y+=.077*age;fp.x/=1.+.08*age;',

    this.officeYouth = this.young ? 1 : 0;

  Moldy.prototype._faceAt = function (now) {
    if (this.duoFrame) return this.duoFrame.face || 'neutral';
    if (this.nurseryFrame && this.nurseryFrame.face) return this.nurseryFrame.face;
    if (this.officeAction) return global.MoldyOfficeActions.expression(this.officeAction, this.getOfficePhase(now),this.officeOptions) || 'neutral';
    if (this.gesture && !this.talking && (!this.reduced || this.gesture.key === 'finger_heart')) {
      var action = this.gesture, phase = this.reduced ? .57 : (now - action.start) / action.duration;
      if (action.face && phase >= action.face.start && phase < action.face.end) return action.face.name;
      if (action.moment && action.key === 'bubble') {
        if (phase > .20 && phase < .723) return 'surprised';
        if (phase >= .723 && phase < .873) return 'happy';
      }
      if (phase > 0.18 && phase < 0.84) {
        switch (action.key) {
          case 'gear':
            if (!action.moment) break;
            var kind = action.detail.kind;
            if (kind === 'mug' && phase > .36 && phase < .71) return 'sleep';
            if (kind === 'glasses' && phase > .52 && phase < .72) return 'wink';
            if (kind === 'crown' && phase > .53 && phase < .78) return 'happy';
            break;
          case 'bow': return 'happy';
          case 'stretch': return 'sleep';
          case 'peek': return phase < 0.39 ? 'neutral' : 'wink';
          case 'cheer': return 'happy';
          case 'shiver': return 'nervous';
          case 'doze': return phase < 0.70 ? 'sleep' : 'surprised';
        }
      }
    }
    if (this.expr !== 'neutral' || this.talking) return this.expr;
    if (this.press) return 'surprised';
    var tap = this.reaction, age = tap ? now - tap.start : Infinity;
    if (age >= 920) return this.expr;
    if (age < 165) return 'surprised';
    return Math.abs(tap.x) > 0.4 ? 'wink' : 'happy';
  };

  function beat(time, start, end) {
    var p = (time - start) / (end - start);
    return p > 0 && p < 1 ? Math.pow(Math.sin(Math.PI * p), 2) : 0;
  }

  function ease01(x) {
    x = Math.max(0, Math.min(1, x));
    return x * x * (3 - 2 * x);
  }

  function cheekTouch(p) {
    var reach = ease01((p - .09) / .26) * ease01((.91 - p) / .22);
    var rub = .080 * beat(p, .30, .54) + .058 * beat(p, .52, .73);
    return { index:4, reach:reach, adjust:rub, carry:0 };
  }

  function gearHabitTiming(kind, p) {
    var reach = ease01((p - .10) / .29) * ease01((.86 - p) / .31);
    var settle = ease01(p / .17) * (1 - ease01((p - .35) / .16));
    var nudge = beat(p, .35, .66);
    if (kind === 'mug') {
      var carry = ease01((p - .08) / .35) * ease01((.96 - p) / .27);
      return { reach: ease01((p - .14) / .32) * ease01((.93 - p) / .24), adjust: 0, carry: carry };
    }
    return { reach: reach, adjust: kind === 'glasses' ? -.048 * settle + .017 * nudge : -.165 * settle + .033 * nudge, carry: 0 };
  }

  function gesturePose(action, now) {
    if (!action || action.key === 'cover_eyes') return null;
    var p = Math.max(0, (now - action.start) / action.duration);
    if (p >= 1) return null;
    var pose = { weight: ease01(p / .14) * ease01((1 - p) / .19), margin: 0, left: null, right: null,
      wristL: 0, wristR: 0, tilt: 0, squash: 0, lift: 0, shift: 0, gazeX: 0, gazeY: 0 };
    var stroke, reply;
    switch (action.key) {
      case 'finger_heart': {
        var handSide = action.handSide;
        var reach = ease01((p-.105)/.285) * ease01((.975-p)/.23);
        var pinch = ease01((p-.267)/.20) * ease01((.875-p)/.145);
        var glance = beat(p,.01,.40);
        pose.heartReach = reach; pose.heartPinch = pinch; pose.heartSide = handSide;
        pose.left = handSide < 0 ? .68 : .23-.07*reach;
        pose.right = handSide > 0 ? .38 : .08+.12*reach;
        pose.wristL = handSide < 0 ? 0 : -.13*reach;
        pose.wristR = handSide > 0 ? 0 : .08*reach;
        pose.attention = Math.max(glance,pinch);
        pose.gazeX = handSide*(.53*glance-.045*pinch);
        pose.gazeY = -.28*glance+.07*pinch;
        pose.tilt = handSide*(-.026*glance+.065*pinch);
        pose.squash = -.029*glance+.018*reach-.012*beat(p,.69,.88);
        break;
      }
      case 'gear':
        if (!action.moment) return null;
        var kind = action.detail.kind, timing = gearHabitTiming(kind, p);
        pose.habit = timing;
        timing.index = kind === 'glasses' ? 1 : kind === 'crown' ? 2 : 3;
        stroke = kind === 'mug' ? timing.carry : timing.reach;
        pose.gazeX = (kind === 'mug' ? .33 : -.36) * stroke;
        pose.gazeY = (kind === 'mug' ? -.36 : kind === 'crown' ? .60 : -.11) * stroke;
        pose.tilt = (kind === 'mug' ? .035 : -.033) * stroke;
        pose.squash = -.020 * stroke + (kind === 'mug' ? .025 * beat(p, .39, .67) : 0);
        pose.wristR = kind === 'mug' ? -.075 * stroke : 0;
        break;
      case 'bubble': {
        var seconds = (now - action.start) / 1000;
        var rise = ease01((seconds - .48) / 2.21);
        var visible = ease01((seconds - .33) / .45) * (1 - ease01((seconds - 2.59) / .17));
        pose.weight = 1;
        pose.bubbleX = .407 + .140 * Math.sin(rise * 2.75) - .40 * ease01((rise - .75) / .25);
        pose.bubbleY = -.23 + 1.11 * rise;
        pose.bubbleRadius = (.090 - .025 * ease01((rise - .86) / .14)) * visible;
        var attentive = ease01((seconds - .62) / .42) * (1 - ease01((seconds - 2.95) / .44));
        var elevated = ease01((seconds - 1.05) / 1.56);
        pose.attention = attentive;
        pose.gazeX = attentive * (.89 - .58 * elevated);
        pose.gazeY = attentive * (-.84 + 1.81 * elevated);
        var since = seconds - 2.72;
        pose.wobble = since < 0 ? 0 : Math.sin(since * 18) * Math.exp(-since * 3.9);
        pose.squash = .044 * pose.wobble;
        break;
      }
      case 'wave':
        stroke = Math.sin(p * Math.PI * 4);
        pose.left = 1; pose.right = .18;
        pose.wristL = .32 * stroke; pose.wristR = .08 * Math.sin(p * Math.PI * 4 - .85);
        break;
      case 'nod':
        pose.margin = .055;
        stroke = beat(p, .01, .48) + .53 * beat(p, .44, .90);
        pose.squash = -.082 * stroke; pose.gazeY = -.68 * stroke; pose.tilt = .029 * stroke;
        break;
      case 'hop':
        stroke = beat(p, .12, .68); reply = beat(p, .62, .93);
        pose.lift = .235 * stroke; pose.squash = -.10 * beat(p, 0, .23) + .059 * stroke - .12 * reply;
        pose.left = .62 + .38 * stroke; pose.right = .14 + .84 * stroke;
        pose.wristL = .15 * stroke; pose.wristR = .12 * stroke;
        break;
      case 'bow':
        pose.margin = .060;
        stroke = ease01(p / .42) * ease01((1 - p) / .31);
        pose.squash = -.17 * stroke; pose.gazeY = -.96 * stroke; pose.tilt = .038 * stroke;
        pose.left = .13; pose.right = .08; pose.wristL = -.16 * stroke; pose.wristR = -.13 * stroke;
        break;
      case 'sway':
        pose.margin = .13;
        stroke = Math.sin(4 * Math.PI * p); reply = Math.cos(4 * Math.PI * p);
        pose.tilt = .126 * stroke; pose.shift = .034 * stroke; pose.squash = -.046 * Math.abs(stroke);
        pose.left = .55 + .32 * stroke; pose.right = .46 - .32 * stroke;
        pose.wristL = .19 * reply; pose.wristR = -.17 * reply; pose.gazeX = .52 * stroke;
        break;
      case 'stretch':
        stroke = ease01((p - .09) / .31) * ease01((1 - p) / .24);
        pose.squash = .105 * stroke - .04 * beat(p, 0, .21); pose.gazeY = .65 * stroke;
        pose.tilt = -.054 * stroke; pose.left = .42 + .58 * stroke;
        pose.right = .16 + .82 * ease01((p - .18) / .36); pose.wristL = .20 * stroke; pose.wristR = .17 * stroke;
        break;
      case 'peek':
        stroke = ease01((p - .19) / .25) * ease01((1 - p) / .26);
        pose.squash = -.10 * beat(p, 0, .49); pose.tilt = -.15 * stroke; pose.shift = -.036 * stroke;
        pose.left = .21 + .27 * stroke; pose.right = .09; pose.wristL = .21 * stroke;
        pose.gazeX = -.93 * stroke; pose.gazeY = .25 * stroke;
        break;
      case 'cheer':
        stroke = beat(p, .05, .57) + .82 * beat(p, .47, .99);
        pose.left = .29 + .71 * stroke; pose.right = .25 + .74 * stroke;
        pose.squash = .047 * stroke - .048 * beat(p, .42, .65);
        pose.wristL = .26 * stroke; pose.wristR = .24 * stroke; pose.gazeY = .44 * stroke;
        break;
      case 'shiver':
        pose.margin = .06;
        stroke = Math.sin(p * Math.PI * 12) * (1 - .42 * p);
        pose.shift = .031 * stroke; pose.tilt = -.059 * stroke; pose.squash = -.057;
        pose.left = .38; pose.right = .29; pose.wristL = -.31 * stroke; pose.wristR = .25 * stroke;
        break;
      case 'doze':
        stroke = ease01(p / .59) * ease01((.77 - p) / .09); reply = beat(p, .65, .94);
        pose.tilt = .134 * stroke - .065 * reply; pose.squash = -.109 * stroke + .040 * reply;
        pose.gazeY = -.69 * stroke + .40 * reply; pose.left = .21 + .56 * reply; pose.right = .06 + .30 * reply;
        pose.wristL = -.13 * stroke; pose.wristR = -.09 * stroke;
        break;
      case 'droop':

        stroke = ease01((p - .13) / .43);
        pose.gazeY = -.96 * ease01(p / .31); pose.gazeX = -.19 * stroke;
        pose.squash = -.143 * stroke; pose.tilt = .077 * stroke; pose.shift = .018 * stroke;
        pose.left = .75 - .74 * ease01((p - .08) / .35);
        pose.right = .14 + .13 * beat(p, .02, .34) - .13 * ease01((p - .25) / .29);
        pose.wristL = -.22 * stroke; pose.wristR = -.16 * stroke;
        break;
      case 'hesitate':

        stroke = beat(p, .07, .45); reply = beat(p, .49, .84);
        pose.left = .22 + .48 * stroke - .10 * reply; pose.right = .11 + .42 * reply;
        pose.wristL = -.16 * stroke + .09 * reply; pose.wristR = .18 * reply;
        pose.tilt = -.106 * stroke + .075 * reply; pose.shift = -.042 * stroke + .028 * reply;
        pose.gazeX = -.83 * beat(p, .01, .41) + .79 * beat(p, .41, .81);
        pose.gazeY = -.37 * (1 - .65 * stroke); pose.squash = -.053 - .023 * reply;
        break;
      case 'sigh':

        stroke = ease01((p - .04) / .25) * ease01((.60 - p) / .24);
        reply = ease01((p - .35) / .38);
        pose.squash = .092 * stroke - .123 * reply; pose.tilt = -.029 * stroke + .047 * reply;
        pose.gazeY = .42 * stroke - .65 * reply; pose.left = .50 + .34 * stroke - .46 * reply;
        pose.right = .15 + .47 * stroke - .13 * reply;
        pose.wristL = .13 * stroke - .12 * reply; pose.wristR = .14 * stroke - .12 * reply;
        break;
      case 'sheepish':
        pose.habit = cheekTouch(p);
        stroke = pose.habit.reach;
        pose.left = .75; pose.right = .095 + .23 * beat(p, .14, .52);
        pose.wristR = .22 * beat(p, .22, .59) - .12 * beat(p, .61, .88);
        pose.gazeX = .78 * stroke; pose.gazeY = -.48 * stroke;
        pose.tilt = .101 * stroke; pose.squash = -.069 * stroke; pose.shift = .019 * stroke;
        break;
    }
    return pose;
  }

  var privacyCloseMs = 690, privacyOpenMs = 630;
  function privacyAmount(track, target, now, travel, reduced) {
    var value = track.duration ? track.from + (track.to-track.from)*ease01((now-track.at)/track.duration) : track.to;
    if (reduced) {
      track.to = target; track.duration = 0;
      return target;
    }
    if (track.to !== target) {
      track.from = value; track.to = target; track.at = now;
      track.duration = travel*Math.sqrt(Math.abs(target-value));
    } else if (now >= track.at+track.duration) track.duration = 0;
    return value;
  }
  function updatePrivacy(model, now) {
    var demo = model.gesture && model.gesture.key === 'cover_eyes' ? model.gesture : null;
    var elapsed = demo ? now-demo.start : 0;
    var guard = model.eyesCovered || !!demo && elapsed < demo.duration-privacyOpenMs;
    var peek = guard && (model.eyesCovered ? model.passwordRevealed : !model.reduced && elapsed >= 1910 && elapsed < 2930);
    var amount = privacyAmount(model.privacyCover,guard ? 1 : 0,now,guard ? privacyCloseMs : privacyOpenMs,model.reduced);
    var glance = privacyAmount(model.privacyReveal,peek ? 1 : 0,now,peek ? 450 : 480,model.reduced);
    var pose = model.privacyPose;
    pose.cover = ease01((amount-.12)/.88);
    pose.reveal = glance*ease01((amount-.45)/.55);
    pose.lids = ease01(amount/.35)*(1-.70*ease01((pose.reveal-.18)/.77));
    pose.dip = ease01((amount-.04)/.83);
    pose.moving = model.privacyCover.duration > 0 || model.privacyReveal.duration > 0;
    return pose;
  }

    var still = this.reduced ? 0 : 1, mo = office ? 'breathe' : this.motion;

    var young = this.nursery==null && (office ? this.officeOptions.young : this.young) ? 1 : 0;
    this.officeYouth += (young-this.officeYouth)*officeBlend;
    if (this.officeYouth < .001) this.officeYouth=0;
    gl.uniform4f(u.uOfficeTraits, pose && pose.leafCue || 0,
      pose && pose.palmPress ? pose.palmPress[0] : 0,
      pose && pose.palmPress ? pose.palmPress[1] : 0, this.officeYouth);

    var act = Math.max(0, (now - this.actingAt) / 1000), workT = act % 1.96;
    var leftBeat = beat(workT, 0.04, 0.51) + 0.74 * beat(workT, 0.92, 1.31);
    var rightBeat = beat(workT, 0.43, 0.89) + 0.53 * beat(workT, 1.24, 1.64);
    var speech = Math.max(0, (now - this.speakingAt) / 1000), phrase = speech % 2.65;
    var explain = speaking || mo === 'explain', gesture = beat(phrase, 0.04, 0.90) + 0.64 * beat(phrase, 1.08, 1.87);

    var tx = 0, ty = 0, look = this.lookPt && now - this.lookPt.at < 3000 ? this.lookPt : null;
    if (this.follow && (look || (pointer.active && now - pointer.at < 3000))) {
      var r = this.canvas.getBoundingClientRect(), px = look ? look.x : pointer.x, py = look ? look.y : pointer.y;
      var dx = px - (r.left + r.width / 2), dy = py - (r.top + r.height * 0.42);
      var reach = Math.max(r.width, 220) * 1.6;
      tx = Math.max(-1, Math.min(1, dx / reach)); ty = Math.max(-1, Math.min(1, -dy / reach));
    }
    var tap = this.reaction, age = tap ? (now - tap.start) / 1000 : Infinity;
    var contact = this.press || (age < 0.92 ? tap : null);
    var recoil = age < 0.92 ? Math.sin(Math.PI * Math.min(1, age / 0.34)) * Math.exp(-3 * age) : 0;
    if (contact && !this.reduced) { tx = contact.x * 0.85; ty = -contact.y * 0.65; }
    if (this.reduced) { tx = 0; ty = 0; }
    if (mo === 'tilt') { tx = tx * 0.30 + 0.49; ty = ty * 0.30 + 0.52 + 0.08 * still * beat(act % 3.2, 0.6, 1.55); }
    if (mo === 'work') { tx = tx * 0.26 + 0.15 * (rightBeat - leftBeat) * still; ty = ty * 0.26 - 0.32; }
    if (explain) { tx *= 0.48; ty = ty * 0.48 + 0.035 * gesture * still; }
    if (mo === 'sleep') { tx = 0; ty = -0.25; }
    if (pose) {
      if (pose.attention) { tx *= 1 - pose.attention; ty *= 1 - pose.attention; }
      tx = Math.max(-1, Math.min(1, tx + pose.gazeX * pose.weight));
      ty = Math.max(-1, Math.min(1, ty + pose.gazeY * pose.weight));
    }
    if (privacy.dip || this.eyesCovered) {
      tx = .74*privacy.reveal; ty = -.18*privacy.dip + .67*privacy.reveal;
    }
    s.gx.t = tx; s.gy.t = ty;

    var phase = (t % 3.8) / 3.8;
    var breath = phase < 0.34 ? phase / 0.34 : Math.max(0, (0.90 - phase) / 0.56);
    breath = breath * breath * (3 - 2 * breath);
    var sq = 1 + breath * 0.014 * still, tilt = 0, shake = 0;
    if (mo === 'work') { sq = 1.005 - 0.017 * (leftBeat + rightBeat); tilt = 0.027 * (rightBeat - leftBeat); }
    else if (mo === 'tilt') tilt = -0.071 - 0.018 * beat(act % 3.2, 0.6, 1.55);
    else if (mo === 'listen') tilt = 0.025;
    if (explain) { sq -= 0.011 * gesture; tilt = 0.024 * gesture; }
    else if (mo === 'sleep') { sq = 0.975 + Math.sin(t * 1.1) * 0.015; tilt = 0.035; }
    if (now < this.shakeUntil && !this.reduced) shake = Math.sin(t * 46) * 0.035 * ((this.shakeUntil - now) / 500);
    if (this.reduced) { sq = mo === 'sleep' ? 0.975 : 1; tilt = mo === 'tilt' ? -0.07 : mo === 'sleep' ? 0.035 : 0; }
    if (!this.reduced && contact) {
      sq += this.press ? -0.065 : recoil * 0.038;
      tilt += contact.x * (this.press ? -0.066 : recoil * 0.04);
    }
    if (pose) {
      sq += pose.squash * pose.weight;
      tilt += pose.tilt * pose.weight;
      if (!office) shake += pose.shift * pose.weight;
    }
    this.officeShift += ((office && pose ? pose.shift : 0) - this.officeShift) * officeBlend;
    if (Math.abs(this.officeShift) < .0001) this.officeShift = 0;
    shake += this.officeShift;
    s.hop.t = pose ? pose.lift * pose.weight : 0;
    if (this.loginPosture && !this.reduced) {
      var reading = 1-privacy.dip;
      sq -= .013*Math.max(0,-s.gy.x)*reading;
      tilt -= .028*s.gx.x*reading;
    }
    s.squash.t = sq-.030*privacy.dip;
    s.tilt.t = tilt-.024*privacy.dip+.071*privacy.reveal;

    var both = !this.reduced && now < this.bothUntil;
    var aL = 1, aR = 0, angL = Math.sin(t * 1.6) * 0.045 * still, angR = Math.sin(t * 1.3 + 1.1) * 0.06 * still;
    if (this.loginPosture) {
      var typingBeat = this.loginPosture.beat(now);
      aL = .12+.36*typingBeat; aR = .07;
      angL = -.085+.14*typingBeat; angR *= .20;
      if (pose && this.gesture?.key === 'wave') {
        angL += .13 * pose.weight;
        pose.wristL *= .60;
      }
    }
    if (mo === 'tilt') { aL = 0.64; aR = 0.06; angL = 0.045 * beat(act % 3.2, 0.6, 1.55); angR *= 0.32; }
    else if (mo === 'work') {
      aL = 0.22 + 0.25 * leftBeat * still; aR = 0.19 + 0.24 * rightBeat * still;
      angL = 0.07 - 0.17 * leftBeat; angR = 0.04 - 0.16 * rightBeat;
    }
    else if (mo === 'listen') { aL = 0.44; aR = 0.08; angL *= 0.55; angR *= 0.45; }
    else if (mo === 'wave') { angL = Math.sin(t * 9) * 0.22; aR = 0.12; }
    else if (mo === 'shake') { aL = 0.05; aR = 0.05; }
    else if (mo === 'sleep') { aL = 0; aR = 0; angL = 0; angR = 0; }
    if (explain) {
      aL = 0.64 + 0.20 * gesture * still; aR = 0.14 + 0.21 * beat(phrase, 0.70, 1.52) * still;
      angL = 0.13 * gesture; angR = -0.08 * beat(phrase, 0.70, 1.52);
    }
    if (both) { aL = 1; aR = 1; angL = Math.sin(t * 10) * 0.2; angR = Math.sin(t * 10 + 1.2) * 0.2; }
    if (pose) {
      if (pose.left !== null) aL += (pose.left - aL) * pose.weight;
      if (pose.right !== null) aR += (pose.right - aR) * pose.weight;
      angL += pose.wristL * pose.weight; angR += pose.wristR * pose.weight;
    }

    if (contact && !this.reduced) {
      var lean = (contact.x + 1) * 0.5;
      var gather = this.press ? 0.85 : Math.pow(1 - age / 0.92, 2);
      aL += (0.47 + lean * 0.35 - aL) * gather;
      aR += (0.25 + lean * 0.63 - aR) * gather;
      angL += recoil * (0.09 + (1 - lean) * 0.4);
      angR -= recoil * (0.08 + lean * 0.32);
    }
    if (holding && !(office && pose.palmR)) {
      aR = 0;
      var heldBeat = mo === 'work' ? (this.look.hand === 'pencil' || this.look.hand === 'wrench' ? 0.14 : 0.045) * rightBeat :
        explain ? 0.065 * gesture : Math.sin(t * 1.5) * 0.05;
      if (pose) heldBeat += pose.wristR * pose.weight * .36;
      angR = (heldBeat
        + (contact ? (this.press ? 0.16 : recoil * 0.24) : 0)) * still;
    }
    if (this.reduced) { angL = office && pose ? pose.wristL : 0; angR = office && pose ? pose.wristR : 0; }
    var wristK = this.reduced ? 1 : 1 - Math.exp(-dt * 24);
    this.wristL += (angL - this.wristL) * wristK; this.wristR += (angR - this.wristR) * wristK;
    angL = this.wristL; angR = this.wristR;
    var activeArms = explain || mo === 'wave' || mo === 'work' || both || contact || !!pose;
    var drive = activeArms && !this.reduced ? 0.23 * angL - 0.14 * angR : 0;
    s.squash.t -= 0.16 * Math.abs(drive);
    s.armL.t = aL; s.armR.t = aR; s.hold.t = holding ? 1 : 0;

    gl.uniform1f(u.uEyeS, this.eyeS + .16*this.officeYouth + (this.nurseryFrame ? .42 * this.nurseryFrame.proportions[1] : 0)); gl.uniform1f(u.uSweat, c01(this.sweat)); gl.uniform1f(u.uBrow, this.brow); gl.uniform1f(u.uDim, this.dim);

  Moldy.prototype.setYoung = function (value) {
    if (this.young === !!value) return this;
    this.young=!!value;
    if (this.officeOptions) this.officeOptions.young=this.young;
    this._flatFace(); this._kick();
    return this;

  Moldy.prototype.gearHabit = function (slot) {
    if (slot === undefined) return this.gearHabit('hat') || this.gearHabit('face') || this.gearHabit('hand');
    var id = this.look[slot];
    if (slot === 'hat' && id === 'crown') return 'crown';
    if (slot === 'hand' && id === 'mug') return 'mug';
    if (slot !== 'face') return null;
    if (id === 'glasses' || id === 'sunglasses') return 'glasses';

    if (id === 'watchmaker' || id === 'lapidary') return null;
    var item = global.MoldyWardrobe && global.MoldyWardrobe.get('face', id);
    return item && item.options.framesEyes ? 'glasses' : null;
  };

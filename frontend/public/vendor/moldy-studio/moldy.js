/*
 * moldy.js — 몰디 3D 렌더러
 * WebGL2 한 장(사각형 하나)에 SDF 레이마칭으로 젤리 몸체·양손·표정·소품을 그린다.
 * 외부 라이브러리·이미지·모델 파일을 쓰지 않는다. WebGL2가 없으면 같은 look을 2D SVG로 그린다.
 * 정면 모습은 기준 그림(몰디 8종)의 비율을 따른다: 키와 폭이 같은 젤리 방울, 얼굴은 위쪽 3분의 1.
 *
 *   const m = new Moldy(canvas, { look: { tint:'#97e1ca', top:'sprout' }, expr:'neutral' });
 *   m.setLook({ hat:'beret' });  m.setExpr('happy');  m.setState('think');  m.destroy();
 */
(function (global) {
  'use strict';

  var TOPS = { none: 0, sprout: 1, flower: 2, antenna: 3 };
  var HATS = { none: 0, headphones: 1, hardhat: 2, beret: 3, crown: 4, chef: 5 };
  var FACES = { none: 0, glasses: 1, sunglasses: 2 };
  var NECKS = { none: 0, bowtie: 1, scarf: 2 };
  var HANDS = { none: 0, mug: 1, pencil: 2, wrench: 3, laptop: 4 };

  // 표정: [왼눈, 오른눈, 눈 크기, 눈썹(-1 실망 · 0 없음 · 1 집중), 입, 땀]
  // 눈 0 점 · 1 웃는 호(^) · 2 감은 호(‿) · 3 X · 4 고리
  // 입 0 미소 · 1 활짝 · 2 오 · 3 일자 · 4 한쪽으로 다문 입 · 5 물결 · 6 시무룩 · 7 작은 타원
  // 표정이 바뀌면 모양별 가중치가 부드럽게 옮겨 가며 섞인다(SDF 보간).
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

  // 에이전트 상태 → 표정·움직임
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

  // One-shot motions sit on top of the current conversation pose; durations include recovery.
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

  var DEFAULT_LOOK = { tint: '#97e1ca', top: 'sprout', hat: 'none', face: 'none', neck: 'none', hand: 'none' };

  var opticalBytes; // lazily decoded once; texture belongs to each WebGL context
  var VERT = '#version 300 es\nin vec2 a;out vec2 v;void main(){v=a;gl_Position=vec4(a,0.,1.);}';

  // Both the raymarched jelly and the wardrobe meshes use this exact camera.
  var Nursery = global.MoldyNursery;
  var Seed = Nursery && global.MoldyNurserySeed;
  // A fixed shot lets the viewer see the actor lift and land. The tabletop shot also
  // exposes the top of the keys and the page, without rotating the user's chosen angle.
  // Camera rise, focus height, framing scale, and horizontal focus (X, Z).
  var officeShots = {
    standing: [.42, .31, 1.065, 0, 0], seated: [1.04, .235, 1.08, 0, .055],
    tabletop: [2.02, .225, 1.12, 0, .18], keyboard: [3.28, .165, 1.12, 0, .21],
    garden: [1.42, .22, 1.14, .08, .12], greeting: [.56, .42, 1.14, 0, .075],
    deskNotice: [3.28,.247,1.20,0,.21],
    cushion: [.92, .31, 1.16, 0, .22],
    optics: [.62, .315, 1.18, .18, .18], extended: [.58, .335, 1.16, 0, 0],
    wide: [.50, .28, 1.23, 0, 0], jumping: [.55, .46, 1.22, 0, 0],
    forehand: [.64, .32, 1.23, .16, .10],
    lounge: [1.05, .24, 1.16, 0, -.16], massage: [1.25, .17, 1.18, 0, -.02]
  };
  function officeShot(spec, stage) {
    if (spec.key === 'massage') return officeShots.massage;
    if (spec.key==='leaf_notice' && stage==='desk') return officeShots.deskNotice;
    if (stage === 'desk' || spec.key === 'type' || spec.key === 'cup_rest') return officeShots.keyboard;
    if (spec.key === 'pod_hug') return officeShots.cushion;
    if (stage === 'lounge' || spec.key === 'recline') return officeShots.lounge;
    if (spec.key === 'peek') return officeShots.optics;
    if (spec.key === 'operate' || spec.key === 'read' || spec.key === 'bookmark') return officeShots.tabletop;
    if (spec.key === 'water_plant') return officeShots.garden;
    if (spec.key === 'palm_tap' || spec.key === 'leaf_notice' || spec.key === 'dew_catch') return officeShots.greeting;
    if (spec.support || spec.key === 'sip') return officeShots.seated;
    if (spec.key === 'point' || spec.key === 'collapse') return officeShots.wide;
    if (spec.key === 'celebrate') return officeShots.jumping;
    if (spec.key === 'swing') return officeShots.forehand;
    if (spec.key === 'run' || spec.key === 'stretch') return officeShots.extended;
    return officeShots.standing;
  }
  var CAMERA = [
    Nursery ? 'uniform vec4 uNurseryCamera;' : '',
    'uniform vec2 uOrbit;', // Camera azimuth as (sin, cos); gaze stays in body space.
    'uniform vec2 uPortraitFraming;',
    'uniform vec4 uOfficeCamera;', // Blend, camera rise, look-at height, fixed framing.
    'uniform vec2 uOfficeFocus;',
    'void moldyCamera(out vec3 ro,out vec3 f,out vec3 rt,out vec3 up,out float scale,out float lateral){',
    // The artwork is off-centre in front view. At oblique angles frame the full hand/prop silhouette.
    '  float turned=smoothstep(0.,0.78,length(uOrbit-vec2(0.,1.)));',
    '  vec3 ta=vec3(mix(-0.092,0.05*uHold,turned),0.315,0.12*uHold*turned);',
    '  ta.y+=0.64*max(0.,uSquash-1.032)+0.12*uHop;',
    '  ta=mix(ta,vec3(uOfficeFocus.x,uOfficeCamera.z,uOfficeFocus.y),uOfficeCamera.x);',
    Nursery ? '  ta.xy+=uNurseryCamera.wx;' : '',
    '  ro=ta+vec3(CAMD*uOrbit.x,1.42-ta.y+uOfficeCamera.x*uOfficeCamera.y,CAMD*uOrbit.y);',
    Nursery ? '  ro.y+=uNurseryCamera.y;' : '',
    '  f=normalize(ta-ro);rt=normalize(cross(f,vec3(0.,1.,0.)));up=cross(rt,f);',
    '  float frame=uPortraitFraming.x;',
    '  frame*=1.+0.04*uFaceCompact;', // 작은 무대에서도 쉬는 손끝에 한 픽셀 정도 여백을 둔다.
    '  frame*=1.+turned*(0.095+0.11*uHold);',
    '  frame=mix(frame,uOfficeCamera.w*(1.+.045*turned),uOfficeCamera.x);',
    Nursery ? '  frame*=1.+uNurseryCamera.z;' : '',
    '  scale=ZOOM*frame;lateral=(1.-uOfficeCamera.x)*uOrbit.y*uPortraitFraming.y;',
    '}'
  ].join('\n');
  var WardrobeRenderer = global.MoldyWardrobe && global.MoldyWardrobeRenderer;
  var FRAG = [
    '#version 300 es',
    'precision highp float;',
    'in vec2 v; out vec4 o;',
    'uniform float uTime,uPx,uBlink,uSquash,uTilt,uHop,uShake,uArmL,uArmR,uAngL,uAngR,uHold,uEyeS,uSweat,uBrow,uDim,uSproutBend;',
    'uniform float uEL[5];uniform float uER[5];uniform float uMW[8];',
    'uniform vec2 uGaze;uniform float uGelLean,uFaceCompact;',
    'uniform vec3 uPalmL,uPalmR;uniform vec4 uOfficeL,uOfficeR;uniform vec3 uOfficeTransform;', // pitch, scale, weight on floor or seat
    'uniform vec4 uOfficeActing;', // office blend, softness of the mouth, upper lid, upper-body turn in radians
    'uniform vec4 uOfficeTraits;', // listening leaf, left/right contact pressure, juvenile cheeks
    'uniform float uSharedScene;', // shared room supplies its own ground and seat contact shadows
    'uniform bool uHeroPortrait,uPropGrip;uniform vec4 uHeroIndex;', // local fingertip offset from the left palm, extension
    'uniform vec3 uShoulderL,uShoulderR;', // meeting and doorway shoulders follow the reach along the body
    'uniform vec4 uOfferWrist;', // local wrist and directional grip weight for the envelope presenter
    'uniform vec4 uMassageFace;', // eyelid closure, pursed exhale, cheek lift, commute sigh
    'uniform vec3 uFingerHeart;', // forward reach, crossed fingertips, free side (-1 or +1)
    'uniform vec4 uLoginArcL,uLoginArcR;',
    'uniform float uPrivacyCover,uPrivacyReveal;', // cupped hands, then a one-handed glance away
    'uniform vec4 uHabit;', // kind, free palm reach, frame lift/crown angle, mug lift
    'uniform vec3 uBubble;', // Jelly-local centre (x,y) and air-pocket radius; zero during ordinary use.
    'uniform vec3 uTint;uniform sampler2D uGelOptics;',
    Nursery ? Nursery.uniforms : '',
    Nursery ? 'uniform float uNurseryProgress;uniform vec4 uNurserySeed,uNurseryCrown;uniform float uNurseryBladeHeight;' : '',
    'uniform int uTop,uHat,uFace,uNeck,uHand;uniform float uHandVisibility;',
    // 몸체 치수: 바닥 BASE, 아래 구(CY0, R1)에서 위 구(CY0+BH, R2)로 좁아지는 둥근 원뿔. 꼭대기 TOP.
    'const float BASE=-0.586, OFFICE_PIVOT=-0.60;const float CAMD=16.0;const float ZOOM=0.0748;const float CY0=-0.35;const float BH=0.622;const float R1=0.795;const float R2=0.705;const float TOP=0.977;',
    'const vec2 EYE=vec2(0.216,0.546);const float MOUTHY=0.387;',
    // 요리사 모자일 때 머리 위 장식의 자리: 밑동 TOPC, 기울기 TOPA, 크기 TOPS
    'const vec2 TOPC=vec2(-0.30,0.905);const float TOPA=0.30;const float TOPS=0.80;',
    'mat2 rot(float a){float c=cos(a),s=sin(a);return mat2(c,-s,s,c);}',
    'float smin(float a,float b,float k){float h=clamp(.5+.5*(b-a)/k,0.,1.);return mix(b,a,h)-k*h*(1.-h);}',
    'float smax(float a,float b,float k){return -smin(-a,-b,k);}',
    'float sdSphere(vec3 p,float r){return length(p)-r;}',
    'float sdEll(vec3 p,vec3 r){float k0=length(p/r);float k1=length(p/(r*r));return k0*(k0-1.)/k1;}',
    'float sdCap(vec3 p,vec3 a,vec3 b,float r){vec3 pa=p-a,ba=b-a;float h=clamp(dot(pa,ba)/dot(ba,ba),0.,1.);return length(pa-ba*h)-r;}',
    'float sdCap2(vec3 p,vec3 a,vec3 b,float r1,float r2){vec3 pa=p-a,ba=b-a;float h=clamp(dot(pa,ba)/dot(ba,ba),0.,1.);return length(pa-ba*h)-mix(r1,r2,h);}',
    'float sdTorus(vec3 p,float R,float r){vec2 q=vec2(length(p.xy)-R,p.z);return length(q)-r;}',
    'float sdTorusY(vec3 p,float R,float r){vec2 q=vec2(length(p.xz)-R,p.y);return length(q)-r;}',
    'float sdCyl(vec3 p,float r,float h){vec2 d=abs(vec2(length(p.xz),p.y))-vec2(r,h);return min(max(d.x,d.y),0.)+length(max(d,0.));}',
    'float sdBox(vec3 p,vec3 b,float r){vec3 q=abs(p)-b;return length(max(q,0.))+min(max(q.x,max(q.y,q.z)),0.)-r;}',
    'float sdBody(vec3 p){',
    '  vec2 q=vec2(length(p.xz),p.y-CY0);',
    '  float b=(R1-R2)/BH;float a=sqrt(1.-b*b);',
    '  float k=dot(q,vec2(-b,a));',
    '  float d=k<0.?length(q)-R1:(k>a*BH?length(q-vec2(0.,BH))-R2:dot(q,vec2(a,b))-R1);',
    '  float sole=BASE-p.y;',
    // A planted jelly can lean over its sole. Bring the support plane back
    // through the body's pitch and squash before rounding the underside.
    '  if(uOfficeTransform.z>0. && uOfficeTransform.x!=0.){',
    '    float soleHeight=BASE+uHop-OFFICE_PIVOT;',
    '    float depth=(rot(uGaze.x*.30*.14)*p.xz).y*inversesqrt(uSquash);',
    '    vec2 upright=rot(-uOfficeTransform.x)*vec2((p.y-BASE)*uSquash+soleHeight,depth);',
    '    sole=mix(sole,(soleHeight-upright.x)/uSquash,uOfficeTransform.z);',
    '  }',
    '  float mature=smax(d,sole,0.25);',
    // The hatchling has a round rump, full cheeks and a domed forehead. Its shoulders grow in later.
    Nursery ? '  if(uNurseryForm.y>0.){' : '',
    Nursery ? '    vec3 b=p-vec3(0.,.19,.006);float height=(p.y-.015)/.38;float cheek=exp(-height*height);' : '',
    Nursery ? '    b.x/=1.+.135*cheek;b.z-=.050*cheek;float juvenile=sdEll(b,vec3(.807,.792,.73));' : '',
    Nursery ? '    return mix(mature,smax(juvenile,BASE-p.y,.11),uNurseryForm.y);}' : '',
    '  if(uOfficeTraits.w>0.){vec3 cheek=p-vec3(0.,.172,.008);',
    '    float cheekHeight=(p.y-.07)/.36;cheek.x/=1.+.12*exp(-cheekHeight*cheekHeight);',
    // Both ages settle onto the same rounded base. The young cheeks and dome
    // take over gradually above it, so the sides flow into the supporting belly.
    '    float side=p.x*p.x/max(.0001,dot(p.xz,p.xz));',
    '    float fullness=.164*smoothstep(-.59,.16,p.y)*side;',
    '    float contour=mix(d-fullness,sdEll(cheek,vec3(.805,.812,.739)),smoothstep(.03,.29,p.y));',
    '    float juvenile=smax(contour,sole,.25);',
    '    return mix(mature,juvenile,uOfficeTraits.w);}',
    '  return mature;',
    '}',
    // y 높이에서 몸체의 가로 반지름(소품을 표면에 붙일 때 쓴다)
    'float bodyR(float y){float h=clamp((y-CY0)/BH,0.,1.);float r=mix(R1,R2,h);float dy=y-(CY0+BH*h);return sqrt(max(r*r-dy*dy,0.0001));}',
    'vec2 U(vec2 a,vec2 b){return a.x<b.x?a:b;}',
    Seed ? Seed.geometry : '',
    'float eyewearZ(){return sqrt(max(0.,pow(bodyR(EYE.y),2.)-0.06))+0.057;}',
    'vec3 beretSpace(vec3 p){p-=vec3(.17,.943,0.);p.xy=rot(-.245)*p.xy;return p;}',
    'vec3 chefSpace(vec3 p){p-=vec3(.155,.935,0.);p.xy=rot(-.105)*p.xy;return p;}',
    'vec3 unseatGlasses(vec3 p){if(uHabit.x==1.)p-=vec3(0.,uHabit.z,-0.3*uHabit.z);return p;}',
    'vec3 eyewearSpace(vec3 p,float side){',
    '  vec3 q=vec3((p.x-0.015)*side-0.235,p.y-EYE.y-0.044,p.z-eyewearZ());',
    '  q.xz=rot(-0.36)*q.xz;return q;',
    '}',
    'float eyewearOutline(vec2 p,int face){',
    '  if(face==1)return length(p*vec2(1.,1.075))-0.178;',
    '  p.y-=0.058*p.x;',
    '  float corner=mix(0.100,0.051,smoothstep(-0.08,0.09,p.y));',
    '  vec2 b=abs(p)-vec2(0.184+0.160*p.y,0.125)+corner;',
    '  return length(max(b,0.))+min(max(b.x,b.y),0.)-corner;',
    '}',
    // Intersect the bounded, curved lens. Extending a flat-lens approximation at grazing angles
    // can otherwise paint a second, detached lens on the far side of the character.
    'float lensIntersection(vec3 a,vec3 b,int face,out vec3 q,out float edge){',
    '  vec3 ray=b-a;float A=0.24*dot(ray.xy,ray.xy);',
    '  float B=ray.z+0.48*dot(a.xy,ray.xy),C=a.z-0.006+0.24*dot(a.xy,a.xy);',
    '  vec2 roots;',
    '  if(A<1e-7){if(abs(B)<1e-7)return 1e6;roots=vec2(-C/B);}',
    '  else{float disc=B*B-4.*A*C;if(disc<0.)return 1e6;',
    '    float v=-0.5*(B+(B<0.?-1.:1.)*sqrt(disc));',
    '    roots=abs(v)<1e-7?vec2(-0.5*B/A):vec2(v/A,C/v);',
    '    roots=vec2(min(roots.x,roots.y),max(roots.x,roots.y));}',
    '  for(int j=0;j<2;j++){float f=roots[j],t=CAMD-1.36+1.63*f;',
    '    if(t<CAMD-2.||t>CAMD+2.2)continue;q=a+ray*f;edge=eyewearOutline(q.xy,face);',
    '    if(edge<0.)return t;}return 1e6;',
    '}',
    // 밑동은 머리에 박고 윗부분만 휘도록 한다. 헤드폰일 때는 띠보다 앞에 단다.
    'vec3 crownLocal(vec3 p,vec3 actorP){',
    '  if(uHat==5)p.xy=rot(TOPA)*(p.xy-TOPC)/TOPS+vec2(0.02,0.95);',
    '  if(uHat==1){p.z-=0.18;p.y-=0.012;}',
    Nursery ? '  if(uNurseryForm.y>0. && uTop==1){p=mix(p,actorP,uNurseryCrown.w);' : '',
    Nursery ? '    vec3 root=vec3(.044,uNurseryCrown.z,0.);p=vec3(.044,.938,0.)+(p-root)/uNurseryCrown.xyx;}' : '',
    '  p.x-=uSproutBend*(uTop==3?0.35:1.)*max(0.,p.y-0.95);return p;',
    '}',
    // 잎맥을 따라 양쪽 면이 부드럽게 접힌다. x축은 두 잎 모두 가지에서 바깥쪽을 향한다.
    'vec3 blade(vec3 q,bool right){',
    '  float ear=uOfficeTraits.x;',
    '  if(ear!=0.){vec2 fork=vec2(.093,1.142);float lead=(right==(ear>0.))?1.:.14;',
    '    q.xy=fork+rot(ear*.48*lead)*(q.xy-fork);}',
    Nursery ? '  if(uNurseryForm.y>0.)q.y=1.142+(q.y-1.142)*uNurseryCrown.y/uNurseryBladeHeight;' : '',
    Seed ? '  q=nurseryBladePose(q,right);' : '',
    Nursery ? '  if(uNurseryForm.y>0.){vec3 fork=vec3(.093,1.142,0.);q-=fork;q.xy=rot((right?.26:-.145)*uNurseryForm.y)*q.xy;q+=fork;}' : '',
    '  vec3 b=q-(right?vec3(0.257,1.211,-0.011):vec3(-0.047,1.201,0.013));',
    '  b.xy=rot(right?0.47:-0.53)*b.xy;if(!right)b.x=-b.x;',
    '  float u=clamp(0.5+b.x/(right?0.404:0.353),0.,1.);',
    '  b.y-=0.024*4.*u*(1.-u)+(right?-0.10:0.07)*uSproutBend*u*u;',
    // 두 잎이 서로 다른 각도로 비틀리며, 접힌 면은 밑동에서 시작해 끝에서 펴진다.
    '  b.yz=rot((right?-0.12:0.20)+(right?0.53:-0.44)*u+0.11*uSproutBend*u)*b.yz;',
    '  b.z-=(right?-0.034:0.025)*u+0.028*4.*u*(1.-u);',
    '  return b;',
    '}',
    'float leafSdf(vec3 b,float len){',
    '  float u=clamp(0.5+0.5*b.x/len,0.,1.);',
    '  float width=0.112*(0.64+0.40*smoothstep(0.,0.52,u)-0.13*smoothstep(0.68,1.,u));',
    '  float crease=b.y+0.011*(1.-u)*(1.-2.*u);',
    '  b.z-=0.024*(1.-smoothstep(0.64,1.,u))*(1.-exp(-crease*crease/0.00094));',
    '  return sdEll(b,vec3(len,width,0.066-0.015*u));',
    '}',
    // 손끝 위치. 팔은 어깨를 축으로 돌며 내려간 자세(0)에서 든 자세(1)로 간다. 물건을 들면 오른손은 몸 앞으로 온다.
    'vec3 shL(){return uShoulderL.x<0.?uShoulderL:vec3(-mix(0.715,0.70,uArmL),mix(0.20,0.28,uArmL),0.10);}',
    'vec3 shR(){return uShoulderR.x>0.?uShoulderR:mix(vec3(mix(0.715,0.70,uArmR),mix(0.17,0.20,uArmR),0.10),vec3(0.70,0.04,0.26),uHold);}',
    'vec3 tipL(){return uPalmL;}vec3 tipR(){return uPalmR;}',
    // 물건과 손바닥을 같은 손목 좌표계에 둔다. 가볍게 까딱여도 손잡이가 손을 벗어나지 않는다.
    'vec3 gripLocal(vec3 q){q.xy=rot(-uAngR*0.65)*q.xy;q.yz=rot(uAngR*0.30)*q.yz;return q;}',
    'vec3 heldObjectSpace(vec3 q){if(uHandVisibility>=1.)return q;',
    '  return (q+vec3(.44,.095,.68)*(1.-uHandVisibility))/mix(.72,1.,uHandVisibility);}',
    // 장면: x=거리, y=재질
    // 0 젤리 1 잎 2 줄기 3 검정 4 빨강 5 노랑 6 흰색 7 분홍 8 뜨개 9 금 10 라벤더 11 몸 색 구슬 12 커피 13 금속 14 나무 15 심 16 지우개 17 노트북
    'vec3 handAt(vec3 world,vec3 tip);vec3 toLocal(vec3 p);',
    'vec3 pencilSpace(vec3 hand){vec3 m=hand-vec3(0.060,0.246,0.18);m.xy=rot(-0.355)*m.xy;return m/vec3(1.13,1.018,1.13);}',
    'vec3 cupSpace(vec3 hand){vec3 q=hand-vec3(-0.224,0.066,0.343);q.xy=rot(-0.058)*q.xy;q.yz=rot(0.16)*q.yz;return q;}',
    'vec3 scarfLoop(vec3 p){p-=vec3(0.,0.067,0.);p.xy=rot(0.065)*p.xy;p.yz=rot(0.135)*p.yz;return p;}',
    'vec3 scarfTail(vec3 p){p-=vec3(0.402,-0.220,bodyR(-0.21)*0.90+0.022);p.xy=rot(-0.075)*p.xy;p.z+=0.035*p.y;p.z+=0.16*p.x;return p;}',
    // Three rows of yarn wrap the neck; the hanging end has a different grain and six tassels.
    'vec2 scarfProfile(vec3 p){vec3 s=scarfLoop(p);float around=length(s.xz),rad=bodyR(0.03)+0.028;',
    '  float row=clamp(floor((s.y+0.105)/0.070),0.,2.)-1.;',
    '  float belt=length(vec2((around-rad)*0.88,max(abs(s.y)-0.057,0.)))-0.072;',
    '  belt+=0.007*smoothstep(0.015,0.034,abs(s.y-row*0.070));',
    '  vec3 t=scarfTail(p);float tail=sdBox(t,vec3(0.135,0.157,0.020),0.023);',
    '  float strand=clamp(floor(t.x/0.054+3.),0.,5.)-2.5;',
    '  vec3 q=t-vec3(strand*0.054,-0.198+0.014*cos(strand*1.4),0.);',
    '  float fringe=sdCap2(q,vec3(0.,0.045,0.),vec3(0.007,-0.043,0.007),0.023,0.019);',
    '  return vec2(belt,min(tail,fringe));}',
    // The portrait keeps the same tapered capsule and round end while posing.
    // Only its centre line rolls forward as the palm moves around the belly.
    'float portraitArm(vec3 p,vec3 root,vec3 tip,float side,float t,float reaching){',
    '  vec2 radii=side<0.?vec2(.130,.142):vec2(.132,.141);',
    '  vec3 axis=tip-root,offset=p-root;float len2=dot(axis,axis);',
    '  if(len2<1.e-6)return length(offset)-radii.y;',
    '  vec3 nativeBow=vec3(.15*side,0.,0.);',
    '  float freeSkin=sdCap2(p-nativeBow*t*(1.-t),root,tip,radii.x,radii.y);',
    '  float roll=uPropGrip?reaching*smoothstep(.23,.72,tip.z):0.;',
    '  if(roll<=0.)return freeSkin;',
    // Find the nearest point on the posed spine. Keeping the cross sections
    // perpendicular to the tangent avoids a crease where the round end starts.
    '  vec3 bow=vec3(.088*side,-.15,.45);',
    '  bow=nativeBow+roll*(bow-axis*dot(bow,axis)/len2);',
    '  for(int i=0;i<2;i++){',
    '    vec3 tangent=axis+(1.-2.*t)*bow;',
    '    vec3 residual=t*axis+t*(1.-t)*bow-offset;',
    '    t=clamp(t-dot(residual,tangent)/max(.18*len2,dot(tangent,tangent)-2.*dot(residual,bow)),0.,1.);}',
    '  float skin=length(offset-t*axis-t*(1.-t)*bow)-mix(radii.x,radii.y,t);',
    '  return mix(freeSkin,skin,roll);}',
    // One curved sweep from the body into the mitten. Its tangent and thickness
    // stay continuous even when a long reach points straight at the viewer.
    'float officeArm(vec3 p,vec3 shoulder,vec3 tip,float side,float reaching){',
    '  vec3 chord=tip-shoulder,offset=p-shoulder;',
    '  float len2=dot(chord,chord);if(len2<1.e-5)return length(offset)-.142;',
    '  vec3 bend=mix(vec3(.10*side,-.035,.055),vec3(.32*side,-.12,.38),reaching);',
    '  bool shortArm=uShoulderR.x>0.;',
    '  if(shortArm)bend=vec3(.18*side,-.055,.21)*reaching;',
    // An underhand serve is offered from below: the wrist stays at the ball,
    // while the forearm curves under the face instead of sweeping over the grin.
    '  float across=uSharedScene*smoothstep(.03,.39,-side*tip.x)*smoothstep(.56,.99,tip.z)*smoothstep(-.03,.26,tip.y);',
    '  if(!shortArm)bend.y-=1.35*across;',
    '  float offering=(side==uFingerHeart.z)?uFingerHeart.x:0.;',
    '  bend+=vec3(-.48*side,-.095,-.07)*offering;',
    '  bend-=chord*(dot(bend,chord)/len2);',
    '  bend*=min(1.,1.6*sqrt(len2));',
    // Place the last control point behind the pad. The whole arm then arrives
    // along the edge of the paper, even when the shoulder is well above it.
    '  float give=side<0.?uOfferWrist.w:0.;',
    '  vec3 heading=vec3(1.,0.,0.);',
    '  if(give>0.){vec3 palm=tip-uOfferWrist.xyz;',
    '    float handLength=max(.001,length(palm));heading=palm/handLength;',
    '    vec3 control=tip-heading*min(1.45*handLength,.76*sqrt(len2));',
    '    bend=mix(bend,2.*(control-shoulder)-chord,give);}',
    '  float t=clamp(dot(offset,chord)/len2,0.,1.);',
    // A folded arm can be closer to the second half of the curve even when
    // its projection onto the shoulder-to-tip line lies near the shoulder.
    '  if(give>0.){vec3 mid=.5*chord+.25*bend,last=chord-mid;',
    '    float a=clamp(dot(offset,mid)/max(.00001,dot(mid,mid)),0.,1.);',
    '    float b=clamp(dot(offset-mid,last)/max(.00001,dot(last,last)),0.,1.);',
    '    vec3 da=offset-a*mid,db=offset-mid-b*last;',
    '    t=mix(t,.5*(dot(da,da)<dot(db,db)?a:1.+b),give);}',
    // Project onto the centre line rather than unioning capsules at elbow and wrist.
    '  for(int i=0;i<2;i++){vec3 tangent=chord+bend*(1.-2.*t);',
    '    vec3 residual=t*chord+t*(1.-t)*bend-offset;',
    '    t=clamp(t-dot(residual,tangent)/max(mix(.30,.06,give)*len2,dot(tangent,tangent)-2.*dot(residual,bend)),0.,1.);}',
    '  float radius=mix(.125,.142,smoothstep(.19,.89,t));',
    '  if(shortArm)radius=mix(.151,.144,smoothstep(.12,.92,t));',
    '  radius-=offering*.061*smoothstep(.33,.97,t);',
    '  vec3 radial=offset-t*chord-t*(1.-t)*bend;',
    // A smooth, flattened end gives the mitten a back and a rounded leading
    // edge. It is part of the arm sweep so the wrist never forms a second lump.
    '  if(give>0.){float pad=give*smoothstep(.52,.91,t);',
    '    vec3 up=vec3(0.,1.,0.)-heading*heading.y;',
    '    up/=max(.001,length(up));',
    '    radial+=up*dot(radial,up)*(.31*pad)-heading*dot(radial,heading)*(.13*pad);',
    '    return (length(radial)-radius)/(1.+.31*pad);}',
    // A palm meeting the glass yields at its pad. The outer fingers broaden
    // sideways as thickness is displaced; its shoulder and other hand stay still.
    '  float press=(side<0.?uOfficeTraits.y:uOfficeTraits.z)*smoothstep(.47,.96,t);',
    '  if(press>0.){vec3 shape=vec3(1.+.19*press,1.+.12*press,1.-.42*press);',
    '    return (length(radial/shape)-radius)*shape.z;}',
    '  return length(radial)-radius;',
    '}',
    'float armShadowDistance(vec3 p,vec3 root,vec3 tip,float side,float reach){',
    '  if(!uPropGrip)return officeArm(p,root,tip,side,reach);',
    '  vec3 axis=tip-root;float t=clamp(dot(p-root,axis)/max(1.e-5,dot(axis,axis)),0.,1.);',
    '  return portraitArm(p,root,tip,side,t,reach);}',
    // The endpoint is a wrist. The thumb root stays on the radial (outer) edge
    // of the closed hand, with the broad back turning toward the receiver.
    'vec3 heartPalm(vec3 rest){float reach=uFingerHeart.x,side=uFingerHeart.z;',
    '  vec3 goal=vec3(side*.783,.096-.032*uOfficeTraits.w,.95);',
    '  return mix(rest,goal,reach)+vec3(side*.091,-.081,.120)*sin(3.14159*reach);}',
    'float heartSize(){return 1.+.32*uFaceCompact;}',
    'vec3 heartSpace(vec3 p,vec3 wrist,float side){',
    '  vec3 q=(p-wrist)/heartSize();q.x*=side;',
    '  float turn=smoothstep(.05,.91,.38*uFingerHeart.x+.62*uFingerHeart.y);',
    '  q.xz=rot(mix(-1.04,.18,turn))*q.xz;',
    '  q.yz=rot(mix(-.41,.14,turn))*q.yz;q.xy=rot(-.085)*q.xy;return q;}',
    // Two tapered quadratic sweeps. At rest the index curls back into the fist;
    // only the distal thumb comes around its outer side during the pinch.
    'float heartDigit(vec3 q,vec3 a,vec3 b,vec3 c,float base,float end){',
    '  vec3 line=c-a,curve=2.*b-a-c;',
    '  float t=clamp(dot(q-a,line)/max(.0001,dot(line,line)),0.,1.);',
    '  vec3 tangent=line+(1.-2.*t)*curve,delta=a+t*line+t*(1.-t)*curve-q;',
    '  t=clamp(t-dot(delta,tangent)/max(.0001,dot(tangent,tangent)-2.*dot(delta,curve)),0.,1.);',
    '  return length(q-(a+t*line+t*(1.-t)*curve))-mix(base,end,t);}',
    'vec2 heartDigits(vec3 q){float p=uFingerHeart.y;',
    '  vec3 i0=vec3(.087,.103,.064),i1=mix(vec3(.118,.260,.016),vec3(.113,.245,.119),p);',
    '  vec3 it=mix(vec3(.059,.200,-.075),vec3(-.036-.020*uFaceCompact,.366,.110),p);',
    '  vec3 t0=vec3(.094,.118,-.048),t1=mix(vec3(.159,.153,-.014),vec3(-.015,.242,.001),p);',
    '  vec3 tt=mix(vec3(.110,.177,-.055),vec3(.084+.024*uFaceCompact,.343,.068),p);',
    '  return vec2(heartDigit(q,i0,i1,it,.071,.049),heartDigit(q,t0,t1,tt,.061,.048));}',
    'float heartFingers(vec3 p,vec3 wrist,float side,float arm){',
    '  vec3 q=heartSpace(p,wrist,side);vec3 h=q-vec3(-.013,.088,.037);',
    // The little-finger side slopes down toward the wrist. A single softly
    // flattened knuckle plane leaves the three tucked fingers on the far side.
    '  h.y-=.16*h.x;h.x/=mix(.70,1.04,smoothstep(-.12,.07,h.y));',
    '  float back=mix(sdEll(h,vec3(.150,.143,.094)),sdBox(h,vec3(.087,.077,.028),.067),.55);',
    '  float knuckles=sdCap2(q,vec3(-.101,.119,.024),vec3(-.108,.158,.007),.055,.058);',
    '  knuckles=smin(knuckles,sdCap2(q,vec3(-.045,.121,.030),vec3(-.046,.204,.018),.065,.059),.025);',
    '  back=smin(back,knuckles,.040);',
    '  vec2 d=heartDigits(q);float hand=smin(smin(back,d.x,.060),d.y,.020);',
    '  return mix(arm,smin(arm,hand*heartSize(),.065),smoothstep(.05,.74,uFingerHeart.x));',
    '}',
    'vec3 privacyPalm(vec3 rest,float side,float reach){',
    '  float age=uOfficeTraits.w, frames=uFace>0?1.:0.;',
    Nursery ? '  age+=2.62*uNurseryForm.y;' : '',
    '  vec3 eye=vec3(.02+side*EYE.x*(1.+.08*age),EYE.y-.077*age+.038+.035*frames,.705+.043*frames+.024*min(age,1.));',
    '  if(side>0.)eye+=vec3(.21,-.24,-.065)*uPrivacyReveal;',
    // The wrists travel past the outside of the cheeks before turning inward.
    '  return mix(rest,eye,reach)+vec3(.075*side,-.035,.21)*sin(3.14159*reach);',
    '}',
    'float privacyArm(vec3 p,vec3 root,vec3 palm,float side){',
    '  vec3 axis=palm-root,arc=vec3(.24*side,-.30,.47);',
    '  float t=clamp(dot(p-root,axis)/max(.0001,dot(axis,axis)),0.,1.);',
    '  vec3 radial=root+t*axis+t*(1.-t)*arc-p, tangent=axis+(1.-2.*t)*arc;',
    '  t=clamp(t-dot(radial,tangent)/max(.06,dot(tangent,tangent)-2.*dot(radial,arc)),0.,1.);',
    '  radial=root+t*axis+t*(1.-t)*arc-p;',
    '  float width=mix(.146,.122,smoothstep(.22,.86,t));',
    '  float sleeve=length(radial)-width;',
    '  vec3 pad=p-palm;pad.xy=rot(-side*.44)*pad.xy;',
    '  float mitten=sdEll(pad,vec3(.178,.154,.121));',
    '  vec3 thumb=p-palm-vec3(-side*.089,-.065,.018);',
    '  mitten=smin(mitten,sdEll(thumb,vec3(.065,.084,.069)),.026);',
    '  return smin(sleeve,mitten,.048);',
    '}',
    // Exact distance to a circular arc with round caps. The fourth component
    // is signed, so tightly curled arms can extend beyond a semicircle.
    'float loginArm(vec3 p,vec3 root,vec3 palm,vec4 arc){',
    '  float radius=length(arc.xyz);vec3 bow=arc.xyz/radius;',
    '  vec3 axis=normalize(palm-root);vec3 offset=p-(root+palm)*.5+bow*arc.w;',
    '  vec2 plane=vec2(dot(offset,axis),dot(offset,bow));',
    '  float radial=length(plane);',
    '  float d=plane.y*radius>=radial*arc.w ? length(offset-(plane.x*axis+plane.y*bow)*radius/max(radial,.00001)) : min(length(p-root),length(p-palm));',
    '  float along=clamp(.5+.5*atan(plane.x,plane.y)/atan(.5*length(palm-root),arc.w),0.,1.);',
    '  float width=mix(.121,.141,smoothstep(0.,1.,along));',
    '  return smin(d-width,length(p-palm)-.156,.028);}',
    'vec2 map(vec3 p,vec3 world){',
    '  float body=sdBody(p);',
    '  vec3 tl=tipL();vec3 tr=tipR();',
    '  vec3 sl=shL(),sr=shR();',
    // The baby supports itself on the rolled lip; its palms stay round throughout the jump.
    Nursery ? '  if(uNurseryForm.y>0.){float young=uNurseryForm.y,grip=uNurseryGrip.w;' : '',
    Nursery ? '    sl=mix(sl,vec3(-.63,.10,.26),young);sr=mix(sr,vec3(.63,.095,.25),young);' : '',
    Nursery ? '    vec3 babyL=vec3(-.82-.105*uArmL,-.055+.30*uArmL+.08*uAngL,.37+.075*uArmL);' : '',
    Nursery ? '    vec3 babyR=vec3(.82+.105*uArmR,-.080+.30*uArmR+.08*uAngR,.36+.075*uArmR);' : '',
    Nursery ? '    vec3 r=uNurseryGrip.xyz,l=r*vec3(-1.,1.,1.);' : '',
    Nursery ? '    float armAge=sqrt(young);tl=mix(mix(tl,babyL,armAge),toLocal(l),grip);tr=mix(mix(tr,babyR,armAge),toLocal(r),grip);}' : '',
    '  float showHeart=uFingerHeart.x,side=uFingerHeart.z;',
    '  if(showHeart>0.){',
    '    vec3 reach=heartPalm(side<0.?tl:tr);',
    '    if(side<0.)tl=reach;else tr=reach;}',
    '  float coverL=uPrivacyCover,coverR=uPrivacyCover;',
    '  bool login=dot(uLoginArcL.xyz,uLoginArcL.xyz)>0.;',
    '  if(!login&&uPrivacyCover>0.){',
    // The hand carrying equipment sets it down before lifting towards the cheek.
    '    coverR=smoothstep(.22*clamp(uHold,0.,1.),1.,uPrivacyCover);',
    '    tl=privacyPalm(tl,-1.,coverL);tr=privacyPalm(tr,1.,coverR);',
    '    sl=mix(sl,vec3(-.56,.29,.34),coverL);sr=mix(sr,vec3(.56,.28,.34),coverR);}',
    '  vec3 al=tl-sl,ar=tr-sr;',
    '  float kl=clamp(dot(p-sl,al)/max(1.e-5,dot(al,al)),0.,1.),kr=clamp(dot(p-sr,ar)/max(1.e-5,dot(ar,ar)),0.,1.);',
    '  float armL=portraitArm(p,sl,tl,-1.,kl,uOfficeL.w);',
    '  float armR=portraitArm(p,sr,tr, 1.,kr,uOfficeR.w);',
    '  if(uHand>0){',
    '    vec3 elbow=mix(sr,tr,0.56)+vec3(0.098,-0.010,0.042);',
    '    float heldArm=smin(sdCap2(p,sr,elbow,0.127,0.130),sdCap2(p,elbow,tr,0.127,0.128),0.04);',
    '    armR=mix(armR,heldArm,clamp(uHold,0.,1.));',
    '  }',
    '  vec3 ul=vec3(0.177,-0.037,0.034)*smoothstep(0.45,1.,uArmL);',
    '  vec3 ur=vec3(-0.177,-0.037,0.034)*smoothstep(0.45,1.,uArmR)*(1.-uHold);',
    // 손목이 꺾일 때 엄지의 방향도 손바닥을 따른다. 정면의 기본 자세는 그대로다.
    '  ul.xy=rot(uAngL+2.305*(clamp(uArmL,0.,1.)-1.))*ul.xy;',
    '  ur.xy=rot(-uAngR-2.305*(clamp(uArmR,0.,1.)-1.))*ur.xy;',
    // Bend the elbow around the jelly surface; the palm reaches the outer edge of the worn item.
    '  if(uHabit.y>0.){',
    '    vec3 elbow=mix(sl,tl,0.52);elbow+=uHabit.y*(uHabit.x==3.?vec3(-0.115,-0.118,0.165):vec3(-0.089,-0.045,0.094));',
    '    float bend=smin(sdCap2(p,sl,elbow,0.125,0.110),sdCap2(p,elbow,tl,0.110,0.120),0.042);',
    '    armL=mix(armL,bend,uHabit.y);ul=mix(ul,vec3(0.076,0.046,0.010),uHabit.y);',
    '  }',
    '  if(uOfficeActing.x>0. && !uPropGrip){',
    '    armL=mix(armL,officeArm(p,sl,tl,-1.,uOfficeL.w),uOfficeActing.x);',
    // Continue towards the centre of the gripping palm in the same wrist frame as the prop.
    '    vec3 grip=vec3(.075,-.015,.176);grip.yz=rot(-uAngR*.30)*grip.yz;grip.xy=rot(uAngR*.65)*grip.xy;',
    '    vec3 gripEnd=tr+(uHand>0?grip*vec3(sqrt(uSquash),1./uSquash,sqrt(uSquash))*uHold:vec3(0.));',
    '    armR=mix(armR,officeArm(p,sr,gripEnd,1.,uOfficeR.w),uOfficeActing.x);',
    // The art has a single little thumb inside an upright waving hand. A lowered
    // or reaching mitten has a continuous rounded end, with the thumb tucked in.
    '    float openL=smoothstep(.24,.61,tl.y)*smoothstep(.48,.85,-tl.x);',
    '    float openR=smoothstep(.24,.61,tr.y)*smoothstep(.48,.85,tr.x);',
    '    ul=mix(ul,mix(vec3(.047,.015,.018),vec3(.155,-.055,.046),openL),uOfficeActing.x);',
    '    ur=mix(ur,mix(vec3(-.047,.015,.018),vec3(-.155,-.055,.046),openR),uOfficeActing.x);',
    '    if(uHand>0)ur*=1.-uOfficeActing.x*uHold;}',
    // Curl the portrait's existing thumb toward the object and let it open again
    // as that hand rises to wave. The thumb geometry below is shared at all times.
    '  if(uPropGrip){',
    '    ul=mix(ul,vec3(.068,.069,.052),uOfficeL.w*smoothstep(.26,.70,tl.z));',
    '    ur=mix(ur,vec3(-.068,.069,.052),uOfficeR.w*smoothstep(.26,.70,tr.z));}',
    // A flattened sucking-pad and a tucked thumb curl over the front quarter of the rim.
    Nursery ? '  if(uNurseryForm.y>0.){float young=uNurseryForm.y;float grip=uNurseryGrip.w;' : '',
    Nursery ? '    vec3 pad=mix(vec3(.148,.139,.136),vec3(.169,.116,.157),grip);' : '',
    Nursery ? '    vec3 bend=vec3(.037,.108,-.046)*grip,el=mix(sl,tl,.5)-bend,er=mix(sr,tr,.5)-bend*vec3(-1.,1.,1.);' : '',
    Nursery ? '    float foreL=smin(sdCap2(p,sl,el,.115,.099),sdCap2(p,el,tl,.099,.103),.056);' : '',
    Nursery ? '    float foreR=smin(sdCap2(p,sr,er,.115,.099),sdCap2(p,er,tr,.099,.103),.056);' : '',
    Nursery ? '    armL=mix(armL,smin(foreL,sdEll(p-tl,pad),.043),young);' : '',
    Nursery ? '    armR=mix(armR,smin(foreR,sdEll(p-tr,pad),.043),young);' : '',
    Nursery ? '    ul=mix(ul,vec3(.090,.018,.066),young);ur=mix(ur,vec3(-.090,.018,.066),young);}' : '',
    '  if(showHeart>0.){',
    '    if(side<0.){armL=mix(armL,officeArm(p,sl,tl,-1.,showHeart),showHeart);ul*=1.-showHeart;}',
    '    else{armR=mix(armR,officeArm(p,sr,tr,1.,showHeart),showHeart);ur*=1.-showHeart;}}',
    '  armL=smin(armL,sdEll(p-tl-ul,vec3(0.068,0.082,0.071)),0.034);',
    '  armR=smin(armR,sdEll(p-tr-ur,vec3(0.068,0.082,0.071)),0.034);',
    '  if(showHeart>0.){if(side<0.)armL=heartFingers(p,tl,side,armL);else armR=heartFingers(p,tr,side,armR);}',
    '  if(uHeroIndex.w>0.){',
    '    vec3 knuckle=vec3(-.058,.037,.045),arc=mix(knuckle,vec3(-.131,.091,.166),uHeroIndex.w);',
    '    float digit=heartDigit(p-tl,knuckle,arc,uHeroIndex.xyz,.077,.053);',
    '    armL=smin(armL,digit,.034);}',
    '  if(login){armL=loginArm(p,sl,tl,uLoginArcL);armR=loginArm(p,sr,tr,uLoginArcR);}',
    '  else if(uPrivacyCover>0.){',
    '    armL=mix(armL,privacyArm(p,sl,tl,-1.),coverL);',
    '    armR=mix(armR,privacyArm(p,sr,tr,1.),coverR);}',
    // The shoulder grows out of the body. Farther along, the mitten can slide
    // in front of the belly; fusing the entire arm erases its contact silhouette.
    '  float rootL=1.-smoothstep(.22,.77,kl),rootR=1.-smoothstep(.22,.77,kr);',
    '  float blendL=mix(.083,mix(.024,.178,rootL),uPropGrip?0.:uOfficeActing.x);',
    '  if(uOfferWrist.w>0.)blendL+=.075*uOfferWrist.w*smoothstep(.18,.43,length(p-tl));',
    '  float blendR=mix(.083,mix(.024,.178,rootR),uPropGrip?0.:uOfficeActing.x);',
    '  float jel=smin(body,armL,blendL);jel=smin(jel,armR,blendR);',
    '  vec2 r=vec2(jel,0.);',
    '  bool cover=(uHat==2||uHat==3||uHat==4);',
    '  if(uTop>0&&!cover&&('+ (Nursery ? 'uNurseryProgress>=0.||' : '') +'p.y>0.7)){',
    '    vec3 q=crownLocal(p,world);float ts=uHat==5?TOPS:1.;',
    Nursery ? '    if(uTop==1 && uNurseryForm.y>0.)ts*=min(min(uNurseryCrown.x,uNurseryCrown.y),uNurseryBladeHeight);' : '',
    '    if(uTop==1){',
    '      vec3 stem=q;stem.x-=0.052*pow(clamp((q.y-0.93)/0.23,0.,1.),1.6);',
    '      float st=sdCap2(stem,vec3(0.044,0.921,0.),vec3(0.047,1.141,0.),0.030,0.023);',
    '      float lf=min(leafSdf(blade(q,false),0.177),leafSdf(blade(q,true),0.202));',
    '      r=U(r,vec2(smin(st,lf,0.017)*ts,st<lf?2.:1.));',
    '    }else if(uTop==2){',
    '      vec3 c=q-vec3(0.058,1.180,0.152);float pe=1e9;',
    '      for(int i=0;i<5;i++){float an=float(i)*1.2566+1.52;vec3 pet=c;pet.xy=rot(an)*pet.xy;',
    '        pet.x-=0.141;float u=clamp(0.5+4.16*pet.x,0.,1.);float lip=pet.y/0.10;',
    '        pet.z+=0.020-0.029*u*u-0.020*lip*lip+0.011*sin(float(i)*1.90);',
    '        float width=0.103*(0.65+0.36*smoothstep(0.,0.59,u));pe=min(pe,sdEll(pet,vec3(0.122,width,0.043)));}',
    '      r=U(r,vec2(pe*ts,7.));r=U(r,vec2(sdEll(c-vec3(0.,0.,0.052),vec3(0.083,0.083,0.064))*ts,5.));',
    '      float stalk=sdCap2(q,vec3(0.055,0.918,0.),vec3(0.058,1.16,0.109),0.024,0.039);',
    '      vec3 la=q-vec3(-0.112,1.005,-0.025),lb=q-vec3(0.222,1.006,-0.020);la.xy=rot(-0.15)*la.xy;lb.xy=rot(0.12)*lb.xy;',
    '      la.z-=0.030*exp(-la.y*la.y/0.0013)-0.13*la.x;lb.z-=0.026*exp(-lb.y*lb.y/0.0012)+0.14*lb.x;',
    '      float leaves=min(sdEll(la,vec3(0.207,0.074,0.058)),sdEll(lb,vec3(0.196,0.075,0.059)));',
    '      r=U(r,vec2(min(stalk,leaves)*ts,1.));',
    '    }else{',
    '      vec3 t=q-vec3(uHat==5?0.02:0.,0.95,0.);if(uHat!=5)t.xy=rot(-0.06)*t.xy;',
    '      r=U(r,vec2(sdCap2(t,vec3(0.,-0.036,0.),vec3(0.,0.207,0.),0.019,0.014)*ts,13.));',
    '      r=U(r,vec2((sdCyl(t-vec3(0.,0.008,0.),0.057,0.018)-0.007)*ts,13.));',
    '      r=U(r,vec2(sdSphere(t-vec3(0.,0.247,0.),0.084)*ts,11.));',
    '    }',
    '  }',
    '  if(uHat==1){',
    // 머리띠의 안쪽 쿠션과 양끝이 귀덮개의 뒤까지 이어진다.
    '    vec3 h=p-vec3(0.,0.281,0.);h.z-=0.035+0.195*abs(h.x);',
    '    vec2 rail=vec2(length(h.xy)-0.773,h.z);',
    '    float band=max(sdBox(vec3(rail,0.),vec3(0.026,0.041,0.03),0.030),0.242-h.y);',
    '    r=U(r,vec2(band,25.));',
    '    vec3 c=vec3(abs(p.x)-0.692,p.y-0.547,p.z-0.232);c.xy=rot(0.28)*c.xy;',
    '    float pad=sdBox(c-vec3(-0.028,0.,0.015),vec3(0.008,0.126,0.074),0.082);',
    '    pad=mix(pad,sdEll(c-vec3(-0.028,0.,0.015),vec3(0.101,0.217,0.158)),0.44);',
    '    vec3 cap=c-vec3(0.082,-0.002,-0.010);',
    '    float shell=sdBox(cap,vec3(0.008,0.136,0.077),0.065);',
    '    shell=mix(shell,sdEll(cap,vec3(0.077,0.213,0.154)),0.48);',
    '    r=U(r,vec2(pad,24.));r=U(r,vec2(shell,25.));',
    '  }else if(uHat==2){',
    // Both the outer shell and its rolled brim follow the same level seat around the forehead.
    '    vec3 h=p-vec3(0.,.855,0.);h.y+=.205*h.x*h.x+.045*h.z*h.z;',
    '    float dome=max(sdEll(h,vec3(0.539,0.466,0.535)),-h.y);',
    '    float t=clamp(h.y/0.466,0.,1.),hx=abs(h.x);',
    '    float ridges=max(1.-smoothstep(0.056,0.117,hx),1.-smoothstep(0.022,0.052,abs(hx-0.289+0.092*t)));',
    '    dome-=0.025*ridges*smoothstep(0.015,0.135,h.y)*(1.-smoothstep(0.36,0.465,h.y));',
    '    vec3 visor=h-vec3(0.,-.002,.064);',
    '    visor.y+=.044*smoothstep(.25,.66,visor.z);',
    '    float brim=sdCyl(visor,0.601,0.013)-0.033;',
    '    r=U(r,vec2(min(dome,brim),18.));',
    '  }else if(uHat==3){',
    '    vec3 h=beretSpace(p);',
    '    vec3 felt=h;felt.y+=0.038*smoothstep(-0.02,0.45,h.x)+0.017*h.z;',
    '    felt.x+=0.085*h.y;float wool=sdEll(felt,vec3(0.55,0.234,0.468));',
    '    float lip=sdEll(h-vec3(0.015,-0.116,0.),vec3(0.463,0.088,0.392));',
    '    r=U(r,vec2(smin(wool,lip,0.026),26.));',
    '    r=U(r,vec2(sdCap2(h,vec3(0.009,0.188,-0.014),vec3(0.036,0.29,-0.028),0.042,0.031),26.));',
    '  }else if(uHat==4){',
    '    vec3 h=p-vec3(0.,.970,0.);if(uHabit.x==2.)h.xy=rot(-uHabit.z)*h.xy;float an=atan(h.z,h.x);',
    '    float tooth=abs(fract((an-1.5708)/1.256637+.5)-.5)*2.;',
    '    float peak=0.224+0.112*smoothstep(0.55,0.995,sin(an));',
    '    float rimY=0.082+(peak-0.082)*(1.-tooth)*(1.-tooth);',
    '    float radius=0.269+0.196*(h.y+0.050)+0.007*sin(clamp((h.y+0.050)*10.,0.,3.1416));',
    '    float side=abs(length(h.xz)-radius)-0.016;',
    '    float shell=smax(side,max((h.y-rimY)*0.35,-h.y-0.052),0.009)-0.005;',
    '    r=U(r,vec2(shell,9.));',
    '    r=U(r,vec2(sdTorusY(h-vec3(0.,-0.040,0.),0.272,0.023),9.));',
    '    for(int i=0;i<5;i++){float a2=float(i)*1.256637+1.5708;float py=0.224+0.112*smoothstep(0.55,0.995,sin(a2)),rr=0.269+0.196*(py+0.05);',
    '      r=U(r,vec2(sdSphere(h-vec3(cos(a2)*rr,py+0.006,sin(a2)*rr),0.048),31.));}',
    '    vec3 j=h-vec3(0.,0.091,0.303);vec2 jn=abs(j.xy)/vec2(0.067,0.084);',
    '    float hex=max(jn.x,0.50*jn.x+jn.y);',
    '    float bezel=max((hex-1.)*0.060,abs(j.z)-0.014)-0.008;',
    '    float gem=max(max((hex-0.92)*0.060,(hex+max(j.z-0.019,0.)*12.5-0.94)*0.044),abs(j.z-0.030)-0.029)-0.002;',
    '    r=U(r,vec2(bezel,9.));r=U(r,vec2(gem,30.));',
    '  }else if(uHat==5){',
    '    vec3 h=chefSpace(p);',
    '    float bandc=sdCyl(h,0.272+0.038*h.y,0.077)-0.024;',
    '    vec3 cloth=h;cloth.xz*=1.+0.15*(1.-smoothstep(0.06,0.35,h.y));',
    '    float puff=sdEll(cloth-vec3(-0.177,0.253,-0.012),vec3(0.196,0.202,0.195));',
    '    puff=smin(puff,sdEll(cloth-vec3(0.031,0.284,0.021),vec3(0.202,0.217,0.22)),0.026);',
    '    puff=smin(puff,sdEll(cloth-vec3(0.233,0.198,0.),vec3(0.173,0.201,0.173)),0.036);',
    '    r=U(r,vec2(bandc,27.));r=U(r,vec2(puff,28.));',
    '  }',
    '  if((uFace==1||uFace==2)&&p.z>-0.15&&p.y>0.28&&p.y<0.84){',
    '    vec3 frame=unseatGlasses(p);vec3 side=vec3(abs(frame.x-0.015),frame.y,frame.z);',
    '    vec3 g=eyewearSpace(frame,frame.x<0.015?-1.:1.);',
    '    float sun=uFace==2?1.:0.;',
    '    float zf=eyewearZ(),wide=0.395+0.022*sun;',
    '    vec3 hinge=vec3(wide,EYE.y+0.066+0.017*sun,zf-0.065);',
    '    vec3 bend=vec3(0.553,EYE.y+0.055,0.441),ear=vec3(0.653,EYE.y+0.020,0.236);',
    '    // The ear tip gently wraps behind the jelly silhouette.',
    '    float bar=sdCap2(side,hinge,bend,0.014+0.007*sun,0.012+0.006*sun);',
    '    bar=min(bar,sdCap2(side,bend,ear,0.012+0.006*sun,0.013+0.004*sun));',
    '    bar=min(bar,sdCap2(side,ear,vec3(0.661,EYE.y-0.018,-0.014),0.013+0.004*sun,0.012));',
    '    float d=eyewearOutline(g.xy,uFace);',
    '    float width=uFace==1?0.0145:0.016+0.004*smoothstep(-0.07,0.09,g.y);',
    '    float rim=length(vec2(d,max(abs(g.z+0.24*dot(g.xy,g.xy))-0.005,0.)))-width;',
    '    vec3 joint=vec3(0.062+0.006*sun,EYE.y+0.053+0.013*sun,zf+0.063);',
    '    vec3 bridgeSide=side;',
    '    float arcX=clamp(bridgeSide.x/joint.x,0.,1.);vec2 arcPoint=joint.yz+vec2(0.020,0.013)*(1.-arcX*arcX);',
    '    float bridge=length(vec3(max(0.,bridgeSide.x-joint.x),bridgeSide.yz-arcPoint))-(0.013+0.004*sun);',
    '    float nose=sdCap2(bridgeSide,joint,vec3(joint.x+0.017,joint.y-0.013,joint.z-0.014),0.015+0.005*sun,0.011+0.005*sun);',
    '    r=U(r,vec2(min(min(bar,rim),min(bridge,nose)),34.));',
    '    vec3 rivet=g-vec3(0.182+0.008*sun,0.052+0.017*sun,0.012);',
    '    if(uFace==2)r=U(r,vec2(sdEll(rivet,vec3(0.014,0.007,0.013)),35.));',
    '  }',
    '  if(uNeck==1&&p.z>0.3){',
    '    vec3 b=p-vec3(0.012,0.014,bodyR(0.014)+0.051);vec3 c=vec3(abs(b.x),b.y,b.z);',
    '    float u=smoothstep(0.04,0.254,c.x);c.y-=u*(b.x<0.?0.006:-0.003);',
    '    float fold=0.042*exp(-pow((c.y-0.010*u)/(0.024+0.024*u),2.))*(1.-smoothstep(0.10,0.26,c.x));',
    '    c.z+=0.26*c.x*c.x+fold;float height=mix(0.057,0.146,u);',
    '    vec3 lobe=c-vec3(0.153,0.001*u,-0.010);',
    '    float wing=mix(sdBox(lobe,vec3(0.086,height-0.056,0.011),0.058),sdEll(lobe,vec3(0.145,height,0.093)),0.59);',
    '    vec3 k=b-vec3(0.,-0.001,0.041);k.z+=0.46*k.y*k.y+0.66*k.x*k.x;',
    '    float knot=mix(sdBox(k,vec3(0.015,0.023,0.020),0.055),sdEll(k,vec3(0.071,0.082,0.072)),0.41);',
    '    float bow=smin(wing,knot,0.007);',
    '    r=U(r,vec2(bow,4.));',
    '  }else if(uNeck==2){',
    '    vec2 wool=scarfProfile(p);r=U(r,vec2(min(wool.x,wool.y),8.));',
    '  }',
    // 손에 든 물건 바로 옆, 몸보다 앞에 손바닥이 보이도록 쥔 손의 마디를 잇는다.
    '  vec3 hand=vec3(0.);if(uHand>0)hand=handAt(world,tr);',
    '  if(uHand>0){',
    '    vec3 kn=vec3(0.088,-0.016,0.220),bend=vec3(0.093,-0.018,0.102);',
    '    float wrist=smin(sdCap2(hand,vec3(0.),bend,0.112,0.122),sdCap2(hand,bend,kn,0.120,0.128),0.040);',
    '    float palm=smin(wrist,sdEll(hand-kn,vec3(0.146,0.144,0.128)),0.041);',
    '    vec3 thumb=kn+vec3(-0.080,0.045,0.038);',
    '    palm=smin(palm,sdEll(hand-thumb,vec3(0.095,0.070,0.097)),0.036);',
    // The office arm already reaches into the grip. Add only the front pad there.
    '    if(uOfficeActing.x>0. && r.y<.5){',
    '      float pad=sdEll(hand-kn,vec3(.141,.140,.126));',
    '      palm=mix(palm,pad,uOfficeActing.x);r.x=smin(r.x,palm,.042*uOfficeActing.x);}',
    '    else r=U(r,vec2(palm,0.));',
    '  }',
    // While changing tools the old one tucks behind the palm and the new one comes forward.
    '  vec2 article=vec2(1e5,0.);hand=heldObjectSpace(hand);',
    '  if(uHand==1){',
    '    vec3 m=cupSpace(hand);',
    '    float radius=0.197+0.027*smoothstep(-0.20,0.16,m.y)+0.009*exp(-pow(abs(m.y+0.024)/0.115,2.));',
    '    float outer=max(sdCyl(m-vec3(0.,0.116,0.),radius-0.098,0.222)-0.098,m.y-0.191);',
    '    float cavity=sdCyl(m-vec3(0.,0.243,0.),0.194,0.135)-0.003;',
    '    float cup=smax(outer,-cavity,0.015);',
    '    cup=min(cup,sdTorusY(m-vec3(0.,0.181,0.),0.210,0.013));',
    '    vec3 hoop=m-vec3(0.224,0.028,-0.061);hoop.xz=rot(-0.18)*hoop.xz;',
    '    float handle=sdTorus(hoop*vec3(0.93,1.08,1.),0.121,0.035)*0.93;',
    '    cup=smin(cup,handle,0.025);',
    '    article=U(article,vec2(cup,32.));',
    '    float wall=length(m.xz);float meniscus=0.004*smoothstep(0.151,0.196,wall);',
    '    article=U(article,vec2(sdCyl(m-vec3(0.,0.149+meniscus,0.),0.198,0.010),33.));',
    '  }else if(uHand==2){',
    '    vec3 m=pencilSpace(hand);float radial=length(m.xz);',
    '    float hex=smax(abs(m.x),smax(abs(dot(m.xz,vec2(0.5,0.866))),abs(dot(m.xz,vec2(-0.5,0.866))),0.014),0.014);',
    '    float cone=(radial-(0.458-m.y)*0.392)*0.93;',
    '    float solid=max(max(hex-0.061,cone),-0.305-m.y)-0.003;',
    '    float scallop=0.276+0.024*(1.-cos(6.*atan(m.x,m.z)));',
    '    float paint=m.y<scallop?19.:(m.y<0.401?14.:15.);article=U(article,vec2(solid,paint));',
    '    float band=sdCyl(m-vec3(0.,-0.330,0.),0.064,0.034)-0.003;',
    '    band=min(band,sdTorusY(m-vec3(0.,-0.309,0.),0.062,0.011));',
    '    band=min(band,sdTorusY(m-vec3(0.,-0.350,0.),0.062,0.010));article=U(article,vec2(band,20.));',
    '    article=U(article,vec2(sdCyl(m-vec3(0.,-0.39,0.),0.062,0.030)-0.012,16.));',
    '  }else if(uHand==3){',
    '    vec3 m=hand-vec3(0.004,0.128,0.203);m.xy=rot(-0.46)*m.xy;m/=1.12;',
    '    float sw=0.037+0.012*smoothstep(0.11,0.26,abs(m.y));',
    '    float w=sdBox(m,vec3(sw,0.266,0.012),0.014);',
    '    vec3 hh=m-vec3(0.,0.345,0.);hh.xy=rot(-0.12)*hh.xy;',
    '    float head=sdCyl(hh.xzy,0.108,0.010)-0.019;',
    '    vec3 slot=hh-vec3(0.,0.097,0.);',
    '    head=smax(head,-sdBox(slot,vec3(0.039,0.076,0.080),0.022),0.016);',
    '    vec3 tt=m-vec3(0.,-0.325,0.);float tail=max(sdCyl(tt.xzy,0.067,0.012)-0.013,-sdCyl(tt.xzy,0.038,0.08));',
    '    float forged=smin(smin(w,head,0.025),tail,0.025);',
    '    float inset=sdCap2(m,vec3(0.,-0.230,0.031),vec3(0.,0.19,0.031),0.026,0.020);',
    '    article=U(article,vec2(smax(forged,-inset,0.006)-0.002,21.));',
    '  }else if(uHand==4){',
    '    vec3 m=hand-vec3(-0.24,-0.068,0.29);m.xz=rot(-0.46)*m.xz;',
    '    vec3 sc=m;sc.x-=0.24*sc.y;sc.yz=rot(-0.09)*sc.yz;sc.y-=0.183;',
    '    float scr=sdBox(sc,vec3(0.235,0.170,0.004),0.019);',
    '    vec3 deck=m-vec3(-0.026,-0.005,-0.172);',
    '    float bs=sdBox(deck,vec3(0.242,0.004,0.160),0.016);',
    '    float hinge=sdCap(m,vec3(-0.201,0.014,-0.021),vec3(0.195,0.014,-0.021),0.015);',
    '    article=U(article,vec2(min(scr,min(hinge,bs)),17.));',
    '  }',
    '  article.x*=mix(.72,1.,uHandVisibility);r=U(r,article);',
    '  return r;',
    '}',
    // 몸체 좌표계 변환(숨쉬기·기울임·튐·시선 방향)
    'vec3 officeInverse(vec3 p){if(uOfficeTransform.x!=0.||uOfficeTransform.y!=1.){',
    '  p.y-=OFFICE_PIVOT;p/=uOfficeTransform.y;p.yz=rot(uOfficeTransform.x)*p.yz;p.y+=OFFICE_PIVOT;}return p;}',
    'vec3 localAtHeight(vec3 p,float upper){',
    '  p.x-=uShake;p.y-=uHop;p.y-=BASE;',
    // 거리는 물체의 역변환으로 구한다. 바라보는 쪽의 부호와 반대여야 얼굴이 포인터를 따라간다.
    // 아랫면은 바닥에 두고, 어깨와 얼굴까지 서서히 비틀고 밀어 젤리의 무게를 남긴다.
    '  p.x-=uGelLean*upper;',
    '  p.xy=rot(-uTilt*upper)*p.xy;',
    '  p.xz=rot(-uGaze.x*0.30*mix(0.14,1.,upper)-uOfficeActing.w*upper*upper)*p.xz;',
    '  p.yz=rot(-uGaze.y*0.13*upper)*p.yz;',
    '  float s=uSquash;float w=1./sqrt(s);',
    '  p.y/=s;p.xz/=w;p.y+=BASE;return p;',
    '}',
    'vec3 toLocal(vec3 p){p=officeInverse(p);return localAtHeight(p,smoothstep(0.04,1.10,p.y-uHop-BASE));}',
    // 같은 손목 높이에서 회전시켜 연필과 노트북은 곧게 둔다. 쥔 손과 물건은 함께 움직인다.
    'vec3 handAt(vec3 p,vec3 tip){',
    '  float h=(tip.y-BASE)*uSquash;',
    '  float upper=smoothstep(0.04,1.10,h);',
    '  vec3 q=localAtHeight(officeInverse(p),upper)-tip;',
    '  return gripLocal(q*vec3(inversesqrt(uSquash),uSquash,inversesqrt(uSquash)));',
    '}',
    'vec2 moldyDistance(vec3 p){vec2 r=map(toLocal(p),p);r.x*=min(uSquash,1./sqrt(uSquash))*0.86*uOfficeTransform.y;return r;}',
    Nursery ? Nursery.geometry : 'vec3 nurseryModel(vec3 p){return p;}',
    Nursery ? 'vec2 scene(vec3 worldP){if(uNurseryActor.w==1. && uNurseryPot.w==0.)return moldyDistance(worldP);vec2 actor=moldyDistance(nurseryModel(worldP));actor.x*=uNurseryActor.w*uNurseryForm.x;vec2 sceneHit=U(actor,flowerpot(worldP));' + (Seed ? 'sceneHit=U(sceneHit,nurserySeed(worldP));' : '') + 'return sceneHit;}' :
      'vec2 scene(vec3 p){return moldyDistance(p);}',
    'vec3 nrm(vec3 p){vec2 e=vec2(1.,-1.)*0.0014;return normalize(e.xyy*scene(p+e.xyy).x+e.yyx*scene(p+e.yyx).x+e.yxy*scene(p+e.yxy).x+e.xxx*scene(p+e.xxx).x);}',
    // 2D 얼굴 도형. 모양별 거리값을 가중치로 섞어 표정 사이를 부드럽게 잇는다.
    'float seg(vec2 p,vec2 a,vec2 b){vec2 pa=p-a,ba=b-a;float h=clamp(dot(pa,ba)/dot(ba,ba),0.,1.);return length(pa-ba*h);}',
    // 원호의 끝점 밖에서는 끝점까지의 거리를 써서 입꼬리와 웃는 눈이 둥글게 끝난다.
    'float arc(vec2 p,float w,float bend){float h=abs(bend),cy=(w*w-h*h)/(2.*h);vec2 q=vec2(abs(p.x),-sign(bend)*p.y-cy);return q.x*cy>-q.y*w?length(q-vec2(w,-cy)):abs(length(q)-(cy+h));}',
    'float eye(vec2 p,float w[5],float s,out float hl){',
    '  vec2 q=p;q.y/=max(1.-uBlink,0.08);',
    // The upper lid travels farther than the lower. Keep the soft bean-shaped ink
    // contour while studying; a clipped horizontal edge looks like a scowl.
    '  q.y=(q.y+.029*s*uOfficeActing.z)/(1.-.54*uOfficeActing.z);',
    '  float d0=(length(q/vec2(0.069,0.067))-s)*0.067;',
    '  vec2 shine=(q/s-vec2(-0.022,0.030))*vec2(0.94,1.18);',
    '  hl=(1.-smoothstep(0.006,0.030,length(shine)))*w[0]*(1.-uBlink);',
    // The pupil narrows into the curved eyelid. Its centreline stays inked all
    // the way through the change and lifts slightly with the cheek.
    '  float closeEye=uMassageFace.x;',
    '  if(closeEye>.001){',
    '    float span=.078*closeEye, radius=mix(.069*s,.021,closeEye);',
    '    float halfY=mix(.067*s*(1.-.54*uOfficeActing.z)*max(1.-uBlink,.08),.021,closeEye);',
    '    float along=clamp(p.x/max(span,.0001),-1.,1.);',
    '    float ends=mix(-.029*s*uOfficeActing.z,.012,closeEye)+.010*uMassageFace.z;',
    // A nearly open eye keeps a single rounded contour as the other hand drops.
    '    float curve=closeEye*mix(1.,smoothstep(.24,.85,closeEye),uPrivacyCover);',
    '    float mid=ends-.041*curve*(1.-along*along);',
    '    float dy=(p.y-mid)*radius/halfY;',
    '    d0=(length(vec2(p.x-span*along,dy))-radius)*min(1.,halfY/radius);',
    '    hl*=1.-smoothstep(.10,.69,closeEye);',
    '  }',
    '  float d1=arc(p-vec2(0.,-0.012),0.082,0.062)-0.024;',
    '  float d2=arc(p-vec2(0.,0.014),0.082,-0.045)-0.021;',
    '  float d3=min(seg(p,vec2(-0.056,-0.056),vec2(0.056,0.056)),seg(p,vec2(-0.056,0.056),vec2(0.056,-0.056)))-0.023;',
    '  float a=uTime*5.;vec2 q4=rot(a)*p;float d4=q4.x>0.&&q4.y<0.?min(length(q4-vec2(0.062,0.)),length(q4-vec2(0.,-0.062))):abs(length(q4)-0.062);d4-=0.018;',
    '  return d0*w[0]+d1*w[1]+d2*w[2]+d3*w[3]+d4*w[4];',
    '}',
    'float mouth(vec2 p,float w[8],out float tongue){',
    '  float soft=uOfficeActing.y,span=mix(.183,.101,soft),bend=mix(-.078,-.022,soft);',
    '  float cx0=.012*soft,base0=-.017*soft,lipSize=.028-.005*soft;',
    '  vec2 resting=p-vec2(cx0,base0);resting.y-=.080*soft*resting.x;',
    '  float d0=arc(resting,span,bend)-lipSize;',
    // Both lips start on the same smile. Their corners narrow together, then
    // the upper and lower lip part around the same opening as air comes out.
    '  float exhale=uMassageFace.y;',
    '  if(exhale>.001){',
    '    float width=mix(span,.049+.012*uFaceCompact,exhale);',
    '    float radius=width*.92;',
    '    vec2 lipPoint=resting+vec2(0.,.035*exhale);',
    '    float top=mix(bend,radius,exhale), bottom=mix(bend,-radius,exhale);',
    '    float upperLip=abs(top)<.001?seg(lipPoint,vec2(-width,0.),vec2(width,0.)):arc(lipPoint,width,top);',
    '    float lowerLip=arc(lipPoint,width,bottom);',
    '    d0=min(upperLip,lowerLip)-mix(lipSize,.0145-.004*uFaceCompact,exhale);',
    '  }',
    // 웃을 때도 양 입꼬리가 가운데보다 높다. 윗입술과 볼이 만나는 끝을 둥글린다.
    '  float lip=0.026*pow(min(abs(p.x)/0.175,1.),2.)-0.004;',
    '  float d1=smax(length(p*vec2(1.,1.1)-vec2(0.,0.01))-0.175,p.y-lip,0.040)-0.012;',
    '  tongue=(1.-smoothstep(0.,0.014,length((p-vec2(0.,-0.13))*vec2(1.,1.5))-0.07))*step(d1,0.)*w[1];',
    '  float d2=length((p-vec2(0.,-0.035))*vec2(1.,0.86))-0.066;',
    '  float d3=seg(p-vec2(0.,-0.03),vec2(-0.085,0.),vec2(0.085,0.))-0.028;',
    // 생각할 때는 옆으로 살짝 다문 입. 작은 화면에서도 눈 아래의 세 번째 점처럼 보이지 않는다.
    '  float d4=seg(p,vec2(0.041,-0.051),vec2(0.120,-0.033))-0.030;',
    '  float d5=max(abs(p.y+0.03-0.024*sin(p.x*46.)),abs(p.x)-0.15)-0.024;',
    '  float d6=arc(p-vec2(0.,-0.075),0.150,0.062)-0.028;',
    '  float d7=length((p-vec2(0.,-0.03))*vec2(1.,1.35))-0.044;',
    '  float lines=d0*w[0]+d3*w[3]+d4*w[4]+d5*w[5]+d6*w[6];',
    // Move the centreline when switching between thin mouths. Blending the distance
    // fields of opposing curves erases their middle well before their corners meet.
    '  float total=w[0]+w[3]+w[4]+w[5]+w[6],other=total-max(max(w[0],w[3]),max(w[4],max(w[5],w[6])));',
    '  float sigh=uMassageFace.w;',
    '  if(other>.0005||(sigh>.0005&&total>.99)){',
    '    float cx=(cx0*w[0]+.0805*w[4])/total;',
    '    float width=(span*w[0]+.085*w[3]+.0395*w[4]+.15*(w[5]+w[6]))/total;',
    '    width=mix(width,.052,sigh);cx*=1.-sigh;',
    '    float u=clamp((p.x-cx)/width,-1.,1.),u2=u*u;',
    '    float y=((base0+bend*(1.-u2)+.080*soft*span*u)*w[0]+(-.015+.015*u)*w[3]+(-.042+.009*u)*w[4]',
    '      +(-.03+.024*sin(6.9*u))*w[5]+(-.013-.062*u2)*w[6])/total;',
    '    float slope=((-2.*bend*u+.080*soft*span)*w[0]+.015*w[3]+.009*w[4]+.1656*cos(6.9*u)*w[5]-.124*u*w[6])/(width*total);',
    // A commuter can breathe out through a frown. The lips keep the existing
    // centreline, draw in at the corners and part around the same opening.
    '    y=mix(y,-.040,sigh);slope*=1.-sigh;',
    '    vec2 delta=p-vec2(cx+width*u,y);',
    '    float dist=length(vec2(delta.x,abs(delta.y)-.057*sigh*(1.-u2)));',
    '    if(abs(u)<1.)dist*=inversesqrt(1.+slope*slope);',
    '    float thickness=(lipSize*w[0]+.028*(w[3]+w[6])+.030*w[4]+.024*w[5])/total;',
    '    thickness=mix(thickness,.016,sigh);',
    '    lines=mix(lines,(dist-thickness)*total,smoothstep(.0005,.06,max(other,sigh)));',
    '  }',
    '  return lines+d1*w[1]+d2*w[2]+d7*w[7];',
    '}',
    'vec3 matCol(float id){',
    '  if(id<1.5)return vec3(0.53,0.82,0.28);if(id<2.5)return vec3(0.42,0.74,0.25);if(id<3.5)return vec3(0.07,0.07,0.08);',
    '  if(id<4.5)return vec3(0.88,0.32,0.33);if(id<5.5)return vec3(0.99,0.78,0.22);if(id<6.5)return vec3(0.96,0.95,0.92);',
    '  if(id<7.5)return vec3(1.0,0.66,0.76);if(id<8.5)return vec3(0.96,0.93,0.86);if(id<9.5)return vec3(0.96,0.74,0.26);',
    '  if(id<10.5)return vec3(0.72,0.62,0.90);if(id<11.5)return mix(uTint,vec3(1.),0.12);if(id<12.5)return vec3(0.30,0.18,0.11);',
    '  if(id<13.5)return vec3(0.68,0.70,0.74);if(id<14.5)return vec3(0.95,0.80,0.62);if(id<15.5)return vec3(0.16,0.16,0.18);',
    '  if(id<16.5)return vec3(0.95,0.55,0.55);return vec3(0.72,0.73,0.76);',
    '}',
    // Two translucent filaments share the coffee surface. Their bends and denser
    // parcels travel upward at different speeds and disperse as they rise.
    'float mugVapor(vec3 start,vec3 ray,float limit,float time){',
    '  float projected=dot(ray.xz,ray.xz);',
    '  if(projected<0.001)return 0.;',
    '  float mouthT=-dot(start.xz,ray.xz)/projected;',
    '  vec3 probe=start+ray*mouthT;',
    '  if(probe.y<-.08||probe.y>.62||length(probe.xz)>.25||mouthT>limit+.25)return 0.;',
    '  float opacity=0.,clock=time*1.42;',
    '  for(int i=0;i<2;i++){',
    '    float strand=float(i),phase=2.7*strand;',
    '    float h=clamp(probe.y/.51,0.,1.);',
    '    float ripple=9.4*h-2.1*clock+phase,eddy=5.7*h-clock+.7*phase;',
    '    float spread=.010+.069*h;',
    '    vec2 axis=vec2(.048*h*h+spread*sin(ripple)+.026*h*sin(eddy),',
    '                   .042*h*cos(ripple+.4)+.023*h*sin(eddy+phase));',
    '    axis+=vec2(.042*(strand-.5),.024*(.5-strand));',
    '    float sampleT=mouthT+dot(axis,ray.xz)/projected;',
    '    vec3 q=start+ray*sampleT;h=q.y/.51;',
    '    if(h<=0.||h>=1.||sampleT>=limit)continue;',
    '    float parcel=.5+.5*cos(10.4*h-2.25*clock+phase+.34*sin(eddy));',
    '    float width=.014+.028*h+.015*h*parcel;',
    '    vec2 offset=(q.xz-axis)/width;float radius2=dot(offset,offset);',
    '    float core=.76*exp(-radius2)+.24*exp(-.28*radius2);',
    '    float root=smoothstep(0.,.074,h);',
    '    float top=1.-smoothstep(.48+.16*cos(clock+phase),1.,h);',
    '    float density=mix(.19,1.,smoothstep(.08,.94,parcel));',
    '    float film=core*root*top*density*mix(.81,.56,strand);',
    '    opacity+=(1.-opacity)*film*smoothstep(0.,.016,limit-sampleT);',
    '  }',
    '  return opacity;',
    '}',
    CAMERA,
    WardrobeRenderer ? WardrobeRenderer.shadowSource : '',
    'void main(){',
    '  vec3 ro,f,rt,up;float scale,lateral;moldyCamera(ro,f,rt,up,scale,lateral);',
    '  vec3 rd=normalize(f+(v.x*rt+v.y*up)*scale+rt*lateral);',
    '  float t=CAMD-2.0;float cov=1e9;float nearestMat=0.,nearestT=t;bool hit=false;vec2 h=vec2(0.);',
    '  for(int i=0;i<90;i++){',
    '    vec3 p=ro+rd*t;h=scene(p);float coverage=h.x/(uPx*t*ZOOM);if(coverage<cov){cov=coverage;nearestMat=h.y;nearestT=t;}',
    '    if(h.x<0.0012){hit=true;break;}',
    '    t+=h.x;if(t>CAMD+2.2)break;',
    '  }',
    '  vec3 col=vec3(0.);float al=0.;float jal=1.;',
    // A grazing pixel sees the same leaf, jelly or metal as the adjacent surface.
    // Shade its closest sample and apply coverage to the premultiplied silhouette.
    '  float edgeAlpha=0.;',
    '  if(uHeroPortrait&&!hit){',
    '    float threshold=.0012/(uPx*nearestT*ZOOM);',
    '    edgeAlpha=1.-smoothstep(threshold,threshold+.70*scale/ZOOM,cov);',
    '    if(edgeAlpha>0.){t=nearestT;h.y=nearestMat;}',
    '  }',
    '  if(hit||edgeAlpha>0.){',
    '    vec3 worldP=ro+rd*t;vec3 n=nrm(worldP);',
    Nursery ? '    vec3 p=nurseryModel(worldP);' : '    vec3 p=worldP;',
    '    vec3 lp=toLocal(p);',
    '    vec3 L=normalize(vec3(-0.55,0.80,0.62));',
    '    float ndl=dot(n,L);float fr=pow(1.-max(dot(n,-rd),0.),2.4);',
    '    vec3 rf=reflect(rd,n);',
    '    float sp=pow(max(dot(rf,L),0.),60.);',
    '    if(h.y<0.5){',
    // 정면의 대표색은 원화에서 보이는 색이다. 밝은 종이 위에 합성될 몫을 먼저 빼고,
    // 얇은 팔·가장자리에서는 뒤의 실제 화면이 더 많이 비치도록 한다.
    '      float ndv=clamp(dot(n,-rd),0.,1.);',
    '      float limb=smoothstep(-0.055,0.075,sdBody(lp));',
    // A palm held in front of the belly transmits the character's dye. Only an
    // outstretched palm has the bright, translucent edge of a thin piece of jelly.
    '      float bellyBehind=0.;',
    '      float officeSkin=uPropGrip?0.:uOfficeActing.x;',
    '      float handPose=max(officeSkin,uPrivacyCover);',
    // The resting hand keeps its own light while its partner reaches.
    '      if(uPropGrip && limb>.01){',
    '        float left=uOfficeL.w*smoothstep(.23,.72,tipL().z);',
    '        float right=uOfficeR.w*smoothstep(.23,.72,tipR().z);',
    '        float nearRight=length(lp-tipL())-length(lp-tipR());',
    '        handPose=max(handPose,mix(left,right,smoothstep(-.08,.08,nearRight)));}',
    '      if(handPose>0. && limb>.01){',
    '        vec3 inward=normalize(toLocal(p+rd*.26)-lp);',
    '        float back=min(sdBody(lp+inward*.30),sdBody(lp+inward*.58));',
    '        bellyBehind=(1.-smoothstep(-.065,.12,back))*handPose;}',
    '      float depth=ndv*mix(1.0,.26+.55*bellyBehind,limb);',
    '      jal=mix(0.55,0.88,smoothstep(0.,0.80,depth));',
    '      vec3 paper=vec3(0.99,0.973,0.945);',
    '      vec3 c=clamp((uTint-paper*0.12)/0.88,0.,1.);',
    '      vec3 dye=(vec3(1.)-c)*0.58+vec3(0.045);',
    '      float edge=1.-smoothstep(0.09,0.70,ndv);',
    '      float flank=smoothstep(0.45,0.90,n.x);',
    '      c-=dye*(edge*0.65+flank*0.19+smoothstep(-0.1,0.8,-ndl)*0.32);',
    '      float scatter=(1.-smoothstep(0.18,0.9,depth))*(0.45+0.55*max(ndl,0.));',
    '      c=mix(c,vec3(1.,0.99,0.95),0.16*scatter);',
    // 바닥을 돌아 나오는 빛: 앞쪽은 부드럽게 겹치고 모서리와 팔다리는 더 밝다.
    '      float body=1.-limb;',
    '      float dome=smoothstep(0.09,0.93,lp.y);',
    '      c=mix(c,vec3(1.,0.995,0.95),dome*(0.09+0.18*max(0.,-n.x)));',
    '      float seam=exp(-pow(abs(abs(lp.x)-0.715)/0.045,2.))*smoothstep(0.,0.3,lp.y+0.30)*(1.-smoothstep(0.19,0.38,lp.y));',
    '      c-=vec3(0.08,0.10,0.09)*seam*(1.-.68*officeSkin);',
    '      c-=vec3(0.08,0.093,0.085)*smoothstep(0.38,0.93,1.-ndv);',
    '      float backfill=exp(-dot((lp.xy-vec2(0.43,0.04))/vec2(0.17,0.55),(lp.xy-vec2(0.43,0.04))/vec2(0.17,0.55)));',
    '      c=mix(c,vec3(1.),backfill*0.10*body);',
    '      float band=lp.y+0.325-0.115*lp.x*lp.x;',
    '      float foot=exp(-band*band/0.0036)*body;',
    '      float lowerGlow=exp(-pow(abs(band+0.14+0.025*n.x)/0.058,2.))*body;',
    '      vec3 dyeBand=dye*1.36;float peak=max(c.r,max(c.g,c.b));',
    '      c-=(dyeBand-vec3(0.05*peak))*foot;c+=c*c*0.050*foot;',
    '      float below=1.-smoothstep(-0.17,0.04,band);',
    '      c-=dye*0.40*below*body;c+=c*c*0.06*below*body;',
    '      c=mix(c,vec3(1.),lowerGlow*(0.18+0.22*edge));',
    '      vec2 under=(lp.xy-vec2(0.43,-0.36))/vec2(0.23,0.09);',
    '      float pool=exp(-dot(under,under))*(0.35+0.65*ndv)*body;',
    '      c+=c*c*pool*0.16;',
    '      vec2 fleck=(lp.xy-vec2(0.47,-0.275))/vec2(0.145,0.025);',
    '      vec2 lowerFleck=(lp.xy-vec2(0.32,-0.483))/vec2(0.18,0.018);',
    '      c=mix(c,vec3(0.97,1.,0.98),body*(exp(-dot(fleck,fleck))*0.64+exp(-dot(lowerFleck,lowerFleck))*0.40));',
    '      float sideGlow=exp(-pow(abs(band-0.07)/0.055,2.))*pow(abs(n.x),2.)*body;',
    '      c=mix(c,vec3(1.),sideGlow*0.75);',
    // 주광은 왼쪽 위의 비스듬한 소프트박스. 가장자리에는 그 뒤의 작은 반사광이 돈다.
    '      vec2 keyUV=rot(0.66)*(n.xy-vec2(-0.36,0.56));',
    '      float key=1.-smoothstep(0.52,1.30,length(keyUV/vec2(0.24,0.15)));',
    '      key*=smoothstep(0.3,0.64,n.z);',
    '      float fres=pow(1.-ndv,3.1);',
    '      float rim=fres*(0.10+0.66*smoothstep(-0.55,0.88,dot(n,normalize(vec3(-0.55,0.75,0.)))));',
    '      float shoulder=exp(-pow(abs(ndv-0.32)/0.11,2.))*max(0.,dot(n,normalize(vec3(-0.68,0.71,0.))));',
    // 옆광이 손바닥에 닿으면 부드러운 안쪽 그림자와 작은 반사광이 함께 보인다.
    '      float palm=limb*(0.5+0.5*smoothstep(-0.4,0.9,n.y));',
    '      float palmShade=exp(-pow(abs(ndv-0.46)/0.21,2.))*limb*(1.-.68*officeSkin);',
    '      c-=vec3(0.095,0.086,0.09)*palmShade;',
    '      float glassWall=exp(-pow(abs(ndv-0.44)/0.14,2.));',
    '      c-=vec3(0.13,0.12,0.14)*glassWall*smoothstep(0.0,0.9,lp.y)*body;',
    '      c+=vec3(0.06,0.04,0.005)*pow(1.-ndv,3.)*body;',
    '      float wideKey=exp(-dot(keyUV/vec2(0.48,0.30),keyUV/vec2(0.48,0.30)));',
    '      c=mix(c,vec3(1.,0.99,0.95),wideKey*(0.16+0.28*palm));',
    '      vec2 edgeLight=rot(0.64)*(n.xy-vec2(-0.57,0.68));',
    '      float softbox=exp(-dot(edgeLight/vec2(0.42,0.11),edgeLight/vec2(0.42,0.11)));',
    '      vec2 palmUV=(n.xy-vec2(-0.26,0.62))/vec2(0.29,0.23);',
    '      float palmKey=exp(-dot(palmUV,palmUV))*palm;',
    '      float reflection=clamp(0.30*softbox+0.45*palmKey+key*0.80+rim+shoulder*0.47,0.,0.94);',
    // A forward hand reflects the belly along its underside; the small
    // exposed palm still catches the portrait softbox.
    '      if(uPropGrip && bellyBehind>0.){float palmDist=min(length(lp-tipL()),length(lp-tipR()));',
    '        reflection*=1.-.72*bellyBehind*limb*smoothstep(.07,.29,palmDist);}',
    '      if(officeSkin>0.){',
    '        float arm=limb*officeSkin,wrap=clamp(.57+.43*ndl,0.,1.);',
    '        vec3 reflectedDye=mix(uTint*.79,uTint+(1.-uTint)*.16,wrap);',
    '        c=mix(c,reflectedDye,arm*(.32+.12*bellyBehind));',
    '        float pad=1.-smoothstep(.14,.43,min(length(lp-tipL()),length(lp-tipR())));',
    '        float lowerSide=1.-smoothstep(-.65,.42,n.y);',
    '        float density=.045+(.085+.14*pad)*lowerSide+.13*(1.-smoothstep(.04,.64,ndv));',
    '        c*=1.-arm*bellyBehind*density;jal=mix(jal,.94,arm*bellyBehind*.65);',
    // A continuous, soft reflection reads as stretched jelly. Independent tight
    // highlights at the elbow, wrist and tip made each section read as a muscle.
    '        float faceLight=smoothstep(-.04,.56,n.z);',
    '        vec2 padUV=keyUV/vec2(.32,.235);float padLight=exp(-dot(padUV,padUV));',
    '        float mittenLight=(.30*wideKey+(.16+.46*pad)*padLight)*faceLight+(.26+.18*pad)*rim;',
    '        reflection=mix(reflection,mittenLight,arm);}',
    '      if(uFingerHeart.x>.05 && limb>.01){',
    '        vec3 q=heartSpace(lp,heartPalm(uFingerHeart.z<0.?tipL():tipR()),uFingerHeart.z);',
    '        if(dot(q,q)<.21){',
    '          vec2 d=heartDigits(q);float hand=smoothstep(.07,.76,uFingerHeart.x)*(1.-smoothstep(.31,.44,length(q)));',
    '          float crease=(1.-smoothstep(.002,.045,abs(d.x-d.y)))*smoothstep(.22,.30,q.y);',
    '          float under=smoothstep(.002,.021,d.x)*(1.-smoothstep(.018,.065,d.x))*smoothstep(.16,.26,q.y)*smoothstep(-.03,.040,q.z);',
    '          c=mix(c,uTint*(.89+.11*max(n.y,0.)),.37*hand);',
    '          c*=1.-hand*uFingerHeart.y*(.23*crease+(.17+.12*uFaceCompact)*under);',
    '          reflection*=1.-.49*hand;jal=mix(jal,.91,.55*hand);}}',
    '      c=mix(c,vec3(1.,0.998,0.976),reflection);jal=mix(jal,1.,reflection);',
    // 정면의 몸통 안쪽에만 원화에서 잰 흡광·산란량을 적용한다. 눈, 팔, 실루엣과 알파는 독립적으로 그린다.
    '      const vec3 artF=normalize(vec3(0.,0.315-1.42,-CAMD));',
    '      vec3 ray=lp-vec3(-0.092,1.42,CAMD);vec2 uv=vec2(ray.x,dot(ray.yz,vec2(-artF.z,artF.y)))/(dot(ray,artF)*ZOOM);',
    '      vec2 art=(vec2(0.5+uv.x*0.5,0.5-uv.y*0.5)*350.+vec2(1.,-2.)-vec2(73.,75.))/239.;',
    '      vec2 field=texture(uGelOptics,art).rg*255.;',
    '      float d=clamp(field.r/145.-0.85,-0.85,1.);float k=(field.g-128.)/510.;',
    '      vec3 basis=min(1.-uTint,uTint);',
    '      vec3 target=uTint+basis*d+vec3(k);',
    '      vec3 optical=clamp((target-(1.-jal)*paper)/max(0.05,jal),0.,1.);',
    '      float interior=(1.-smoothstep(0.004,0.070,sdBody(lp)))*smoothstep(0.01,0.40,n.z)*smoothstep(0.04,0.24,lp.z);',
    '      interior*=mix(0.56,0.99,smoothstep(0.,0.27,-lp.y));',
    // 사진에서 샘플한 어깨의 밝은 무늬는 회전 때 약해지고 실제 표면 방향에 따른 반사광이 드러난다.
    '      float moving=clamp(length(uGaze*vec2(0.68,0.39))+abs(uGelLean)*4.0,0.,0.75);',
    '      interior*=1.-moving*smoothstep(-0.21,0.53,lp.y);',
    Nursery ? '      interior*=1.-.68*uNurseryForm.y;' : '',
    '      c=mix(c,optical,interior*smoothstep(0.05,0.97,uOrbit.y));',
    // The short, soft contact shadow belongs on the belly under a forward arm.
    // A rim drawn around the arm would also outline the outer silhouette.
    '      if(uOfficeActing.x>0. && limb<.65 && abs(lp.y-.14)<.57){',
    '        vec3 probe=toLocal(p+normalize(.52*L-.48*rd)*.25);',
    '        float leftGap=armShadowDistance(probe,shL(),tipL(),-1.,uOfficeL.w);',
    '        float rightGap=armShadowDistance(probe,shR(),tipR(),1.,uOfficeR.w);',
    '        float contact=(1.-smoothstep(-.015,.16,min(leftGap,rightGap)))*(1.-smoothstep(.08,.65,limb));',
    '        vec3 shadowTint=mix(vec3(.65,.68,.71),uTint*.4+.60,.34);',
    '        float shadow=uPropGrip?.37*max(uOfficeL.w,uOfficeR.w):.76;',
    '        c=mix(c,c*shadowTint,shadow*contact*uOfficeActing.x);}',
    // The air pocket is seen through the jelly surface. Use the camera ray in body space
    // so the pocket stays inside the character when seen from either side or from the back.
    '      if(uBubble.z>0.002){',
    '        vec3 centre=vec3(uBubble.xy,0.19);',
    '        vec3 rayLocal=normalize(toLocal(nurseryModel(worldP+rd*0.52))-lp);',
    '        vec3 offset=lp-centre;float depth=-dot(offset,rayLocal);',
    '        vec3 nearest=offset+rayLocal*depth;float dAir=length(nearest)/uBubble.z;',
    '        if(depth>0.015&&dAir<1.11){',
    '          float aa=clamp(uPx*0.76/uBubble.z,0.022,0.16);',
    '          float mask=1.-smoothstep(1.-aa,1.+aa,dAir);',
    '          vec3 bn=normalize(nearest/uBubble.z-rayLocal*sqrt(max(0.,1.-dAir*dAir)));',
    '          float fres=pow(clamp(dAir,0.,1.),4.);',
    '          vec3 inner=mix(c,c*.91+vec3(.015,.048,.04),.66);',
    '          float lower=pow(max(0.,dot(bn,normalize(vec3(.38,-.62,.44)))),4.);',
    '          inner=mix(inner,c*vec3(.35,.60,.56),.72*fres+.24*lower);',
    '          float pearl=exp(-pow((bn.x+.34)/.20,2.)-pow((bn.y-.46)/.13,2.));',
    '          float glint=exp(-pow((bn.x-.49)/.25,2.)-pow((bn.y+.59)/.12,2.));',
    '          float arc=fres*max(0.,bn.y*.66-bn.x*.44+.28);',
    '          inner=mix(inner,vec3(.98,1.,.96),min(.92,1.16*pearl+.72*arc+.5*glint));',
    '          c=mix(c,inner,mask*mix(.95,.78,smoothstep(.05,.90,depth)));',
    '        }',
    '      }',
    // 얼굴
    // A lifted jelly hand can pass in front of the mouth. Keep the ink on the face.
    '      if(n.z>0.15&&lp.z>0.&&(max(handPose,uFingerHeart.x)<.001||sdBody(lp)<.024)){',
    '        vec2 fp=lp.xy-vec2(0.020,0.);vec2 gz=uGaze*vec2(0.032,0.024);',
    '        if(uOfficeTraits.w>0.){float age=uOfficeTraits.w;fp.y+=.077*age;fp.x/=1.+.08*age;',
    '          vec2 blush=(vec2(abs(fp.x),fp.y)-vec2(.43,.26))/vec2(.13,.075);',
    '          c=mix(c,vec3(1.,.74,.64),.22*age*exp(-dot(blush,blush)));}',
    Nursery ? '        if(uNurseryForm.y>0.){float age=uNurseryForm.y;vec2 blush=(vec2(abs(fp.x),fp.y)-vec2(.42,.217))/vec2(.149,.085);' : '',
    Nursery ? '          float warm=exp(-dot(blush,blush))*.46*age;c=mix(c,vec3(.99,.64,.58),warm);' : '',
    Nursery ? '          fp.y+=.202*age;fp.x/=1.+.145*age;}' : '',
    '        float aa=uPx*0.84;float hlL,hlR,tg;float sm=uFaceCompact;',
    '        if(uMassageFace.z>.001){',
    '          vec2 cheek=(vec2(abs(fp.x),fp.y)-vec2(.365,.369+.027*uMassageFace.z))/vec2(.115,.056);',
    '          c=mix(c,vec3(.99,.66,.60),.22*uMassageFace.z*exp(-dot(cheek,cheek)));',
    '        }',
    '        float eyeScale=1.+sm*((uFace==1||uFace==3)?0.065:0.14);',
    '        float dl=eye((fp-vec2(-EYE.x,EYE.y)-gz)/eyeScale,uEL,uEyeS,hlL)*eyeScale-sm*0.005;',
    '        float dr=eye((fp-vec2(EYE.x,EYE.y)-gz)/eyeScale,uER,uEyeS,hlR)*eyeScale-sm*0.005;',
    // 윤곽은 유지하되 축소 시 얇은 펜 선은 한 단계 굵게, 자주 묻히는 입은 아래로 조금 더 띄운다.
    '        vec2 mouthPt=(fp-vec2(0.,MOUTHY-sm*0.030)-gz*0.6)/vec2(1.+sm*0.14,1.+sm*0.16);',
    Nursery ? '        mouthPt/=vec2(1.-.42*uNurseryForm.y,1.-.08*uNurseryForm.y);' : '',
    '        float dm=mouth(mouthPt,uMW,tg)-sm*0.012;',
    // A hatchling's resting mouth is a softly parted lip; the familiar smile forms as the jaw widens.
    Nursery ? '        float babyLip=uNurseryForm.y*uMW[0];if(babyLip>0.){vec2 lip=mouthPt+vec2(0.,.023);' : '',
    Nursery ? '          lip.y+=.024*exp(-lip.x*lip.x/.009801);float parted=(length(lip/vec2(.139,.062))-1.)*.062;dm=mix(dm,parted-sm*.009,babyLip);}' : '',
    '        float eyeDist=min(dl,dr),eyeInk=1.-smoothstep(-aa,aa,eyeDist);float ink=eyeInk;',
    '        float inkm=1.-smoothstep(-aa,aa,dm);',
    '        float sg=sign(uBrow+1e-4);float ba=abs(uBrow);',
    '        float browY=EYE.y+((uFace==1||uFace==3)?0.225:0.139)+sm*0.022;',
    '        float bl=seg(fp-gz,vec2(-0.298,browY+0.022*sg),vec2(-0.155,browY-0.022*sg));',
    '        float br=seg(fp-gz,vec2(0.289,browY+0.020*sg),vec2(0.153,browY-0.016*sg));',
    '        ink=max(ink,(1.-smoothstep(-aa,aa,min(bl,br)-0.019-sm*0.007))*smoothstep(0.02,0.6,ba));',
    '        float ponder=arc(fp-gz-vec2(-0.216,browY+0.014),0.080,0.020)-0.018-sm*0.010;',
    '        ink=max(ink,(1.-smoothstep(-aa,aa,ponder))*uMW[4]);',
    '        vec3 inkc=vec3(0.055,0.062,0.063);',
    // 짙은 몸색에서 점 눈은 검은 중심과 밝은 가장자리, 눈썹과 다문 입은 크림색 선으로 읽힌다.
    '        float tintLuma=dot(uTint,vec3(0.2126,0.7152,0.0722));',
    '        float darkFace=1.-smoothstep(0.16,0.43,tintLuma);',
    '        vec3 openMouth=vec3(0.32,0.11,0.12);float openW=clamp(uMW[1]+uMW[2]+uMW[7],0.,1.);',
    Nursery ? '        openW=max(openW,.86*babyLip);openMouth=mix(openMouth,vec3(.47,.18,.20),babyLip);' : '',
    '        vec3 mouthLine=inkc;',
    '        if(darkFace>0.){',
    '          vec3 cream=vec3(0.965,0.914,0.81);float rimWidth=0.014+0.036*sm;',
    '          float dotEye=(dl<dr?uEL[0]:uER[0])*(1.-uMassageFace.x);',
    '          float eyeRim=(1.-smoothstep(-aa,aa,eyeDist-rimWidth))*dotEye;',
    '          float lipRim=(1.-smoothstep(-aa,aa,dm-rimWidth*0.77))*openW;',
    '          float rim=max(eyeRim,lipRim)*darkFace;c=mix(c,cream,rim);jal=max(jal,rim);',
    '          mouthLine=mix(inkc,cream,darkFace);inkc=mix(inkc,cream,darkFace*(1.-dotEye*eyeInk));',
    '          openMouth=mix(openMouth,vec3(0.47,0.22,0.25),darkFace);',
    '        }',
    '        c=mix(c,inkc,ink);jal=max(jal,max(ink,inkm));',
    '        c=mix(c,mix(mouthLine,openMouth,openW),inkm);',
    '        c=mix(c,vec3(1.0,0.55,0.58),tg*inkm);',
    '        float glassLight=smoothstep(-0.015,0.067,fp.y-EYE.y-gz.y)*max(uEL[0],uER[0]);',
    '        c+=vec3(0.090,0.087,0.081)*glassLight*ink;',
    '        c=mix(c,vec3(0.90,0.90,0.87),max(hlL,hlR)*ink*'+ (Nursery ? '(.66+.29*uNurseryForm.y)' : '0.66') +');',
    '        vec2 sp2=fp-vec2(0.50,EYE.y+0.14);float dd=length(sp2*vec2(1.,0.72)+vec2(0.,max(sp2.y,0.)*0.5))-0.05;',
    '        c=mix(c,vec3(0.66,0.88,1.0),(1.-smoothstep(-aa,aa,dd))*0.9*uSweat);',
    '      }',
    '      col=c;',
    Seed ? '    }else if(h.y>55.5){col=nurserySeedColor(worldP,n,L,rd,h.y);' : '',
    Nursery ? '    }else if(h.y>49.5){col=clayColor(worldP,n,L,h.y,-rd);' : '',
    '    }else{',
    '      vec3 base=matCol(h.y);float wrap=ndl*0.40+0.60;float gloss=0.35;',
    '      if(h.y>0.5&&h.y<2.5){base=mix(base*0.92,base*1.10,smoothstep(-0.3,0.8,n.y));wrap=ndl*0.22+0.80;gloss=0.12;}',
    '      if(h.y>7.5&&h.y<8.5){',
    '        vec3 s=scarfLoop(lp),t=scarfTail(lp);vec2 profile=scarfProfile(lp);bool tail=profile.y<profile.x;',
    '        vec2 uv=tail?t.xy*vec2(23.,19.):vec2(atan(s.x,s.z)*9.5,s.y/0.070);',
    '        uv.y+=0.045*sin(uv.x*2.0);float stitchRow=floor(uv.y+0.5);uv.x+=0.48*stitchRow;',
    '        vec2 yarn=vec2(fract(uv.x+0.5)-0.5,fract(uv.y+0.5)-0.5);',
    '        float depth=exp(-pow((yarn.y-0.66*yarn.x)/0.30,2.)-pow(yarn.x/0.54,4.));',
    '        float under=exp(-pow((yarn.y-0.66*yarn.x+0.33)/0.17,2.));',
    '        float detail=smoothstep(0.7,3.6,(tail?0.051:0.070)/max(0.0001,uPx*1.15));',
    '        if(tail&&t.y< -0.154)detail*=0.16;',
    '        float fiber=0.82+0.12*smoothstep(-0.5,0.85,ndl)+detail*(0.063*depth-0.055*under);',
    '        base=mix(vec3(0.98,0.944,0.870),vec3(1.,0.986,0.94),depth*detail)*fiber;',
    '        base*=tail?0.977:1.;gloss=0.025;wrap=0.96+0.04*max(0.,ndl);',
    '      }',
    '      if((h.y>2.5&&h.y<3.5)||(h.y>8.5&&h.y<9.5)||(h.y>12.5&&h.y<13.5)||(h.y>10.5&&h.y<11.5))gloss=1.;',
    '      float env=0.30+0.45*smoothstep(-0.2,0.9,rf.y)+0.9*smoothstep(0.30,0.05,length(rf.xy-vec2(-0.45,0.55)));',
    '      col=base*wrap+vec3(env)*(0.03+0.26*fr)*gloss+vec3(1.)*sp*0.6*gloss+base*fr*0.22;',
    '      if(h.y>33.5&&h.y<34.5){',
    '        float softbox=exp(-dot((rf.xy-vec2(-0.44,0.60))/vec2(0.39,0.32),(rf.xy-vec2(-0.44,0.60))/vec2(0.39,0.32)));',
    '        col=mix(vec3(0.065,0.061,0.069),vec3(0.19,0.16,0.17),0.55*smoothstep(-0.77,0.9,ndl)+0.45*fr);',
    '        col+=vec3(0.27,0.26,0.24)*softbox+vec3(0.18)*sp;',
    '      }else if(h.y>34.5&&h.y<35.5){',
    '        col=mix(vec3(0.51,0.38,0.27),vec3(0.98,0.84,0.64),smoothstep(-0.59,0.8,ndl));',
    '      }',
    // 금관은 흰 천장과 좌우의 반사판, 낮은 곳의 따뜻한 그늘을 비춘다. 보석·도자기·커피는 다른 광택으로 분리한다.
    '      if(h.y>8.5&&h.y<9.5){',
    '        float sky=smoothstep(-0.53,0.55,rf.y);',
    '        float stripL=exp(-pow(abs((rf.x+0.68-0.16*rf.y)/0.27),2.))*smoothstep(-0.70,0.65,rf.z);',
    '        float stripR=exp(-pow(abs((rf.x-0.73+0.10*rf.y)/0.18),2.))*smoothstep(-0.35,0.52,rf.z);',
    '        float dark=exp(-pow(abs((rf.x-0.48)/0.22),2.))*smoothstep(-0.2,0.5,rf.z);',
    '        float radiance=clamp(0.24+0.31*sky+0.21*max(0.,ndl)+0.32*stripL+0.22*stripR-0.13*dark,0.,1.);',
    '        col=mix(vec3(0.58,0.378,0.133),vec3(1.,0.825,0.42),radiance);',
    '        float card=clamp(0.62*stripL+0.53*stripR+0.70*pow(max(0.,dot(rf,normalize(vec3(-0.39,0.69,0.60)))),8.)+0.22*fr,0.,1.);',
    '        col=mix(col,vec3(1.,0.97,0.80),card);',
    '      }else if(h.y>30.5&&h.y<31.5){',
    '        float lit=smoothstep(-0.61,0.93,ndl),floorGlow=exp(-pow(abs(n.y+0.79)/0.22,2.));',
    '        col=mix(vec3(0.52,0.31,0.086),vec3(1.,0.834,0.47),0.13+0.81*lit);',
    '        col+=floorGlow*vec3(0.14,0.125,0.065);',
    '        vec2 specUV=(n.xy-vec2(-0.41,0.51))/vec2(0.39,0.34);',
    '        col=mix(col,vec3(1.,0.989,0.883),0.90*exp(-dot(specUV,specUV)));',
    '      }else if(h.y>29.5&&h.y<30.5){',
    '        float facet=clamp(dot(n,normalize(vec3(-0.78,0.52,0.34)))*0.90+0.34,0.,1.);',
    '        col=mix(vec3(0.40,0.019,0.064),vec3(0.89,0.090,0.174),facet);',
    '        col=mix(col,vec3(1.,0.94,0.89),0.93*smoothstep(0.72,0.96,facet));',
    '        col+=vec3(0.12,0.008,0.015)*(1.-smoothstep(0.1,0.80,n.y));',
    '      }else if(h.y>31.5&&h.y<32.5){',
    '        float glaze=clamp(0.55+0.43*ndl+0.145*n.y,0.,1.);',
    '        col=mix(vec3(0.72,0.60,0.46),vec3(1.0,0.971,0.912),glaze);',
    '        vec2 card=(rf.xy-vec2(-0.63,0.18))/vec2(0.36,0.69);float window=exp(-dot(card,card));',
    '        col=mix(col,vec3(1.,0.995,0.97),0.66*window+0.15*fr);',
    '      }else if(h.y>32.5&&h.y<33.5){',
    '        vec3 coffee=cupSpace(heldObjectSpace(handAt(p,tipR())));',
    '        float men=length(coffee.xz)/0.198;',
    '        float milk=exp(-pow(abs((men-0.91)/0.053),2.))*(0.48+0.52*smoothstep(-0.10,0.12,-coffee.z));',
    '        col=mix(vec3(0.24,0.126,0.075),vec3(0.50,0.304,0.175),milk);',
    '        col+=vec3(0.22,0.12,0.055)*smoothstep(0.03,0.18,-coffee.z);',
    '        col+=vec3(0.13,0.095,0.055)*smoothstep(0.1,0.95,n.y)*exp(-pow(abs((coffee.z+0.114+0.19*coffee.x)/0.021),2.));',
    '      }',
    '      if(uNeck==1&&h.y>3.5&&h.y<4.5&&lp.y<0.30){',
    '        vec3 bow=lp-vec3(0.012,0.014,bodyR(0.014)+0.051);float ax=abs(bow.x);',
    '        float crease=exp(-pow((bow.y-0.018)/0.026,2.))*(1.-smoothstep(0.085,0.23,ax))*smoothstep(0.063,0.10,ax);',
    '        float light=smoothstep(-0.68,1.,ndl);col=mix(vec3(0.51,0.105,0.17),vec3(0.89,0.27,0.30),light);',
    '        float loft=exp(-dot((vec2(ax,bow.y)-vec2(0.215,0.071))/vec2(0.09,0.06),(vec2(ax,bow.y)-vec2(0.215,0.071))/vec2(0.09,0.06)));',
    '        col*=1.-0.20*crease;float silk=exp(-dot((n.xy-vec2(-0.42,0.40))/vec2(0.40,0.34),(n.xy-vec2(-0.42,0.40))/vec2(0.40,0.34)));',
    '        col=mix(col,vec3(1.,0.66,0.65),clamp(0.40*silk+0.14*loft,0.,0.54));',
    '      }',
    // 이어컵·펠트·면직물은 젤리의 점광 반사 대신 넓은 반사와 접힘 그늘로 구분한다.
    '      if(h.y>23.5&&h.y<28.5){',
    '        float soft=smoothstep(-0.80,0.95,ndl);float face=smoothstep(-0.10,0.95,n.z);',
    '        vec2 lb=(n.xy-vec2(-0.39,0.54))/vec2(0.54,0.39);float windowLight=exp(-dot(lb,lb));',
    '        if(h.y<24.5){',
    '          col=mix(vec3(0.48,0.345,0.55),vec3(0.84,0.71,0.90),0.14+0.71*soft+0.15*face);',
    '          col+=vec3(0.103,0.090,0.103)*windowLight;',
    '        }else if(h.y<25.5){',
    '          col=mix(vec3(0.68,0.585,0.59),vec3(0.985,0.956,0.916),0.09+0.79*soft+0.12*face);',
    '          col+=vec3(0.09,0.084,0.080)*windowLight;',
    '        }else if(h.y<26.5){',
    '          vec3 loc=beretSpace(lp);',
    '          col=mix(vec3(0.53,0.146,0.176),vec3(0.91,0.392,0.412),0.07+0.74*soft+0.19*face);',
    '          vec2 loft=(loc.xy-vec2(-0.19,0.063))/vec2(0.23,0.102);',
    '          float napLight=exp(-dot(loft,loft))*smoothstep(-0.1,0.28,loc.z);',
    '          col+=vec3(0.068,0.100,0.095)*windowLight+vec3(0.053,0.065,0.060)*napLight;',
    '          float rolled=smoothstep(-0.025,0.14,-loc.y);col*=1.-0.15*rolled;',
    '          float nap=sin(59.*loc.x+21.*loc.z)*sin(56.*loc.y-17.*loc.z);col+=vec3(0.005*nap)*(1.-smoothstep(0.007,0.022,uPx));',
    '          float crease=exp(-pow((loc.y+0.115+0.026*loc.x)/0.019,2.))*(1.-smoothstep(0.05,0.41,abs(loc.x)));',
    '          col*=1.-0.095*crease;col+=0.032*pow(1.-max(0.,dot(n,-rd)),2.);',
    '        }else{',
    '          vec3 loc=chefSpace(lp);',
    '          col=mix(vec3(0.777,0.734,0.700),vec3(0.998,0.984,0.954),0.10+0.70*soft+0.20*face);',
    '          if(h.y<27.5){float seam=exp(-pow((loc.y-0.076)/0.012,2.));col*=1.-0.068*seam;',
    '            col-=vec3(0.041,0.034,0.030)*smoothstep(0.035,0.106,loc.y);',
    '          }else{float pleat=0.5+0.5*cos(atan(loc.z,loc.x)*11.);',
    '            col-=vec3(0.069,0.062,0.052)*pow(pleat,4.)*(1.-smoothstep(0.10,0.32,loc.y));}',
    '        }',
    '      }',
    '      if(h.y>0.5&&h.y<1.5&&uTop==1){',
    '        vec3 q=crownLocal(lp,p);bool right=q.x>0.091;vec3 b=blade(q,right);',
    '        float u=clamp(0.5+b.x/(right?0.404:0.354),0.,1.),v=b.y/0.105;',
    '        float l=clamp(0.52+0.36*ndl+0.18*n.z,0.,1.);',
    // 왼쪽은 위쪽 가장자리에서, 말린 오른쪽 잎은 아래쪽 면에서 빛을 받는다.
    '        float arch=right?(-0.30+0.27*u):(0.31-0.17*u);',
    '        vec2 patchUV=vec2((u-(right?0.52:0.60))/(right?0.48:0.50),(v-arch)/(right?0.43:0.79));',
    '        float lifted=exp(-dot(patchUV,patchUV));',
    '        float fold=exp(-pow((v-arch-(right?0.48:-0.49))/(right?0.36:0.60),2.))*(1.-smoothstep(0.33,0.96,u));',
    '        float root=(1.-smoothstep(0.,0.26,u))*(right?0.62:0.94);',
    '        float light=clamp(0.18+0.53*l+0.24*lifted-0.20*fold-0.21*root,0.,1.);',
    '        col=mix(vec3(0.16,0.33,0.036),vec3(0.76,0.969,0.38),light);',
    '        vec2 key=(n.xy-vec2(-0.43,0.54))/vec2(0.56,0.34);',
    '        col+=vec3(0.061,0.058,0.042)*exp(-dot(key,key));',
    '        col+=vec3(0.055,0.048,0.025)*pow(1.-clamp(dot(n,-rd),0.,1.),2.8)*max(0.,ndl);',
    '      }',
    '      if(h.y>1.5&&h.y<2.5&&uTop==1){float shine=max(0.,dot(n,normalize(vec3(-0.62,0.29,0.73))));col=mix(vec3(0.29,0.46,0.09),vec3(0.68,0.84,0.30),0.18+0.74*shine);}',
    '      if(uTop==2&&h.y>6.5&&h.y<7.5){',
    '        vec2 c=crownLocal(lp,p).xy-vec2(0.058,1.180);float r=length(c);',
    '        float a=atan(c.y,c.x)-1.52;float axis=mod(a+0.62832,1.25664)-0.62832;',
    '        float midrib=exp(-pow((r*sin(axis))/0.028,2.))*(1.-smoothstep(0.07,0.21,r));',
    '        col=mix(vec3(0.74,0.36,0.46),vec3(1.,0.76,0.83),clamp(0.48+0.36*ndl+0.20*smoothstep(0.05,0.25,r)-0.18*midrib,0.,1.));',
    '        col+=vec3(0.059,0.078,0.064)*smoothstep(0.24,0.88,ndl)*smoothstep(0.15,0.64,n.z);',
    '      }',
    '      if(uTop==2&&(uHat==0||uHat==1||uHat==5)&&lp.y>0.7){',
    '        vec3 q=crownLocal(lp,p);',
    '        if(h.y>0.5&&h.y<1.5){',
    '          float u=clamp(abs(q.x-0.057)/0.365,0.,1.);',
    '          float v=(q.y-1.000-0.057*u+0.022*u*u)/0.074;',
    '          float underside=exp(-pow((v+0.43-0.32*u)/0.39,2.))*smoothstep(0.03,0.52,u);',
    '          float fold=exp(-pow((v-0.10+0.18*u)/0.33,2.))*(1.-smoothstep(0.44,1.,u));',
    '          float light=0.12+0.62*smoothstep(-0.77,0.86,ndl)+0.19*underside-0.21*fold;',
    '          col=mix(vec3(0.22,0.37,0.05),vec3(0.73,0.90,0.34),clamp(light,0.,1.));',
    '        }else if(h.y>4.5&&h.y<5.5&&length(q.xy-vec2(0.058,1.18))<0.12){',
    '          col=mix(vec3(0.85,0.54,0.10),vec3(1.,0.84,0.27),smoothstep(-0.6,0.82,ndl));',
    '          vec2 disk=(q.xy-vec2(0.058,1.18))/0.083;',
    '          vec2 gleam=(disk-vec2(-0.30,0.43))/vec2(0.48,0.38);',
    '          col+=vec3(0.10,0.12,0.04)*(1.-smoothstep(0.1,0.94,length(disk)));',
    '          col=mix(col,vec3(1.,0.96,0.72),0.67*exp(-dot(gleam,gleam)));',
    '        }',
    '      }',
    '      if(h.y>10.5&&h.y<11.5&&uTop==3){',
    '        float fres=pow(1.-max(0.,dot(n,-rd)),1.5);',
    '        col=mix(mix(uTint,vec3(0.08,0.43,0.39),0.25),vec3(0.45,0.75,0.69),fres*0.65);',
    '        vec2 softbox=(n.xy-vec2(-0.46,0.47))/vec2(0.55,0.49);',
    '        col=mix(col,vec3(0.96,1.,0.97),0.94*exp(-dot(softbox,softbox)));',
    '      }',
    // 안전모의 사출 플라스틱, 연필의 도장, 단조강과 노트북의 금속은 서로 다른 빛을 받는다.
    '      if(h.y>17.5&&h.y<18.5){',
    '        float sky=smoothstep(-0.84,0.84,ndl);',
    '        col=mix(vec3(0.68,0.405,0.082),vec3(1.,0.825,0.295),sky);',
    '        float window=exp(-dot((rf.xy-vec2(-0.52,0.68))/vec2(0.42,0.25),(rf.xy-vec2(-0.52,0.68))/vec2(0.42,0.25)));',
    '        col=mix(col,vec3(1.,0.976,0.77),0.68*window+0.21*pow(max(dot(n,normalize(vec3(-0.59,0.45,0.67))),0.),8.));',
    '        col=mix(col,vec3(1.,0.88,0.54),0.17*fr);',
    '        float rimLow=1.-smoothstep(-0.82,0.07,n.y);',
    '        col*=vec3(1.)-rimLow*vec3(0.07,0.16,0.24);',
    '      }else if(uHand==2&&(h.y>13.5&&h.y<16.5||h.y>18.5&&h.y<20.5)){',
    '        vec3 stick=pencilSpace(heldObjectSpace(handAt(p,tipR())));float light=smoothstep(-0.85,0.96,ndl);',
    '        if(h.y<14.5){float grain=0.5+0.5*sin(atan(stick.x,stick.z)*12.+stick.y*3.5);col=mix(vec3(0.76,0.56,0.37),vec3(0.985,0.841,0.631),0.16+0.69*light+0.12*grain);}',
    '        else if(h.y<15.5)col=mix(vec3(0.115,0.121,0.12),vec3(0.35,0.34,0.325),0.09+0.72*light);',
    '        else if(h.y<16.5)col=mix(vec3(0.66,0.255,0.25),vec3(0.961,0.578,0.524),0.10+0.83*light);',
    '        else if(h.y<19.5){float roundLight=smoothstep(-0.90,0.90,dot(normalize(vec2(-0.55,0.84)),normalize(stick.xz)));',
    '          col=mix(vec3(0.78,0.48,0.090),vec3(1.,0.815,0.285),0.30*light+0.65*roundLight);',
    '          col+=vec3(0.082,0.093,0.064)*pow(roundLight,9.);}',
    '        else{float bounce=smoothstep(-0.54,0.60,rf.y);col=mix(vec3(0.47,0.45,0.43),vec3(0.91,0.91,0.88),0.22+0.39*light+0.38*bounce);',
    '          col+=0.17*exp(-pow((rf.x+rf.y*0.35+0.47)/0.23,2.));}',
    '      }else if(h.y>19.5&&h.y<21.5){',
    '        vec3 tool=heldObjectSpace(handAt(p,tipR()));',
    '        float brushed=smoothstep(-0.28,0.73,rf.y+rf.x*0.59);',
    '        float steel=smoothstep(-0.70,0.86,ndl);',
    '        col=mix(vec3(0.39,0.40,0.41),vec3(0.71,0.71,0.695),steel)+0.11*brushed;',
    '        float stripe=(rf.y+rf.x*0.52-0.32)/0.15;col=mix(col,vec3(0.91,0.92,0.91),0.48*exp(-stripe*stripe));',
    '        col*=0.94+0.06*smoothstep(-0.24,0.13,tool.y);',
    '      }else if(h.y>16.5&&h.y<17.5){',
    '        vec3 book=heldObjectSpace(handAt(p,tipR()))-vec3(-0.24,-0.068,0.29);book.xz=rot(-0.46)*book.xz;',
    '        col=mix(vec3(0.57,0.54,0.55),vec3(0.80,0.77,0.76),0.42*smoothstep(-0.8,0.9,ndl)+0.58*smoothstep(-0.18,0.5,book.y+book.x*0.65));',
    '        col+=vec3(0.16)*pow(1.-max(dot(n,-rd),0.),2.)+vec3(0.11)*sp;',
    '        float badge=1.-smoothstep(0.034,0.044,length(book.xy-vec2(0.015,0.170)));',
    '        col=mix(col,vec3(0.88,0.85,0.84),badge*0.89);',
    '      }',
    '    }',
    // 주변 표면이 채광을 막는 곳만 짧게 샘플링한다. 손가락과 잔, 모자와 이마 사이에
    // 얕은 접촉 그늘이 생기고, 떨어진 소품에는 몸 위의 고정된 얼룩이 남지 않는다.
    '    if(uTop!=0||uHat!=0||uFace!=0||uNeck!=0||uHand!=0){',
    '      vec3 hemi=normalize(n*0.78+L*0.22);',
    '      float nearD=scene(worldP+hemi*0.043).x,farD=scene(worldP+hemi*0.118).x;',
    '      float crevice=0.60*clamp(1.-nearD/0.032,0.,1.)+0.40*clamp(1.-farD/0.087,0.,1.);',
    '      col*=vec3(1.)-vec3(0.18,0.21,0.23)*crevice;',
    '    }',
    WardrobeRenderer ? '    col*=gearVisibility(worldP,n);' : '',
    '    al=(h.y<0.5?jal:1.)*(hit?1.:edgeAlpha);',
    '  }else{',
    '    al=uHeroPortrait?0.:1.-smoothstep(0.,1.6,cov);',
    '    col=mix(uTint,vec3(1.),0.6);',
    // Partially covered silhouette pixels use the same fired clay as the vessel.
    Nursery ? '    if(nearestMat>55.5)col=vec3(.82,.76,.59);' : '',
    Nursery ? '    else if(nearestMat>51.5&&nearestMat<52.5)col=vec3(.43,.33,.23);' : '',
    Nursery ? '    else if(nearestMat>49.5)col=firedClay(nearestMat,.54);' : '',
    // Project the soft contact ellipse onto a vertical plane facing the current camera.
    '    vec3 floorCenter=vec3(uShake,BASE,0.);',
    '    float padT=dot(floorCenter.xz-ro.xz,uOrbit)/dot(rd.xz,uOrbit);',
    '    vec3 padWorld=ro+rd*padT-floorCenter;vec2 floorPoint=vec2(dot(padWorld,rt),padWorld.y);',
    '    vec2 pad=(floorPoint+vec2(0.,0.014))/vec2(1.04,0.079);',
    '    float sh=0.46*exp(-dot(pad,pad)*1.23)*(1.-smoothstep(0.78,0.99,abs(v.x)))*(1.-clamp(uHop*1.8,0.,0.72));',
    // The portrait shadow faces its camera. In an office shot it lies on the floor,
    // with a tighter contact patch at rest and a softer footprint as the jelly rises.
    '    if(uOfficeCamera.x>0. && rd.y<-.001){',
    '      vec2 foot=(ro+rd*((BASE-.013-ro.y)/rd.y)).xz-vec2(uShake,0.);',
    '      float lift=clamp(uHop*3.,0.,1.);',
    '      vec2 core=foot/vec2(.74,.47);',
    '      vec2 penumbra=(foot-vec2(.15+.08*lift,-.13))/vec2(1.07+.13*lift,.73+.11*lift);',
    '      float footprint=.25*(1.-lift)*exp(-2.4*dot(core,core))+.23*(1.-.38*lift)*exp(-1.5*dot(penumbra,penumbra));',
    '      sh=mix(sh,footprint,uOfficeCamera.x);',
    '    }',
    Nursery ? '    if(uNurseryPot.w>.001||uNurseryActor.w<.999){ sh=.46*planterContact(ro,rd,uNurseryPot.xyz,.69*max(.01,uNurseryPot.w))*smoothstep(0.,.25,uNurseryPot.w); vec3 foot=vec3(uNurseryActor.x,BASE,uNurseryActor.z);float scale=uNurseryActor.w;sh=max(sh,.46*nurseryFootprint(ro,rd,rt,foot,1.04*scale,.079*scale)*(1.-smoothstep(.02,.80,uNurseryHeight))*(1.-smoothstep(.85,1.,abs(v.x))));}' : '',
    WardrobeRenderer && WardrobeRenderer.officeFloorShadow ? '    sh=officeFloorShadow(ro,rd,sh);' : '',
    '    sh*=1.-uSharedScene;',
    '    col=mix(vec3(0.28,0.22,0.17),col,al/max(al+sh*(1.-al),1e-4));al+=sh*(1.-al);',
    '  }',
    // Lens transmission is applied at its own depth so real eyes and blinks stay visible through the glass.
    '  float surfaceT=hit?t:CAMD+3.;',
    '  if(uFace==1||uFace==2){',
    '    float nearT=CAMD-1.36;',
    '    vec3 nearP=toLocal(nurseryModel(ro+rd*nearT)),farP=toLocal(nurseryModel(ro+rd*(nearT+1.63)));',
    '    for(int i=0;i<2;i++){',
    '      float side=i==0?-1.:1.;vec3 a=eyewearSpace(unseatGlasses(nearP),side),b=eyewearSpace(unseatGlasses(farP),side);',
    '      vec3 q;float d;float lensT=lensIntersection(a,b,uFace,q,d);',
    '      if(lensT<surfaceT-0.002){',
    '        vec3 normal=normalize(vec3(0.48*q.xy,1.)),norm=faceforward(normal,b-a,normal);',
    '        vec3 rr=reflect(normalize(b-a),norm);float rim=1.-clamp(dot(norm,normalize(a-b)),0.,1.);',
    '        float panel=rr.x*side*0.58+rr.y*0.24+q.y*0.95;',
    '        float sky=smoothstep(-0.105,0.142,q.y+0.054*rr.y);',
    '        float light=exp(-pow((panel+0.155)/0.094,2.))*smoothstep(-0.12,0.10,q.y)*0.60;',
    '        float aa=max(0.002,uPx*0.70),inside=1.-smoothstep(-aa,0.,d);',
    '        if(uFace==1){',
    '          float film=0.033+0.13*rim+0.27*light;',
    '          col=mix(col,vec3(0.88,0.96,0.99),inside*film);',
    '        }else{',
    '          vec3 smoke=mix(vec3(0.11,0.105,0.138),vec3(0.228,0.282,0.337),sky);',
    '          vec3 through=col*vec3(0.48,0.49,0.56);',
    '          float card=exp(-pow((q.y+0.33*side*q.x-0.097+0.06*rr.y)/0.035,2.))*(0.55+0.45*sky);',
    '          vec3 glass=mix(smoke,through,0.29)+vec3(0.225,0.246,0.263)*light+vec3(0.109,0.132,0.147)*card;',
    '          col=mix(col,glass,inside);al=max(al,inside*0.92);',
    '          if(inside>0.5)surfaceT=lensT;', // Wardrobe meshes behind dark glass share the same occlusion depth.
    '        }',
    '      }',
    '    }',
    '  }',
    // Place the source on the liquid, then shear into world-up coordinates so
    // the vapor can rise vertically even as a wrist tips the mug to smell it.
    '  if(uHand==1){',
    '    float nearT=CAMD-1.25;vec3 origin=ro+rd*nearT,tip=tipR();',
    '    vec3 start=cupSpace(heldObjectSpace(handAt(nurseryModel(origin),tip)));',
    '    vec3 ray=cupSpace(heldObjectSpace(handAt(nurseryModel(origin+rd),tip)))-start;',
    '    vec3 upLocal=cupSpace(heldObjectSpace(handAt(nurseryModel(origin+vec3(0.,1.,0.)),tip)))-start;',
    '    start.y=(start.y-.159)/max(.25,upLocal.y);ray.y/=max(.25,upLocal.y);',
    '    start.xz-=upLocal.xz*start.y;ray.xz-=upLocal.xz*ray.y;',
    '    float steam=mugVapor(start,ray,surfaceT-nearT,uTime)*uHandVisibility;',
    '    float total=steam+(1.-steam)*al;',
    '    col=(vec3(1.,.985,.955)*steam+col*al*(1.-steam))/max(total,.0001);al=total;',
    '  }',
    '  float lum=dot(col,vec3(0.299,0.587,0.114));col=mix(col,vec3(lum)*0.96+0.02,uDim);',
    WardrobeRenderer ? '  gl_FragDepth=surfaceT<CAMD+3.?clamp(2.5-30./(surfaceT*dot(rd,f)),0.,1.):1.;' : '',
    '  o=vec4(col*al,al);',
    '}'
  ].join('\n');

  function hexToRgb(hex) {
    var h = String(hex || DEFAULT_LOOK.tint).replace('#', '');
    if (h.length === 3) h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2];
    var n = parseInt(h, 16);
    return [((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255];
  }

  // 감쇠 스프링 한 축
  function Spring(v, k, c) { this.x = v; this.v = 0; this.t = v; this.k = k; this.c = c; }
  Spring.prototype.step = function (dt) {
    var a = -this.k * (this.x - this.t) - this.c * this.v;
    this.v += a * dt; this.x += this.v * dt; return this.x;
  };
  function oneHot(n, i) { var a = new Float32Array(n); a[i] = 1; return a; }

  var instances = [];
  var pointer = { x: 0, y: 0, active: false, at: 0 };
  var globalInput;
  function listen() {
    if (globalInput) return; globalInput = new AbortController();
    var options = { passive: true, signal: globalInput.signal };
    global.addEventListener('pointermove', function (e) {
      pointer.x = e.clientX; pointer.y = e.clientY; pointer.active = true; pointer.at = performance.now();
    }, options);
    document.documentElement.addEventListener('pointerleave', function () { pointer.active = false; }, options);
    // 터치 기기에서는 손가락을 댄 동안만 따라본다(떼면 바로 정면으로)
    var lift = function (e) { if (e.pointerType !== 'mouse') pointer.active = false; };
    global.addEventListener('pointerup', lift, options); global.addEventListener('pointercancel', lift, options);
    document.addEventListener('visibilitychange', function () {
      if (!document.hidden) for (var i = 0; i < instances.length; i++) { instances[i].last = performance.now(); instances[i]._kick(); }
    }, options);
  }

  function Moldy(canvas, opts) {
    opts = opts || {};
    this.canvas = canvas;
    this.look = Object.assign({}, DEFAULT_LOOK, opts.look || {});
    this.expr = EXPRS[opts.expr] ? opts.expr : 'neutral';
    this.motion = opts.motion || 'breathe';
    this.follow = opts.follow !== false;
    this.nursery = null;
    this.nurseryFrame = Nursery ? Nursery.sample(null) : null;
    this.nurseryCrown = {frame: [1, 1, .938, 0], bladeHeight: 1};
    this.rotation = 0;
    this.orbitXZ = new Float32Array([0, 1]);
    this.dim = 0;
    this.maxDpr = opts.maxDpr || 2;
    this.onDemandUntil = opts.onDemand ? performance.now() + 500 : null;
    var e = EXPRS[this.expr], holding = this.look.hand !== 'none';
    this.s = {
      gx: new Spring(0, 90, 16), gy: new Spring(0, 90, 16),
      squash: new Spring(1, 260, 14), tilt: new Spring(0, 120, 14), hop: new Spring(0, 300, 18),
      armL: new Spring(1, 110, 15), armR: new Spring(0, 110, 15), hold: new Spring(holding ? 1 : 0, 150, 20),
      r: new Spring(0, 60, 14), g: new Spring(0, 60, 14), b: new Spring(0, 60, 14)
    };
    var c = hexToRgb(this.look.tint);
    this.s.r.x = this.s.r.t = c[0]; this.s.g.x = this.s.g.t = c[1]; this.s.b.x = this.s.b.t = c[2];
    // 표정 가중치(지금 값). 목표는 매 프레임 this.expr에서 읽는다.
    this.wEL = oneHot(5, e[0]); this.wER = oneHot(5, e[1]); this.wM = oneHot(8, e[4]);
    this.eyeS = e[2]; this.brow = e[3]; this.sweat = e[5];
    this.blink = 0; this.blinkAt = 0; this.nextBlink = 1.5 + Math.random() * 3;
    this.gelLean = new Spring(0, 103, 11);
    this.sproutBend = new Spring(0, 115, 10);
    this.bothUntil = 0; this.shakeUntil = 0; this.t0 = performance.now(); this.last = this.t0;
    this.state = 'idle'; this.actingAt = this.t0; this.speakingAt = this.t0; this.talking = false;
    this.officeAction = null;
    this.officeStage = null;
    this.officeSpec = null;
    this.officeOptions = null;
    this.officePalmContactAt = null;
    this.officeEndTimer = 0;
    this.young = !!opts.young;
    this.officeYouth = this.young ? 1 : 0;
    this.officeCamera = new Float32Array([0, .42, .31, 1.055]);
    this.officeFocus = new Float32Array(2);
    this.officeStartedAt = this.officeChangeAt = this.t0;
    this.officePrevious = null;
    this.officeHandVisibility = 1;
    this.officeHandChange = null;
    this.officeShift = 0;
    this.officeEntryScale = 1;
    this.officeHands = [new Float32Array(4), new Float32Array(4)];
    this.posedPalms = [new Float32Array(3), new Float32Array(3)];
    this.drawnPalms = [null,null];
    this.sceneShoulders = [new Float32Array(3), new Float32Array(3)];
    this.offerWrist = new Float32Array(4);
    this.officePitch = 0;
    this.officeScale = 1;
    this.officeActing = new Float32Array(4);
    this.massageFace = new Float32Array(4);
    this.officeTorso = new Spring(0, 86, 13);
    this.officeTurn = 0;
    this.wristL = this.wristR = 0;
    this.gesture = null;
    this.gestureTimer = 0;
    this.gestureMargin = 0;
    this.portraitFraming = new Float32Array([1, 0]);
    this.resumePortraitFraming = false;
    this.eyesCovered = this.passwordRevealed = false;
    this.privacyCover = {from:0, to:0, at:0, duration:0};
    this.privacyReveal = {from:0, to:0, at:0, duration:0};
    this.privacyPose = {cover:0, lids:0, dip:0, reveal:0, moving:false};
    this.visible = true; this.dead = false;
    this.reduced = global.matchMedia && global.matchMedia('(prefers-reduced-motion: reduce)').matches;

    var gl = null;
    try {
      gl = canvas.getContext('webgl2', {
        alpha: true, premultipliedAlpha: true, antialias: !!WardrobeRenderer, depth: true,
        powerPreference: 'low-power', failIfMajorPerformanceCaveat: !!opts.failIfMajorPerformanceCaveat
      });
    } catch { gl = null; }
    this.gl = gl;
    if (gl && !this._init()) this.gl = null;
    if (!this.gl) this._fallback(opts.offscreen);
    this._frame = this._frame.bind(this);
    if (opts.offscreen) { this.force = true; return; }
    this._bindInput(this.fallbackEl || canvas);
    instances.push(this); listen();
    var self = this;
    if (global.IntersectionObserver && (this.gl || global.MoldyOfficeFlat)) {
      this.io = new IntersectionObserver(function (es) { self.visible = es[0].isIntersecting; if (self.visible) self._kick(); });
      this.io.observe(this.fallbackEl || canvas);
    }
    this._kick();
  }

  Moldy.prototype._init = function () {
    var gl = this.gl;
    function sh(type, src) {
      var s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s);
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) { console.error('[moldy] shader', gl.getShaderInfoLog(s)); return null; }
      return s;
    }
    var vs = sh(gl.VERTEX_SHADER, VERT), fs = sh(gl.FRAGMENT_SHADER, FRAG);
    if (!vs || !fs) return false;
    var pr = gl.createProgram(); gl.attachShader(pr, vs); gl.attachShader(pr, fs); gl.linkProgram(pr);
    if (!gl.getProgramParameter(pr, gl.LINK_STATUS)) { console.error('[moldy] link', gl.getProgramInfoLog(pr)); return false; }
    gl.useProgram(pr);
    // 48 × 48 RG8: 원화 몸통에서 눈·입·외곽선을 제외한 흡광량과 중성광. 생성기는 generate-gel-optics.py.
    var tex = this.opticsTexture = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, tex);
    if (!opticalBytes) opticalBytes = Uint8Array.from(atob('3zTfNN803zTfNN803zTfNN803zTfNN803zTfNN803zTfNOEz4TPfNN032zbVOrtfjGRvSpZOokuiTaJNokugTKBMoEygTKBMoEygTKBMoEygTKBMoEygTKBMoEygTKBM6EroSuhK6EroSuhK6EroSuhK6EroSuhK6EroSuhK6knqS+hI10nBVKhhmFuIXIVbeVxrWopTnE6eV7BOt065ULdQt1C3ULdQt1C3ULdQt1C3ULdQt1C3ULdQt1C3ULdQ9lL2UvZS9lL2UvZS9lL2UvZS9lL2UvZS9lL2UvhS8lLdV7lmmneIbnFuY3VhdmV0cXCFa3tqb2hrZnddhV+UX6JVolWiVaJVolWiVaJVolWiVaJVolWiVaJVolWiVaJV/1z/XP9c/1z/XP9c/1z/XP9c/1z/XP9c/1z/XP5h32i2b5x+kn6Ob4F5gX2BhYWDiH6IeId3iHCHbYhoiGKIYpRboFKeVZ5VnlWeVZ5VnlWeVZ5VnlWeVZ5VnlWeVZ5V/3P/c/9z/3P/c/9z/3P/c/9z/3P/c/9z/3H6d+N/w4CkfqB8onmifZ6DmoWahZaGkIWOg5CBjn+QeZB1jHCMaI5hjmGQYZJglF2UXZRdlF2UXZRdlF2UXZRdlF2UXZRd/3T/dP90/3T/dP90/3T/dP90/3T/dP92/nflhNWIuYSmgKZ8pH6igaKBnISahZqDkoaQh5KEkIOQf5B9jnuOd5BvkGmQYZRZkF2OXY5djl2OXY5djl2OXY5djl2OXY5d/3X/df91/3X/df91/3X/df91/3T+c/J27nrdfcl/w3i9ert/tn+ogaKBon+UiZaGnn+agZaCkIWQg5B/kH2Qe5B3kHOObZBjjl2OW45bjluOW45bjluOW45bjluOW45b/2f/Z/9n/2f/Z/9n/2f/Z/9m/mXjb9d303nNd81714nbkNmTz5fFj7Z/oIKUiZSHmIGafZZ+kIGQgZB/kH+QfZB5knaUcZJulmKWVpZUllSWVJZUllSWVJZUllSWVJZU/mX+Zf5l/mX+Zf5l/mX+Zfpl32jBdrR+tnnTg+eN45HfkN2R15XVlL+NooWSipSHlIWYfZZ8kH+Qf5B/kH2QfZB7knqWcpZwlG2WYpRXkliSWJJYkliSWJJYkliSWJJY/mP+Y/5j/mP+Y/5j/mP+YeNlv3Oyea52y3zhkd2T2ZHdj92R2ZPPmbmSooWSipSFkIWOg4yCkH2OfYiCjn2QfZB9knyUd5B3kHWUb5JokFuSWJJYkliSWJJYkliSWJJY/1j/WP9Y/1j/WP9Y/1jsXLtxtHS2bb1y2ZHfktuS25DZk9uU15XLkLaDoHqUg5SBjoOMgoqBjH6MfoeDjH6OfZB9kH2UeZB7kHeWcJJwjmWOW45bjluOW45bjluOW45b+E74TvhO+E74TvhO+k3FX5x2pniodbuF2ZXfkNuQ247di9uQzZW2j5qHln6Qg5B/ioOKgYiAin+MfoeBin+MfpB7lHmUeZB9kHuYcZJ0kG+QY5BhkGGQYZBhkGGQYZBh6E7oTuhO6E7oTupNz1OWapJ4oHacfLaN1ZTbjtOLzYnPh8+JvZSuiJSDiIiOgZB9iIKHgYd/h3+IgIeBjH6MfpB7lHmOfYx+jn2Qe455jneOa5BjkGOQY5BjkGOQY5BjqGGoYahhqGGoYaZih2+Be5B9nneeebaJ05HbkMuMv4W/g8GErpKkhpR9h4eQfY57iH6Hf4d9hX2HgYeBjn+MfpB7kHuMfox+jn2QfZB9jn2Oc5JmlGWUZZRllGWUZZRldW51bnVudW51bnVwf3SBf45/ln6geKyBu5HJlb+JsoOyf7KBoo2WiIqBh4OKf4p/h3+IfIh6gYGFgYeBkH+Mfo57jn+Kg4qDjIKQf5B/kH+QeZZimluaW5pbmluaW5pbb4Zvhm+Gb4ZxhnGEf36Dfo57kH+UgZSJnoumhKaApoCgfKR6lImMhoWFg4SFg4WDh3+Hf4V9gYGDgoeBkoCKgY57jn+KhYqFioWMgoyCjn+QfZRlnlmeWZ5ZnlmeWZ5Zg6yDrIOsg6yDrIOcgYGFfYx6jn2SgJSDmH+Uf5p7mnuSeJZ2hYeBh4WBhYGFgYWBh3+Ff4N+gYGBg4eBlH+KgY57kH+KhYqFioWKg4qDioOQf5J0oGCkXKRcpFykXKRcjJqMmoyajJqMmpKUg4SDgI55jH6MgJCBkIGQf5R7knqKeY53f4h/hIV/hX+Ff4V/h32He4F/gYGBg4eBkoCKgYx+jIKKhYeJh4mKhYeJh4mQgZJ+nnGib6Jvom+ib6JvfYt9i32LfYt9i4OIf4SFf455jH6Mfo59jnuOeYh+h4OKeYx4gYV/hIGBgYGDgIV9hX2Fe4F/gYGBg4eBkIGKgYqBjIKKhYeJh4mIhoeHiIiQhZCDmHeic6RypHKkcqRyb4RvhG+Eb4RvhH2DfYWFf457jH6Mfox6jHqMeIOAg4KKeYx4gYN/goF/gX+DfoV9h3uFe4F/gYGBg4eBjoGIhIeHioWKhYyCioGBh4eDiISMiI6Fjn2ib65qrGusa6xrbYNtg22DbYNtg3mEgYOFgYp/ioGIgox8inuHfYN+g4CIeoh6g4B9g3+Af4B/gIV7hXuFeX+AgYGDgoWDioOHhYiEioWKhYiEhYN/hoOCg4qHj46HioOibbRmtGa0ZrRmb35vfm9+b35tgXeFg4KFgYiCiISIgox8inuFf4N+g4CHe4d7gYF9g39+f36BfYN8hXmFeX+AgYGDgoWDiISHhYiEioWKhYeJh4N/hIN+g4iFjYyGiISabbBgsGKwYrBicXhxeHF4cXhtf3WGg4CFf4iCioOMfoeDh4GIfoGDgYOFe4V7g35/gHuAe4B9f4N6g3qFeX+AgYGDgoOGh4WFh4qFioeKh4iIhYd7in+Cg4KDhoWFiHyMbp5hnGKcYpxicXRxdHF0cXRzd3uAgX+Hf4eFjICOfYeFh4GHf4OChX+FfYN+g359g32Bf35/foF9gX2DfIF/f4SBhYOGhYWHh4iIiIqKiYqJh4mDhoWBg4CDhIWBg3yIao5fjl2OXY5de2x7bHtse2x9bX92gX2IgIiEjICMgIiEh4WHgYd/h3+Hf4V9g35/gn+Cf4J/gn+Cf4SBg4OAf4R/hoOEh4WIhoeJiIqMiIyIioeIhoeDhYGDhIV9g3iBa39ef1h/WH9Yil2KXYpdil2DZH1zgX2Fg4qDiISIhIiEh4WHg4eBh4GHgYV/g36DfoN+f4J/gn+CgYOBg4OAg4CFgYOEh4WIhoeJiIyMioePh4uKg4WFg4SDhIN+hXN7bnNhd1F3UXdRnleeV55XnlWDZH1zgX2Fg4qDiISIhIiEh4WHg4eBh4GHgYV/g36DfoN+f4J/gn+Cg4CDgIOAg4CFgYOEhYWIhoeJiIyMioiOh42KhYWHhYODgoN6g25/Zm1jaVlpWWlZrFusW65aplqBZ31xgXuFgYyAjICMgIyAioGHg4eBh4GHgYV/hX+Ff4OAf4J/gn+Cg36DfoN+g4CFf4WBhYOIhIeJiIyMjIyKiomIhoiEiICIeoN4g2yDYm1hZWBnYGdguVy5XLtbqlqBY31zf36FgYyCioOKg4qDiIKHg4eBh4GHgYOEg4SBhX+Gf4J/gn+Cf4J/gn+Cg4CFf4WBhYOFh4OMiIqMioiMiIqHiYiEh4OIeoV1gW19Z2doZWBjY2NjxVvFW8dcqFt/Zn15gYGIhIyEioWIhoiGiISIhIeDh4GHgYOEg4R9iX2Hf4J/gn+Cf4J/gn+Cg4CFf4WBhYODiIGNiIqMioeNh4uHiYiEh4OIeoV1f257aGtiZV5jYWNh1VjVWNNZplyFZYN2jHqMhIyKjoeMhoiIiIaIhIqBiIKHgYWBf4Z/hH+EgX99g3uEe4R7hHuEf4J/gn+Eg4KFg4OIh4mIioiMiIiHh4eDiHyDfIVzgW17aHFiZWBjYWVg31rhWdVcnGSDbIN6h4OKiY6JiouKi4eNiIiFiYWHhYWFg4OEf4Z/hH+Cf357gnmCe4R7hHuEe4R9gX+CfYWBhX+Kg4qHiYeLh4eIgoeBh32FeYVxf259ZXdja1hpU2tS5VjoVtFclmR/cIN6g4SHjY6Lh5GHj4eLh4eBi3+IfYd7iH2Ff4R/gn+Ae4B3g3WEcYZ1hHuAeYJ5gnWId4l5iH2He4x5jn+Mg4SHgYd/h32IeoV3f3Z/aHVmbVlrVG1T6FTqU8ldmmOBcYN6h3+IjoySjJCKj4iKiIR9h3mId4d1iHeDeYBzhXOFc4Nvhm+GcYJxgnOBc4Nxhm+Ic4V1hHeDd4V3h32FgYGBg4V/h4GKf4x8jnmIeIdpfV91WHVY7FruWsNglmqDeoWBiIiKl46bjJyOl4qTh4t9iXeHd4N3g3WCdYJ1gHOBcYJxgnGCcYBxgHN/cYJxgnGCc4F1gHeBd4F7gH2DgYGDgoWDioOQf5CBkn6WeJhtjGJ/WIFX6FroVrdekHOFfYeHkIeSlpChkJ+Smo6Xh5N/jnuKeYZ7gnWGdYR7gHmAdYRxiHGIcYhzhXWEcYhxiHWEdYR3hXmGeYh5iH2Hf4iBiYeHlH+cfJqBmn2aeZ5vkGd9WX9Y217XV6xfkHGIeIeFkIWUk5SflJ2UmY6Zg5aBj3+Ke4p9h3mId4l7hnmGd4l1inWKd4d3h3eHdYp1inmGeYZ5iHuKf4aBh4GJgYmBi4WHjoGUgZSDlIOUg5R7gW1tY21l1V7JW6JdhWt5en2Fh4WKk46ZlJWWlpCZhZV/lIGNgYt/in+If4iBhX+EeYp5inmKe4h7iHuIeYp5inmKeYx7jH+MgZGDloWZh5uFoYqhh6F9n3mad5N3i3V+XXJCcz51z1m9Xppfd2tjdWl1Z4BrhG+MdZJ7kHeVeZB9jX2Pf459j32PfY99j3uQd5N1lHOTdY51jnWOc5FzkXORd493k3mYd6V3rYWrh7OHtYO2cbphulapVJZSkVKFTnZAcjp2wV63YJpffWVbdlJ7VHxUflKFUotUiFCNVIpbhl2KWY9bjFuQW5BbjleSVpNUlFKTTpRQk1CTUJVQmVKZVJ5UqlSwV7ZdtmO1Y7lfu1u6Sr4+uTyjQpdAlkKRVndrZHFirlisX5ZofW9lfGF8YYBfh12KV45UkFKLTopMh0yFQIw4jTiNOI04iTSNLJAujS6LKo8qkSySJpomojCkMKwwujbCRsVUxmPBZ8Bnwl/FTMs6wj6tQptAmEKRV3x9Y45VolWkWJppjHCIbnd7bYVvim2RZ5hfnV+XW5JSl1CXQp84oTybOJcwnC6dJp4mniWdH6IfpCOiIacjqiOyJrQmwjDEPslKylbFWcddyFvITshAujquMqo8mVCFZWp5VIVLqlSoVaZcrGmsb5J+gYl9i2+WaZtlmmOdXaBSpVCjSKlIpUSmOqoysC6tKLAqrSqrI64jsCOyI7IlsyO4Jroowi7FPMdGx07GUstUzFTGSrxCq0SiQp9Sj3dvgVt/VoFVskuyS7RIuU6scZ6JkpKUkY6VgZ1/mH+Qb5hjnVmjWZ9SoUinQKw6rjqqNqwwriywJbMltSW1JrQmuCjALMA4wUDIUsVbwFnDW7xduF2uW6RrnI6JkImQf5JokFOOT5BPrE2sTaxNqk6kVppxmH+ah5iLlI+SkIqTg5h1nG+ga6BdpluiV6ZWpVajUqNKqEapQqtCrUSuRK5Is1K3W7Rhumu0c6t5pnOpe6B9n4iYjpeUlZaUip2Qh5xgqE+oT6hPoFqgWqBaoFqiV6JVmmGKc32Je455jneReZZzmXWYdZptn22da5xpoWugcZprnGmdZaBnoGuca55pn3Gcc51vonOhc6FzoXOjfaF/pHuue7SBrYGfknSyM8cYyRfFG8Ubty63Lrcuty63Lrcuty63LKw5nkmKW39meXBzeXF+d39xhmuQa4xrkGuUa5ZlmmWaY5tjm2Waa5ZpmWmZbZdxmHGYc5dxnHeXgY2Kf4xysEbHHM0D4QDlAOEA4QDhAOEAojGiMaIxojGiMaIxojGkMKYuqC2kMqI1njuOTYpTjFaFX3dvc29zc3N9c39vgm2Da4ZriG+Ec4Fzg3eFf3yHc4dtiGaSWqBCpDSuIrYVvQq9DL0Stxq3Grcatxq3Grca'), function (x) { return x.charCodeAt(0); });
    gl.texImage2D(gl.TEXTURE_2D,0,gl.RG8,48,48,0,gl.RG,gl.UNSIGNED_BYTE,opticalBytes);
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.LINEAR);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MAG_FILTER,gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_S,gl.CLAMP_TO_EDGE);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_T,gl.CLAMP_TO_EDGE);

    var buf = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
    var loc = gl.getAttribLocation(pr, 'a'); gl.enableVertexAttribArray(loc); gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
    this.u = {};
    var names = ['uHandVisibility','uOfficeL','uOfficeR','uOfficeTransform','uNurseryProgress','uNurserySeed','uNurseryCrown','uNurseryBladeHeight','uNurseryGrip','uNurseryActor','uNurseryPot','uNurseryCamera','uNurseryForm','uNurseryHeight','uHabit', 'uTime', 'uOrbit', 'uBubble', 'uPortraitFraming', 'uPx', 'uBlink', 'uSquash', 'uTilt', 'uHop', 'uShake', 'uArmL', 'uArmR', 'uAngL', 'uAngR', 'uHold', 'uEyeS', 'uSweat', 'uBrow', 'uDim', 'uSproutBend', 'uGelLean', 'uFaceCompact', 'uEL', 'uER', 'uMW', 'uGaze', 'uTint', 'uTop', 'uHat', 'uFace', 'uNeck', 'uHand'];
    names.push('uOfficeCamera', 'uOfficeFocus', 'uPalmL', 'uPalmR');
    names.push('uFingerHeart','uPrivacyCover','uPrivacyReveal','uLoginArcL','uLoginArcR');
    names.push('uOfficeActing','uOfficeTraits','uMassageFace');
    names.push('uSharedScene', 'uHeroPortrait', 'uPropGrip', 'uHeroIndex', 'uOfferWrist', 'uShoulderL', 'uShoulderR');
    for (var i = 0; i < names.length; i++) this.u[names[i]] = gl.getUniformLocation(pr, names[i]);
    if (WardrobeRenderer) this.wardrobe = new WardrobeRenderer(gl, CAMERA, pr, buf);
    gl.disable(gl.DEPTH_TEST); gl.clearColor(0, 0, 0, 0);
    return true;
  };

  Moldy.prototype._fallback = function (offscreen) {
    var host = this.canvas.parentNode; if (!host) return;
    var div = document.createElement('div'); div.className = this.canvas.className;
    div.style.cssText = this.canvas.style.cssText; div.innerHTML = Moldy.svg(this.look, this.expr);
    host.replaceChild(div, this.canvas); this.fallbackEl = div;
    if (this.young && global.MoldyOfficeFlat?.youngPortrait)
      global.MoldyOfficeFlat.youngPortrait(div.querySelector('svg'));
    if (!offscreen && this.look.hand === 'mug') animateFlatSteam(this);
  };

  // 스튜디오만 수평 드래그를 받는다. 손을 댄 쪽의 탭과 세로 스크롤은 그대로 쓸 수 있다.
  Moldy.prototype.setOrbitInput = function (onTurn) {
    this.orbitInput = this.gl && typeof onTurn === 'function' ? onTurn : null;
    this.canvas.classList.toggle('orbit-input', !!this.orbitInput);
    return this;
  };

  Moldy.prototype._bindInput = function (node) {
    var self = this, contact = null, holdTimer = 0;
    this.input = new AbortController();
    var passive = { passive: true, signal: this.input.signal };
    node.tabIndex = 0; node.setAttribute('role', 'button');

    function showPress(p) {
      self.press = p; self.reaction = null; self._flatFace(); self._kick();
    }
    function release() {
      clearTimeout(holdTimer);
      var p = contact;
      contact = null; self.press = null;
      node.classList.remove('orbit-dragging');
      if (p && node.hasPointerCapture(p.id)) node.releasePointerCapture(p.id);
    }
    this.input.signal.addEventListener('abort', release, { once: true });

    node.addEventListener('pointerdown', function (e) {
      if (e.button !== 0 || e.isPrimary === false || contact) return;
      var r = node.getBoundingClientRect();
      if (!r.width || !r.height) return;
      var x = (e.clientX - r.left) / r.width * 2 - 1, y = (e.clientY - r.top) / r.height * 2 - 1;
      var inside = Math.abs(x) <= 0.96 && Math.abs(y) <= 0.94;
      if (!inside && !self.orbitInput) return;
      // At the rear, the arm under the pointer is on the opposite side of the screen.
      var screenX = x;
      if (self.orbitInput && self.rotation) {
        var yaw = self.rotation * Math.PI / 180;
        x = Math.max(-1, Math.min(1, x * Math.cos(yaw) + Math.abs(x) * Math.sin(yaw)));
      }
      var p = contact = { id: e.pointerId, cx: e.clientX, cy: e.clientY, x: x, screenX: screenX, y: y, inside: inside,
        lastX: e.clientX, turning: false, degreesPerPixel: 200 / Math.max(100, r.width) };
      try { node.setPointerCapture(p.id); } catch (_) { /* Synthetic events have no pointer to capture. */ }
      if (!inside) return;
      if (self.orbitInput) holdTimer = setTimeout(function () { if (contact === p && !p.turning) showPress(p); }, 120);
      else showPress(p);
    }, passive);
    function end(e, tapped) {
      var p = contact;
      if (!p || p.id !== e.pointerId) return;
      var poke = tapped && !p.turning && p.inside && (self.orbitInput || self.press === p) && Math.hypot(e.clientX - p.cx, e.clientY - p.cy) <= 12;
      release();
      if (poke) self.poke(p.x, p.y, p.screenX);
      else { self._flatFace(); self._kick(); }
    }
    node.addEventListener('pointermove', function (e) {
      var p = contact;
      if (!p || p.id !== e.pointerId) return;
      var dx = e.clientX - p.cx, dy = e.clientY - p.cy;
      if (!self.orbitInput) {
        if (Math.hypot(dx, dy) > 12) end(e, false);
        return;
      }
      if (!p.turning) {
        if (Math.max(Math.abs(dx), Math.abs(dy)) < 7) return;
        if (Math.abs(dy) > Math.abs(dx)) { end(e, false); return; }
        clearTimeout(holdTimer); self.press = null; self.reaction = null;
        p.turning = true; p.lastX = p.cx + Math.sign(dx) * 7;
        node.classList.add('orbit-dragging');
      }
      var degrees = (p.lastX - e.clientX) * p.degreesPerPixel;
      p.lastX = e.clientX;
      if (degrees) self.orbitInput(degrees);
    }, passive);
    node.addEventListener('pointerup', function (e) { end(e, true); }, passive);
    ['pointercancel', 'lostpointercapture'].forEach(function (name) {
      node.addEventListener(name, function (e) { end(e, false); }, passive);
    });
    node.addEventListener('keydown', function (e) {
      if (e.key !== 'Enter' && e.key !== ' ') return;
      e.preventDefault(); if (!e.repeat) self.poke();
    }, { signal: this.input.signal });
    node.addEventListener('click', function (e) { if (e.detail === 0) self.poke(); }, passive);
  };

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

  function portraitLook(m) {
    if (m.nursery == null) {
      if (!m.officeAction) return m.look;
      var hand = m.officeOptions?.reaction || (m.officeAction === 'leaf_notice' && m.officeStage === 'desk')
        ? 'none' : global.MoldyOfficeProps?.handLook(m.officeAction);
      if (hand == null || hand === m.look.hand) return m.look;
      if (!m.officeLook) m.officeLook = {};
      return Object.assign(m.officeLook, m.look, { hand: hand });
    }
    if (!m.nurseryLook) m.nurseryLook = Object.assign({}, DEFAULT_LOOK);
    m.nurseryLook.tint = m.look.tint;
    return m.nurseryLook;
  }
  function rotatePalmPoint(point, i, j, angle) {
    var a = point[i], b = point[j], c = Math.cos(angle), s = Math.sin(angle);
    point[i] = c * a - s * b; point[j] = s * a + c * b;
  }

  // Match the bottom of each soft pad to a point in furniture space, even
  // while the body leans over the keys or settles against the backrest.
  function placeSupportedPalm(model, target, hand, blend, shake, radius = .142) {
    var base = -.586, s = model.s;
    var p = [target[0], target[1] - radius + .60, target[2]];
    var scale = model.officeScale, squash = Math.max(.6, s.squash.x);
    p[0] /= scale; p[1] /= scale; p[2] /= scale;
    rotatePalmPoint(p, 1, 2, -model.officePitch);
    p[1] -= .60 + Math.max(0, s.hop.x) + base;
    var upper = ease01((p[1] - .04) / 1.06);
    p[0] -= shake + model.gelLean.x * upper;
    rotatePalmPoint(p, 0, 1, s.tilt.x * upper);
    rotatePalmPoint(p, 0, 2, s.gx.x * .30 * (.14 + .86 * upper) + model.officeTurn * upper * upper);
    rotatePalmPoint(p, 1, 2, s.gy.x * .13 * upper);
    p[0] *= Math.sqrt(squash); p[2] *= Math.sqrt(squash);
    p[1] = p[1] / squash + base + radius;
    for (var i = 0; i < 3; i++) hand[i] += (p[i] - hand[i]) * blend;
  }

  function officePoseFor(model, seconds) {
    if (model.duoFrame) return model.duoFrame.pose;
    var key = model.officeAction;
    var pose = global.MoldyOfficeActions.pose(key, seconds, model.officeOptions);
    if (model.officeStage === 'desk' && key === 'leaf_notice' && global.MoldyOfficeProps) {
      // The typing stops before the eyes turn. Leave the pads on their own keys.
      var keys = global.MoldyOfficeProps.keyboardTargets;
      var pause = Math.abs(pose.bodyTurn);
      pose.keyIndexL = 0; pose.keyIndexR = 2;
      pose.palmL = [keys[0][0], keys[0][1] + .146, keys[0][2]];
      pose.palmR = [keys[2][0], keys[2][1] + .150 + .023 * pause, keys[2][2]];
      return pose;
    }
    if (model.officeStage === 'desk' && (key === 'think' || key === 'nod')) {
      pose.squash -= .05;
      pose.lift = 0;
    } else if (model.officeStage === 'lounge' && key !== 'recline' && key !== 'massage') {
      // Keep the seated weight on the same cushion as the hands put the mug down.
      pose.squash -= .035;
      pose.pitch -= .055;
      pose.lift = 0;
    }
    var props = global.MoldyOfficeProps;
    if (!props || model.look.hand === 'none' || props.handBusy(key)) return pose;
    // A cup or a laptop stays in the carrying hand. Give the greeting to the free hand,
    // including its gaze and lean, so a clothed worker can still signal across the room.
    if (key === 'wave' || key === 'point' || key === 'raise_hand') {
      pose.left = pose.right; pose.wristL = pose.wristR;
      pose.palmL = pose.palmR ? [-pose.palmR[0], pose.palmR[1], pose.palmR[2]] : null;
      pose.gazeX = -pose.gazeX; pose.tilt = -pose.tilt;
      if (pose.bodyTurn) pose.bodyTurn = -pose.bodyTurn;
      pose.right = .12; pose.wristR = 0;
    }
    pose.palmR = null;
    return pose;
  }
  function sampleOfficeHand(model, look, now) {
    var change = model.officeHandChange;
    if (!change) return look;
    var elapsed = Math.max(0, now - change.at);
    var release = change.from === 'none' || change.from === change.to ? 0 : 100 * change.startOpacity;
    if (model.reduced || elapsed >= release + 145 || change.to !== look.hand) {
      model.officeHandChange = null; model.officeHandVisibility = 1;
      return look;
    }
    if (elapsed < release) {
      model.officeHandVisibility = change.startOpacity * (1 - ease01(elapsed / release));
      if (!model.officeSwapLook) model.officeSwapLook = {};
      return Object.assign(model.officeSwapLook, look, { hand: change.from });
    }
    var start = change.from === change.to ? change.startOpacity : 0;
    model.officeHandVisibility = start + (1 - start) * ease01((elapsed - release) / 145);
    return look;
  }
  Moldy.prototype._flatFace = function () {
    if (!this.fallbackEl) return;
    var gesture = !this.reduced && this.gesture;
    var look = portraitLook(this);
    var previous = this.officeHandChange && this.fallbackEl.querySelector('svg');
    this.flatOfficeDraw = null;
    this.fallbackEl.innerHTML = Moldy.svg(look, gesture ? this.expr : this._faceAt(performance.now()), this.talking && !this.officeAction);
    if (this.officeAction && global.MoldyOfficeFlat) {
      var svg = this.fallbackEl.querySelector('svg');
      this.flatOfficeDraw = global.MoldyOfficeFlat.prepare(this, svg);
      if (look.hand === 'mug') animateFlatSteam(this);
      this._drawFlatOffice(performance.now());
      if (previous) global.MoldyOfficeFlat.blendAccessory?.(this,previous,svg);
      return;
    }
    if (previous) global.MoldyOfficeFlat?.blendAccessory?.(this,previous,this.fallbackEl.querySelector('svg'));
    if (this.nursery !== null && global.MoldyNurseryFlat) {
      global.MoldyNurseryFlat(this.fallbackEl, look, this.nursery);
    } else if (this.young && global.MoldyOfficeFlat && global.MoldyOfficeFlat.youngPortrait)
      global.MoldyOfficeFlat.youngPortrait(this.fallbackEl.querySelector('svg'));
    if (this.reduced && this.gesture && this.gesture.key === 'finger_heart' && global.MoldyFingerHeartFlat)
      global.MoldyFingerHeartFlat.still(this, this.fallbackEl.querySelector('svg'));
    if (gesture && gesture.key !== 'cover_eyes') this._playFlatGesture(gesture.key, gesture.duration);
    if (look.hand === 'mug') animateFlatSteam(this);
    var privacy = this.privacyPose;
    if (privacy.lids > 0 || privacy.cover > 0)
      this._drawPrivacyFlat(privacy.cover, privacy.lids, privacy.dip, privacy.reveal);
    // 손이 물건을 쥔 경우에는 같은 SVG 그룹에서 작게 움직여 손잡이를 놓치지 않는다.
    var m = this.motion, talk = this.talking;
    if (!talk && m !== 'tilt' && m !== 'work' && m !== 'listen') return;
    var held = this.look.hand !== 'none', poses =
      talk ? [[-5, 4, -5], [-2, held ? 1 : -9, -2]] :
      m === 'work' ? [[-16, -7, -16], [0, held ? 2 : -10, 0]] :
      m === 'tilt' ? [[-10, -12, -10], [-4, -4, -4]] : [[-9, -7, -9], [-3, -3, -3]];
    var self = this;
    ['arm-left', 'arm-right'].forEach(function (part, i) {
      var n = self.fallbackEl.querySelector('[data-moldy-part="' + part + '"]');
      if (!n) return;
      n.style.transformBox = 'fill-box'; n.style.transformOrigin = i ? '20% 16%' : '88% 80%';
      n.style.transform = 'rotate(' + poses[i][0] + 'deg)';
      if (!self.reduced && n.animate) n.animate(poses[i].map(function (v) { return { transform:'rotate(' + v + 'deg)' }; }), {
        duration: talk ? 1560 : m === 'work' ? 950 : 2800, delay:i ? 180 : 0, iterations:Infinity, easing:'ease-in-out'
      });
    });
    var mouth = this.fallbackEl.querySelector('[data-moldy-part="mouth"]');
    if (talk && mouth && !this.reduced && mouth.animate) {
      mouth.style.transformBox = 'fill-box'; mouth.style.transformOrigin = '50% 40%';
      mouth.animate([0.85, 0.42, 0.94, 0.54, 0.92, 0.36, 0.36, 0.85].map(function (y) {
        return { transform:'scaleY(' + y + ')' };
      }), { duration:1100, iterations:Infinity, easing:'ease-in-out' });
    }
  };

  function privacyPortrait(svg, look) {
    var ns = 'http://www.w3.org/2000/svg';
    function node(tag, attrs) {
      var el = document.createElementNS(ns, tag);
      Object.keys(attrs || {}).forEach(function (key) { el.setAttribute(key, attrs[key]); });
      return el;
    }
    function part(name) { return svg.querySelector('[data-moldy-part="' + name + '"]'); }
    function wrapContents(parent) {
      var layer = node('g');
      layer.append.apply(layer, Array.from(parent.childNodes));
      parent.append(layer);
      return layer;
    }
    var body = part('body'), face = part('face');
    var left = part('arm-left'), right = part('arm-right');
    if (!body || !face || !left || !right) return null;
    var young = !!svg.querySelector('[data-moldy-young-face]');
    var limb = svg.querySelector('defs [id$="limb"]'), light = svg.querySelector('defs [id$="light"]');
    var holding = look.hand !== 'none', rgb = hexToRgb(look.tint);
    var contact = 'rgb('+rgb.map(function (v) { return Math.round(v*137); }).join(',')+')';
    var skin = limb.cloneNode(true);
    skin.id += '-privacy';
    // Light travels through the thin rim; the thick, folded pad reads against the face.
    Array.from(skin.children).forEach(function (stop, i) {
      var white = [.49,.10,.008,.17][i], value = [1,.97,.76,.93][i];
      stop.setAttribute('stop-color','rgb('+rgb.map(function (v) {
        return Math.round(255*(v*(1-white)+white)*value);
      }).join(',')+')');
      stop.setAttribute('stop-opacity', [.995, .99, .965, .94][i]);
    });
    limb.parentNode.append(skin);
    var bodyLayer = node('g', {'data-privacy-body':''});
    var floor = svg.querySelector('defs').nextElementSibling;
    while (floor.nextSibling) bodyLayer.append(floor.nextSibling);
    svg.append(bodyLayer);
    var mouth = part('mouth'), ink = mouth.querySelector('[stroke]')?.getAttribute('stroke') || '#1f2020';
    var eyes = Array.from(face.querySelectorAll('[data-moldy-eye]')).map(function (eye, i) {
      var pupil = wrapContents(eye), x = i ? 70.3 : 49.7;
      var lid = node('path', {d:'M'+(x-3.9)+' 67.3 q3.7 3.2 7.8 .1',fill:'none',stroke:ink,
        'stroke-width':2.15,'stroke-linecap':'round'});
      eye.append(lid);
      var glance;
      if (i) {
        glance = node('g');
        glance.append(node('ellipse',{cx:x+1.5,cy:66.5,rx:2.85,ry:2.1,fill:ink}),
          node('circle',{cx:x+1.4,cy:65.9,r:.55,fill:'#fff',opacity:.8}));
        eye.append(glance);
      }
      return {pupil:pupil,lid:lid,glance:glance};
    });
    var lips = wrapContents(mouth);
    var smile = node('path', {d:'M55.5 77.7 Q60 81.5 64.5 77.6', fill:'none', stroke:ink,
      'stroke-width':2.3, 'stroke-linecap':'round'});
    mouth.append(smile);
    var raised = node('g', {'data-privacy-hands':''});
    bodyLayer.append(raised);
    var palms = [left,right].map(function (rest, i) {
      var shade = node('path',{fill:contact,transform:'translate(.2 1.1)'});
      var path = node('path', {fill:'url(#'+skin.id+')'}), glint = node('ellipse',
        {rx:3.55,ry:1.85,fill:'url(#'+light.id+')',opacity:.50});
      var pad = node('g', {'data-privacy-hand':i?'right':'left'});
      pad.append(shade,path,glint); raised.append(pad);
      var original = rest.getAttribute('opacity');
      return function (progress, peek) {
        if (progress === 0) {
          if (original == null) rest.removeAttribute('opacity'); else rest.setAttribute('opacity',original);
          pad.setAttribute('opacity',0); return;
        }
        var blend = ease01(progress/.24);
        rest.setAttribute('opacity', (original == null ? 1 : Number(original))*(1-blend));
        pad.setAttribute('opacity',blend);
        var sign = i ? 1 : -1, p = progress, arc = Math.sin(Math.PI*p);
        var sx = 60 + sign*(32.2-9.3*p), sy = 77.8+.9*arc+2.3*p;
        var reach = i ? (holding ? 31 : 42) : rest.dataset.loginPalmX == null ? 44 : 60-Number(rest.dataset.loginPalmX);
        var palmY = i ? (holding ? 92.2 : 100) : Number(rest.dataset.loginPalmY ?? 54);
        var x = 60 + sign*(reach+(10.3+(young ? .824 : 0)-reach)*p+(i?10:3)*arc);
        var y = palmY+((young?70.7:67.5)-palmY)*p-(i?12:4)*arc;
        if (i) { x += 10.4*peek*p; y += 8*peek*p; }
        var dx = x-sx, dy = y-sy, len = Math.hypot(dx,dy) || 1;
        // A continuous, rounded teardrop folds from the flank over each eye.
        // Build it in screen space to keep the softbox on the same side of both pads.
        function pt(u,v) {
          return (sx+(u*dx-v*dy)/len).toFixed(3)+' '+(sy+(u*dy+v*dx)/len).toFixed(3);
        }
        var r = 5.6+2.65*p, wrist = 5.8-.4*p;
        var contour = 'M'+pt(-1,-wrist)+' C'+pt(len*.31,-wrist)+' '+pt(len*.64,-r-.6)+' '+pt(len,-r)+
          ' C'+pt(len+r*1.35,-r*.90)+' '+pt(len+r*1.30,r*.87)+' '+pt(len,r)+
          ' C'+pt(len*.62,r+.35)+' '+pt(len*.29,wrist)+' '+pt(-1,wrist)+
          ' C'+pt(-6,wrist)+' '+pt(-6,-wrist)+' '+pt(-1,-wrist)+'Z';
        shade.setAttribute('d',contour); shade.setAttribute('opacity',.23*p);
        path.setAttribute('d',contour);
        glint.setAttribute('cx',x-1.5); glint.setAttribute('cy',y-2.5);
      };
    });
    var lastCover, lastLids, lastDip, lastPeek;
    return {
      svg:svg,
      draw:function (cover,lids,dip,peek) {
        if (cover===lastCover && lids===lastLids && dip===lastDip && peek===lastPeek) return;
        lastCover=cover; lastLids=lids; lastDip=dip; lastPeek=peek;
        bodyLayer.setAttribute('transform','translate(60 120) scale('+(1+.008*dip)+' '+(1-.034*dip)+') translate(-60 -120)');
        eyes.forEach(function (eye) {
          var shut = eye.glance ? lids : Math.max(lids,peek);
          eye.pupil.setAttribute('transform','translate(0 67.5) scale(1 '+(1-.87*shut)+') translate(0 -67.5)');
          eye.pupil.setAttribute('opacity',(1-shut)*(1-peek)); eye.lid.setAttribute('opacity',shut*(eye.glance?1-peek:1));
          if (eye.glance) eye.glance.setAttribute('opacity',peek);
        });
        lips.setAttribute('opacity',1-dip); smile.setAttribute('opacity',dip);
        palms[0](cover,peek); palms[1](cover,peek);
      },
      restore:function () {
        palms[0](0); palms[1](0);
        eyes.forEach(function (eye) {
          eye.lid.remove();
          if (eye.glance) eye.glance.remove();
          eye.pupil.replaceWith(...eye.pupil.childNodes);
        });
        smile.remove(); lips.replaceWith(...lips.childNodes);
        raised.remove(); bodyLayer.replaceWith(...bodyLayer.childNodes); skin.remove();
      }
    };
  }

  Moldy.prototype._drawPrivacyFlat = function (coverage, lids, dip, peek) {
    var svg = this.fallbackEl && this.fallbackEl.querySelector('svg');
    if (!svg) return;
    var rig = this.privacyFlat;
    if (rig && rig.svg !== svg) this.privacyFlat = rig = null;
    if (!coverage && !lids && !dip) {
      if (rig) { rig.restore(); this.privacyFlat = null; }
      return;
    }
    if (!rig) this.privacyFlat = rig = privacyPortrait(svg, this.look);
    if (rig) rig.draw(coverage,lids,dip,peek || 0);
  };

  // Sample the same motion curves as WebGL. The floor shadow stays put while every
  // attached accessory travels with the jelly; the grip group pivots as one piece.
  Moldy.prototype._playFlatGesture = function (name, duration) {
    var active = this.gesture, svg = this.fallbackEl && this.fallbackEl.querySelector('svg');
    if (!active || active.key !== name || this.reduced || !svg || !svg.animate) return;
    var shadow = svg.firstElementChild.nextElementSibling;
    var ns = 'http://www.w3.org/2000/svg';
    function group() { return document.createElementNS(ns, 'g'); }
    function wrap(node) {
      var layer = group();
      node.parentNode.insertBefore(layer, node);
      layer.appendChild(node);
      return layer;
    }
    var actor = group();
    while (shadow.nextElementSibling) actor.appendChild(shadow.nextElementSibling);
    svg.appendChild(actor);
    var left = wrap(actor.querySelector('[data-moldy-part="arm-left"]'));
    var right = wrap(actor.querySelector('[data-moldy-part="arm-right"]'));
    var baseFace = actor.querySelector('[data-moldy-part="face"]'), faceLayer = wrap(baseFace);
    var held = this.look.hand !== 'none', elapsed = Math.max(0, performance.now() - active.start);
    var bodyFrames = [], leftFrames = [], rightFrames = [], gazeFrames = [], floorFrames = [];
    var sampleCount = Math.ceil(duration / 32);
    // Folding elbows shorten the wide silhouette as the wrist crosses shoulder height.
    function reach(angle) { return 1 - .19 * Math.abs(Math.sin(angle * Math.PI / 180)); }
    for (var i = 0; i <= sampleCount; i++) {
      var p = gesturePose(active, active.start + duration * Math.min(i / sampleCount, .999999));
      var w = p.weight, tilt = p.tilt * w * 180 / Math.PI, height = 1 + p.squash * w;
      var lift = p.lift * w, dx = 45 * p.shift * w;
      var angleL = ((p.left === null ? 0 : p.left - (this.expr === 'sleep' ? 0 : 1)) * 103 + p.wristL * 60) * w;
      var angleR = held ? p.wristR * 20 * w : ((p.right || 0) * -103 - p.wristR * 50) * w;
      var carry = held ? (p.right || 0) * w : 0;
      bodyFrames.push({ transform: 'translate(' + dx + 'px,' + (-lift * 34) + 'px) rotate(' + tilt + 'deg) scale(' + (1 / Math.sqrt(height)) + ',' + height + ')' });
      leftFrames.push({ transform: 'rotate(' + angleL + 'deg) scale(' + reach(angleL) + ')' });
      rightFrames.push({ transform: 'translate(' + (2.5 * carry) + 'px,' + (-1.4 * carry) + 'px) rotate(' + angleR + 'deg) scale(' + (held ? 1 : reach(angleR)) + ')' });
      gazeFrames.push({ transform: 'translate(' + (1.5 * p.gazeX * w) + 'px,' + (-2.3 * p.gazeY * w) + 'px)' });
      floorFrames.push({ transform: 'scale(' + (1 - lift * .70) + ',' + (1 - lift * .34) + ')', opacity: 1 - lift * .70 });
    }
    function run(node, origin, frames) {
      node.style.transformBox = 'view-box'; node.style.transformOrigin = origin;
      var animation = node.animate(frames, { duration: duration, easing: 'linear' });
      animation.currentTime = Math.min(elapsed, duration);
    }
    run(actor, '60px 117px', bodyFrames);
    var gearHabit = active.moment && name === 'gear';
    var heart = name === 'finger_heart' && global.MoldyFingerHeartFlat;
    if (heart) {
      heart.play(this, svg, active);
      if (!held) run(left, '27px 74px', leftFrames);
    } else if (gearHabit || name === 'sheepish') this._playFlatReach(svg, active, left, right, run);
    else run(left, '27px 74px', leftFrames);
    if (!gearHabit && (!heart || held)) run(right, held ? '88px 90px' : '93px 77px', rightFrames);
    run(faceLayer, '60px 70px', gazeFrames);
    if (name === 'hop') run(shadow, '60px 119px', floorFrames);
    if (active.moment && name === 'bubble') this._playFlatBubble(svg, active, run);

    // Temporary facial expressions fade independently of the physical frames and
    // of any saved expression. Referenced eye gradients are scoped to this portrait.
    var self = this, baseOpacity = [{ opacity: 1, offset: 0 }];
    function expressionAt(fraction, start, end) {
      var expr = self._faceAt(active.start + duration * fraction);
      if (expr === self.expr) return;
      var template = document.createElement('template');
      template.innerHTML = Moldy.svg(self.look, expr, false);
      var sub = template.content, expression = sub.querySelector('[data-moldy-part="face"]');
      var eyeGradient = sub.querySelector('[id$="eye"]');
      if (eyeGradient) svg.querySelector('defs').appendChild(eyeGradient);
      expression.removeAttribute('data-moldy-part');
      expression.querySelector('[data-moldy-part="mouth"]').removeAttribute('data-moldy-part');
      expression.style.opacity = 0;
      faceLayer.appendChild(expression);
      var a = start + .045, b = end - .045;
      run(expression, '60px 70px', [
        { opacity: 0, offset: 0 }, { opacity: 0, offset: start },
        { opacity: 1, offset: a }, { opacity: 1, offset: b },
        { opacity: 0, offset: end }, { opacity: 0, offset: 1 }
      ]);
      baseOpacity.push({ opacity: 1, offset: start }, { opacity: 0, offset: a },
        { opacity: 0, offset: b }, { opacity: 1, offset: end });
    }
    if (!this.talking) {
      if (active.moment && name === 'bubble') {
        expressionAt(.45, .18, .745);
        expressionAt(.80, .70, .90);
        // Dissolve straight from surprise into the smile without flashing the resting mouth.
        var surprisedBase = this.expr === 'surprised' ? 1 : 0, happyBase = this.expr === 'happy' ? 1 : 0;
        baseOpacity = [
          {opacity:1, offset:0}, {opacity:1, offset:.18}, {opacity:surprisedBase, offset:.225},
          {opacity:surprisedBase, offset:.70}, {opacity:happyBase, offset:.745},
          {opacity:happyBase, offset:.855}, {opacity:1, offset:.90}
        ];
      } else if (active.moment && name === 'gear') {
        if (active.detail.kind === 'mug') expressionAt(.53, .31, .79);
        else expressionAt(.65, .55, .80);
      } else if (active.face) {
        expressionAt((active.face.start + active.face.end) * .5, active.face.start, active.face.end);
      } else {
        expressionAt(.5, name === 'peek' ? .37 : .15, name === 'doze' ? .70 : .89);
        if (name === 'doze') expressionAt(.76, .70, .89);
      }
      if (baseOpacity.length > 1) run(baseFace, '60px 70px', baseOpacity.concat([{ opacity: 1, offset: 1 }]));
    }
  };

  // The shoulder stays underneath the jelly while the reaching palm passes in front of it.
  Moldy.prototype._playFlatReach = function (svg, active, left, right, run) {
    var cheek = active.key === 'sheepish';
    var kind = cheek ? 'cheek' : active.detail.kind, mug = kind === 'mug', crown = kind === 'crown';
    var body = svg.querySelector('[data-moldy-part="body"] > path');
    var prefix = body.getAttribute('fill').slice(5, -1) + '-reach';
    var defs = svg.querySelector('defs'), ns = 'http://www.w3.org/2000/svg';
    var resting = this.expr === 'sleep', fingersY = resting ? 99 : 54;
    // The clone supplies the same pigment and gloss as the back layer. Feather
    // its anchored end so the shoulder joins the body without a hard seam.
    defs.insertAdjacentHTML('beforeend', '<clipPath id="' + prefix + '-outline"><path d="' + body.getAttribute('d') + '"/></clipPath>' +
      '<linearGradient id="' + prefix + '-fade" gradientUnits="userSpaceOnUse" x1="0" x2="0" y1="' + fingersY + '" y2="77"><stop offset="' + (cheek ? '.67' : '.30') + '" stop-color="white"/><stop offset="' + (cheek ? '1' : '.95') + '" stop-color="black"/></linearGradient>' +
      '<mask id="' + prefix + '-joint" maskUnits="userSpaceOnUse" x="0" y="0" width="120" height="132"><rect width="120" height="132" fill="url(#' + prefix + '-fade)"/></mask>');
    var foreground = document.createElementNS(ns, 'g');
    foreground.setAttribute('clip-path', 'url(#' + prefix + '-outline)');
    if (mug) right.parentNode.insertBefore(foreground, right);
    else left.parentNode.appendChild(foreground);
    // The resting silhouette ends on a diagonal hidden under the belly. Complete
    // that end as a rounded elbow before rotating it out from behind the body.
    if (!resting) left.querySelector('path').setAttribute('d',
      'M29 78 C25.8 79.3 22.7 75.6 19.8 71.5 C15.8 65.9 8.4 57.3 9.7 52 C10.8 47.5 15.7 46.9 19 49.3 C21.1 50.8 21.6 53 21.5 55 C23.2 51.5 26.1 51.9 26.9 54.2 C27.6 56.7 24.8 60.5 26.8 64.2 C29.4 68.2 32.6 72.6 31.3 75.8 Q30.7 77.5 29 78Z');
    var palm = left.cloneNode(true), painted = palm.firstElementChild;
    painted.removeAttribute('data-moldy-part');
    if (cheek) palm.style.filter = 'drop-shadow(0 .7px .55px rgba(28,54,44,.24))';
    painted.setAttribute('mask', 'url(#' + prefix + '-joint)'); foreground.appendChild(palm);
    var gear = !cheek && svg.querySelector(crown ? '[data-moldy-part="hat-gear"]' : '[data-moldy-part="face-gear"]');
    var arms = [], fitting = [], carrying = [], reveal = [];
    for (var i = 0; i <= 48; i++) {
      var time = i / 48, motion = cheek ? cheekTouch(time) : gearHabitTiming(kind, time), reach = motion.reach;
      var targetAngle = resting ? (mug ? -83 : crown ? -165 : -139) : (mug ? 137 : crown ? 61 : 87);
      var length = mug || crown ? 1.34 : .65;
      if (cheek) {
        targetAngle = (resting ? -88 : 122) - 75 * motion.adjust;
        length = .83;
      }
      var sx = 1 - (mug || crown ? .10 : .32) * reach, sy = 1 + (length - 1) * reach;
      arms.push({transform:'rotate(' + (targetAngle * reach) + 'deg) scale(' + sx + ',' + sy + ')'});
      reveal.push({opacity:ease01((reach - .06) / .5)});
      if (mug) carrying.push({transform:'translate(' + (-5.8 * motion.carry) + 'px,' + (-2.2 * motion.carry) + 'px) rotate(' + (-1.5 * motion.carry) + 'deg)'});
      else if (gear) fitting.push({transform:crown ? 'rotate(' + (motion.adjust * 180 / Math.PI) + 'deg)' : 'translateY(' + (-47 * motion.adjust) + 'px)'});
    }
    run(left, '27px 74px', arms); run(palm, '27px 74px', arms);
    run(foreground, '0 0', reveal);
    if (mug) run(right, '88px 90px', carrying);
    else if (gear) run(gear, crown ? '60px 46px' : '60px 66px', fitting);
  };

  Moldy.prototype._playFlatBubble = function (svg, active, run) {
    var ns = 'http://www.w3.org/2000/svg', defs = svg.querySelector('defs');
    var body = svg.querySelector('[data-moldy-part="body"]'), outline = body.firstElementChild;
    var id = defs.firstElementChild.id + '-air';
    var gradient = document.createElementNS(ns, 'radialGradient');
    gradient.id = id; gradient.setAttribute('cx', '.39'); gradient.setAttribute('cy', '.33');
    gradient.setAttribute('r', '.72');
    gradient.innerHTML = '<stop offset="0" stop-color="#fff" stop-opacity=".09"/>' +
      '<stop offset=".66" stop-color="#fff" stop-opacity=".025"/>' +
      '<stop offset=".87" stop-color="#224a41" stop-opacity=".20"/>' +
      '<stop offset="1" stop-color="#182925" stop-opacity=".21"/>';
    var clip = document.createElementNS(ns, 'clipPath'), silhouette = document.createElementNS(ns, 'path');
    clip.id = id + '-clip'; silhouette.setAttribute('d', outline.getAttribute('d'));
    clip.appendChild(silhouette); defs.appendChild(gradient); defs.appendChild(clip);

    var interior = document.createElementNS(ns, 'g'), air = document.createElementNS(ns, 'g');
    interior.setAttribute('clip-path', 'url(#' + clip.id + ')');
    air.setAttribute('data-moldy-part', 'bubble');
    air.innerHTML = '<circle r="1" fill="url(#' + id + ')"/>' +
      '<path d="M-.81 -.40 Q-.57 -.90 .02 -.88" fill="none" stroke="#fff" stroke-opacity=".59" stroke-width=".13" stroke-linecap="round"/>' +
      '<ellipse cx="-.36" cy="-.43" rx=".17" ry=".10" fill="#fff" opacity=".75"/>' +
      '<path d="M.24 .75 Q.49 .73 .66 .52" fill="none" stroke="#fff" stroke-opacity=".34" stroke-width=".09" stroke-linecap="round"/>';
    // Place the air below the surface reflections and all facial and clothing layers.
    interior.appendChild(air); body.insertBefore(interior, outline.nextElementSibling);
    var rise = [], leaves = [], samples = Math.ceil(active.duration / 45);
    for (var i = 0; i <= samples; i++) {
      var pose = gesturePose(active, active.start + active.duration * Math.min(i / samples, .999999));
      var x = 60 + 44 * pose.bubbleX, y = 92 - 48 * pose.bubbleY;
      rise.push({transform:'translate(' + x + 'px,' + y + 'px) scale(' + 44 * pose.bubbleRadius + ')'});
      leaves.push({transform:'rotate(' + 11 * pose.wobble + 'deg)'});
    }
    run(air, '0 0', rise);
    var sprout = svg.querySelector('[data-moldy-part="top"]');
    if (sprout) run(sprout, '61px 47px', leaves);
  };

  // 한 박자에 들어갔다가 부드럽게 되돌아온다. 박자 사이의 멈춤까지 동작에 포함한다.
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

  // The free hand first finds the outer fitting. The prop moves under its palm, then settles.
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

  // Targets use the same springs, wrist frame, and bottom-anchored squash as conversation.
  // A null arm target keeps that arm's existing activity (for example, a nod mid-reply).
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
        pose.attention = attentive; // Stay on the pocket even if a pointer-follow target is active.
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
        // Look down first. The hands and the weight of the jelly follow a beat later.
        stroke = ease01((p - .13) / .43);
        pose.gazeY = -.96 * ease01(p / .31); pose.gazeX = -.19 * stroke;
        pose.squash = -.143 * stroke; pose.tilt = .077 * stroke; pose.shift = .018 * stroke;
        pose.left = .75 - .74 * ease01((p - .08) / .35);
        pose.right = .14 + .13 * beat(p, .02, .34) - .13 * ease01((p - .25) / .29);
        pose.wristL = -.22 * stroke; pose.wristR = -.16 * stroke;
        break;
      case 'hesitate':
        // Two unfinished offers, separated by a pause and a glance the other way.
        stroke = beat(p, .07, .45); reply = beat(p, .49, .84);
        pose.left = .22 + .48 * stroke - .10 * reply; pose.right = .11 + .42 * reply;
        pose.wristL = -.16 * stroke + .09 * reply; pose.wristR = .18 * reply;
        pose.tilt = -.106 * stroke + .075 * reply; pose.shift = -.042 * stroke + .028 * reply;
        pose.gazeX = -.83 * beat(p, .01, .41) + .79 * beat(p, .41, .81);
        pose.gazeY = -.37 * (1 - .65 * stroke); pose.squash = -.053 - .023 * reply;
        break;
      case 'sigh':
        // A short inhalation lifts the shoulders; a longer exhalation lowers both palms.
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

  // Focus and the studio preview drive the same two reversible tracks. Start
  // a new transition from its current sample if focus or visibility changes.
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
  Moldy.prototype.requestLoginFrames = function (milliseconds) {
    if (this.onDemandUntil === null || document.hidden) return;
    const now = performance.now();
    if (now >= this.onDemandUntil) this.last = now;
    this.onDemandUntil = now + milliseconds;
    this._kick();
  };

  Moldy.prototype.pauseLoginFrames = function () {
    if (this.onDemandUntil === null) return;
    this.onDemandUntil = 0;
    clearTimeout(this.wd);
    if (this.raf) cancelAnimationFrame(this.raf);
    this.raf = 0;
  };

  Moldy.prototype._kick = function () {
    if (this.onDemandUntil !== null && (document.hidden || performance.now() >= this.onDemandUntil)) return;
    var flatPrivacy = this.privacyPose.moving || this.gesture && this.gesture.key === 'cover_eyes';
    if (this.duoFrame || this.raf || this.dead || (!this.gl && !flatPrivacy && (!this.flatOfficeDraw || this.reduced))) return;
    var self = this;
    this.raf = requestAnimationFrame(this._frame);
    // rAF가 멈춘 환경(백그라운드에서 열린 웹뷰 등)에서도 정지 화면이 비지 않게 한다
    clearTimeout(this.wd);
    this.wd = setTimeout(function () {
      if (self.raf) { cancelAnimationFrame(self.raf); self.raf = 0; self._frame(performance.now()); }
    }, 320);
  };

  Moldy.prototype._size = function () {
    var c = this.canvas, cw = c.clientWidth, ch = c.clientHeight;
    // 저밀도 화면의 작은 안경테가 점선처럼 끊기지 않게 그린 뒤 실제 무대 크기로 줄인다.
    // 이 보정은 최대 2배·긴 변 128px까지이며 큰 무대는 원래 픽셀 비율을 쓴다.
    var detailDpr = Math.min(2, 128 / Math.max(1, cw, ch));
    var dpr = Math.min(this.maxDpr, Math.max(global.devicePixelRatio || 1, detailDpr));
    var w = Math.max(1, Math.round(cw * dpr)), h = Math.max(1, Math.round(ch * dpr));
    if (c.width !== w || c.height !== h) { c.width = w; c.height = h; }
    this.gl.viewport(0, 0, w, h);
    return w;
  };

  Moldy.prototype._frame = function (now) {
    this.raf = 0; clearTimeout(this.wd);
    if (this.dead || (!this.force && (!this.visible || document.hidden))) return;
    var wasPrivate = this.privacyPose.lids > 0 || this.privacyPose.cover > 0;
    var privacy = updatePrivacy(this, now);
    if (!this.gl) {
      if (this.flatOfficeDraw) { this._drawFlatOffice(now); this._kick(); }
      if (!this.flatOfficeDraw && (wasPrivate || privacy.lids || privacy.moving || this.gesture?.key === 'cover_eyes')) {
        this._drawPrivacyFlat(privacy.cover, privacy.lids, privacy.dip, privacy.reveal);
        if (!this.force) this._kick();
      }
      return;
    }
    var dt = Math.min(Math.max((now - this.last) / 1000, 0), 0.05); this.last = now;
    var t = (now - this.t0) / 1000, s = this.s, gl = this.gl, u = this.u, i;
    var office = this.officeAction, speaking = this.talking && !office;
    var still = this.reduced ? 0 : 1, mo = office ? 'breathe' : this.motion;
    var L = sampleOfficeHand(this, portraitLook(this), now), holding = L.hand !== 'none';
    var heartStill = this.reduced && this.gesture && this.gesture.key === 'finger_heart';
    var pose = office ? officePoseFor(this, this.getOfficePhase(now)) : heartStill
      ? gesturePose(this.gesture, this.gesture.start + this.gesture.duration * .57) : (!this.reduced && gesturePose(this.gesture, now));
    this.officePose = office ? pose : null;
    // The renderer and the temporary prop both use the same eased palm contacts.
    var officeBlend = this.reduced ? 1 : 1 - Math.exp(-dt * 20);
    // The companion can start a result notice on the very event that puts a
    // prop down. Let the still-visible native arm rotate into its first IK pose.
    var palmEntry = this.officeFromProp && !this.reduced ? ease01((now-this.officeChangeAt)/360) : 1;
    for (var side = 0; side < 2; side++) {
      var palm = office && pose && (side === 0 ? pose.palmL : pose.palmR);
      var hand = this.officeHands[side];
      if (palm) {
        var follow = hand[3] < .001 ? 1 : officeBlend;
        for (var axis = 0; axis < 3; axis++) hand[axis] += (palm[axis] - hand[axis]) * follow;
      }
      const weight = palm ? palmEntry*Math.max(0, Math.min(1, pose.palmWeight?.[side] ?? 1)) : 0;
      hand[3] += (weight - hand[3]) * officeBlend;
      if (hand[3] < .001) hand[3] = 0;
    }
    var pitchTarget = (office && pose && pose.pitch || 0) + .075*privacy.dip - .035*privacy.reveal;
    this.officePitch += (pitchTarget - this.officePitch) * officeBlend;
    if (Math.abs(this.officePitch) < .0001) this.officePitch = 0;
    var muscles = this.officeActing, torso = this.officeTorso;
    muscles[0] += ((office ? 1 : 0) - muscles[0]) * officeBlend;
    if (muscles[0] < .001) muscles[0] = 0;
    muscles[1] += ((office && pose.mouthSoft || 0) - muscles[1]) * officeBlend;
    muscles[2] += ((office && pose.lid || 0) - muscles[2]) * officeBlend;
    torso.t = (office && pose.bodyTurn || 0) * .21;
    if (this.reduced) { torso.x = torso.t; torso.v = 0; }
    else torso.step(dt);
    if (!muscles[0]) { muscles[1] = muscles[2] = 0; torso.x = torso.v = 0; }
    this.officeTurn = muscles[3] = torso.x;
    gl.uniform4fv(u.uOfficeActing, muscles);
    var face = this.massageFace, facePose = office === 'massage' || this.duoFrame ? pose : null;
    face[0] += ((facePose && facePose.eyeClosed || 0) - face[0]) * officeBlend;
    face[1] += ((facePose && facePose.exhale || 0) - face[1]) * officeBlend;
    face[2] += ((facePose && facePose.cheekLift || 0) - face[2]) * officeBlend;
    face[3] = this.duoFrame?.sceneKind === 'commute' ? face[1] : 0;
    gl.uniform4f(u.uMassageFace, Math.max(face[0],privacy.lids), face[1], Math.max(face[2],.33*privacy.dip), face[3]);
    var young = this.nursery==null && (office ? this.officeOptions.young : this.young) ? 1 : 0;
    this.officeYouth += (young-this.officeYouth)*officeBlend;
    if (this.officeYouth < .001) this.officeYouth=0;
    gl.uniform4f(u.uOfficeTraits, pose && pose.leafCue || 0,
      pose && pose.palmPress ? pose.palmPress[0] : 0,
      pose && pose.palmPress ? pose.palmPress[1] : 0, this.officeYouth);
    var scaleTarget = office && pose && pose.actorScale || 1;
    if (office === 'spawn' && !this.reduced && now - this.officeChangeAt < 220) {
      var gather = ease01((now - this.officeChangeAt) / 220);
      scaleTarget = this.officeEntryScale + (scaleTarget - this.officeEntryScale) * gather;
    }
    this.officeScale += (scaleTarget - this.officeScale) * officeBlend;
    if (Math.abs(this.officeScale - 1) < .0001) this.officeScale = 1;
    gl.uniform3f(u.uOfficeTransform, this.officePitch, this.officeScale, this.duoFrame?.supportWeight || 0);
    var margin = pose ? pose.margin * pose.weight : 0;
    if (pose && pose.heartReach) {
      var outward = ease01((-pose.heartSide*this.orbitXZ[0]-.06)/.41);
      // The same forward wrist reaches the opposite screen edge in the rear three-quarter view.
      var rearward = ease01((-.05-this.orbitXZ[1])/.40)*ease01((pose.heartSide*this.orbitXZ[0]-.17)/.58);
      var smallStage = ease01((140-this.canvas.clientWidth)/92);
      margin += (.025+.15*smallStage)*Math.max(outward,rearward)*pose.heartReach;
    }
    this.gestureMargin += (margin - this.gestureMargin) * (this.reduced ? 1 : 1 - Math.exp(-dt * 18));
    var act = Math.max(0, (now - this.actingAt) / 1000), workT = act % 1.96;
    var leftBeat = beat(workT, 0.04, 0.51) + 0.74 * beat(workT, 0.92, 1.31);
    var rightBeat = beat(workT, 0.43, 0.89) + 0.53 * beat(workT, 1.24, 1.64);
    var speech = Math.max(0, (now - this.speakingAt) / 1000), phrase = speech % 2.65;
    var explain = speaking || mo === 'explain', gesture = beat(phrase, 0.04, 0.90) + 0.64 * beat(phrase, 1.08, 1.87);

    // 시선: 포인터를 따라가다가 3초 넘게 멈추면 정면으로
    // 글을 쓰는 동안은 입력창 쪽을 본다(lookAt). 포인터보다 앞선다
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

    // 몸: 숨쉬기·들썩임·기울임
    // 들숨보다 날숨을 길게 두고 두 숨 사이에 잠시 쉰다.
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
    if (this.reduced) { sq = mo === 'sleep' ? 0.975 : 1; tilt = mo === 'tilt' ? -0.07 : mo === 'sleep' ? 0.035 : 0; }      // 움직임 줄이기: 들썩임·기울임을 멈춘 자세로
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

    // 양손: 든 정도(0 내림 ~ 1 듦)와 흔드는 각도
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
    // 한 손을 건드리면 그 손이 먼저 움츠리고 반대 손으로 균형을 잡는다.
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

    // 눈 깜빡임
    var stillNursery = this.reduced && (this.nursery != null || !!office || heartStill);
    if (stillNursery) { this.blink = 0; this.blinkAt = 0; }
    else this.nextBlink -= dt;
    if (!stillNursery && this.nextBlink < 0) { this.nextBlink = 2.4 + Math.random() * 3.6; this.blinkAt = now; }
    if (this.blinkAt) {
      var elapsed = now - this.blinkAt;
      var lid = elapsed < 65 ? elapsed / 65 : Math.min(1, Math.max(0, (195 - elapsed) / 110));
      this.blink = lid * lid * (3 - 2 * lid);
      if (elapsed >= 195) this.blinkAt = 0;
    }

    // 표정: 모양별 가중치를 목표로 부드럽게 옮긴다
    var e = EXPRS[this._faceAt(now)] || EXPRS.neutral, k = stillNursery ? 1 : 1 - Math.exp(-dt * 16);
    for (i = 0; i < 5; i++) { this.wEL[i] += ((e[0] === i ? 1 : 0) - this.wEL[i]) * k; this.wER[i] += ((e[1] === i ? 1 : 0) - this.wER[i]) * k; }
    // 실제 음소가 없는 미리보기: 두 구절과 사이의 숨. 벌린 입과 오므린 입의 세기가 연속적으로 변한다.
    var open = 0, round = 0;
    if (this.duoFrame && this.duoFrame.speech) {
      round = this.duoFrame.speech.round || 0;
      open = Math.min(1 - round, this.duoFrame.speech.open || 0);
    } else if (speaking) {
      var voiced = this.reduced ? 0.64 : Math.min(1, Math.max(0, Math.min(phrase / 0.09, (1.05 - phrase) / 0.15, 1))
        + Math.max(0, Math.min((phrase - 1.24) / 0.10, (2.27 - phrase) / 0.15, 1)));
      var syllable = this.reduced ? 0.7 : 0.51 + 0.34 * Math.sin(speech * 18.7) + 0.14 * Math.sin(speech * 29.3);
      round = this.reduced ? 0 : 0.38 * voiced * beat(phrase, 1.45, 1.94);
      open = voiced * (0.24 + 0.70 * syllable) * (1 - round);
    }
    var restMouth = this.duoFrame && this.duoFrame.speech && this.duoFrame.face === 'happy' ? 0 : e[4];
    for (i = 0; i < 8; i++) {
      var mw = (restMouth === i ? 1 - open - round : 0) + (i === 1 ? open : 0) + (i === 2 ? round : 0);
      this.wM[i] += (mw - this.wM[i]) * k;
    }
    this.eyeS += (e[2] - this.eyeS) * k; this.brow += (e[3] - this.brow) * k; this.sweat += (e[5] - this.sweat) * k;

    var keys = ['gx', 'gy', 'squash', 'tilt', 'hop', 'armL', 'armR', 'hold', 'r', 'g', 'b'];
    // 움직임 줄이기: 스프링을 끄고 바로 자리로(뛰기·눌림도 없음). 색(r·g·b)만 부드럽게 바뀐다
    for (i = 0; i < keys.length; i++) { var sp = s[keys[i]]; if (this.reduced && i < 8) { sp.x = sp.t; sp.v = 0; } else sp.step(dt); }

    // 팔이 먼저 방향을 바꾸고, 어깨가 따라갔다가 제자리로 가라앉는다.
    var lean = this.gelLean;
    if (this.reduced) { lean.x = lean.t = lean.v = 0; }
    else {
      lean.t = Math.max(-0.10, Math.min(0.10, drive + s.gx.v * 0.016));
      lean.step(dt);
    }
    if ((office === 'type' || office === 'cup_rest' || office === 'massage' || (office === 'leaf_notice' && this.officeStage === 'desk')) && pose.palmL && pose.palmR) {
      var supportContact = this.reduced ? 1 : ease01((now - this.officeChangeAt) / 220);
      placeSupportedPalm(this, pose.palmL, this.officeHands[0], supportContact, shake);
      placeSupportedPalm(this, pose.palmR, this.officeHands[1], supportContact, shake);
    }
    var room = this.duoFrame && this.duoFrame.sceneKind;
    updatePortraitFraming(this, room, dt);
    var roomContact = room === 'meeting' || room === 'commute';
    // Keep the portrait skin while the remaining hand weights ease back to zero.
    if (office || this.duoFrame || !muscles[0]) this.propPortrait = room === 'file' || room === 'stamp';
    var propGrip = this.propPortrait;
    var fittedReach = roomContact || propGrip;
    if (this.duoFrame && this.duoFrame.palmTargets) {
      var targets = this.duoFrame.palmTargets;
      var roomShake = roomContact ? shake : null;
      if (targets.L) alignScenePalm(this, this.officeHands[0], pose.palmL, targets.L, roomShake, pose.palmWeight?.[0] != null);
      if (targets.R) alignScenePalm(this, this.officeHands[1], pose.palmR, targets.R, roomShake, pose.palmWeight?.[1] != null);
    }
    var wrist = this.offerWrist;
    wrist[3] = 0;
    if (this.duoFrame?.offerWristTarget && pose.offerGrip > 0) {
      alignScenePalm(this, wrist, pose.offerWrist, this.duoFrame.offerWristTarget);
      wrist[3] = Math.min(1, pose.offerGrip);
    }
    gl.uniform4fv(u.uOfferWrist, wrist);
    gl.uniform4fv(u.uOfficeL, this.officeHands[0]); gl.uniform4fv(u.uOfficeR, this.officeHands[1]);
    var shoulders = this.sceneShoulders;
    gl.uniform1i(u.uPropGrip, propGrip ? 1 : 0);
    if (fittedReach) {
      Moldy.roomShoulder(shoulders[0], -1, this.officeHands[0], s.armL.x);
      Moldy.roomShoulder(shoulders[1], 1, this.officeHands[1], s.armR.x);
      if (propGrip) {
        // An untracked hand uses its exact portrait joint, including during the
        // last frames of release. Stale IK coordinates cannot move the shoulder.
        for (let i = 0; i < 2; i++) {
          const hand = this.officeHands[i], root = shoulders[i], side = i ? 1 : -1;
          const raise = Math.max(-.05, Math.min(1.08, i ? s.armR.x : s.armL.x));
          const hold = i ? Math.max(0, Math.min(1, s.hold.x)) : 0;
          const roll = hand[3] * ease01((hand[2] - .22) / .47);
          const folded = ease01((.91 - side * hand[0]) / .66);
          const restX = side * ((.715 - .015*raise)*(1-hold) + .70*hold);
          const restY = i ? (.17 + .03*raise)*(1-hold) + .04*hold : .20 + .08*raise;
          const restZ = .10 + .16*hold;
          root[0] = restX + (root[0] - side*.105*folded - restX)*roll;
          root[1] = restY + (root[1] - .165*folded - restY)*roll;
          root[2] = restZ + (root[2] + .14*folded - restZ)*roll;
        }
      }
    } else {
      shoulders[0][0] = shoulders[1][0] = 0;
    }
    gl.uniform3fv(u.uShoulderL, shoulders[0]); gl.uniform3fv(u.uShoulderR, shoulders[1]);
    gl.uniform1f(u.uGelLean, lean.x);
    var w = this._size(), c01 = function (x) { return Math.max(0, Math.min(1, x)); };
    // 실제 보이는 CSS px 기준. 고해상도 폰이나 축소된 미리보기에서도 같은 표정으로 읽힌다.
    var compact = c01((132 - this.canvas.getBoundingClientRect().width) / 96);
    gl.uniform1f(u.uFaceCompact, compact * compact * (3 - 2 * compact));
    if (this.nurseryFrame) {
      var birth = this.nurseryFrame;
      gl.uniform4fv(u.uNurseryActor,birth.actor);gl.uniform4fv(u.uNurseryPot,birth.pot);
      gl.uniform2fv(u.uNurseryForm,birth.proportions);gl.uniform4fv(u.uNurseryCamera,birth.camera);
      gl.uniform1f(u.uNurseryProgress,this.nursery == null ? -1 : this.nursery);
      gl.uniform4fv(u.uNurserySeed,birth.seed);
      gl.uniform4fv(u.uNurseryCrown,this.nurseryCrown.frame);
      gl.uniform1f(u.uNurseryBladeHeight,this.nurseryCrown.bladeHeight);
      gl.uniform4fv(u.uNurseryGrip,birth.grip);gl.uniform1f(u.uNurseryHeight,birth.shadow);
    }
    gl.clear(gl.COLOR_BUFFER_BIT);
    if (pose && pose.bubbleRadius) gl.uniform3f(u.uBubble, pose.bubbleX, pose.bubbleY, pose.bubbleRadius);
    else gl.uniform3f(u.uBubble, 0, 0, 0);
    gl.uniform1f(u.uTime, this.reduced ? 0 : t); gl.uniform1f(u.uPx, 2 / w);
    // 줄기 밑동은 붙어 있고, 잎끝이 몸을 늦게 따라온다.
    var sprout = this.sproutBend;
    if (this.reduced) { sprout.x = sprout.v = sprout.t = 0; }
    else {
      sprout.t = Math.max(-0.24, Math.min(0.24, -s.tilt.v * 0.65 + s.squash.v * 0.22 - s.gx.v * 0.10 + s.armL.v * 0.050 - s.armR.v * 0.060 + (angL - angR) * 0.12));
      if (pose && pose.wobble) sprout.t += .59 * pose.wobble;
      sprout.step(dt);
    }
    gl.uniform1f(u.uSproutBend, sprout.x + (pose && pose.leafCue || 0)*.14);
    var habit = pose && pose.habit;
    gl.uniform3f(u.uFingerHeart, pose && pose.heartReach || 0, pose && pose.heartPinch || 0, pose && pose.heartSide || 0);
    gl.uniform4f(u.uHabit, habit ? habit.index : 0, habit ? habit.reach : 0, habit ? habit.adjust : 0, habit ? habit.carry : 0);
    this.glassesLift = habit && habit.index === 1 ? habit.adjust : 0;
    gl.uniform1f(u.uBlink, this.blink); gl.uniform1f(u.uSquash, Math.max(0.6, s.squash.x));
    gl.uniform1f(u.uTilt, s.tilt.x); gl.uniform1f(u.uHop, Math.max(0, s.hop.x)); gl.uniform1f(u.uShake, shake);
    var raisedL=Math.max(-.05,Math.min(1.08,s.armL.x)), raisedR=Math.max(-.05,Math.min(1.08,s.armR.x));
    posePortraitPalm(this,0,raisedL,angL,c01(s.hold.x),habit);
    posePortraitPalm(this,1,raisedR,angR,c01(s.hold.x),habit);
    if (this.loginPosture?.poseArm) {
      const { poseArm, arcs, joints } = this.loginPosture;
      for (let i = 0; i < 2; i++)
        poseArm(this.posedPalms[i], i, this.privacyPose.cover, this.privacyPose.reveal);
      gl.uniform3fv(u.uShoulderL, joints[0]); gl.uniform3fv(u.uShoulderR, joints[1]);
      gl.uniform4fv(u.uLoginArcL, arcs[0]); gl.uniform4fv(u.uLoginArcR, arcs[1]);
    }
    gl.uniform3fv(u.uPalmL,this.posedPalms[0]); gl.uniform3fv(u.uPalmR,this.posedPalms[1]);
    gl.uniform1f(u.uArmL,raisedL); gl.uniform1f(u.uArmR,raisedR);
    gl.uniform1f(u.uAngL, angL); gl.uniform1f(u.uAngR, angR); gl.uniform1f(u.uHold, c01(s.hold.x));
    gl.uniform1f(u.uEyeS, this.eyeS + .16*this.officeYouth + (this.nurseryFrame ? .42 * this.nurseryFrame.proportions[1] : 0)); gl.uniform1f(u.uSweat, c01(this.sweat)); gl.uniform1f(u.uBrow, this.brow); gl.uniform1f(u.uDim, this.dim);
    gl.uniform1fv(u.uEL, this.wEL); gl.uniform1fv(u.uER, this.wER); gl.uniform1fv(u.uMW, this.wM);
    gl.uniform2f(u.uGaze, s.gx.x, s.gy.x);
    var framing = this.officeCamera;
    if (!this.duoFrame && (office || framing[0] > 0)) {
      var amount = this.reduced || this.nursery != null ? 1 : 1 - Math.exp(-dt * 10);
      if (office) {
        var shot = officeShot(this.officeSpec, this.officeStage);
        for (var axis = 0; axis < 3; axis++) framing[axis + 1] += (shot[axis] - framing[axis + 1]) * amount;
        this.officeFocus[0] += (shot[3] - this.officeFocus[0]) * amount;
        this.officeFocus[1] += (shot[4] - this.officeFocus[1]) * amount;
      }
      framing[0] += ((office ? 1 : 0) - framing[0]) * amount;
      if (!office && framing[0] < .001) framing[0] = 0;
    }
    gl.uniform4fv(u.uOfficeCamera, framing);
    gl.uniform1f(u.uSharedScene, this.duoFrame && !this.officeOptions?.reaction ? 1 : 0);
    gl.uniform1i(u.uHeroPortrait, this.loginPosture || room === 'hero' || room === 'stamp' || room === 'file' ? 1 : 0);
    if (room === 'hero' && pose.indexPoint > 0) {
      var tip = Moldy.heroIndexOffset(pose.indexPoint);
      gl.uniform4f(u.uHeroIndex, tip[0], tip[1], tip[2], pose.indexPoint);
    } else gl.uniform4f(u.uHeroIndex, 0, 0, 0, 0);
    gl.uniform2fv(u.uOfficeFocus, this.officeFocus);
    gl.uniform2fv(u.uOrbit, this.orbitXZ);
    gl.uniform2fv(u.uPortraitFraming, this.portraitFraming);
    gl.uniform3f(u.uTint, s.r.x, s.g.x, s.b.x);
    var outfit = this.wardrobe && this.wardrobe.fit(L, office, this.reduced, this.officeStage);
    var legacyHat = HATS[L.hat] || 0;
    gl.uniform1i(u.uTop, outfit && outfit.coversTop ? 0 : TOPS[L.top] || 0);
    gl.uniform1i(u.uHat, legacyHat);
    gl.uniform1i(u.uFace, outfit && outfit.frames ? 3 : FACES[L.face] || 0);
    gl.uniform1i(u.uNeck, NECKS[L.neck] || 0);
    var covering = this.privacyPose ? this.privacyPose.cover : 0;
    var stow = ease01(covering / .22);
    var handVisibility = this.officeHandVisibility * (1 - stow);
    gl.uniform1f(u.uPrivacyCover, covering);
    gl.uniform1f(u.uPrivacyReveal, this.privacyPose && this.privacyPose.reveal || 0);
    gl.uniform1f(u.uHandVisibility, handVisibility);
    var wornHand=stow === 1 ? 0 : outfit && outfit.held ? 5 : HANDS[L.hand] || 0;
    gl.uniform1i(u.uHand,wornHand);
    if (outfit && outfit.active) this.wardrobe.start(this, shake, angR, compact * compact * (3 - 2 * compact), legacyHat, angL, handVisibility);
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    if (outfit && outfit.active) this.wardrobe.draw();
    for(var iHand=0;iHand<2;iHand++) {
      // The nursery and specialty finger poses can use a different palm mesh.
      if (this.nursery!=null || covering>0 || (pose?.heartReach>0 && pose.heartSide===(iHand?1:-1))) {
        this.drawnPalms[iHand]=null;
        continue;
      }
      var point=this.posedPalms[iHand], upper;
      if(iHand===1 && wornHand) {
        var sq=Math.max(.6,s.squash.x), kn=[.088,-.016,.220];
        rotatePalmPoint(kn,1,2,angR*.30);
        rotatePalmPoint(kn,0,1,-angR*.65);
        upper=ease01(((point[1]+.586)*sq-.04)/1.06);
        point=[point[0]+kn[0]*Math.sqrt(sq),point[1]+kn[1]/sq,point[2]+kn[2]*Math.sqrt(sq)];
      } else upper=null;
      var drawn=projectActorPoint(this,point,shake,ease01(compact),upper);
      this.drawnPalms[iHand]=[(drawn.x+1)/2,(drawn.y+1)/2];
    }
    if (!this.force) this._kick();
  };

  // The cotyledons are one continuous mesh: first rooted in the seed, then carried by the rising dome.
  function crownFrame(frame, progress) {
    if (progress == null) return {frame: [1, 1, .938, 0], bladeHeight: 1};
    var young = frame.proportions[1], size = frame.actor[3], height = size * frame.proportions[0];
    var shoot = frame.seed[2], pin = 1 - ease01((progress - .275) / .17);
    var root = .938, leafWidth = 1 - .39 * young, leafHeight = 1 - .29 * young;
    // Keep both leaves at their physical size as the forehead rises and envelops the stalk.
    // Only the length of exposed stem changes between the soil and the branch point.
    var width = Math.max(.01 + .265 * shoot, leafWidth * size * shoot) / size;
    var bladeHeight = Math.max(.01 + .237 * shoot, leafHeight * height * shoot) / height;
    var soilRoot = frame.pot[1] + .805 - .122 * shoot;
    var headRoot = frame.actor[1] + root * height;
    var rootWorld = Math.max(headRoot, soilRoot);
    var forkWorld = Math.max(headRoot + .204 * height * bladeHeight,
      frame.pot[1] + .809 + .137 * shoot);
    var stalk = Math.max(.015, (forkWorld - rootWorld) / (.204 * height));
    return {frame: [width, stalk, (rootWorld - frame.actor[1]) / height, pin], bladeHeight: bladeHeight};
  }

  Moldy.prototype.setNursery = function (value) {
    if (!Nursery || (this.eyesCovered && value != null)) return this;
    var p = value == null ? null : Math.max(0, Math.min(1, Number(value)));
    if ((p !== null && !Number.isFinite(p)) || this.nursery === p) return this;
    if (p != null && this.officeAction) this.setOfficeAction(null);
    var wasInNursery = this.nursery != null;
    this.nursery = p;
    var previousFace = this.nurseryFrame.face;
    this.nurseryFrame = Nursery.sample(p);
    this.nurseryCrown = crownFrame(this.nurseryFrame, p);
    if (this.fallbackEl && global.MoldyNurseryFlat && p != null && wasInNursery && previousFace === this.nurseryFrame.face) {
      global.MoldyNurseryFlat(this.fallbackEl, portraitLook(this), p);
    } else this._flatFace();
    this._kick();
    return this;
  };

  // Rotate the viewing camera independently of the pose, pointer gaze or worn accessories.
  Moldy.prototype.setRotation = function (degrees) {
    if (!this.gl || !Number.isFinite(degrees)) return this;
    var yaw = ((degrees % 360) + 360) % 360;
    if (yaw === this.rotation) return this;
    this.rotation = yaw;
    var radians = yaw * Math.PI / 180;
    this.orbitXZ[0] = Math.sin(radians); this.orbitXZ[1] = Math.cos(radians);
    this._kick(); return this;
  };

  Moldy.prototype.getOfficePhase = function (now) {
    if (!this.officeSpec) return 0;
    now = now == null ? performance.now() : now;
    var seconds = Math.max(0,(now-this.officeStartedAt)/1000);
    if (this.officeAction === 'palm_tap' && this.officeOptions.interactive) {
      if (this.officePalmContactAt == null) return this.reduced ? .72 : Math.min(.72,seconds);
      seconds=.72+Math.max(0,(now-this.officePalmContactAt)/1000);
      if (this.reduced) return 1.10;
    } else if (this.reduced) {
      if (this.officeAction==='letter_pass' && this.officeOptions.role==='receive') return 2.55;
      return this.officeSpec.still || 0;
    }
    return this.officeSpec.duration ? Math.min(seconds, this.officeSpec.duration) : seconds;
  };
  Moldy.prototype._drawFlatOffice = function (now) {
    if (!this.officeAction || !this.flatOfficeDraw) return;
    var actions = global.MoldyOfficeActions, seconds = this.getOfficePhase(now);
    this.officePose=officePoseFor(this, seconds);
    this.flatOfficeDraw(this.officePose, this.duoFrame ? this.duoFrame.face : actions.expression(this.officeAction, seconds,this.officeOptions) || 'neutral');
  };
  function finishOfficeAfter(model, seconds) {
    clearTimeout(model.officeEndTimer);
    model.officeEndTimer=setTimeout(function(){model.setOfficeAction(null);}, Math.max(.01,seconds)*1000);
  }
  Moldy.prototype.confirmOfficePalm = function () {
    if (this.officeAction !== 'palm_tap' || !this.officeOptions.interactive ||
        this.officePalmContactAt != null || this.getOfficePhase() < .36) return false;
    this.officePalmContactAt=performance.now();
    if (this.officeOptions.once) finishOfficeAfter(this,this.reduced ? .8 : this.officeSpec.duration-.72);
    this._flatFace(); this._kick();
    (this.fallbackEl || this.canvas).dispatchEvent(new CustomEvent('moldypalmcontact',{bubbles:true}));
    return true;
  };
  // The skin, its accessory and the next reaction all start from this frame's
  // actual joint, including the spring-driven blend between free and tracked poses.
  function posePortraitPalm(model,index,raise,wrist,hold,habit) {
    var left=index===0, sign=left?-1:1, hand=model.officeHands[index], palm=model.posedPalms[index];
    var a=-1.10+2.305*raise+wrist;
    var len=(.44+(left ? .11 : .19)*raise)*(1-.34*Math.sin(3.1416*Math.max(0,Math.min(1,raise))));
    var shoulder=model.sceneShoulders[index], fitted=left && shoulder[0]<0;
    palm[0]=(fitted ? shoulder[0] : sign*(.715-.015*raise))+sign*Math.cos(a)*len;
    var shoulderY=left ? .20+.08*raise : .17+.03*raise;
    palm[1]=(fitted ? shoulder[1] : shoulderY)+Math.sin(a)*len;
    palm[2]=(fitted ? shoulder[2] : .10)+.11;
    if (left && habit && habit.reach>0) {
      var adjust=habit.adjust, carry=habit.index===3, t=habit.reach;
      var target=habit.index===2?[-.36,.972-.19*adjust,.155]:carry?[-.235,.045,.820]:
        habit.index===4?[-.604,.312+adjust,.534]:[-.500,.535+adjust,.527];
      var arc=carry?[-.06,.002,.35]:[-.09,.055,.15];
      for(var j=0;j<3;j++) palm[j]+=(target[j]-palm[j])*t+arc[j]*Math.sin(3.14159*t);
      return;
    }
    if (!left) {
      var lift=habit?.carry || 0;
      palm[0]+=(.63-palm[0])*hold-.36*lift;
      palm[1]+=(-.09+.22*wrist-palm[1])*hold+.114*lift;
      palm[2]+=(.52-palm[2])*hold+.038*lift;
    }
    for(var i=0;i<3;i++) palm[i]+=(hand[i]-palm[i])*hand[3];
  }

  // A hand coming down to a prop passes through the wide-arm wave pose. Keep
  // the existing shot during the reach, then ease back into the free portrait.
  function updatePortraitFraming(model, room, dt) {
    if (room === 'file' || room === 'stamp') {
      model.resumePortraitFraming = true;
      return;
    }
    const s = model.s, framing = model.portraitFraming;
    const clamp = value => Math.max(0, Math.min(1, value));
    const left = Math.sin(3.14159 * clamp(s.armL.x));
    const right = Math.sin(3.14159 * clamp(s.armR.x)) * (1 - clamp(s.hold.x));
    const scale = 1 + .095 * Math.sqrt(Math.max(left, right)) + .045 * Math.abs(s.gx.x)
      + .62 * Math.max(0, s.hop.x) + 1.45 * Math.max(0, s.squash.x - 1.032) + model.gestureMargin;
    const lateral = .0105 * right - .001 * left;
    const blend = model.resumePortraitFraming && !model.reduced ? 1 - Math.exp(-12 * dt) : 1;
    framing[0] += (scale - framing[0]) * blend;
    framing[1] += (lateral - framing[1]) * blend;
    if (Math.abs(framing[0] - scale) < .0005 && Math.abs(framing[1] - lateral) < .00005) {
      model.resumePortraitFraming = false;
    }
  }

  // Match the wardrobe vertex shader's two height estimates and camera framing.
  function projectActorPoint(m,local,shake,compactWidth,pinnedHeight) {
    var s=m.s, sq=Math.max(.6,s.squash.x), base=-.586;
    function toWorld(upper) {
      var p=[local[0]/Math.sqrt(sq),(local[1]-base)*sq,local[2]/Math.sqrt(sq)];
      rotatePalmPoint(p,1,2,-s.gy.x*.13*upper);
      rotatePalmPoint(p,0,2,-s.gx.x*.30*(.14+.86*upper)-m.officeTurn*upper*upper);
      rotatePalmPoint(p,0,1,-s.tilt.x*upper);
      p[0]+=(shake ?? m.officeShift)+m.gelLean.x*upper; p[1]+=base+Math.max(0,s.hop.x); return p;
    }
    var p=toWorld(pinnedHeight ?? ease01(((local[1]-base)*sq-.04)/1.06));
    if(pinnedHeight==null) p=toWorld(ease01((p[1]-Math.max(0,s.hop.x)-base-.04)/1.06));
    p[1]+=.60; rotatePalmPoint(p,1,2,m.officePitch);
    for(var axis=0;axis<3;axis++)p[axis]*=m.officeScale;
    p[1]-=.60;
    var az=m.orbitXZ[0], cz=m.orbitXZ[1], camera=m.officeCamera;
    var turned=ease01(Math.hypot(az,cz-1)/.78), blend=camera[0], free=1-blend;
    var hop=Math.max(0,s.hop.x), stretch=Math.max(0,sq-1.032), hold=s.hold.x;
    var tx=free*(-.092*(1-turned)+.05*hold*turned)+blend*m.officeFocus[0];
    var ty=free*(.315+.64*stretch+.12*hop)+blend*camera[2];
    var tz=free*.12*hold*turned+blend*m.officeFocus[1];
    var x=p[0]-tx, y=p[1]-ty, z=p[2]-tz;
    var rise=1.42-ty+blend*camera[1], distance=Math.hypot(16,rise);
    var along=az*x+cz*z, forward=distance-(16*along+rise*y)/distance;
    var compact=free ? (compactWidth ?? ease01((132-m.canvas.getBoundingClientRect().width)/96)) : 0;
    var frame=m.portraitFraming[0]*(1+.04*compact)*(1+turned*(.095+.11*hold));
    var scale=.0748*(free*frame+blend*camera[3]*(1+.045*turned));
    var lateral=free*cz*m.portraitFraming[1];
    return {x:((cz*x-az*z)/forward-lateral)/scale, y:(rise*along-16*y)/(distance*forward*scale)};
  }
  function svgTouchPoint(host,node,x,y) {
    var transform=node && node.getScreenCTM();
    if(!transform)return null;
    var point=new DOMPoint(x,y).matrixTransform(transform), bounds=host.getBoundingClientRect();
    return bounds.width && bounds.height ? {x:(point.x-bounds.left)*2/bounds.width-1,
      y:(point.y-bounds.top)*2/bounds.height-1} : null;
  }
  // Keep the centre of the mitten on its prop as the jelly breathes, twists or lands.
  // The world-space grip supplies the depth. Solve only across and up in camera space.
  function alignScenePalm(model, hand, anchor, uv, roomShake, retainWeight) {
    if (!anchor) return;
    var p = anchor.slice(), az = model.orbitXZ[0], cz = model.orbitXZ[1], step = .015;
    // Undo the leaning torso and squash first so the screen fit starts at the
    // depth of the board marker, tabletop or the correct face of a door lever.
    if (roomShake != null) placeSupportedPalm(model, anchor, p, 1, roomShake, 0);
    for (var i = 0; i < 3; i++) {
      var here = projectActorPoint(model, p);
      var dx = 2 * uv[0] - 1 - here.x, dy = 2 * uv[1] - 1 - here.y;
      if (Math.abs(dx) + Math.abs(dy) < .0002) break;
      var right = projectActorPoint(model, [p[0]+cz*step, p[1], p[2]-az*step]);
      var up = projectActorPoint(model, [p[0], p[1]+step, p[2]]);
      var rx = right.x-here.x, ry = right.y-here.y, ux = up.x-here.x, uy = up.y-here.y;
      var det = rx*uy-ux*ry;
      if (Math.abs(det) < 1e-8) break;
      var across = step*(dx*uy-ux*dy)/det;
      p[0] += cz*across; p[2] -= az*across; p[1] += step*(rx*dy-dx*ry)/det;
    }
    hand[0] = p[0]; hand[1] = p[1]; hand[2] = p[2];
    if (!retainWeight) hand[3] = 1;
  }
  Moldy.prototype.projectScenePoint = function (point) {
    if (!this.gl) return null;
    var p = projectActorPoint(this, point);
    return [(p.x + 1) / 2, (p.y + 1) / 2];
  };
  Moldy.prototype.getRenderedPalm = function (side) {
    if (this.dead || (side!=='L' && side!=='R')) return null;
    if (this.fallbackEl) return global.MoldyOfficeFlat?.renderedPalm?.(this,side) || null;
    const palm=this.drawnPalms[side==='L'?0:1];
    return palm && palm.slice();
  };
  Moldy.prototype.getScenePalm = function (side) {
    if (!this.duoFrame) return null;
    if (this.fallbackEl) {
      var node = this.fallbackEl.querySelector('[data-office-palm="' + (side === 'L' ? 'left' : 'right') + '"]');
      if (!node || !node.hasAttribute('data-tip-x')) return null;
      var p = svgTouchPoint(this.fallbackEl, node, +node.dataset.tipX, +node.dataset.tipY);
      return p && [(p.x + 1) / 2, (p.y + 1) / 2];
    }
    var hand = this.officeHands[side === 'L' ? 0 : 1];
    return hand[3] > .5 ? this.projectScenePoint(hand) : null;
  };
  // The index uncurls diagonally towards the viewer. Both renderers and the
  // highlight in the hero scene use the center of the same round fingertip.
  Moldy.heroIndexOffset = function (extension) {
    return [-.058-.140*extension, .037+.091*extension, .045+.225*extension];
  };
  Moldy.prototype.getHeroIndexTip = function () {
    var frame = this.duoFrame;
    if (frame?.sceneKind !== 'hero' || !(frame.pose.indexPoint > 0)) return null;
    if (this.fallbackEl) {
      var pad = this.fallbackEl.querySelector('[data-hero-index]');
      if (!pad || !pad.hasAttribute('data-tip-x')) return null;
      var uv = svgTouchPoint(this.fallbackEl, pad, +pad.dataset.tipX, +pad.dataset.tipY);
      return uv && [(uv.x + 1)/2, (uv.y + 1)/2];
    }
    var wrist = this.officeHands[0], delta = Moldy.heroIndexOffset(frame.pose.indexPoint);
    return this.projectScenePoint([wrist[0]+delta[0], wrist[1]+delta[1], wrist[2]+delta[2]]);
  };
  Moldy.prototype.getLeafTarget = function(direction) {
    var look=portraitLook(this), right=direction>=0;
    if(this.nursery!=null || (look.top!=='sprout' && look.top!=='flower'))return null;
    var hat=global.MoldyWardrobe && global.MoldyWardrobe.get('hat',look.hat);
    if(['hardhat','beret','crown'].indexOf(look.hat)>=0 || (hat && hat.options.coversTop!==false))return null;
    var flower=look.top==='flower';
    if(this.fallbackEl){
      var stem=this.fallbackEl.querySelector('[data-moldy-part="top"]');
      return svgTouchPoint(this.fallbackEl,stem,flower?(right?70:55):(right?72:54),flower?35:33);
    }
    var p=flower?[right?.215:-.10,1.19,.163]:[right?.282:-.083,1.25,right?-.014:.018];
    p[0]+=this.sproutBend.x*Math.max(0,p[1]-.95);
    if(look.hat==='chef'){
      p[0]=(p[0]-.02)*.8; p[1]=(p[1]-.95)*.8;
      rotatePalmPoint(p,0,1,.30); p[0]-=.30; p[1]+=.905;
    }else if(look.hat==='headphones'){p[1]+=.012; p[2]+=.18;}
    return projectActorPoint(this,p);
  };
  Moldy.prototype.getOfferedPalm = function () {
    if(this.officeAction!=='palm_tap')return null;
    var left=this.officeOptions.direction<0;
    if (this.fallbackEl) {
      var node=this.fallbackEl.querySelector('[data-office-palm="'+(left?'left':'right')+'"]');
      if (!node || !node.hasAttribute('data-tip-x')) return null;
      return svgTouchPoint(this.fallbackEl,node,+node.dataset.tipX,+node.dataset.tipY);
    }
    var tip=this.officeHands[left?0:1];
    if(tip[3]<.25)return null;
    // Hidden on the far side of the belly. Reject a tap through the body.
    var across=this.orbitXZ[1]*tip[0]-this.orbitXZ[0]*tip[2];
    var depth=this.orbitXZ[0]*tip[0]+this.orbitXZ[1]*tip[2];
    if(depth<0 && Math.abs(across)<.66)return null;
    return projectActorPoint(this,tip);
  };
  // The rehearsal is a transient layer over the selected expression, conversation state
  // and personal outfit. Changing a shirt or rotating the camera keeps the action running.
  Moldy.prototype.setOfficeAction = function (key, stage, options) {
    if (this.eyesCovered && key != null) return this;
    var actions = global.MoldyOfficeActions;
    var spec = key != null && actions && actions.get(key);
    if (key != null && !spec) return this;
    var social=spec && spec.group==='몰디와 동료';
    var atDesk = stage === 'desk' && (social || ['sit','type','think','nod'].includes(key));
    var inLounge = stage === 'lounge' && (social || ['sip','recline','stretch','massage'].includes(key));
    stage = social && (stage==='companion' || options && options.context==='companion') ? 'companion' :
      atDesk || inLounge ? stage : null;
    if (this.dead || (!options && key === this.officeAction && stage === this.officeStage)) return this;
    var previous = this.officeAction, now = performance.now();
    var releasedProp = !spec && this.officeOptions?.reaction && this.propPortrait && !this.reduced;
    this.officeFromProp = !!(spec && this.justReleasedProp && options?.context==='companion' && !options.reaction);
    this.justReleasedProp = !!releasedProp;
    var departingHand = sampleOfficeHand(this, portraitLook(this), now).hand;
    var opacity = this.officeHandVisibility;
    if (spec) {
      if (this.nursery != null) this.setNursery(null);
      this._endGesture(true);
      this.press = null; this.reaction = null; this.bothUntil = this.shakeUntil = 0;
      clearTimeout(this.flatChange); clearTimeout(this.flatRest);
    }
    this.officeAction = spec ? spec.key : null;
    this.officeStage = stage;
    clearTimeout(this.officeEndTimer); this.officeEndTimer=0;
    this.officePalmContactAt=null;
    this.officeOptions=spec ? Object.assign({direction:1,young:this.young,look:this.look},options) : null;
    this.officeSpec = spec || null;
    this.officeChangeAt = this.officeStartedAt = now;
    this.officePrevious = previous; this.officeEntryScale = this.officeScale;
    if (key === 'spawn' && !this.reduced) this.officeStartedAt += 220;
    var arrivingHand = portraitLook(this).hand;
    if (departingHand !== arrivingHand || opacity < 1) {
      this.officeHandChange = { from: departingHand, to: arrivingHand, startOpacity: opacity, at: now };
    }
    if (spec && spec.duration && this.officeOptions.once && !(key==='palm_tap' && this.officeOptions.interactive))
      finishOfficeAfter(this,this.reduced ? Math.min(1,spec.duration) : spec.duration);
    this._flatFace(); this._kick();
    (this.fallbackEl || this.canvas).dispatchEvent(new CustomEvent('moldyofficechange', {
      bubbles: true, detail: { key: this.officeAction, previous: previous }
    }));
    // App listeners claim a pending result in a microtask after the release event.
    if (releasedProp) queueMicrotask(()=>{ this.justReleasedProp=false; });
    return this;
  };

  Moldy.prototype.setYoung = function (value) {
    if (this.young === !!value) return this;
    this.young=!!value;
    if (this.officeOptions) this.officeOptions.young=this.young;
    this._flatFace(); this._kick();
    return this;
  };
  Moldy.prototype.gearHabit = function (slot) {
    if (slot === undefined) return this.gearHabit('hat') || this.gearHabit('face') || this.gearHabit('hand');
    var id = this.look[slot];
    if (slot === 'hat' && id === 'crown') return 'crown';
    if (slot === 'hand' && id === 'mug') return 'mug';
    if (slot !== 'face') return null;
    if (id === 'glasses' || id === 'sunglasses') return 'glasses';
    // The two monocles sit on the far side from the free palm.
    if (id === 'watchmaker' || id === 'lapidary') return null;
    var item = global.MoldyWardrobe && global.MoldyWardrobe.get('face', id);
    return item && item.options.framesEyes ? 'glasses' : null;
  };

  Moldy.prototype.setLook = function (patch) {
    var previous = this.look;
    var changedGear = patch && Object.keys(patch).some(function (k) { return k !== 'tint' && patch[k] !== previous[k]; });
    if (this.gesture && this.gesture.key === 'finger_heart' && patch && patch.hand !== undefined && patch.hand !== previous.hand)
      this._endGesture(true);
    if (this.gesture && this.gesture.moment && (changedGear || (patch && patch.tint && patch.tint !== previous.tint))) this._endGesture(true);
    Object.assign(this.look, patch || {});
    var c = hexToRgb(this.look.tint); this.s.r.t = c[0]; this.s.g.t = c[1]; this.s.b.t = c[2];
    if (changedGear && !this.reduced) this.s.squash.v = Math.min(0.58, this.s.squash.v + 0.58);
    this._flatFace();
    this._kick(); return this;
  };
  Moldy.prototype.setExpr = function (name) {
    if (!EXPRS[name]) return this;
    if (this.officeAction) this.setOfficeAction(null);
    var interrupted = this._endGesture(true);
    if (name === this.expr && !interrupted) return this;
    this.expr = name;
    this._flatFace();
    this._kick(); return this;
  };
  Moldy.prototype.setState = function (name) {
    if (this.officeAction) this.setOfficeAction(null);
    if (!STATES[name]) name = 'idle';
    var interrupted = this._endGesture(true);
    var st = STATES[name], entered = this.state !== name, now = performance.now();
    if (entered) {
      this.actingAt = now; this.bothUntil = this.shakeUntil = 0;
      this.reaction = null; this.press = null; clearTimeout(this.flatChange); clearTimeout(this.flatRest);
    }
    var changed = interrupted || entered || this.expr !== st.expr || this.talking !== (name === 'answer');
    if (name === 'answer' && !this.talking) this.speakingAt = now;
    this.state = name; this.talking = name === 'answer'; this.expr = st.expr; this.motion = st.motion;
    if (changed) this._flatFace();
    if (entered && st.motion === 'hop') this.hop();
    if (entered && st.motion === 'shake') this.shake();
    this._kick();
    return this;
  };
  Moldy.prototype.hop = function () { this.s.hop.v = 3.2; this.s.squash.v = 2.0; this.bothUntil = performance.now() + 1300; this._kick(); return this; };
  Moldy.prototype.shake = function () { this.shakeUntil = performance.now() + 500; this._kick(); return this; };
  Moldy.prototype.poke = function (x, y, screenX) {
    var keyboard=x==null || y==null, sx=screenX==null ? x : screenX, node=this.fallbackEl || this.canvas;
    if (this.officeAction==='palm_tap' && this.officeOptions.interactive) {
      var palm=this.getOfferedPalm();
      var radius=Math.min(.33, Math.max(.16, 13/Math.max(1,node.getBoundingClientRect().width)));
      if (keyboard || palm && Math.hypot(sx-palm.x,y-palm.y)<=radius) this.confirmOfficePalm();
      return this;
    }
    if (!node.dispatchEvent(new CustomEvent('moldytap',{bubbles:true,cancelable:true,
      detail:{x:keyboard?null:sx,y:keyboard?null:y,keyboard:keyboard}}))) return this;
    this.reaction = { x: x || 0, y: y || 0, start: performance.now() };
    this.s.squash.v = -1.35; this._kick();
    if (this.fallbackEl) {
      clearTimeout(this.flatChange); clearTimeout(this.flatRest);
      var self = this; this._flatFace();
      this.flatChange = setTimeout(function () {
        self._flatFace();
        if (self.reduced) return;
        ['arm-left', 'arm-right'].forEach(function (side, i) {
          var arm = self.fallbackEl.querySelector('[data-moldy-part="' + side + '"]');
          if (!arm || !arm.animate) return;
          arm.style.transformBox = 'fill-box'; arm.style.transformOrigin = i ? '20% 18%' : '85% 74%';
          var deg = i ? -14 - 5 * (x || 0) : 14 - 5 * (x || 0);
          arm.animate([{ transform: 'rotate(0)' }, { transform: 'rotate(' + deg + 'deg)', offset: 0.32 },
            { transform: 'rotate(0)' }], { duration: 500, easing: 'ease-out' });
        });
      }, 170);
      this.flatRest = setTimeout(function () { self._flatFace(); }, 940);
    }
    return this;
  };
  // 한 점(화면 좌표)을 잠깐 본다. 3초 안에 다시 부르지 않으면 포인터 따라보기로 돌아간다. null이면 바로 그만본다
  Moldy.prototype.lookAt = function (x, y) { this.lookPt = x == null ? null : { x: x, y: y, at: performance.now() }; this._kick(); return this; };
  // The form passes only focus and visibility. Typed characters have no part in the gesture.
  Moldy.prototype.setEyesCovered = function (covered, revealed) {
    covered = !!covered; revealed = covered && !!revealed;
    if (this.dead || (this.eyesCovered === covered && this.passwordRevealed === revealed)) return this;
    var entered = covered && !this.eyesCovered;
    this.eyesCovered = covered; this.passwordRevealed = revealed;
    if (entered) {
      this.press = this.reaction = null;
      if (this.officeAction) this.setOfficeAction(null);
      if (this.nursery != null) this.setNursery(null);
      if (this._endGesture(true) && this.fallbackEl) this._flatFace();
    }
    var pose = updatePrivacy(this,performance.now());
    if (this.fallbackEl) this._drawPrivacyFlat(pose.cover,pose.lids,pose.dip,pose.reveal);
    this._kick();
    return this;
  };
  Moldy.prototype._endGesture = function (cancelled) {
    var current = this.gesture;
    if (!current) return false;
    clearTimeout(this.gestureTimer);
    this.gestureTimer = 0; this.gesture = null;
    if (current.key === 'cover_eyes') {
      updatePrivacy(this,performance.now());
      this._kick();
    }
    var node = this.fallbackEl || this.canvas;
    var detail = { key: current.key, cancelled: cancelled };
    if (current.moment) detail.kind = current.detail ? current.detail.kind : current.key;
    node.dispatchEvent(new CustomEvent(current.moment ? 'moldymomentend' : 'moldygestureend', { detail: detail }));
    return true;
  };

  Moldy.prototype.play = function (name) {
    var spec = GESTURES.find(function (g) { return g.key === (name || 'wave'); });
    if (!spec || this.dead || this.eyesCovered || (this.reduced && spec.key !== 'finger_heart' && spec.key !== 'cover_eyes')) return this;
    var active = { key: spec.key, duration: spec.duration, face: spec.face };
    if (spec.key === 'finger_heart') active.handSide = this.look.hand === 'none' ? 1 : -1;
    return this._playOnce(active);
  };

  // Studio-only one-shots share cancellation and never replace a running conversation pose.
  Moldy.prototype.playMoment = function (name, slot) {
    if (this.dead || this.eyesCovered || this.reduced || this.talking || this.state !== 'idle') return this;
    if (name === 'bubble') return this._playOnce({ key: name, duration: 4000, moment: true });
    if (name !== 'gear' || !this.gearHabit) return this;
    var kind = this.gearHabit(slot);
    var durations = { glasses: 1700, crown: 2100, mug: 2350 };
    if (!durations[kind]) return this;
    return this._playOnce({ key: name, duration: durations[kind], moment: true, detail: { kind: kind } });
  };
  Moldy.prototype.stopMoment = function () {
    if (this.gesture && this.gesture.moment) {
      this._endGesture(true); this._flatFace(); this._kick();
    }
    return this;
  };
  Moldy.prototype._playOnce = function (active) {
    if (this.officeAction) this.setOfficeAction(null);
    this._endGesture(true);
    var self = this;
    active.start = performance.now();
    this.gesture = active;
    if (active.key === 'cover_eyes') updatePrivacy(this,active.start);
    this.gestureTimer = setTimeout(function () {
      if (self.gesture !== active || self.dead) return;
      self._endGesture(false); self._flatFace(); self._kick();
    }, active.duration);
    this._flatFace(); this._kick();
    return this;
  };
  Moldy.prototype.setTalking = function (v) {
    if (this.talking === !!v) return this;
    if (v && this.gesture && this.gesture.moment) this._endGesture(true);
    this.talking = !!v; if (this.talking) this.speakingAt = performance.now();
    this._flatFace(); this._kick(); return this;
  };
  Object.defineProperty(Moldy.prototype, 'reduced', {
    get: function () { return !!this._reduced; },
    set: function (value) {
      if (this._reduced === !!value) return;
      this._reduced = !!value;
      if (this._reduced) this._endGesture(true);
      if (this.privacyPose && (this.eyesCovered || this.privacyPose.moving)) updatePrivacy(this,performance.now());
      if (this.fallbackEl && !this.dead) { this._flatFace(); this._kick(); }
    }
  });
  Moldy.prototype.setDim = function (v) { this.dim = v ? 1 : 0; this._kick(); return this; };
  Moldy.prototype.destroy = function () {
    clearTimeout(this.officeEndTimer);
    this.dead = true; this.officeAction = null; this.officeSpec = null; this.flatOfficeDraw = null; clearTimeout(this.gestureTimer); this.gesture = null; clearTimeout(this.flatRest); clearTimeout(this.flatChange);
    if (this.input) this.input.abort();
    var steam = this.fallbackEl && this.fallbackEl.querySelector('[data-moldy-part="steam"]');
    if (steam && steam.ownerSVGElement.pauseAnimations) steam.ownerSVGElement.pauseAnimations();
    clearTimeout(this.wd); if (this.raf) cancelAnimationFrame(this.raf); if (this.io) this.io.disconnect();
    var i = instances.indexOf(this); if (i >= 0) instances.splice(i, 1);
    if (!instances.length && globalInput) { globalInput.abort(); globalInput = null; pointer.active = false; }
    if (this.wardrobe) this.wardrobe.destroy();
    if (this.gl && this.opticsTexture) this.gl.deleteTexture(this.opticsTexture);
    if (this.gl) { var ext = this.gl.getExtension('WEBGL_lose_context'); if (ext) ext.loseContext(); }
  };

  // Each little curl leaves the coffee, stretches, then dissolves as the next arrives.
  // All five outlines use the same cubic segments, allowing native SVG interpolation.
  var steamContours = [
    'M0 .6 C-.3 .15 -.5 -.15 -.36 -.6 C-.24 -1.05 .08 -1.15 .04 -1.65 C.64 -.98 .45 -.62 .28 -.32 C.12 -.05 .21 .28 0 .6Z',
    'M-.2 .45 C.65 -1.4 -.98 -2.65 -.82 -4.45 C-.6 -6.34 1.43 -7.21 1.21 -9.17 C3.05 -7.31 1.50 -5.61 .75 -4.13 C.03 -2.32 1.21 -.91 -.2 .45Z',
    'M-.5 -1.9 C.39 -4.2 -1.96 -5.78 -1.16 -8.55 C-.24 -11.6 3.78 -11.6 3.27 -15.34 C6.04 -12.94 4.63 -10.65 2.40 -9.12 C-.14 -7.24 1.56 -4.52 -.5 -1.9Z',
    'M.35 -7.18 C1.44 -10.0 -1.08 -11.2 .03 -13.41 C1.57 -16.31 5.89 -15.27 6.18 -19.97 C9.02 -17.67 8.07 -14.49 4.96 -13.21 C2.26 -12.02 3.32 -9.53 .35 -7.18Z',
    'M2.1 -13.06 C3.10 -16.37 1.11 -17.09 2.46 -19.02 C4.02 -21.65 8.27 -20.51 9.12 -24.0 C11.07 -20.92 10.18 -18.41 7.31 -17.40 C4.37 -16.22 4.52 -15.24 2.1 -13.06Z'
  ];
  var steamWisps = [
    { transform:'translate(0 0)', duration:3.32, offset:.32 },
    { transform:'translate(1.1 0) scale(-.67 .88)', duration:3.56, offset:.68 },
    { transform:'translate(-.8 .1) scale(.84 1.05)', duration:3.74, offset:.01 }
  ];
  function flatSteam(fill, softness) {
    var wisps = steamWisps.map(function (w, i) {
      return '<path transform="' + w.transform + '" d="' + steamContours[i === 0 ? 1 : i === 1 ? 3 : 2] +
        '" opacity="' + [0.71,0.28,0.48][i] + '"/>';
    });
    return '<g data-moldy-part="steam" transform="translate(77.2 82.5)" fill="' + fill +
      '" filter="' + softness + '">' + wisps.join('') + '</g>';
  }

  function animateFlatSteam(model) {
    if (model.reduced) return;
    var group = model.fallbackEl.querySelector('[data-moldy-part="steam"]');
    if (!group) return;
    var clock = (performance.now() - model.t0) / 1000;
    Array.from(group.children).forEach(function (path, i) {
      var wisp = steamWisps[i];
      var offset = (clock + wisp.offset * wisp.duration) % wisp.duration;
      var timing = ' dur="' + wisp.duration + 's" begin="-' + offset.toFixed(3) +
        's" repeatCount="indefinite" keyTimes="0;.25;.52;.78;1"';
      path.insertAdjacentHTML('beforeend', '<animate attributeName="d" values="' + steamContours.join(';') + '"' + timing + '/>' +
        '<animate attributeName="opacity" values="0;.77;.67;.30;0"' + timing + '/>');
    });
    // Moving the held group during a pose or replacing the face renews the SVG timeline.
    // Start from the same model clock on each rebuild so an emerging wisp keeps travelling.
    var svg = group.ownerSVGElement;
    if (svg.setCurrentTime) svg.setCurrentTime(0);
  }

  // 작은 크기(아바타·알림)와 WebGL이 없는 환경에서 쓰는 2D 몰디. 3D 정면과 같은 비율이다.
  Moldy.svg = function (look, expr, speaking) {
    look = Object.assign({}, DEFAULT_LOOK, look || {});
    var rgb = hexToRgb(look.tint);
    function tone(white, value) {
      return 'rgb(' + rgb.map(function (v) { return Math.round((v * (1 - white) + white) * value * 255); }).join(',') + ')';
    }
    var c = tone(0, 1), id = 'm' + Math.random().toString(36).slice(2, 8), ink = '#141212';
    // WebGL과 같은 몸색 구간에서 보정한다. 반투명 선글라스는 이 얼굴 위에 따로 그린다.
    var luminance = 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2];
    var fade = Math.min(1, Math.max(0, (luminance - 0.16) / 0.27));
    var night = 1 - fade * fade * (3 - 2 * fade), rim = '', lip = '';
    if (night > 0) {
      ink = 'rgb(' + [20 + 226 * night, 18 + 215 * night, 18 + 189 * night].map(Math.round).join(',') + ')';
      rim = ' stroke="#f6e9cf" stroke-opacity="' + night + '" stroke-width="1.85" paint-order="stroke"';
      lip = ' stroke="#f6e9cf" stroke-opacity="' + night + '" stroke-width="1.55" paint-order="stroke"';
    }
    var e = EXPRS[expr] || EXPRS.neutral, EY = 67.5;
    function eyeAt(x, kind) {
      if (kind === 1) return '<path d="M' + (x - 4.4) + ' ' + (EY + 1.6) + ' Q' + x + ' ' + (EY - 5.6) + ' ' + (x + 4.4) + ' ' + (EY + 1.6) + '" stroke="' + ink + '" stroke-width="2.6" fill="none" stroke-linecap="round"/>';
      if (kind === 2) return '<path d="M' + (x - 4.4) + ' ' + (EY - 0.8) + ' Q' + x + ' ' + (EY + 4.2) + ' ' + (x + 4.4) + ' ' + (EY - 0.8) + '" stroke="' + ink + '" stroke-width="2.4" fill="none" stroke-linecap="round"/>';
      if (kind === 3) return '<path d="M' + (x - 3.2) + ' ' + (EY - 3.2) + ' l6.4 6.4 M' + (x + 3.2) + ' ' + (EY - 3.2) + ' l-6.4 6.4" stroke="' + ink + '" stroke-width="2.4" stroke-linecap="round"/>';
      if (kind === 4) return '<circle cx="' + x + '" cy="' + EY + '" r="3.4" fill="none" stroke="' + ink + '" stroke-width="2" stroke-dasharray="14 8"/>';
      var r = 3.2 * e[2];
      return '<ellipse cx="' + x + '" cy="' + EY + '" rx="' + r + '" ry="' + r * 1.09 + '" fill="url(#' + id + 'eye)"' + rim + '/><circle cx="' + (x - r * 0.42) + '" cy="' + (EY - r * 0.47) + '" r="' + r * 0.19 + '" fill="#fff" opacity=".88"/>';
    }
    var st = 'stroke="' + ink + '" stroke-width="3" fill="none" stroke-linecap="round" stroke-linejoin="round"';
    var mouths = [
      '<path d="M51.1 75.2 C55.6 80.2 64.4 80.2 68.9 75.2" ' + st + '/>',
      '<path d="M51 75 Q60 90 69 75 Z" fill="#4d1f1f" stroke="' + ink + '" stroke-width="1.8" stroke-linejoin="round"/>',
      '<ellipse cx="60" cy="78.5" rx="3.2" ry="3.8" fill="#4d1f1f"' + lip + '/>',
      '<path d="M56 78 H64" ' + st + '/>',
      '<path d="M61.6 78.8 Q63.5 79.4 66.1 77.6" ' + st + '/>',
      '<path d="M52.6 78 q1.85 -3.4 3.7 0 t3.7 0 t3.7 0 t3.7 0" stroke="' + ink + '" stroke-width="2.4" fill="none" stroke-linecap="round"/>',
      '<path d="M53 81 Q60 74 67 81" ' + st + '/>',
      '<ellipse cx="60" cy="78" rx="2.2" ry="1.7" fill="#4d1f1f"' + lip + '/>'
    ];
    var top = '';
    var wardrobe = global.MoldyWardrobe, project = wardrobe && wardrobe.svgPart;
    var newHat = wardrobe && wardrobe.get('hat', look.hat);
    var covered = look.hat === 'hardhat' || look.hat === 'beret' || look.hat === 'crown' || (newHat && newHat.options.coversTop !== false);
    if (look.top === 'sprout' && !covered) {
      top = '<path d="M59.8 47 C60.0 44.3 60.7 40.7 62.2 37.5 L64.2 38.2 C62.9 41.6 62.3 45.0 62.3 47.2Z" fill="url(#' + id + 'stalk)"/>' +
        '<path d="M62.7 39.2 C56.6 40.3 48.5 37.3 48.6 31.5 C48.7 27.8 54.6 28.0 57.9 30.8 C60.2 32.6 62.0 36.0 62.7 39.2Z" fill="url(#' + id + 'bladeL)"/>' +
        '<path d="M62.3 39.1 C64.0 33.7 69.2 27.9 75.1 28.2 C82.2 28.3 79.8 35.0 74.4 38.1 C70.3 40.4 65.3 40.5 62.3 39.1Z" fill="url(#' + id + 'bladeR)"/>' +
        '<path d="M62.3 39.1 Q69.4 32.8 77.3 30.8 Q77.0 36.3 71.6 38.6 Q66.6 40.3 62.3 39.1Z" fill="url(#' + id + 'bladeLip)"/>';
    }
    else if (look.top === 'flower' && !covered) {
      var corolla = '';
      [2, 73, 146, 216, 288].forEach(function (degrees) {
        corolla += '<g transform="rotate(' + degrees + ' 63 35.7)"><path d="M63 35.4 C60.4 34.0 58.0 31.9 58.6 28.4 C59.0 25.7 61.1 23.9 63.9 24.4 C67.5 24.8 68.0 28.4 66.6 31.3 Q65.3 34.2 63 35.4Z" fill="url(#' + id + 'petal)"/><path d="M62.8 33.9 Q61.2 31.6 61.0 29.2 Q61.7 31.0 63.7 33.2Z" fill="#d78398" opacity=".24"/></g>';
      });
      top = '<path d="M62.2 47.8 Q62.2 43.6 63 37" stroke="#709b3e" stroke-width="1.8" fill="none"/><path d="M46.8 44 C50 40.1 58.7 41.6 63 45.6 C58 47.6 50.2 47.7 46.8 44Z M79.2 44.3 C76.7 40.5 68.3 41.6 63 45.6 C68.5 47.3 76.2 47 79.2 44.3Z" fill="url(#' + id + 'leaf)"/>' + corolla + '<circle cx="63" cy="35.7" r="3.8" fill="url(#' + id + 'pollen)"/>';
    }
    else if (look.top === 'antenna' && !covered) top = '<path d="M59.4 47.6 L58.6 37.3" stroke="#7c9392" stroke-width="1.7" stroke-linecap="round"/><ellipse cx="59.4" cy="46.3" rx="2.1" ry=".9" fill="#9ba8a8"/><circle cx="58.4" cy="34" r="4" fill="url(#' + id + 'orb)"/>';
    if (top) top = '<g data-moldy-part="top">' + top + '</g>';
    // 요리사 모자일 때 머리 위 장식은 3D와 같이 머리 왼쪽으로 옮겨 기울이고 조금 작게 단다
    if (top && look.hat === 'chef') top = '<g transform="translate(46 49.8) rotate(-17.2) scale(.8) translate(-60.9 -47.7)">' + top + '</g>';
    // 소품(3D 셰이더와 같은 자리·색). 흰 소품은 선 대신 아래로 살짝 비친 그늘로 모양을 낸다
    var shade = function (inner) { return '<g transform="translate(0 1.4)" fill="#d6d1c6" opacity=".9">' + inner.replace(/fill="[^"]*"/g, '') + '</g>' + inner; };
    var shine = function (cx, cy, rx, ry, a) { return '<ellipse cx="' + cx + '" cy="' + cy + '" rx="' + rx + '" ry="' + ry + '" transform="rotate(' + (a || 0) + ' ' + cx + ' ' + cy + ')" fill="#fff" opacity=".32"/>'; };
    var hat = '', face = '', neck = '', held = '', hand = look.hand !== 'none';
    if (look.hat === 'headphones') {
      var pad = '<g transform="rotate(12 26 65)"><rect x="19.4" y="55.2" width="9" height="20.5" rx="4.4" fill="#e7e1da"/><rect x="24" y="55.4" width="9.2" height="20" rx="4.5" fill="' + paint('pad') + '"/></g>';
      hat = '<path d="M24 66 C26 36 94 36 96 66" stroke="#cdc5ba" stroke-width="5.3" fill="none"/><path d="M24 65 C27 35.8 93 35.8 96 65" stroke="#fbf5ec" stroke-width="3.4" fill="none"/>' + pad + '<g transform="translate(120 0) scale(-1 1)">' + pad + '</g>';
    }
    else if (look.hat === 'hardhat') hat = '<g transform="translate(60 53.1)"><path d="M-24.7 0 A24.7 26.2 0 0 1 24.7 0 Z" fill="' + paint('amber') + '"/><path d="M-3 0 V-24.6 Q0 -27.4 3 -24.6 V0Z M10.6 0 V-21 Q12.6 -23.2 14.6 -20.2 V0Z M-14.6 0 V-20.2 Q-12.6 -23.2 -10.6 -21 V0Z" fill="#ffd862"/><path d="M-29.2 1.4C-23.8 -2.5 23.8 -2.5 29.2 1.4Q30.1 2.2 29.6 3.6Q29.1 4.9 27.7 4.5C16.8 1.8 -16.8 1.8 -27.7 4.5Q-29.3 5 -29.7 3.5Q-30.1 2.2 -29.2 1.4Z" fill="#efb42f"/>' + shine(-11, -15, 7, 4.2, -30) + '</g>';
    else if (look.hat === 'beret') hat = '<g transform="translate(67.4 45.9) rotate(14)"><path d="M0 -7.6 L1.4 -12.6" stroke="#af4249" stroke-width="3.3" stroke-linecap="round"/><path d="M-24 1 C-24 -6 -13 -10.1 -1 -10.1 C13 -10.5 22 -7.8 24.4 -.5 C26.6 5.8 20 8.6 9 8.9 C-.2 8.9 -11 7.9 -18.3 6.3 C-22.1 5.6 -24.4 4.3 -24 1Z" fill="' + paint('felt') + '"/><path d="M-20.5 5.8 Q1.3 10.5 20 7.4" fill="none" stroke="#943b47" stroke-opacity=".40" stroke-width="1.15" stroke-linecap="round"/></g>';
    else if (look.hat === 'crown') {
      var bead = function (x, y, r) { return '<circle cx="' + x + '" cy="' + y + '" r="' + r + '" fill="' + paint('goldBead') + '"/>'; };
      hat = '<g transform="translate(60 45.9)">' +
        '<path d="M-13 -8.1 Q-9.5 -7.4 -8.0 -11 Q-5 -5.2 0 -10 Q5 -5.4 8.2 -11 Q10 -7.2 13 -8 L12 .5 L-12 .5Z" fill="#aa7331"/>' +
        bead(-8, -11.5, 1.8) + bead(8.2, -11.5, 1.8) +
        '<path d="M-12.3 1 L-14.5 -12 Q-10.5 -7.4 -7.9 -7.8 Q-5.1 -8.1 0 -16.2 Q4.6 -8.5 7.5 -8.1 Q11.1 -7.7 14.5 -12 L12.4 1 Q0 3.2 -12.3 1Z" fill="' + paint('goldWall') + '" stroke="#a46a22" stroke-width=".25" stroke-linejoin="round"/>' +
        '<path d="M-14.1 -12 Q-8 -2.2 -.2 -15.9 Q7 -2.6 14.3 -12" fill="none" stroke="#ffebaa" stroke-width=".56"/>' +
        '<path d="M-12.4 -.6 Q-.3 .7 12.5 -.6 Q13.6 .1 12.9 1.6 Q.6 3.1 -12.9 1.7 Q-13.6 .4 -12.4 -.6Z" fill="' + paint('goldBand') + '"/>' +
        bead(-14.5, -12.6, 2.18) + bead(14.5, -12.6, 2.18) + bead(0, -16.8, 2.37) +
        '<path d="M0 -9.7 L3 -7.9 L3 -4 L0 -2.1 L-3 -4 L-3 -7.9Z" fill="#9d2630" stroke="#d3a34d" stroke-width=".5"/><path d="M0 -9.4 L2.8 -7.8 L1.47 -6.8 L-.2 -7.6Z" fill="#ed6273"/><path d="M-2.8 -7.8 L0 -9.4 L-.2 -7.6 L-1.6 -6.5Z" fill="#fff1de"/><path d="M2.8 -7.8 V-4.1 L1.4 -4.8 L1.47 -6.8Z" fill="#b11132"/><path d="M-2.9 -4 L0 -2.3 L2.8 -4.1 L1.4 -4.8 L-1.3 -5Z" fill="#e83b51"/><path d="M-.2 -7.6 L1.47 -6.8 L1.4 -4.8 L-.4 -4.2 L-1.6 -5.2 L-1.6 -6.5Z" fill="#ad142f"/></g>';
    }
    else if (look.hat === 'chef') hat = '<g transform="translate(67.3 45.6) rotate(6)"><path d="M-12 -3 C-16 -4.5 -19.8 -9.4 -18.8 -14.1 C-18 -19.6 -11.8 -22.4 -6.1 -20.1 C-2.4 -24 6.5 -23.2 10.4 -18.1 C15.1 -19.3 20.3 -15.1 20.1 -9.6 C20.1 -4.4 15.7 -.3 12.3 .3Z" fill="' + paint('chefCloth') + '"/><g fill="none" stroke="#ccbfb0" stroke-width="1.25" opacity=".48" stroke-linecap="round"><path d="M-11.3 -4.9 Q-15 -8.4 -14.4 -12 M-5.8 -4.7 Q-8.8 -8.1 -7.5 -12 M6.4 -4.4 Q9.1 -7.4 9.2 -10.9 M11.6 -3.9 Q15.2 -6.1 15.4 -9.2"/></g><path d="M-13.5 -5.8 Q0 -6.9 13.4 -5.8 L13.1 4.6 Q.2 6.2 -13.2 4.6Z" fill="' + paint('chefCloth') + '"/><path d="M-12.5 -5.2 Q0 -6.3 12.4 -5.3" fill="none" stroke="#bfb1a3" stroke-opacity=".48" stroke-width="1"/></g>';
    var temples = '<path d="M40.7 65.8 Q35.1 65.7 29.5 67.5 M79.3 65.8 Q84.9 65.7 90.5 67.5" fill="none" stroke="#322e32" stroke-width="1.3" stroke-linecap="round"/>';
    if (look.face === 'glasses') {
      face = temples + '<g stroke="#312d32" stroke-width="1.4" fill="#e3f6ff" fill-opacity=".07"><ellipse cx="49" cy="66.4" rx="8.25" ry="7.9"/><ellipse cx="71" cy="66.4" rx="8.25" ry="7.9"/></g><path d="M56.7 65.9 Q60 63.4 63.3 65.9" stroke="#312d32" stroke-width="1.4" fill="none" stroke-linecap="round"/>';
    } else if (look.face === 'sunglasses') {
      var lens = '<path d="M39.7 62.3 C40.1 60.9 43.8 61.1 48.8 61.5 Q57.2 61.7 57.8 63.6 L57.4 66.2 Q56.9 72.1 53.6 73 Q49.5 74.4 44 73.2 Q40.3 72.4 39.8 67.9 Q38.9 64.1 39.7 62.3Z" fill="' + paint('smokeLens') + '" stroke="#342d35" stroke-width="1.85" stroke-linejoin="round"/><ellipse cx="41.2" cy="62.9" rx=".72" ry=".37" fill="#ddc49c"/>';
      face = temples + '<path d="M56.5 64.8 Q60 62.5 63.5 64.8" fill="none" stroke="#342d35" stroke-width="1.8" stroke-linecap="round"/>' + lens + '<g transform="translate(120 0) scale(-1 1)">' + lens + '</g>';
    }
    if (look.neck === 'bowtie') {
      var wing = 'M58.3 90.6 C55.9 88.9 51.5 84 48.4 85.9 C46.6 87.2 47.2 91.2 47.2 92.5 C47.2 94.5 46.6 98.2 49 99 C51.7 99.9 56.3 96.5 58.4 94.1 Z';
      var loop = '<path d="' + wing + '" fill="' + paint('rose') + '"/><path d="M58.2 92.1 Q53.8 89.2 50.9 90.3 Q54.2 90.2 57.9 94" fill="#a43745" opacity=".38"/>' + shine(50.1, 87.4, 1.9, .8, -21);
      neck = '<g transform="translate(60 92.5) scale(1.055) translate(-60 -92.5)">' + loop + '<g transform="translate(120 0) scale(-1 1)">' + loop + '</g><rect x="56.8" y="88.7" width="6.6" height="7.7" rx="2.8" fill="' + paint('rose') + '"/></g>';
    } else if (look.neck === 'scarf') {
      var wrap = 'M24.6 80.8 Q58.5 92.1 95.1 78.9 Q96.4 86 94.7 92.7 Q57.8 104.5 24.3 94.2 Q23.3 87.9 24.6 80.8Z';
      var tassels = '';
      for (var j = 0; j < 6; j++) tassels += '<path d="M' + (70.2 + j * 2.45) + ' 104.7 l.35 ' + (4.6 + .65 * Math.sin(j)) + '" stroke="#e5d7bf" stroke-width="1.85" stroke-linecap="round"/>';
      neck = '<g transform="rotate(-5 79 97)">' + tassels + '<rect x="69.3" y="90.6" width="14.3" height="15.3" rx="1.4" fill="#e6d8c0"/><rect x="69.3" y="90.6" width="14.3" height="15.3" rx="1.4" fill="' + paint('stitch') + '"/></g><path d="' + wrap + '" fill="' + paint('knit') + '"/><path d="' + wrap + '" fill="' + paint('stitch') + '"/>';
    }
    // 물건을 들면 오른손이 둥근 손으로 몸 앞에 온다
    var grip = '<ellipse cx="91.1" cy="92.2" rx="7.2" ry="8" fill="url(#' + id + 'limb)" opacity=".92"/>' + shine(89.6, 88.6, 2.5, 2, -23);
    if (look.hand === 'mug') {
      // 김의 끝은 옅게 사라지고, 잔의 안쪽과 손잡이는 손바닥 뒤에 겹친다.
      held = flatSteam(paint('steam'), paint('steamSoft')) +
        '<path d="M83.7 85.9 C92 81.6 94.2 90.1 90.5 94.6 Q88.6 97 83.6 96.3" fill="none" stroke="#baae97" stroke-width="3.6"/><path d="M84 85.3 C91.5 82 93.2 88.4 91.4 92.2" fill="none" stroke="#f6edde" stroke-width="3.1" stroke-linecap="round"/>' +
        '<path d="M62.7 82 C62.1 86.1 61.8 94.5 62.3 99.5 Q62.6 102.7 65.9 103.7 Q72.3 105.5 80.8 104.3 Q84.8 103.8 85.3 100.1 Q86.3 90.7 86.2 83.4Z" fill="' + paint('ivory') + '"/><path d="M62.8 98.2 Q62.9 102.4 66.6 103.3 Q73.4 105.3 82.1 103" fill="none" stroke="#d0bea8" stroke-width=".5"/>' +
        '<g transform="rotate(4 74.5 82.9)"><ellipse cx="74.5" cy="82.9" rx="11.8" ry="3.55" fill="#fdf7eb"/><ellipse cx="74.7" cy="82.9" rx="9.65" ry="2.43" fill="#bfab8d"/><path d="M65.3 83.15 Q66.5 81.6 73 81.65 Q80.7 81.4 84 83.4 Q82 85.1 75.2 85.2 Q67.9 85.3 65.3 83.15Z" fill="' + paint('coffee') + '"/><path d="M68.6 82.7 Q72.5 81.75 78.5 82.2" stroke="#be9162" stroke-width=".42" opacity=".68" fill="none"/><path d="M63.2 83 Q63.1 80.6 69.8 80.1" stroke="#fffdf8" stroke-width=".58" fill="none"/></g>' + grip;
    }
    else if (look.hand === 'pencil') held = '<g transform="translate(89.0 86.1) rotate(20.3) scale(1 .92)"><path d="M-3.45 -14.8 L0 -22.5 L3.45 -14.8 L3.45 16 H-3.45Z" fill="#e8bd88"/><path d="M-1.04 -20.2 L0 -22.6 L1.04 -20.2 Q.34 -19.6 -1.04 -20.2Z" fill="#454447"/><path d="M-3.45 -15 Q-2.3 -15.6 -1.25 -16.3 Q.35 -16.2 1.15 -17.1 Q2.1 -16.4 3.45 -15.6 V16 H-3.45Z" fill="#edb036"/><path d="M-1.25 -16.3 Q.35 -16.2 1.15 -17.1 V16 H-1.25Z" fill="#ffd968"/><rect x="-3.55" y="15.2" width="7.1" height="3.8" rx=".65" fill="#aaa59f"/><path d="M-3.45 15.8 H3.45 M-3.45 18.15 H3.45" fill="none" stroke="#e6e2d8" stroke-width=".65"/><rect x="-3.45" y="19" width="6.9" height="3.6" rx="1.45" fill="#e98d7c"/></g>' + grip;
    else if (look.hand === 'wrench') held = '<g transform="translate(88.6 92.5) rotate(28.6)" fill="' + paint('steel') + '"><rect x="-2.4" y="-15.2" width="4.8" height="30.4" rx="2.4"/><path d="M-2.6 -26.9 A7.3 7.3 0 1 0 2.6 -26.9 L2.6 -21.2 L-2.6 -21.2 Z"/><path fill-rule="evenodd" d="M-4.6 19 a4.6 4.6 0 1 0 9.2 0 a4.6 4.6 0 1 0 -9.2 0 M-2.1 19 a2.1 2.1 0 1 0 4.2 0 a2.1 2.1 0 1 0 -4.2 0"/>' + shine(-0.8, -6, 0.9, 8) + '</g>' + grip;
    else if (look.hand === 'laptop') held = '<path d="M63.5 95.4 L76 94.3 L92 95.4 L88.2 98 L64.5 97 Z" fill="#9d9693"/><path d="M74 95.3 L78.1 78.4 Q78.4 77.1 80 77.1 L100.7 77.1 Q102.1 77.1 101.7 78.8 L98 94.7 Q97.6 96.2 96.3 96.2 L75 96.6 Z" fill="' + paint('shell') + '"/><ellipse cx="88.4" cy="85.8" rx="1.8" ry="1.6" fill="#ded6cf"/>' + grip;
    var projectedTop = '';
    if (project) {
      if (!covered) projectedTop = project('top', look);
      hat = project('hat', look) || hat;
      face = project('face', look) || face;
      neck = project('neck', look) || neck;
      var handPiece = project('hand', look);
      if (handPiece) held = grip + handPiece;
    }
    if (face) face = '<g data-moldy-part="face-gear">' + face + '</g>';
    if (hat) hat = '<g data-moldy-part="hat-gear">' + hat + '</g>';
    var body = 'M60 46 C76.3 45.6 88.9 57.4 92.1 72.9 C94.2 82.8 95.5 94.1 97.4 104.8 C99.6 117.7 84.5 120.2 60 120.2 C34.5 120.2 20.7 117.1 22.9 103.9 C24.6 93.4 26.5 81.8 28.7 72.3 C32.4 56.8 45 46.4 60 46Z';
    function paint(name) { return 'url(#' + id + name + ')'; }
    function stop(at, color, opacity) {
      return '<stop offset="' + at + '" stop-color="' + color + '" stop-opacity="' + opacity + '"/>';
    }
    function gradient(type, name, coords, stops) {
      return '<' + type + 'Gradient id="' + id + name + '" ' + coords + '>' + stops + '</' + type + 'Gradient>';
    }
    var radial = 'radial', white = '#fff';
    // 팔레트 값은 밝은 원화 배경 위에서 보이는 색. 알파 합성 때 한 번 더 희어지지 않도록 안료색을 역산한다.
    var paper = [.99, .97, .94], alpha = .85;
    var basePigment = 'rgb(' + rgb.map(function (v, i) { return Math.max(0, Math.round((v - paper[i] * (1 - alpha)) / alpha * 255)); }).join(',') + ')';
    var defs = gradient(radial, 'fill', 'cx="47%" cy="46%" r="62%"', stop(0, basePigment, alpha) + stop('.64', basePigment, alpha) + stop('.86', tone(.06, .87), .86) + stop('.96', tone(.18, .88), .83) + stop(1, tone(.40, .95), .72)) +
      gradient(radial, 'limb', 'cx="34%" cy="26%" r="78%"', stop(0, tone(.65, 1), .94) + stop('.43', tone(.22, 1), .87) + stop('.90', tone(.05, .89), .76) + stop(1, tone(.29, .93), .82)) +
      gradient(radial, 'foot', 'gradientUnits="userSpaceOnUse" cx="60" cy="47" r="74" gradientTransform="translate(60 47) scale(1.8 1) translate(-60 -47)"', stop(0, white, 0) + stop('.75', white, 0) + stop('.81', white, .22) + stop('.855', tone(0, .75), .33) + stop('.91', c, .26) + stop('.965', white, .33) + stop(1, tone(0, .75), .26)) +
      gradient(radial, 'light', '', stop(0, white, .87) + stop('.67', white, .72) + stop('.88', white, .4) + stop(1, white, 0)) +
      gradient(radial, 'eye', 'cx="29%" cy="23%" r="84%"', stop(0, '#737575', 1) + stop('.39', '#292928', 1) + stop('.77', '#111212', 1) + stop(1, '#161514', 1)) +
      gradient(radial, 'petal', 'cx="35%" cy="24%" r="84%"', stop(0, '#ffd8e2', 1) + stop('.62', '#f4a4be', 1) + stop(1, '#d87e99', 1)) +
      gradient(radial, 'pollen', 'cx="34%" cy="25%" r="80%"', stop(0, '#ffe777', 1) + stop(1, '#e6ab23', 1)) +
      gradient(radial, 'orb', 'cx="31%" cy="26%" r="79%"', stop(0, white, .96) + stop('.34', tone(.46, 1), .95) + stop('.84', tone(.02, .76), 1) + stop(1, tone(.22, .88), .85)) +
      (look.top === 'sprout' && !covered ? gradient('linear', 'stalk', 'x2="100%" y2="20%"', stop(0, '#98cb50', 1) + stop('.47', '#86ba42', 1) + stop(1, '#557e25', 1)) +
        gradient(radial, 'bladeL', 'cx="31%" cy="25%" r="91%"', stop(0, '#afda65', 1) + stop('.43', '#97c84e', 1) + stop('.76', '#82b43a', 1) + stop(1, '#4f7924', 1)) +
        gradient(radial, 'bladeR', 'cx="58%" cy="17%" r="92%"', stop(0, '#abd65a', 1) + stop('.48', '#95c148', 1) + stop('.82', '#629426', 1) + stop(1, '#507d20', 1)) +
        gradient(radial, 'bladeLip', 'cx="41%" cy="43%" r="77%"', stop(0, '#b1dc66', 1) + stop('.58', '#92c348', .94) + stop(1, '#74a530', .25)) : '') +
      gradient(radial, 'leaf', 'cx="27%" cy="20%" r="89%"', stop(0, '#a8dc61', 1) + stop('.55', '#89c844', 1) + stop(1, '#548d2e', 1)) +
      (look.face === 'sunglasses' ? gradient('linear', 'smokeLens', 'x1="2%" y1="0%" x2="84%" y2="100%"', stop(0, '#789097', .84) + stop('.20', '#485862', .86) + stop('.37', '#596c75', .84) + stop('.53', '#3d414f', .87) + stop('1', '#30303e', .82)) : '') +
      (look.hat === 'beret' ? gradient(radial, 'felt', 'cx="32%" cy="31%" r="78%"', stop(0, '#e28585', 1) + stop('.40', '#d4686b', 1) + stop('.78', '#ba4c53', 1) + stop(1, '#943d46', 1)) : '') +
      (look.hat === 'chef' ? gradient(radial, 'chefCloth', 'cx="37%" cy="22%" r="88%"', stop(0, '#fffdf7', 1) + stop('.67', '#f5f0e6', 1) + stop(1, '#dfd8cd', 1)) : '') +
      (look.hat === 'headphones' ? gradient(radial, 'pad', 'cx="30%" cy="25%" r="86%"', stop(0, '#dbc7f5', 1) + stop('.58', '#b599d5', 1) + stop(1, '#886da7', 1)) : '') +
      (look.hat === 'hardhat' ? gradient(radial, 'amber', 'cx="27%" cy="19%" r="89%"', stop(0, '#ffea8b', 1) + stop('.50', '#f8c449', 1) + stop(1, '#d59824', 1)) : '') +
      (look.hat === 'crown' ? gradient('linear', 'goldWall', 'x2="100%" y2="9%"', stop(0, '#9e6b29', 1) + stop('.18', '#f3c770', 1) + stop('.31', '#ffe499', 1) + stop('.57', '#c08c39', 1) + stop('.78', '#f0c778', 1) + stop('1', '#a37632', 1)) +
        gradient('linear', 'goldBand', 'x2="0%" y2="100%"', stop(0, '#bb883c', 1) + stop('.33', '#ffecb0', 1) + stop('.60', '#edc26e', 1) + stop(1, '#966522', 1)) +
        gradient(radial, 'goldBead', 'cx="32%" cy="24%" r="79%"', stop(0, '#fffce0', 1) + stop('.21', '#fff0bd', 1) + stop('.52', '#eac37c', 1) + stop('.77', '#bd883a', 1) + stop(1, '#976327', 1)) : '') +
      (look.hand === 'mug' ? gradient('linear', 'ivory', 'x1="0%" y1="32%" x2="95%" y2="68%"', stop(0, '#f9eee0', 1) + stop('.28', '#f6ecdc', 1) + stop('.67', '#ebddc8', 1) + stop(1, '#cdbca5', 1)) +
        gradient('linear', 'coffee', 'x2="0%" y2="100%"', stop(0, '#845539', 1) + stop('.46', '#6c432b', 1) + stop(1, '#3c271e', 1)) +
        gradient('linear', 'steam', 'x2="0%" y2="100%"', stop(0, '#fffcf6', .02) + stop('.25', '#fffdf5', .72) + stop('.62', '#fffdf5', .95) + stop(1, '#fffaf0', .12)) +
        '<filter id="' + id + 'steamSoft" x="-40%" y="-25%" width="180%" height="150%"><feGaussianBlur stdDeviation=".36"/></filter>' : '') +
      (look.hat === 'beret' || look.neck === 'bowtie' ? gradient(radial, 'rose', 'cx="28%" cy="18%" r="100%"', stop(0, '#f47b7a', 1) + stop('.52', '#d95356', 1) + stop(1, '#a33740', 1)) : '') +
      (look.hand === 'wrench' ? gradient('linear', 'steel', 'x2="100%" y2="12%"', stop(0, '#85868b', 1) + stop('.42', '#d2d0d1', 1) + stop(1, '#88888b', 1)) : '') +
      (look.hand === 'laptop' ? gradient('linear', 'shell', 'x2="82%" y2="100%"', stop(0, '#d7d1cb', 1) + stop(1, '#a8a2a4', 1)) : '') +
      (look.neck === 'scarf' ? gradient('linear', 'knit', 'x2="5%" y2="100%"', stop(0, '#fff9e9', 1) + stop('.44', '#ede1cd', 1) + stop('.60', '#f6ecdc', 1) + stop(1, '#d8c8b3', 1)) +
        '<pattern id="' + id + 'stitch" patternUnits="userSpaceOnUse" width="4.4" height="3.3" patternTransform="rotate(-4)"><path d="M-.3 2.5 Q.65 2.8 2.5 .9 M2.1 4.1 Q3.3 4.1 4.7 2.3" fill="none" stroke="#c6b292" stroke-width="1.2" opacity=".50" stroke-linecap="round"/><path d="M-.3 1.9 Q.65 2.2 2.45 .45 M2.1 3.6 Q3.3 3.7 4.75 1.8" fill="none" stroke="#fff9e9" stroke-width="1.15" opacity=".78" stroke-linecap="round"/></pattern>' : '') +
      gradient(radial, 'shadow', '', stop(0, '#695741', .29) + stop('.63', '#75634c', .17) + stop(1, '#75634c', 0));
    function gloss(x, y, rx, ry, angle, opacity) {
      return '<ellipse cx="' + x + '" cy="' + y + '" rx="' + rx + '" ry="' + ry + '" transform="rotate(' + angle + ' ' + x + ' ' + y + ')" fill="' + paint('light') + '" opacity="' + opacity + '"/>';
    }
    var leftArm = '<path d="M26.4 83.1 C25.5 82.9 18.8 76.3 14.9 69.8 C10.4 62.8 7.3 54.7 9.9 50.7 C11.9 47.1 17.2 47 20 50 C21.5 51.6 21.5 53.7 21.5 55 C23.2 51.5 26.1 51.9 26.9 54.2 C27.6 56.7 24.8 60.5 26.8 64.2 C28 66.6 29.6 66.6 30.4 67.4Z" fill="' + paint('limb') + '"/>' + gloss(13.9, 51.9, 3.1, 1.8, -26, .81);
    var looseArm = '<path d="M92.7 75.7 C96.2 78.6 104.5 86.1 106.9 95.4 C109.1 103 106.3 107.5 101.6 107.2 C95.6 107 95.4 96.3 94.9 93.3Z" fill="' + paint('limb') + '"/>' + gloss(102.1, 100.8, 2.8, 4, -19, .24);
    var eyebrows = e[3] ? '<path d="' + (e[3] > 0 ? 'M45.7 60.9 l6.4 2.2 M67.9 63.1 l6.4 -2.2' : 'M45.7 63 l6.4 -2.2 M67.9 60.8 l6.4 2.2') + '" stroke="' + ink + '" stroke-width="1.6" stroke-linecap="round" fill="none"/>' : '';
    if (expr === 'think') eyebrows = '<path d="M46 60.2 Q49.1 57.3 52.1 60.1" stroke="' + ink + '" stroke-width="1.8" stroke-linecap="round" fill="none"/>';
    var newFace = wardrobe && wardrobe.get('face', look.face);
    if (eyebrows && (look.face === 'glasses' || (newFace && newFace.options.framesEyes))) eyebrows = '<g transform="translate(0 -5)">' + eyebrows + '</g>';
    var sweat = e[5] ? '<path d="M78.8 70 q-5.4 6.8 -1 7.2 q4.4 0 1 -7.2Z" fill="#82d0e1" stroke="#548b96" stroke-width=".55"/>' : '';
    var restPose = expr === 'sleep';
    return '<svg viewBox="0 0 120 132" width="100%" height="100%" aria-hidden="true"><defs>' + defs + '</defs>' +
      '<ellipse cx="60" cy="118.9" rx="47" ry="5.5" fill="' + paint('shadow') + '"/>' + (look.hat === 'headphones' ? '' : top) +
      '<g data-moldy-part="arm-left">' + (restPose ? '<g transform="translate(120 0) scale(-1 1)">' + looseArm + '</g>' : leftArm) + '</g>' +
      (!hand ? '<g data-moldy-part="arm-right">' + looseArm + '</g>' : '') +
      '<g data-moldy-part="body"><path d="' + body + '" fill="' + paint('fill') + '"/><path d="' + body + '" fill="' + paint('foot') + '"/>' +
      gloss(47.3, 61.7, 8.8, 5.1, -34, .91) + gloss(38.8, 53.5, 6.2, 1.5, -39, .42) + gloss(82.1, 108.9, 4.7, 2.2, -13, .43) + '</g>' +
      '<g data-moldy-part="face">' + eyebrows + '<g data-moldy-eye="left">' + eyeAt(49.7, e[0]) + '</g><g data-moldy-eye="right">' + eyeAt(70.3, e[1]) + '</g>' + '<g data-moldy-part="mouth">' + mouths[speaking ? 1 : e[4]] + '</g>' + sweat + '</g>' + face + (look.hat === 'headphones' ? '' : projectedTop) + hat + (look.hat === 'headphones' ? top + projectedTop : '') + neck +
      (hand ? '<g data-moldy-part="arm-right">' + held + '</g>' : '') + '</svg>';
  };

  // 작은 그림이 여러 장 필요할 때(옷장·자라는 길): 숨은 캔버스 하나로 차례로 그려 PNG 주소로 돌려준다.
  // list: [{ look, expr, dim, young }], px: 한 변(CSS px). WebGL이 없으면 null을 채운다.
  Moldy.snapshot = function (list, px) {
    var c = document.createElement('canvas');
    c.style.cssText = 'position:fixed;left:-9999px;top:0;width:' + px + 'px;height:' + px + 'px;pointer-events:none';
    document.body.appendChild(c);
    var m = new Moldy(c, { follow: false, offscreen: true }), out = [];
    if (!m.gl) { if (m.fallbackEl) m.fallbackEl.remove(); else c.remove(); return list.map(function () { return null; }); }
    for (var i = 0; i < list.length; i++) {
      var it = list[i], e = EXPRS[it.expr] || EXPRS.neutral, col = hexToRgb((it.look && it.look.tint) || DEFAULT_LOOK.tint), s = m.s;
      m.look = Object.assign({}, DEFAULT_LOOK, it.look || {}); m.expr = EXPRS[it.expr] ? it.expr : 'neutral'; m.dim = it.dim ? 1 : 0;
      m.young = !!it.young; m.officeYouth = m.young ? 1 : 0;
      m.wEL = oneHot(5, e[0]); m.wER = oneHot(5, e[1]); m.wM = oneHot(8, e[4]); m.eyeS = e[2]; m.brow = e[3]; m.sweat = e[5];
      m.blink = 0; m.blinkAt = 0; m.nextBlink = 99; m.motion = it.expr === 'sleep' ? 'sleep' : 'breathe';
      s.r.x = s.r.t = col[0]; s.g.x = s.g.t = col[1]; s.b.x = s.b.t = col[2];
      s.hold.x = s.hold.t = m.look.hand !== 'none' ? 1 : 0; s.armL.x = m.motion === 'sleep' ? 0 : 1; s.armR.x = 0;
      ['r', 'g', 'b', 'hold', 'armL', 'armR', 'gx', 'gy', 'squash', 'tilt', 'hop'].forEach(function (k) { s[k].v = 0; });
      m.t0 = performance.now(); m.last = m.t0; m._frame(m.t0);
      try { out.push(c.toDataURL('image/png')); } catch (err) { out.push(null); }
    }
    m.destroy(); c.remove(); return out;
  };

  // When a mitten goes up or forward, its root rolls a little way along the
  // jelly flank. Both renderers leave the end of the mitten on its tool.
  Moldy.roomShoulder = function (out, side, palm, raise) {
    var restY = side < 0 ? .20 + .08*raise : .17 + .03*raise;
    var lift = Math.min(.20, Math.max(0,(palm[1]-restY)*.39));
    var depth = .10 + Math.max(-.10,Math.min(.32,(palm[2]-.16)*.41));
    var radius = .72-.22*lift;
    out[0]=side*Math.sqrt(radius*radius-depth*depth);
    out[1]=restY+lift;
    out[2]=depth;
    return out;
  };
  Moldy.EXPRS = Object.keys(EXPRS);
  Moldy.STATES = Object.keys(STATES);
  Moldy.GESTURES = GESTURES;
  Moldy.OPTIONS = { top: Object.keys(TOPS), hat: Object.keys(HATS), face: Object.keys(FACES), neck: Object.keys(NECKS), hand: Object.keys(HANDS) };
  Moldy.DEFAULT_LOOK = DEFAULT_LOOK;
  Moldy.instances = instances;
  global.Moldy = Moldy;
})(window);

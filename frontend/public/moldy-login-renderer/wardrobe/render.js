/* Draw the wardrobe meshes in Moldy's own WebGL context. Distances, the camera,
   the bending body and the rigid wrist are shared with the raymarched character. */
(function (global) {
  'use strict';

  const slots = ['top', 'hat', 'face', 'neck', 'hand'];
  // A small orthographic depth map shared by all equipped solid accessories.
  // The +Z surface facing the key light has the smallest stored depth.
  const shadowProjection = `
  vec4 gearLightClip(vec3 p) {
    const vec3 light = normalize(vec3(-0.55, 0.80, 0.62));
    const vec3 right = normalize(cross(vec3(0., 1., 0.), light));
    const vec3 up = cross(light, right);
    vec3 q = p - vec3(0., 0.40, 0.);
    return vec4(dot(q, right) / 1.66, dot(q, up) / 1.66, -dot(q, light) / 2., 1.);
  }
  `;
  const shadowReceiver = shadowProjection + `
  uniform sampler2D uGearShadow;
  uniform bool uGearShadowOn;
  float gearContactTap(vec2 uv, float receiverDepth, float bias) {
    float gap = (receiverDepth - texture(uGearShadow, uv).r) * 4.;
    return smoothstep(bias, bias + 0.025, gap) * (1. - smoothstep(0.14, 0.47, gap));
  }
  float gearVisibility(vec3 p, vec3 n) {
    if (!uGearShadowOn) return 1.;
    vec3 q = gearLightClip(p).xyz * 0.5 + 0.5;
    if (any(lessThan(q, vec3(0.01))) || any(greaterThan(q, vec3(0.99)))) return 1.;
    float nl = max(0., dot(n, normalize(vec3(-0.55, 0.80, 0.62))));
    float bias = mix(0.023, 0.008, nl);
    const float d = 1.45 / 256.;
    float shade = 0.30 * gearContactTap(q.xy, q.z, bias);
    shade += 0.175 * gearContactTap(q.xy + vec2(0.84, 0.54) * d, q.z, bias);
    shade += 0.175 * gearContactTap(q.xy + vec2(-0.54, 0.84) * d, q.z, bias);
    shade += 0.175 * gearContactTap(q.xy + vec2(-0.84, -0.54) * d, q.z, bias);
    shade += 0.175 * gearContactTap(q.xy + vec2(0.54, -0.84) * d, q.z, bias);
    return 1. - shade * mix(0.09, 0.22, nl);
  }
  // The tabletop, cushion and feet write the existing light map. Read it on
  // their physical floor plane so a seat never carries the standing shadow.
  uniform vec4 uOfficeFloor; // ground height, furniture opacity, seated opacity, reserved
  uniform vec4 uOfficeFloorArea; // center and radii of the furniture footprint
  float officeFloorShadow(vec3 ro, vec3 rd, float actorShadow) {
    if (!uGearShadowOn || uOfficeFloor.y<=.001 || rd.y>=-.001) return actorShadow;
    vec3 p=ro+rd*((uOfficeFloor.x-ro.y)/rd.y);
    vec2 body=(p.xz-vec2(.09,-.07))/vec2(.94,.67);
    float base=mix(actorShadow,.21*exp(-1.75*dot(body,body)),uOfficeFloor.z);
    vec2 local=(p.xz-uOfficeFloorArea.xy)/uOfficeFloorArea.zw;
    float ambient=.13*exp(-1.6*dot(local,local));
    base+=(1.-base)*uOfficeFloor.y*ambient;
    vec3 q=gearLightClip(p).xyz*.5+.5;
    if(any(lessThan(q,vec3(.018)))||any(greaterThan(q,vec3(.982)))) return base;
    float shade=0.;
    for(int i=0;i<8;i++){
      float a=6.2831853*(float(i)+.5)/8.;
      vec2 delta=vec2(cos(a),sin(a))*mix(.005,.023,mod(float(i),2.));
      float gap=(q.z-texture(uGearShadow,q.xy+delta).r)*4.;
      // Only low parts can make a distinct imprint in the large window light.
      // The high desk slab contributes to the broad ambient footprint above.
      shade+=smoothstep(.003,.035,gap)*exp(-4.8*max(0.,gap));
    }
    return base+(1.-base)*uOfficeFloor.y*.38*shade/8.;
  }
  `;

  function createGearShadow(gl) {
    let depth = null, target = null, unavailable = false;
    function destroy() {
      if (target) gl.deleteFramebuffer(target);
      if (depth) gl.deleteTexture(depth);
      target = null;
      depth = null;
    }
    function start() {
      if (unavailable) return false;
      gl.activeTexture(gl.TEXTURE1);
      if (!target) {
        depth = gl.createTexture();
        target = gl.createFramebuffer();
        if (depth && target) {
          gl.bindTexture(gl.TEXTURE_2D, depth);
          gl.texStorage2D(gl.TEXTURE_2D, 1, gl.DEPTH_COMPONENT24, 256, 256);
          gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
          gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
          gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
          gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
          gl.bindFramebuffer(gl.FRAMEBUFFER, target);
          gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.TEXTURE_2D, depth, 0);
          gl.drawBuffers([gl.NONE]);
          gl.readBuffer(gl.NONE);
        }
        if (!depth || !target || gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) {
          destroy();
          unavailable = true;
          gl.bindFramebuffer(gl.FRAMEBUFFER, null);
          gl.bindTexture(gl.TEXTURE_2D, null);
          gl.activeTexture(gl.TEXTURE0);
          return false;
        }
      }
      // Never leave the depth attachment bound to the receiver's sampler during the writer pass.
      gl.bindTexture(gl.TEXTURE_2D, null);
      gl.activeTexture(gl.TEXTURE0);
      gl.bindFramebuffer(gl.FRAMEBUFFER, target);
      gl.viewport(0, 0, 256, 256);
      gl.enable(gl.DEPTH_TEST);
      gl.depthFunc(gl.LESS);
      gl.depthMask(true);
      gl.clearDepth(1.);
      gl.clear(gl.DEPTH_BUFFER_BIT);
      return true;
    }
    function finish() {
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      gl.activeTexture(gl.TEXTURE1);
      gl.bindTexture(gl.TEXTURE_2D, depth);
      gl.activeTexture(gl.TEXTURE0);
    }
    return {start, finish, destroy};
  }

  const vertex = `#version 300 es
precision highp float;
layout(location=0) in vec3 position;
layout(location=1) in vec3 normal;
layout(location=2) in vec3 color;
layout(location=3) in float material;
uniform highp int uSlot, uHat;
uniform bool uShadowPass;
uniform float uSquash,uTilt,uHop,uShake,uHold,uAngR,uArmR,uArmL,uGelLean,uSproutBend,uFaceCompact;
uniform vec2 uGaze;
uniform float uGlassesLift;
uniform vec4 uOfficeL, uOfficeR;
uniform float uOfficePitch, uOfficeScale, uOfficeTurn, uAngL;
uniform vec3 uOfficeArticulation; // page travel, left key travel, right key travel
uniform vec4 uObjectPose; // centre or mug base (xyz), tilt around the front axis
uniform vec4 uObjectDetail; // pressure, bead scale, book closure, ribbon insertion
uniform ivec2 uKeyIndex;
uniform vec2 uPour;
uniform vec4 uNurseryActor;
uniform vec2 uNurseryForm;
out vec3 vNormal, vWorld, vColor, vLocal;
flat out vec3 vCameraPosition, vBodyCenter;
flat out vec4 vPalmLeft, vPalmRight;
flat out int vMaterial;
const float BASE=-0.586, CAMD=16.0, ZOOM=0.0748;
mat2 rot(float a){float c=cos(a),s=sin(a);return mat2(c,-s,s,c);}

vec3 heldTip(){
  float a=mix(-1.10,1.205,uArmR)+uAngR;
  float len=mix(0.44,0.63,uArmR)*(1.-0.34*sin(3.1416*clamp(uArmR,0.,1.)));
  vec3 shoulder=vec3(mix(0.715,0.70,uArmR),mix(0.17,0.20,uArmR),0.10);
  vec3 tip=mix(shoulder+vec3(cos(a)*len,sin(a)*len,0.11),vec3(0.63,-0.09+uAngR*0.22,0.52),uHold);
  return mix(tip,uOfficeR.xyz,uOfficeR.w);
}

vec3 toWorld(vec3 p,float upper){
  p.y-=BASE; p*=vec3(inversesqrt(uSquash),uSquash,inversesqrt(uSquash));
  p.yz=rot(uGaze.y*0.13*upper)*p.yz;
  p.xz=rot(uGaze.x*0.30*mix(0.14,1.,upper)+uOfficeTurn*upper*upper)*p.xz;
  p.xy=rot(uTilt*upper)*p.xy;
  return p+vec3(uShake+uGelLean*upper,BASE+uHop,0.);
}

vec3 fixedToBody(vec3 p){
  float upper=smoothstep(0.04,1.10,(p.y-BASE)*uSquash);
  vec3 w=toWorld(p,upper);
  upper=smoothstep(0.04,1.10,w.y-uHop-BASE);
  return toWorld(p,upper);
}
// A rigid object follows the bend of its contact without inheriting body squash.
vec3 onJelly(vec3 center,vec3 p) {
  vec3 origin=fixedToBody(center);
  vec3 axis=normalize(fixedToBody(center+vec3(.02,0.,0.))-origin);
  vec3 forward=normalize(fixedToBody(center+vec3(0.,0.,.02))-origin);
  vec3 up=normalize(cross(forward,axis));
  return origin+mat3(axis,up,cross(axis,up))*p;
}
__BOOKMARK__
vec3 poseAccessory(vec3 p){
  if(uSlot>=6){
    vec3 right=heldTip();
    vec3 grip=fixedToBody(right);
    if(uSlot==17 || uSlot==18){
      if(uSlot==17){
        // Remove the little resting cant baked into the wearable wax envelope.
        p-=vec3(-.122,.107,.282);
        p.xy=rot(.14)*p.xy; p.xz=rot(.16)*p.xz; p.yz=rot(-.07)*p.yz;
        p*=1.48;
      }else{
        float press=uObjectDetail.x;
        p*=vec3(1.34*(1.-.10*press),1.34*(1.+.05*press),1.34*(1.+.07*press));
      }
      p.xy=rot(-uObjectPose.w)*p.xy;
      return onJelly(uObjectPose.xyz,p);
    }
    if(uSlot==19){
      return fixedToBody(uObjectPose.xyz)+p*uObjectDetail.y*(1.+.27*uFaceCompact);
    }
    if(uSlot==6 || uSlot==12 || uSlot==16 || (uSlot>=24 && uSlot<=27)){
      float a=mix(-1.10,1.205,uArmL)+uAngL;
      float len=mix(.44,.55,uArmL)*(1.-.34*sin(3.1416*clamp(uArmL,0.,1.)));
      vec3 shoulder=vec3(-mix(.715,.70,uArmL),mix(.20,.28,uArmL),.10);
      vec3 leftPalm=mix(shoulder+vec3(-cos(a)*len,sin(a)*len,.11),uOfficeL.xyz,uOfficeL.w);
      vec3 left=fixedToBody(leftPalm);
      if(uSlot==6){
        // A parcel or clipboard stays between the two moving grips.
        vec3 axis=normalize(grip-left);
        vec3 up=normalize(vec3(0.,1.,0.)-axis*axis.y);
        return (left+grip)*0.5+mat3(axis,up,cross(axis,up))*p;
      }
      if(uSlot==12){
        // The raw leaf is a sheet in (width, thickness, spine-distance).
        // Rotate UP through the interior; never rotate through the book block.
        // This is the same pagePoint surface that drives the turning fingertip.
        float travel=clamp(uOfficeArticulation.x,0.,1.), x=p.x, d=p.y, s=p.z;
        float angle=3.14159265*travel+sin(3.14159265*travel)*(x/.50)*(.38-.30*s);
        float transverse=x*cos(angle)-d*sin(angle);
        float u=clamp(abs(transverse)/.50,0.,1.);
        float arch=.045*sin(3.14159265*u)+.065*u;
        float h=arch+.006+.010*smoothstep(0.,.11,x)+x*sin(angle)+d*cos(angle);
        const float slope=.39;
        float norm=sqrt(1.+slope*slope);
        p=vec3(transverse,.065+(h-slope*s)/norm,(s+slope*h)/norm);
      }
      if(uSlot>=24) p=foldBookmark(p,uSlot,uObjectDetail.z,uObjectDetail.w);
      // The left mitten supports the covers throughout the turn. The right
      // hand can pick up or release the corner without tilting the entire book.
      vec3 axis=normalize(fixedToBody(leftPalm+vec3(.02,0.,0.))-left);
      vec3 near=normalize(fixedToBody(leftPalm+vec3(0.,0.,.02))-left);
      vec3 up=normalize(cross(near,axis));
      return left+mat3(axis,up,cross(axis,up))*(p+vec3(.50,.005,0.));
    }
    if(uSlot==15){
      p.yz=rot(.18+.32*uAngR)*p.yz;
      p.xy=rot(uAngR)*p.xy;
    }else if(uSlot==8){p.z-=0.14;p.xy=rot(-uAngR)*p.xy;}
    else p.xy=rot(uAngR*.48)*p.xy;
    return grip+p;
  }
  if(uSlot==2){p.y+=uGlassesLift;p.z-=0.3*uGlassesLift;}
  if(uSlot==4){
    vec3 tip=heldTip();
    p.yz=rot(-uAngR*0.30)*p.yz;
    p.xy=rot(uAngR*0.65)*p.xy;
    p/=vec3(inversesqrt(uSquash),uSquash,inversesqrt(uSquash));
    return toWorld(p+tip,smoothstep(0.04,1.10,(tip.y-BASE)*uSquash));
  }
  if(uSlot==0){
    p.x+=uSproutBend*max(0.,p.y-0.95);
    if(uHat==5){p.xy=rot(-0.30)*((p.xy-vec2(0.02,0.95))*0.80)+vec2(-0.30,0.905);p.z*=0.80;}
    if(uHat==1){p.z+=0.18;p.y+=0.012;}
  }
  // toLocal uses world height as its bend weight. Solve the inverse for the
  // forward-skinned vertex so necklaces follow the belly as well as the head.
  return fixedToBody(p);
}
vec3 officeTransform(vec3 p){
  p.y+=0.60;
  p.yz=rot(-uOfficePitch)*p.yz;
  p*=uOfficeScale;
  p.y-=0.60;
  return p;
}
vec3 place(vec3 p){
  if(uSlot==5 || uSlot==11) return p; // Furniture is fixed to the floor.
  if(uSlot==20){
    p.xy=rot(-uObjectPose.w)*p.xy;
    return uObjectPose.xyz+p;
  }
  if(uSlot==21){
    // Felt gives under the foot ring, while the exposed leaf tip stays uncompressed.
    float foot=1.-smoothstep(.124,.17,length(p.xz));
    p.y*=1.-.292*foot*uObjectDetail.x;
    return vec3(.39,-.194,.96)+p;
  }
  if(uSlot==13){
    int key=int(floor((p.x+1.)*.5));
    p.x-=2.*float(key);
    float leftPress=key==uKeyIndex.x?uOfficeArticulation.y:0.;
    float rightPress=key==uKeyIndex.y?uOfficeArticulation.z:0.;
    p.y-=.031*max(leftPress,rightPress);
    return p;
  }
  if(uSlot==10){
    p.xz=rot(uAngR*2.4)*p.xz;
    return p+vec3(.39,.017,.81);
  }
  if(uSlot==9){
    float bead=floor((p.x+.5)/2.);
    p.x-=2.*bead;
    vec3 spout=vec3(-.403,.153,.303-.14);
    spout.xy=rot(-uAngR)*spout.xy;
    vec3 start=officeTransform(fixedToBody(heldTip())+spout);
    const vec3 soil=vec3(.19,-.365,.984);
    float t=fract(uPour.y+bead/3.);
    vec3 drop=mix(start,soil,vec3(t,.18*t+.82*t*t,t));
    float size=uPour.x*smoothstep(0.,.13,t)*(1.-smoothstep(.88,1.,t));
    return drop+p*size;
  }
  return officeTransform(poseAccessory(p));
}
__CAMERA__
__LIGHT__
void main(){
  vec3 posed=place(position);
  vec3 proportions=vec3(1.,uNurseryForm.x,1.);
  vec3 world=uNurseryActor.xyz+posed*proportions*uNurseryActor.w;
  if(uShadowPass){gl_Position=gearLightClip(world);return;}
  if(uSlot>=5){
    vPalmLeft=vec4(officeTransform(fixedToBody(uOfficeL.xyz)),uOfficeL.w);
    vPalmRight=vec4(officeTransform(fixedToBody(uOfficeR.xyz)),uOfficeR.w);
    vBodyCenter=officeTransform(fixedToBody(vec3(0.,.03,.015)));
  }
  vec3 n=normalize(normal);
  vec3 tangent=normalize(cross(abs(n.y)<0.88?vec3(0.,1.,0.):vec3(1.,0.,0.),n));
  vec3 bitangent=cross(n,tangent);
  vec3 posedNormal=cross(place(position+tangent*0.001)-posed,place(position+bitangent*0.001)-posed);
  vNormal=normalize(posedNormal/proportions);
  vWorld=world; vColor=color; vLocal=position; vMaterial=int(material+0.5);
  vec3 ro,f,rt,up; float scale,lateral;
  moldyCamera(ro,f,rt,up,scale,lateral);
  vCameraPosition=ro;
  vec3 d=world-ro; float w=dot(d,f);
  gl_Position=vec4((dot(d,rt)-lateral*w)/scale,dot(d,up)/scale,4.*w-60.,w);
}`;

  // Test the receiver plane at the shadow texel centers. This rejects a mesh's own
  // surface on sloping triangles while keeping narrow gaps under a latch or brim.
  const meshShadow = shadowProjection + `
uniform sampler2D uGearShadow;
uniform bool uGearShadowOn;
float meshContactTexel(ivec2 pixel, vec3 q, vec2 gradient){
  vec2 offset=(vec2(pixel)+0.5)/256.-q.xy;
  float gap=(q.z+dot(gradient,offset)-texelFetch(uGearShadow,pixel,0).r)*4.;
  return smoothstep(.006,.036,gap)*(1.-smoothstep(.20,.53,gap));
}
float meshContact(vec3 p, vec3 n){
  if(!uGearShadowOn) return 0.;
  vec3 q=gearLightClip(p).xyz*.5+.5;
  if(any(lessThan(q,vec3(.01)))||any(greaterThan(q,vec3(.99)))) return 0.;
  const vec3 light=normalize(vec3(-.55,.80,.62));
  const vec3 right=normalize(cross(vec3(0.,1.,0.),light));
  const vec3 up=cross(light,right);
  vec3 face=cross(dFdx(p),dFdy(p));
  float facing=dot(face,light);
  if(abs(facing)<.07*length(face)) return 0.;
  vec2 gradient=(3.32/4.)*vec2(dot(face,right),dot(face,up))/facing;
  vec2 pixel=q.xy*256.-.5;
  ivec2 center=ivec2(floor(pixel+.5));
  vec2 delta=pixel-vec2(center);
  vec2 neg=.5*(.5-delta)*(.5-delta), pos=.5*(.5+delta)*(.5+delta), mid=1.-neg-pos;
  vec3 wx=vec3(neg.x,mid.x,pos.x), wy=vec3(neg.y,mid.y,pos.y);
  float shade=0.;
  for(int y=0;y<3;y++) for(int x=0;x<3;x++)
    shade+=wx[x]*wy[y]*meshContactTexel(center+ivec2(x-1,y-1),q,gradient);
  float incidence=smoothstep(-.36,.52,dot(n,light));
  return shade*mix(.65,1.,incidence)*smoothstep(.07,.21,abs(facing)/max(length(face),1e-8));
}`;
  const fragment = `#version 300 es
precision highp float;
in vec3 vNormal,vWorld,vColor,vLocal;
flat in vec3 vCameraPosition, vBodyCenter;
flat in vec4 vPalmLeft, vPalmRight;
flat in int vMaterial;
uniform float uDim, uPartOpacity;
uniform vec3 uOfficeTint;
uniform bool uShadowPass;
uniform highp int uSlot;
out vec4 outColor;
${meshShadow}
float palmOcclusion(vec3 toPalm,vec3 n){
  float d2=dot(toPalm,toPalm);
  return .020/(d2+.020)*smoothstep(-.12,.12,dot(toPalm,n));
}
vec3 officeSurface(vec3 n,vec3 view,vec3 light,vec3 reflected,float fres){
  // A broad warm window, cool upper fill and warm table bounce. Material
  // pigments arrive in display space; apply the illumination in linear space.
  float direct=smoothstep(-.36,.96,dot(n,light));
  float sky=n.y*.5+.5;
  vec3 illumination=vec3(.29,.31,.34)+sky*vec3(.16,.17,.18)
                   + direct*vec3(.70,.65,.56)+(1.-sky)*vec3(.078,.047,.022);
  vec3 dBody=vBodyCenter-vWorld;
  float bodyOcclusion=.23/(dot(dBody,dBody)+.23)*smoothstep(-.22,.30,dot(dBody,n));
  float grip=max(vPalmLeft.w*palmOcclusion(vPalmLeft.xyz-vWorld,n),
                 vPalmRight.w*palmOcclusion(vPalmRight.xyz-vWorld,n));
  float contact=meshContact(vWorld,n);
  illumination*=1.-.25*bodyOcclusion-.28*grip-.27*contact;
  illumination+=bodyOcclusion*.074*uOfficeTint;
  vec3 c=vColor*sqrt(max(illumination,vec3(.08)));
  vec3 r=reflected;
  float windowGlow=exp(-3.1*(r.x+.44)*(r.x+.44)-4.8*(r.y-.66)*(r.y-.66));
  float strip=exp(-13.*(r.x-.77)*(r.x-.77)-2.6*(r.y-.24)*(r.y-.24));
  float spec=pow(max(dot(n,normalize(view+light)),0.),42.);
  if(vMaterial==2){
    // Two opposing softboxes and the darker horizon show the roll of metal.
    float horizon=smoothstep(-.25,.12,r.y);
    c=c*(.73+.23*horizon+.16*windowGlow)+vec3(.34,.30,.22)*windowGlow
       +vec3(.08,.12,.13)*strip+vec3(.12,.10,.075)*spec;
  }else if(vMaterial==1 || vMaterial==6){
    c+=vec3(1.,.97,.91)*(.115*windowGlow+.13*spec)+vec3(.066,.076,.079)*strip+fres*.045;
  }else if(vMaterial==4){
    // Bands along the plank's long axis soften continuously below a pixel.
    float grain=vLocal.z*56.+vLocal.y*43.+2.3*sin(vLocal.x*5.8+vLocal.z*1.8);
    c*=1.+.022*sin(grain)*exp(-.55*fwidth(grain)*fwidth(grain));
    c+=vec3(.051,.032,.017)*windowGlow;
  }else if(vMaterial==3){
    float warp=vLocal.x*127.,weft=(vLocal.y+vLocal.z)*132.;
    float weave=sin(warp)*sin(weft)*exp(-.42*(fwidth(warp)*fwidth(warp)+fwidth(weft)*fwidth(weft)));
    c*=1.+.020*weave;
    c+=vec3(.064,.063,.055)*(fres+.23*windowGlow);
  }else if(vMaterial==8){
    // Uncoated paper wraps light around a curved leaf; no glazed hotspot.
    c+=vec3(.037,.031,.020)*smoothstep(.12,.94,1.-abs(dot(n,light)));
  }else if(vMaterial==5){
    c+=vec3(.067,.083,.04)*(windowGlow+.39*fres);
  }else{
    c+=vec3(.032,.03,.026)*windowGlow+vec3(vMaterial==7?.012:.026)*spec;
  }
  return c;
}
vec3 wardrobeSurface(vec3 n,vec3 view,vec3 light,vec3 reflected,float fres,bool lens){
  float diffuse=dot(n,light)*.5+.5;
  float spec=pow(max(dot(n,normalize(light+view)),0.),32.);
  float broad=exp(-7.*pow((reflected.x+.56)*.82,2.)-5.*pow(reflected.y-.65,2.));
  float rim=exp(-16.*pow(reflected.x-.76,2.)-5.*pow(reflected.y-.27,2.));
  vec3 c=vColor*(.67+.35*diffuse)+vec3(.025,.019,.012)*diffuse;
  if(vMaterial==0 || vMaterial==3 || vMaterial==4){
    vec3 softbox=normalize(vec3(-2.1,2.85,2.35)-vWorld);
    float key=smoothstep(-.52,.95,dot(n,softbox));
    float room=.97+.038*n.y;
    c=vColor*(.64+.385*key)*room+vec3(.022,.017,.012)*key;
  }
  if(vMaterial==2){
    float band=smoothstep(-.33,.51,reflected.y);
    c=vColor*(.54+.26*diffuse+.23*band)+vec3(.31,.28,.22)*broad+vec3(.13,.14,.14)*rim+fres*.09;
  }else if(vMaterial==1 || lens){
    c+=vec3(1.,.98,.92)*(.12*broad+.13*spec)+vec3(.07)*rim+.04*fres;
  }else if(vMaterial==3){
    float density=clamp(1.-length(fwidth(vLocal))*32.,0.,1.);
    c*=1.+.013*density*sin(vLocal.y*235.+2.*sin(vLocal.x*110.));
    c+=vec3(.045,.039,.032)*(broad+fres);
  }else if(vMaterial==4){
    float density=clamp(1.-length(fwidth(vLocal))*27.,0.,1.);
    c*=1.+.025*density*sin(85.*vLocal.x+3.*sin(vLocal.y*14.)+vLocal.z*25.);
    c+=vec3(.045,.031,.019)*broad;
  }else if(vMaterial==5){
    c+=vec3(.075,.082,.046)*broad+vec3(.042,.056,.035)*fres;
  }else{
    c+=vec3(.035)*broad+vec3(vMaterial==7?.012:.028)*spec;
  }
  if(!lens) c*=1.-.155*meshContact(vWorld,n);
  return c;
}
void main(){
  if(uShadowPass && uPartOpacity<1.){
    // Depth-only shadow maps have no alpha channel.
    ivec2 pixel=ivec2(gl_FragCoord.xy)&3;
    const float ranks[16]=float[](0.,8.,2.,10.,12.,4.,14.,6.,3.,11.,1.,9.,15.,7.,13.,5.);
    if(uPartOpacity<=(ranks[pixel.x+4*pixel.y]+.5)/16.) discard;
  }
  if(uShadowPass){outColor=vec4(1.);return;}
  vec3 n=normalize(vNormal), view=normalize(vCameraPosition-vWorld);
  bool lens=vMaterial==6;
  float facing=dot(n,view);
  if(lens && facing<=0.) discard;
  if(facing<0.) n=-n;
  vec3 light=normalize(vec3(-.55,.80,.62)), reflected=reflect(-view,n);
  float fres=pow(1.-max(dot(n,view),0.),3.);
  vec3 c=uSlot>=5 ? officeSurface(n,view,light,reflected,fres) : wardrobeSurface(n,view,light,reflected,fres,lens);
  if(uSlot==11){
    float footprint=length((vLocal.xz-vec2(0.,-.05))/vec2(.85,.70));
    c*=1.-.17*(1.-smoothstep(.52,1.,footprint))*smoothstep(.0,.70,n.y);
  }
  float alpha=lens?mix(.31,.16,smoothstep(.18,.85,max(vColor.r,max(vColor.g,vColor.b))))+.18*fres:1.;
  if(uSlot==19 && lens){
    // Separate the bead's rim from the equally translucent mint wrist while
    // the window highlight moves across the clearer centre.
    float glint=pow(max(dot(n,normalize(view+light)),0.),18.);
    c=mix(vec3(.51,.81,.85),vec3(.21,.48,.54),sqrt(fres));
    c=mix(c,vec3(.98,1.,.98),glint);
    alpha=.50+.41*fres+.08*glint;
  }
  c=mix(c,vec3(dot(c,vec3(.299,.587,.114))*.96+.02),uDim);
  alpha*=uPartOpacity;
  outColor=vec4(clamp(c,0.,1.)*alpha,alpha);
}`;

  function compile(gl, type, source) {
    const shader=gl.createShader(type);
    gl.shaderSource(shader, source); gl.compileShader(shader);
    if (gl.getShaderParameter(shader, gl.COMPILE_STATUS)) return shader;
    const message=gl.getShaderInfoLog(shader);
    gl.deleteShader(shader);
    throw new Error('몰디 소품 셰이더 컴파일 오류 '+message);
  }

  function makeProgram(gl, camera) {
    const fold=global.MoldyBookmarkProps?.vertexSource || 'vec3 foldBookmark(vec3 p,int slot,float close,float ribbon){return p;}';
    const vs=compile(gl,gl.VERTEX_SHADER,vertex.replace('__CAMERA__',camera).replace('__LIGHT__',shadowProjection).replace('__BOOKMARK__',fold));
    let fs, program;
    try {
      fs=compile(gl,gl.FRAGMENT_SHADER,fragment);
      program=gl.createProgram(); gl.attachShader(program,vs); gl.attachShader(program,fs); gl.linkProgram(program);
      if (!gl.getProgramParameter(program,gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(program));
      return program;
    } catch (err) {
      if(program) gl.deleteProgram(program);
      throw err;
    } finally {
      gl.deleteShader(vs); if(fs) gl.deleteShader(fs);
    }
  }

  // Keep all opaque surfaces contiguous. Glazed lenses are drawn after all opaque
  // parts with premultiplied alpha, so eyes and brows remain visible through them.
  function upload(gl,mesh) {
    const count=mesh.materials.length, stride=10;
    let solid=0;
    for(let i=0;i<count;i++) if(mesh.materials[i]!==6) solid++;
    const packed=new Float32Array(count*stride);
    const min=[Infinity,Infinity,Infinity],max=[-Infinity,-Infinity,-Infinity];
    let opaque=0, transparent=solid;
    for(let i=0;i<count;i++){
      const j=(mesh.materials[i]===6?transparent++:opaque++)*stride;
      for(let k=0;k<3;k++){
        packed[j+k]=mesh.positions[i*3+k]; packed[j+3+k]=mesh.normals[i*3+k]; packed[j+6+k]=mesh.colors[i*3+k];
        min[k]=Math.min(min[k],packed[j+k]);max[k]=Math.max(max[k],packed[j+k]);
      }
      packed[j+9]=mesh.materials[i];
    }
    const vao=gl.createVertexArray(), buffer=gl.createBuffer();
    gl.bindVertexArray(vao); gl.bindBuffer(gl.ARRAY_BUFFER,buffer); gl.bufferData(gl.ARRAY_BUFFER,packed,gl.STATIC_DRAW);
    [3,3,3,1].forEach((size,i)=>{gl.enableVertexAttribArray(i);gl.vertexAttribPointer(i,size,gl.FLOAT,false,stride*4,i*12);});
    gl.bindVertexArray(null);
    return {vao,buffer,solid,count,min,max,center:min.map((v,i)=>(v+max[i])*.5)};
  }

  function Renderer(gl,camera,bodyProgram,bodyBuffer){
    this.gl=gl; this.camera=camera; this.bodyProgram=bodyProgram; this.bodyBuffer=bodyBuffer;
    this.shadow=createGearShadow(gl);
    this.shadowEnabled=gl.getUniformLocation(bodyProgram,'uGearShadowOn');
    this.shadowSampler=gl.getUniformLocation(bodyProgram,'uGearShadow');
    this.officeFloor=gl.getUniformLocation(bodyProgram,'uOfficeFloor');
    this.officeFloorArea=gl.getUniformLocation(bodyProgram,'uOfficeFloorArea');
    this.cache=new Map(); this.program=null; this.selection=null;
    this.officeParts = new Map();
  }
  Renderer.prototype.fit=function(look,officeKey,reduced,stage){
    const sameAction=this.selection && this.selection.officeKey===officeKey && this.selection.stage===stage;
    const now=performance.now();
    let removed=false;
    // Retain the actual cached batches when interrupting midway through a
    // transition. A shared support (e.g. a seat) never disappears between acts.
    for(const [item,part] of this.officeParts){
      if(part.opacity!==part.target){
        const t=reduced?1:Math.max(0,Math.min(1,(now-part.changed)/210));
        part.opacity=part.from+(part.target-part.from)*t*t*(3-2*t);
      }
      if(!part.target && part.opacity<=.0001){this.officeParts.delete(item);removed=true;}
    }
    if(sameAction && !removed && slots.every(k=>this.selection.ids[k]===look[k])) return this.selection;
    const ids={}, items=[];
    slots.forEach(k=>{ids[k]=look[k];});
    const lib=global.MoldyWardrobe;
    const hat=lib.get('hat',look.hat), face=lib.get('face',look.face), hand=lib.get('hand',look.hand);
    const coversTop=hat?hat.options.coversTop!==false:['beret','hardhat','crown'].includes(look.hat);
    slots.forEach((k,i)=>{const item=lib.get(k,look[k]);if(item && (k!=='top'||!coversTop)) items.push({item,slot:i});});
    if(!sameAction){
      const desired=officeKey && global.MoldyOfficeProps ? global.MoldyOfficeProps.parts(officeKey,stage) : [];
      const active=new Set(desired.map(part=>part.item));
      for(const part of desired) if(!this.officeParts.has(part.item)){
        this.officeParts.set(part.item,{...part,from:0,target:0,opacity:0,changed:now});
      }
      for(const [item,part] of this.officeParts){
        const target=active.has(item)?1:0;
        if(target!==part.target){
          part.from=part.opacity;part.target=target;part.changed=now;
          if(reduced)part.opacity=target;
        }
        if(!target && part.opacity<=.0001)this.officeParts.delete(item);
      }
    }
    items.push(...this.officeParts.values());
    this.selection={ids,officeKey,stage,items,coversTop,held:!!hand,frames:!!(face && face.options.framesEyes),active:items.length>0};
    return this.selection;
  };
  Renderer.prototype.start=function(m,shake,angR,compact,hat,angL,handVisibility){
    const gl=this.gl;
    if(!this.program){
      this.program=makeProgram(gl,this.camera);
      this.u={};
      this.u.OfficeCamera=gl.getUniformLocation(this.program,'uOfficeCamera');
      this.u.OfficeFocus=gl.getUniformLocation(this.program,'uOfficeFocus');
      this.u.KeyIndex=gl.getUniformLocation(this.program,'uKeyIndex');
      this.u.ObjectPose=gl.getUniformLocation(this.program,'uObjectPose');
      this.u.ObjectDetail=gl.getUniformLocation(this.program,'uObjectDetail');
      for(const name of ['GearShadow','GearShadowOn','ShadowPass','Slot','Hat','GlassesLift','Squash','Tilt','Hop','Shake','Hold','AngR','AngL','ArmR','ArmL','GelLean','SproutBend','FaceCompact','Gaze','Orbit','PortraitFraming','Dim','NurseryActor','NurseryForm','NurseryCamera','OfficeL','OfficeR','OfficePitch','OfficeScale','OfficeArticulation','OfficeTurn','OfficeTint','Pour','PartOpacity'])
        this.u[name]=gl.getUniformLocation(this.program,'u'+name);
    }
    const u=this.u,s=m.s;
    gl.useProgram(this.program);
    if(m.officeHands){
      gl.uniform4fv(u.OfficeL,m.officeHands[0]); gl.uniform4fv(u.OfficeR,m.officeHands[1]);
    }else{
      gl.uniform4f(u.OfficeL,0,0,0,0); gl.uniform4f(u.OfficeR,0,0,0,0);
    }
    gl.uniform1f(u.OfficePitch,m.officePitch||0);
    gl.uniform1f(u.OfficeScale,m.officeScale==null?1:m.officeScale);
    const officePose=m.officePose;
    // Retain the last pose on outgoing objects while a new choreography begins.
    for (const part of this.officeParts.values()) {
      if (part.slot>=17 && part.target && officePose) part.cue=officePose;
    }
    gl.uniform2i(u.KeyIndex,officePose?.keyIndexL??-1,officePose?.keyIndexR??-1);
    gl.uniform1f(u.OfficeTurn,m.officeTurn||0);
    gl.uniform3f(u.OfficeTint,s.r.x,s.g.x,s.b.x);
    gl.uniform3f(u.OfficeArticulation,officePose?.pageTurn||0,officePose?.keyL||0,officePose?.keyR||0);
    gl.uniform2f(u.Pour,officePose && !m.reduced ? officePose.pour||0 : 0,officePose ? officePose.waterPhase||0 : 0);
    gl.uniform1f(u.AngL,angL||0);
    this.handVisibility=handVisibility ?? m.officeHandVisibility ?? 1;
    this.orbit=m.orbitXZ; this.hands=m.officeHands;
    const birth=m.nurseryFrame;
    if(birth){
      gl.uniform4fv(u.NurseryActor,birth.actor);
      gl.uniform2fv(u.NurseryForm,birth.proportions);
      gl.uniform4fv(u.NurseryCamera,birth.camera);
    }else{
      gl.uniform4f(u.NurseryActor,0,0,0,1);
      gl.uniform2f(u.NurseryForm,1,0);
    }
    gl.uniform4fv(u.OfficeCamera,m.officeCamera);
    gl.uniform2fv(u.OfficeFocus,m.officeFocus);
    gl.uniform2fv(u.Orbit,m.orbitXZ);
    gl.uniform2fv(u.PortraitFraming,m.portraitFraming);
    gl.uniform1f(u.GlassesLift,m.glassesLift);
    gl.uniform1i(u.Hat,hat); gl.uniform1f(u.Squash,Math.max(.6,s.squash.x));
    gl.uniform1f(u.Tilt,s.tilt.x); gl.uniform1f(u.Hop,Math.max(0,s.hop.x)); gl.uniform1f(u.Shake,shake);
    gl.uniform1f(u.Hold,Math.max(0,Math.min(1,s.hold.x))); gl.uniform1f(u.AngR,angR);
    gl.uniform1f(u.ArmR,Math.max(-.05,Math.min(1.08,s.armR.x))); gl.uniform1f(u.ArmL,Math.max(-.05,Math.min(1.08,s.armL.x)));
    gl.uniform1f(u.GelLean,m.gelLean.x); gl.uniform1f(u.SproutBend,m.sproutBend.x);
    gl.uniform1f(u.FaceCompact,compact); gl.uniform2f(u.Gaze,s.gx.x,s.gy.x); gl.uniform1f(u.Dim,m.dim);
    if(!this.selection.uploaded){
      for(const part of this.selection.items){
        let batch=this.cache.get(part.item);
        if(batch) this.cache.delete(part.item);
        else {
          const mesh=part.item.slot ? global.MoldyWardrobe.mesh(part.item.slot,part.item.id) : global.MoldyWardrobe.buildMesh(part.item.build);
          batch=upload(gl,mesh);
        }
        part.batch=batch;
        this.cache.set(part.item,batch);
      }
      // A long outfit browsing session must not retain the whole wardrobe on the GPU.
      // Current pieces have just moved to the back, leaving only unused items to evict.
      while(this.cache.size>Math.max(16,this.selection.items.length)){
        const oldest=this.cache.keys().next().value, batch=this.cache.get(oldest);
        gl.deleteBuffer(batch.buffer); gl.deleteVertexArray(batch.vao); this.cache.delete(oldest);
      }
      this.selection.uploaded=true;
    }
    // Keep the depth texture out of the active sampler while it is the draw target.
    gl.uniform1i(u.GearShadow,0); gl.uniform1i(u.GearShadowOn,0);
    const shadowReady=this.shadow.start();
    if(shadowReady){
      gl.uniform1i(u.ShadowPass,1); this.drawSolid(true);
      this.shadow.finish();
      gl.viewport(0,0,gl.drawingBufferWidth,gl.drawingBufferHeight);
    }
    gl.uniform1i(u.ShadowPass,0);
    gl.uniform1i(u.GearShadow,shadowReady?1:0); gl.uniform1i(u.GearShadowOn,shadowReady);
    gl.bindVertexArray(null); gl.useProgram(this.bodyProgram);
    let groundOpacity=0,seated=0,groundHeight=0;
    let left=Infinity,right=-Infinity,back=Infinity,front=-Infinity;
    for(const part of this.officeParts.values()){
      if((part.slot!==5 && part.slot!==11) || !part.batch || part.opacity<=0) continue;
      const {min,max}=part.batch;
      groundOpacity=Math.max(groundOpacity,part.opacity);
      groundHeight=Math.min(groundHeight,min[1]);
      left=Math.min(left,min[0]);right=Math.max(right,max[0]);
      back=Math.min(back,min[2]);front=Math.max(front,max[2]);
      if(min[1]<-.69 && m.officeAction!=='walk' && m.officeAction!=='run' && m.officeAction!=='slow')
        seated=Math.max(seated,part.opacity);
    }
    gl.uniform4f(this.officeFloor,groundHeight,groundOpacity,seated,0);
    if(groundOpacity>0){
      gl.uniform4f(this.officeFloorArea,(left+right)*.5,(back+front)*.5,
        .12+(right-left)*.58,.09+(front-back)*.58);
    }
    gl.uniform1i(this.shadowSampler,shadowReady?1:0); gl.uniform1i(this.shadowEnabled,shadowReady);
    gl.enable(gl.DEPTH_TEST); gl.depthFunc(gl.ALWAYS); gl.depthMask(true); gl.clear(gl.DEPTH_BUFFER_BIT);
  };
  function partOpacity(part,handVisibility){
    if(part.slot===4) return handVisibility;
    const opacity=part.opacity??1;
    if(part.slot===17) return opacity*(part.cue?.propVisibility??1);
    if(part.slot===19 && !(part.cue?.dewSize>.001)) return 0;
    return opacity;
  }
  function selectPart(gl,u,part){
    gl.uniform1i(u.Slot,part.slot);
    if(part.slot<17)return;
    const p=part.cue;
    const center=part.slot===19?p?.dewPosition:p?.propPosition;
    gl.uniform4f(u.ObjectPose,center?.[0]||0,center?.[1]||0,center?.[2]||0,p?.propTilt||0);
    gl.uniform4f(u.ObjectDetail,p?.propPress||0,p?.dewSize||0,p?.bookClose||0,p?.bookRibbon||0);
  }
  Renderer.prototype.drawSolid=function(shadowPass){
    const gl=this.gl;
    let hasLenses=false;
    if(!shadowPass)this.needsFade=false;
    for(const part of this.selection.items){
      const batch=part.batch;
      const opacity=partOpacity(part,this.handVisibility);
      if(opacity<=0)continue;
      hasLenses ||= batch.count>batch.solid;
      if(!shadowPass && opacity<1){this.needsFade=true;continue;}
      gl.uniform1f(this.u.PartOpacity,opacity);
      selectPart(gl,this.u,part); gl.bindVertexArray(batch.vao);
      gl.drawArrays(gl.TRIANGLES,0,batch.solid);
    }
    return hasLenses;
  };
  Renderer.prototype.drawFading=function(){
    const fading=this.selection.items.filter(part=>{
      const alpha=partOpacity(part,this.handVisibility);
      return part.batch.solid && alpha>0 && alpha<1;
    });
    if(!fading.length)return;
    const gl=this.gl,hands=this.hands,orbit=this.orbit;
    function depth(part){
      let [x,y,z]=part.batch.center;
      if(hands && (part.slot===16 || part.slot===12 || part.slot>=24)) {
        x+=hands[0][0]+.50;z+=hands[0][2];
      }else if(hands && part.slot===6) {
        x+=(hands[0][0]+hands[1][0])*.5; z+=(hands[0][2]+hands[1][2])*.5;
      }else if(hands && [4,7,8,15].includes(part.slot)){
        x+=hands[1][0];z+=hands[1][2];
      }else if(part.slot>=17 && part.cue){
        const pos=part.slot===19?part.cue.dewPosition:part.slot===21?[.39,-.194,.96]:part.cue.propPosition;
        if(pos) {x=pos[0];y=pos[1];z=pos[2];}
      }else if(part.slot===9){x=.2;z=.98;}
      else if(part.slot===10){x=.39;z=.81;}
      return x*orbit[0]+z*orbit[1]+.07*y;
    }
    // The moving page and binding have separate vertex transforms but form one
    // opaque book. Test them against the same depth buffer before applying the
    // handoff opacity, including when the camera sees the back of the cover.
    const groups=[],book=[],foldingBook=[];
    for(const part of fading){
      if(part.slot===16 || part.slot===12){
        if(!book.length) groups.push(book);
        book.push(part);
      }else if(part.slot>=24 && part.slot<=27){
        if(!foldingBook.length)groups.push(foldingBook);
        foldingBook.push(part);
      }else groups.push([part]);
    }
    groups.sort((a,b)=>depth(a[0])-depth(b[0]));
    gl.enable(gl.BLEND);gl.blendFunc(gl.ONE,gl.ONE_MINUS_SRC_ALPHA);
    const drawParts = parts => {
      for(const part of parts){
        gl.uniform1f(this.u.PartOpacity,partOpacity(part,this.handVisibility));
        selectPart(gl,this.u,part);gl.bindVertexArray(part.batch.vao);
        gl.drawArrays(gl.TRIANGLES,0,part.batch.solid);
      }
    };
    for(const parts of groups){
      gl.colorMask(false,false,false,false);gl.depthMask(true);gl.depthFunc(gl.LEQUAL);
      drawParts(parts);
      gl.colorMask(true,true,true,true);gl.depthMask(false);gl.depthFunc(gl.EQUAL);
      drawParts(parts);
    }
    gl.depthMask(true);gl.depthFunc(gl.LEQUAL);gl.disable(gl.BLEND);gl.blendFunc(gl.ONE,gl.ZERO);
  };
  Renderer.prototype.draw=function(){
    const gl=this.gl,u=this.u;
    gl.useProgram(this.program); gl.depthFunc(gl.LEQUAL);
    const hasLenses=this.drawSolid(false);
    if(this.needsFade)this.drawFading();
    if(hasLenses){
      gl.enable(gl.BLEND); gl.blendFunc(gl.ONE,gl.ONE_MINUS_SRC_ALPHA); gl.depthMask(false);
      for(const part of this.selection.items){
        const batch=part.batch;if(batch.solid===batch.count) continue;
        const opacity=partOpacity(part,this.handVisibility);
        if(opacity<=0)continue;
        gl.uniform1f(u.PartOpacity,opacity);
        selectPart(gl,u,part); gl.bindVertexArray(batch.vao); gl.drawArrays(gl.TRIANGLES,batch.solid,batch.count-batch.solid);
      }
      gl.depthMask(true); gl.disable(gl.BLEND); gl.blendFunc(gl.ONE,gl.ZERO);
    }
    gl.bindVertexArray(null); gl.bindBuffer(gl.ARRAY_BUFFER,this.bodyBuffer);
    gl.depthFunc(gl.LESS); gl.disable(gl.DEPTH_TEST); gl.useProgram(this.bodyProgram);
    gl.uniform1i(this.shadowEnabled,0); gl.uniform1i(this.shadowSampler,0);
    gl.activeTexture(gl.TEXTURE1); gl.bindTexture(gl.TEXTURE_2D,null); gl.activeTexture(gl.TEXTURE0);
  };
  Renderer.prototype.destroy=function(){
    const gl=this.gl;
    for(const batch of this.cache.values()){gl.deleteBuffer(batch.buffer);gl.deleteVertexArray(batch.vao);}
    this.cache.clear(); this.officeParts.clear(); this.shadow.destroy(); if(this.program) gl.deleteProgram(this.program);
  };
  Renderer.shadowSource=shadowReceiver;
  Renderer.officeFloorShadow=true;
  global.MoldyWardrobeRenderer=Renderer;
})(window);

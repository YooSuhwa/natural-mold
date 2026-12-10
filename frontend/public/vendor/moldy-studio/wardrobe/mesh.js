/* Rounded accessory geometry, shared by the live renderer and the wardrobe previews.
 * Coordinates are right-handed, with +Y up and +Z towards the camera. */
(function (global) {
  'use strict';

  const TAU = Math.PI * 2;
  const ORIGIN = [0, 0, 0];
  const FINISH = Object.freeze({matte: 0, ceramic: 1, metal: 2, fabric: 3, wood: 4, leaf: 5, lens: 6, rubber: 7, uncoated: 8});
  const ALIAS = {plastic:'matte', enamel:'ceramic', glaze:'ceramic', brass:'metal', gold:'metal', silver:'metal', steel:'metal',
    felt:'fabric', cloth:'fabric', wool:'fabric', knit:'fabric', satin:'fabric', paper:'matte', leather:'rubber', glass:'lens', petal:'leaf'};
  const entries = new Map();
  const recent = new Map();
  const add = (a,b) => [a[0]+b[0],a[1]+b[1],a[2]+b[2]];
  const sub = (a,b) => [a[0]-b[0],a[1]-b[1],a[2]-b[2]];
  const mul = (v,s) => [v[0]*s,v[1]*s,v[2]*s];
  const dot = (a,b) => a[0]*b[0]+a[1]*b[1]+a[2]*b[2];
  const cross = (a,b) => [a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]];
  function unit(v) { const n=Math.hypot(...v); return n>1e-12 ? mul(v,1/n) : [0,0,0]; }
  function perpendicular(v) { return unit(cross(Math.abs(v[1])<.85 ? [0,1,0] : [1,0,0],v)); }

  function pigment(hex) {
    if (Array.isArray(hex)) return hex.map(v=>Math.max(0,Math.min(1,v)));
    let s = typeof hex==='number' ? hex.toString(16).padStart(6,'0') : String(hex).replace(/^#/,'');
    if (s.length===3) s=s.split('').map(c=>c+c).join('');
    if (!/^[0-9a-f]{6}$/i.test(s)) throw new Error('Invalid wardrobe color '+hex);
    return [0,2,4].map(i=>parseInt(s.slice(i,i+2),16)/255);
  }

  // Standard Euler angles, applied in the order X, Y, Z around the primitive's center.
  function rotation(r) {
    if (!r || !r.some(a=>a)) return v=>v;
    const [x,y,z]=r.map(a=>a||0),cx=Math.cos(x),sx=Math.sin(x),cy=Math.cos(y),sy=Math.sin(y),cz=Math.cos(z),sz=Math.sin(z);
    return v=>{
      const a=v[1]*cx-v[2]*sx, b=v[1]*sx+v[2]*cx, c=v[0]*cy+b*sy;
      return [c*cz-a*sz,c*sz+a*cz,-v[0]*sy+b*cy];
    };
  }

  function builder() {
    const data={positions:[],normals:[],colors:[],materials:[]};
    function surface(center,rot,hex,finish) {
      const rgb=pigment(hex),mat=FINISH[finish]??FINISH[ALIAS[finish]]??0,turn=rotation(rot);
      function vertex(p,n) { return {p:add(center,turn(p)), n:turn(unit(n))}; }
      function tri(a,b,c) {
        const face=cross(sub(b.p,a.p),sub(c.p,a.p));
        if (dot(face,face)<1e-21) return;
        // Also handles poles, mirrored paths and either winding of a plate outline.
        if (dot(face,add(a.n,add(b.n,c.n)))<0) { const t=b;b=c;c=t; }
        for (const v of [a,b,c]) {data.positions.push(...v.p);data.normals.push(...v.n);data.colors.push(...rgb);data.materials.push(mat);}
      }
      function strip(a,b,wrap=true) {
        const last=wrap?a.length:a.length-1;
        for(let i=0;i<last;i++) {const j=(i+1)%a.length;tri(a[i],a[j],b[j]);tri(a[i],b[j],b[i]);}
      }
      return {vertex,tri,strip};
    }

    function ell(center,radii,hex,finish,rot) {
      if (radii.some(r=>r<=0)) return;
      const s=surface(center,rot,hex,finish), size=Math.max(...radii),u=size>.17?28:size>.055?20:14,v=Math.ceil(u/2);
      let prev;
      for(let i=0;i<=v;i++) {
        const lat=-Math.PI/2+Math.PI*i/v,h=Math.sin(lat),w=Math.cos(lat),row=[];
        for(let j=0;j<u;j++) {
          const a=TAU*j/u,n=[w*Math.cos(a),h,w*Math.sin(a)];
          row.push(s.vertex(n.map((k,d)=>k*radii[d]),n.map((k,d)=>k/radii[d])));
        }
        if(prev)s.strip(prev,row);prev=row;
      }
    }

    function box(center,half,bevel,hex,finish,rot) {
      const s=surface(center,rot,hex,finish),r=Math.max(0,Math.min(bevel,...half));
      const core=half.map(v=>v-r);
      function levels(dim) {
        const h=half[dim],c=core[dim];
        if(r<1e-6)return [-h,h];
        const pos=[c,c+r*.36,c+r*.71,h];return [...new Set([...pos.map(v=>-v).reverse(),...pos])];
      }
      for(let k=0;k<3;k++)for(const side of [-1,1]) {
        const a=(k+1)%3,b=(k+2)%3;let prev;
        for(const t of levels(a)) {
          const row=levels(b).map(u=>{
            const p=[0,0,0];p[k]=side*half[k];p[a]=t;p[b]=u;
            if(r<1e-6){const n=[0,0,0];n[k]=side;return s.vertex(p,n);}
            const q=p.map((x,i)=>Math.max(-core[i],Math.min(core[i],x))),n=unit(sub(p,q));
            return s.vertex(add(q,mul(n,r)),n);
          });
          if(prev)s.strip(prev,row,false);prev=row;
        }
      }
    }

    function lathe(center,profile,hex,finish,rot) {
      if(profile.length<2)return;
      const s=surface(center,rot,hex,finish);
      let points=profile.filter((p,i)=>i===0||p[0]!==profile[i-1][0]||p[1]!==profile[i-1][1]).map(p=>[Math.max(0,p[0]),p[1]]);
      if(points.length<2)return;
      // Closing the meridian through the axis makes inner and outer wall normals consistent.
      let area=0;
      for(let i=0;i<points.length-1;i++)area+=(points[i][0]+points[i+1][0])*(points[i+1][1]-points[i][1]);
      if(area<0)points.reverse();
      const seg=Math.max(...points.map(p=>p[0]))>.22 ? 40:28;
      const closed=points[0][0]===points.at(-1)[0]&&points[0][1]===points.at(-1)[1];
      const wall=points.slice(1).map((p,i)=>unit([p[1]-points[i][1],points[i][0]-p[0],0]));
      const blend=(a,b)=>b&&dot(a,b)>.64?unit(add(a,b)):a;
      function ringRow(p,n) {
        return Array.from({length:seg},(_,j)=>{
          const a=j*TAU/seg,c=Math.cos(a),k=Math.sin(a);
          return s.vertex([p[0]*c,p[1],p[0]*k],[n[0]*c,n[1],n[0]*k]);
        });
      }
      wall.forEach((n,i)=>{
        const start=blend(n,wall[i-1]??(closed?wall.at(-1):null)),end=blend(n,wall[i+1]??(closed?wall[0]:null));
        s.strip(ringRow(points[i],start),ringRow(points[i+1],end));
      });
      if(!closed)for(const [p,dir] of [[points[0],-1],[points.at(-1),1]]) {
        if(p[0]<=0)continue;
        const rim=ringRow(p,[0,dir,0]),middle=s.vertex([0,p[1],0],[0,dir,0]);
        rim.forEach((v,i)=>s.tri(middle,v,rim[(i+1)%seg]));
      }
    }

    function rod(a,b,rA,rB,hex,finish) {
      const axis=sub(b,a),length=Math.hypot(...axis);
      if(length<1e-6 || Math.max(rA,rB)<=0)return;
      const dir=mul(axis,1/length),x=perpendicular(dir),z=cross(dir,x),seg=Math.max(rA,rB)>.09?24:14;
      const s=surface(a,null,hex,finish),edge=Math.min(Math.max(rA,rB)*.18,length*.15);
      const section=[[Math.max(0,rA-edge),0],[rA,edge],[rB,length-edge],[Math.max(0,rB-edge),length]];
      const side=unit([length,rA-rB,0]);
      const bands=[[.23,-.97],[side[0],side[1]],[side[0],side[1]],[.23,.97]];
      const rows=section.map(([r,t],i)=>Array.from({length:seg},(_,j)=>{
        const angle=j*TAU/seg,v=add(mul(x,Math.cos(angle)),mul(z,Math.sin(angle)));
        return s.vertex(add(mul(dir,t),mul(v,r)),add(mul(v,bands[i][0]),mul(dir,bands[i][1])));
      }));
      for(let i=1;i<rows.length;i++)s.strip(rows[i-1],rows[i]);
      for(const [idx,sign] of [[0,-1],[3,1]]) {
        const n=mul(dir,sign),center=s.vertex(mul(dir,section[idx][1]),n),rim=rows[idx].map(v=>({p:v.p,n}));
        rim.forEach((p,i)=>s.tri(center,p,rim[(i+1)%seg]));
      }
    }

    function ring(center,major,minor,hex,finish,rot,scale) {
      if(major<=0 || minor<=0)return;
      const stretch=Array.isArray(scale)?[scale[0],scale[1],scale[2]??1]:[scale||1,scale||1,scale||1];
      const s=surface(center,rot,hex,finish),seg=major>.15?40:28,circ=minor>.03?12:9;let prev;
      for(let i=0;i<=seg;i++) {
        const a=i*TAU/seg,c=Math.cos(a),h=Math.sin(a),row=[];
        for(let j=0;j<circ;j++) {
          const t=TAU*j/circ,u=Math.cos(t),v=Math.sin(t),r=major+minor*u;
          row.push(s.vertex([c*r*stretch[0],h*r*stretch[1],minor*v*stretch[2]],[u*c/stretch[0],u*h/stretch[1],v/stretch[2]]));
        }
        if(prev)s.strip(prev,row);prev=row;
      }
    }

    function tube(points,r,hex,finish) {
      if(r<=0 || points.length<2)return;
      const knots=points.filter((p,i)=>!i||dot(sub(p,points[i-1]),sub(p,points[i-1]))>1e-12);
      if(knots.length<2)return;
      const closed=Math.hypot(...sub(knots[0],knots.at(-1)))<1e-6;
      if(closed)knots.pop();
      if(knots.length<2)return;
      const count=knots.length,node=i=>knots[closed?(i+count)%count:Math.max(0,Math.min(count-1,i))];
      const path=[];
      // Hermite tangents are bounded by the shorter span at each knot to avoid looping at a tight bend.
      const tangent=i=>{
        const a=node(i-1),b=node(i),c=node(i+1),length=k=>Math.hypot(...k);
        if(!closed&&(i===0||i===count-1))return i===0?sub(c,b):sub(b,a);
        return mul(unit(sub(c,a)),Math.min(length(sub(b,a)),length(sub(c,b))));
      };
      for(let i=0;i<(closed?count:count-1);i++) {
        const a=node(i),b=node(i+1),ta=tangent(i),tb=tangent((i+1)%count);
        const steps=Math.max(1,Math.min(5,Math.ceil(Math.hypot(...sub(b,a))/Math.max(r*2,.032))));
        for(let j=0;j<steps;j++){
          const t=j/steps,t2=t*t,t3=t2*t;
          path.push(a.map((v,k)=>(2*t3-3*t2+1)*v+(t3-2*t2+t)*ta[k]+(-2*t3+3*t2)*b[k]+(t3-t2)*tb[k]));
        }
      }
      if(!closed)path.push(knots.at(-1));
      const s=surface(ORIGIN,null,hex,finish),seg=r>.055?14:10;let u,first,prev;
      const at=i=>path[closed?(i+path.length)%path.length:Math.max(0,Math.min(path.length-1,i))];
      for(let i=0;i<path.length;i++){
        const dir=unit(sub(at(i+1),at(i-1)));if(!u)u=perpendicular(dir);
        u=unit(sub(u,mul(dir,dot(dir,u))));if(dot(u,u)<.5)u=perpendicular(dir);
        const v=cross(dir,u);
        const row=Array.from({length:seg},(_,j)=>{
          const a=TAU*j/seg,n=add(mul(u,Math.cos(a)),mul(v,Math.sin(a)));
          return s.vertex(add(path[i],mul(n,r)),n);
        });
        if(prev)s.strip(prev,row);else first=row;
        if(!closed&&(i===0||i===path.length-1)){
          const outward=mul(dir,i===0?-1:1);let rim=row;
          for(const t of [Math.PI/5,Math.PI*.37,Math.PI*.5]){
            const cap=row.map(q=>{
              const n=add(mul(q.n,Math.cos(t)),mul(outward,Math.sin(t)));return s.vertex(add(path[i],mul(n,r)),n);
            });
            s.strip(rim,cap);rim=cap;
          }
        }
        prev=row;
      }
      if(closed)s.strip(prev,first);
    }

    function plate(center,outline,depth,bevel,hex,finish,rot) {
      const orient=(a,b,c)=>(b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0]);
      let poly=outline.filter((p,i)=>Math.hypot(p[0]-outline[(i+1)%outline.length][0],p[1]-outline[(i+1)%outline.length][1])>1e-7);
      poly=poly.filter((p,i)=>Math.abs(orient(poly[(i+poly.length-1)%poly.length],p,poly[(i+1)%poly.length]))>1e-12);
      if(poly.length<3 || depth<=0)return;
      const signed=poly.reduce((sum,p,i)=>{const q=poly[(i+1)%poly.length];return sum+p[0]*q[1]-p[1]*q[0];},0);
      if(signed<0)poly.reverse();
      const s=surface(center,rot,hex,finish),d=depth*.5,r=Math.max(0,Math.min(bevel,d*.96));
      const count=poly.length,edges=poly.map((p,i)=>{const q=poly[(i+1)%count];return unit([q[1]-p[1],p[0]-q[0],0]);});
      const offsets=edges.map((out,i)=>{
        const before=edges[(i+count-1)%count],m=unit(add(before,out));
        return mul(m,1/Math.max(.35,dot(out,m)));
      });
      const inset=poly.map((p,i)=>[p[0]-offsets[i][0]*r,p[1]-offsets[i][1]*r]);
      // Ear clipping preserves gaps and notches in concave emblems. No triangle may cover another vertex.
      const inside=(a,b,c,p)=>orient(a,b,p)>=-1e-12&&orient(b,c,p)>=-1e-12&&orient(c,a,p)>=-1e-12;
      const ids=poly.map((p,i)=>i),ears=[];
      while(ids.length>3){
        let found=false;
        for(let j=0;j<ids.length;j++){
          const a=ids[(j+ids.length-1)%ids.length],b=ids[j],c=ids[(j+1)%ids.length];
          if(orient(inset[a],inset[b],inset[c])<=1e-12)continue;
          if(ids.some(k=>k!==a&&k!==b&&k!==c&&inside(inset[a],inset[b],inset[c],inset[k])))continue;
          ears.push([a,b,c]);ids.splice(j,1);found=true;break;
        }
        if(!found){
          // A requested bevel can close an exceptionally narrow notch. Rebuild with a smaller radius.
          if(r>1e-6) return plate(center,outline,depth,r*.45,hex,finish,rot);
          throw new Error('Wardrobe plate outline must be a simple polygon');
        }
      }
      ears.push(ids);
      for(const sign of [-1,1]){
        const cap=inset.map(p=>s.vertex([p[0],p[1],sign*d],[0,0,sign]));
        ears.forEach(([a,b,c])=>s.tri(cap[a],cap[b],cap[c]));
      }
      for(let i=0;i<count;i++){
        const j=(i+1)%count,n=edges[i],levels=r>1e-7?
          [[r,-d,0,-1],[r*.293,-d+r*.293,.707,-.707],[0,-d+r,1,0],[0,d-r,1,0],[r*.293,d-r*.293,.707,.707],[r,d,0,1]]:
          [[0,-d,1,0],[0,d,1,0]];
        let prev;
        for(const [pad,z,radial,axial] of levels){
          const row=[i,j].map(k=>s.vertex([poly[k][0]-offsets[k][0]*pad,poly[k][1]-offsets[k][1]*pad,z],[n[0]*radial,n[1]*radial,axial]));
          if(prev)s.strip(prev,row,false);prev=row;
        }
      }
    }

    function grid(rows,hex,finish,thickness=0) {
      const m=rows.length,n=rows[0]?.length;
      if(m<2||!n||n<2)return;
      const s=surface(ORIGIN,null,hex,finish);
      if(rows.some(row=>row.length!==n))throw new Error('Wardrobe surface rows must have the same length');
      const sums=rows.map(row=>row.map(()=>[0,0,0]));
      const face=(a,b,c)=>{
        const p=rows[a[0]][a[1]],q=rows[b[0]][b[1]],r=rows[c[0]][c[1]],normal=cross(sub(q,p),sub(r,p));
        for(const [i,j] of [a,b,c])sums[i][j]=add(sums[i][j],normal);
      };
      for(let i=1;i<m;i++)for(let j=1;j<n;j++){
        face([i-1,j-1],[i-1,j],[i,j]);face([i-1,j-1],[i,j],[i,j-1]);
      }
      const near=(a,b)=>Math.abs(a[0]-b[0])+Math.abs(a[1]-b[1])+Math.abs(a[2]-b[2])<1e-6;
      const wrapsAcross=rows.every(row=>near(row[0],row[n-1]));
      const wrapsDown=rows[0].every((p,j)=>near(p,rows[m-1][j]));
      if(wrapsAcross)for(let i=0;i<m;i++)sums[i][0]=sums[i][n-1]=add(sums[i][0],sums[i][n-1]);
      if(wrapsDown)for(let j=0;j<n;j++)sums[0][j]=sums[m-1][j]=add(sums[0][j],sums[m-1][j]);
      const normals=sums.map(row=>row.map(v=>dot(v,v)>1e-20?unit(v):[0,0,1]));
      const front=rows.map((row,i)=>row.map((p,j)=>s.vertex(p,normals[i][j])));
      for(let i=1;i<m;i++)s.strip(front[i-1],front[i],false);
      if(thickness<=0)return;
      const back=rows.map((row,i)=>row.map((p,j)=>{
        const norm=normals[i][j];return s.vertex(sub(p,mul(norm,thickness)),mul(norm,-1));
      }));
      for(let i=1;i<m;i++)s.strip(back[i-1],back[i],false);
      function hem(i,j,u,v){
        const a=front[i][j],b=front[u][v],c=back[i][j],d=back[u][v],normal=unit(cross(sub(b.p,a.p),add(a.n,b.n)));
        const bevel=vert=>({p:vert.p,n:unit(add(normal,mul(vert.n,.32)))});
        s.strip([bevel(a),bevel(b)],[bevel(c),bevel(d)],false);
      }
      if(!wrapsDown)for(let j=1;j<n;j++){hem(0,j-1,0,j);hem(m-1,j,m-1,j-1);}
      if(!wrapsAcross)for(let i=1;i<m;i++){hem(i-1,n-1,i,n-1);hem(i,0,i-1,0);}
    }

    function finish() {
      return Object.fromEntries(Object.entries(data).map(([k,v])=>[k,new Float32Array(v)]));
    }
    return {tools:{ell,box,rod,ring,lathe,tube,plate,surface:grid},finish};
  }

  function define(slot,id,label,build,options={}) {
    if(typeof build!=='function')throw new Error('Missing geometry recipe for '+id);
    const key=slot+'/'+id;
    if(entries.has(key))throw new Error('Duplicate wardrobe accessory '+key);
    entries.set(key,{slot,id,label,build,options});
  }
  function get(slot,id) { return entries.get(slot+'/'+id); }
  function list(slot) { return Array.from(entries.values()).filter(entry=>!slot||entry.slot===slot); }
  function buildMesh(recipe) {
    const b=builder();
    recipe(b.tools);
    return b.finish();
  }
  // An office prop is authored at its working scale. Baking the chosen grip into
  // the cached hand mesh keeps WebGL, flat portraits and fitting thumbnails aligned.
  function fitGrip(shape, grip) {
    const turn = rotation(grip.angles);
    const {positions, normals} = shape;
    for (let i = 0; i < positions.length; i += 3) {
      const point = turn(sub(positions.subarray(i,i+3),grip.anchor));
      positions.set(add(mul(point,grip.scale),grip.offset),i);
      normals.set(turn(normals.subarray(i,i+3)),i);
    }
  }
  function mesh(slot,id) {
    const item=get(slot,id);if(!item)return null;
    const key=slot+'/'+id;
    let value=recent.get(key);
    if(value)recent.delete(key);
    else {
      value=buildMesh(item.build);
      if(item.options.grip) fitGrip(value,item.options.grip);
    }
    recent.set(key,value);
    // Five worn meshes plus recent choices. Browsing the entire catalogue does not retain all CPU buffers.
    while(recent.size>20)recent.delete(recent.keys().next().value);
    return value;
  }
  global.MoldyWardrobe={define,get,list,mesh,buildMesh,FINISH};
})(window);

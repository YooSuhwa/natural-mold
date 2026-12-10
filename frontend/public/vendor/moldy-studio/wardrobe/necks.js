/* Neckwear is cut on the same rounded cone as the jelly. x is screen right;
   the front of each collar is lowered so the chin clears it while talking. */
(function (wardrobe) {
  'use strict';
  const add = (id, name, build) => wardrobe.define('neck', id, name, build);
  const TAU = Math.PI * 2;
  const mix = (a, b, t) => a + (b - a) * t;
  function radius(y) {
    const slope = (.795 - .705) / .622;
    return (.795 - slope * (y + .35)) / Math.sqrt(1 - slope * slope);
  }
  function point(x, y, lift = 0) {
    const r = radius(y);
    return [x, y, Math.sqrt(Math.max(.001, r * r - x * x)) + lift];
  }
  function path(g, points, lift, r, color, material) {
    g.tube(points.map(([x,y]) => point(x,y,lift)), r, color, material);
  }
  function around(angle, backY, frontY, lift) {
    const z = Math.cos(angle), y = mix(backY, frontY, Math.pow((1 + z) / 2, 2.2));
    const r = radius(y) + lift;
    return [Math.sin(angle) * r, y, z * r];
  }
  function loop(g, backY, frontY, r, color, material) {
    const pts = Array.from({length:33}, (_, i) => around(i * TAU / 32, backY, frontY, .010));
    g.tube(pts, r, color, material);
  }
  // A cut-away collar terminates at the two fabric wings instead of running
  // a second line across their open V. The rear of the ribbon rests higher.
  function backBand(g, x, endY, r, color, lift = .021) {
    const start = Math.asin(x / (radius(endY) + lift));
    const pts = Array.from({length:33}, (_,i) => {
      const a = mix(start, TAU - start, i / 32);
      const y = endY + .052 * (Math.cos(start) - Math.cos(a));
      const surface = radius(y) + lift;
      return [surface * Math.sin(a), y, surface * Math.cos(a)];
    });
    g.tube(pts, r, color, 'fabric');
  }
  // Build a curved, softly puffed front panel from the upper and lower hems.
  function cloth(g, columns, color, lift = .025, puff = .023) {
    const rows = [];
    for (let j = 0; j <= 4; j++) {
      const t = j / 4;
      rows.push(columns.map(([x, top, bottom], i) => {
        const s = i / (columns.length - 1);
        return point(x, mix(top,bottom,t), lift + puff * Math.sin(Math.PI*t) * Math.sin(Math.PI*s));
      }));
    }
    g.surface(rows.reverse(), color, 'fabric', .018);
  }
  function patch(g, x, y, outline, depth, color, material, height = .045, rotation = 0) {
    g.plate(point(x,y,height), outline, depth, Math.min(.012, depth * .28), color, material, [0,0,rotation]);
  }

  add('regimental-tie', '줄무늬 넥타이', g => {
    backBand(g,.32,.147,.021,'#cfc1ac');
    for (const side of [-1,1]) {
      const wing=[[.016,.100,.056],[.081,.128,-.007],[.132,.139,.044],[.220,.144,.095],[.320,.157,.134]].map(([x,t,b])=>[side*x,t,b]);
      if (side<0) wing.reverse();
      cloth(g,wing,'#efe2ca',.029,.018);
    }
    const silk = '#3b557f', stripe = '#e7b48b';
    const tie=point(0,-.095,.040), printZ=tie[2]+.029;
    g.plate(tie,[[0,.16],[.040,.122],[.081,-.117],[.018,-.188],[-.070,-.137],[-.039,.102]],.057,.012,silk,'fabric',[0,0,-.07]);
    g.plate([.005,-.087,printZ],[[-.045,-.007],[.055,.037],[.059,.015],[-.050,-.030]],.006,.001,stripe,'fabric',[0,0,-.07]);
    g.plate([.014,-.163,printZ],[[-.048,-.018],[.066,.029],[.068,.012],[-.050,-.036]],.006,.001,stripe,'fabric',[0,0,-.07]);
    patch(g,-.006,.075,[[-.068,.044],[.067,.040],[.044,-.041],[.004,-.057],[-.041,-.041]],.077,'#455e85','fabric',.055,-.07);
  });

  add('gingko-bell','은행빛 방울', g => {
    loop(g,.145,.001,.030,'#a65b47','fabric');
    const c=point(0,-.147,.056);
    g.ring(point(0,-.048,.047),.037,.013,'#ad7e43','metal');
    g.ell(c,[.118,.112,.094],'#dbab57','metal');
    g.ring([c[0],c[1]-.002,c[2]],.106,.011,'#c29243','metal',[Math.PI/2,0,0],[1,.82,1]);
    g.ell([c[0]-.028,c[1]-.040,c[2]+.084],[.015,.018,.009],'#624731','matte');
    g.ell([c[0]+.028,c[1]-.040,c[2]+.084],[.015,.018,.009],'#624731','matte');
    g.tube([[c[0]-.028,c[1]-.041,c[2]+.086],[0,c[1]-.049,c[2]+.087],[c[0]+.029,c[1]-.040,c[2]+.086]],.006,'#75502e','matte');
  });

  add('berry-kerchief','산딸기 반다나', g => {
    const cols=[[-.55,.143,.120],[-.46,.143,.083],[-.33,.117,.023],[-.16,.104,-.093],[-.024,.107,-.207],[.025,.105,-.203],[.18,.109,-.096],[.36,.124,.014],[.49,.132,.085],[.54,.138,.111]];
    backBand(g,.53,.126,.024,'#af5454');
    cloth(g,cols,'#c46661',.033,.037);
    path(g,cols.slice(1,-1).map(([x,top,bottom])=>[x,mix(bottom,top,.22)]),.054,.010,'#f5cfab','fabric');
    g.ell(point(.435,.040,.035),[.069,.052,.050],'#aa5151','fabric',[0,.36,-.36]);
    patch(g,.458,-.037,[[-.038,.074],[.030,.056],[.052,-.066],[.015,-.037],[-.008,-.067]],.033,'#c46a62','fabric',.062,.14);
  });

  add('tideline-collar','물결 세일러 칼라', g => {
    const wing=[[.015,-.050,-.112],[.092,.049,-.119],[.198,.106,-.057],[.325,.154,.010],[.444,.167,.071],[.519,.162,.105]];
    backBand(g,.51,.138,.024,'#506c88');
    for (const side of [-1,1]) {
      const cols=wing.map(([x,t,b])=>[side*x,t,b]);if(side<0) cols.reverse();
      cloth(g,cols,'#46627c',.031,.021);
      path(g,cols.map(([x,t,b])=>[x,mix(b,t,.36)]),.060,.014,'#eedfbe','fabric');
    }
    g.ell(point(0,-.090,.065),[.049,.042,.035],'#d69677','fabric');
    patch(g,-.015,-.146,[[-.033,.045],[.015,.039],[.050,-.085],[.004,-.067],[-.027,-.093]],.032,'#dba588','fabric',.066,.14);
  });

  add('petal-collar','크림 꽃잎 칼라', g => {
    backBand(g,.506,.129,.022,'#d9bfd0');
    const wing=[[.012,.092,-.006],[.072,.129,-.084],[.137,.146,-.116],[.211,.155,-.105],[.257,.160,-.069],[.293,.165,-.021],[.349,.169,-.049],[.399,.167,-.034],[.455,.163,.007],[.514,.166,.086]];
    for(const side of [-1,1]) {
      const cols=wing.map(([x,t,b])=>[side*x,t,b]);if(side<0) cols.reverse();
      cloth(g,cols,'#f5e2d1',.031,.028);
      path(g,cols.map(([x,t,b])=>[x,mix(b,t,.105)]),.044,.010,'#d3aaab','fabric');
    }
    g.ell(point(0,.046,.067),[.042,.039,.025],'#b88386','ceramic');
  });

  add('river-pearls','조약돌 진주 목걸이', g => {
    loop(g,.150,-.087,.014,'#c2a381','fabric');
    for(let i=-11;i<=11;i++){
      const a=i*.129, c=around(a,.150,-.087,.027);
      const r=.061-.029*Math.min(1,Math.abs(a)/1.5);
      g.ell(c,[r*1.02,r*(.94+.055*Math.cos(i*2.1)),r*.86],i%3===0?'#edd8c5':'#f7ebd8','ceramic',[0,a,0]);
    }
  });

  add('desert-bolo','터키석 볼로타이', g => {
    const cord='#6e5345', brass='#ba9357';
    loop(g,.151,.052,.018,cord,'wood');
    path(g,[[-.14,.070],[-.070,.042],[-.014,.005],[-.042,-.106],[-.087,-.219]],.038,.016,cord,'wood');
    path(g,[[.14,.070],[.070,.042],[.014,.005],[.046,-.109],[.070,-.247]],.038,.016,cord,'wood');
    [[-.087,-.242,.24],[.071,-.269,-.18]].forEach(([x,y,a])=>g.ell(point(x,y,.040),[.020,.047,.020],brass,'metal',[0,0,-a]));
    g.ell(point(0,.011,.071),[.084,.105,.039],brass,'metal');
    g.ell(point(0,.012,.101),[.063,.081,.030],'#58a59e','ceramic');
    path(g,[[-.024,.066],[-.005,.019],[.024,-.005],[.033,-.043]],.132,.005,'#78b8ac','ceramic');
  });

  add('comet-medal','혜성 완주 메달', g => {
    const blue='#55788c', seam='#d9bc85';
    backBand(g,.464,.111,.018,blue);
    for(const side of [-1,1]){
      const cols=[[.015,-.073,-.108],[.092,.001,-.067],[.210,.076,-.002],[.336,.110,.064],[.465,.127,.099]].map(([x,t,b])=>[side*x,t,b]);
      if(side<0)cols.reverse();
      cloth(g,cols,blue,.032,.012);
      path(g,cols.map(([x,t,b])=>[x,mix(b,t,.32)]),.055,.008,seam,'fabric');
    }
    g.ring(point(0,-.105,.052),.023,.009,'#b69355','metal');
    const c=point(0,-.222,.049);
    g.ell(c,[.115,.117,.036],'#c59b58','metal');
    g.ring([0,c[1],c[2]+.021],.092,.008,'#e0be77','metal');
    patch(g,0,-.218,[[0,.067],[.012,.028],[.050,.043],[.027,.011],[.062,-.007],[.022,-.014],[.028,-.057],[-.002,-.024],[-.037,-.060],[-.022,-.012],[-.060,.004],[-.019,.018]],.015,'#f1d492','metal',.094,-.13);
  });

  add('library-pass','도서관 출입증', g => {
    const strap='#688775';
    backBand(g,.406,.122,.019,strap);
    path(g,[[-.406,.122],[-.285,.072],[-.128,-.022],[-.056,-.090],[-.009,-.105],[.096,-.050],[.241,.052],[.406,.122]],.032,.019,strap,'fabric');
    const x=-.01, y=-.218;
    g.box(point(x,y,.049),[.134,.096,.024],.019,'#61867a','rubber',[0,0,-.065]);
    g.box(point(x,y,.077),[.120,.081,.012],.014,'#efdfb7','matte',[0,0,-.065]);
    const cardFront=point(x,y,.077)[2]+.012, twist=-.065;
    const print=(dx,dy)=>[x+dx*Math.cos(twist)-dy*Math.sin(twist),y+dx*Math.sin(twist)+dy*Math.cos(twist),cardFront+.001];
    g.ell(print(-.054,.016),[.035,.032,.004],'#bb7768','matte',[0,0,twist]);
    g.ell(print(-.054,-.028),[.045,.019,.004],'#bb7768','matte',[0,0,twist]);
    g.tube([print(.016,.023),print(.086,.023)],.006,'#597768','matte');
    g.tube([print(.016,-.002),print(.068,-.002)],.0045,'#a1a78e','matte');
    g.box(point(-.006,-.103,.061),[.022,.023,.014],.006,'#b2aaa0','metal');
  });

  add('poppy-pin','양귀비 꽃 브로치', g => {
    const x=-.27, y=-.023, c=point(x,y,.047);
    path(g,[[x+.102,y-.193],[x+.035,y-.121],[x,y]],.038,.015,'#738263','metal');
    g.ell(point(x+.081,y-.123,.046),[.069,.032,.019],'#859574','leaf',[0,-.18,.58]);
    for(let i=0;i<4;i++) {
      const a=i*Math.PI/2+.34,dx=Math.cos(a)*.060,dy=Math.sin(a)*.050;
      g.ell([c[0]+dx,c[1]+dy,c[2]+.025],[.080,.058,.025],i%2?'#ce7371':'#de8780','ceramic',[0,-.24,a+.22]);
    }
    g.ell([c[0],c[1],c[2]+.060],[.040,.039,.022],'#685956','ceramic');
    g.ell([c[0]-.006,c[1]+.003,c[2]+.078],[.018,.017,.008],'#d5b574','metal');
  });

  // On a jelly body there are no shoulders or clavicle. The back passes around the
  // widest section; the front of each strap terminates at the actual buckle or lug.
  function rearCord(g, radius, color, finish, sideHeight) {
    const points = [];
    for (let i = 0; i <= 16; i++) {
      const a = 1.12 + (2 * Math.PI - 2.24) * i / 16;
      const y = sideHeight + 0.065 * (1 - Math.cos(a));
      const r = point(0, y, 0.016)[2];
      points.push([r * Math.sin(a), y, r * Math.cos(a)]);
    }
    g.tube(points, radius, color, finish);
    return [points[points.length - 1], points[0]];
  }
  function straps(g, left, right, color, radius, finish = 'fabric', sideHeight = .114) {
    const ends = rearCord(g,radius,color,finish,sideHeight);
    [left,right].forEach((lug, i) => {
      const start = ends[i], route = [start];
      for (let k = 1; k < 6; k++) {
        const t = k / 6, x = start[0] + (lug[0] - start[0]) * t;
        const y = start[1] + (lug[1] - start[1]) * t - 0.025 * Math.sin(Math.PI*t);
        route.push(point(x,y,0.017+(lug[2]-point(lug[0],lug[1])[2]-0.017)*Math.pow(t,3)));
      }
      route.push(lug); g.tube(route,radius,color,finish);
    });
  }

  add('film-camera','필름 카메라', g => {
    const y=-0.145, z=point(0,y,0.048)[2], lensY=y-0.012;
    straps(g,[-.193,y+.077,z],[.193,y+.077,z],'#745d51',.017,'fabric');
    g.box([0,y,z],[.222,.127,.063],.034,'#427773','matte');
    g.box([0,y+.082,z+.006],[.224,.043,.068],.023,'#efe0c3','metal');
    g.box([-.128,y+.083,z+.075],[.047,.019,.007],.006,'#3b5555','lens');
    g.rod([.132,y+.115,z],[.132,y+.151,z],.032,.029,'#995544','metal');
    g.lathe([.015,lensY,z+.071],[[.078,-.008],[.094,.002],[.098,.012],[.087,.024],[.090,.046],[.082,.054]],'#343f45','rubber',[Math.PI/2,0,0]);
    g.ring([.015,lensY,z+.125],.069,.006,'#d2ae76','metal');
    g.ell([.015,lensY,z+.122],[.063,.063,.013],'#426976','lens');
    g.ell([-.005,lensY+.022,z+.136],[.015,.007,.002],'#dce9d7','ceramic',[0,0,.45]);
  });

  add('field-binoculars','탐조 쌍안경', g => {
    const z=point(0,-.13,.075)[2], y=-.133, tilt=-.61;
    straps(g,[-.14,-.025,z],[.14,-.025,z],'#685940',.017);
    for (const side of [-1,1]) {
      const x=side*.104;
      const prism=[[.076,-.14],[.087,-.12],[.084,-.068],[.065,.015],[.050,.036],[.049,.097],[.055,.107],[.053,.129]];
      g.lathe([x,y,z],prism,'#426768','matte',[tilt,0,0]);
      g.lathe([x,y,z],[[.078,-.142],[.086,-.134],[.086,-.119],[.081,-.116]],'#a78656','metal',[tilt,0,0]);
      g.lathe([x,y,z],[[.050,.085],[.058,.091],[.058,.116],[.054,.126]],'#37464c','rubber',[tilt,0,0]);
      g.ell([x,y-.146*Math.cos(tilt),z-.146*Math.sin(tilt)],[.066,.010,.066],'#497988','ceramic',[tilt,0,0]);
    }
    g.box([0,y+.015,z+.007],[.087,.025,.027],.017,'#5e736c','metal');
    g.lathe([0,y+.045,z+.026],[[.022,-.025],[.032,-.021],[.032,.016],[.021,.027]],'#aa915f','metal');
  });

  add('postal-satchel','우편 배달 가방', g => {
    const cx=-.19,cy=-.213,cz=point(cx,cy,.057)[2],yaw=-.24;
    const pos=(x,y,z)=>[cx+x*Math.cos(yaw)+z*Math.sin(yaw),cy+y,cz-x*Math.sin(yaw)+z*Math.cos(yaw)];
    straps(g,pos(-.180,.102,0),pos(.180,.102,0),'#a35c3c',.029);
    g.box(pos(0,0,0),[.216,.150,.055],.046,'#a76141','matte',[0,yaw,0]);
    g.plate(pos(0,.041,.059),[[-.201,.08],[-.201,-.025],[-.183,-.058],[-.052,-.108],[.020,-.115],[.182,-.059],[.203,-.03],[.201,.08]],.025,.011,'#cf8850','matte',[0,yaw,0]);
    g.box(pos(.012,-.066,.080),[.029,.058,.012],.009,'#6d483a','fabric',[0,yaw,0]);
    g.box(pos(.012,-.052,.097),[.036,.023,.006],.009,'#d6ae64','metal',[0,yaw,0]);
    for(const side of [-1,1]) {
      g.ring(pos(side*.178,.111,.002),.024,.006,'#cda764','metal',[0,yaw,0]);
    }
  });

  add('watercolour-apron','물감 앞치마', g => {
    const z=point(0,-.145,.036)[2], y=-.15;
    straps(g,point(-.107,.130,.042),point(.107,.130,.042),'#c99865',.018,'fabric',.218);
    const sections=[[-.380,.229],[-.354,.249],[-.289,.250],[-.141,.234],[-.071,.210],[-.051,.182],[.035,.145],[.111,.132],[.136,.116]];
    function bibPoint(x,h,width,extra=0){
      const u=x/width;
      return point(x,h,.028+.018*(1-u*u)+.012*Math.cos(u*8)*Math.max(0,-h/.38)+extra);
    }
    const rows=sections.map(([h,width],j)=>Array.from({length:11},(_,i)=>{
      const u=(i-5)/5,hem=j<2?.010*u*u+.006*Math.sin(u*5):0;
      return bibPoint(u*width,h+hem,width);
    }));
    g.surface(rows,'#658d99','fabric',.014);
    g.plate([.01,y-.101,z+.046],[[-.121,.067],[.121,.067],[.11,-.058],[.086,-.080],[-.081,-.080],[-.108,-.050]],.025,.008,'#91aca9','fabric');
    path(g,[[-.107,.124],[-.053,.122],[.007,.122],[.060,.123],[.111,.124]],.054,.005,'#bfbd9b','fabric');
    // Both handles tuck into the open pocket, then follow the slope of the bib.
    const ferrule=bibPoint(-.052,y+.121,.17,.013), tip=bibPoint(-.048,y+.149,.16,.014);
    g.rod([-.069,-.225,z+.039],ferrule,.010,.012,'#d19b56','wood');
    g.rod(ferrule,tip,.013,.018,'#dfc8a1','metal');
    g.ell(bibPoint(-.046,y+.161,.16,.016),[.019,.031,.013],'#a85a58','matte',[0,0,-.12]);
    g.rod([.003,-.223,z+.039],bibPoint(.069,y+.14,.16,.011),.009,.011,'#e4b776','wood');
    g.ell(bibPoint(.073,y+.15,.16,.013),[.018,.029,.013],'#696983','fabric',[0,0,-.35]);
    [[.155,.012,.022,.234,'#df9d7a'],[.124,.038,.012,.224,'#ecd09a'],[-.169,-.147,.016,.25,'#d3bec7']]
      .forEach(([x,yy,r,w,c])=>g.ell(bibPoint(x,yy+y,w,.003),[r,r*.84,.005],c,'matte',[0,.35*x/w,0]));
  });

  add('moon-locket','초승달 로켓', g => {
    const x=.012,y=-.149,z=point(x,y,.055)[2];
    straps(g,[x-.037,y+.131,z],[x+.003,y+.142,z],'#aa895c',.011,'metal');
    const crescent=[[-.011,.144],[-.073,.126],[-.119,.086],[-.141,.022],[-.138,-.043],[-.109,-.099],[-.052,-.140],[.013,-.149],[.083,-.129],[.124,-.091],[.146,-.040],[.098,-.063],[.047,-.065],[-.003,-.046],[-.042,-.004],[-.052,.044],[-.042,.093]];
    g.plate([x,y,z],crescent,.047,.009,'#d6a552','metal');
    g.ring([x-.016,y+.133,z],.021,.006,'#c69d62','metal');
    const star=[[0,.054],[.014,.015],[.048,0],[.014,-.014],[0,-.054],[-.014,-.014],[-.048,0],[-.014,.015]];
    g.plate([x+.046,y+.021,z+.024],star,.024,.004,'#8da5bd','ceramic',[0,0,-.10]);
    g.rod([x-.031,y+.119,z+.013],[x+.050,y+.064,z+.020],.006,.006,'#b28b50','metal');
  });

  add('clinic-stethoscope','청진기', g => {
    const ends=rearCord(g,.020,'#548184','rubber',.112);
    g.tube([ends[0],point(-.52,.135,.018),point(-.426,.039,.019),point(-.399,-.111,.019),point(-.334,-.208,.022),point(-.244,-.213,.023),point(-.178,-.148,.023)],.021,'#548184','rubber');
    path(g,[[-.178,-.15],[-.145,-.082],[-.137,.008],[-.145,.080]],.025,.015,'#bcaa8b','metal');
    path(g,[[-.178,-.15],[-.214,-.060],[-.23,.028],[-.223,.099]],.026,.015,'#bcaa8b','metal');
    for (const [x,y] of [[-.145,.081],[-.223,.100]]) g.ell(point(x,y,.029),[.026,.032,.024],'#3e565a','rubber');
    g.tube([ends[1],point(.513,.086,.019),point(.419,.032,.020),point(.290,-.064,.022),point(.244,-.129,.025),point(.242,-.191,.032)],.021,'#548184','rubber');
    const z=point(.241,-.218,.039)[2];
    g.ell([.241,-.218,z],[.091,.091,.038],'#b7ae97','metal',[0,.27,0]);
    g.ell([.247,-.218,z+.028],[.071,.074,.022],'#e8ddbe','ceramic',[0,.27,0]);
    g.ell([.251,-.215,z+.047],[.042,.044,.008],'#98afaa','matte',[0,.27,0]);
  });

  add('climb-carabiner','등반 카라비너', g => {
    const x=-.019,y=-.173,z=point(x,y,.055)[2];
    straps(g,[x-.053,.107,z-.02],[x+.050,.102,z-.02],'#aa754e',.017,'fabric');
    g.box([x,.069,z-.012],[.049,.098,.014],.018,'#d98159','fabric',[0,0,-.13]);
    const xy=[[-.051,.144],[-.083,.134],[-.119,.066],[-.098,-.034],[-.055,-.121],[-.004,-.143],[.046,-.125],[.087,-.085],[.108,-.048],[.106,-.024]];
    g.tube(xy.map(([a,b])=>[x+a,y+b,z+.028]),.027,'#568283','metal');
    g.tube([[x-.051,y+.144,z+.028],[x+.021,y+.151,z+.028],[x+.066,y+.11,z+.028],[x+.075,y+.062,z+.028]],.027,'#568283','metal');
    g.rod([x+.075,y+.070,z+.03],[x+.105,y-.031,z+.03],.018,.018,'#e4c392','metal');
    g.rod([x+.084,y+.047,z+.03],[x+.10,y+.004,z+.03],.024,.024,'#ad8d62','metal');
    g.box([x-.017,.113,z+.009],[.027,.007,.003],.003,'#efdbae','fabric',[0,0,-.13]);
  });

  add('scallop-pendant','가리비 목걸이', g => {
    const x=0,y=-.147,z=point(x,y,.055)[2];
    straps(g,[-.089,y+.083,z],[.089,y+.082,z],'#bd9a79',.012,'fabric');
    const scallop=[[-.035,-.104],[-.073,-.083],[-.142,.007],[-.148,.043],[-.135,.062],[-.117,.072],[-.109,.104],[-.083,.117],[-.062,.110],[-.045,.135],[-.019,.139],[0,.13],[.026,.139],[.052,.131],[.065,.111],[.091,.117],[.112,.103],[.118,.079],[.142,.066],[.153,.040],[.145,.010],[.074,-.082],[.041,-.104]];
    g.plate([x,y,z],scallop,.046,.007,'#e1a39c','ceramic');
    for(const [dx,dy] of [[-.122,.059],[-.080,.103],[-.024,.122],[.035,.119],[.093,.103],[.132,.054]]){
      g.tube([[x+dx*.14,y-.075,z+.024],[x+dx*.55,y-.018+dy*.32,z+.040],[x+dx,y+dy,z+.023]],.008,'#f6c9ae','ceramic');
    }
    g.ell([x,y-.097,z+.023],[.042,.024,.012],'#d3a771','metal');
    g.ell([x,y-.109,z+.035],[.020,.020,.017],'#f4dfc4','ceramic');
  });

  add('pocket-watch','회중시계', g => {
    const x=-.099,y=-.152,z=point(x,y,.060)[2];
    straps(g,[x-.030,.075,z],[x+.030,.075,z],'#9c784c',.012,'metal');
    g.ring([x,.044,z],.043,.010,'#c2975a','metal');
    g.rod([x,y+.104,z],[x,y+.158,z],.018,.025,'#a88256','metal');
    g.lathe([x,y,z],[[.112,-.022],[.135,-.015],[.139,.009],[.132,.028],[.119,.034]],'#c09a5f','metal',[Math.PI/2,0,0]);
    g.ell([x,y,z+.028],[.115,.115,.011],'#eee0bf','ceramic');
    for(let i=0;i<4;i++){
      const a=i*Math.PI/2,xx=x+.09*Math.sin(a),yy=y+.09*Math.cos(a);
      g.box([xx,yy,z+.039],[.006,.012,.003],.003,'#756759','matte',[0,0,-a]);
    }
    g.rod([x,y,z+.046],[x-.048,y+.035,z+.046],.008,.006,'#54666a','metal');
    g.rod([x,y,z+.047],[x+.062,y+.047,z+.047],.007,.004,'#54666a','metal');
    g.ell([x,y,z+.048],[.013,.013,.007],'#a97a54','metal');
  });

  add('honey-sling','꿀단지 주머니', g => {
    const x=.022,y=-.215,z=point(x,y,.095)[2];
    straps(g,[x-.094,-.098,z],[x+.091,-.101,z],'#956b47',.017,'fabric');
    g.lathe([x,y,z],[[.076,-.109],[.104,-.100],[.119,-.085],[.122,-.038],[.126,.031],[.116,.083],[.087,.102],[.084,.128]],'#c78d47','ceramic');
    g.lathe([x,y,z],[[.087,.089],[.113,.093],[.112,.108],[.090,.142],[.045,.155]],'#e4bd77','fabric');
    g.ring([x,y+.103,z],.102,.009,'#97623d','fabric',[Math.PI/2,0,0]);
    g.ell([x,y-.016,z+.119],[.077,.052,.013],'#f2ddae','matte');
    g.ell([x,y-.020,z+.132],[.028,.014,.008],'#95764c','matte',[0,0,-.30]);
    g.ell([x-.011,y+.001,z+.132],[.013,.017,.005],'#c4d7ce','ceramic',[0,0,.49]);
    g.ell([x+.009,y+.001,z+.132],[.013,.016,.005],'#c4d7ce','ceramic',[0,0,-.52]);
  });

})(window.MoldyWardrobe);

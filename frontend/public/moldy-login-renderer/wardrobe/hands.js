/* Hand props are built in wrist coordinates. The palm and thumb stay in front of the grip. */
(function(W){
  'use strict';
  function add(id, label, build) { W.define('hand', id, label, build); }

  add('field-journal', '책갈피 수첩', function (g) {
    // The boards overhang the warm page block. The spine sits on the free edge.
    const centre = [-.124, .092];
    const cover = '#498b80', edge = '#366f68', paper = '#f5e7c9';
    g.box([centre[0], centre[1], .225], [.188, .222, .017], .015, cover, 'fabric');
    g.box([-.117, .093, .256], [.176, .207, .024], .018, paper, 'matte');
    g.box([centre[0], centre[1], .292], [.188, .222, .016], .014, cover, 'fabric');
    g.box([-.297, .092, .259], [.019, .219, .049], .017, edge, 'fabric');
    g.box([.008, .092, .313], [.013, .217, .007], .006, '#e0af72', 'fabric');
    g.plate([-.190, -.138, .265], [[-.017,.043],[.017,.043],[.017,-.042],[.001,-.026],[-.017,-.042]], .012, .004, '#d77969', 'fabric');
    g.box([-.181,.190,.312], [.069,.034,.005], .005, '#f1dfbc', 'matte');
    g.rod([-.225,.193,.319],[-.148,.193,.319],.004,.004,edge,'matte');
  });

  add('fountain-pen', '잉크 만년필', function (g) {
    // A tapered gold nib and a visible ink slit read differently from the existing pencil.
    const point = h => [.045 - h * .34, .016 + h, .254 + h * .060];
    const shaft = (a,b,rA,rB,hex,finish) => g.rod(point(a),point(b),rA,rB,hex,finish);
    const enamel = '#344f65', gold = '#e7ba74';
    shaft(-.245,-.179,.030,.047,enamel,'ceramic');
    shaft(-.184,.236,.047,.044,enamel,'ceramic');
    shaft(-.191,-.169,.049,.050,gold,'metal');
    shaft(.219,.246,.047,.046,gold,'metal');
    shaft(.244,.347,.044,.030,'#394b4d','rubber');
    shaft(.344,.377,.031,.044,gold,'metal');
    const nib = point(.424);
    g.plate([nib[0],nib[1],nib[2]+.003], [[-.031,-.073],[.031,-.073],[.051,-.014],[.040,.030],[.001,.136],[-.042,.028],[-.051,-.015]], .041, .007, gold,'metal',[0,0,.328]);
    const slit = h => { const q=point(h);return [q[0],q[1],nib[2]+.026]; };
    g.tube([slit(.420),slit(.478),slit(.546)],.0048,'#6e5843','matte');
    g.ell(slit(.421),[.009,.010,.005],'#59514c','matte');
  });

  add('paint-palette', '나무 팔레트', function (g) {
    // The inward curve on the hand side makes a thumb rest.
    const perimeter = [[-.222,.017],[-.219,.083],[-.178,.144],[-.099,.176],[-.011,.176],
      [.074,.156],[.135,.119],[.177,.065],[.182,.020],[.168,-.008],[.127,-.017],
      [.096,-.038],[.087,-.067],[.101,-.100],[.091,-.133],[.046,-.153],[-.012,-.160],
      [-.100,-.147],[-.171,-.107],[-.210,-.053]];
    g.plate([-.111,.100,.265],perimeter,.050,.013,'#c49365','wood');
    const dabs = [[-.248,.127,'#e48776'],[-.198,.199,'#edbd67'],[-.111,.223,'#e8ddae'],[-.032,.198,'#76aaaa']];
    dabs.forEach(([x,y,c],i) => g.ell([x,y,.301],[.036,.027,.017],c,'ceramic',[0,0,.32-i*.18]));
    g.ell([-.132,.063,.296],[.035,.017,.009],'#b37b58','wood',[0,0,-.2]);
  });

  add('paper-fan', '접이식 부채', function (g) {
    const hinge = [-.043,-.028,.245], sectors = 9, a0 = -1.08, a1 = 1.05;
    const paper = ['#e8bbad','#f0ccbb'], ribs = '#bc9170';
    function onArc(angle, radius) { return [Math.sin(angle)*radius, Math.cos(angle)*radius]; }
    function foldPoint(angle,radius,ridge) {
      const [x,y]=onArc(angle,radius);
      return [hinge[0]+x,hinge[1]+y,hinge[2]+.006+ridge*.094*radius];
    }
    for (let i=0; i<sectors; i++) {
      const a=a0+(a1-a0)*i/sectors, b=a0+(a1-a0)*(i+1)/sectors, c=(a+b)/2;
      // Each paper crease has a mountain and a valley that fan out from the pivot.
      for (const [aa,bb,ra,rb,dye] of [[a,c,0,1,paper[0]],[c,b,1,0,paper[1]]]) {
        g.surface([.117,.262,.387].map(r=>[foldPoint(aa,r,ra),foldPoint(bb,r,rb)]),dye,'matte',.006);
      }
    }
    for (let i=0; i<=sectors; i++) {
      const angle = a0+(a1-a0)*i/sectors, tip = onArc(angle,.381);
      g.rod(hinge,[hinge[0]+tip[0],hinge[1]+tip[1],hinge[2]+.013],(i === 0 || i === sectors) ? .012 : .008,.006,ribs,'wood');
    }
    g.rod(hinge,[.075,-.085,.232],.020,.019,ribs,'wood');
    g.ell([hinge[0],hinge[1],.268],[.018,.018,.008],'#d8b472','metal');
  });

  add('pocket-cassette', '포켓 카세트', function (g) {
    const rose='#c88478', rim='#edcab3', dark='#485659', axle='#626b67';
    g.box([-.117,.108,.235],[.168,.196,.055],.039,rose,'ceramic');
    g.box([-.117,.103,.287],[.155,.176,.012],.022,rim,'rubber');
    g.box([-.117,.104,.299],[.148,.169,.009],.019,rose,'ceramic');
    // A recessed window reveals the two spools and the dark ribbon between them.
    g.box([-.132,.178,.309],[.116,.058,.006],.014,dark,'rubber');
    g.box([-.132,.172,.318],[.067,.013,.004],.002,'#8a6759','matte');
    for (const x of [-.197,-.068]) {
      g.ring([x,.180,.323],.030,.009,'#f1d8ae','matte');
      g.ell([x,.180,.318],[.013,.013,.006],axle,'metal');
    }
    g.box([-.136,.082,.313],[.095,.009,.003],.003,'#eed4b6','matte');
    g.box([-.202,.311,.241],[.027,.014,.028],.008,'#b8bdb2','metal');
    g.box([-.136,.314,.241],[.027,.018,.028],.008,'#73827f','rubber');
    g.box([-.076,.311,.241],[.019,.013,.028],.007,'#b8bdb2','metal');
    g.ring([.009,.298,.238],.015,.005,'#53615f','metal',[Math.PI/2,0,0]);
  });

  add('wooden-stamp', '나무 도장', function (g) {
    // The fingers close around the neck. The forward pitch exposes the turned
    // shoulder in front view, and the raised signet is visible from underneath.
    const center = [-.054,.064,.281], pitch = .24, tilt = .26;
    const rot = [pitch,0,tilt];
    const maple = '#cc9663', brass = '#c49f64', rubber = '#454139';
    g.lathe(center,[[.062,-.092],[.061,-.067],[.052,-.048],[.046,-.018],[.044,.009],
      [.047,.037],[.059,.062],[.081,.086],[.103,.115],[.114,.141],[.116,.165],
      [.113,.183],[.102,.203],[.085,.218],[.063,.228],[.032,.235],[0,.237]],maple,'wood',rot);
    g.lathe(center,[[.053,-.095],[.075,-.095],[.081,-.090],[.081,-.085],[.076,-.081],
      [.075,-.069],[.080,-.065],[.080,-.061],[.075,-.057],[.059,-.057]],brass,'brass',rot);
    g.lathe(center,[[.157,-.176],[.181,-.175],[.191,-.169],[.195,-.158],[.195,-.136],
      [.192,-.131],[.187,-.128],[.189,-.122],[.187,-.116],[.177,-.108],[.152,-.099],
      [.110,-.093],[.069,-.089]],maple,'wood',rot);
    // A narrow turning-line sits in the recess between the shoulder and rolled rim.
    g.lathe(center,[[.188,-.131],[.190,-.130],[.188,-.128],[.188,-.126]],'#9e724d','wood',rot);
    g.lathe(center,[[0,-.209],[.166,-.209],[.179,-.205],[.183,-.197],[.183,-.177],
      [.179,-.173],[.163,-.172]],rubber,'rubber',rot);

    const cos = Math.cos, sin = Math.sin;
    function diePoint(x,z) {
      const y = -.210*cos(pitch)-z*sin(pitch);
      return [center[0]+x*cos(tilt)-y*sin(tilt),center[1]+x*sin(tilt)+y*cos(tilt),
        center[2]-.210*sin(pitch)+z*cos(pitch)];
    }
    const raised = '#36574b';
    const rim = Array.from({length:33},(_,i) => {
      const angle = (i%32)*Math.PI/16;
      return diePoint(.144*cos(angle),.144*sin(angle));
    });
    g.tube(rim,.006,raised,'rubber');
    const relief = points => g.tube(points.map(([x,z]) => diePoint(x,z)),.008,raised,'rubber');
    relief([[-.012,-.087],[.004,-.050],[.007,-.012],[-.015,.024]]);
    relief([[.005,-.021],[.028,.033],[.081,.061],[.088,.060],[.065,.016],[.005,-.021]]);
    relief([[.004,-.011],[-.020,.047],[-.076,.068],[-.079,.061],[-.052,.015],[.004,-.011]]);
  });

  add('folding-rule', '접는 나무 자', function (g) {
    const pivots = [[.075,-.178],[-.067,.327],[-.236,.090],[-.298,.288]];
    const shades = ['#d1a36a','#ddba7e','#d8ae72'];
    for (let i=0; i<3; i++) {
      const a=pivots[i], b=pivots[i+1], dx=b[0]-a[0], dy=b[1]-a[1], len=Math.hypot(dx,dy);
      const nx=dy/len, ny=-dx/len, z=.242+i*.020;
      g.box([(a[0]+b[0])/2,(a[1]+b[1])/2,z],[.032,len/2+.013,.011],.010,shades[i],'wood',[0,0,-Math.atan2(dx,dy)]);
      const count=Math.max(3,Math.round(len/.043));
      for(let j=1;j<count;j++){
        const f=j/count, x=a[0]+dx*f, y=a[1]+dy*f, tick=j % 2 ? .011 : .003;
        g.rod([x+nx*tick,y+ny*tick,z+.013],[x+nx*.024,y+ny*.024,z+.013],.003,.003,'#785e45','matte');
      }
      if(i>0) g.ell([a[0],a[1],z+.017],[.018,.018,.007],'#997c55','metal');
    }
  });

  add('tape-cutter', '테이프 커터', function (g) {
    const peach='#d09481', core='#e8c598', hardware='#829496';
    const wall=[[-.240,-.097],[-.229,.012],[-.209,.090],[-.182,.118],[-.144,.115],
      [-.123,.087],[-.128,.027],[-.106,-.006],[.057,.003],[.104,.068],[.114,.082],
      [.153,.079],[.151,-.055],[.130,-.099],[-.191,-.105]];
    // The cut-away cradle and hollow reel are distinct in profile, even at thumbnail size.
    g.plate([-.075,.090,.270],wall,.105,.014,peach,'rubber');
    const hub=[-.215,.194,.284];
    g.lathe(hub,[[.064,-.061],[.116,-.061],[.128,-.048],[.128,.040],[.119,.053],
      [.064,.053],[.059,.045],[.059,-.049],[.064,-.061]],'#e6c78a','matte',[Math.PI/2,0,0]);
    g.ring([hub[0],hub[1],hub[2]+.054],.065,.008,core,'matte');
    g.rod([-.187,.316,.284],[.056,.168,.284],.008,.008,'#ead6a5','matte');
    g.box([.056,.168,.273],[.025,.010,.057],.005,hardware,'metal',[0,0,.10]);
    g.box([-.105,-.007,.268],[.165,.011,.052],.006,'#a17365','rubber');
  });

  add('watering-can', '정원 물뿌리개', function (g) {
    var enamel = '#75b6aa', shade = '#447e78', rim = '#b7d9c7';
    g.lathe([-.164,-.012,.31], [[0,-.132],[.121,-.132],[.151,-.12],[.160,-.093],[.153,.055],[.123,.104],[.102,.117],[.096,.124],[.082,.118],[.082,.095],[.085,.076]], enamel, 'ceramic');
    g.ell([-.164,.069,.31],[.086,.009,.086],shade,'matte');
    g.ring([-.164,.108,.31],.092,.008,rim,'ceramic',[Math.PI/2,0,0]);
    g.rod([-.264,-.031,.305],[-.325,.047,.303],.050,.031,enamel,'ceramic');
    g.rod([-.318,.042,.303],[-.398,.154,.303],.034,.026,enamel,'ceramic');
    g.ell([-.403,.153,.303],[.069,.020,.052],rim,'ceramic',[.22,0,.52]);
    g.tube([[-.069,.07,.258],[-.044,.116,.251],[.014,.133,.242],[.073,.105,.232],[.083,.046,.225],[.056,-.021,.225],[.001,-.061,.245],[-.046,-.060,.269]],.024,enamel,'ceramic');
  });

  add('tulip-bouquet', '튤립 꽃다발', function (g) {
    var kraft = '#d4a772', lightPaper = '#efd2a0', stem = '#538965';
    var blooms = [[-.172,.281,.253,'#e9988c','#f8baaa'],[-.055,.345,.228,'#e8b563','#f5d486'],[.067,.275,.245,'#c77f99','#eaa3ac']];
    blooms.forEach(function (b) {
      var x=b[0], y=b[1], z=b[2];
      g.rod([.038,-.074,.24],[x,y-.024,z],.011,.010,stem,'leaf');
      g.ell([x,y,z],[.062,.077,.050],b[3],'matte');
      g.ell([x-.026,y+.018,z+.015],[.036,.072,.042],b[4],'matte',[0,0,.31]);
      g.ell([x+.026,y+.022,z+.030],[.036,.067,.029],b[3],'matte',[-.15,0,-.28]);
    });
    g.plate([-.154,.20,.235],[[-.082,.094],[-.031,.082],[.052,-.065],[.028,-.082],[-.043,.008]],.026,.008,'#739d64','leaf');
    g.plate([.103,.175,.21],[[-.042,-.066],[-.04,.0],[.067,.094],[.05,.028],[.002,-.058]],.02,.008,'#5e9268','leaf');
    g.plate([-.018,.084,.250],[[-.143,.102],[-.095,.14],[.11,.104],[.156,.048],[.082,-.16],[.018,-.182]],.047,.008,kraft,'matte');
    g.plate([-.014,.069,.293],[[-.137,.103],[-.054,.083],[.104,-.105],[.075,-.144],[.025,-.158]],.014,.005,lightPaper,'matte');
    g.tube([[-.002,-.002,.303],[.045,-.016,.321],[.082,-.014,.30],[.105,.000,.258]],.009,'#b97062','fabric');
  });

  add('trail-map', '접이식 산책 지도', function (g) {
    var panels=[[-.219,.274,-.34,'#e4e4b6'],[-.083,.274,.34,'#f0e9c8'],[.053,.274,-.34,'#e7e5b9']];
    var edge=[[-.074,-.136],[.073,-.123],[.073,.127],[-.074,.138]];
    panels.forEach(function (p,j) {
      var c=[p[0],.103,p[1]], angle=p[2], cs=Math.cos(angle),sn=Math.sin(angle);
      function pt(x,y,z) {return [c[0]+x*cs+z*sn,c[1]+y,c[2]-x*sn+z*cs];}
      function patch(outline,dz,col) {g.plate(pt(0,0,dz),outline,.003,.001,col,'matte',[0,angle,0]);}
      g.plate(c,edge,.019,.004,p[3],'matte',[0,angle,0]);
      var heights=[[-.029,-.045,.02,.008],[.008,-.012,.057,.024],[.024,-.002,-.043,-.036]][j];
      patch([[-.072,-.13],[.072,-.12],[.072,heights[3]],[.024,heights[2]],[-.036,heights[1]],[-.072,heights[0]]],.011,'#90c2c1');
      var track=[[-.073,.095],[-.031,.066],[.024,.086],[.073,.055]];
      if(j===1) track=[[-.073,.055],[-.026,.036],[.014,.096],[.073,.081]];
      if(j===2) track=[[-.073,.081],[-.038,.037],[.022,.054],[.052,.079]];
      g.tube(track.map(function(t){return pt(t[0],t[1],.015);}),.0065,'#be8166','matte');
      if(j===2) g.ell(pt(.048,.077,.019),[.014,.014,.007],'#ba6052','matte',[0,angle,0]);
    });
  });

  add('sealed-letter', '밀랍 봉인 편지', function (g) {
    var rotation=[-.07,-.16,.14], center=[-.122,.107,.282];
    // Local coordinates keep the folded seams, seal and embossed leaf on the same paper surface.
    function at(x,y,z) {
      var a=y*Math.cos(rotation[0])-z*Math.sin(rotation[0]);
      var b=y*Math.sin(rotation[0])+z*Math.cos(rotation[0]);
      var c=x*Math.cos(rotation[1])+b*Math.sin(rotation[1]);
      return [center[0]+c*Math.cos(rotation[2])-a*Math.sin(rotation[2]),
        center[1]+c*Math.sin(rotation[2])+a*Math.cos(rotation[2]),
        center[2]-x*Math.sin(rotation[1])+b*Math.cos(rotation[1])];
    }
    function paper(x,y,z,shape,d,bev,c,finish) {g.plate(at(x,y,z),shape,d,bev,c,finish||'matte',rotation);}
    var shell=[[-.218,-.119],[-.202,-.131],[.201,-.131],[.217,-.121],[.220,.12],[.208,.130],[-.207,.133],[-.219,.121]];
    paper(0,0,0,shell,.037,.009,'#ddc69d');
    paper(0,0,.018,[[-.214,.118],[-.025,-.013],[0,-.014],[-.197,-.122],[-.211,-.119]],.009,.003,'#ecdbb8');
    paper(0,0,.018,[[.215,.116],[.211,-.119],[.194,-.122],[-.007,-.014],[.023,-.011]],.009,.003,'#e6d0a9');
    paper(0,0,.024,[[-.204,-.122],[-.021,.001],[.008,.006],[.202,-.120],[.19,-.126],[-.193,-.128]],.010,.004,'#efdfbf');
    var flap=[[-.215,.119],[-.200,.127],[.200,.124],[.213,.116],[.032,-.017],[.007,-.031],[-.008,-.032],[-.032,-.019]];
    paper(0,-.004,.026,flap,.009,.003,'#c8af86');
    paper(0,0,.034,flap,.011,.005,'#f6e6c9');
    var wax=[[-.050,-.029],[-.060,-.010],[-.054,.012],[-.046,.030],[-.026,.041],[-.007,.044],[.009,.040],[.032,.045],[.046,.035],[.049,.019],[.061,.004],[.060,-.012],[.044,-.031],[.030,-.045],[.007,-.046],[-.010,-.055],[-.029,-.051]];
    paper(.001,-.021,.046,wax,.020,.007,'#934c4e','ceramic');
    g.ring(at(.001,-.023,.064),.036,.0047,'#a95d5b','ceramic',rotation,[1,.95,1]);
    paper(.001,-.021,.064,[[-.015,-.015],[-.021,.000],[-.010,.014],[.019,.018],[.015,.004],[.006,-.008]],.005,.002,'#b66c62','ceramic');
    g.rod(at(-.018,-.045,.070),at(.013,-.013,.070),.0028,.002,'#8d4948','matte');
  });

  add('pocket-compass', '황동 나침반', function(g) {
    var cx=-.072, cy=.090, cz=.272, gold='#b98d4f';
    g.ring([-.069,.284,.246],.045,.012,gold,'metal');
    g.rod([cx,.224,.25],[cx,.255,.25],.019,.016,gold,'metal');
    g.lathe([cx,cy,cz],[[0,-.044],[.13,-.044],[.153,-.037],[.166,-.021],[.164,.018],[.155,.035],[.14,.039],[.137,.024],[0,.022]],gold,'metal',[Math.PI/2,0,0]);
    g.ell([cx,cy,cz+.026],[.141,.141,.007],'#ece8c9','ceramic');
    for(var i=0;i<8;i++) {
      var a=i*Math.PI/4, len=i%2 ? .010 : .020;
      g.rod([cx+Math.sin(a)*(.123-len),cy+Math.cos(a)*(.123-len),cz+.036],[cx+Math.sin(a)*.124,cy+Math.cos(a)*.124,cz+.036],.0045,.0045,'#796e59','matte');
    }
    g.plate([cx,cy,cz+.040],[[-.103,-.055],[.019,-.029],[.012,.030]],.009,.003,'#467e82','metal');
    g.plate([cx,cy,cz+.041],[[.107,.075],[-.015,.026],[.012,-.029]],.009,.003,'#c36e5c','ceramic');
    g.ell([cx,cy,cz+.052],[.018,.018,.009],gold,'metal');
  });

  add('potted-succulent','다육이 화분',function(g) {
    var x=-.095, z=.258, green=['#72aa91','#9eb998','#89bda8'];
    g.lathe([x,-.014,z],[[0,-.148],[.100,-.148],[.116,-.14],[.139,.035],[.156,.044],[.157,.069],[.148,.077],[.130,.072],[.122,.05],[.122,.040]],'#ce876d','ceramic');
    g.ell([x,.042,z],[.131,.014,.131],'#775a45','matte');
    function rosette(n,spread,start,tilt,rad,height) {
      for(var i=0;i<n;i++) {
        var a=i*2*Math.PI/n+start, sin=Math.sin(a), cos=Math.cos(a);
        g.ell([x+sin*spread,.115+height,z+cos*spread],[rad*.52,rad,rad*.35],green[i%3],'leaf',[tilt*cos,0,-tilt*sin]);
      }
    }
    rosette(8,.092,.38,1.00,.104,.002);
    rosette(6,.060,.12,.78,.088,.057);
    rosette(4,.029,.65,.46,.068,.091);
  });

  add('firefly-jar','반딧불 유리병',function(g) {
    var x=-.098,z=.268;
    g.lathe([x,.026,z],[[0,-.155],[.112,-.155],[.137,-.142],[.143,-.119],[.143,.106],[.133,.134],[.107,.147],[.103,.188],[.094,.191],[.096,.139],[.124,.110],[.131,-.115],[.110,-.142],[0,-.142]],'#bcdcd4','lens');
    // The thick heel and condensed highlight keep clear glass readable against mint jelly.
    g.ring([x,-.111,z],.125,.009,'#88b1a7','ceramic',[Math.PI/2,0,0]);
    g.tube([[x-.117,-.085,z+.067],[x-.129,-.046,z+.067],[x-.128,.065,z+.067],[x-.123,.102,z+.067]],.0054,'#d6e9dc','ceramic');
    g.tube([[x+.124,.004,z+.070],[x+.124,.043,z+.069],[x+.119,.073,z+.069]],.004,'#94bcb2','ceramic');
    g.lathe([x,.206,z],[[0,-.026],[.113,-.026],[.118,-.019],[.118,.010],[.110,.020],[0,.021]],'#bd9b69','wood');
    g.ring([x,.178,z],.106,.008,'#a68f6b','fabric',[Math.PI/2,0,0]);
    g.ell([x-.012,.045,z+.037],[.035,.044,.027],'#e7bc59','ceramic',[0,0,-.48]);
    g.ell([x-.032,.078,z+.030],[.019,.028,.019],'#695c4d','wood',[0,0,-.48]);
    g.ell([x-.060,.066,z+.050],[.036,.016,.009],'#d1e8d5','ceramic',[0,0,.40]);
    g.ell([x+.009,.100,z+.049],[.035,.016,.010],'#d1e8d5','ceramic',[0,0,.88]);
    g.tube([[x-.068,-.104,z+.012],[x-.056,-.070,z],[x-.075,-.031,z-.006]],.007,'#819775','leaf');
    g.ell([x-.044,-.065,z],[.030,.012,.014],'#8aa881','leaf',[0,0,.58]);
  });

  add('camp-lantern','오두막 랜턴',function(g) {
    var x=-.115,z=.274, br='#55776f', brass='#c5a26b';
    g.tube([[x-.115,-.023,z],[x-.135,.051,z],[x-.111,.106,z],[x-.040,.138,z],[x+.041,.13,z],[.036,.087,.25],[.063,.04,.23],[.031,-.022,.242],[x+.107,-.030,z]],.014,brass,'metal');
    g.lathe([x,-.041,z],[[0,-.035],[.133,-.035],[.152,-.029],[.153,-.010],[.124,.008],[.088,.020],[.070,.059],[.052,.069],[0,.069]],br,'metal');
    g.lathe([x,-.265,z],[[0,-.073],[.118,-.074],[.139,-.067],[.146,-.046],[.139,-.023],[.104,-.008],[.086,.014],[0,.018]],br,'metal');
    g.lathe([x,-.175,z],[[0,-.075],[.081,-.073],[.104,-.056],[.109,-.019],[.094,.045],[.077,.084],[.068,.085],[.082,.036],[.088,-.026],[.077,-.061],[0,-.066]],'#f0ce89','lens');
    g.ell([x,-.181,z+.010],[.035,.064,.027],'#e9ab50','ceramic',[0,0,-.17]);
    g.ell([x,-.201,z+.026],[.018,.030,.012],'#fae4a1','ceramic');
    [-1,1].forEach(function(s) {
      g.tube([[x+s*.107,-.277,z],[x+s*.119,-.247,z+.018],[x+s*.114,-.098,z+.018],[x+s*.104,-.065,z]],.013,br,'metal');
      g.rod([x+s*.095,-.258,z+.032],[x-s*.068,-.081,z+.080],.006,.006,brass,'metal');
    });
  });

  function onAxis(origin, angle, x, y, z) {
    var cs = Math.cos(angle), sn = Math.sin(angle);
    return [origin[0] + cs*x - sn*y, origin[1] + sn*x + cs*y, origin[2] + z];
  }

  function curvedOutline(start, curves) {
    var points = [start];
    curves.forEach(function(c) {
      var p = points[points.length - 1];
      for (var i = 1; i <= 5; i++) {
        var t = i/5, s = 1-t, a = s*s*s, b = 3*s*s*t, h = 3*s*t*t, d = t*t*t;
        points.push([a*p[0] + b*c[0] + h*c[2] + d*c[4], a*p[1] + b*c[1] + h*c[3] + d*c[5]]);
      }
    });
    points.pop(); // The last Bézier ends at the starting point.
    return points;
  }

  add('field-loupe', '황동 돋보기', function(g) {
    var c = [-.126,.324,.275], tilt = [-.09,-.17,-.08];
    g.rod([.135,-.163,.231],[-.047,.197,.267],.040,.028,'#8c593c','wood');
    g.rod([.140,-.174,.230],[.127,-.147,.232],.040,.042,'#bc8b48','metal');
    g.rod([-.021,.149,.262],[-.057,.201,.269],.041,.036,'#d6ac66','metal');
    g.ell(c,[.138,.138,.018],'#c0e6e5','lens',tilt);
    g.ring(c,.150,.020,'#c69a55','metal',tilt);
    g.ring([c[0]-.001,c[1]+.001,c[2]+.012],.137,.006,'#edcf8b','metal',tilt);
  });

  add('small-ukulele', '우쿨렐레', function(g) {
    var origin = [-.076,-.157,.268], angle = -.41, rotation = [0,0,angle];
    function p(x,y,z) { return onAxis(origin,angle,x,y,z); }
    var body = curvedOutline([0,-.187],[
      [-.150,-.193,-.191,-.084,-.119,-.009],[-.081,.039,-.128,.085,-.105,.132],
      [-.082,.182,-.024,.183,0,.181],[.050,.184,.104,.173,.113,.130],
      [.128,.074,.078,.039,.113,-.006],[.198,-.101,.139,-.186,0,-.187]
    ]);
    g.plate(origin,body,.088,.013,'#a15d3c','wood',rotation);
    g.plate(p(0,0,.041),body,.014,.006,'#ecc388','wood',rotation);
    g.box(p(0,.239,0),[.036,.161,.026],.012,'#764f3b','wood',rotation);
    g.box(p(0,.239,.027),[.034,.162,.006],.004,'#81523d','wood',rotation);
    g.ell(p(0,.043,.053),[.050,.050,.004],'#49382e','matte',rotation);
    g.ring(p(0,.043,.054),.051,.005,'#e2b25f','wood',rotation);
    g.box(p(0,-.083,.059),[.054,.014,.009],.005,'#654637','wood',rotation);
    g.plate(p(0,.429,0),[[-.035,-.051],[-.053,.016],[-.044,.058],[.037,.066],[.058,.035],[.035,-.051]],.043,.008,'#bd8053','wood',rotation);
    [-.040,.040].forEach(function(x) {
      [.413,.454].forEach(function(y) { g.ell(p(x*1.42,y,-.005),[.017,.013,.014],'#e8c999','ceramic',rotation); });
    });
    [.131,.181,.228,.272,.314,.352].forEach(function(y) {
      g.rod(p(-.031,y,.037),p(.031,y,.037),.003,.003,'#d8b58a','metal');
    });
    [-.018,-.006,.006,.018].forEach(function(x){
      g.rod(p(x,-.082,.071),p(x,.397,.041),.0021,.0021,'#f3dea9','metal');
    });
  });

  add('stage-mic', '무대 마이크', function(g) {
    var base=[.10,-.20,.237], angle=.25;
    function p(x,y,z) { return onAxis(base,angle,x,y,z); }
    g.lathe(base,[[.023,0],[.035,.01],[.040,.17],[.051,.365],[.054,.397],[.048,.409]],'#366064','metal',[0,0,angle]);
    g.rod(p(0,.009,0),p(0,.033,0),.036,.038,'#b3b8aa','metal');
    g.rod(p(0,.387,0),p(0,.421,0),.058,.070,'#b98a51','metal');
    g.ell(p(0,.503,0),[.100,.115,.096],'#7d8583','metal',[0,0,angle]);
    [-.066,-.035,0,.035,.066].forEach(function(h){
      var radius=.099*Math.sqrt(1-h*h/.0132);
      g.ring(p(0,.503+h,0),radius,.0046,'#b6c1b9','metal',[Math.PI/2,0,angle],[1,.94,1]);
    });
    [-.63,.06,.68].forEach(function(theta){
      var line=[];
      for(var j=0;j<=8;j++){
        var q=-1.23+j*.3075;
        line.push(p(.098*Math.cos(q)*Math.sin(theta),.503+.111*Math.sin(q),.096*Math.cos(q)*Math.cos(theta)));
      }
      g.tube(line,.0038,'#c1c9c1','metal');
    });
    g.box(p(0,.265,.044),[.019,.029,.006],.005,'#273f43','rubber',[0,0,angle]);
    g.box(p(0,.279,.051),[.013,.011,.005],.003,'#dcb375','metal',[0,0,angle]);
  });

  add('brass-bell', '손잡이 종', function(g) {
    var base=[-.151,-.163,.278], angle=-.83, rot=[0,0,angle];
    function p(y) { return onAxis(base,angle,0,y,0); }
    g.lathe(base,[[.143,-.113],[.174,-.103],[.178,-.085],[.153,-.064],[.116,-.019],[.089,.050],[.069,.103],[.038,.125],[.024,.121],[.049,.088],[.065,.039],[.095,-.024],[.134,-.084],[.143,-.113]],'#d4a558','metal',rot);
    g.rod(p(-.124),p(.043),.011,.009,'#74543a','metal');
    g.ell(p(-.126),[.032,.035,.031],'#a77843','metal');
    g.lathe(p(.100),[[.032,0],[.045,.025],[.037,.074],[.026,.100],[.031,.196],[.047,.235],[.041,.262],[.024,.275]],'#90583a','wood',rot);
    g.rod(p(.113),p(.144),.041,.044,'#e5bd73','metal');
  });

  add('soft-serve', '딸기 소프트콘', function(g) {
    var base=[-.031,-.172,.272], ringX=Math.PI/2;
    g.lathe(base,[[.014,0],[.023,.012],[.111,.283],[.116,.302],[.117,.323],[.104,.326]],'#d89b5f','matte');
    [-1,1].forEach(function(dir){
      [-1.18,-.49,.20,.89].forEach(function(start){
        var line=[];
        for(var j=0;j<=6;j++){
          var t=j/6, y=.045+.247*t, a=start+dir*(t-.5)*1.65, r=.024+.090*(y/.30);
          line.push([base[0]+r*Math.sin(a),base[1]+y,base[2]+r*Math.cos(a)]);
        }
        g.tube(line,.0038,'#efbd81','matte');
      });
    });
    g.ring([base[0],.155,base[2]],.112,.009,'#e8ac72','matte',[ringX,0,0]);
    g.lathe([base[0],.144,base[2]],[[.085,0],[.124,.020],[.137,.050],[.108,.099],[.107,.127],[.072,.183],[.047,.209],[.022,.234]],'#f0a9ab','ceramic');
    var swirl=[];
    for(var i=0;i<=34;i++){
      var t=i/34, a=2*Math.PI*(2.18*t+.13), r=.111*(1-.69*t);
      swirl.push([base[0]+r*Math.cos(a),.186+.185*t,base[2]+r*Math.sin(a)]);
    }
    g.tube(swirl,.035,'#fac5bd','ceramic');
    var end=swirl[swirl.length-1], curl=[base[0]-.020,.388,base[2]+.023];
    g.rod(end,curl,.035,.018,'#f7bdb7','ceramic');
    g.rod(curl,[base[0]-.038,.397,base[2]+.015],.018,.002,'#f8c4bb','ceramic');
  });

  add('wood-tambourine', '나무 탬버린', function(g) {
    // The open half-moon has two bentwood rails. Each pair of jingles shares a pin.
    var c=[-.078,.135,.274], angle=-.35, tilt=.35, outer=.197, inner=.151;
    function p(x,y,z) {
      var h=y*Math.cos(tilt)-z*Math.sin(tilt), depth=y*Math.sin(tilt)+z*Math.cos(tilt);
      return onAxis(c,angle,x,h,depth);
    }
    var start=-.52, end=Math.PI+.52;
    function rail(a,b,outside,inside,z,shade) {
      var shape=[], pieces=Math.max(3,Math.ceil((b-a)*7));
      for (var i=0;i<=pieces;i++) {
        var theta=a+(b-a)*i/pieces;
        shape.push([Math.cos(theta)*outside,Math.sin(theta)*outside]);
      }
      for (var i=pieces;i>=0;i--) {
        var theta=a+(b-a)*i/pieces;
        shape.push([Math.cos(theta)*inside,Math.sin(theta)*inside]);
      }
      g.plate(p(0,0,z),shape,.018,.003,shade,'wood',[tilt,0,angle]);
    }
    rail(start,end,outer,inner,-.035,'#985d3d');
    rail(start,end,outer,outer-.012,.035,'#cc8c54');
    [start,.27,1.03,1.92,2.75,end].forEach(function(a) {
      rail(Math.max(start,a-.095),Math.min(end,a+.095),outer,inner,.035,'#b67849');
    });
    [start,.27,1.03,1.92,2.75,end].forEach(function(a){
      var x=.173*Math.cos(a), y=.173*Math.sin(a);
      g.rod(p(x,y,-.039),p(x,y,.040),.012,.012,'#bc8456','wood');
    });
    [-.11,.65,1.49,2.35,3.12].forEach(function(a){
      var x=.161*Math.cos(a),y=.161*Math.sin(a);
      g.rod(p(x,y,-.031),p(x,y,.047),.008,.008,'#827454','metal');
      [-.017,.019].forEach(function(z){
        var rim=.056,rot=[Math.PI/2+tilt,0,angle];
        g.lathe(p(x,y,z),[[.006,-.003],[.013,-.005],[.026,.001],[rim,0],[rim,.005],[.022,.007],[.012,.012],[.006,.010]],z<0?'#a48a54':'#d2cbbb','metal',rot);
      });
      g.ell(p(x,y,.049),[.008,.008,.005],'#b08454','metal');
    });
    var lx=inner*Math.cos(end),rx=inner*Math.cos(start),y=inner*Math.sin(start);
    g.rod(p(lx,y,-.013),p(rx,y,-.013),.027,.027,'#9d6649','wood');
    g.rod(p(lx*.56,y,-.013),p(rx*.6,y,-.013),.033,.033,'#cb8662','rubber');
  });

  add('sand-timer', '작은 모래시계', function(g) {
    var x=-.093,y=.035,z=.255;
    var glass=[[.090,-.193],[.101,-.174],[.099,-.141],[.084,-.099],[.040,-.041],[.018,-.017],[.014,0],[.020,.026],[.052,.066],[.087,.115],[.100,.154],[.099,.184],[.087,.194]];
    g.lathe([x,y,z],glass,'#d5e8dd','lens');
    g.lathe([x,y,z],[[.085,-.185],[.092,-.169],[.089,-.150],[.063,-.136],[.021,-.111],[.002,-.102]],'#dba45a','matte');
    g.lathe([x,y,z],[[.012,-.006],[.019,.020],[.047,.055],[.067,.083],[.062,.086],[.009,.078]],'#e9b769','matte');
    g.rod([x,y-.109,z],[x,y-.002,z],.0035,.0035,'#e8b966','matte');
    [-1,1].forEach(function(d){
      g.lathe([x,y+d*.205,z],[[.110,-.015],[.127,-.010],[.133,0],[.123,.015],[.105,.018]],'#996c50','wood');
    });
    [0,2.1,4.2].forEach(function(a){
      var sx=x+.115*Math.cos(a), sz=z+.115*Math.sin(a);
      g.rod([sx,y-.201,sz],[sx,y+.201,sz],.009,.009,'#c19d62','metal');
    });
  });

  add('picnic-basket', '소풍 바구니', function(g) {
    var x=.016, y=-.196, z=.245;
    g.lathe([x,y,z],[[.124,-.102],[.148,-.094],[.166,-.055],[.178,.059],[.182,.084],[.168,.088],[.156,.049],[.146,-.045]],'#c39665','wood');
    [-.071,-.032,.009,.050,.078].forEach(function(h){
      g.ring([x,y+h,z],.153+.026*(h+.071)/.149,.006,'#dcb17d','wood',[Math.PI/2,0,0]);
    });
    for(var i=0;i<12;i++){
      var a=i*2*Math.PI/12, cs=Math.cos(a),sn=Math.sin(a), pts=[];
      [-.081,-.039,0,.040,.077].forEach(function(h,j){
        var r=.152+.025*(h+.081)/.158+(j%2?.005:-.002);
        pts.push([x+r*cs,y+h,z+r*sn]);
      });
      g.tube(pts,.005,'#b1865c','wood');
    }
    g.tube([[x-.169,y+.075,z],[x-.157,-.044,z],[x-.097,.027,z],[x,.057,z],[x+.097,.027,z],[x+.157,-.044,z],[x+.169,y+.075,z]],.017,'#996e4b','wood');
    var cloth=[[-.082,.011],[-.057,.059],[.032,.050],[.080,.012],[.064,-.050],[.025,-.080],[-.012,-.060],[-.067,-.039]];
    g.plate([x-.027,y+.060,z+.153],cloth,.014,.005,'#de8f80','fabric',[-.28,-.10,-.13]);
    g.tube([[x-.072,y+.065,z+.157],[x-.060,y+.044,z+.171],[x-.047,y+.008,z+.179]],.004,'#fae4c8','fabric');
  });
})(window.MoldyWardrobe);

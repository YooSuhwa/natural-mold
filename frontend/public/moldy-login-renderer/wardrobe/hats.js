/* Moldy's headwear, modelled around the crown of the jelly rather than a flat stand. */
(function (wardrobe) {
  'use strict';
  function register(key, label, build, coversTop) {
    wardrobe.define('hat', key, label, build, { coversTop: coversTop !== false });
  }
  function cap(g, at, profile, color, tilt, finish) {
    g.lathe(at, profile, color, finish || 'fabric', [0, 0, tilt || 0]);
  }
  function pipe(g, points, radius, color, finish) {
    g.tube(points, radius, color, finish || 'fabric');
  }
  // A short meridian on the actual curved surface, useful for panel seams and ribbing.
  function meridian(g, center, radiusY, angle, width, color) {
    var path = radiusY.map(function (point) {
      return [center[0] + point[0] * Math.sin(angle), center[1] + point[1], center[2] + point[0] * Math.cos(angle)];
    });
    pipe(g, path, width, color);
  }

  register('ribbedBeanie', '방울 니트 모자', function (g) {
    var o = [0, .845, -.012], yarn = '#c77767', rib = '#b66c5d';
    cap(g, o, [[0,.002],[.395,0],[.433,.025],[.441,.097],[.419,.180],[.366,.259],[.278,.326],[.151,.378],[.046,.399],[0,.399]], yarn);
    for (var i=0; i<12; i++) {
      meridian(g,o,[[.428,.150],[.399,.206],[.352,.272],[.265,.333],[.148,.379]],i*Math.PI/6,.008,'#d88b78');
    }
    cap(g,o,[[.380,-.006],[.425,-.014],[.448,-.004],[.452,.020],[.454,.095],[.446,.117],[.427,.124],[.406,.115]],rib);
    // The turned-up cuff has enough contrast to stay visible at the smallest size.
    for (var j=0;j<22;j++) {
      meridian(g,o,[[.451,.013],[.458,.048],[.457,.086],[.450,.106]],j*Math.PI/11,.006,'#d68b78');
    }
    g.ell([0,1.277,-.010],[.100,.080,.092],'#ffdfbd','fabric');
    g.ell([-.043,1.286,.037],[.062,.064,.057],'#ffe4c7','fabric');
  });

  register('postCap', '우체부 모자', function (g) {
    var o = [0,.862,-.015];
    cap(g,o,[[0,0],[.365,-.020],[.394,-.008],[.407,.088],[.398,.124],[.374,.134],[0,.132]],'#324d70');
    cap(g,[0,.926,-.043],[[0,-.016],[.381,-.014],[.437,.011],[.469,.054],[.459,.102],[.414,.145],[.334,.176],[.152,.198],[0,.20]],'#547898');
    // A low glossy visor projects forward, with concentric crown above it.
    g.ell([0,.875,.292],[.420,.035,.338],'#344655','rubber',[.150,0,0]);
    pipe(g,[[-.313,.940,.233],[-.193,.937,.343],[0,.935,.390],[.193,.937,.343],[.313,.940,.233]],.015,'#b7a277');
    [-1,1].forEach(function (s) {g.ell([s*.313,.940,.233],[.027,.025,.019],'#e1b767','metal');});
    g.box([0,1.005,.414],[.072,.045,.008],.011,'#eccb81','metal',[-.12,0,0]);
    pipe(g,[[-.061,1.026,.425],[0,.990,.430],[.061,1.026,.425]],.007,'#ad773e','metal');
  });

  register('sailorCup', '세일러 모자', function (g) {
    // The top is a shallow padded dome behind a broad, upward-flared white brim.
    cap(g,[0,.858,-.034],[[0,.0],[.387,-.019],[.421,.047],[.420,.125],[.385,.191],[.301,.229],[.173,.245],[0,.251]],'#e8e6db');
    var collar=[0,.855,-.024];
    cap(g,collar,[[.372,.002],[.401,-.012],[.421,.006],[.443,.054],[.473,.132],[.478,.160],[.470,.173],[.453,.174],[.447,.163],[.421,.103],[.394,.081]],'#fff6dc');
    cap(g,collar,[[.457,.088],[.469,.097],[.478,.127],[.475,.133],[.463,.129]],'#456681');
    g.plate([.334,.864,.201],[[0,0],[.084,.007],[.121,-.110],[.064,-.088],[.041,-.108]],.024,.010,'#374f70','fabric',[0,-.20,-.24]);
    g.plate([.327,.874,.223],[[0,0],[.065,-.008],[.047,-.143],[.015,-.115],[-.022,-.120]],.027,.010,'#557e99','fabric',[.08,-.18,.12]);
  });

  register('ribbonBoater', '밀짚 리본 모자', function (g) {
    var o=[0,.878,-.030];
    cap(g,o,[[0,-.020],[.382,-.045],[.495,-.060],[.576,-.042],[.592,-.020],[.586,-.004],[.558,.009],[.425,.021],[.349,.040],[.337,.055],[0,.050]],'#dfb477');
    cap(g,o,[[.340,.006],[.367,.027],[.353,.190],[.337,.222],[.298,.239],[.173,.246],[0,.244]],'#e9c693');
    cap(g,o,[[.359,.024],[.371,.030],[.367,.078],[.358,.090],[.354,.087]],'#577e72');
    cap(g,o,[[.538,-.002],[.552,-.005],[.568,-.009],[.571,-.003],[.552,.005]],'#ecca94');
    var tail=[[0,0],[.075,.015],[.090,-.139],[.045,-.108],[.004,-.135]];
    g.plate([.319,.914,.150],tail,.020,.008,'#3d6e63','fabric',[.20,-.40,-.44]);
    g.plate([.337,.920,.147],tail,.021,.008,'#719486','fabric',[.24,-.34,-.09]);
  });

  register('velvetTopper', '벨벳 실크 해트', function (g) {
    var o=[.095,.907,-.020], tilt=-.165;
    cap(g,o,[[0,-.022],[.262,-.040],[.386,-.036],[.426,-.009],[.435,.014],[.427,.025],[.407,.016],[.349,.002],[.214,.010],[0,.012]],'#4c425c',tilt);
    cap(g,o,[[.238,-.015],[.253,.005],[.249,.058],[.235,.139],[.226,.218],[.236,.272],[.248,.293],[.245,.310],[.228,.324],[.151,.331],[0,.332]],'#5e516d',tilt);
    cap(g,o,[[.244,.026],[.257,.033],[.250,.106],[.245,.112],[.237,.106]],'#ad756d',tilt);
    g.ell([.260,.954,.204],[.026,.041,.010],'#ebbe7f','metal',[0,.44,-.54]);
  });

  register('silkAlice', '실크 리본 머리띠', function (g) {
    var points=[], edging=[], n=18;
    for (var i=0;i<=n;i++) {
      var a=-1.40+2.8*i/n;
      points.push([.699*Math.sin(a),.274+.691*Math.cos(a),.090+.036*Math.cos(a)]);
      edging.push([.699*Math.sin(a),.275+.692*Math.cos(a),.128+.034*Math.cos(a)]);
    }
    pipe(g,points,.044,'#ac6379');pipe(g,edging,.014,'#d78591');
    var loop=[[0,-.027],[-.035,.010],[-.098,.090],[-.165,.112],[-.201,.080],[-.192,.009],[-.171,-.033],[-.105,-.045],[-.047,-.027]];
    g.plate([.306,.941,.170],loop,.085,.018,'#da8a99','fabric',[.03,-.22,-.42]);
    g.plate([.310,.941,.173],loop.map(function(p){return [-p[0],p[1]];}),.090,.018,'#c4748a','fabric',[-.08,.30,.20]);
    pipe(g,[[.303,.946,.217],[.237,.978,.226],[.186,1.020,.242]],.011,'#edacaf');
    pipe(g,[[.321,.944,.222],[.385,.962,.218],[.439,.972,.211]],.010,'#e79ba4');
    g.ell([.306,.950,.213],[.053,.060,.055],'#a95c72','fabric',[0,0,-.26]);
  }, false);

  register('sleepingTassel', '술 달린 수면 모자', function (g) {
    var o=[-.020,.858,-.022];
    // A single cloth shell folds over at the crown. Cross-sections narrow as the tip
    // turns downward; only the tassel is separate, joined by its braided loop.
    var stations=[
      [-.020,.853,.394,.386],[-.020,.890,.420,.408],[-.016,.952,.421,.389],
      [-.001,1.015,.385,.347],[.044,1.073,.306,.286],[.117,1.122,.223,.215],
      [.221,1.145,.138,.148],[.323,1.124,.094,.105],[.404,1.082,.064,.067],
      [.456,1.019,.037,.040],[.471,.974,.015,.018]
    ];
    var rows=stations.map(function(s,i){
      var before=stations[Math.max(0,i-1)],after=stations[Math.min(stations.length-1,i+1)];
      var dx=after[0]-before[0],dy=after[1]-before[1],l=Math.hypot(dx,dy), row=[];
      for (var j=0;j<=36;j++) {
        var a=2*Math.PI*j/36,v=s[2]*Math.sin(a);
        row.push([s[0]+dy/l*v,s[1]-dx/l*v,-.02+s[3]*Math.cos(a)]);
      }
      return row;
    });
    g.surface(rows,'#a395bc','fabric',.008);
    g.rod([.470,.982,-.018],[.478,.933,.004],.017,.014,'#e4cba2','fabric');
    g.ell([.477,.899,.008],[.051,.057,.052],'#ecd9ba','fabric');
    cap(g,o,[[.374,-.016],[.416,-.012],[.435,.008],[.438,.046],[.426,.064],[.410,.066]],'#d2c3d6');
    var moon=[[-.013,.060],[-.043,.044],[-.058,.012],[-.050,-.026],[-.019,-.047],[.018,-.045],[.046,-.022],[.018,-.022],[-.009,-.006],[-.020,.018]];
    g.plate([-.094,.980,.389],moon,.016,.006,'#efdbaf','fabric',[-.49,-.22,.18]);
  });

  register('tasselSquare', '학사모', function (g) {
    var plum='#534d64';
    cap(g,[0,.870,-.015],[[0,.004],[.355,-.037],[.392,-.014],[.395,.067],[.361,.149],[.296,.188],[0,.186]],plum);
    // Both corners of the diamond sit at the same height. The front edge tips toward the brow.
    g.box([0,1.073,-.010],[.379,.024,.379],.019,'#49465f','fabric',[.169,.778,.119]);
    g.ell([0,1.102,-.010],[.031,.015,.031],'#b39568','fabric');
    pipe(g,[[0,1.110,-.010],[.134,1.096,.055],[.272,1.089,.119],[.363,1.083,.156],[.372,1.075,.160],[.375,.968,.161]],.010,'#e2b86f');
    g.ell([.375,.951,.161],[.023,.026,.022],'#bc8e4c','metal');
    cap(g,[.375,.866,.161],[[0,.000],[.037,.001],[.042,.011],[.034,.035],[.016,.073],[0,.076]],'#e8b766',.035);
  });
  // Each seam follows a meridian of its own crown. The small offset keeps the thread on the cloth.
  function travelSeam(g, origin, profile, angle, color, width) {
    var points = profile.map(function (level) {
      var radius = level[0] + 0.004;
      return [origin[0] + Math.sin(angle) * radius, origin[1] + level[1], origin[2] + Math.cos(angle) * radius];
    });
    pipe(g, points, width, color);
  }

  register('field-cap', '숲빛 야구 모자', function (g) {
    var origin = [0,0.875,-0.023], profile = [
      [0,-0.025],[0.395,-0.025],[0.438,-0.001],[0.453,0.047],[0.451,0.105],
      [0.425,0.198],[0.372,0.269],[0.297,0.328],[0.196,0.374],[0.089,0.393],[0,0.395]
    ];
    cap(g, origin, profile, '#43846d');
    // The peak is stitched along the crown and curves down over the forehead.
    var bill = [[-.32,.08],[-.26,.20],[0,.24],[.26,.20],[.32,.08],[.35,-.06],[.33,-.15],
      [.26,-.22],[.14,-.26],[0,-.27],[-.14,-.26],[-.26,-.22],[-.33,-.15],[-.35,-.06]];
    var billTilt = [-1.40,0,0];
    g.plate([0,0.914,0.339],bill,0.036,0.010,'#274e48','fabric',billTilt);
    g.plate([0,0.926,0.339],bill,0.032,0.010,'#4d9078','fabric',billTilt);
    [-1.38,-0.51,0.87,2.44].forEach(function(a) {
      travelSeam(g,origin,profile.slice(3),a,'#74a88a',0.008);
    });
    g.ell([0,1.277,-0.023],[0.047,0.022,0.047],'#315f50','fabric');
    // A little felt sprout applique uses two overlapping teardrop leaves.
    g.ell([-0.027,1.060,0.412],[0.034,0.065,0.014],'#f5e5b8','fabric',[-0.24,-0.06,0.61]);
    g.ell([0.032,1.069,0.407],[0.031,0.055,0.014],'#d5e5b5','fabric',[-0.24,0.08,-0.66]);
  });

  register('rain-bucket', '산딸기 비 모자', function (g) {
    var origin=[0,0.881,0];
    // Close the underside of the flared brim so it has real thickness when viewed from below.
    cap(g,origin,[[0,-0.022],[0.37,-0.022],[0.544,-0.059],[0.588,-0.065],[0.602,-0.056],
      [0.601,-0.039],[0.579,-0.027],[0.484,0.023],[0.430,0.076],[0.408,0.197],
      [0.383,0.285],[0.351,0.312],[0.293,0.322],[0.115,0.333],[0,0.332]],'#d45750',0,'rubber');
    cap(g,origin,[[0.439,0.058],[0.447,0.059],[0.449,0.069],[0.441,0.081],
      [0.433,0.101],[0.425,0.104],[0.427,0.091],[0.439,0.058]],'#f2ac78',0,'rubber');
    cap(g,origin,[[0.573,-0.036],[0.581,-0.035],[0.581,-0.029],[0.570,-0.024],
      [0.563,-0.024],[0.567,-0.029],[0.573,-0.036]],'#e67c65',0,'rubber');
    // Two low-domed poppers at the outer side.
    g.ell([0.380,1.035,0.144],[0.024,0.029,0.018],'#bd8063','metal',[0,1.13,0]);
    g.ell([0.350,1.048,0.208],[0.021,0.026,0.016],'#e9ba86','metal',[0,1.0,0]);
  });

  register('ranger-hat', '들길 탐험모', function (g) {
    var origin=[-0.032,0.880,-0.028];
    // A single continuous piece rises towards the snap. Its curve is already present at the hem.
    var brim=[];
    for(var i=0;i<=8;i++){
      var u=i/8, row=[];
      for(var j=0;j<=48;j++){
        var a=j/48*Math.PI*2,side=Math.cos(a),roll=Math.pow(Math.max(0,side),2.5);
        var x=-0.023+side*(0.350+0.254*u)-0.082*roll*u*u;
        var z=-0.020+Math.sin(a)*(0.336+0.180*u);
        var y=0.925-0.036*u+0.018*u*u+0.172*roll*u*u-0.025*Math.sin(a)*u;
        row.push([x,y,z]);
      }
      brim.push(row);
    }
    g.surface(brim,'#c5a878','fabric',0.023);
    pipe(g,brim[brim.length-1],0.009,'#ad8c5b');
    cap(g,origin,[[0,0],[0.355,0],[0.432,0.027],[0.428,0.084],[0.391,0.159],
      [0.370,0.247],[0.339,0.313],[0.297,0.340],[0.244,0.349],[0.170,0.338],
      [0.092,0.315],[0,0.306]],'#d7bb87',-0.032);
    cap(g,origin,[[0.419,0.049],[0.432,0.052],[0.431,0.072],[0.413,0.116],
      [0.407,0.127],[0.395,0.127],[0.410,0.086],[0.419,0.049]],'#695e45',-0.032);
    g.ring([0.202,0.970,0.339],0.036,0.008,'#ebbd73','metal',[0,0.52,0.1],[1.10,0.78,1]);
    g.ell([0.510,1.022,0.124],[0.030,0.032,0.021],'#af8758','metal',[0,0.55,0]);
  });

  register('polar-aviator', '눈길 비행모', function (g) {
    var origin=[0,0.858,-0.02], profile=[[0,-0.007],[0.39,-0.007],[0.449,0.012],
      [0.463,0.059],[0.444,0.160],[0.404,0.249],[0.326,0.330],
      [0.218,0.380],[0.112,0.403],[0,0.413]];
    cap(g,origin,profile,'#91624a');
    [-1,1].forEach(function(s) {
      var tip=[s*0.499,0.775,0.119];
      g.ell([s*0.453,0.856,0.058],[0.123,0.196,0.182],'#84593f','fabric',[0.24,0,s*0.24]);
      g.ell(tip,[0.071,0.123,0.126],'#e8d1a9','fabric',[0.19,0,s*0.18]);
      g.ell([s*0.505,0.720,0.124],[0.033,0.030,0.113],'#c7a478','fabric');
    });
    travelSeam(g,origin,profile.slice(3),0,'#b28b6c',0.008);
    cap(g,origin,[[0.435,0.117],[0.453,0.120],[0.449,0.151],
      [0.438,0.180],[0.428,0.186],[0.435,0.147],[0.435,0.117]],'#684f46',0,'rubber');
    [-1,1].forEach(function(s) {
      var yaw=s*0.35,x=s*0.18;
      g.ell([x,1.030,0.391],[0.153,0.112,0.065],'#583f34','rubber',[-0.12,yaw,s*0.03]);
      g.ell([x+s*0.008,1.033,0.422],[0.126,0.085,0.046],'#617f86','metal',[-0.12,yaw,s*0.03]);
      g.ell([x+s*0.012,1.035,0.428],[0.129,0.089,0.047],'#8cb8b6','lens',[-0.12,yaw,s*0.03]);
      g.ring([x+s*0.011,1.035,0.442],0.102,0.011,'#d8b174','metal',[-0.12,yaw,s*0.03],[1.22,0.82,1]);
    });
    pipe(g,[[-0.076,1.055,0.447],[0,1.072,0.459],[0.076,1.055,0.447]],0.018,'#ad8a61','rubber');
  });

  register('swim-cap', '물결 수영모', function (g) {
    var origin=[0,0.848,-0.015], shape=[[0,-0.006],[0.359,-0.006],[0.432,0.003],
      [0.457,0.025],[0.452,0.090],[0.412,0.179],[0.334,0.251],[0.246,0.290],
      [0.108,0.315],[0,0.320]];
    cap(g,origin,shape,'#6b9fc7',0,'rubber');
    [-1,1].forEach(function(s) {travelSeam(g,origin,shape.slice(3),s*0.83,'#c0dded',0.013);});
    cap(g,origin,[[0.445,0.032],[0.459,0.034],[0.460,0.053],[0.454,0.070],[0.447,0.068],
      [0.445,0.032]],'#e6a99b',0,'rubber');
    [-1,1].forEach(function(s) {
      // Paired compact cups touch the strap above the brow, leaving the jelly eyes unobstructed.
      var x=s*0.148, yaw=s*0.33;
      g.ell([x,0.965,0.410],[0.128,0.072,0.044],'#edb7a1','rubber',[-0.21,yaw,s*0.09]);
      g.ell([x+s*0.005,0.968,0.435],[0.105,0.055,0.029],'#4a687e','ceramic',[-0.21,yaw,s*0.09]);
      g.ell([x+s*0.008,0.970,0.440],[0.106,0.056,0.030],'#526d92','lens',[-0.21,yaw,s*0.09]);
      pipe(g,[[s*0.258,0.968,0.366],[s*0.317,0.949,0.329],[s*0.361,0.943,0.270]],0.018,'#e8aa98','rubber');
    });
    pipe(g,[[-0.064,0.966,0.450],[0,0.981,0.467],[0.064,0.966,0.450]],0.015,'#eebca6','rubber');
  });

  register('skate-helmet', '롤러 스케이트 헬멧', function (g) {
    var origin=[0,0.852,-0.015];
    cap(g,origin,[[0,-0.014],[0.390,-0.014],[0.458,-0.012],[0.476,0.002],
      [0.480,0.030],[0.472,0.053],[0.423,0.064],[0,0.064]],'#675c79',0,'rubber');
    cap(g,origin,[[0,0.012],[0.406,0.012],[0.470,0.018],[0.489,0.043],
      [0.488,0.102],[0.463,0.191],[0.411,0.272],[0.328,0.334],
      [0.219,0.376],[0.114,0.400],[0,0.406]],'#aa91c5',0,'ceramic');
    // The rolled edge of each recess stands proud of the low, dark vent floor.
    [-1,1].forEach(function(s) {
      var rot=[-0.65,s*0.30,s*-0.15];
      g.ell([s*0.182,1.117,0.361],[0.056,0.089,0.025],'#c5afd6','rubber',rot);
      g.ell([s*0.184,1.125,0.375],[0.034,0.064,0.016],'#685579','rubber',rot);
      g.ell([s*0.406,1.011,0.231],[0.035,0.050,0.020],'#7d6890','rubber',[-0.31,s*0.94,s*-0.20]);
      g.ell([s*0.379,0.896,0.278],[0.025,0.024,0.014],'#e6c493','metal',[0,s*0.93,0]);
    });
  });
  register('midnight-wizard', '한밤의 마법사 모자', function (g) {
    const indigo = '#52567f', binding = '#8987aa', brass = '#e7bd73';
    const base = [.04, .904, -.004], cant = .11;
    // The brim turns up on one side. Its lining is visible from below.
    cap(g, base, [[0,-.033],[.35,-.038],[.468,-.017],[.491,.005],[.485,.022],[.451,.024],[.36,.015],[0,.012]], indigo, cant);
    cap(g, base, [[.464,-.014],[.488,-.006],[.492,.005],[.485,.012],[.47,.006]], binding, cant);
    // A bent centerline keeps the tapered tip a single soft, pinched piece of felt.
    const folds=[[.04,.904,.323],[.035,.964,.288],[.018,1.044,.233],[-.002,1.126,.176],
      [-.025,1.194,.123],[-.052,1.249,.088],[-.089,1.29,.064],[-.135,1.309,.045],
      [-.183,1.306,.028],[-.216,1.289,.014],[-.239,1.263,.001]];
    const sections=folds.map(([x,y,r],j)=>{
      const previous=folds[Math.max(0,j-1)], next=folds[Math.min(folds.length-1,j+1)];
      const dx=next[0]-previous[0],dy=next[1]-previous[1],length=Math.hypot(dx,dy);
      return Array.from({length:33},(_,i)=>{
        const a=i*Math.PI/16, radius=r*(1+.036*Math.cos(3*a+.18*j));
        return [x+dy/length*radius*Math.cos(a),y-dx/length*radius*Math.cos(a),-.004-radius*Math.sin(a)];
      });
    });
    g.surface(sections,indigo,'fabric');
    cap(g,base,[[.313,.020],[.324,.030],[.301,.063],[.289,.078],[.277,.074]],'#a18ba5',cant);
    // A single embroidered star reads more clearly than a printed starfield.
    g.plate([.042,1.03,.249],[[0,.067],[.014,.02],[.052,.001],[.016,-.009],[.004,-.051],[-.012,-.015],[-.048,-.002],[-.015,.016]],.012,.004,brass,'fabric',[-.49,0,-.18]);
  });

  register('paper-skiff', '접은 종이배 모자', function (g) {
    const ivory = '#f8e9c9', reverse = '#dfcda8', seam = '#c5a985', print = '#c77567';
    // Two sloped faces meet along a raised fold, with folded gussets inside the ends.
    g.plate([0,.893,.335],[[-.483,0],[-.047,.462],[.055,.449],[.475,0]],.021,.008,ivory,'matte',[-.76,0,0]);
    g.plate([0,.893,-.29],[[-.475,0],[-.055,.441],[.05,.449],[.468,0]],.021,.008,reverse,'matte',[.68,0,0]);
    for (const side of [-1,1]) {
      // A tucked crease joins the two sloping faces from the open hem up to their ridge.
      const front = [side*.476,.893,.335], back = [side*.468,.893,-.290];
      const tuck = [side*.422,.899,.018], tip = [side*.050,1.222,.013];
      const fold = [side*.053,1.213,.018];
      g.surface([[front,tuck],[tip,fold]], ivory, 'matte', .010);
      g.surface([[tuck,back],[fold,tip]], reverse, 'matte', .010);
    }
    // Front cuff is folded back over the triangular face, the red line follows the fold.
    const cuff = [[-.495,-.027],[-.422,.083],[-.291,.105],[.337,.098],[.479,.056],[.455,-.02],[.207,-.031],[-.20,-.039]];
    g.plate([0,.893,.347],cuff,.022,.005,ivory,'matte',[-.45,0,-.018]);
    g.plate([0,.893,.364],[[-.469,.011],[-.449,.044],[.458,.053],[.451,.021]],.008,.002,print,'matte',[-.45,0,-.018]);
    g.plate([0,.893,-.306],cuff,.014,.005,ivory,'matte',[.44,0,.012]);
    pipe(g,[[-.055,1.22,.025],[-.01,1.166,.09],[.094,1.083,.176],[.215,.974,.275]],.005,seam,'matte');
  });

  register('towel-coils', '포근한 양머리 수건', function (g) {
    const terry = '#f5ddbc', edge = '#d7ac85', seam = '#ead1af';
    cap(g,[0,.869,-.017],[[0,-.014],[.42,-.014],[.445,.014],[.424,.084],[.387,.145],[.309,.203],[.164,.233],[0,.241]],terry,.035);
    g.ell([0,.985,.116],[.418,.088,.261],terry,'fabric',[.047,0,.036]);
    pipe(g,[[-.34,.965,.273],[-.15,.951,.339],[.104,.963,.359],[.337,.996,.276]],.008,seam);
    for (const side of [-1,1]) {
      const cx = side*.396, cy = 1.006;
      g.ell([cx,cy,.045],[.151,.153,.213],terry,'fabric',[0,side*.15,side*.13]);
      g.ell([cx+side*.012,cy+.004,.189],[.133,.138,.080],terry,'fabric',[0,side*.16,0]);
      const spiral = [];
      for (let j=0;j<=28;j++) {
        const u=j/28, angle=u*Math.PI*3.6-.53, radius=.012+.086*u;
        spiral.push([cx+side*(.012+radius*Math.cos(angle)),cy+.008+radius*Math.sin(angle),.265-.038*u*u]);
      }
      pipe(g,spiral,.010,edge);
    }
  });

  register('hare-bonnet', '산토끼 보닛', function (g) {
    const linen = '#efdbc6', lining = '#dbaaa1', trim = '#c79e8b';
    cap(g,[0,.872,-.015],[[0,-.02],[.418,-.02],[.442,.017],[.424,.084],[.375,.16],[.268,.22],[.12,.251],[0,.257]],linen,-.045);
    for (const side of [-1,1]) {
      const x=side*.174, lean=-side*(side<0?.34:.215);
      const y=side<0?1.207:1.219;
      g.ell([x,y,-.004],[.069,.183,.06],linen,'fabric',[.06,0,lean]);
      g.ell([x+side*.004,y+.013,.045],[.041,.129,.021],lining,'fabric',[.06,0,lean]);
      g.ell([side*.388,.878,.084],[.082,.1,.142],linen,'fabric',[0,side*.23,-side*.18]);
    }
    pipe(g,[[-.4,.867,.137],[-.327,.889,.256],[-.159,.907,.352],[0,.907,.393],[.157,.901,.365],[.337,.872,.26],[.4,.843,.141]],.012,trim);
  });

  register('party-fanfare', '폼폼 축제 고깔', function (g) {
    const coral = '#dc8e87', trim = '#f2d9ac', teal = '#71aaa5', base = [-.075,.922,.012];
    cap(g,base,[[0,-.036],[.279,-.036],[.296,-.014],[.288,.01],[.221,.111],[.157,.207],[.089,.309],[.038,.385],[.012,.404],[0,.406]],coral,.13);
    // Scalloped felt edging follows the hem and a single wrap follows the cone.
    for (let i=0;i<11;i++) {
      const a=i*Math.PI*2/11, x=.278*Math.cos(a), z=.278*Math.sin(a);
      g.ell([base[0]+x,base[1]+.13*x-.010,base[2]+z],[.079,.043,.042],trim,'fabric',[0,Math.PI/2-a,.13]);
    }
    const ribbon=[];
    for(let j=0;j<=30;j++) {
      const u=j/30, y=.047+.274*u, a=.46+Math.PI*3.2*u, radius=.30-.65*y;
      ribbon.push([base[0]+radius*Math.cos(a)-.13*y,base[1]+y+.13*radius*Math.cos(a),base[2]+radius*Math.sin(a)]);
    }
    pipe(g,ribbon,.012,trim);
    g.ell([-.127,1.344,.011],[.061,.058,.060],teal,'fabric');
    g.ell([-.14,1.359,.046],[.035,.032,.035],'#8dbdb4','fabric');
  });

  register('dragon-bonnet', '동화 속 용 보닛', function (g) {
    const felt='#80ad99', pale='#a9c9ae', coral='#de9d79', warm='#edbb8c';
    cap(g,[0,.859,-.045],[[0,-.021],[.417,-.021],[.447,.014],[.439,.075],[.393,.147],[.316,.224],[.184,.269],[0,.285]],felt,-.035);
    // Two soft cheek flaps hold the bonnet. A small padded snout shades only the forehead.
    for (const side of [-1,1]) {
      g.ell([side*.374,.865,.096],[.087,.112,.169],felt,'fabric',[0,side*.20,-side*.2]);
      g.plate([side*.393,.971,.044],[[0,-.065],[side*.113,-.025],[side*.156,.067],[side*.123,.056],[side*.162,.122],[side*.044,.085],[0,.10]],.067,.017,pale,'fabric',[.01,-side*.25,-side*.18]);
    }
    g.ell([0,.935,.245],[.22,.079,.172],pale,'fabric',[.16,0,-.038]);
    for(const side of [-1,1])g.ell([side*.099,.968,.402],[.019,.009,.015],'#608575','fabric',[.54,0,side*.10]);
    // Asymmetric crest fans back over the skull, visible both front-on and on the turn.
    const scales=[[-.113,1.092,.175,.106,.13],[-.012,1.13,.03,.121,.177],[.112,1.091,-.117,.103,.141],[.195,1.031,-.197,.075,.105]];
    for (const [x,y,z,w,h] of scales) {
      g.plate([x,y,z],[[-w,-.03],[-w*.77,h*.29],[-w*.2,h*.74],[w*.58,h],[w*.8,h*.91],[w*.91,.018],[w*.75,-.033]],.08,.017,coral,'fabric',[.04,-.34,-.17]);
      g.rod([x-w*.24,y+.02,z+.044],[x+w*.4,y+h*.68,z+.047],.009,.004,warm,'fabric');
    }
  });
})(window.MoldyWardrobe);

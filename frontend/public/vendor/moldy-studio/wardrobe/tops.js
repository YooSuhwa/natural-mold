(function (wardrobe) {
  'use strict';

  function add(id, label, build) { wardrobe.define('top', id, label, build); }
  var pi = Math.PI;

  // Rotate about the stalk after pitching the blade. All points stay attached to the same joint.
  function bladePoint(root, angle, pitch, x, y, z) {
    var up = y * Math.cos(pitch) - z * Math.sin(pitch);
    return [root[0] + x * Math.cos(angle) - up * Math.sin(angle),
      root[1] + x * Math.sin(angle) + up * Math.cos(angle),
      root[2] + y * Math.sin(pitch) + z * Math.cos(pitch)];
  }

  // A thin blade has a folded midrib, rounded shoulders, and a curling tip.
  function blade(g, root, length, halfWidth, angle, pitch, tint, curl) {
    var rows = [];
    var sections = halfWidth < .06 ? 7 : 10, strips = halfWidth < .06 ? 3 : 4;
    for (var i = 0; i <= sections; i++) {
      var t = i / sections, envelope = Math.pow(Math.max(.001,Math.sin(pi*t)),.72), row = [];
      for (var j = -strips; j <= strips; j++) {
        var side = j / strips, bend = (.015 + halfWidth*.15)*envelope*(1-side*side)
          + curl*t*t + .17*halfWidth*t*side;
        row.push(bladePoint(root,angle,pitch,side*halfWidth*envelope,length*t,bend));
      }
      rows.push(row);
    }
    g.surface(rows,tint,'leaf',.008);
  }

  // Radiating ribs in a continuous skin. No separate pieces are stacked on the leaf edges.
  function fan(g, root, outline, angle, pitch, tint, relief) {
    var center = outline.reduce(function(p,v){return [p[0]+v[0]/outline.length,p[1]+v[1]/outline.length];},[0,0]);
    var area=outline.reduce(function(sum,p,i){var q=outline[(i+1)%outline.length];return sum+p[0]*q[1]-p[1]*q[0];},0);
    if (area<0) outline=outline.slice().reverse();
    var rows = [];
    for (var j=0;j<=8;j++) {
      var r=1-j*.12499;
      rows.push(outline.concat([outline[0]]).map(function(p){
        var x=center[0]+r*(p[0]-center[0]),y=center[1]+r*(p[1]-center[1]);
        return bladePoint(root,angle,pitch,x,y,relief(x,y,r));
      }));
    }
    g.surface(rows,tint,'leaf',.009);
  }

  add('topClover','네잎클로버',function(g){
    var joint=[.018,1.167,.018];
    g.tube([[-.032,.941,-.03],[-.035,1.02,0],[-.013,1.091,.019],joint],.021,'#608651','leaf');
    // Each leaflet turns toward a slightly different plane; its notch opens at the outer edge.
    var heart=[];
    for(var i=0;i<32;i++){
      var a=i*pi/16, sx=Math.sin(a);
      heart.push([.104*sx*sx*sx,.005+(.170/29)*(17+13*Math.cos(a)-5*Math.cos(2*a)-2*Math.cos(3*a)-Math.cos(4*a))]);
    }
    [.22,1.76,3.35,4.86].forEach(function(a,i){
      fan(g,joint,heart,a,[-.40,.12,.39,-.59][i],['#68a251','#79b25b','#499159','#62a059'][i],function(x,y,r){
        return .023*(1-r*r)+.13*Math.abs(x)+.10*y;
      });
    });
    g.ell(joint,[.022,.020,.021],'#8ab45d','leaf');
  });

  add('topGinkgo','은행잎',function(g){
    var root=[.014,1.029,.003];
    g.tube([[-.052,.939,-.01],[-.038,.987,-.01],root],.016,'#a4884f','wood');
    var rows=[];
    for(var i=0;i<=10;i++){
      var t=.002+.998*i/10,row=[];
      for(var j=0;j<=44;j++){
        var a=-1.08+2.16*j/44,dist=.244+.011*Math.cos(a*2)-.051*Math.exp(-a*a/.012);
        dist-=.008*(1+Math.cos(20*a))*.5;
        var x=dist*t*Math.sin(a), y=dist*t*Math.cos(a);
        var fold=.015*t*Math.sin(a*17)+.019*t*t-.12*Math.abs(x);
        row.push(bladePoint(root,-.21,-.18,x,y,fold));
      }
      rows.push(row);
    }
    g.surface(rows,'#e4b647','leaf',.010);
  });

  add('topFern','고사리',function(g){
    var stem=[[-.085,.941,-.014],[-.055,1.045,.004],[.006,1.139,.011],[.082,1.23,.008],[.137,1.278,-.006]];
    g.tube(stem,.014,'#648a52','leaf');
    [[-.053,1.052,.146],[-.022,1.099,.147],[.015,1.152,.137],[.058,1.205,.111],[.093,1.244,.077]].forEach(function(s,i){
      blade(g,[s[0],s[1],.009],s[2],.037-i*.0035,1.20-i*.08,-.20,'#65a263',-.013);
      blade(g,[s[0]+.008,s[1]+.012,.009],s[2]*.94,.034-i*.003,-1.34+i*.09,.08,'#85b36e',.017);
    });
    // The younger frond curls toward the light.
    g.tube([[.123,1.266,-.004],[.149,1.301,-.004],[.149,1.327,0],
      [.124,1.34,.008],[.105,1.33,.011],[.104,1.313,.011],[.116,1.308,.012]],.012,'#85ac63','leaf');
  });

  add('topLotusLeaf','이슬 맺힌 연잎',function(g){
    var base=[0,1.169,.01];
    g.tube([[-.044,.939,-.035],[-.047,1.02,-.036],[-.023,1.108,-.041],[0,1.162,-.025]],.018,'#779660','leaf');
    var rows=[];
    for(var j=0;j<=9;j++){
      var r=1-j*.11099, row=[];
      for(var i=0;i<=48;i++){
        var a=.20+(2*pi-.38)*i/48, edge=1-.035*Math.cos(a*9);
        var x=.234*r*Math.cos(a)*edge, y=.131*r*Math.sin(a)*edge;
        var fold=.022*r*r*(.5+.5*Math.cos(a*8))-.028*(1-r*r);
        row.push(bladePoint(base,-.17,-.40,x,y,fold));
      }
      rows.push(row);
    }
    g.surface(rows,'#79ad8b','leaf',.011);
    g.ell([-.078,1.181,.054],[.040,.034,.036],'#b2e2d6','ceramic');
    g.ell([.104,1.143,.036],[.022,.017,.020],'#c5e8db','ceramic');
  });

  add('topMaple','가을 단풍잎',function(g){
    var root=[-.024,1.027,.012], outline=[
      [0,0],[-.088,.011],[-.073,.034],[-.179,.056],[-.154,.079],[-.214,.13],
      [-.145,.124],[-.153,.15],[-.070,.113],[-.120,.219],[-.088,.207],[-.088,.249],
      [-.035,.190],[.002,.299],[.038,.197],[.076,.238],[.079,.203],[.116,.218],
      [.079,.116],[.156,.157],[.151,.126],[.216,.14],[.167,.089],[.178,.07],
      [.085,.038],[.104,.016],[.030,.022]];
    g.tube([[-.060,.939,-.014],[-.054,.981,-.001],root],.013,'#98654f','wood');
    fan(g,root,outline,-.25,-.26,'#d77e59',function(x,y){return .014*Math.cos(4.7*Math.atan2(x,y+.009))*(y+.035)/.29+.013*Math.sin(y*12);});
    g.tube([[0,.006],[.001,.087],[.004,.161],[.003,.252]].map(function(p){return bladePoint(root,-.25,-.26,p[0],p[1],.018*(p[1]+.035)/.29+.015*Math.sin(p[1]*12)+.003);}),
      .006,'#d69560','leaf');
  });

  add('topBells','은방울꽃',function(g){
    g.tube([[-.067,.939,-.028],[-.058,1.060,-.025],[-.040,1.164,-.018],
      [-.032,1.24,0],[.021,1.31,.008],[.104,1.333,.022],[.170,1.304,.032]],.015,'#679263','leaf');
    blade(g,[-.059,.967,.002],.234,.056,.71,-.15,'#749f70',.016);
    blade(g,[-.057,.971,.003],.18,.052,-.34,.14,'#92b078',-.022);
    function bell(x,y,z,s,tilt){
      var points=[[.005,.084],[.033,.083],[.057,.068],[.066,.041],[.065,.017],[.069,0],[.075,-.014],[.071,-.023],[.057,-.013],[.048,.006],[.044,.03],[0,.038]];
      g.lathe([x,y,z],points.map(function(p){return [p[0]*s,p[1]*s];}),'#f4e8ce','ceramic',[.25,0,tilt]);
      g.ell([x,y-.008*s,z+.022*s],[.022*s,.022*s,.019*s],'#ddbc68','matte');
      g.tube([[x-.025*s,y+.11*s,z-.006],[x-.001,y+.085*s,z]],.009,'#87a16b','leaf');
    }
    bell(.17,1.22,.028,1,.04);
    g.tube([[.019,1.306,.009],[.005,1.271,.026],[.016,1.24,.04]],.009,'#86a471','leaf');bell(.024,1.158,.042,.93,.25);
  });

  add('topSunflower','해바라기',function(g){
    var center=[.046,1.167,.035];
    g.tube([[-.056,.937,-.025],[-.04,1.01,-.01],[.008,1.095,.008],center],.020,'#809451','leaf');
    blade(g,[-.028,1.026,.01],.168,.057,1.04,-.43,'#83a460',.009);
    for(var i=0;i<12;i++){
      var a=i*pi/6+.11;
      blade(g,center,.210,.059,a,-.27+.22*Math.sin(i*2),'#cd9340',-.009);
      blade(g,[center[0],center[1],center[2]+.016],.183,.052,a+.21,.25*Math.cos(i),'#f2bf4c',.023);
    }
    g.ell([.046,1.167,.077],[.094,.090,.044],'#78553d','matte');
    for(var j=0;j<15;j++){
      var rr=.072*Math.sqrt(j/15),ph=j*2.40;
      g.ell([.046+rr*Math.cos(ph),1.167+rr*Math.sin(ph),.077+.043*Math.sqrt(1-(rr/.091)*(rr/.091))],[.008,.008,.004],'#ab8050','matte');
    }
  });

  add('topTulip','튤립 봉오리',function(g){
    g.tube([[-.043,.94,-.016],[-.016,1.027,-.009],[.012,1.095,.002],[.035,1.151,.009]],.020,'#759d60','leaf');
    blade(g,[-.032,.966,-.003],.223,.056,.77,-.43,'#8bae72',.033);
    blade(g,[-.011,1.02,.007],.191,.041,-.88,.05,'#79a365',.004);
    // The overlapping petals cup the bud; their upper edges roll gently away from its center.
    for(var k=0;k<6;k++){
      var heading=(k%3)*2*pi/3+(k<3?.15:1.10), outer=k<3;
      var rows=[];
      for(var i=0;i<=11;i++){
        var t=i/11,row=[];
        for(var j=0;j<=10;j++){
          var v=j/5-1, env=Math.sin(pi*t);
          var radius=(outer?.098:.079)*(Math.sin(pi*t*.69)+.14*t*t+.19);
          var angle=heading+v*(.37+.56*env+.15*t), height=.17*t-.039*v*v*t*t;
          row.push([.045+radius*Math.sin(angle),1.132+height+(outer?0:.033),.014+radius*Math.cos(angle)]);
        }
        rows.push(row);
      }
      g.surface(rows,['#d98785','#e79d91','#e49b8d','#efb09a','#db8c88','#f0aa98'][k],'leaf',.008);
    }
  });

  add('topLavender','라벤더 두 줄기',function(g){
    function spike(x,y,len,angle,hue){
      var p=[x,y,0];
      var place=function(a,b,c){return bladePoint(p,angle,.06,a,b,c);};
      g.tube([place(0,0,0),place(.002,len*.49,.006),place(.002,len*.90,0)],.011,'#82976e','leaf');
      for(var k=0;k<4;k++){
        var level=len*(.46+k*.123),wide=.026-k*.003,sz=1-k*.065;
        for(var j=0;j<3;j++){
          var a=(j*2*pi/3)+(k%2)*1.05;
          var center=place(Math.sin(a)*wide,level,Math.cos(a)*wide+.004);
          g.ell(center,[.027*sz,.048*sz,.025*sz],hue[k%2],'matte',[.30*Math.cos(a),0,angle-.44*Math.sin(a)]);
        }
      }
      g.ell(place(0,len*.955,0),[.023,.036,.024],hue[1],'matte',[0,0,angle]);
    }
    spike(-.015,.947,.369,.40,['#9779b6','#b19ac9']);
    spike(.009,.943,.337,-.51,['#856ca4','#a68bbd']);
    blade(g,[-.005,.964,.022],.139,.024,1.17,-.15,'#8aa67c',.004);
  });

  // A short waxy leaf with a broad shoulder and a pointed, upturned tip.
  function fruitsLeaf(g, base, l, h, color, angle, pitch) {
    var c = Math.cos(angle), s = Math.sin(angle);
    function project(x,y,z) {
      var lifted = y * Math.cos(pitch) - z * Math.sin(pitch);
      return [base[0]+c*x-s*lifted,base[1]+s*x+c*lifted,base[2]+y*Math.sin(pitch)+z*Math.cos(pitch)];
    }
    function midline(u) { return .14*h*Math.sin(u*Math.PI*.80); }
    function ridge(u) { return .014*Math.sin(u*Math.PI)-.013*u*u; }
    var sections = [0,.08,.22,.42,.62,.8,.94,1];
    g.surface(sections.map(function(u) {
      var w = Math.pow(Math.sin(Math.PI*u),.86) * h * (.90-.3*u);
      return [1,.58,0,-.58,-1].map(function(v) {
        return project(l*u,midline(u)+v*w,ridge(u)-.018*Math.abs(v)*Math.sin(u*Math.PI)+.007*v*u);
      });
    }),color,'leaf',.006);
    g.tube([.045,.29,.55,.78].map(function(u){return project(l*u,midline(u),ridge(u)+.001);}),
      .0033,'#a5ba7a','leaf');
  }

  // A lentil-shaped relief patch. Only its exposed skin is drawn.
  function fruitsInlay(g,center,a,rx,ry,depth,pitch,color,finish) {
    var cs=Math.cos(a),sn=Math.sin(a),ct=Math.cos(pitch),st=Math.sin(pitch);
    var grid=[-1,-.62,0,.62,1].map(function(v) {
      var w=Math.sqrt(1-v*v);
      return [-1,-.5,0,.5,1].map(function(u) {
        var x=rx*u*w, y=ry*v, z=depth*w*Math.sqrt(1-u*u);
        var radial=ct*z-st*y;
        return [center[0]+cs*x+sn*radial,center[1]+ct*y+st*z,center[2]-sn*x+cs*radial];
      });
    });
    g.surface(grid,color,finish);
  }

  add('topCherries','쌍둥이 체리',function(g) {
    var cherry = [[0,-.087],[.038,-.087],[.069,-.074],[.095,-.041],[.105,-.005],
      [.105,.028],[.095,.063],[.076,.081],[.053,.089],[.030,.084],[.016,.074],[0,.072]];
    g.lathe([-.083,1.047,.027],cherry,'#c54459','ceramic',[.02,.12,-.16]);
    g.lathe([.088,1.06,-.003],cherry.map(function(p){return [p[0]*.94,p[1]*.96];}),
      '#ae3b4f','ceramic',[.02,-.10,.14]);
    g.tube([[-.074,1.12,.027],[-.067,1.186,.021],[-.040,1.25,.009],[.018,1.313,-.006]],
      .012,'#707f48','leaf');
    g.tube([[.078,1.13,-.008],[.087,1.2,-.012],[.075,1.256,-.014],[.018,1.313,-.006]],
      .012,'#879349','leaf');
    g.rod([.014,1.303,-.007],[.023,1.331,-.007],.014,.011,'#8a724d','wood');
    fruitsLeaf(g,[.016,1.31,-.006],.101,.036,'#749752',.12,-.36);
  });

  add('topMandarin','귤 한 알',function(g) {
    g.lathe([.014,1.083,.004],[[0,-.128],[.044,-.13],[.090,-.121],[.133,-.092],[.158,-.053],
      [.168,-.011],[.167,.020],[.154,.059],[.129,.088],[.099,.103],[.066,.107],[.041,.105],[.022,.096],[0,.092]],
      '#ed9e49','matte',[.015,0,-.055]);
    // The flattened green calyx hugs the indentation in the peel.
    g.ell([.019,1.186,.002],[.034,.010,.030],'#69834d','leaf');
    g.rod([.018,1.182,.004],[.004,1.229,-.008],.013,.010,'#898058','wood');
    fruitsLeaf(g,[.003,1.215,-.007],.141,.055,'#6e9558',.32,-.71);
  });

  add('topAcorn','토실한 도토리',function(g) {
    g.lathe([0,1.057,0],[[0,-.103],[.022,-.092],[.05,-.076],[.079,-.052],[.103,-.015],[.121,.029],
      [.123,.067],[.113,.090],[.087,.106],[0,.110]],'#bb8053','wood',[.04,0,-.14]);
    // A scalloped lip and low, overlapping scales give the cap weight at small sizes.
    var capCenter = [.013,1.143,-.002], tilt = -.14;
    g.lathe(capCenter,[[0,-.005],[.110,-.012],[.132,-.008],[.143,.006],[.146,.024],[.14,.049],
      [.124,.067],[.101,.083],[.066,.095],[.032,.101],[0,.102]],'#8c684d','matte',[.04,0,tilt]);
    var rows=[[.142,.017,11],[.132,.046,10],[.10,.078,8]];
    rows.forEach(function(row,j) {
      for (var i=0;i<row[2];i++) {
        var a=2*Math.PI*(i+(j%2)*.48)/row[2], px=row[0]*Math.sin(a), py=row[1], pz=row[0]*Math.cos(a);
        fruitsInlay(g,[capCenter[0]+px*Math.cos(tilt)-py*Math.sin(tilt),capCenter[1]+px*Math.sin(tilt)+py*Math.cos(tilt),capCenter[2]+pz],
          a,.031-j*.003,.014,.009,j*.28,j%2?'#966f4f':'#9d7959','matte');
      }
    });
    g.tube([[.028,1.241,-.002],[.039,1.274,-.007],[.064,1.292,-.016],[.081,1.294,-.016]],
      .015,'#725b42','wood');
  });

  add('topPeach','복숭아',function(g) {
    var peach=[[0,-.132],[.026,-.125],[.060,-.110],[.095,-.088],[.126,-.057],[.149,-.016],[.160,.022],
      [.161,.052],[.150,.085],[.127,.112],[.098,.127],[.070,.132],[.046,.126],[.027,.114],[0,.106]];
    // The longitudinal suture is part of the skin. Its pinched shoulders lift
    // either side of the recessed stalk hollow, then taper toward the tip.
    var grid=peach.map(function(row) {
      var r=row[0],h=row[1],height=(h+.132)/.264;
      return Array.from({length:45},function(_,j) {
        var a=-Math.PI+2*Math.PI*j/44, creaseAngle=.22+.20*height;
        var side=Math.sin(a-creaseAngle);
        var pinch=Math.exp(-side*side/.043);
        var front=.78+.22*Math.cos(a-creaseAngle);
        var radius=r*(1-.17*pinch*front);
        var lobes=.015*(1-pinch)*Math.pow(height,2)*Math.min(1,r/.04);
        return [.005+radius*Math.sin(a)-.013*(1-height)*(1-height),
          1.088+h+lobes,.008+radius*Math.cos(a)];
      });
    });
    g.surface(grid,'#f1aa91','matte');
    g.rod([.005,1.193,.008],[-.009,1.24,-.005],.012,.009,'#866548','wood');
    fruitsLeaf(g,[-.005,1.218,-.005],.133,.044,'#85a66a',2.88,.53);
  });

  add('topStrawberry','딸기',function(g) {
    var profile=[[0,-.143],[.025,-.134],[.051,-.115],[.082,-.084],[.110,-.049],[.132,-.008],
      [.144,.032],[.147,.064],[.138,.091],[.117,.108],[.085,.115],[.052,.113],[.026,.102],[0,.098]];
    var width=1.24,height=1.145, tip=.953;
    function fy(y) { return tip+(y-tip)*height; }
    function fruit(x,y,z) { return [x*width,fy(y),.008+(z-.008)*width]; }
    g.lathe(fruit(0,1.096,.008),profile.map(function(p){return [p[0]*width,p[1]*height];}),'#dd5b66','matte');
    // The seeds sit just inside the waxy surface; their stagger follows its taper.
    [[-.092,.074,6],[-.054,.106,8],[-.016,.128,9],[.028,.142,10],[.069,.145,9]].forEach(function(row,j) {
      for(var i=0;i<row[2];i++){
        var a=(i+.48*(j%2))*2*Math.PI/row[2]+.13, r=row[1];
        var slope=[-.60,-.52,-.39,-.18,.15][j];
        fruitsInlay(g,fruit(Math.sin(a)*r,1.096+row[0],.008+Math.cos(a)*r),a,
          .0064,.0102,.0042,slope,'#f2c88b','matte');
      }
    });
    // A folded calyx follows the fruit's domed shoulder. The five pointed ends
    // drop past its edge so the green silhouette stays legible when displayed small.
    for(var j=0;j<5;j++) {
      var dir=2*Math.PI*j/5+.35, sn=Math.sin(dir), cs=Math.cos(dir);
      var length=1-.045*(j%2);
      var sections=[[.005,.105,.006],[.030,.117,.020],[.061,.122,.034],[.094,.121,.035],
        [.116,.114,.030],[.133,.102,.022],[.144,.092,.013],[.149,.084,.002]];
      var sepal=sections.map(function(s){
        return [1,.48,0,-.48,-1].map(function(v) {
          var r=s[0]*length, across=v*s[2];
          return fruit(sn*r+cs*across,1.096+s[1]+.0035*(1-v*v),.008+cs*r-sn*across);
        });
      });
      g.surface(sepal,j%2?'#58884a':'#67984f','leaf',.0045);
    }
    g.tube([fruit(0,1.195,.008),fruit(.004,1.233,.005),fruit(.022,1.256,-.001),fruit(.042,1.267,-.012)],
      .014,'#5d7d48','leaf');
  });

  // Three crease points give a little folded sheet its true plane, including the back of each wing.
  function foldedFacet(g, a, b, c, color) {
    function sub(p, q) { return p.map(function (x, i) { return x - q[i]; }); }
    function unit(v) { var l = Math.hypot.apply(Math, v); return v.map(function (x) { return x / l; }); }
    function cross(u, v) { return [u[1]*v[2]-u[2]*v[1], u[2]*v[0]-u[0]*v[2], u[0]*v[1]-u[1]*v[0]]; }
    function dot(u, v) { return u[0]*v[0] + u[1]*v[1] + u[2]*v[2]; }
    var u = unit(sub(b, a)), n = unit(cross(u, sub(c, a))), v = cross(n, u);
    var center = a.map(function (x, i) { return (x + b[i] + c[i]) / 3; });
    var shape = [a, b, c].map(function (p) {
      var d = sub(p, center); return [dot(d, u), dot(d, v)];
    });
    g.plate(center, shape, 0.008, 0.002, color, 'matte', [
      Math.atan2(v[2], n[2]), Math.asin(-Math.max(-1, Math.min(1, u[2]))), Math.atan2(u[1], u[0])
    ]);
  }

  add('topWindkey', '태엽 열쇠', function (g) {
    var brass = '#CB9B60', gold = '#E3B77C', dark = '#946338';
    g.lathe([0, 0.942, 0], [[0,0],[0.078,0],[0.085,0.016],[0.080,0.030],[0.052,0.041],[0,0.041]], dark, 'metal');
    g.lathe([0, 0.968, 0], [[0,0],[0.060,0],[0.060,0.015],[0.042,0.019],[0.036,0.032],[0.033,0.132],[0.047,0.149],[0.043,0.166],[0,0.170]], brass, 'metal');
    g.ring([-0.093,1.207,-0.005],0.090,0.024,gold,'metal',[0.02,-0.04,0.55],[1.18,0.78,1]);
    g.ring([0.092,1.214,0.004],0.090,0.024,gold,'metal',[-0.02,-0.10,-0.54],[1.18,0.78,1]);
    g.plate([0,1.156,0.001],[[-0.050,0.031],[-0.029,0.056],[0,0.041],[0.029,0.056],[0.050,0.031],[0.032,-0.043],[-0.030,-0.043]],0.044,0.009,brass,'metal');
    g.ell([0,1.161,0.022],[0.024,0.021,0.012],'#F1CF95','metal');
  });

  add('topPaperCrane', '종이학', function (g) {
    var pearl='#F5D1A9', pale='#DA977E', wing='#4B9290', fold='#4E827C', blue='#78A99E';
    function paper(a,b,c,color) {
      function broaden(p) { return [p[0]*1.22,p[1],p[2]]; }
      foldedFacet(g,broaden(a),broaden(b),broaden(c),color);
    }
    var left=[-0.066,1.012,0.061], right=[0.113,1.058,0.076], back=[0.025,1.098,-0.115];
    var keel=[0.025,0.952,0.017], breast=[-0.101,1.096,0.050], shoulder=[0.018,1.126,0.002];
    paper(left,right,keel,pale); paper(breast,right,left,pearl);
    paper(breast,shoulder,right,'#F7BB99'); paper(right,back,keel,blue);
    var nearTip=[-0.159,1.299,0.160], nearFold=[-0.050,1.135,0.122];
    paper(left,nearFold,nearTip,wing); paper(nearFold,shoulder,nearTip,'#F2AB86');
    paper(left,shoulder,nearFold,fold);
    var farTip=[0.218,1.246,-0.186], farFold=[0.129,1.135,-0.149];
    paper(back,farTip,farFold,fold); paper(farFold,farTip,shoulder,blue);
    paper(back,farFold,shoulder,wing);
    var tail=[0.266,1.198,0.035], tailRidge=[0.112,1.105,-0.012];
    paper(right,tail,tailRidge,pearl); paper(tailRidge,tail,back,pale);
    var neck=[-0.166,1.218,0.063], poll=[-0.171,1.239,0.060], beak=[-0.253,1.184,0.083];
    paper(breast,shoulder,poll,pearl); paper(breast,poll,neck,'#D69377');
    paper(neck,poll,beak,'#9A6250');
  });

  add('topPinwheel', '색종이 바람개비', function (g) {
    g.rod([0.006,0.936,-0.010],[0.011,1.183,0.001],0.018,0.014,'#AA8157','wood');
    var hub=[0.012,1.183,0.035], colors=[['#EFA594','#D9877F'],['#EBCB84','#D7AC6F'],['#90C3AE','#76A79A'],['#A8B8D6','#909EBF']];
    colors.forEach(function (pair, i) {
      var a=i*Math.PI/2 + 0.17, co=Math.cos(a), sn=Math.sin(a);
      function p(x,y,z) { return [hub[0]+x*co-y*sn,hub[1]+x*sn+y*co,hub[2]+z]; }
      var center=p(0,0,0.016), ridge=p(0.092,0.080,0.061), corner=p(0.176,0.093,-0.016), tab=p(0.166,-0.041,-0.010);
      foldedFacet(g,center,corner,ridge,pair[0]); foldedFacet(g,ridge,corner,tab,pair[1]);
      foldedFacet(g,center,ridge,tab,pair[0]);
    });
    g.ell([0.012,1.183,0.073],[0.029,0.029,0.020],'#DBA96B','metal');
  });

  add('topShell', '진주 조개', function (g) {
    var cx=-0.008,cy=0.985,cz=-0.008, radius=0.29, spread=1.05;
    function sector(angle,r,front) {
      return [cx+Math.sin(angle)*r,cy+Math.cos(angle)*r*0.95,cz+r*r*0.42+front];
    }
    // Each neighboring pair of scallops shares a valley and rolls back toward the hinge.
    for (var i=0;i<7;i++) {
      var left=-spread+2*spread*i/7, right=-spread+2*spread*(i+1)/7, mid=(left+right)/2;
      var fan=Math.cos(mid*0.67), reach=radius*(0.78+0.22*fan), ridge=sector(mid,reach,0.017);
      var l=sector(left,reach*0.935,-0.002), r=sector(right,reach*0.935,-0.002), foot=sector(mid,0.007,0);
      foldedFacet(g,foot,l,ridge,i%2 ? '#DFA9A3' : '#E6B0A7');
      foldedFacet(g,foot,ridge,r,i%2 ? '#F1C6B2' : '#F4CBB8');
      g.tube([l,sector((left+mid)/2,reach*0.99,0.006),ridge,sector((mid+right)/2,reach*0.99,0.006),r],0.008,'#F7D8C0','ceramic');
      g.rod(sector(mid,0.050,0.003),sector(mid,reach*0.91,0.014),0.008,0.004,'#F2C8B5','ceramic');
    }
    g.ell([cx,0.977,0.067],[0.146,0.034,0.120],'#E3AEA4','ceramic');
    g.ell([cx+0.009,1.033,0.096],[0.067,0.065,0.061],'#F5EBD3','ceramic');
  });

  add('topMushroom', '버섯 정원', function (g) {
    function toadstool(x,root,z,s,color) {
      function outline(pairs) { return pairs.map(function(p) { return [s*p[0],s*p[1]]; }); }
      g.lathe([x,root,z],outline([[0,0],[0.059,0],[0.064,0.016],[0.057,0.044],[0.042,0.102],[0.042,0.166],[0.055,0.184],[0,0.187]]),'#E8D6B4','matte');
      g.lathe([x,root,z],outline([[0,0.174],[0.072,0.165],[0.124,0.171],[0.157,0.181],[0.165,0.191],[0,0.195]]),'#EBD2AD','matte');
      g.lathe([x,root,z],outline([[0,0.187],[0.148,0.183],[0.169,0.191],[0.169,0.205],[0.151,0.231],[0.122,0.265],[0.082,0.295],[0.045,0.307],[0.013,0.308],[0,0.309]]),color,'ceramic');
      [[-0.061,0.280,0.083,0.025], [0.086,0.244,0.112,0.020],[0.038,0.308,-0.032,0.018]].forEach(function (p) {
        g.ell([x+p[0]*s,root+p[1]*s,z+p[2]*s],[p[3]*s,p[3]*0.40*s,p[3]*s],'#FFE1B9','matte',[0.67,0,0.23]);
      });
    }
    toadstool(0.062,0.949,-0.028,1.04,'#C67767');
    toadstool(-0.125,0.951,0.070,0.64,'#D99C62');
  });

  add('topFeather', '깃펜 장식', function (g) {
    var sea='#3F8C8B', light='#7DB4A9', dark='#306F75', pearl='#E2C590';
    function wide(p) { return [p[0]*1.24,p[1],p[2]]; }
    function feather(a,b,c,color) { foldedFacet(g,wide(a),wide(b),wide(c),color); }
    var q=[-0.058,0.941,0.006], tip=[0.165,1.368,-0.043];
    var axis=[[-0.030,1.025,0.019],[0.003,1.095,0.022],[0.047,1.169,0.016],[0.100,1.259,-0.001],tip];
    g.tube([q,[-0.047,0.983,0.012],axis[0]].map(wide),0.012,'#A9784E','wood');
    // An unbroken arched rachis holds the convex vanes together. The wide side has a split
    // one third of the way up, the narrow side has two short cuts pointing towards the tip.
    var left=[axis[0],[-0.093,1.111,-0.003],[-0.085,1.200,-0.020],[-0.002,1.300,-0.036],tip];
    var right=[axis[0],[0.098,1.102,-0.013],[0.156,1.190,-0.027],[0.176,1.267,-0.035],tip];
    function strip(edge,i,color) {
      if(i>0) feather(axis[i],edge[i],edge[i+1],color);
      if(i<3) feather(axis[i],edge[i+1],axis[i+1],color);
    }
    strip(left,0,sea);
    var splitL=[-0.033,1.147,-0.004],lipL=[-0.094,1.148,-0.012],tipL=[-0.093,1.162,-0.014];
    feather(axis[1],left[1],lipL,sea);feather(axis[1],lipL,splitL,sea);
    feather(axis[1],splitL,axis[2],light);feather(splitL,tipL,left[2],light);feather(splitL,left[2],axis[2],light);
    strip(left,2,light);strip(left,3,light);
    strip(right,0,dark);
    [[1,[0.067,1.138,0.003],[0.133,1.144,-0.019],[0.136,1.157,-0.023]],
     [2,[0.115,1.226,-0.008],[0.171,1.227,-0.030],[0.173,1.240,-0.032]]].forEach(function (part) {
      var i=part[0], split=part[1], before=part[2], after=part[3];
      feather(axis[i],right[i],before,dark);feather(axis[i],before,split,dark);
      feather(axis[i],split,axis[i+1],sea);feather(split,after,right[i+1],sea);feather(split,right[i+1],axis[i+1],sea);
    });
    strip(right,3,sea);
    for(var i=0;i<4;i++) g.rod(wide(axis[i]),wide(axis[i+1]),0.009-i*0.0019,0.0071-i*0.0019,pearl,'matte');
  });
})(window.MoldyWardrobe);

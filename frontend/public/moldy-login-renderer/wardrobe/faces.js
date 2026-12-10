/* Face fittings use the same radii and vertical eye position as Moldy's body. */
(function (wardrobe) {
  'use strict';
  var brass = '#ab784d', gold = '#dfb877', silver = '#aebfc1';
  var clay = '#d68170', plum = '#70455a', tea = '#6d5649', teal = '#47736d';
  var cream = '#f5dfba', ink = '#4b5152', sides = [-1, 1];
  var faceX = 0.02;
  function skin(x, y) {
    var t = Math.max(0, Math.min(1, (y + .35) / .622));
    var r = .795 - .090 * t, dy = y - (-.35 + .622 * t);
    return Math.sqrt(Math.max(.004, r * r - dy * dy - x * x));
  }
  // Set a workshop plane tangent to the round face. Both the frame and its
  // lens use the same basis, including the slight tilt against the forehead.
  function plane(x, y, lift) {
    var z = skin(x, y);
    var rx = -Math.asin(Math.max(-.72, Math.min(.72, (y - .272) / .705)));
    return { origin: [x, y, z + lift], rotation: [rx, Math.atan2(x, z), 0] };
  }
  function point(base, x, y, z) {
    var rx = base.rotation[0], ry = base.rotation[1];
    var zz = y * Math.sin(rx) + z * Math.cos(rx);
    return [base.origin[0] + x * Math.cos(ry) + zz * Math.sin(ry),
      base.origin[1] + y * Math.cos(rx) - z * Math.sin(rx),
      base.origin[2] - x * Math.sin(ry) + zz * Math.cos(ry)];
  }
  // Sample cubic outlines; the tangent changes continuously at a rounded rim.
  function path(start, segments, detail) {
    var pts = [start], prev = start;
    segments.forEach(function (c) {
      for (var k = 1; k <= detail; k++) {
        var t = k / detail, u = 1 - t;
        pts.push([u*u*u*prev[0] + 3*u*u*t*c[0] + 3*u*t*t*c[2] + t*t*t*c[4],
          u*u*u*prev[1] + 3*u*u*t*c[1] + 3*u*t*t*c[3] + t*t*t*c[5]]);
      }
      prev = [c[4],c[5]];
    });
    return pts;
  }
  function oval(cx, cy, w, h, count) {
    return Array.from({ length: count }, function (_, i) {
      var a = i * 2 * Math.PI / count;
      return [cx + w * Math.cos(a), cy + h * Math.sin(a)];
    });
  }
  function stroke(g, base, points, radius, color, material, z) {
    g.tube(points.map(function (p) { return point(base, p[0], p[1], z || 0); }), radius, color, material || 'matte');
  }
  function eyes(g, opts) {
    var baseFor = {};
    sides.forEach(function (side) {
      var base = plane(faceX + side * (opts.space || .234), opts.y || .580, opts.lift || .053);
      baseFor[side] = base;
      var points = opts.outline.map(function (p) { return [side * p[0], p[1]]; });
      if (opts.lens) {
        var outline = points.slice();
        if (side < 0) outline.reverse();
        g.plate(point(base, 0, 0, -.006), outline, .011, .003, opts.lens, 'lens', base.rotation);
      }
      stroke(g, base, points.concat([points[0]]), opts.r || .016, opts.rim, opts.mat || 'matte');
      if (opts.brow) stroke(g, base, opts.brow.map(function (p) { return [p[0]*side,p[1]]; }), opts.browR || .024, opts.browColor, opts.browMat, .002);
      if (opts.arm !== false) {
        var hx = opts.hinge || [.184,.040], joint = point(base, hx[0]*side, hx[1], 0);
        // Sweep the temples along the changing radius of this frame's height.
        // High cat-eye rims meet a narrower part of the head than reading glasses.
        var span=[joint];
        [[.80,0,.026],[.98,-.003,.023],[1.18,-.012,.021],
          [1.39,-.036,.019],[1.57,-.069,.012]].forEach(function(knot){
          var y=joint[1]+knot[1],radius=skin(0,y)+knot[2];
          span.push([side*radius*Math.sin(knot[0]),y,radius*Math.cos(knot[0])]);
        });
        g.tube(span, opts.armR || .014, opts.armColor || opts.rim, opts.armMat || opts.mat || 'matte');
        g.ell(joint,[.026,.018,.019],opts.hardware || gold,'metal');
      }
    });
    var b = opts.bridge || [-.164,.055], l=point(baseFor[-1],-b[0],b[1],.004), r=point(baseFor[1],b[0],b[1],.004);
    var rise = opts.rise == null ? .030 : opts.rise;
    g.tube([l,[l[0]+(faceX-l[0])*.55,l[1]+rise*.8,l[2]+.011],
      [faceX,(l[1]+r[1])/2+rise,(l[2]+r[2])/2+.019],
      [r[0]+(faceX-r[0])*.55,r[1]+rise*.8,r[2]+.011],r],
      opts.bridgeR || .013,opts.bridgeColor || opts.rim,opts.bridgeMat || opts.mat || 'matte');
    return baseFor;
  }
  function face(id,label,build,framed) {
    wardrobe.define('face',id,label,build,{ framesEyes:!!framed });
  }

  var aviator = path([-.170,.064],[
    [-.177,.111,-.128,.125,-.043,.130],[.069,.139,.171,.131,.190,.079],
    [.219,.004,.145,-.112,.082,-.151],[.003,-.204,-.074,-.116,-.112,-.073],
    [-.140,-.038,-.168,.013,-.170,.064]],5).slice(0,-1);
  face('aviator','비행사 선글라스',function (g) {
    var b = eyes(g,{outline:aviator,space:.237,y:.592,rim:brass,mat:'metal',
      lens:'#527e76',bridge:[-.158,.085],hinge:[.194,.069],armColor:tea,r:.012});
    g.tube([point(b[-1],.13,.118,0),[faceX,.715,.602],point(b[1],-.13,.118,0)],.010, gold,'metal');
  },true);

  var cat = path([-.169,.054],[
    [-.154,.145,-.047,.130,.030,.133],[.109,.142,.168,.208,.214,.186],
    [.202,.105,.197,-.007,.146,-.068],[.095,-.139,-.037,-.151,-.107,-.101],
    [-.151,-.075,-.179,.006,-.169,.054]],5).slice(0,-1);
  face('cateye','고양이눈 안경',function (g) {
    var sweep = path([-.169,.054],[[-.154,.142,-.047,.131,.030,.133],[.109,.142,.168,.208,.214,.186]],5);
    eyes(g,{outline:cat,space:.236,rim:'#8c5562',brow:sweep,browColor:'#ab6573',browR:.022,
      hinge:[.201,.135],bridge:[-.166,.065],hardware:cream,armColor:'#89525e'});
  },true);

  var panto = path([-.17,.070],[
    [-.17,.144,-.08,.147,-.006,.149],[.080,.151,.180,.145,.185,.09],
    [.197,.007,.157,-.104,.091,-.140],[.029,-.170,-.075,-.160,-.122,-.108],
    [-.156,-.072,-.173,.008,-.17,.07]],5).slice(0,-1);
  face('browline','호박색 브로라인',function (g) {
    var brow = path([-.17,.072],[[-.17,.144,-.08,.147,-.006,.149],[.080,.151,.180,.145,.185,.09]],6);
    eyes(g,{outline:panto,rim:gold,mat:'metal',r:.012,brow:brow,browR:.032,browColor:'#916244',
      browMat:'wood',armColor:tea,armMat:'wood',hinge:[.182,.099],bridge:[-.170,.070],bridgeColor:brass});
  },true);

  var moon = path([-.175,.031],[
    [-.145,.044,.042,.018,.174,.055],[.166,-.049,.104,-.113,.013,-.120],
    [-.074,-.130,-.163,-.065,-.175,.031]],7).slice(0,-1);
  face('halfmoon','반달 독서경',function (g) {
    eyes(g,{outline:moon.map(function(p){return [p[0],p[1]<0?p[1]*.46:p[1]];}),y:.452,space:.273,lift:.039,rim:'#a66c50',mat:'metal',r:.014,
      bridge:[-.174,.029],rise:.046,armColor:'#6e4e41',hinge:[.169,.038]});
  },true);

  function clippedHex() {
    var points=[[.202,.015],[.123,.139],[-.093,.145],[-.186,.041],[-.132,-.095],[-.020,-.148],[.127,-.110]];
    var result=[];
    points.forEach(function (b,i) {
      var a=points[(i+points.length-1)%points.length],c=points[(i+1)%points.length];
      result.push([.13*a[0]+.87*b[0],.13*a[1]+.87*b[1]],b,[.13*c[0]+.87*b[0],.13*c[1]+.87*b[1]]);
    });
    return result;
  }
  face('honeycomb','육각 유리테',function (g) {
    eyes(g,{outline:clippedHex(),y:.589,space:.245,rim:'#839c96',r:.018,bridgeColor:gold,bridgeMat:'metal',
      hinge:[.200,.021],bridge:[-.182,.046],rise:.032,armColor:'#a6916a',hardware:gold});
  },true);

  var swim = path([-.160,.024],[
    [-.160,.096,-.07,.113,.013,.117],[.126,.124,.192,.105,.197,.035],
    [.200,-.048,.129,-.104,.019,-.111],[-.078,-.120,-.156,-.084,-.160,.024]],6).slice(0,-1);
  face('swimGoggles','물안경',function (g) {
    var b=eyes(g,{outline:swim,y:.573,space:.244,lift:.071,rim:'#486f83',mat:'rubber',lens:'#8fbdbd',r:.029,
      bridge:[-.159,.017],bridgeColor:'#d6a461',bridgeMat:'rubber',bridgeR:.020,rise:.015,arm:false});
    // The split elastic wraps the back of the head and meets at each lens lug.
    function strap(angle, side) {
      var back = (1 - Math.cos(angle)) * .5;
      var y = .590 - .067 * Math.sin(angle) ** 2 + side * (.012 + .038 * back);
      var radial = skin(0, y) + .011;
      return [radial * Math.sin(angle), y, radial * Math.cos(angle)];
    }
    sides.forEach(function (side) {
      var points = [point(b[1], .184, .032, 0)];
      var start = .86, span = 2 * (Math.PI - start);
      for (var i = 0; i <= 40; i++) points.push(strap(start + span * i / 40, side));
      points.push(point(b[-1], -.184, .032, 0));
      g.tube(points, .015, '#6d9a9b', 'rubber');
      g.box(strap(side * .98, 0), [.032,.038,.019], .009, cream, 'matte', [0,side*.98,0]);
    });
  },true);

  // A single curved bridge joins two panels of clear polycarbonate.
  var shield = path([-.171,.081],[
    [-.165,.151,-.041,.156,.050,.151],[.143,.149,.203,.145,.214,.086],
    [.228,.006,.192,-.088,.124,-.110],[.040,-.133,-.046,-.131,-.107,-.090],
    [-.123,-.026,-.137,.010,-.171,.027],[-.181,.045,-.173,.061,-.171,.081]],5).slice(0,-1);
  face('labshield','실험실 보안경',function (g) {
    var b=eyes(g,{outline:shield,y:.584,space:.225,lift:.084,lens:'#c7d9d4',rim:'#a6c1bd',r:.018,
      bridge:[-.171,.080],bridgeR:.021,rise:.027,hinge:[.204,.104],armColor:'#6c8e87',hardware:silver});
    sides.forEach(function(s){
      var a=point(b[s],s*.177,.116,0);
      g.ell(a,[.036,.021,.022],cream,'rubber',b[s].rotation);
    });
  },true);

  var heart = path([0,-.149],[
    [-.047,-.085,-.183,-.008,-.175,.084],[-.169,.163,-.056,.192,0,.099],
    [.053,.191,.17,.165,.177,.088],[.187,.003,.047,-.083,0,-.149]],7).slice(0,-1);
  face('heartwire','하트 안경',function (g) {
    eyes(g,{outline:heart,y:.586,space:.232,rim:'#ba6b75',r:.019,
      bridge:[-.172,.081],bridgeColor:gold,bridgeMat:'metal',hinge:[.171,.087],hardware:gold,armColor:'#ae7373'});
  },true);

  face('watchmaker','시계공 외눈 안경',function (g) {
    var b=plane(.259,.580,.029);
    var rim=oval(0,0,.175,.163,36);
    stroke(g,b,rim.concat([rim[0]]),.017,brass,'metal');
    // A monocle sits on two short galleries behind the rim. Keep their backs
    // seated on the jelly while the opening around the eye stays unobstructed.
    [-1,1].forEach(function(side){
      var inner=[];
      for(var i=-2;i<=2;i++){
        var a=side*Math.PI/2+i*.145;
        var front=point(b,.175*Math.cos(a),.163*Math.sin(a),0);
        var seat=[front[0],front[1],skin(front[0],front[1])+.004];
        inner.push(seat);
        if(Math.abs(i)===2)g.rod(front,seat,.008,.010,brass,'metal');
      }
      g.tube(inner,.012,'#997751','matte');
    });
    var fitting=point(b,.125,-.108,0);
    g.ell(fitting,[.035,.027,.021],gold,'metal',b.rotation);
    var chain=[[fitting[0],fitting[1]-.018,fitting[2]+.004],[.454,.415,.579],[.505,.345,.546],
      [.551,.328,.490],[.589,.357,.416],[.620,.431,.324],[.638,.472,.254]];
    g.tube(chain,.009,brass,'metal');
    g.ell(chain[chain.length-1],[.027,.031,.025],tea,'wood');
  },true);

  face('lapidary','세공사 루페',function(g){
    var b=plane(.249,.577,.100);
    var edge=oval(0,0,.119,.119,32);
    g.plate(b.origin,edge,.035,.009,'#abc4b7','lens',b.rotation);
    [0,-.059].forEach(function(z){
      var rr=z===0?.139:.151;
      g.ring(point(b,0,0,z),rr,.019,z===0?brass:tea,z===0?'metal':'rubber',b.rotation);
    });
    for(var i=0;i<14;i++) {
      var th=2*Math.PI*i/14,ca=Math.cos(th),sa=Math.sin(th);
      g.rod(point(b,ca*.140,sa*.140,0),point(b,ca*.151,sa*.151,-.059),.012,.015,'#79654d','wood');
    }
    var joint=point(b,.15,.014,-.03);
    g.ell(joint,[.030,.032,.024],gold,'metal');
    g.tube([joint,[.471,.601,.530],[.563,.606,.426],[.631,.585,.264],[.669,.539,.082]],.019,tea,'rubber');
  },true);

  face('stageMic','무대용 헤드 마이크',function(g){
    g.tube([[.638,.44,.128],[.664,.542,.139],[.652,.620,.183],[.620,.644,.260],
      [.601,.612,.319],[.617,.545,.308]],.024,'#877c7a','rubber');
    g.ell([.636,.509,.249],[.058,.099,.076],'#806577','rubber',[0,.49,-.18]);
    g.ell([.663,.520,.266],[.031,.060,.055],'#b59490','metal',[0,.49,-.18]);
    g.tube([[.629,.49,.290],[.585,.412,.445],[.517,.356,.556],[.432,.315,.627],[.335,.313,.682]],.014,ink,'metal');
    g.ell([.326,.316,.687],[.056,.036,.034],'#555358','rubber',[0,0,.12]);
  });

  function cheek(x,y,lift) { return plane(x,y,lift == null ? .011 : lift); }
  function laid(g,b,outline,depth,bevel,color,material) {
    g.plate(b.origin,outline,depth,bevel,color,material || 'ceramic',b.rotation);
  }
  var petal=path([0,.061],[[.052,.057,.050,.005,.021,-.033],[.011,-.044,.004,-.049,0,-.049],
    [-.010,-.043,-.056,-.007,-.044,.031],[-.039,.056,-.019,.069,0,.061]],4).slice(0,-1);
  face('peachPetals','살구꽃 볼 장식',function(g){
    var b=cheek(.434,.434,.021);
    for(var i=0;i<5;i++){
      var a=i*2*Math.PI/5+.16,c=Math.cos(a),sn=Math.sin(a);
      var outline=petal.map(function(p){
        var x=p[0]*.99, y=p[1]*1.05+.055;
        return [x*c-y*sn,x*sn+y*c];
      });
      laid(g,b,outline,.021,.006,i%2?'#e49e93':'#d68a7a','ceramic');
    }
    g.ell(point(b,0,0,.017),[.025,.026,.011],'#e5bc77','ceramic',b.rotation);
    var small=cheek(-.439,.421,.017);
    laid(g,small,petal.map(function(p){return [p[0]*.87-p[1]*.26,p[0]*.26+p[1]*.87];}),
      .017,.004,'#dd9c88','matte');
  });

  function star4(size){return [[0,size],[.24*size,.24*size],[.77*size,0],[.24*size,-.20*size],
    [0,-size],[-.25*size,-.22*size],[-.76*size,0],[-.25*size,.23*size]];}
  face('orbital','궤도별 볼 장식',function(g){
    var b=cheek(.444,.414,.024);
    g.ell(b.origin,[.075,.067,.023],'#bd9875','ceramic',b.rotation);
    var orbit=oval(0,0,.111,.038,25).map(function(p){return [p[0]*.94-p[1]*.34,p[0]*.34+p[1]*.94];});
    stroke(g,b,orbit.concat([orbit[0]]),.011,'#dbb77f','metal',.021);
    laid(g,cheek(.359,.469,.014),star4(.041),.014,.003,'#d4ac73','metal');
    laid(g,cheek(-.440,.419,.014),star4(.047),.016,.003,'#d6af80','metal');
  });

  face('ginghamPatch','격자 반창고',function(g){
    var b=cheek(.435,.416,.024);
    var a=.29,c=Math.cos(a),s=Math.sin(a);
    function pt(x,y){return [1.14*(x*c-y*s),1.28*(x*s+y*c)];}
    var outline=path([-.119,-.022],[[-.119,-.038,-.106,-.049,-.088,-.049],
      [-.021,-.050,.063,-.048,.095,-.046],[.111,-.044,.121,-.032,.120,-.013],
      [.117,.012,.124,.044,.093,.046],[.044,.049,-.027,.051,-.088,.049],
      [-.109,.049,-.12,.038,-.12,.021],[-.12,.006,-.12,-.007,-.119,-.022]],4).slice(0,-1).map(function(p){return pt(p[0],p[1]);});
    laid(g,b,outline,.017,.004,'#d4987b','fabric');
    [-.04,0,.04].forEach(function(x){stroke(g,b,[pt(x,-.042),pt(x,.044)],.006,'#efd6b8','fabric',.011);});
    [-.019,.018].forEach(function(y){stroke(g,b,[pt(-.111,y),pt(.112,y)],.006,'#ecd0ad','fabric',.011);});
  });

  face('kittenPaint','고양이 분장',function(g){
    var b=cheek(.020,.477,.013);
    var nose=path([0,-.037],[[-.010,-.036,-.064,.006,-.048,.022],[-.035,.040,.036,.039,.048,.022],
      [.063,.006,.011,-.033,0,-.037]],5).slice(0,-1);
    laid(g,b,nose,.014,.004,clay,'matte');
    sides.forEach(function(s){
      var p=cheek(faceX+s*.429,.411,.014);
      stroke(g,p,[[s*-.062,.018],[s*.052,.042]],.010,'#986953','matte',.003);
      stroke(g,p,[[s*-.057,-.014],[s*.061,-.026]],.009,'#986953','matte',.003);
    });
  });

  face('butterflyClip','나비 옆핀',function(g){
    var b=cheek(-.465,.640,.032);
    var wing=path([.005,0],[[.021,.043,.054,.105,.103,.096],[.156,.082,.127,.027,.077,-.005],
      [.116,-.024,.090,-.076,.056,-.066],[.023,-.060,.012,-.026,.005,0]],5).slice(0,-1);
    sides.forEach(function(s){
      laid(g,b,wing.map(function(p){return [p[0]*s*1.22,(p[1]+s*.013)*1.22];}),.027,.005,s<0?'#a498bb':'#b4aac6','ceramic');
      stroke(g,b,[[s*.024,.013],[s*.095,.068]],.009,'#ead2bc','matte',.017);
    });
    g.ell(point(b,0,.008,.020),[.013,.061,.013],brass,'metal',b.rotation);
    g.ell(point(b,0,.063,.022),[.019,.019,.016],gold,'metal',b.rotation);
  });
})(window.MoldyWardrobe);

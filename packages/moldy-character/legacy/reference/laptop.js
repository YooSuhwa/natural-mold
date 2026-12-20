  var HANDS = { none: 0, mug: 1, pencil: 2, wrench: 3, laptop: 4 };

    '  }else if(uHand==4){',
    '    vec3 m=hand-vec3(-0.24,-0.068,0.29);m.xz=rot(-0.46)*m.xz;',
    '    vec3 sc=m;sc.x-=0.24*sc.y;sc.yz=rot(-0.09)*sc.yz;sc.y-=0.183;',
    '    float scr=sdBox(sc,vec3(0.235,0.170,0.004),0.019);',
    '    vec3 deck=m-vec3(-0.026,-0.005,-0.172);',
    '    float bs=sdBox(deck,vec3(0.242,0.004,0.160),0.016);',
    '    float hinge=sdCap(m,vec3(-0.201,0.014,-0.021),vec3(0.195,0.014,-0.021),0.015);',
    '    article=U(article,vec2(min(scr,min(hinge,bs)),17.));',
    '  }',

    else if (look.hand === 'laptop') held = '<path d="M63.5 95.4 L76 94.3 L92 95.4 L88.2 98 L64.5 97 Z" fill="#9d9693"/><path d="M74 95.3 L78.1 78.4 Q78.4 77.1 80 77.1 L100.7 77.1 Q102.1 77.1 101.7 78.8 L98 94.7 Q97.6 96.2 96.3 96.2 L75 96.6 Z" fill="' + paint('shell') + '"/><ellipse cx="88.4" cy="85.8" rx="1.8" ry="1.6" fill="#ded6cf"/>' + grip;

      (look.hand === 'laptop' ? gradient('linear', 'shell', 'x2="82%" y2="100%"', stop(0, '#d7d1cb', 1) + stop(1, '#a8a2a4', 1)) : '') +

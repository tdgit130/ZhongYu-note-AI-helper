(() => {
  'use strict';
  const names = {ink:'#212a2c',black:'#212a2c', blue:'#2563eb', red:'#c83836', green:'#147c5b', orange:'#b65b17', purple:'#5f4e81', teal:'#176c62', gray:'#647875', grey:'#647875', yellow:'#987119', pink:'#a54169', cyan:'#157b89', brown:'#8c5334'};
  const fn = {sin:Math.sin,cos:Math.cos,tan:Math.tan,asin:Math.asin,acos:Math.acos,atan:Math.atan,arctan:Math.atan,sqrt:Math.sqrt,exp:Math.exp,ln:Math.log,log:Math.log,log10:Math.log10,abs:Math.abs,fabs:Math.abs,floor:Math.floor,ceil:Math.ceil};
  // Arithmetic DSL only. No evaluating JavaScript or accepting arbitrary D3 code.
  function expression(src) {
    src=src.replaceAll('**','^').replaceAll('²','^2').replaceAll('³','^3');
    if(src.length>140) throw Error('expression size');
    const tokens=src.match(/\d+(?:\.\d*)?|\.\d+|[a-z]+|[+\-*/^()]/gi)||[];
    if(tokens.join('')!==src || !tokens.length) throw Error('expression');
    let i=0;
    function primary(){
      const t=tokens[i++];
      if(t==='('){const a=sum(); if(tokens[i++]!==')') throw Error('group'); return a;}
      if(t==='x') return x=>x;
      if(t==='e'||t==='pi') return ()=>t==='e'?Math.E:Math.PI;
      if(t && /^(?:\d|\.)/.test(t)) return ()=>+t;
      if(Object.hasOwn(fn,t) && tokens[i]==='('){const a=primary();return x=>fn[t](a(x));}
      throw Error('operand');
    }
    function power(){const a=primary();if(tokens[i]!=='^')return a;i++;const b=unary();return x=>Math.pow(a(x),b(x));}
    function unary(){const t=tokens[i];if(t==='+'||t==='-'){i++;const a=unary();return x=>t==='-'?-a(x):a(x);}return power();}
    function product(){let a=unary();while(i<tokens.length){const t=tokens[i];if(t==='*'||t==='/')i++;else if(!/^(?:\d|\.|[a-z]|\()/.test(t))break;const l=a,b=unary();a=x=>t==='/'?l(x)/b(x):l(x)*b(x);}return a;}
    function sum(){let a=product();while(tokens[i]==='+'||tokens[i]==='-'){const t=tokens[i++],l=a,b=product();a=x=>t==='+'?l(x)+b(x):l(x)-b(x);}return a;}
    const f=sum();if(i!==tokens.length)throw Error('trailing');return f;
  }
  let serial=0;
  window.spaceFlowLabels = svg => {
    const frame = svg.viewBox.baseVal;
    const occupied = [];
    for (const line of svg.querySelectorAll('line')) {
      const box = line.getBBox();
      const pad = line.hasAttribute('marker-end') ? 6 : 2;
      occupied.push({left:box.x-pad, right:box.x+box.width+pad,
        top:box.y-pad, bottom:box.y+box.height+pad});
    }
    const arrowLabels = svg.querySelectorAll('text:not([dominant-baseline])');
    const captions = svg.querySelectorAll('text[dominant-baseline]');
    for (const label of [...arrowLabels, ...captions]) {
      const box = label.getBBox();
      const width = box.width + 4, height = box.height + 4;
      const left = box.x - 2, top = box.y - 2;
      let best, distance = Infinity;
      occupied.sort((first, second) => first.left - second.left);
      const tryRow = row => {
        if (row < 0 || row + height > frame.height) return;
        const verticalCost = 2 * (row - top) ** 2;
        if (verticalCost >= distance) return;
        const tryGap = (start, end) => {
          if (end - start < width) return;
          const column = Math.max(start, Math.min(left, end - width));
          const cost = (column - left) ** 2 + verticalCost;
          if (cost < distance) { best = [column, row]; distance = cost; }
        };
        let start = 0;
        for (const rect of occupied) {
          if (rect.top >= row + height || rect.bottom <= row) continue;
          tryGap(start, Math.min(frame.width, rect.left));
          start = Math.max(start, rect.right);
        }
        tryGap(start, frame.width);
      };
      tryRow(Math.max(0, Math.min(top, frame.height-height)));
      if (distance > 0) {
        for (const rect of occupied) { tryRow(rect.top-height); tryRow(rect.bottom); }
      }
      const [column, row] = best || [left, top];
      if (column !== left || row !== top) label.setAttribute('transform', `translate(${column-left},${row-top})`);
      occupied.push({left:column, right:column+width, top:row, bottom:row+height});
    }
  };
  window.drawLectureFigure = source => {
    let axes=false, grid=false, stretch=false, aspectSet=false, bounds;
    const items=[], xs=[],ys=[];
    const collect = (x,y) => {if(Number.isFinite(x)&&Number.isFinite(y)&&Math.abs(x)<1e6&&Math.abs(y)<1e6){xs.push(x);ys.push(y);}};
    const n = (v, i) => {const a=Number(v[i]); if(!Number.isFinite(a)||Math.abs(a)>1e6) throw Error('coordinate');return a;};
    const steps = {circle:3, point:2,dot:2,seg:4,line:4,arrow:4,rect:4,arc:5,angle:6,text:2};
    const color = a => a.find(t=>Object.hasOwn(names,t)||/^#[a-f0-9]{3}(?:[a-f0-9]{3})?$/i.test(t));
    for(const raw of source.split('\n').slice(0,180)){
      const line=raw.trim(); if(!line||line.startsWith('#')||line.startsWith('//')) continue;
      const [head,...labels]=line.split('|'); const label=labels.join('|').trim().slice(0,90);
      const [cmd,...a]=head.trim().split(/\s+/);
      try {
        if(cmd==='canvas'||cmd==='range'){const b=[0,1,2,3].map(i=>n(a,i));if(b[0]<b[1]&&b[2]<b[3])bounds=b;continue;}
        if(cmd==='axes'){axes=true;continue;} if(cmd==='grid'){grid=true;continue;}
        if(cmd==='aspect'){stretch=['fill','stretch'].includes(a[0]);aspectSet=true;continue;}
        const c=color(a), ink=names[c]||c||'var(--ink)';
        let v=[], pts;
        if(cmd==='func'){
          const f=expression(a[0]), lo=n(a,1), hi=n(a,2);if(lo>=hi)continue;
          pts=Array.from({length:241},(_,i)=>{const x=lo+(hi-lo)*i/240;return [x,f(x)];});
          for(const [x,y] of pts)collect(x,y);
        } else if(cmd==='poly'){
          v=a.filter(k=>/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$/.test(k)).map((_,i,ar)=>n(ar,i));
          pts=Array.from({length:Math.floor(v.length/2)},(_,i)=>v.slice(2*i,2*i+2));
          if(pts.length<2)continue;for(const p of pts) collect(...p);
        } else if(Object.hasOwn(steps,cmd)){
          v=Array.from({length:steps[cmd]},(_,i)=>n(a,i));
          if(cmd==='circle'||cmd==='arc'){if(v[2]<=0)continue;collect(v[0]-v[2],v[1]-v[2]);collect(v[0]+v[2],v[1]+v[2]);}
          else for(let i=0;i<v.length;i+=2)collect(v[i],v[i+1]);
        } else continue;
        items.push({cmd, v, pts, ink, label, fill:a.includes('fill')});
      } catch { /* ignore only the invalid command */ }
    }
    if(!items.length) return null;
    // A tall bar chart drawn in its natural coordinate aspect becomes an
    // unreadable sliver inside the landscape canvas. Bars that share a
    // baseline are a chart, not a scale drawing, so fill the available width.
    const bars = items.filter(item => item.cmd==='rect' && item.fill);
    const flow = !axes && !grid && items.some(item => item.cmd === 'arrow') && items.some(item => item.cmd === 'text')
      && items.every(item => ['text','seg','arrow'].includes(item.cmd));
    if (flow && !aspectSet && items.every(({cmd,v}) => cmd === 'text' || v[0] === v[2] || v[1] === v[3])) stretch = true;
    if(!aspectSet && bars.length>=3 && !items.some(item => ['circle','arc','angle'].includes(item.cmd))
       && bars.every(item => Math.abs(item.v[1]-bars[0].v[1])<1e-9)) stretch=true;
    if(!bounds){if(axes)collect(0,0);const x0=d3.min(xs)||0,x1=d3.max(xs)||0,y0=d3.min(ys)||0,y1=d3.max(ys)||0;
      const a=(x1-x0||2)*.14,b=(y1-y0||2)*.14;bounds=[x0-a,x1+a,y0-b,y1+b];}
    const [a,b,c,d]=bounds, W=486,H=276,p=31;
    const wr=W-2*p,hr=H-2*p;
    const scale=Math.min(wr/(b-a),hr/(d-c));
    const sx=d3.scaleLinear([a,b],stretch?[p,W-p]:[W/2-(b-a)*scale/2,W/2+(b-a)*scale/2]);
    const sy=d3.scaleLinear([c,d],stretch?[H-p,p]:[H/2+(d-c)*scale/2,H/2-(d-c)*scale/2]);
    const svg=d3.create('svg').attr('viewBox',`0 0 ${W} ${H}`).attr('width',W).attr('height',H).attr('role','img');
    if (flow) svg.classed('flow-diagram', true);
    const id='plot-'+(++serial), clip=svg.append('defs').append('clipPath').attr('id',id);
    clip.append('rect').attr('x',sx(a)-1).attr('y',sy(d)-1).attr('width',sx(b)-sx(a)+2).attr('height',sy(c)-sy(d)+2);
    const g=svg.append('g').attr('clip-path',`url(#${id})`), labels=svg.append('g');
    const coords = (path, pts) => path.attr('d',d3.line().defined(q=>Number.isFinite(q[1])&&Math.abs(q[1])<1e6).x(q=>sx(q[0])).y(q=>sy(q[1]))(pts));
    const vector=(x,y,u,v,ink,w=1.65)=>g.append('line').attr('x1',sx(x)).attr('y1',sy(y)).attr('x2',sx(u)).attr('y2',sy(v)).attr('stroke',ink).attr('stroke-width',w);
    const txt=(x,y,s,ink,anchor='start')=>{if(!s)return;let px=sx(x)+6,py=sy(y)-7;
      if(px>W-110){px-=12;anchor='end';}py=Math.max(14,Math.min(H-7,py));
      labels.append('text').attr('x',px).attr('y',py).attr('text-anchor',anchor).attr('font-size',12).attr('font-weight',650).attr('fill',ink).attr('paint-order','stroke').attr('stroke','var(--paper)').attr('stroke-width',2.6).text(s);};
    if(grid){for(const x of sx.ticks(7))vector(x,c,x,d,'var(--rule)',.8);for(const y of sy.ticks(6))vector(a,y,b,y,'var(--rule)',.8);}
    if(axes){const ax=Math.max(c,Math.min(d,0)), ay=Math.max(a,Math.min(b,0));
      const options=[['translate(0,'+sy(ax)+')',d3.axisBottom(sx).ticks(7).tickSizeOuter(0)],['translate('+sx(ay)+',0)',d3.axisLeft(sy).ticks(6).tickSizeOuter(0)]];
      for(const [t,f] of options) svg.append('g').attr('transform',t).attr('color','var(--muted)').call(f);
      txt(b,ax,'x','var(--muted)');txt(ay,d,'y','var(--muted)');}
    for(const item of items){const {cmd,v,pts,ink,label,fill}=item, [x,y,u,z,r0,r1]=v;
      if(cmd==='circle'){
        g.append('ellipse').attr('cx',sx(x)).attr('cy',sy(y)).attr('rx',Math.abs(sx(0)-sx(u))).attr('ry',Math.abs(sy(0)-sy(u))).attr('stroke',ink).attr('stroke-width',2.1).attr('fill','none');
        if(!items.some(k=>['point','dot'].includes(k.cmd)&&k.v[0]===x&&k.v[1]===y))txt(x,y,label,ink);
      } else if(cmd==='seg'||cmd==='arrow'||cmd==='line'){
        let p1=[x,y],p2=[u,z];
        if(cmd==='line'){const dx=u-x,dy=z-y, t=2*Math.max(b-a,d-c)/Math.max(1e-9,Math.hypot(dx,dy));p1=[x-t*dx,y-t*dy];p2=[u+t*dx,z+t*dy];}
        const q=vector(...p1,...p2,ink,cmd==='arrow'?2.2:1.8);
        if(cmd==='arrow'){
          const m=svg.select('defs').append('marker').attr('id',id+'-a'+items.indexOf(item)).attr('viewBox','0 0 10 10').attr('refX',9).attr('refY',5).attr('markerWidth',5).attr('markerHeight',5).attr('orient','auto');
          m.append('path').attr('d','M0,0L10,5L0,10Z').attr('fill',ink);q.attr('marker-end',`url(#${m.attr('id')})`);
        } txt(u,z,label,ink);
      } else if(cmd==='point'||cmd==='dot'){
        g.append('circle').attr('cx',sx(x)).attr('cy',sy(y)).attr('r',cmd==='dot'?3:4).attr('fill',cmd==='dot'?ink:'var(--paper)').attr('stroke',ink).attr('stroke-width',1.8);txt(x,y,label,ink);
      } else if(cmd==='rect'||cmd==='poly'){
        const p2=pts||[[x,y],[u,y],[u,z],[x,z]];
        g.append('polygon').attr('points',p2.map(p=>[sx(p[0]),sy(p[1])].join(',')).join(' ')).attr('stroke',ink).attr('stroke-width',1.7).attr('fill',fill?ink:'none').attr('fill-opacity',.16);
        if(label)txt((x+u)/2,Math.max(y,z),label,ink);
      } else if(cmd==='func'){
        coords(g.append('path').attr('stroke',ink).attr('stroke-width',2.05).attr('fill','none'),pts);
        const p2=pts.filter(p=>Number.isFinite(p[1])&&p[1]>=c&&p[1]<=d).at(-1);if(p2)txt(...p2,label,ink);
      } else if(cmd==='arc'||cmd==='angle'){
        const angle=cmd==='angle';const cx=angle?u:x,cy=angle?z:y;
        let f=angle?Math.atan2(y-cy,x-cx):z*Math.PI/180, l=angle?Math.atan2(r1-cy,r0-cx):r0*Math.PI/180;
        if(l<f) l+=Math.ceil((f-l)/(2*Math.PI))*2*Math.PI;
        if(angle&&l-f>Math.PI)[f,l]=[l,f+2*Math.PI];
        const rad=angle?16/Math.max(1e-8,Math.abs(sx(1)-sx(0))):u;
        const arc=t=>[cx+rad*Math.cos(t),cy+rad*Math.sin(t)];
        const points=angle&&Math.abs(l-f-Math.PI/2)<.05 ? [arc(f),[cx+rad*(Math.cos(f)+Math.cos(l)),cy+rad*(Math.sin(f)+Math.sin(l))],arc(l)] : Array.from({length:33},(_,k)=>arc(f+(l-f)*k/32));
        coords(g.append('path').attr('stroke',ink).attr('stroke-width',1.75).attr('fill','none'),points);
        txt(...arc((f+l)/2),label,ink);
      } else if(cmd==='text') {
        // Standalone text denotes a position, not a point's offset label.
        labels.append('text').attr('x',sx(x)).attr('y',sy(y))
          .attr('text-anchor','middle').attr('dominant-baseline','central')
          .attr('font-size',12).attr('font-weight',650).attr('fill',ink)
          .attr('paint-order','stroke').attr('stroke','var(--paper)')
          .attr('stroke-width',2.6).text(label);
      }
    }
    // Element-based construction keeps labels as text, never executable SVG markup.
    return svg.node();
  };
})();

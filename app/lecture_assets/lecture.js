(() => {
  'use strict';
  const md = window.markdownit({html: false, linkify: false, breaks: false});
  const esc = md.utils.escapeHtml;
  const one = (q, e = document) => e.querySelector(q);
  const make = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  };
  const unicodeScripts = [
    ['⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿˣᵘᵗᵐ', '0123456789+-=()nxutm', '^'],
    ['₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₙₓ', '0123456789+-=()nx', '_']
  ];
  const mathHTML = (tex, display, env) => {
    const original = tex.trim();
    for (const [from, to, mark] of unicodeScripts) {
      tex = tex.replace(new RegExp(`[${from}]+`, 'gu'), s => mark + '{' + Array.from(s, c => to[from.indexOf(c)]).join('') + '}');
    }
    // A CJK font is loaded for annotations embedded with \\text, not for the math glyphs.
    try {
      return katex.renderToString(tex.replaceAll('\uE000','|'), {
        displayMode: display, throwOnError: true, strict: 'ignore', trust: false,
        maxSize: 15, maxExpand: 500, output: 'html'
      });
    } catch (e) {
      env.mathErrors.push(String(e.message).slice(0, 190));
      return '<code class="math-error">' + esc(original.replaceAll('\uE000','|')) + '</code>';
    }
  };
  function closeAt(src, end, from, limit) {
    for (let i = from; i < limit; i++) {
      if (src.startsWith(end, i) && (end !== '$' || src[i + 1] !== '$')) return i;
      if (src[i] === '\\') i++;
    }
    return -1;
  }
  const blockEnvs = /^(\\begin\{(align\*?|aligned|alignedat|alignat\*?|gather\*?|gathered|multline\*?|equation\*?|cases)\})/;
  function mathInline(state, silent) {
    const {src, pos, posMax} = state;
    const ls = src.slice(pos);
    const del = ls.startsWith('\\(') ? ['\\(', '\\)'] : ls.startsWith('\\[') ? ['\\[', '\\]'] : ls.startsWith('$$') ? ['$$','$$'] : ls[0] === '$' && !/^\$\s/.test(ls) ? ['$','$'] : null;
    const chem = /^\\(?:ce|pu)\{/.exec(ls);
    let content, next;
    if (del) {
      const i = closeAt(src, del[1], pos + del[0].length, posMax);
      if (i < 0 || i === pos + del[0].length || (del[0] === '$' && /\s/.test(src[i-1]))) return false;
      content = src.slice(pos + del[0].length, i);
      next = i + del[1].length;
    } else if (chem) {
      let depth = 1, i = pos + chem[0].length;
      for (; i < posMax && depth; i++) {
        if (src[i] === '\\') i++;
        else if (src[i] === '{') depth++;
        else if (src[i] === '}') depth--;
      }
      if (depth) return false;
      content = src.slice(pos, i); next = i;
    } else return false;
    if (!silent) state.push('note_math_inline','math',0).content = content;
    state.pos = next;
    return true;
  }
  function mathBlock(state, start, end, silent) {
    const get = i => state.src.slice(state.bMarks[i] + state.tShift[i], state.eMarks[i]);
    const first = get(start);
    const env = blockEnvs.exec(first);
    const del = first.startsWith('\\[') ? ['\\[','\\]'] : first.startsWith('$$') ? ['$$','$$'] : env ? [env[1], '\\end{' + env[2] + '}'] : null;
    if (!del || state.sCount[start] - state.blkIndent >= 4) return false;
    let tex = first.slice(del[0].length), index = start, ix = closeAt(tex, del[1], 0, tex.length);
    while (ix < 0 && ++index < end) {
      const tail = get(index);
      const found = closeAt(tail, del[1], 0, tail.length);
      if (found >= 0) ix = tex.length + 1 + found;
      tex += '\n' + tail;
    }
    if (ix < 0 || tex.slice(ix + del[1].length).trim()) return false;
    if (silent) return true;
    let body = tex.slice(0,ix).trim();
    if (env) body = del[0] + body + del[1];
    else if (/\\\\/.test(body) && !/\\begin\{/.test(body)) body = '\\begin{aligned}' + body + '\\end{aligned}';
    const t = state.push('note_math_block','div',0);
    t.map = [start,index + 1]; t.content = body; state.line = index + 1;
    return true;
  }
  md.inline.ruler.before('escape','note_math',mathInline);
  md.block.ruler.before('fence','note_math_block',mathBlock, {alt: ['paragraph','reference','blockquote','list']});
  md.renderer.rules.note_math_inline = (ts,i,o,env) => mathHTML(ts[i].content,false,env);
  md.renderer.rules.note_math_block = (ts,i,o,env) => '<div class="display-math">' + mathHTML(ts[i].content,true,env) + '</div>\n';
  md.renderer.rules.image = (ts,i,o,env) => {
    const src = ts[i].attrGet('src');
    const pic = Object.hasOwn(env.images, src) ? env.images[src] : null;
    const alt = (ts[i].children || []).map(t => t.content).join('') || '图片';
    return pic ? '<img src="' + esc(pic) + '" alt="' + esc(alt) + '">' : '<span class="missing-image">[' + esc(alt) + '：图片未随笔记提供]</span>';
  };
  const oldFence = md.renderer.rules.fence;
  md.renderer.rules.fence = (ts,i,o,env,self) => {
    const token=ts[i], lang=token.info.trim().split(/\s+/)[0].toLowerCase();
    if (['figure','fig','diagram','plot','graph'].includes(lang)) {
      const art = window.drawLectureFigure(token.content);
      if (art) return '<figure class="plot">' + art.outerHTML + '</figure>\n';
    }
    const rec = env.visuals[token.map && token.map[0]];
    if (!rec || !rec.items.length) return oldFence(ts,i,o,env,self);
    if (rec.kind === 'photo') return rec.items.map(p => '<figure class="photo"><img src="' + esc(p.art) + '"><figcaption>' + esc(p.label) + '</figcaption></figure>\n').join('');
    return '<div class="gallery">' + rec.items.map(p => p.art ? '<figure><img src="' + esc(p.art) + '"><figcaption>' + esc(p.label) + '</figcaption></figure>' : '<figure><code>' + esc(p.label) + '</code></figure>').join('') + '</div>\n';
  };
  // markdown-it follows CommonMark: `**bold.**text` is NOT a valid closing run
  // (punctuation before `**`, letter after), so the model's favourite
  // `**含公式$...$。**紧接正文` leaks literal stars onto the page.
  // Swap paired `**` for private-use markers before parsing, restore after render.
  const BOLD_O='\uE300', BOLD_C='\uE301';
  function protectBold(line) {
    let out='', i=0;
    while (i < line.length) {
      const a=line.indexOf('**', i);
      if (a<0) { out+=line.slice(i); break; }
      const b=line.indexOf('**', a+2);
      if (b<0) { out+=line.slice(i); break; }
      out += line.slice(i,a) + BOLD_O + line.slice(a+2,b) + BOLD_C;
      i=b+2;
    }
    return out;
  }
  // markdown-it scans table pipes before inline tokens; protect pipes inside TeX only.
  function prepare(raw) {
    let fence = null, display = null;
    return raw.split('\n').map(line => {
      const f = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line);
      if (f && (!fence || (fence[0] === f[1][0] && f[1].length >= fence.length && !f[2].trim()))) {
        fence = fence ? null : f[1]; return line;
      }
      if (fence || display) {
        if (display && line.includes(display)) display = null;
        return line;
      }
      const s = line.trimStart();
      for (const [a,b] of [['\\[','\\]'],['$$','$$']]) {
        if (s.startsWith(a) && !s.slice(a.length).includes(b)) { display = b; return line; }
      }
      const env = blockEnvs.exec(s);
      if (env && !s.includes('\\end{' + env[2] + '}')) { display = '\\end{' + env[2] + '}'; return line; }
      let out = line;
      if (out.includes('|')) {
        out = out.replace(/`+[^`]*`+|\$\$[^$\n]*\$\$|\$[^$\n]+\$|\\\([^\n]*?\\\)|\\\[[^\n]*?\\\]/g,
          m => m.startsWith('`') ? m : m.replaceAll('\\|','\uE001').replaceAll('|','\uE000').replaceAll('\uE001','\\Vert '));
      }
      return protectBold(out);
    }).join('\n');
  }
  window.parseLecture = raw => md.parse(prepare(raw), {}).filter(t => t.type === 'fence').map(t => ({line:t.map[0], lang:t.info.trim().split(/\s+/)[0].toLowerCase(), text:t.content}));
  window.lectureImageRefs = raw => [...new Set(md.parse(prepare(raw), {}).flatMap(t=>t.children||[]).filter(t=>t.type==='image').map(t=>t.attrGet('src')))];
  function extractTitle(raw) {
    return raw.replace(/^\s*#\s+[^\n]*(?:\n|$)/, '');
  }
  function compact(tokens) {
    // Combine short, single-line equations with surrounding soft-wrapped prose only
    // when there is no blank line. Display math with layout commands stays display math.
    const simple = t => t.type === 'note_math_block' && t.content.length <= 118 && !/\\(?:begin|frac|dfrac|tfrac|sqrt|sum|int|prod|boxed|ce|pu|over|underset|overset)\b|\\\\/.test(t.content);
    for (let i=1; i<tokens.length-1; i++) {
      const t = tokens[i];
      if (!simple(t)) continue;
      const frag = t.content;
      if (tokens[i-1].type === 'paragraph_close' && tokens[i-2]?.type === 'inline' && tokens[i-2].map?.[1] === t.map[0]) {
        const p = tokens[i-2];
        const x = Object.assign(Object.create(Object.getPrototypeOf(t)), t, {type:'note_math_inline'});
        const space = new t.constructor('text','',0); space.content = ' ';
        p.children.push(space,x); p.map[1] = t.map[1];
        tokens.splice(i,1); i--;
      } else if (tokens[i+1].type === 'paragraph_open' && tokens[i+2]?.type === 'inline' && tokens[i+2].map?.[0] === t.map[1]) {
        const p = tokens[i+2];
        const x = Object.assign(Object.create(Object.getPrototypeOf(t)), t, {type:'note_math_inline'});
        const space = new t.constructor('text','',0); space.content = ' ';
        p.children.unshift(x,space); p.map[0] = t.map[0];
        tokens.splice(i,1); i--;
      }
    }
    return tokens;
  }
  function newSheet(data, number, narrow) {
    const s=make('article','sheet'+(number===1?' first':''));
    const rail=make('aside','rail');
    const folio=make('div','folio');
    folio.append(make('span','number','01'),make('span','total','/ 99'));
    const reading=data.density==='reading';
    if(!reading) rail.append(make('span','brand',data.model));
    rail.append(folio);
    rail.append(number===1 ? make('div','rail-date',data.date) : make('div','note-title rail-title',data.title));
    const outline=make('ol','outline');
    rail.append(outline);
    if(data.answerModel || !reading) {
      const foot=make('footer','foot');
      if(data.answerModel) foot.append(make('span','answer-model',data.answerModel));
      else foot.append(make('span','review-notice','AI 生成 · 请核对'));
      rail.append(foot);
    }
    s.append(rail);
    if(number===1) {
      const head=make('header','mast');
      head.append(make('h1','note-title',data.title));
      s.append(head);
    }
    const copy=make('main','copy'+(narrow?' narrow':''));
    if(narrow) copy.append(make('section','column'),make('section','column'));
    s.append(copy);
    document.body.append(s);
    return {s,copy, columns: narrow?[...copy.children]:[copy], rail, outline};
  }
  const CN_NUM=/^\s*[一二三四五六七八九十百]+\s*[、．.]\s*/;
  const KINDS=[
    ['answer', /^\s*【?(?:最终答案|参考答案|答案|答|结论)】?\s*(?:[：:]|$)/],
    ['caution', /^\s*【?(?:注意|易错点?|提醒|误区|陷阱|警惕)】?\s*(?:[：:]|$)/],
    ['example', /^\s*【?(?:例题?|典例|示例)\s*[0-9一二三四五六七八九十]*】?\s*(?:[：:．.]|$)/],
    ['step', /^\s*(?:第[一二三四五六七八九十0-9]+步|步骤\s*[0-9一二三四五六七八九十]+|Step\s*\d+)/i]
  ];
  const kindOf = text => KINDS.find(([,re]) => re.test(text))?.[0];
  const blank = n => !n || (n.nodeType===Node.TEXT_NODE && !n.data.trim());
  function leadOf(block) {
    let first=block.firstChild;
    while(first && blank(first) && first.nextSibling) first=first.nextSibling;
    return first?.nodeType===Node.ELEMENT_NODE && first.tagName==='STRONG' ? first : null;
  }
  function splitHeading(h) {
    if(h.children.length) return;
    const text=h.textContent.trim().replace(/[。．]$/,'');
    const top=/^H[12]$/.test(h.tagName);
    const sep=(top ? /\s*(?:｜|\s\|\s|：)\s*/ : /\s*(?:｜|\s\|\s)\s*/).exec(text);
    const cut=sep && sep.index>0 && (sep[0].trim()!=='：' || sep.index<=14) ? sep.index : -1;
    const head=cut>0 ? text.slice(0,cut) : text;
    const sub=cut>0 ? text.slice(cut+sep[0].length) : '';
    const num=top && CN_NUM.exec(head);
    h.replaceChildren();
    if(num) h.append(make('span','num',num[0].trim()),head.slice(num[0].length));
    else h.append(head);
    if(sub) h.append(make('span','sub',sub));
  }
  // 英文句段交给拉丁衬线字体：中文字体会把 ’ 排成全角，I’d 变成 I’ d。
  const LATIN_RUN=/(?:[A-Za-z][A-Za-z0-9’'\-]*(?:[ ,.;:!?"“”‘’()\-–—\/]+[A-Za-z0-9][A-Za-z0-9’'\-]*)+|[A-Za-z]+[’'][A-Za-z]+)[.!?,;:)"”’]*/g;
  function markEnglish(paper) {
    for(const em of paper.querySelectorAll('em'))
      if(/[A-Za-z]/.test(em.textContent) && !/\p{Script=Han}/u.test(em.textContent)) em.classList.add('en');
    const walker=document.createTreeWalker(paper, NodeFilter.SHOW_TEXT);
    const nodes=[];
    while(walker.nextNode()) {
      const node=walker.currentNode;
      if(/[A-Za-z]{2}/.test(node.data) && !node.parentElement.closest('.katex,code,pre,svg,.en')) nodes.push(node);
    }
    for(const node of nodes) {
      let last=0, parts=null;
      for(const match of node.data.matchAll(LATIN_RUN)) {
        parts ??= document.createDocumentFragment();
        parts.append(node.data.slice(last,match.index), make('span','en',match[0]));
        last=match.index+match[0].length;
      }
      if(parts) { parts.append(node.data.slice(last)); node.replaceWith(parts); }
    }
  }
  // “标签 + 英文例句 + 中文释义”拆成三层；整段只有英文的作为范文段落。
  function bilingual(paper) {
    for(const block of paper.querySelectorAll(':scope > p, li, li > p:first-child')) {
      const em=[...block.children].find(e=>e.matches('em.en'));
      if(!em) continue;
      let clean=true;
      for(let n=em.previousSibling; n; n=n.previousSibling)
        if(!blank(n) && !(n.nodeType===Node.ELEMENT_NODE && n.matches('strong.lead'))) { clean=false; break; }
      if(!clean) continue;
      const rest=[];
      for(let n=em.nextSibling; n; n=n.nextSibling) rest.push(n);
      const tail=rest.map(n=>n.textContent).join('').trim();
      if(!tail) {
        if(block.parentElement===paper && block.tagName==='P' && !em.previousElementSibling) {
          block.classList.add('passage');
          const next=block.nextElementSibling;
          if(next?.tagName==='P' && !next.className && /^\p{Script=Han}/u.test(next.textContent.trim())
             && !/[A-Za-z]/.test(next.textContent)) next.classList.add('translation');
        }
        continue;
      }
      if(!/^[\p{Script=Han}（(“]/u.test(tail)) continue;
      em.classList.add('sentence');
      if(rest[0].nodeType===Node.TEXT_NODE) rest[0].data=rest[0].data.trimStart();
      const gloss=make('span','gloss');
      gloss.append(...rest);
      em.after(gloss);
    }
  }
  // 模型常把小节标题写成单独一行的 **加粗**，把要点写成段首加粗。这里把它们还原成
  // 真正的层级：独立加粗行升为标题，段首加粗成为引导语，并识别例题、答案和易错提示。
  function structure(paper) {
    // 行内公式是原子盒，浏览器会在“（”与公式之间、公式与“，”之间断行，这里把它们粘在一起。
    for(const k of paper.querySelectorAll('.katex')) {
      if(k.closest('.katex-display')) continue;
      const prev=k.previousSibling, next=k.nextSibling;
      const open=prev?.nodeType===Node.TEXT_NODE && /[（(“‘《【〔［]$/.exec(prev.data);
      const close=next?.nodeType===Node.TEXT_NODE && /^[，。、；：！？）)”’》】〕］]/.exec(next.data);
      if(!open && !close) continue;
      const glue=make('span','glue');
      k.replaceWith(glue);
      if(open) { prev.data=prev.data.slice(0,-1); glue.append(open[0]); }
      glue.append(k);
      if(close) { next.data=next.data.slice(close[0].length); glue.append(close[0]); }
    }
    for(const p of [...paper.querySelectorAll(':scope > p')]) {
      const strong=leadOf(p);
      const text=p.textContent.trim();
      if(!strong || strong.textContent.trim()!==text || text.length>42 || kindOf(text)==='answer') continue;
      const h=make(CN_NUM.test(text)?'h2':'h3');
      h.append(...strong.childNodes);
      p.replaceWith(h);
    }
    for(const h of paper.querySelectorAll(':scope > :is(h1,h2,h3)')) {
      splitHeading(h);
      if(/^(?:最终|参考)?答案$|^结论$/.test(h.textContent.trim()))
        h.nextElementSibling?.matches('p,ul,ol,.display-math') && h.nextElementSibling.classList.add('answer');
    }
    for(const block of paper.querySelectorAll(':scope > p, :scope > blockquote > p, li, li > p:first-child')) {
      const strong=leadOf(block);
      if(strong && strong.textContent.trim().length<=64 && block.textContent.trim()!==strong.textContent.trim()
         || strong && block.parentElement===paper && kindOf(strong.textContent)) strong.classList.add('lead');
      if(!block.matches('p') || block.parentElement!==paper) continue;
      const kind=kindOf(strong ? strong.textContent : block.textContent);
      if(kind && (strong || kind==='answer' && /[：:]/.test(block.textContent.slice(0,8)))) block.classList.add(kind);
    }
    markEnglish(paper);
    bilingual(paper);
  }
  function sections(paper) {
    const heads=[...paper.querySelectorAll(':scope > :is(h1,h2,h3)')];
    if(!heads.length) return [];
    const top=Math.min(...heads.map(h=>+h.tagName[1]));
    const list=heads.filter(h=>+h.tagName[1]===top);
    if(list.length<2) return [];
    return list.map((h,i)=>{
      h.dataset.sec=i;
      const label=(h.firstChild?.nodeType===Node.ELEMENT_NODE && h.firstChild.classList.contains('num')
        ? h.firstChild.textContent + [...h.childNodes].slice(1).filter(n=>!n.classList?.contains('sub')).map(n=>n.textContent).join('')
        : [...h.childNodes].filter(n=>!n.classList?.contains('sub')).map(n=>n.textContent).join('')).replace(/\s+/g,' ').trim();
      return label.length>22 ? label.slice(0,21)+'…' : label;
    });
  }
  function fillOutline(sheets, labels) {
    if(!labels.length) return;
    let active=-1;
    for(const p of sheets) {
      const starts=[...p.s.querySelectorAll('[data-sec]')].map(h=>+h.dataset.sec);
      const firstBlock=p.columns[0].firstElementChild;
      const here=new Set(starts);
      if(active>=0 && !(firstBlock?.dataset.sec)) here.add(active);
      if(starts.length) active=starts.at(-1);
      const focus=here.size ? Math.min(...here) : 0;
      const from=Math.max(0, Math.min(focus-2, labels.length-8));
      labels.slice(from, from+8).forEach((label,i)=>{
        p.outline.append(make('li', here.has(from+i)?'here':'', label));
      });
    }
  }
  const measureWidth = n => Math.max(0, ...[...n.querySelectorAll('.katex-html')].map(e => {
    const range = document.createRange(); range.selectNodeContents(e);
    return range.getBoundingClientRect().width;
  }));
  const heading = n => /^H[1-6]$/.test(n.tagName) || (n.tagName === 'P' && n.children.length === 1 && n.firstElementChild.tagName === 'STRONG' && n.textContent.trim() === n.firstElementChild.textContent.trim());
  const introduces = (node, next) => node.tagName==='P' && node.textContent.trim().length<96
    && /(?:[：:]|(?:可得|得到|得出|解得|有|得|因此|所以)[，,：:。]?)\s*$/.test(node.textContent)
    && next?.matches('.display-math,figure,table,.gallery,.visual-pair,ul,ol');
  function protectTableWords(paper) {
    const segmenter = typeof Intl.Segmenter === 'function'
      ? new Intl.Segmenter('zh', {granularity:'word'}) : null;
    for (const cell of paper.querySelectorAll('th,td')) {
      if (/^\p{Script=Han}{1,6}$/u.test(cell.textContent.trim()) && !cell.querySelector('.katex,code,img,br')) {
        cell.classList.add('table-term');
        continue;
      }
      if (!segmenter) continue;
      const walker = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
      const nodes = [];
      while (walker.nextNode()) {
        const node = walker.currentNode;
        if (/\p{Script=Han}/u.test(node.data) && !node.parentElement.closest('.katex,code,svg')) nodes.push(node);
      }
      for (const node of nodes) {
        const words = document.createDocumentFragment();
        for (const {segment} of segmenter.segment(node.data)) {
          words.append(/^\p{Script=Han}{2,}$/u.test(segment) ? make('span','table-term',segment) : segment);
        }
        node.replaceWith(words);
      }
    }
  }
  function tablePart(el, rows) {
    const t=el.cloneNode(true); const body=one('tbody',t);
    body.replaceChildren(...rows.map(r => r.cloneNode(true)));
    return t;
  }
  function proseParts(node) {
    const ends=[];
    function visit(child) {
      if(child.nodeType===Node.TEXT_NODE) {
        for(const match of child.data.matchAll(/\s+|[\p{Script=Latin}\p{N}_]+|./gsu))
          ends.push([child,match.index+match[0].length]);
      } else if(child.matches('.katex,img,br,svg') || !child.childNodes.length) {
        ends.push([child.parentNode,Array.prototype.indexOf.call(child.parentNode.childNodes,child)+1]);
      } else child.childNodes.forEach(visit);
    }
    node.childNodes.forEach(visit);
    if(ends.length<2) return null;
    return [ends, (parts,offset) => {
      const range=document.createRange(); range.selectNodeContents(node);
      if(offset) range.setStart(...ends[offset-1]);
      if(offset+parts.length<ends.length) range.setEnd(...parts.at(-1));
      let fragment=range.cloneContents();
      let ancestor=range.commonAncestorContainer;
      if(ancestor.nodeType===Node.TEXT_NODE) ancestor=ancestor.parentNode;
      while(ancestor!==node) {
        const parent=ancestor.cloneNode(false); parent.append(fragment); fragment=parent;
        ancestor=ancestor.parentNode;
      }
      const block=node.cloneNode(false); block.append(fragment); return block;
    }];
  }
  function variants(n) {
    if (n.tagName === 'TABLE' && n.tBodies[0]?.rows.length>1) {
      // Recompute natural column widths in the destination column. Widths
      // measured in the off-screen wide source cause cell content to overflow.
      const parts=[...n.tBodies[0].rows];
      return [parts, a=>tablePart(n,a)];
    }
    if(n.matches('ul,ol,.gallery') && n.children.length>1) {
      return [[...n.children], (a, offset) => {
        const t=n.cloneNode(false); t.append(...a.map(x=>x.cloneNode(true)));
        if(n.tagName==='OL') t.start=(n.start||1)+offset;
        return t;
      }];
    }
    if(n.tagName==='PRE') {
      const parts=n.textContent.replace(/\n$/,'').split('\n');
      if(parts.length>1) return [parts, a=> { const t=n.cloneNode(false); t.append(make('code','',a.join('\n'))); return t; }];
    }
    if(n.matches('p,blockquote')) return proseParts(n);
    if(n.matches('ol,ul') && n.children.length===1) {
      const child=proseParts(n.firstElementChild);
      if(child) return [child[0], (parts,offset)=>{
        const list=n.cloneNode(false), item=child[1](parts,offset);
        if(offset) item.style.listStyleType='none';
        list.append(item); return list;
      }];
    }
    return null;
  }
  function fitLarge(node, area) {
    const w = area.clientWidth, h=area.clientHeight-10;
    const wide=Math.max(w,node.scrollWidth,measureWidth(node));
    const tall=node.getBoundingClientRect().height;
    const scale=Math.min(1,w/wide,h/Math.max(1,tall));
    if(scale>=1) return node;
    const wrap=make('div','fit-box');
    wrap.style.height=Math.ceil(tall*scale)+'px';
    wrap.style.setProperty('--fit-width',w+'px');
    node.replaceWith(wrap); wrap.append(node);
    node.style.transform=`scale(${scale})`;
    return wrap;
  }
  window.composeLecture = async data => {
    document.body.classList.toggle('reading', data.density==='reading');
    document.body.classList.toggle('compact', !!data.compact);
    const env={visuals:data.visuals,images:data.images,mathErrors:[]};
    const paper=one('#source');
    const src=prepare(extractTitle(data.raw));
    paper.innerHTML=md.renderer.render(compact(md.parse(src,env)),md.options,env)
      .split(BOLD_O).join('<strong>').split(BOLD_C).join('</strong>');
    for(let g=one('.gallery',paper);g;) {
      let n=g.nextElementSibling;
      while(n?.classList.contains('gallery')) { g.append(...n.children); n.remove(); n=g.nextElementSibling; }
      g=Array.from(paper.querySelectorAll('.gallery')).find(x=>x.compareDocumentPosition(g)&Node.DOCUMENT_POSITION_PRECEDING);
    }
    for(const img of paper.querySelectorAll('p > img:only-child')) {
      if(img.parentNode.textContent.trim()) continue;
      const f=make('figure','photo'); img.parentNode.replaceWith(f); f.append(img);
      if(img.alt) f.append(make('figcaption','',img.alt));
    }
    await Promise.all([...paper.querySelectorAll('img')].map(x=>x.decode().catch(()=>{})));
    structure(paper);
    const labels=sections(paper);
    protectTableWords(paper);
    await document.fonts.ready;
    paper.querySelectorAll('svg.flow-diagram').forEach(window.spaceFlowLabels);
    const nodes=[...paper.children];
    // 默认单栏：页边栏已把行宽收到约 46 字，自动双栏只会让视线来回跳。双栏仅在显式要求时启用。
    const half=(paper.clientWidth-40)/2;
    const narrow=data.layout==='columns' &&
      !nodes.some(n=>measureWidth(n)>half && !n.matches('figure') || n.tagName==='TABLE' && (n.rows[0]?.cells.length>4 || n.scrollWidth>half));
    // In a wide, single-column layout, put a diagram beside its short lead-in
    // and derivation rather than leaving its entire row empty on both sides.
    if(!narrow) {
      for(let i=0;i<nodes.length;i++) {
        const plot=nodes[i];
        if(!plot.matches('figure.plot')) continue;
        const lead=nodes[i-1], next=nodes[i+1];
        const withLead=lead?.tagName==='P' && lead.textContent.trim().length>12 && measureWidth(lead)<440;
        const withMath=next?.matches('.display-math') && measureWidth(next)<440;
        if(!withLead && !withMath) continue;
        const pair=make('div','visual-pair'), copy=make('div','visual-copy');
        if(withLead) copy.append(lead);
        if(withMath) copy.append(next);
        pair.append(copy,plot);
        nodes.splice(i-(withLead?1:0),1+copy.childElementCount,pair);
        if(withLead) i--;
      }
    }
    const sheets=[]; let current, area, index=0;
    function advance() {
      if(current && index+1<current.columns.length) area=current.columns[++index];
      else { current=newSheet(data,sheets.length+1,narrow); sheets.push(current); index=0; area=current.columns[0]; }
    }
    advance();
    const within = (a,e) => e.getBoundingClientRect().bottom <= a.getBoundingClientRect().bottom - 1;
    function place(n, look, after) {
      const has=!!area.lastElementChild;
      area.append(n);
      let ok=within(area,n);
      const lead = introduces(n,look);
      if(ok && look && has && (heading(n)||lead)) {
        // 标题必须带走后文能放下的最小一块；连续标题时一起看下一个正文块，列表按分页规则至少两项。
        const probes=[look.cloneNode(true)];
        if(after && (heading(look)||introduces(look,after))) probes.push(after.cloneNode(true));
        area.append(...probes);
        const last=probes.at(-1), box=last.getBoundingClientRect();
        const needed=last.matches('ul,ol') && last.children.length ? last.children[0].getBoundingClientRect().bottom-box.top
          : Math.min(box.height, last.matches('p,blockquote,ul,ol')?48: last.matches('figure,.visual-pair,.gallery,.display-math')?Infinity:95);
        ok=box.top+needed <= area.getBoundingClientRect().bottom - 1;
        probes.forEach(probe=>probe.remove());
      }
      if(!ok) { n.remove(); return false; }
      if(n.scrollWidth>area.clientWidth+3 && n.matches('table,.display-math')) fitLarge(n,area);
      return true;
    }
    function paginate(n,look,after) {
      if(n.tagName==='HR' && !area.children.length) return;
      if(place(n,look,after)) return;
      if(area.children.length && (heading(n)||introduces(n,look))) {
        advance();
        if(place(n,look,after)) return;
      }
      const v=variants(n);
      if(!v) {
        if(area.children.length) { advance(); if(place(n,look,after)) return; }
        area.append(n);
        if(n.matches('figure,.display-math,.visual-pair,.gallery,table')) fitLarge(n,area);
        return;
      }
      const [parts,build]=v;
      let pos=0;
      while(pos<parts.length) {
        let lo=1,hi=parts.length-pos,best=0;
        while(lo<=hi) {
          const m=(lo+hi)>>1, trial=build(parts.slice(pos,pos+m),pos);
          area.append(trial); const good=within(area,trial); trial.remove();
          if(good) {best=m;lo=m+1;} else hi=m-1;
        }
        let min=area.children.length && pos===0 && parts.length>2 && !heading(area.lastElementChild) ? 2 : 1;
        if(min===2 && best===1) {
          // 只有一项放得下时，若这一项本身已有两行以上，就先放下，不必整块挪页留出大片空白。
          const trial=build(parts.slice(pos,pos+1),pos); area.append(trial);
          if(trial.getBoundingClientRect().height>=56) min=1;
          trial.remove();
        }
        if(best<min && area.children.length) {advance();continue;}
        if(best) { area.append(build(parts.slice(pos,pos+best),pos)); pos+=best; }
        else {
          const piece=build(parts.slice(pos,pos+1),pos);
          if(n.matches('ol,ul') && parts[0] instanceof Element) paginate(piece);
          else { area.append(piece); if(piece.matches('table,.gallery')) fitLarge(piece,area); }
          pos++;
        }
        if(pos<parts.length) advance();
      }
    }
    nodes.forEach((node,index)=>paginate(node,nodes[index+1],nodes[index+2]));
    const used = p => p.columns.map(a=>a.lastElementChild?a.lastElementChild.getBoundingClientRect().bottom-a.getBoundingClientRect().top:0);
    const last = sheets.at(-1);
    const remainder = used(last).reduce((sum, v)=>sum+v,0) / (last.copy.clientHeight * last.columns.length);
    if (!data.compact && sheets.length > 1 && remainder < .23) {
      sheets.forEach(p=>p.s.remove());
      return window.composeLecture({...data, compact:true});
    }
    paper.remove();
    sheets.forEach((p,i)=>{
      one('.number',p.rail).textContent=String(i+1).padStart(2,'0');
      one('.total',p.rail).textContent='/ '+String(sheets.length).padStart(2,'0');
    });
    fillOutline(sheets, labels);
    await document.fonts.ready;
    const height=Math.max(0,...used(sheets[0]));
    const overflow=sheets.reduce((sum,p)=>sum+p.columns.reduce((count,a)=>count+[...a.children].filter(n=>!within(a,n)).length,0),0);
    return {size:34, height:Math.round(height*2),room:Math.floor(sheets[0].copy.clientHeight*2),paragraphs:nodes.length,
      pageCount:sheets.length, mathCount:document.querySelectorAll('.katex').length, mathErrors:env.mathErrors, overflow,
      fontReady:[['470','Serif'],['620','Sans']].every(([weight,family])=>
        document.fonts.check(`${weight} ${getComputedStyle(sheets[0].copy).fontSize} "Noto ${family} SC Variable"`,'学习')),
      layout:narrow?'columns':'single'};
  };
})();

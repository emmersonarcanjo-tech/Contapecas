// Stories do Instagram (1080x1920) com as fotos do buffet, nas cores da Tili (preto, vermelho C8102E, dourado D4A017), com logo e WhatsApp.
// Nenhum texto nos 266 px de cima e nos 276 px de baixo (ficam atrás dos botões do Instagram); a foto pode ocupar a tela toda.
// Uso: node story_buffet.js <spec.json> <pasta de saída> [--video]
//   gera um JPG por tela ("<arquivo> - story 1.jpg", 2, 3...) e, com --video, um MP4 sem som ("<arquivo> - video.mp4").
//   Precisa do playwright, do ffmpeg (só para o vídeo) e da fonte Inter instalada (sem ela a arte sai em Arial).
// spec (caminhos relativos ao spec): { "logo", "whatsapp", "assinatura", "arquivo", "telas": [
//   { "tipo": "capa",    "foto", "olho", "titulo", "selo", "chamada", "preco", "un", "frase" },
//   { "tipo": "mosaico", "olho", "titulo", "sub" (aceita <b>), "itens": [ { "foto", "nome", "preco", "un" } ] },   (de 4 a 6 itens; com 5, o último ocupa a largura toda)
//   { "tipo": "final",   "foto", "olho", "titulo", "selo", "sub", "chamada", "preco", "un", "cta" } ] }
//   Em qualquer foto: "zoom" (ex.: 1.6 aproxima) e "pos" (ex.: "40% 90%", que parte da foto aparece). Preço sempre como texto "2,99".
// A foto de fundo de uma tela com preço grande deve mostrar uma peça DAQUELE preço (para ninguém entender que a peça da foto custa aquilo).
// No vídeo, cada item do mosaico vira uma cena de tela cheia (foto + nome + preço): 3,6 s de capa + 1,9 s por item + 3,8 s de final (15 s com 4 itens, 16,9 s com 5).
// Se algum texto sair da área segura, o programa avisa com "ATENÇÃO" e termina com erro.
const { chromium } = require('playwright'); const fs = require('fs'); const path = require('path'); const { execFileSync } = require('child_process');
const VERM = '#C8102E', OURO = '#D4A017', W = 1080, H = 1920, TOPO = 266, BASE = 276;
const specPath = path.resolve(process.argv[2]), outDir = path.resolve(process.argv[3]), VIDEO = process.argv.includes('--video');
const spec = JSON.parse(fs.readFileSync(specPath, 'utf8')); const dir = path.dirname(specPath);
const esc = s => String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;');
const cache = {}; const uri = f => cache[f] || (cache[f] = `data:image/${/\.png$/i.test(f) ? 'png' : /\.webp$/i.test(f) ? 'webp' : 'jpeg'};base64,` + fs.readFileSync(path.resolve(dir, f)).toString('base64'));
const LOGO = uri(spec.logo);
const preco = (p, cls = '') => { if (p == null || p === '') throw new Error('falta o preço em alguma tela do spec'); const [i, c = ''] = String(p).replace('.', ',').split(',');
  return `<div class="preco ${cls}"><i>R$</i><b>${esc(i)}</b><u>,${esc(c.padEnd(2, '0'))}</u></div>`; };
const FONE = '<svg viewBox="0 0 24 24"><path d="M6.62 10.79c1.44 2.83 3.76 5.14 6.59 6.59l2.2-2.2c.27-.27.67-.36 1.02-.24 1.12.37 2.33.57 3.57.57.55 0 1 .45 1 1V20c0 .55-.45 1-1 1-9.39 0-17-7.61-17-17 0-.55.45-1 1-1h3.5c.55 0 1 .45 1 1 0 1.25.2 2.45.57 3.57.11.35.03.74-.25 1.02l-2.2 2.2z"/></svg>';
const zap = d => `<div class="zap an" data-d="${d}"><div class="ic">${FONE}</div><div><div class="zl">WhatsApp</div><div class="zn">${esc(spec.whatsapp)}</div></div></div>`;
const CSS = `
  * { box-sizing: border-box; margin: 0; padding: 0 }
  html, body { width: ${W}px; height: ${H}px; background: #0c0c0c; overflow: hidden }
  body { font-family: Inter, Arial, sans-serif; color: #fff; position: relative }
  .tela { position: absolute; inset: 0; overflow: hidden; background: #0c0c0c; isolation: isolate }
  .bg { position: absolute; inset: -2%; background-size: cover; background-position: center; transform-origin: 50% 55%; filter: saturate(1.12) brightness(1.08) contrast(1.03) }
  .ov { position: absolute; inset: 0 }
  .logo { background: #fff; border-radius: 18%; display: flex; align-items: center; justify-content: center; box-shadow: 0 8px 28px rgba(0,0,0,.6); flex: none }
  .logo img { width: 86%; height: 84%; object-fit: contain }
  .olho { font-weight: 900; color: ${OURO}; text-transform: uppercase; white-space: nowrap; text-shadow: 0 2px 12px rgba(0,0,0,.9) }
  .tit { font-weight: 900; font-style: italic; text-transform: uppercase; white-space: nowrap; text-shadow: 0 6px 30px rgba(0,0,0,.75), 0 2px 6px rgba(0,0,0,.6) }
  .selo { position: relative; display: inline-block; font-weight: 900; font-style: italic; text-transform: uppercase; white-space: nowrap; z-index: 1 }
  .selo:before { content: ""; position: absolute; inset: 0; background: ${VERM}; border-radius: 14px 44px 18px 48px; transform: rotate(-1.6deg) skewX(-9deg); z-index: -1; box-shadow: 0 10px 30px rgba(0,0,0,.5) }
  .preco { display: inline-flex; align-items: flex-start; background: ${VERM}; border: 6px solid ${OURO}; color: #fff; font-weight: 900; line-height: 1; box-shadow: 0 12px 34px rgba(0,0,0,.6); white-space: nowrap }
  .preco i { font-style: normal } .preco u { text-decoration: none }
  .cham { font-weight: 800; text-transform: uppercase; white-space: nowrap; text-shadow: 0 2px 14px rgba(0,0,0,.95) }
  .un { font-weight: 800; white-space: nowrap; text-shadow: 0 2px 12px rgba(0,0,0,.95) }
  .frase { font-weight: 700; text-shadow: 0 2px 14px rgba(0,0,0,.95); text-wrap: balance }
  .zap { display: inline-flex; align-items: center; gap: 18px; text-align: left; white-space: nowrap }
  .zap .ic { width: 78px; height: 78px; border-radius: 50%; background: ${OURO}; display: flex; align-items: center; justify-content: center; flex: none; box-shadow: 0 6px 20px rgba(0,0,0,.5) }
  .zap .ic svg { width: 44px; height: 44px; fill: #141414 }
  .zap .zl { font-size: 30px; font-weight: 700; color: rgba(255,255,255,.92); line-height: 1.1; text-shadow: 0 2px 10px rgba(0,0,0,.9) }
  .zap .zn { font-size: 50px; font-weight: 900; color: ${OURO}; line-height: 1.1; letter-spacing: .5px; text-shadow: 0 2px 12px rgba(0,0,0,.9) }
  .col { position: absolute; left: 54px; right: 54px; display: flex; flex-direction: column; align-items: center; text-align: center }

  /* capa */
  .capa .ov { background: linear-gradient(to bottom, rgba(8,8,8,.84) 0%, rgba(8,8,8,.6) 20%, rgba(8,8,8,.3) 40%, rgba(8,8,8,.05) 50%, rgba(8,8,8,.38) 62%, rgba(8,8,8,.8) 80%, rgba(8,8,8,.95) 100%) }
  .capa .topo { top: ${TOPO}px }
  .capa .logo { width: 128px; height: 128px }
  .capa .olho { font-size: 38px; letter-spacing: 9px; margin-top: 26px }
  .capa .tit { font-size: 178px; line-height: .98; letter-spacing: -6px; margin-top: 6px }
  .capa .selo { font-size: 116px; line-height: 1.08; letter-spacing: -3px; padding: 2px 46px 10px; margin-top: 4px }
  .capa .base { bottom: ${BASE}px }
  .capa .cham { font-size: 46px; letter-spacing: 5px }
  .capa .preco { border-radius: 64px; padding: 4px 50px 16px 44px; margin-top: 14px }
  .capa .preco i { font-size: 66px; margin: 34px 12px 0 0 } .capa .preco b { font-size: 216px; letter-spacing: -6px } .capa .preco u { font-size: 104px; margin-top: 26px }
  .capa .un { font-size: 44px; margin-top: 10px; color: ${OURO} }
  .capa .frase { font-size: 42px; margin-top: 22px }
  .capa .zap { margin-top: 26px }

  /* mosaico */
  .mosaico .glow { position: absolute; inset: 0; background: radial-gradient(900px 620px at 20% 8%, rgba(200,16,46,.55), rgba(200,16,46,0) 70%), radial-gradient(800px 520px at 90% 100%, rgba(212,160,23,.2), rgba(212,160,23,0) 70%) }
  .mosaico .cab { position: absolute; left: 54px; right: 54px; top: ${TOPO}px; display: flex; align-items: center; gap: 26px }
  .mosaico .logo { width: 132px; height: 132px }
  .mosaico .olho { font-size: 30px; letter-spacing: 5px }
  .mosaico .tit { font-size: 80px; line-height: 1; letter-spacing: -2.5px; margin-top: 6px }
  .mosaico .grade { position: absolute; left: 54px; right: 54px; top: ${TOPO + 162}px; display: grid; grid-template-columns: 1fr 1fr; gap: 22px }
  .card { position: relative; height: var(--h, 508px); border-radius: 30px; overflow: hidden; border: 3px solid rgba(212,160,23,.75); box-shadow: 0 12px 30px rgba(0,0,0,.5); background: #151515 }
  .card.larga { grid-column: 1 / -1 }
  .card .bg { inset: 0 }
  .card .ov { background: linear-gradient(to bottom, rgba(0,0,0,0) 46%, rgba(0,0,0,.6) 68%, rgba(0,0,0,.92) 100%) }
  .card .inf { position: absolute; left: 22px; right: 18px; bottom: 20px; display: flex; align-items: flex-end; justify-content: space-between; gap: 10px }
  .card .nm { font-size: 44px; font-weight: 900; font-style: italic; text-transform: uppercase; line-height: 1; letter-spacing: -1px; text-shadow: 0 2px 10px rgba(0,0,0,.9) }
  .card .pc { display: flex; flex-direction: column; align-items: flex-end; gap: 4px; flex: none }
  .card .preco { border-width: 4px; border-radius: 30px; padding: 4px 16px 8px 14px }
  .card .preco i { font-size: 24px; margin: 9px 5px 0 0 } .card .preco b { font-size: 56px; letter-spacing: -1px } .card .preco u { font-size: 32px; margin-top: 5px }
  .card .un { font-size: 24px; color: #fff }
  .mosaico .rod { bottom: ${BASE}px }
  .mosaico .frase { font-size: 37px; line-height: 1.15 } .mosaico .frase b { color: ${OURO}; font-weight: 900 }
  .mosaico .zap { margin-top: 16px } .mosaico .zap .ic { width: 64px; height: 64px } .mosaico .zap .ic svg { width: 36px; height: 36px } .mosaico .zap .zl { font-size: 26px } .mosaico .zap .zn { font-size: 42px }

  /* final */
  .final .ov { background: linear-gradient(to bottom, rgba(8,8,8,.86) 0%, rgba(8,8,8,.68) 22%, rgba(8,8,8,.58) 46%, rgba(8,8,8,.1) 56%, rgba(8,8,8,.45) 66%, rgba(8,8,8,.84) 82%, rgba(8,8,8,.96) 100%) }
  .final .topo { top: ${TOPO}px }
  .final .logo { width: 128px; height: 128px }
  .final .olho { font-size: 36px; letter-spacing: 8px; margin-top: 26px }
  .final .tit { font-size: 132px; line-height: 1; letter-spacing: -4px; margin-top: 8px }
  .final .selo { font-size: 118px; line-height: 1.08; letter-spacing: -3px; padding: 2px 44px 10px; margin-top: 6px }
  .final .frase { font-size: 42px; line-height: 1.2; margin-top: 30px; max-width: 900px }
  .final .base { bottom: ${BASE}px }
  .final .cham { font-size: 40px; letter-spacing: 4px }
  .final .linha { display: flex; align-items: center; gap: 22px; margin-top: 14px }
  .final .preco { border-radius: 46px; padding: 4px 30px 12px 26px }
  .final .preco i { font-size: 44px; margin: 20px 8px 0 0 } .final .preco b { font-size: 128px; letter-spacing: -3px } .final .preco u { font-size: 66px; margin-top: 14px }
  .final .un { font-size: 46px; color: ${OURO} }
  .final .cta { font-size: 46px; font-weight: 900; margin-top: 30px; text-shadow: 0 2px 14px rgba(0,0,0,.95) }
  .final .zap { margin-top: 20px }
  .final .ass { font-size: 30px; font-weight: 600; color: #e9e7e7; margin-top: 16px; text-shadow: 0 2px 10px rgba(0,0,0,.9) }

  /* item (só no vídeo) */
  .item .ov { background: linear-gradient(to bottom, rgba(8,8,8,.88) 0%, rgba(8,8,8,.5) 20%, rgba(8,8,8,.05) 36%, rgba(8,8,8,.05) 56%, rgba(8,8,8,.7) 76%, rgba(8,8,8,.95) 100%) }
  .item .cab { position: absolute; left: 54px; right: 54px; top: ${TOPO}px; display: flex; align-items: center; gap: 22px }
  .item .logo { width: 104px; height: 104px }
  .item .olho { font-size: 28px; letter-spacing: 5px }
  .item .tit2 { font-size: 54px; font-weight: 900; font-style: italic; text-transform: uppercase; letter-spacing: -1.5px; line-height: 1.05; text-shadow: 0 3px 16px rgba(0,0,0,.9) }
  .item .base { bottom: ${BASE}px }
  .item .tit { font-size: 150px; line-height: 1; letter-spacing: -5px }
  .item .linha { display: flex; align-items: center; gap: 24px; margin-top: 18px }
  .item .preco { border-radius: 56px; padding: 4px 38px 14px 32px }
  .item .preco i { font-size: 54px; margin: 26px 10px 0 0 } .item .preco b { font-size: 168px; letter-spacing: -4px } .item .preco u { font-size: 84px; margin-top: 20px }
  .item .un { font-size: 50px; color: ${OURO} }
`;
const img = (f, o = {}) => `style="background-image:url(${uri(f)})${o.zoom ? `;background-size:${o.zoom * 100}% auto` : ''}${o.pos ? `;background-position:${o.pos}` : ''}"`;
const telas = {
  capa: t => `<div class="bg" ${img(t.foto, t)}></div><div class="ov"></div>
    <div class="col topo"><div class="logo an" data-d="0"><img src="${LOGO}"></div><div class="olho an" data-d=".12">${esc(t.olho)}</div>
      <div class="tit an" data-d=".25">${esc(t.titulo)}</div><div class="selo an" data-d=".45">${esc(t.selo)}</div></div>
    <div class="col base"><div class="cham an" data-d=".85">${esc(t.chamada)}</div><div class="an" data-d="1">${preco(t.preco)}</div><div class="un an" data-d="1.1">${esc(t.un)}</div>
      <div class="frase an" data-d="1.35">${esc(t.frase)}</div>${zap(1.55)}</div>`,
  mosaico: t => `<div class="glow"></div>
    <div class="cab"><div class="logo"><img src="${LOGO}"></div><div><div class="olho">${esc(t.olho)}</div><div class="tit">${esc(t.titulo)}</div></div></div>
    <div class="grade" style="--h:${t.itens.length <= 4 ? 508 : 331}px">${t.itens.map((i, k) => `<div class="card${t.itens.length % 2 && k === t.itens.length - 1 ? ' larga' : ''}"><div class="bg" ${img(i.foto, i)}></div><div class="ov"></div>
      <div class="inf"><div class="nm"${String(i.nome).length > 8 ? ' style="font-size:38px"' : ''}>${esc(i.nome)}</div><div class="pc">${preco(i.preco)}<div class="un">${esc(i.un)}</div></div></div></div>`).join('')}</div>
    <div class="col rod"><div class="frase">${t.sub}</div>${zap(0)}</div>`,
  final: t => `<div class="bg" ${img(t.foto, t)}></div><div class="ov"></div>
    <div class="col topo"><div class="logo an" data-d="0"><img src="${LOGO}"></div><div class="olho an" data-d=".12">${esc(t.olho)}</div>
      <div class="tit an" data-d=".25">${esc(t.titulo)}</div><div class="selo an" data-d=".45">${esc(t.selo)}</div><div class="frase an" data-d=".7">${esc(t.sub)}</div></div>
    <div class="col base"><div class="cham an" data-d=".7">${esc(t.chamada)}</div><div class="linha an" data-d=".8">${preco(t.preco)}<div class="un">${esc(t.un)}</div></div>
      <div class="cta an" data-d="1">${esc(t.cta)}</div>${zap(1.15)}<div class="ass an" data-d="1.3">${esc(spec.assinatura)}</div></div>`,
  item: t => `<div class="bg" ${img(t.foto, t)}></div><div class="ov"></div>
    <div class="cab"><div class="logo"><img src="${LOGO}"></div><div><div class="olho">${esc(t.olho)}</div><div class="tit2">${esc(t.cab)}</div></div></div>
    <div class="col base"><div class="tit an" data-d=".1">${esc(t.nome)}</div><div class="linha an" data-d=".28">${preco(t.preco)}<div class="un">${esc(t.un)}</div></div></div>`,
};
const pagina = corpo => `<!doctype html><html><head><meta charset="utf-8"><style>${CSS}</style></head><body>${corpo}</body></html>`;
// confere: nada de texto fora da área segura nem cortado
const conferir = p => p.evaluate(([topo, base, W, H]) => { const r = [];
  for (const e of document.querySelectorAll('.logo, .olho, .tit, .tit2, .selo, .cham, .preco, .un, .frase, .zap, .cta, .ass, .nm')) { const q = e.getBoundingClientRect(); if (!q.width) continue;
    if (q.top < topo - 1 || q.bottom > H - base + 1 || q.left < 30 || q.right > W - 30) r.push(`ATENÇÃO fora da área segura: .${e.className.split(' ')[0]} "${(e.textContent || '').trim().slice(0, 24)}" x ${Math.round(q.left)}-${Math.round(q.right)} y ${Math.round(q.top)}-${Math.round(q.bottom)}`); }
  for (const c of document.querySelectorAll('.card')) { const a = c.getBoundingClientRect(), n = c.querySelector('.nm').getBoundingClientRect(), pc = c.querySelector('.pc').getBoundingClientRect();
    if (n.right > pc.left - 4) r.push(`ATENÇÃO nome encosta no preço no card "${c.querySelector('.nm').textContent}"`); if (pc.right > a.right - 8) r.push('ATENÇÃO preço sai do card'); }
  return r; }, [TOPO, BASE, W, H]);
const avisos = (onde, r) => r.forEach(a => { console.log(`${onde}:`, a); process.exitCode = 1; });
(async () => {
  fs.mkdirSync(outDir, { recursive: true });
  const b = await chromium.launch(); let tmp = null;
  try { const p = await b.newPage({ viewport: { width: W, height: H }, deviceScaleFactor: 1 });
  let n = 0;
  for (const t of spec.telas) { n++;
    await p.setContent(pagina(`<div class="tela ${t.tipo}">${telas[t.tipo](t)}</div>`)); await p.waitForTimeout(350);
    avisos(`story ${n}`, await conferir(p));
    const out = path.join(outDir, `${spec.arquivo} - story ${n}.jpg`); await p.screenshot({ path: out, type: 'jpeg', quality: 93 }); console.log('ok', out);
  }
  if (VIDEO) {
    // cenas: capa, um item de tela cheia por item do mosaico, final
    const cenas = []; const capa = spec.telas.find(t => t.tipo === 'capa');
    for (const t of spec.telas) {
      if (t.tipo === 'mosaico') t.itens.forEach(i => cenas.push({ tipo: 'item', dur: 1.9, t: { ...i, olho: capa ? capa.olho : t.olho, cab: capa ? `${capa.titulo} ${capa.selo}` : t.titulo } }));
      else cenas.push({ tipo: t.tipo, dur: t.tipo === 'capa' ? 3.6 : 3.8, t });
    }
    for (const c of cenas.filter(c => c.tipo === 'item')) {             // as cenas de tela cheia só existem no vídeo: confere cada uma parada
      await p.setContent(pagina(`<div class="tela item">${telas.item(c.t)}</div>`)); await p.waitForTimeout(150); avisos(`vídeo, cena ${c.t.nome}`, await conferir(p)); }
    let ini = 0; for (const c of cenas) { c.ini = ini; ini += c.dur; } const total = ini, FPS = 30, X = 0.4;
    const corpo = cenas.map((c, i) => `<div class="tela ${c.tipo} cena" data-ini="${c.ini}" data-fim="${c.ini + c.dur}" data-i="${i}">${telas[c.tipo](c.t)}</div>`).join('') +
      `<script>const cl = v => Math.max(0, Math.min(1, v)), ease = v => 1 - Math.pow(1 - v, 3); const cenas = [...document.querySelectorAll('.cena')];
        window.setT = t => { cenas.forEach((c, i) => { const a = +c.dataset.ini, f = +c.dataset.fim, ult = i === cenas.length - 1;
          const op = i === 0 ? 1 : cl((t - a) / ${X});                       // cada cena entra por cima da anterior
          c.style.opacity = op; c.style.visibility = (t < a - .01 || (!ult && t > f + ${X} + .01)) ? 'hidden' : 'visible';
          const pr = cl((t - a) / (f - a + ${X})); const bg = c.querySelector(':scope > .bg'); if (bg) bg.style.transform = 'scale(' + (1.02 + .09 * pr) + ') translateY(' + (-12 * pr) + 'px)';
          c.querySelectorAll('.an').forEach(e => { const q = ease(cl((t - a - (+e.dataset.d || 0)) / .5)); e.style.opacity = q; e.style.transform = 'translateY(' + (38 * (1 - q)) + 'px)'; }); }); };
        window.setT(0);</script>`;
    await p.setContent(pagina(corpo)); await p.waitForTimeout(600);
    tmp = fs.mkdtempSync(path.join(require('os').tmpdir(), 'story-')); const N = Math.round(total * FPS);
    for (let k = 0; k < N; k++) { await p.evaluate(t => window.setT(t), k / FPS); await p.screenshot({ path: path.join(tmp, `f${String(k).padStart(4, '0')}.jpg`), type: 'jpeg', quality: 92 }); }
    const out = path.join(outDir, `${spec.arquivo} - video.mp4`);
    execFileSync('ffmpeg', ['-y', '-loglevel', 'error', '-framerate', String(FPS), '-i', path.join(tmp, 'f%04d.jpg'), '-c:v', 'libx264', '-preset', 'slow', '-crf', '20', '-pix_fmt', 'yuv420p',
      '-movflags', '+faststart', '-r', String(FPS), out]);
    console.log('ok', out, `${total.toFixed(1)} s, ${N} quadros`);
  }
  } finally { if (tmp) fs.rmSync(tmp, { recursive: true, force: true }); await b.close(); }
})();

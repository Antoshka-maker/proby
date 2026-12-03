// Только во вкладке задания Gemini (открыта с #cj=1): скрытая вкладка не крутит кадры
// (requestAnimationFrame стоит), и Gemini не отправляет запрос. Подменяем кадры таймером
// и говорим странице, что она видима. Обычные вкладки Gemini не трогаем.
(() => {
  let on = /(^|[#&])cj=1/.test(location.hash);
  try { if (on) sessionStorage.setItem('cj', '1'); else on = sessionStorage.getItem('cj') === '1'; } catch (e) {}
  if (!on) return;
  const D = Document.prototype;
  const hidGet = Object.getOwnPropertyDescriptor(D, 'hidden').get;
  const isHidden = () => hidGet.call(document);
  const oR = window.requestAnimationFrame.bind(window), oC = window.cancelAnimationFrame.bind(window);
  const m = new Map(); let n = 1e9;
  window.requestAnimationFrame = function (cb) {
    if (!isHidden()) return oR(cb);
    const id = ++n; m.set(id, setTimeout(() => { m.delete(id); cb(performance.now()); }, 16)); return id;
  };
  window.cancelAnimationFrame = function (id) { if (m.has(id)) { clearTimeout(m.get(id)); m.delete(id); } else oC(id); };
  Object.defineProperty(D, 'visibilityState', { configurable: true, get: () => 'visible' });
  Object.defineProperty(D, 'hidden', { configurable: true, get: () => false });
  D.hasFocus = () => true;
  window.__cjReal = isHidden;
  // Наблюдатели размеров и видимости в скрытой вкладке молчат: отвечаем за них сами по таймеру.
  const OIO = window.IntersectionObserver, ORO = window.ResizeObserver;
  window.__cjObs = 0;
  if (OIO) window.IntersectionObserver = class extends OIO {
    constructor(cb, o) { super((en, ob) => cb(en, ob), o); this.__cb = cb; }
    observe(el) { super.observe(el); setTimeout(() => { if (!isHidden()) return; const r = el.getBoundingClientRect(); window.__cjObs++;
      try { this.__cb([{ target: el, isIntersecting: true, intersectionRatio: 1, boundingClientRect: r, intersectionRect: r, rootBounds: null, time: performance.now() }], this); } catch (e) {} }, 50); }
  };
  if (ORO) window.ResizeObserver = class extends ORO {
    constructor(cb) { super((en, ob) => cb(en, ob)); this.__cb = cb; }
    observe(el, o) { super.observe(el, o); setTimeout(() => { if (!isHidden()) return; const r = el.getBoundingClientRect(); window.__cjObs++;
      const sz = [{ inlineSize: r.width, blockSize: r.height }];
      try { this.__cb([{ target: el, contentRect: r, borderBoxSize: sz, contentBoxSize: sz, devicePixelContentBoxSize: sz }], this); } catch (e) {} }, 50); }
  };
  // переходы CSS в скрытой вкладке не шлют transitionend — выключаем их там
  const st = document.createElement('style'); st.textContent = '*,*::before,*::after{transition-duration:0s!important;transition-delay:0s!important}';
  const addSt = () => { if (isHidden() && !st.isConnected) (document.head || document.documentElement).appendChild(st); };
  addSt(); document.addEventListener('DOMContentLoaded', addSt);
  // В скрытой вкладке анимации (element.animate) не доигрывают и не шлют 'finish',
  // а Gemini ждёт конца анимации перед отправкой. Доигрываем их сразу и сами шлём 'finish'.
  const fin = an => setTimeout(() => {
    if (!isHidden() || an.__cjFired) return;
    try { an.finish(); } catch (e) {}
    an.__cjFired = true; window.__cjAnim = (window.__cjAnim || 0) + 1;
    try { an.dispatchEvent(new AnimationPlaybackEvent('finish', { currentTime: an.currentTime, timelineTime: null })); } catch (e) {}
  }, 0);
  const oAnim = Element.prototype.animate;
  Element.prototype.animate = function (k, o) { const an = oAnim.call(this, k, o); if (isHidden()) fin(an); return an; };
  const oPlay = Animation.prototype.play;
  Animation.prototype.play = function () { const r = oPlay.call(this); if (isHidden()) { this.__cjFired = false; fin(this); } return r; };
  // журнал для диагностики: ошибки страницы и исходящие запросы
  const E = window.__cjErr = [], N = window.__cjNet = [];
  const push = (arr, x) => { arr.push(String(x).slice(0, 160)); if (arr.length > 15) arr.shift(); };
  window.addEventListener('error', e => push(E, 'err: ' + (e.message || e.type)), true);
  window.addEventListener('unhandledrejection', e => push(E, 'rej: ' + (e.reason && (e.reason.message || e.reason))));
  const ce = console.error.bind(console); console.error = (...a) => { push(E, 'ce: ' + a.map(x => x && x.message || x).join(' ')); return ce(...a); };
  const of = window.fetch; window.fetch = function (u, ...r) { push(N, 'f ' + (u && u.url || u).toString().replace(/\?.*/, '')); return of.call(this, u, ...r); };
  const oo = XMLHttpRequest.prototype.open; XMLHttpRequest.prototype.open = function (m, u, ...r) { push(N, 'x ' + String(u).replace(/\?.*/, '')); return oo.call(this, m, u, ...r); };
})();

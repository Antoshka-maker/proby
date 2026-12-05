// На странице только что созданного токена GitHub забирает его в хранилище расширения,
// чтобы токен не проходил ни через Claude, ни через буфер обмена. Больше ничего на GitHub не делает.
(function () {
  if (window.__sborshikGh) return; window.__sborshikGh = 1;
  let done = false;
  const grab = () => {
    if (done) return;
    const vals = [...document.querySelectorAll('input,textarea')].map(e => e.value || '').join(' ');
    const m = ((document.body && document.body.innerText || '') + ' ' + vals).match(/github_pat_[A-Za-z0-9_]{50,}/);
    if (!m) return;
    done = true;
    chrome.storage.local.set({ ghToken: m[0] }, () => {
      chrome.runtime.sendMessage('ping', st => {
        const d = document.createElement('div');
        d.textContent = 'Сборщик входящих: токен сохранён, GitHub: ' + st;
        d.style.cssText = 'position:fixed;top:8px;right:8px;z-index:99999;background:#1a7f37;color:#fff;padding:8px 12px;border-radius:6px;font:14px sans-serif';
        document.body.appendChild(d);
      });
    });
  };
  grab(); new MutationObserver(grab).observe(document.documentElement, { childList: true, subtree: true });
})();

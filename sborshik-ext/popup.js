const $ = id => document.getElementById(id);
chrome.storage.local.get(['srvStatus']).then(o => {
  $('st').textContent = `Сервер: ${o.srvStatus || 'ещё не связывались'}`;
});
$('save').onclick = async () => {
  const v = $('t').value.trim(); if (!v) return;
  await chrome.storage.local.set({ ghToken: v }); $('t').value = '';
  $('out').textContent = 'Проверяю…';
  $('out').textContent = 'GitHub: ' + await chrome.runtime.sendMessage('ping');
};
$('now').onclick = async () => { $('out').textContent = 'Отправляю куки…'; await chrome.runtime.sendMessage('now'); const o = await chrome.storage.local.get('srvStatus'); $('out').textContent = 'Сервер: ' + o.srvStatus; };

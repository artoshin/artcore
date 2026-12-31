/* Extension-only additions: "open in a tab" from the popup. */
(function () {
  if (!document.body.classList.contains('is-popup')) return;
  const line = document.querySelector('.statusline');
  if (!line) return;
  const b = document.createElement('button');
  b.type = 'button'; b.className = 'themebtn'; b.textContent = 'Expand';
  b.title = 'Open the wallet in a full tab';
  b.style.marginLeft = '6px';
  b.addEventListener('click', function () {
    chrome.tabs.create({ url: chrome.runtime.getURL('wallet.html') });
    window.close();
  });
  line.appendChild(b);
})();

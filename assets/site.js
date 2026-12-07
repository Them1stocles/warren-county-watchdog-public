function showRecord() {
  const record = document.getElementById(location.hash.slice(1));
  if (record instanceof HTMLDetailsElement) record.open = true;
}
window.addEventListener('hashchange',showRecord);
showRecord();
for(const button of document.querySelectorAll('[data-copy]')){
  button.hidden = false;
  button.addEventListener('click',async()=>{
    const status = button.closest('.share-area').querySelector('[role="status"]');
    try {
      await navigator.clipboard.writeText(document.querySelector('link[rel="canonical"]').href);
      status.textContent='Link copied.';
    } catch { status.textContent='Copy the page address from your browser.'; }
  });
}

'use strict';
if ('serviceWorker' in navigator && window.isSecureContext) {
  navigator.serviceWorker.register('/sw.js').catch(()=>{});
}
window.addEventListener('beforeinstallprompt',event=>{
  const button=document.getElementById('installApp');
  if (!button || window.matchMedia('(display-mode: standalone)').matches) return;
  event.preventDefault();
  button.hidden=false;
  button.onclick=async()=>{
    button.hidden=true;
    await event.prompt();
  };
});
window.addEventListener('appinstalled',()=>{document.getElementById('installApp').hidden=true;});

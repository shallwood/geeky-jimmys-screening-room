// Network only. Handle launch failures without storing pages or credentials.
self.addEventListener('fetch',event=>{
  const req=event.request;
  if(req.mode!=='navigate'||req.method!=='GET')return;
  const url=new URL(req.url);
  if(url.origin!==self.location.origin||url.pathname!=='/')return;
  event.respondWith(fetch(req).catch(()=>new Response(
    '<!doctype html><html lang="en"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Screening Room Console</title><style>body{background:#08101e;color:white;text-align:center;font:18px system-ui;padding:15vh 8vw}a{color:#83caff}</style><h1>Screening Room Console</h1><p>Can’t reach the booth. Check your connection.</p><a href="/">Try again</a></html>',
    {status:503,headers:{'Content-Type':'text/html; charset=utf-8','Cache-Control':'no-store'}})));
});

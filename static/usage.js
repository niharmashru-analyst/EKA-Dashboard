/* Counts active time on the app (visible tab + recent interaction). Pings every 30s; server adds the elapsed seconds. */
(function(){
  var last=Date.now(),INT=30000;
  ["click","keydown","touchstart","scroll","mousemove"].forEach(function(ev){window.addEventListener(ev,function(){last=Date.now()},{passive:true})});
  function ping(){
    if(document.visibilityState!=="visible"||Date.now()-last>120000)return;
    try{fetch("/api/usage/ping",{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/json"},body:JSON.stringify({page:location.pathname}),keepalive:true}).catch(function(){})}catch(e){}
  }
  setTimeout(ping,3000);setInterval(ping,INT);
})();

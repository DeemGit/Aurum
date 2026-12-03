/**
 * DevTools console snippet for Alfa-Online «История операций».
 * Clicks each already-rendered operation-cell, reads wall-clock time from the
 * detail pane, stamps data-operation-time on the cell, then copies enriched
 * HTML to the clipboard for Aurum HTML import. Does not click «Показать ещё».
 */
export const ALFA_ENRICH_CONSOLE_SNIPPET = String.raw`(async()=>{
  const sleep=ms=>new Promise(r=>setTimeout(r,ms));
  const norm=s=>(s||"").replace(/[\s\u00a0\u202f\u205f\u2212–—−]/g,m=>m==="–"||m==="—"||m==="−"||m==="\u2212"?"-":"").replace(/₽/g,"").trim();
  const root=(()=>{const el=document.evaluate("(//div[@data-date])[1]",document,null,XPathResult.FIRST_ORDERED_NODE_TYPE,null).singleNodeValue;return el&&el.parentElement&&el.parentElement.parentElement;})();
  if(!root){alert("Aurum: лента операций Альфа не найдена (div[data-date]).");return;}
  const cells=[...root.querySelectorAll('button[data-test-id="operation-cell"]')];
  if(!cells.length){alert("Aurum: нет видимых operation-cell.");return;}
  const overlay=document.createElement("div");
  overlay.style.cssText="position:fixed;z-index:2147483647;right:16px;bottom:16px;padding:10px 14px;border-radius:8px;background:#111;color:#fff;font:13px/1.4 system-ui,sans-serif;box-shadow:0 4px 16px rgba(0,0,0,.35);max-width:280px;";
  overlay.textContent="Aurum: 0/"+cells.length;
  document.body.appendChild(overlay);
  const readPanel=()=>{
    const titleEl=document.querySelector('[data-test-id="operation-title"]');
    const amountEl=document.querySelector('[data-test-id="operation-amount"]');
    const timeEl=document.querySelector('[data-test-id="operation-time"]');
    return{
      title:(titleEl&&titleEl.textContent||"").trim(),
      amount:norm(amountEl&&amountEl.textContent||""),
      timeText:(timeEl&&timeEl.textContent||"").trim()
    };
  };
  const waitMatch=(wantTitle,wantAmount,timeoutMs)=>{
    const started=Date.now();
    return new Promise(resolve=>{
      const tick=()=>{
        const p=readPanel();
        const hm=p.timeText.match(/(\d{1,2}):(\d{2})\s*$/);
        if(hm&&p.title===wantTitle&&p.amount===wantAmount){
          resolve(hm[1].padStart(2,"0")+":"+hm[2]);
          return;
        }
        if(Date.now()-started>=timeoutMs){resolve(null);return;}
        setTimeout(tick,120);
      };
      tick();
    });
  };
  let ok=0,miss=0;
  for(let i=0;i<cells.length;i++){
    const cell=cells[i];
    const title=(cell.querySelector('[data-test-id="title-text_content"]')?.textContent||"").trim();
    const amount=norm(cell.querySelector('[data-test-id="transaction-status"]')?.textContent||"");
    overlay.textContent="Aurum: "+(i+1)+"/"+cells.length+(title?" — "+title.slice(0,40):"");
    cell.scrollIntoView({block:"nearest"});
    cell.click();
    const hhmm=await waitMatch(title,amount,8000);
    if(hhmm){cell.setAttribute("data-operation-time",hhmm);ok++;}
    else{miss++;}
    await sleep(80);
  }
  try{
    await navigator.clipboard.writeText(root.outerHTML);
    overlay.textContent="Aurum: готово — HTML в буфере ("+ok+" с временем"+(miss?", "+miss+" без":"")+")";
  }catch(e){
    overlay.textContent="Aurum: HTML обогащён, но clipboard недоступен. Скопируйте вручную.";
    console.warn(e);
    console.log(root.outerHTML);
  }
  setTimeout(()=>overlay.remove(),6000);
})();`;

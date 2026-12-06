'use strict';
const $=id=>document.getElementById(id);
const state={markets:[],epoch:null,series:null,follow:true,cursor:null,mode:'budget',budget:1000,band:.03,busy:false};
const colors={up:'#4cdda5',down:'#ff8793',ref:'#70c8fa',spot:'#85939f'};
const number=(n,d=2)=>n==null?'—':Number(n).toLocaleString('zh-TW',{minimumFractionDigits:d,maximumFractionDigits:d});
const clock=t=>new Date(t*1000).toLocaleTimeString('zh-TW',{hour12:false,hour:'2-digit',minute:'2-digit',second:'2-digit'});
const date=t=>new Date(t*1000).toLocaleDateString('zh-TW',{month:'2-digit',day:'2-digit'});
const range=t=>`${clock(t).slice(0,5)} – ${clock(t+300).slice(0,5)}`;
const cents=n=>n==null?'—':number(n*100,1)+' 美分';
async function get(path){const r=await fetch(path,{cache:'no-store'});if(!r.ok)throw new Error('資料請求失敗');return r.json()}
function text(id,value){$(id).textContent=value}
function latest(source){return state.series?.references.filter(x=>x.source===source).at(-1)}
function setConnection(message,type=''){text('connection',message);$('connection').className='connection '+type}
function renderMarkets(){
  const box=$('market-list');box.replaceChildren();
  for(const m of state.markets){const button=document.createElement('button');button.className='market-item'+(m.epoch===state.epoch?' selected':'');
    const title=document.createElement('strong');title.textContent=range(m.epoch);
    const desc=document.createElement('small');desc.textContent=`${date(m.epoch)} · ${m.samples} 筆快照${m.epoch+300>Date.now()/1000?' · 進行中':''}`;
    button.append(title,desc);button.addEventListener('click',()=>{state.follow=false;choose(m.epoch)});box.append(button)}
}
async function choose(epoch){state.epoch=epoch;state.cursor=null;state.series=null;renderMarkets();await refreshSeries()}
function query(){return `epoch=${state.epoch}&budget=${state.budget}&band=${state.band}`}
async function refreshSeries(){
  if(!state.epoch)return;
  const requested=query();const data=await get('/api/series?'+requested);if(query()!==requested)return;
  state.series=data;render();
}
function render(){
  const s=state.series;if(!s)return;
  const ended=Date.now()/1000>=s.market.epoch+300;
  text('market-title',range(s.market.epoch));text('market-info',`${date(s.market.epoch)} · ${ended?'已結束場次':'正在記錄'} · 每場五分鐘${!state.follow?' · 歷史檢視':''}`);
  $('official').href='https://polymarket.com/event/'+s.market.slug;$('official').hidden=false;
  $('csv').href='/api/export.csv?'+query();$('json').href='/api/export.json?'+query();$('csv').hidden=false;$('json').hidden=false;
  const r=latest('chainlink_twap_60s');text('reference',r?'$'+number(r.price):'—');
  text('reference-detail',r?`${ended?'最後觀測':'觀測時間'} ${clock(r.at)}${!ended&&Date.now()/1000-r.at>10?' · 已過期':''}`:'此場未收到參考價格');
  const p=s.points.at(-1);const fresh=p&&(ended||Date.now()/1000-p.at<=10);
  for(const side of ['up','down']){const v=p?.[side];text(side+'-price',fresh?cents(v?.ask):'—');text(side+'-detail',!fresh?'尚無有效快照':`賣出參考 ${cents(v?.bid)}`)}
  text('sample-count',String(s.points.length));text('coverage',p?`${clock(s.points[0].at)} 起 · ${s.gaps} 個採樣間隔缺口`:'尚無掛單快照');
  text('opening',s.opening_reference?`場次起點觀測 $${number(s.opening_reference.price)} · 作為比較線，非最終裁決`:'未取得場次起點的參考觀測值，保留缺失。');
  if(state.cursor===null){$('scrub').value=p?Math.max(0,p.at-s.market.epoch):0}
  drawAll();renderInspection();
}
function nearestPoint(){const s=state.series;if(!s?.points.length)return null;if(state.cursor===null)return s.points.at(-1);
  const p=s.points.reduce((a,b)=>Math.abs(b.at-state.cursor)<Math.abs(a.at-state.cursor)?b:a);return Math.abs(p.at-state.cursor)<=3.5?p:null}
function renderInspection(){
  const p=nearestPoint(),body=$('inspect-body');body.replaceChildren();
  text('inspect-time',p?`觀測 ${clock(p.at)} · 接收 ${clock(p.received_at)}${state.cursor===null?' · 顯示最新快照':''}`:'這個時間點沒有足夠接近的有效快照。');
  if(!p){const row=body.insertRow();const cell=row.insertCell();cell.colSpan=7;cell.textContent='無資料；不沿用較早的掛單。';return}
  for(const side of ['up','down']){const v=p[side],c=v.capacity,row=body.insertRow();
    const expired=state.cursor===null&&Date.now()/1000<state.epoch+300&&Date.now()/1000-p.at>10;
    const vals=[side==='up'?'漲':'跌',`${cents(v.ask)} / ${number(v.ask_top_shares)} 份`,`${cents(v.bid)} / ${number(v.bid_top_shares)} 份`,
      c?number(c.shares)+' 份':'—',c?'$'+number(c.fee,5):'—',c?'$'+number(c.unspent):'—',!v.fresh||expired?'行情過期':c?(c.meets_minimum?'達到':'不足，不能視為可成交'):'費率未知'];
    for(const value of vals)row.insertCell().textContent=value;row.firstChild.className=side==='up'?'green':'red';
    if(c?.partial){const note=document.createElement('small');note.textContent='價格範圍或掛單量限制，預算未用盡';row.cells[3].append(note)}
  }
}
function linesFor(type){const s=state.series;if(!s)return[];
  if(type==='reference')return [
    {name:'六十秒平均',color:colors.ref,points:s.references.filter(p=>p.source==='chainlink_twap_60s').map(p=>[p.at,+p.price]),gap:10},
    {name:'現貨成交',color:colors.spot,dash:true,points:s.references.filter(p=>p.source==='coinbase_spot').map(p=>[p.at,+p.price]),gap:10},
    {name:'外部推送',color:'#c4a5ef',dash:true,points:s.references.filter(p=>p.source==='external').map(p=>[p.at,+p.price]),gap:10}];
  if(type==='price')return ['up','down'].flatMap(side=>['ask','bid'].map(k=>({name:(side==='up'?'漲':'跌')+(k==='ask'?'・買入':'・賣出'),color:colors[side],dash:k==='bid',step:true,gap:7,points:s.points.map(p=>[p.at,p[side][k]==null?null:p[side][k]*100])})));
  if(state.mode==='budget')return ['up','down'].map(side=>({name:(side==='up'?'漲':'跌')+'・可買份數',color:colors[side],step:true,gap:7,points:s.points.map(p=>[p.at,p[side].capacity?.shares??null])}));
  return ['up','down'].flatMap(side=>['ask','bid'].map(k=>({name:(side==='up'?'漲':'跌')+(k==='ask'?'・賣單份數':'・買單份數'),color:colors[side],dash:k==='bid',step:true,gap:7,points:s.points.map(p=>[p.at,p[side][k+'_band_shares']])})));
}
function draw(type){
  const canvas=$(type+'-chart'),bounds=canvas.getBoundingClientRect(),ratio=window.devicePixelRatio||1,w=bounds.width,h=bounds.height;
  canvas.width=Math.round(w*ratio);canvas.height=Math.round(h*ratio);const ctx=canvas.getContext('2d');ctx.scale(ratio,ratio);
  ctx.font='11px -apple-system, sans-serif';ctx.lineWidth=1;const pad={left:17,right:type==='reference'?85:65,top:23,bottom:32};const width=w-pad.left-pad.right,height=h-pad.top-pad.bottom;
  const lines=linesFor(type),values=lines.flatMap(l=>l.points.map(p=>p[1]).filter(x=>x!=null));
  if(!state.series||!values.length){ctx.fillStyle='#8c9ba9';ctx.textAlign='center';ctx.fillText('尚無可繪製的資料',w/2,h/2);return}
  const s=state.series,start=s.market.epoch,end=start+300;
  let low=type==='price'?0:Math.min(...values),high=type==='price'?100:Math.max(...values);
  const anchor=type==='reference'&&s.opening_reference?+s.opening_reference.price:null;
  if(anchor!==null){low=Math.min(low,anchor);high=Math.max(high,anchor)}
  if(type==='quantity')low=0;
  if(type!=='price'){let extra=Math.max((high-low)*.13,type==='reference'?.5:1);low=type==='quantity'?0:low-extra;high+=extra}
  const x=t=>pad.left+(t-start)/300*width,y=v=>pad.top+(high-v)/(high-low)*height;
  ctx.strokeStyle='#25313d';ctx.fillStyle='#8293a2';ctx.textAlign='left';
  for(let i=0;i<=4;i++){let yy=pad.top+height*i/4;ctx.beginPath();ctx.moveTo(pad.left,yy);ctx.lineTo(w-pad.right+4,yy);ctx.stroke();ctx.fillText(number(high-(high-low)*i/4,type==='reference'?2:0),w-pad.right+10,yy+4)}
  ctx.textAlign='center';for(let i=0;i<=5;i++){let xx=x(start+i*60);ctx.fillText(clock(start+i*60).slice(0,5),xx,h-10)}
  ctx.save();ctx.beginPath();ctx.rect(pad.left,pad.top,width,height);ctx.clip();
  if(anchor!==null){ctx.strokeStyle='#9f895d';ctx.setLineDash([4,5]);ctx.beginPath();ctx.moveTo(pad.left,y(anchor));ctx.lineTo(w-pad.right,y(anchor));ctx.stroke();ctx.setLineDash([])}
  for(const line of lines){ctx.strokeStyle=line.color;ctx.fillStyle=line.color;ctx.lineWidth=line.dash?1.3:1.9;ctx.setLineDash(line.dash?[4,4]:[]);ctx.beginPath();let prev=null;
    for(const [t,v] of line.points){if(v==null){prev=null;continue}const xx=x(t),yy=y(v);if(prev&&t-prev[0]<=line.gap){if(line.step)ctx.lineTo(xx,y(prev[1]));ctx.lineTo(xx,yy)}else ctx.moveTo(xx,yy);prev=[t,v]}
    ctx.stroke();ctx.setLineDash([]);const last=line.points.filter(p=>p[1]!=null).at(-1);if(last){ctx.beginPath();ctx.arc(x(last[0]),y(last[1]),2.5,0,Math.PI*2);ctx.fill()}
  }
  const cursor=state.cursor;
  if(cursor!==null){ctx.strokeStyle='#8b9baa';ctx.lineWidth=1;ctx.setLineDash([3,4]);ctx.beginPath();ctx.moveTo(x(cursor),pad.top);ctx.lineTo(x(cursor),h-pad.bottom);ctx.stroke();ctx.setLineDash([])}
  ctx.restore();
  if(cursor!==null){const entries=lines.map(l=>{const points=l.points.filter(p=>p[1]!=null);const p=points.reduce((a,b)=>!a||Math.abs(b[0]-cursor)<Math.abs(a[0]-cursor)?b:a,null);return{...l,p:p&&Math.abs(p[0]-cursor)<=l.gap/2?p:null}});
    const tw=Math.min(230,width-12),th=30+entries.length*19,tx=Math.max(pad.left+5,Math.min(x(cursor)+10,w-pad.right-tw)),ty=pad.top+8;
    ctx.fillStyle='#0a1119f5';ctx.fillRect(tx,ty,tw,th);ctx.strokeStyle='#3a4a59';ctx.strokeRect(tx,ty,tw,th);ctx.fillStyle='#e0e9f0';ctx.textAlign='left';ctx.fillText(clock(cursor),tx+10,ty+18);
    entries.forEach((e,i)=>{ctx.fillStyle=e.color;ctx.fillText(e.name+'  '+(e.p?number(e.p[1],type==='quantity'?1:2):'無資料'),tx+10,ty+38+i*19)})
  }
}
function drawAll(){for(const type of ['reference','price','quantity'])draw(type)}
async function refresh(){if(state.busy)return;state.busy=true;try{
  const [status,markets]=await Promise.all([get('/api/status'),get('/api/markets')]);
  const merged=new Map(state.markets.map(m=>[m.epoch,m]));markets.markets.forEach(m=>merged.set(m.epoch,m));state.markets=[...merged.values()].sort((a,b)=>b.epoch-a.epoch);
  if(state.follow&&markets.markets.length){if(state.epoch!==markets.markets[0].epoch)state.cursor=null;state.epoch=markets.markets[0].epoch;}
  text('storage',`${number(status.storage_bytes/1024**2,1)} / ${number(status.storage_max_bytes/1024**2,0)} 百萬位元組`);
  const book=status.latest.find(x=>x.kind==='book'),twap=status.latest.find(x=>x.source==='chainlink_twap_60s');
  if(status.recording?.complete)setConnection(`已完成 ${status.recording.limit} 場，採集已停止。資料保留，可繼續查看及匯出。`);
  else if(status.storage_paused)setConnection('保存空間達到限制，採集已暫停。既有資料仍可查看與匯出。','error');
  else if(!book||status.now-book.last_at>10||!twap||status.now-twap.last_at>10||Object.keys(status.errors).length)setConnection('部分行情尚未到齊或已過期，圖表會保留缺口。服務持續嘗試重新連線。','warning');
  else if(status.recording?.target_end_at&&status.now>=status.recording.target_end_at)setConnection('最後一場已結束，正在收尾接收結束時點的參考價；不再加入新場次。');
  else setConnection('● 正在記錄公開行情 · 已納入 '+status.markets+' / '+(status.recording?.limit??'—')+' 場 · 完成最後一場後自動停止採集');
  renderMarkets();await refreshSeries();
}catch(e){setConnection('目前無法連接觀測站。請檢查連線通道；遠端採集服務的狀態需要另外確認。','error')}finally{state.busy=false}}
for(const type of ['reference','price','quantity']){const canvas=$(type+'-chart');canvas.addEventListener('pointermove',e=>{if(!state.series)return;const rect=canvas.getBoundingClientRect(),right=type==='reference'?85:65;state.cursor=state.epoch+Math.max(0,Math.min(1,(e.clientX-rect.left-17)/(rect.width-17-right)))*300;$('scrub').value=state.cursor-state.epoch;drawAll();renderInspection()})}
$('scrub').addEventListener('input',()=>{if(!state.series)return;state.cursor=state.epoch+Number($('scrub').value);drawAll();renderInspection()});
$('latest-point').addEventListener('click',()=>{state.cursor=null;render()});
$('live').addEventListener('click',()=>{state.follow=true;state.cursor=null;refresh()});
$('older').addEventListener('click',async()=>{const b=$('older');b.disabled=true;try{const before=state.markets.at(-1)?.epoch;const data=await get('/api/markets'+(before?'?before='+before:''));const map=new Map(state.markets.map(m=>[m.epoch,m]));data.markets.forEach(m=>map.set(m.epoch,m));state.markets=[...map.values()].sort((a,b)=>b.epoch-a.epoch);renderMarkets();if(!data.markets.length)b.textContent='已到最早紀錄'}catch(e){setConnection('無法載入較早紀錄，請稍後重試。','warning')}finally{b.disabled=false}});
$('recalculate').addEventListener('click',async()=>{if(!$('budget').reportValidity()||!$('band').reportValidity())return;const budget=Number($('budget').value),band=Number($('band').value)/100;if(!(budget>0)||!Number.isFinite(band))return;state.budget=budget;state.band=band;try{await refreshSeries()}catch(e){setConnection('重算未完成，請重新連線後再試。','warning')}});
for(const mode of ['budget','depth'])$('mode-'+mode).addEventListener('click',()=>{state.mode=mode;for(const m of ['budget','depth'])$('mode-'+m).setAttribute('aria-pressed',String(m===mode));text('q-up',mode==='budget'?'漲・可買份數':'漲・賣單份數');text('q-down',mode==='budget'?'跌・可買份數':'跌・賣單份數');$('q-dash').hidden=mode!=='depth';text('quantity-note',mode==='budget'?'估算份數不是實際持倉；每個時間點都以同一筆預算重新計算。':'加總最佳價格附近、指定美分範圍內的可見掛單。實線是賣單，虛線是買單。');draw('quantity')});
text('timezone','時間顯示依瀏覽器所在時區：'+Intl.DateTimeFormat().resolvedOptions().timeZone);
new ResizeObserver(drawAll).observe(document.querySelector('main'));
refresh();setInterval(refresh,2500);

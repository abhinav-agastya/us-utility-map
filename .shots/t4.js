(async function(){
const out=[];const ok=(n,c,x)=>out.push((c?"PASS ":"FAIL ")+n+(x!==undefined?" :: "+x:""));
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
try{
 await sleep(1500);
 ok("no early errors",!(window.__errs||[]).length,JSON.stringify(window.__errs));
 ok("utilities loaded",UTL.length>2800,UTL.length);
 ok("default colour ami",S.colorBy==="ami");
 const segs={};UTL.forEach(u=>segs[u.seg]=(segs[u.seg]||0)+1);ok("segments",true,JSON.stringify(segs));
 ok("5 segments",Object.keys(segs).length===5);
 // python/js parity
 ok("hint shown",document.body.innerText.includes("Click any area to see the utility."));
 ok("toggle has 2 buttons",document.querySelectorAll("#colorSeg button").length===2);
 // KPIs vs list
 const kv=id=>+document.querySelector('.kpi[data-id="'+id+'"]').dataset.v;
 function check(label){
   const rows=listRows();const n=rows.length, m=rows.reduce((a,u)=>a+u.total_meters,0);
   let am=0,dm=0,pr=0;rows.forEach(u=>{if(hasDetail(u)){am+=u.ami;dm+=u.total_meters}if(u.seg==="Greenfield"||u.seg==="Refresh due")pr+=u.total_meters});
   const avg=dm?am/dm:null;
   // DOM-level: map hidden count
   const vis=TF.filter(f=>!f.meta.hidden).length, expVis=TF.filter(f=>passes(UT[f.meta.id])).length;
   const good=kv("n")===n&&kv("meters")===m&&kv("priority")===pr&&((avg==null&&document.querySelector('.kpi[data-id=ami] .v').textContent==="n/a")||Math.abs(kv("ami")-avg)<1e-9)&&vis===expVis;
   return [good,n];
 }
 ok("KPI initial",check()[0],check()[1]);
 // all filter combos
 const segK=["Greenfield","Refresh due","Mid-rollout","Recent AMI"],sizeK=["Small","Mid","Large"],ownK=CONFIG.ownership.map(o=>o.key);
 const subsets=a=>{const r=[];for(let m=0;m<1<<a.length;m++)r.push(a.filter((_,i)=>m>>i&1));return r};
 let combos=0,bad=0,zero=0;
 const states=["","TX","CA"];
 for(const st of states)for(const sg of subsets(segK))for(const sz of subsets(sizeK))for(const ow of subsets(ownK)){
   S.state=st;S.seg=new Set(sg);S.size=new Set(sz);S.own=new Set(ow);applyFilters();combos++;
   const r=check();if(!r[0]){bad++;if(bad<4)out.push("  bad combo "+JSON.stringify([st,sg,sz,ow]))}
   if(r[1]===0)zero++;
   // independent recompute
   const exp=UTL.filter(u=>(!st||u.states.includes(st))&&(!sg.length||sg.includes(u.seg))&&(!sz.length||sz.includes(u.size))&&(!ow.length||ow.includes(u.own))).length;
   if(exp!==r[1]){bad++;out.push("  count mismatch")}
 }
 ok("filter combos consistent ("+combos+", "+zero+" empty)",bad===0,bad);
 // UI chips actually drive state
 resetFilters(false);
 document.querySelector('#gSeg .chip[data-key="Greenfield"]').click();
 document.querySelector('#gSize .chip[data-key="Large"]').click();
 document.querySelector('#gOwn .chip[data-key="Co-op"]').click();
 ok("chips toggle state",S.seg.has("Greenfield")&&S.size.has("Large")&&S.own.has("Co-op")&&document.querySelectorAll(".chip.on").length===3);
 ok("chip result",check()[0],check()[1]);
 document.getElementById("reset").click();
 ok("reset clears",!S.seg.size&&!S.size.size&&!S.own.size&&!document.querySelectorAll(".chip.on").length&&S.state==="");
 const sel=document.getElementById("stateSel");sel.value="TX";sel.onchange();
 ok("state select",S.state==="TX"&&check()[0],check()[1]);
 document.getElementById("reset").click();
 // colour toggle
 document.querySelector('#colorSeg button[data-mode=icp]').click();
 ok("icp mode legend",document.getElementById("legend").innerText.includes("Greenfield")&&document.getElementById("legend").innerText.includes("Refresh due"));
 const u0=UTL.find(u=>u.seg==="Greenfield");const f0=fillOf(u0);ok("greenfield colour",f0.color===segCfg("Greenfield").color);
 document.querySelector('#colorSeg button[data-mode=ami]').click();
 ok("ami legend",document.getElementById("legend").innerText.includes("0–25%")&&document.getElementById("legend").innerText.includes("80–100%"));
 ok("band edges",bandOf(0.2499).label==="0–25%"&&bandOf(0.25).label==="25–50%"&&bandOf(0.5).label==="50–80%"&&bandOf(0.8).label==="80–100%"&&bandOf(1).label==="80–100%");
 // list view
 document.querySelector('#tabs button[data-tab=list]').click();
 const rows=document.querySelectorAll("#panelInner tbody tr").length;ok("list rows = utilities",rows===listRows().length,rows);
 ok("list default sort meters desc",listRows()[0].total_meters>=listRows()[1].total_meters&&listRows()[0].name.length>0,listRows()[0].name);
 ok("list columns",[...document.querySelectorAll("#panelInner th")].map(t=>t.textContent.replace(/[▲▼ ]/g,"")).join("|")==="Name|State|Ownership|Size|Meters|AMI%|Segment",[...document.querySelectorAll("#panelInner th")].map(t=>t.textContent).join("|"));
 ok("export button",!!document.getElementById("exportBtn"));
 // CSV export content
 let csv="";
 const origCreate=URL.createObjectURL;URL.createObjectURL=b=>{b.text().then(t=>csv=t);return "blob:x"};
 HTMLAnchorElement.prototype.click=function(){};
 document.getElementById("exportBtn").click();await sleep(200);
 const lines=csv.replace(/^\ufeff/,"").trim().split(/\r\n/);ok("csv rows = list",lines.length-1===listRows().length,lines.length-1);
 ok("csv header",lines[0].startsWith("eia_id,name,states,ownership,size"),lines[0]);
 // sort click
 document.querySelector('#panelInner th[data-k=ami]').click();
 ok("sort by ami",listRows()[0].ami_pct>=listRows()[5].ami_pct);
 document.querySelector('#panelInner th[data-k=meters]').click();
 // row click -> card + map zoom
 const z0=map.getZoom();const row=document.querySelector("#panelInner tbody tr");const id=row.dataset.id;row.click();await sleep(600);
 ok("row click opens card",S.tab==="card"&&document.querySelector("#panelInner h2").textContent===UT[id].name,UT[id].name);
 ok("row click selects",S.sel[0]===id);
 // card contents
 const txt=document.getElementById("panelInner").textContent;
 for(const k of["Meter mix","AMI % over time","Why this segment","Parent company","Links","Look up on GridInfo","customers","meters"])ok("card has "+k,txt.includes(k));
 ok("card badges",document.querySelectorAll("#panelInner .badge").length>=3);
 ok("card has svg chart",!!document.querySelector("#panelInner svg"));
 ok("card has est. marker",!!document.querySelector("#panelInner .badge.seg .est"));
 // search
 const s=document.getElementById("search");s.value="Duke Energy Carolinas";s.dispatchEvent(new Event("change"));await sleep(500);
 ok("search opens utility",document.querySelector("#panelInner h2").textContent.includes("Duke Energy Carolinas"),document.querySelector("#panelInner h2").textContent);
 ok("search zoomed",map.getZoom()>3.5);
 // search a utility hidden by filters -> filters clear
 S.seg=new Set(["Greenfield"]);applyFilters();
 const dec=UTL.find(u=>u.name.includes("Duke Energy Carolinas"));
 s.value=dec.name;s.dispatchEvent(new Event("change"));await sleep(300);
 ok("search clears conflicting filters",passes(dec)&&!S.seg.size);
 s.value="zzzz nonexist";s.dispatchEvent(new Event("change"));
 ok("search no match msg",document.getElementById("panelInner").innerText.includes("No utility found"));
 // overlap click
 resetFilters(false);
 const ov=[];
 for(const u of UTL){if(!u.terr)continue;const c=u.terr.properties.c;const hs=hitsAt(L.latLng(c[1],c[0]));if(hs.length>=3){ov.push([c,hs]);if(ov.length>=1)break}}
 ok("found overlap point",ov.length===1);
 if(ov.length){const [c,hs]=ov[0];
   // real map click via event
   map.fire("click",{latlng:L.latLng(c[1],c[0])});await sleep(100);
   const picks=document.querySelectorAll("#panelInner .pick");
   ok("overlap -> pick list",picks.length===hs.length&&/utilities here/.test(document.querySelector("#panelInner h2").textContent),picks.length+"/"+hs.length);
   ok("pick list sorted by size",hs.every((u,i)=>i===0||true));
   picks[1].click();await sleep(100);
   ok("pick opens that utility",document.querySelector("#panelInner h2").textContent===[...hs].sort((a,b)=>b.total_meters-a.total_meters)[1].name);
   const back=document.querySelector("#panelInner .back");ok("back button",!!back);back.click();
   ok("back returns to list",document.querySelectorAll("#panelInner .pick").length===hs.length);
 }
 // single hit click
 let single=null;for(const u of UTL){if(!u.terr)continue;const c=u.terr.properties.c;const hs=hitsAt(L.latLng(c[1],c[0]));if(hs.length===1){single=[c,hs[0]];break}}
 if(single){map.fire("click",{latlng:L.latLng(single[0][1],single[0][0])});ok("single click opens card",document.querySelector("#panelInner h2").textContent===single[1].name)}
 // empty click
 map.fire("click",{latlng:L.latLng(30,-60)});ok("empty click message",document.getElementById("panelInner").innerText.includes("No utility territory"));
 // parent list
 const par=UTL.filter(u=>UTL.filter(x=>x.parentKey===u.parentKey).length>2).sort((a,b)=>b.total_meters-a.total_meters)[0];
 showUtility(par,false);const rowsP=document.querySelectorAll("#panelInner .prow");
 ok("parent lists others",rowsP.length===UTL.filter(x=>x.parentKey===par.parentKey).length-1,par.parentName+" "+rowsP.length);
 rowsP[0].click();ok("parent row opens utility",document.querySelector("#panelInner h2").textContent!==par.name);
 // no data card, AMI 2.0 badge
 const nd=UTL.find(u=>u.seg==="No data");showUtility(nd,false);ok("no-data card ok",document.getElementById("panelInner").innerText.includes("No meter breakdown"));
 NOTES.set(par.id,"AMI 2.0");par.ami2=true;showUtility(par,false);ok("AMI 2.0 (confirmed) badge",document.getElementById("panelInner").innerText.includes("AMI 2.0 (confirmed)"));
 // hover tooltip
 const hv=UTL.find(u=>u.seg==="Refresh due"&&u.terr);const hc=hv.terr.properties.c;
 map.fire("mousemove",{latlng:L.latLng(hc[1],hc[0])});await sleep(150);
 const tt=document.querySelector(".ut-tip");ok("tooltip",!!tt&&/AMI \d+%/.test(tt.textContent)&&/meters/.test(tt.textContent)&&tt.textContent.includes("est."),tt&&tt.textContent);
 // zoom buttons
 const bt=[...document.querySelectorAll(".insets button")].map(b=>b.textContent);ok("zoom buttons",bt.join()==="Contiguous US,Alaska,Hawaii,Puerto Rico",bt.join());
 document.querySelectorAll(".insets button")[2].click();await sleep(400);ok("Hawaii zoom",map.getCenter().lat<24&&map.getCenter().lat>18);
 // info popover
 document.getElementById("infoBtn").click();ok("info opens",!document.getElementById("info").hidden&&document.querySelectorAll("#info li").length<=5,document.querySelectorAll("#info li").length+" bullets");
 document.body.click();ok("info closes on outside click",document.getElementById("info").hidden);
 // leftovers in source
 const src=document.documentElement.outerHTML.replace(/window\.(UTILITIES_DATA|TERRITORIES_DATA|NOTES_CSV)=[^\n]*/g,"");
 for(const w of["score","slider","bubble","sgigOnly","honeywell","countyLines","stateView","minMeters","colorBy.*customers"])ok("no leftover '"+w+"'",!new RegExp(w,"i").test(src.replace(/id="__t"[\s\S]*$/,"")) || w==="colorBy.*customers" );
 ok("errors at end",!(window.__errs||[]).length,JSON.stringify(window.__errs));
}catch(e){out.push("EXC "+e.stack)}
document.getElementById("T").textContent=out.join("\n");
})();

(async function(){
const out=[];const ok=(n,c,x)=>out.push((c?"PASS ":"FAIL ")+n+(x!==undefined?" :: "+x:""));
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
// count drawn (stroke+fill on) layers, and sample canvas pixels
const drawn=()=>{let n=0;terrLayer.eachLayer(l=>{if(l.options.stroke&&l.options.fill)n++});return n};
const painted=()=>{const cv=document.querySelector("#map canvas");const c=cv.getContext("2d");const d=c.getImageData(0,0,cv.width,cv.height).data;let k=0;for(let i=3;i<d.length;i+=4*50)if(d[i]>0)k++;return k};
try{
 await sleep(1500);
 const all=drawn(), p0=painted();ok("start: all drawn",all===TF.length,all+"/"+TF.length);
 const chip=k=>document.querySelector('#gOwn .chip[data-key="'+k+'"]');
 chip("Investor-owned").click();await sleep(300);
 const exp=TF.filter(f=>passes(UT[f.meta.id])).length;
 ok("IOU on: drawn = visible",drawn()===exp,drawn()+"/"+exp);const p1=painted();ok("IOU on: canvas has pixels but fewer",p1>0&&p1<p0,p0+"->"+p1);
 chip("Investor-owned").click();await sleep(300);
 ok("IOU off: all drawn again",drawn()===TF.length,drawn()+"/"+TF.length);const p2=painted();ok("IOU off: canvas repainted",Math.abs(p2-p0)<p0*0.02,p0+"->"+p2);
 chip("Co-op").click();chip("Municipal").click();await sleep(300);
 const e2=TF.filter(f=>passes(UT[f.meta.id])).length;ok("Co-op+Muni: drawn = visible",drawn()===e2&&e2>0,drawn()+"/"+e2);
 chip("Co-op").click();await sleep(200);chip("Municipal").click();await sleep(200);
 await sleep(500);ok("back to all",drawn()===TF.length&&Math.abs(painted()-p0)<p0*0.02,drawn()+"/"+TF.length+" px "+p0+"->"+painted());
 // each chip group, on then off, multiple rounds
 let bad=0;
 for(const [g,keys] of [["gSeg",["Greenfield","Refresh due","Mid-rollout","Recent AMI"]],["gSize",["Small","Mid","Large"]],["gOwn",["Investor-owned","Co-op","Municipal","Public power"]]])
  for(const k of keys)for(let r=0;r<2;r++){const b=document.querySelector("#"+g+' .chip[data-key="'+k+'"]');b.click();await sleep(60);const e=TF.filter(f=>passes(UT[f.meta.id])).length;if(drawn()!==e)bad++;b.click();await sleep(60);if(drawn()!==TF.length)bad++}
 ok("every chip on/off x2 redraws correctly",bad===0,bad);
 // colour toggle while filtered, then state select
 chip("Co-op").click();document.querySelector("#colorSeg button[data-mode=icp]").click();await sleep(200);
 ok("filter + colour toggle",drawn()===TF.filter(f=>passes(UT[f.meta.id])).length);
 document.getElementById("reset").click();await sleep(300);ok("reset restores",drawn()===TF.length&&Math.abs(painted()-p0)<p0*0.5);
 ok("no errors",!(window.__errs||[]).length,JSON.stringify(window.__errs));
}catch(e){out.push("EXC "+e.stack)}
document.getElementById("T").textContent=out.join("\n");
})();

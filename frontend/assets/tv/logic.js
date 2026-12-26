// Decides what the TV shows: which mode, which target, and when the camera may move.
// Coordinates are map pixels with y pointing north; one pixel is about 1.77 m.
function Guide(){
 const M=1.77,DIRS=["east","northeast","north","northwest","west","southwest","south","southeast"];
 const NIGHT=new Set(["NegativeKoala","NightFox","DreamDemon","WizardOwl","CatBat"]);
 const HOLD=8000,VISIT=300000,dist=(a,b)=>Math.hypot(a.x-b.x,a.y-b.y);
 const dir=(a,b)=>DIRS[(Math.round(Math.atan2(b.y-a.y,b.x-a.x)/(Math.PI/4))+8)%8];
 const far=(a,b)=>{const m=dist(a,b)*M;return(m>=950?(m/1000).toFixed(1)+" km":Math.round(m/10)*10+" m")+" "+dir(a,b)};
 const visited=new Map();let mode=null,want=null,wantAt=0,view=null,targetKey=null,targetNew=false,movedAt=-1e9,nearKey=null,nearAt=-1e9;const TURN=120000;
 function fit(pts,aspect,min){
  let a=1e9,b=-1e9,c=1e9,d=-1e9;for(const p of pts){a=Math.min(a,p.x);b=Math.max(b,p.x);c=Math.min(c,p.y);d=Math.max(d,p.y)}
  let w=Math.max(b-a,1)*1.35,h=Math.max(d-c,1)*1.35;h=Math.max(h,w/aspect,min);return{x:(a+b)/2,y:(c+d)/2,w:h*aspect,h}
 }
 // The smallest view that shows every point and keeps the player within lim of the middle.
 function around(pts,me,aspect,min,lim){
  const X=pts.map(p=>p.x-me.x),Y=pts.map(p=>p.y-me.y),need=v=>{const a=Math.min(0,...v),b=Math.max(0,...v);return Math.max(b/(lim+.44),-a/(lim+.44),(b-a)/.88)};
  const h=Math.max(need(Y),need(X)/aspect,min),w=h*aspect,mid=(v,size)=>Math.max(-lim*size,Math.min(lim*size,(Math.min(0,...v)+Math.max(0,...v))/2));
  return{x:me.x+mid(X,w),y:me.y+mid(Y,h),w,h};
 }
 function spots(s,now,next){
  const anchored=next&&dist(next,s.me)<380; // work around the current stop instead of drifting off
  const by=new Map(),mine=new Set(anchored?next.pals.map(p=>p.k):[]);
  // New places farther out count only around the current stop, for that stop's pals.
  const fresh=(s.fresh||[]).filter(p=>mine.has(p.k)).map(p=>({...p,pts:p.pts.filter(([x,y])=>dist({x,y},next)<=200&&dist({x,y},s.me)<=230)}));
  for(const p of[...s.here,...fresh])for(const[x,y,seen]of p.pts){const k=x+","+y;const q=by.get(k)||{x,y,k,seen:!!seen,pals:[],worth:0};if(q.pals.some(o=>o.k==p.k))continue;q.pals.push(p);q.worth+=(5-p.have)*(p.xp||1)*(NIGHT.has(p.k)&&s.night===false?.3:1);by.set(k,q)}
  const out=[...by.values()];
  for(const q of out){if(targetNew&&"p"+q.k===targetKey)q.seen=false; // still new until you get there
   if(s.me.online&&dist(q,s.me)<22)visited.set(q.k,now);q.visited=now-(visited.get(q.k)??-1e9)<VISIT;q.score=(q.visited?.15:1)*(q.seen?.25:1)*(anchored&&dist(q,next)>(q.seen?180:200)?.3:1)*q.worth/(dist(q,s.me)+35)}
  return out.sort((a,b)=>b.score-a.score);
 }
 // Which stop to work: the most XP for the time it takes, counting pals and alphas within
 // reach of the player's level. xp is relative: 1 is a catch at the player's own level. A stop that goes quiet is
 // set aside for a while instead of waiting on its last few spawns.
 const DRY=300000,PARK=2700000;let cur=null,gain=0,had=0,parked={},other=null,otherAt=0,left=null;
 const store=typeof localStorage=="undefined"?null:localStorage;
 try{parked=JSON.parse(store&&store.getItem("parked")||"{}")}catch(e){}
 // A stop is in reach when it is unlocked or a short flight from an unlocked fast travel
 // point (or from the player), so the route grows outward from places already opened.
 const REACH=900,warp=(q,s)=>(s.travel||[]).filter(t=>t[2]).map(t=>({x:t[0],y:t[1],name:t[3]})).reduce((a,b)=>!a||dist(b,q)<dist(a,q)?b:a,null);
 const gap=(q,s)=>{if(q.open)return 0;const w=warp(q,s);return Math.min(dist(q,s.me),w?dist(q,w):1e9)*M};
 const avail=(q,s)=>q.pals.reduce((a,p)=>a+(p.ok===false?0:(5-p.have)*(NIGHT.has(p.k)&&s.night===false?.15:1)),0);
 const value=(q,s)=>q.pals.reduce((a,p)=>a+(p.ok===false?0:(5-p.have)*(p.xp||1)*(NIGHT.has(p.k)&&s.night===false?.15:1)),0);
 function pick(s,now){
  const t=s.now?s.now*1000:now,me=s.me,open=q=>!Guide.done(q)&&!(parked[q.name]&&t-parked[q.name].at<PARK&&(parked[q.name].night===!!s.night||!q.pals.some(p=>NIGHT.has(p.k))));
  const rate=q=>{const n=avail(q,s),b=q.alphas||[],m=(q.open?dist(q,me)*M:gap(q,s))/600; // half a minute a catch, three an alpha
   return(value(q,s)+b.reduce((a,x)=>a+x,0))/((q.open?Math.min(m,2):m+2)+2+n/2+b.length*3)};
  let q=s.stops.find(x=>x.name===cur&&!Guide.done(x));
  if(q&&me.online){
   const here=dist(q,me)<300;
   if(q.left<had||!here)gain=now;
   had=q.left;
   const seen=(s.wild||[]).some(w=>q.pals.some(p=>p.k===w.k));
   if(here&&now-gain>(seen?DRY*1.6:DRY)||avail(q,s)<3&&s.stops.some(x=>x!==q&&open(x)&&gap(x,s)<=REACH&&avail(x,s)>=3)){parked[q.name]={at:t,night:!!s.night};left=q.name;q=null;try{store&&store.setItem("parked",JSON.stringify(parked))}catch(e){}}
  }
  // Follow the player when they settle at a different stop themselves.
  const by=s.stops.find(x=>x.name!==cur&&open(x)&&dist(x,me)<120&&avail(x,s)>=5);
  if(!by||by.name!==other){other=by?by.name:null;otherAt=now}else if(q&&dist(q,me)>170&&now-otherAt>45000)q=by;
  if(!q){const can=s.stops.filter(x=>!Guide.done(x)&&x.pals.some(p=>p.ok!==false)),c=can.filter(open),l=c.length?c:can,r=l.filter(x=>gap(x,s)<=REACH);
   // With nothing in reach, take the smallest step beyond it.
   q=r.length?r.reduce((a,b)=>rate(b)>rate(a)?b:a):l.length?l.reduce((a,b)=>gap(b,s)<gap(a,s)?b:a):null}
  if((q?q.name:null)!==cur){cur=q?q.name:null;gain=now;had=q?q.left:0}
  return q;
 }
 // One nearby thing, kept until done or out of reach, and one goal, changing every two minutes.
 function todo(s,now){
  const out=[],n=s.near||[],q=s.goals||[];
  let a=n.find(i=>i.key===nearKey);
  const cost=i=>dist(i,s.me)*(i.key.startsWith("boss")?.5:1); // a boss is worth a longer trip
  const top=n.length?n.reduce((p,i)=>cost(i)<cost(p)?i:p):null;
  if(!a||top&&top!==a&&now-nearAt>20000&&cost(top)<cost(a)*.6){a=top;nearKey=a?a.key:null;nearAt=now}
  if(a)out.push({...a,note:`${far(s.me,a)}. ${a.note}`});
  if(q.length){const b=q[Math.floor(now/TURN)%q.length];out.push(b.x?{...b,note:`${b.note}, ${far(s.me,b)}`}:b)}
  return out;
 }
 // How to get to a stop: warp as close as possible, then fly the rest.
 function way(q,s){
  if(q.open)return"You can fast travel there.";
  const w=warp(q,s);
  return(w&&dist(w,q)<dist(s.me,q)*.7?`Fast travel to ${w.name}, then fly ${far(w,q)}.`:"Fly there.")+" Unlock its fast travel point when you arrive.";
 }
 function step(s,now,aspect){
  const me=s.me,next=pick(s,now),sp=spots(s,now,next);
  const wild=s.wild||[];
  const worth=s.here.reduce((a,p)=>a+5-p.have,0),boss=s.bosses.filter(b=>b.ok!==false&&dist(b,me)<65).sort((a,b)=>dist(a,me)-dist(b,me))[0];
  // Work the current stop until it is done, and head back to it after straying.
  // Needed pals passed on the way are listed without changing course.
  const near=next&&dist(next,me)<(mode=="travel"?170:300);
  const stay=near||!next&&worth>=8;
  const ideal=!me.online||!me.main?"overview":boss?"boss":stay||(!next&&worth)?"catch":next?"travel":"overview";
  if(ideal!==want){want=ideal;wantAt=now}
  if(!mode||mode!==want&&(now-wantAt>=HOLD||want=="overview"||mode=="overview"))mode=want;
  if(mode=="boss"&&!boss)mode=want;if(mode=="travel"&&!next)mode=want;if(mode=="catch"&&!sp.length&&!wild.length)mode=want;
  const r={mode,next,spots:sp.slice(0,12),wild,target:null,pals:[]};let pts,min=330;
  if(mode=="overview"){
   pts=s.stops.map(x=>x);min=600;r.pals=next?next.pals:[];
   r.title=!me.main&&me.online?"In the World Tree":next?`Start with ${next.name}`:"Route finished";
   r.sub=!me.main&&me.online?"The live map covers the main island only.":next?`Stop ${s.stops.indexOf(next)+1} of ${s.stops.length}, ${next.left} catches left`:"Every stop is done. Go beat Axel & Orserk.";
  }else if(mode=="boss"){
   r.target={x:boss.x,y:boss.y,key:"b"+boss.name};pts=[me,boss];
   r.title=`${boss.name}, level ${boss.level}`;r.sub=`Field boss ${far(me,boss)}. Weak to ${boss.weak.join(" and ")}.`;r.pals=[...s.here].sort((a,b)=>b.pts.length-a.pts.length);
  }else if(mode=="travel"){
   r.target={x:next.x,y:next.y,key:"s"+next.name,label:next.name};pts=[me,next];min=260;r.pals=next.pals;
   r.title=`Next: ${next.name}`;r.sub=`${far(me,next)}. ${way(next,s)}`+(next.gear?` ${next.gear}.`:"")+(left&&left!==next.name?` ${left} is slow now, so come back later.`:"");
  }else if(wild.length){
   // Real pals beat spawn data: most XP, weighed against distance.
   const val=w=>(w.xp||1)/(dist(w,me)+20);
   let best=wild.reduce((a,b)=>val(b)>val(a)?b:a);const old=wild.find(w=>"w"+w.id===targetKey);
   if(old&&val(best)<val(old)*1.6)best=old;
   r.target={x:best.x,y:best.y,key:"w"+best.id,label:best.name};min=230;
   pts=[me,best,...[...wild].sort((a,b)=>dist(a,me)-dist(b,me)).slice(0,5)];
   const by=new Map();for(const w of [...wild].sort((a,b)=>dist(a,me)-dist(b,me))){const p=by.get(w.k);if(p)p.n++;else by.set(w.k,{...w,n:1,note:`Level ${w.level}${w.alpha?" alpha":""}, ${far(me,w)}`})}
   r.pals=[...by.values()].sort((a,b)=>(b.k==best.k)-(a.k==best.k)||(b.xp||1)-(a.xp||1)||a.have-b.have);
   r.title=`${best.name}, ${far(me,best)}`;r.sub=`${wild.length} worth catching nearby, most XP first`;
  }else if(!sp.length){r.title="Nothing you need nearby";r.sub="";pts=[me];
  }else{
   let best=sp[0];const old=sp.find(q=>"p"+q.k===targetKey);
   if(old&&!old.visited&&best.score<old.score*1.6)best=old; // keep the arrow steady
   r.target={x:best.x,y:best.y,key:"p"+best.k};r.fresh=!best.seen;pts=[me,best,...sp.filter(q=>!q.visited).slice(0,4)];
   // In the circle: awake now first, then most XP, then fewest catches so far.
   const asleep=p=>NIGHT.has(p.k)&&s.night===false;
   r.pals=[...best.pals].sort((a,b)=>asleep(a)-asleep(b)||(b.xp||1)-(a.xp||1)||a.have-b.have).map(p=>({...p,asleep:asleep(p)}));
   r.target.label="Can spawn: "+r.pals[0].name+(r.pals.length>1?` +${r.pals.length-1}`:"");
   const at=new Set(best.pals.map(p=>p.k));r.nearby=s.here.filter(p=>!at.has(p.k)).sort((a,b)=>b.pts.length-a.pts.length);
   r.title=dist(best,me)<22?"Look around here":`Try ${far(me,best)}`;
   r.sub=(s.wild?"None you need are out nearby. ":"")+(best.seen?"These can spawn in the circle:":"New area. These can spawn in the circle:");
  }
  if((mode=="travel"||mode=="boss")&&wild.length){
   // Passing something needed: list it, but leave the camera and the arrow alone.
   const by=new Map();for(const w of [...wild].sort((a,b)=>dist(a,me)-dist(b,me))){const p=by.get(w.k);if(p)p.n++;else by.set(w.k,{...w,n:1,note:`Level ${w.level}${w.alpha?" alpha":""}, ${far(me,w)}`})}
   const close=[...by.values()];
   if(mode=="travel"){r.title=`${close[0].name}, ${far(me,close[0])}`;r.sub=`${close[0].have<5?"You need it":"Good XP"}. On the way to ${next.name}, ${far(me,next)}.`}
   r.pals=[...close,...r.pals.filter(p=>!by.has(p.k))];
  }
  // Past a third of the way out, bring the player back near the middle, with room to keep going.
  const off=mode!="overview"&&view&&(Math.abs(me.x-view.x)>view.w*.34||Math.abs(me.y-view.y)>view.h*.34);
  const ideally=mode=="overview"?fit(pts,aspect,min):around(pts,me,aspect,min,off?.1:.25);
  const t=r.target,hid=view&&t&&(Math.abs(t.x-view.x)>view.w*.47||Math.abs(t.y-view.y)>view.h*.47);
  const size=view?ideally.h/view.h:1,key=r.target?.key||"o";
  r.moved=!view||(mode!==step.mode&&(mode=="overview"||step.mode=="overview"||mode=="travel"))||(mode!="overview"&&(off||hid))||((size<.55||size>1.8)&&now-movedAt>25000);
  if(r.moved){view=ideally;movedAt=now}
  step.mode=mode;targetKey=key;targetNew=!!r.fresh;r.view=view;r.todo=todo(s,now);return r;
 }
 return{step};
}
// A stop counts as done with a few stragglers left, so one rare pal never holds up the route.
Guide.done=s=>s.left<=Math.max(s.total>15?4:0,s.total*.1);
if(typeof module!="undefined")module.exports=Guide;

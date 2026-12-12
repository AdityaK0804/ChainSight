// Draw only the changing shipment markers while the globe is stationary.
(() => {
  const root = document.querySelector('.routes');
  const canvas = root.querySelector('canvas');
  const ctx = canvas.getContext('2d');
  const map = document.createElement('canvas');
  const pen = map.getContext('2d');
  const motion = matchMedia('(prefers-reduced-motion: reduce)');
  const rad = Math.PI / 180;
  const ports = {
    Rotterdam:[4,52], Singapore:[104,1], Dubai:[55,25], Mumbai:[73,19],
    Shanghai:[121,31], Durban:[31,-30], Sydney:[151,-34], Tokyo:[140,36],
    Lagos:[3,6], Santos:[-46,-24], Miami:[-80,26], London:[0,51], Mombasa:[40,-4],
    Busan:[129,35], Oakland:[-122,38], Auckland:[175,-37], Lima:[-77,-12]
  };
  // Each route includes a viewing longitude and latitude.
  const routes = [
    ['Rotterdam','Singapore',400,'Friday',54,24],
    ['Shanghai','Dubai',1250,'Monday',88,22],
    ['Mumbai','Durban',600,'Tuesday',50,-6],
    ['Tokyo','Sydney',320,'Thursday',141,3],
    ['Oakland','Auckland',850,'Saturday',211,4],
    ['Santos','London',500,'Wednesday',-22,18],
    ['Miami','Rotterdam',120,'Sunday',-39,37]
  ];
  const links = [...routes, ['London','Lagos'],['Lagos','Mombasa'],['Mombasa','Mumbai'],
    ['Dubai','Rotterdam'],['Singapore','Sydney'],['Shanghai','Singapore'],['Durban','Santos'],
    ['Busan','Oakland'],['Miami','Lima'],['Lima','Santos'],['Dubai','Mombasa']];
  const unit = (lng,lat) => [Math.cos(lat*rad)*Math.sin(lng*rad),Math.sin(lat*rad),Math.cos(lat*rad)*Math.cos(lng*rad)];
  const dots = [];
  for (let i=0;i<coastline.length;i+=2) dots.push(unit(coastline[i]/100,coastline[i+1]/100));
  const cities = Object.fromEntries(Object.entries(ports).map(([name,coords])=>[name,unit(...coords)]));
  let width,height,radius,index=0,lon=routes[0][4],lat=routes[0][5],drag=null;
  let flight=null,visible=true,frame,paths=[],dirty=true;
  const wrap = x => ((x+180)%360+360)%360-180;
  const circle = (c,x,y,r,color) => {
    c.beginPath();c.arc(x,y,r,0,Math.PI*2);c.fillStyle=color;c.fill();
  };
  function renderMap() {
    const a=Math.cos(lon*rad), b=Math.sin(lon*rad), u=Math.cos(lat*rad), v=Math.sin(lat*rad);
    const x0=width/2, y0=height*.48;
    function project([x,y,z]) {
      const depth=b*x+a*z;
      return [x0+radius*(a*x-b*z),y0-radius*(u*y-v*depth),v*y+u*depth];
    }
    pen.clearRect(0,0,width,height);
    const ocean=pen.createRadialGradient(x0-radius*.42,y0-radius*.56,0,x0,y0,radius*1.01);
    for(const [p,c] of [[0,'#ffffff'],[.57,'#e7f6ff'],[.91,'#bcdff5'],[.98,'#a6d0ec'],[1,'#e3f4ff']])ocean.addColorStop(p,c);
    pen.shadowColor='#2169a92b';pen.shadowBlur=radius*.23;pen.shadowOffsetY=radius*.05;
    circle(pen,x0,y0,radius,ocean);
    pen.shadowColor='transparent';
    pen.save();pen.clip();
    pen.strokeStyle='#6d9ab426';pen.lineWidth=.65;
    for(let j=-180;j<180;j+=15) {
      pen.beginPath();
      let seen=false;
      for(let i=-180;i<=180;i+=2){
        const [x,y,d]=project(Math.abs(j)<90?unit(i,j):unit(2*j,i/2));
        if(d>0) { if(seen) pen.lineTo(x,y); else pen.moveTo(x,y); }
        seen=d>0;
      }
      pen.stroke();
    }
    const land=pen.createLinearGradient(0,y0-radius,0,y0+radius);
    land.addColorStop(0,'#539adc');land.addColorStop(.5,'#1b75ba');land.addColorStop(1,'#28648f');
    pen.fillStyle=land;
    pen.beginPath();
    let batch=0;
    for(const dot of dots){
      const [x,y,z]=project(dot);
      if(z<0)continue;
      const size=radius*.0065*(.34+.66*Math.sqrt(z));
      pen.moveTo(x+size,y);pen.arc(x,y,size,0,Math.PI*2);
      if(++batch%64===0){pen.fill();pen.beginPath();}
    }
    pen.fill();pen.restore();
    paths=[];
    for(const link of [...links.filter(l=>l!==routes[index]),routes[index]]){
      const from=cities[link[0]], to=cities[link[1]], active=link===routes[index];
      const points=[];
      pen.beginPath();
      for(let i=0;i<=100;i++){
        const t=i/100, vector=from.map((val,k)=>val*(1-t)+to[k]*t);
        const scale=(1+Math.sin(t*Math.PI)*(active ? .24 : .14))/Math.hypot(...vector);
        const [x,y,z]=project(vector.map(val=>val*scale));
        if(z<0 && Math.hypot(x-x0,y-y0)<radius){points.push(null);continue;}
        if(points[i-1])pen.lineTo(x,y);else pen.moveTo(x,y);
        points.push([x,y]);
      }
      pen.lineWidth=active?2.6:1.3;pen.strokeStyle=active?'#074fbc':'#357ec797';pen.stroke();
      paths.push({points,active});
    }
    const focused=routes[index].slice(0,2);
    for(const [name,point] of Object.entries(cities)){
      const [x,y,z]=project(point);
      if(z<0)continue;
      const active=focused.includes(name);
      circle(pen,x,y,active?12:6,'#166bd332');circle(pen,x,y,active?7.5:4.5,'white');
      circle(pen,x,y,active?5:3,active?'#0b459c':'#2876bf');
      if(!active||drag||z<.13)continue;
      pen.font='600 '+Math.max(11,Math.min(14,radius*.057))+'px Inter, sans-serif';
      const w=pen.measureText(name).width+24;
      const left=Math.min(width-w-2,Math.max(2,x-w/2)),top=y<y0 && y>48 ? y-47 : Math.min(y+16,height-108);
      pen.beginPath();pen.roundRect(left,top,w,30,15);pen.fillStyle='#112f47';pen.fill();
      pen.fillStyle='#fff';pen.textBaseline='middle';pen.fillText(name,left+12,top+15);
    }
    dirty=false;
  }
  function draw(time){
    frame=null;
    if(!visible||!width)return;
    if(flight){
      const t=Math.min(1,(time-flight.start)/720), ease=t*t*(3-2*t);
      lon=flight.lon+flight.dx*ease;lat=flight.lat+flight.dy*ease;
      if(t===1)flight=null;
      dirty=true;
    }
    if(dirty)renderMap();
    ctx.clearRect(0,0,width,height);ctx.drawImage(map,0,0,width,height);
    paths.forEach(({points,active},k)=>{
      const p=points[Math.floor(((motion.matches?2300:time)/(active?4400:7500)*100+31*k)%100)];
      if(!p)return;
      circle(ctx,...p,active?6:3,'white');circle(ctx,...p,active?4:2,active?'#eb652a':'#3582be');
    });
    if(!motion.matches||flight)frame=requestAnimationFrame(draw);
  }
  function refresh(){dirty=true;if(visible&&!frame)frame=requestAnimationFrame(draw);}
  function select(delta){
    index=(index+delta+routes.length)%routes.length;
    const [from,to,units,day,lng,tilt]=routes[index];
    root.querySelector('strong').textContent=from+' → '+to;
    root.querySelector('small').textContent='Sample order · '+units.toLocaleString()+' units · Due '+day;
    if(motion.matches){lon=lng;lat=tilt;flight=null;}
    else flight={lon,lat,dx:wrap(lng-lon),dy:tilt-lat,start:performance.now()};
    refresh();
  }
  root.querySelectorAll('button').forEach((btn,i)=>btn.onclick=()=>select(i?1:-1));
  canvas.onkeydown=e=>{
    if(['ArrowLeft','ArrowRight','Home'].includes(e.key)){e.preventDefault();select(e.key==='Home'?-index:e.key==='ArrowLeft'?-1:1);}
  };
  canvas.onpointerdown=e=>{
    flight=null;drag={x:e.clientX,y:e.clientY,lon,lat};canvas.setPointerCapture(e.pointerId);
  };
  canvas.onpointermove=e=>{
    if(!drag)return;
    lon=drag.lon-(e.clientX-drag.x)*92/radius;
    lat=Math.min(75,Math.max(-65,drag.lat+(e.clientY-drag.y)*70/radius));
    refresh();
  };
  canvas.onlostpointercapture=()=>{drag=null;refresh();};
  function resize(){
    if(width===canvas.clientWidth&&height===canvas.clientHeight)return;
    width=canvas.clientWidth;height=canvas.clientHeight;radius=Math.min(width,height)*.422;
    const scale=Math.min(2,devicePixelRatio);
    for(const c of [ctx,pen]){
      c.canvas.width=width*scale;c.canvas.height=height*scale;c.scale(scale,scale);
    }
    dirty=true;
    cancelAnimationFrame(frame);
    draw(performance.now());
  }
  resize();
  new ResizeObserver(resize).observe(canvas);
  new IntersectionObserver(([entry])=>{visible=entry.isIntersecting;refresh();}).observe(canvas);
  document.fonts.ready.then(refresh);
  motion.addEventListener('change',refresh);
})();

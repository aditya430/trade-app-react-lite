// Split at the exact intersection so a crossing never paints the wrong colour.
export function cloudPolygons(a,b) {
  const d0=a.fast-a.slow,d1=b.fast-b.slow;
  if (d0===0 && d1===0) return [];
  if (d0*d1<0) {
    const t=d0/(d0-d1), cross={x:a.x+t*(b.x-a.x),fast:a.fast+t*(b.fast-a.fast),slow:a.fast+t*(b.fast-a.fast)};
    return [...cloudPolygons(a,cross),...cloudPolygons(cross,b)];
  }
  return [{bullish:(d0||d1)<0,points:[[a.x,a.fast],[b.x,b.fast],[b.x,b.slow],[a.x,a.slow]]}];
}

export function emaCrossMarkers(bars) {
  const result=[];
  for(let i=1;i<bars.length;i++) {
    const a=bars[i-1],b=bars[i];
    if(a.complete===false || b.complete===false || [a.ema9,a.ema21,b.ema9,b.ema21].some(v=>v==null)) continue;
    const prev=a.ema9-a.ema21,next=b.ema9-b.ema21;
    if(!(prev<=0&&next>0 || prev>=0&&next<0)) continue;
    const up=next>0;
    result.push({id:`ema-cross:${b.chartTime}`,time:b.chartTime,position:up?'belowBar':'aboveBar',shape:'circle',color:up?'#38d5a9':'#ef6572',text:up?'EMA bullish cross':'EMA bearish cross'});
  }
  return result;
}

export class EmaCloud {
  constructor(){this.rows=[];this.visible=true;this.view={zOrder:()=> 'bottom',renderer:()=>this};}
  attached({chart,series,requestUpdate}){this.chart=chart;this.series=series;this.requestUpdate=requestUpdate;}
  detached(){this.chart=null;this.series=null;this.requestUpdate=null;}
  paneViews(){return [this.view];}
  update(rows,visible=true){this.rows=rows;this.visible=visible;this.requestUpdate?.();}
  draw(target){
    if(!this.visible||!this.chart||!this.series)return;
    target.useMediaCoordinateSpace(({context:ctx,mediaSize})=>{
      const scale=this.chart.timeScale(),range=scale.getVisibleLogicalRange();if(!range)return;
      // Price-series primitives redraw using native coordinates on every pan/zoom.
      for(let i=Math.max(1,Math.floor(range.from));i<=Math.min(this.rows.length-1,Math.ceil(range.to)+1);i++){
        const points=[this.rows[i-1],this.rows[i]].map((row)=>({x:scale.timeToCoordinate(row.chartTime),fast:row.ema9==null?null:this.series.priceToCoordinate(row.ema9),slow:row.ema21==null?null:this.series.priceToCoordinate(row.ema21)}));
        if(points.some(p=>p.x==null||p.fast==null||p.slow==null))continue;
        if(points[0].x>mediaSize.width||points[1].x<0)continue;
        for(const polygon of cloudPolygons(...points)){
          ctx.fillStyle=polygon.bullish?'rgba(38,184,158,.20)':'rgba(239,101,114,.20)';ctx.beginPath();
          polygon.points.forEach(([x,y],j)=>j?ctx.lineTo(x,y):ctx.moveTo(x,y));ctx.closePath();ctx.fill();
        }
      }
    });
  }
}

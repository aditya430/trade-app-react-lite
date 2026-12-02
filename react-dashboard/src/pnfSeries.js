import {customSeriesDefaultOptions} from 'lightweight-charts';

// Ordered keys represent column identities, not time. Never display fake dates.
const ORIGIN = Date.UTC(2000, 0, 1) / 1000;
export const columnTime = index => ORIGIN + index * 86400;
export const columnLabel = time => {
  const epoch = typeof time === 'number' ? time : typeof time === 'string' ? Date.parse(time) / 1000 : Date.UTC(time.year,time.month-1,time.day) / 1000;
  return `Col ${Math.round((epoch - ORIGIN) / 86400) + 1}`;
};
const valid = value => value != null && Number.isFinite(Number(value));
export const pnfData = columns => columns.filter(column => valid(column.top) && valid(column.bottom) && column.top >= column.bottom).map(column => ({...column,time:columnTime(column.index)}));

export class PnfSeries {
  constructor() { this.data = null; this.options = null; }
  renderer() { return this; }
  defaultOptions() { return {...customSeriesDefaultOptions,upColor:'#35b86a',downColor:'#ef5350',boxPercent:.03,priceLineVisible:false,lastValueVisible:false}; }
  priceValueBuilder(row) { return [row.top,row.bottom,row.type === 'X' ? row.top : row.bottom]; }
  isWhitespace(row) { return !valid(row.top) || !valid(row.bottom); }
  update(data,options) { this.data = data; this.options = options; }
  draw(target,priceToY) {
    const data = this.data, options = this.options;
    if (!data?.visibleRange || !options) return;
    target.useMediaCoordinateSpace(({context:ctx,mediaSize}) => {
      const spacing = data.barSpacing, halfWidth = Math.max(.6, Math.min(9,spacing*.36));
      ctx.lineWidth = spacing < 5 ? 1 : 1.6; ctx.lineCap = 'round';
      for (let index = Math.max(0,data.visibleRange.from); index < Math.min(data.bars.length,data.visibleRange.to); index++) {
        const bar = data.bars[index], row = bar.originalData;
        const highY = priceToY(row.top), lowY = priceToY(row.bottom);
        if (highY == null || lowY == null || bar.x + halfWidth < 0 || bar.x - halfWidth > mediaSize.width) continue;
        ctx.strokeStyle = row.type === 'X' ? options.upColor : options.downColor;
        // Dense zooms use silhouettes; detailed X/O boxes return on zoom-in.
        const step = Math.max((row.top+row.bottom)/2 * options.boxPercent/100,.00001);
        const count = Math.max(1,Math.round((row.top-row.bottom)/step)+1);
        const boxHeight = count > 1 ? Math.abs(lowY-highY)/(count-1) : Math.abs((priceToY(row.bottom+step) ?? lowY)-lowY);
        if (spacing < 5 || boxHeight < 3) {
          ctx.beginPath(); ctx.moveTo(bar.x,highY); ctx.lineTo(bar.x,lowY===highY?lowY+1:lowY); ctx.stroke(); continue;
        }
        const radius = Math.max(.7,Math.min(halfWidth,boxHeight*.38));
        ctx.beginPath();
        const first = Math.max(0,Math.floor((lowY-mediaSize.height-radius)/boxHeight));
        const last = Math.min(count-1,Math.ceil((lowY+radius)/boxHeight));
        for (let offset=first; offset<=last; offset++) {
          const price = count===1 ? row.bottom : row.bottom+(row.top-row.bottom)*offset/(count-1);
          const y = priceToY(price);
          if (y == null || y < -radius || y > mediaSize.height+radius) continue;
          if (row.type === 'X') { ctx.moveTo(bar.x-radius,y-radius);ctx.lineTo(bar.x+radius,y+radius);ctx.moveTo(bar.x-radius,y+radius);ctx.lineTo(bar.x+radius,y-radius); }
          else { ctx.moveTo(bar.x+radius,y);ctx.arc(bar.x,y,radius,0,Math.PI*2); }
        }
        ctx.stroke();
      }
    });
  }
}

// A normal line bridges whitespace. Draw only adjacent same-direction values
// so Supertrend never invents a diagonal across an inactive segment.
export class PnfSupertrendSeries {
  constructor() { this.data=null;this.options=null; }
  renderer() { return this; }
  defaultOptions() { return {...customSeriesDefaultOptions,color:'#35d0b0',title:'ST',priceLineVisible:false}; }
  priceValueBuilder(row) { return [row.supertrend]; }
  isWhitespace(row) { return !valid(row.supertrend); }
  update(data,options) { this.data=data;this.options=options; }
  draw(target,priceToY) {
    const data=this.data;if(!data?.visibleRange) return;
    target.useMediaCoordinateSpace(({context:ctx})=>{
      ctx.lineWidth=2;ctx.lineCap='round';
      for(let index=Math.max(0,data.visibleRange.from-1);index<Math.min(data.bars.length,data.visibleRange.to);index++) {
        const current=data.bars[index], previous=data.bars[index-1];
        const row=current.originalData,y=priceToY(row.supertrend);
        if(y==null) continue;
        ctx.strokeStyle=row.supertrend_direction==='green'?'#35d0b0':'#ff7b80';ctx.beginPath();
        if(previous && previous.originalData.supertrend_direction===row.supertrend_direction && current.time-previous.time===1) {
          const oldY=priceToY(previous.originalData.supertrend);if(oldY==null)continue;
          ctx.moveTo(previous.x,oldY);ctx.lineTo(current.x,y);
        } else {ctx.moveTo(current.x-1,y);ctx.lineTo(current.x+1,y);}
        ctx.stroke();
      }
    });
  }
}

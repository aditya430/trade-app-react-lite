export function popoverPlacement(anchor,panel,viewport,margin=8){
  const x=viewport.offsetLeft||0,y=viewport.offsetTop||0;
  const maxWidth=Math.max(1,viewport.width-2*margin),maxHeight=Math.max(1,viewport.height-2*margin);
  const width=Math.min(panel.width,maxWidth),height=Math.min(panel.height,maxHeight);
  const below=anchor.bottom+4,above=anchor.top-height-4;
  const top=below+height<=y+viewport.height-margin?below:above>=y+margin?above:below;
  return {left:Math.max(x+margin,Math.min(anchor.left,x+viewport.width-width-margin)),
    top:Math.max(y+margin,Math.min(top,y+viewport.height-height-margin)),maxWidth,maxHeight};
}

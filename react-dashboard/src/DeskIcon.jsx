import React from 'react';
import eye from './assets/tabler/eye.svg?raw';
import eyeOff from './assets/tabler/eye-off.svg?raw';
import external from './assets/tabler/external-link.svg?raw';
import previous from './assets/tabler/chevron-left.svg?raw';
import next from './assets/tabler/chevron-right.svg?raw';

// Official Tabler outline assets; attribution is retained beside the files.
const icons={eye,eyeOff,external,previous,next};
export default function DeskIcon({name}){
 return <span className="deskIcon" aria-hidden="true" dangerouslySetInnerHTML={{__html:icons[name]||''}}/>;
}

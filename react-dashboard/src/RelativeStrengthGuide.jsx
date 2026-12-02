import SmartTable from './SmartTable.jsx';
import React,{useId,useState} from 'react';
import {useDisplayNames} from './displayNames';
import {RS_GUIDE_TOPICS,guideTopics} from './relativeStrengthGuideData.js';
import {RS_VIEW_TABS} from './relativeStrengthViews.js';
import './relativeStrengthGuide.css';

export default function RelativeStrengthGuide({initialTab='basics',onClose,onNavigate}){
  const naming=useDisplayNames(),uid=useId();
  const [active,setActive]=useState(RS_GUIDE_TOPICS.some(t=>t.id===initialTab)?initialTab:'basics'),[query,setQuery]=useState('');
  const topics=guideTopics(query,active);
  function select(id){setActive(id);setQuery('');}
  return <section className="rsHelpGuide" aria-label="Relative Strength help">
    <div className="panelHead"><div><p className="eyebrow">Learning guide</p><h3>{naming.scanner('relativeStrength')} · How to read every view</h3><p className="muted">Definitions, calculations, examples and data checks. Examples use illustrative numbers.</p></div>{onClose&&<button onClick={onClose}>Close help</button>}</div>
    <div className="watchlistFilters"><label>Search this guide<input type="search" aria-label="Search Relative Strength help" placeholder="e.g. rank change, breadth, peer, missing data" value={query} onChange={e=>setQuery(e.target.value)}/></label>{query&&<button onClick={()=>setQuery('')}>Clear search</button>}<button aria-pressed={active==='all'&&!query} onClick={()=>select('all')}>Read all topics</button></div>
    <nav className="stateTabs" aria-label="Relative Strength help topics">{RS_GUIDE_TOPICS.map(topic=><button key={topic.id} aria-pressed={active===topic.id&&!query} className={active===topic.id&&!query?'selected':''} onClick={()=>select(topic.id)}>{topic.title}</button>)}</nav>
    {query&&<p className="muted" role="status">{topics.length} matching {topics.length===1?'topic':'topics'} · Search covers the whole guide.</p>}
    {!topics.length&&<p className="emptyState">No matching topic. Try “rating”, “RS ratio”, “coverage” or “matrix”.</p>}
    {topics.map(topic=><article key={`${active}:${topic.id}`} className="rsGuideTopic" aria-labelledby={`${uid}-${topic.id}`}>
      <div className="panelHead"><div><h3 id={`${uid}-${topic.id}`}>{topic.title}</h3><p className="muted">{topic.intro}</p></div>{onNavigate&&(['today','shortlist'].includes(topic.id)||RS_VIEW_TABS.some(([id])=>id===topic.id))&&<button onClick={()=>onNavigate(topic.id)}>Open this RS tab ↗</button>}</div>
      {topic.blocks.map(block=><section key={block.title} className="rsGuideBlock"><h4>{block.title}</h4>
        {block.paragraphs?.map(text=><p key={text}>{text}</p>)}
        {block.steps&&<ol>{block.steps.map(text=><li key={text}>{text}</li>)}</ol>}
        {block.rows&&<div className="liveLayout stacked"><div className="tableWrap"><SmartTable tableId="RelativeStrengthGuide:1"><colgroup><col className="rsGuideTerm"/><col/></colgroup><thead><tr><th>Item / field</th><th>How to understand it</th></tr></thead><tbody>{block.rows.map(([term,meaning])=><tr key={term}><td><strong>{term}</strong></td><td>{meaning}</td></tr>)}</tbody></SmartTable></div></div>}
        {block.example&&<details className="rsClassification" open><summary>Worked example · {block.example.title.replace(/^Example:\s*/,'')}</summary>{block.example.lines.map(line=><p key={line}>{line}</p>)}</details>}
      </section>)}
    </article>)}
  </section>;
}

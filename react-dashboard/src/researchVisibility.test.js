import test,{before,after} from 'node:test';
import assert from 'node:assert/strict';
import {fileURLToPath} from 'node:url';
import {readFile} from 'node:fs/promises';
import React from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
import {createServer} from 'vite';

let server,ResearchSection,WorkspaceViewProvider,BacktestOverview;
before(async()=>{
  server=await createServer({root:fileURLToPath(new URL('..',import.meta.url)),configFile:false,
    server:{middlewareMode:true,hmr:false,ws:false},logLevel:'silent'});
  ({ResearchSection,WorkspaceViewProvider}=await server.ssrLoadModule('/src/WorkspaceViews.jsx'));
  ({default:BacktestOverview}=await server.ssrLoadModule('/src/BacktestOverview.jsx'));
});
after(async()=>{await server?.close();});

const saved={mode:'compounded',modes:['compounded','fixed'],cagr_pct:21.93,
  max_drawdown_pct:-18,closed_trades:102,win_rate_pct:55,profit_factor:1.7,
  annual_returns:[{year:2025,pnl:100000,return_pct:4}],
  curve:[{equity:2500000},{equity:2600000}],trades:[{symbol:'SAMPLE',net_pnl:100000}]};
const overview=props=>React.createElement(BacktestOverview,{title:'Monthly Momentum',mode:'compounded',
  onModeChange:()=>{},onDownload:()=>{},onRetry:()=>{},...props});

for(const view of ['classic','compact','positions','chart']){
  test(`saved backtest metrics and downloads are initially exposed in ${view}`,()=>{
    const html=renderToStaticMarkup(React.createElement(WorkspaceViewProvider,{value:view},
      React.createElement(ResearchSection,null,
        overview({result:{...saved,download_url:'/saved-ledger.csv'}}))));
    assert.match(html,/21\.93%/);
    assert.match(html,/href="\/saved-ledger.csv"/);
    if(view==='classic'){
      // A hidden summary must never trap a classic backtest in closed details.
      assert.doesNotMatch(html,/<details[^>]*class="viewResearch/);
      assert.match(html,/aria-label="Backtest and historical research"/);
    }else{
      assert.match(html,/<details[^>]* open=""/);
      assert.match(html,/<summary>Backtest and historical research<\/summary>/);
    }
  });
}

test('layout styles do not hide the research expand control',async()=>{
  const css=await readFile(new URL('./workspaceViews.css',import.meta.url),'utf8');
  assert.doesNotMatch(css,/viewResearch[^{}]*summary\s*\{[^}]*display\s*:\s*none/);
});

test('a failed saved-result request has a retry and cannot export an empty ledger',()=>{
  const html=renderToStaticMarkup(overview({result:null,error:'unavailable'}));
  assert.match(html,/Backtest could not be loaded/);
  assert.match(html,/Retry backtest/);
  assert.match(html,/<button[^>]*disabled=""[^>]*>Download historical data/);
  assert.doesNotMatch(html,/Loading backtest…/);
});

test('an update failure keeps the actual last-loaded result and its download',()=>{
  const html=renderToStaticMarkup(overview({result:saved,error:'unavailable'}));
  assert.match(html,/Showing the last loaded backtest/);
  assert.match(html,/21\.93%/);
  assert.doesNotMatch(html,/<button[^>]*disabled=""[^>]*>Download historical data/);
});

test('missing or preparing research never substitutes unrelated static strategy figures',()=>{
  for(const result of [null,{status:'not_run',reason:'No saved replay',modes:[]},
    {status:'preparing',reason:'Preparing the saved replay',modes:['compounded','fixed']}]){
    const html=renderToStaticMarkup(overview({result,scanner:{research:{...saved,cagr_pct:99.99}}}));
    assert.doesNotMatch(html,/99\.99%/);
    assert.match(html,/<button[^>]*disabled=""[^>]*>Download historical data/);
  }
});

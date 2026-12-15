import test from 'node:test';
import assert from 'node:assert/strict';
import {optionWeeklyColumns,optionWeeklyHeader,weeklyRankingValue} from './optionWeeklyRanking.js';
test('ranking follows symbol once and labels entry evidence distinctly',()=>{
 assert.deepEqual(optionWeeklyColumns(['symbol','weekly_score','expiry']),['symbol','weekly_tier','weekly_score','weekly_ranking_date','expiry']);
 assert.equal(optionWeeklyHeader('weekly_tier',false),'Weekly tier at entry');
 assert.equal(optionWeeklyHeader('weekly_score',true),'Weekly score');
 assert.equal(optionWeeklyHeader('symbol'),null);
});
test('Noise, zero and negative scores remain visible; old trades have no invented tier',()=>{
 assert.equal(weeklyRankingValue({weekly_tier:'Noise'},'weekly_tier'),'Noise');
 assert.equal(weeklyRankingValue({weekly_score:0},'weekly_score'),'0');
 assert.equal(weeklyRankingValue({weekly_score:-.11234},'weekly_score'),'-0.1123');
 assert.equal(weeklyRankingValue({},'weekly_tier'),'Not recorded');
 assert.equal(weeklyRankingValue({},'weekly_tier',true),'Unavailable');
 assert.equal(weeklyRankingValue({weekly_tier:'Trend',weekly_ranking_status:'stale'},'weekly_tier'),'Trend · stale');
});

test('recorded entry tiers are never relabelled from the current score',()=>{
 assert.equal(weeklyRankingValue({weekly_tier:'Noise',weekly_score:.1},'weekly_tier'),'Noise');
 assert.equal(weeklyRankingValue({weekly_tier:'Choppy',weekly_score:.1},'weekly_tier'),'Choppy');
});

import test from 'node:test';
import assert from 'node:assert/strict';
import {accountingRequest,correctionRequestId} from './accountingRequest.js';

test('unresponsive save times out and aborts without claiming the transaction failed',async()=>{
 let signal;
 await assert.rejects(accountingRequest((path,options)=>{signal=options.signal;return new Promise(()=>{});},'/save',{method:'POST'},5),/may already have completed/);
 assert.equal(signal.aborted,true);
});

test('a hung saved-row read has a bounded retry message',async()=>{
 await assert.rejects(accountingRequest(()=>new Promise(()=>{}),'/saved',{},5),/Loading saved values timed out/);
});

test('successful save returns its authoritative row and retains the same request identifier',async()=>{
 const id=correctionRequestId();const body=JSON.stringify({request_id:id});const calls=[];
 const api=async(path,options)=>{calls.push(options);return {id:'trade',status:'closed'};};
 assert.equal((await accountingRequest(api,'/save',{method:'POST',body})).status,'closed');
 await accountingRequest(api,'/save',{method:'POST',body});
 assert.equal(calls[0].body,calls[1].body);
 assert.equal(calls[0].signal.aborted,false);
 assert.match(id,/^[a-f0-9-]{36}$/i);
});

test('server validation and busy errors are preserved for correction forms',async()=>{
 await assert.rejects(accountingRequest(async()=>{throw Error('No correction was applied; retry shortly.');},'/save',{method:'POST'}),/No correction was applied/);
});

import test from 'node:test';
import assert from 'node:assert/strict';
import {istInput,exitTimeForSave} from './exitReviewTime.js';

test('premium-only correction preserves the recorded seconds and full precision',()=>{
 const recorded='2026-11-25T10:30:45.123456+05:30';
 assert.equal(istInput(recorded),'2026-11-25T10:30:45.123');
 assert.equal(exitTimeForSave(istInput(recorded),recorded),recorded);
});

test('UTC and legacy naive timestamps are displayed in IST, regardless of browser timezone',()=>{
 assert.equal(istInput('2026-11-25T05:00:45.123Z'),'2026-11-25T10:30:45.123');
 assert.equal(istInput('2026-11-25T10:30:45.123'),'2026-11-25T10:30:45.123');
 assert.equal(istInput(null),'');
 assert.equal(istInput('invalid'),'');
});

test('changed exit time receives an explicit IST offset without appending invalid seconds',()=>{
 assert.equal(exitTimeForSave('2026-11-25T10:31','2026-11-25T10:30:45+05:30'),'2026-11-25T10:31+05:30');
 assert.equal(exitTimeForSave('2026-11-25T10:31:23.456','2026-11-25T10:30:45+05:30'),'2026-11-25T10:31:23.456+05:30');
 assert.throws(()=>exitTimeForSave('','2026-11-25T10:30:45+05:30'),/valid exit date/);
});

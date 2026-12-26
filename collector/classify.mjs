// The same deterministic rules as the private board. No calls to a model or the web.
import {readFileSync} from 'node:fs';
import {route,labels} from './opportunities.mjs';
const stories=JSON.parse(readFileSync(0,'utf8'));
const result=stories.map(item=>{
  const {kind,review}=route(item);
  return {kind,label:labels[kind],review};
});
process.stdout.write(JSON.stringify(result));

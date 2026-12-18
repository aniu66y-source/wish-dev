import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import {spawnSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';

// Ledger visibility regressions: setext headings, thematic breaks, empty list items and
// list-start fences change which lines a Markdown renderer shows, so the gate must follow
// them. Kept in its own module so the integrator can import it into test_plan.mjs.
const script=fileURLToPath(new URL('../scripts/check-plan.mjs',import.meta.url));
const fixture=()=>({
  version:1,wish_id:'W-01',acceptance:[{id:'AC-01',text:'保存后刷新可读取'}],
  research:{status:'complete',checked_at:'2026-10-26',decision:'沿用现有服务',rationale:'符合既有约束',candidates:[{
    url:'https://github.com/github/spec-kit',revision:'67e0f7294e6e728ab60bf7b4590deb470448bc2d',
    code_refs:['https://github.com/github/spec-kit/blob/67e0f7294e6e728ab60bf7b4590deb470448bc2d/templates/commands/plan.md?plain=1#L1'],
    fit:'流程参考',limits:'不是产品实现证据'}]},
  architecture:{approach:'现有模块',simplification:'唯一状态来源',concurrency:{applicable:true,assumptions:'多人同时保存',controls:'事务与幂等',verification:'并发保存检查'},load_balancing:{applicable:false,reason:'目前单实例',scale_trigger:'需要多实例时'}},
  budget:{max_fix_attempts:3},
  stories:[{id:'T-1-01',title:'保存功能',status:'pending',attempts:0,allowed_files:['src/**'],accept_refs:['AC-01'],verify:[{kind:'command',run:'npm test'}]}]
});
const FIELD_KEYS=['wish-id','acceptance','current-package','next-action','blocker'];
const FIELDS=['- wish-id: W-01','- acceptance: AC-01 保存后刷新可读取','- current-package: T-1-01','- next-action: 派发 T-1-01','- blocker: 无'];
const BARE=FIELDS.map(line=>line.slice(2));
const indent=(lines,width)=>lines.map(line=>' '.repeat(width)+line);
const doc=lines=>typeof lines==='string'?lines:lines.join('\n')+'\n';

function runGate(lines){
  const root=process.env.WISH_DEV_RUNTIME_ROOT??path.join(os.tmpdir(),'wish-dev');
  fs.mkdirSync(root,{recursive:true});
  const run=fs.mkdtempSync(path.join(root,'ledger-visibility-'));
  try{
    const input=path.join(run,'prd.json');
    fs.writeFileSync(input,JSON.stringify(fixture()));
    fs.writeFileSync(path.join(run,'progress.md'),doc(lines));
    const result=spawnSync(process.execPath,[script,input],{encoding:'utf8',timeout:10000});
    assert.equal(result.error,undefined);
    return {status:result.status,data:JSON.parse(result.stdout)};
  }finally{fs.rmSync(run,{recursive:true,force:true});}
}
function accepted(label,lines){
  const {status,data}=runGate(lines);
  assert.equal(status,0,label+' should be visible: '+JSON.stringify(data.errors));
  assert.equal(data.ok,true,label);
  assert.equal(data.ledger,true,label);
  assert.deepEqual(data.next_actions,[{action:'execute',task_id:'T-1-01'}],label);
}
function rejected(label,lines){
  const {status,data}=runGate(lines);
  assert.equal(status,2,label+' should be rejected');
  assert.equal(data.ok,false,label);
  assert.equal(data.ledger,false,label);
  const reason=data.errors.find(error=>error.startsWith('ledger field missing:'));
  assert.ok(reason,label+' should fail for missing ledger fields, got '+JSON.stringify(data.errors));
  for(const key of FIELD_KEYS)assert.ok(reason.includes(key),label+' should name missing '+key+': '+reason);
}

test('ledger visibility: a setext heading underline ends the paragraph before indented code',()=>{
  for(const underline of ['===','---'])rejected('setext '+underline,['# progress','说明',underline,...indent(FIELDS,4)]);
});
test('ledger visibility: setext headings and thematic breaks leave later visible ledgers intact',()=>{
  accepted('setext heading then visible fields',['# progress','说明','===',...FIELDS]);
  accepted('setext heading inside a list item',['# progress','- 说明','  ---',...FIELDS.map(line=>'  '+line)]);
  accepted('thematic break then visible fields',['# progress','说明','***',...FIELDS]);
  accepted('lazy === line keeps the quoted paragraph and its indented continuation visible',['# progress','> 说明','===',...indent(FIELDS,4)]);
});
test('ledger visibility: a thematic break ends the paragraph before indented code',()=>{
  rejected('*** after prose',['# progress','说明','***',...indent(FIELDS,4)]);
  rejected('___ after prose',['# progress','说明','___',...indent(FIELDS,4)]);
  rejected('spaced - - -',['# progress','- - -',...indent(FIELDS,4)]);
});
test('ledger visibility: a setext underline cannot lazily continue a quoted paragraph',()=>{
  rejected('quoted paragraph then top-level ---',['# progress','> 说明','---',...indent(FIELDS,4)]);
});
test('ledger visibility: an empty list item followed by a blank line closes before indented code',()=>{
  rejected('- with trailing space',['# progress','- ','',...indent(FIELDS,4)]);
  rejected('- marker only',['# progress','-','',...indent(FIELDS,4)]);
  rejected('ordered empty item',['# progress','1. ','',...indent(FIELDS,4)]);
  rejected('empty item after a non-empty one',['# progress','- item','- ','',...indent(FIELDS,4)]);
  rejected('empty item then a comment ends the item before indented code',['# progress','- ','<!-- 说明 -->',...indent(FIELDS,4)]);
});
test('ledger visibility: indented code inside an empty list item stays hidden',()=>{
  rejected('- then 6-space fields',['# progress','-',...indent(FIELDS,6)]);
  rejected('- with space then 6-space fields',['# progress','- ',...indent(FIELDS,6)]);
});
test('ledger visibility: empty list items keep their real content column for visible ledgers',()=>{
  accepted('- then 4-space nested fields',['# progress','-',...indent(FIELDS,4)]);
  accepted('- with space then 4-space nested fields',['# progress','- ',...indent(FIELDS,4)]);
  accepted('empty item in a list before a nested ledger',['# progress','- item','- ',...FIELDS.map(line=>'  '+line)]);
  accepted('an empty item cannot interrupt a paragraph',['# progress','说明','*',...indent(BARE,6)]);
});
test('ledger visibility: a fence that leaves its list container ends and its line is parsed again',()=>{
  accepted('list-start fence exits to visible fields',['- ```','  sample','- wish-id: W-01',...FIELDS.slice(1)]);
  accepted('quoted list fence exits to visible list items',['> - ```','>   sample','> - wish-id: W-01',...FIELDS.slice(1).map(line=>'> '+line)]);
  rejected('fence body still hides fields',['# progress','- ```','  - wish-id: W-01',...FIELDS.slice(1).map(line=>'  '+line)]);
  rejected('exited line is a thematic break followed by indented code',['# progress','- ```','  sample','***',...indent(FIELDS,4)]);
  rejected('exited line opens a new unclosed top-level fence',['# progress','- ```','  sample','```',...indent(FIELDS,4)]);
});
test('ledger visibility: closing a list fence restores the list container',()=>{
  accepted('closed list fence then 4-space nested ledger',['# progress','- ```','  sample','  ```',...indent(FIELDS,4)]);
  accepted('closed list fence then 2-space ledger',['# progress','- ```','  sample','  ```',...indent(FIELDS,2)]);
});
test('ledger visibility: blank lines inside a list fence do not end the fence',()=>{
  accepted('blank body line then close',['# progress','- ```','  sample','','  more','  ```',...FIELDS]);
  rejected('unmarked blank line ends a quoted fence',['# progress','> ```','> sample','',...indent(FIELDS,4)]);
});
test('ledger visibility: single-star and single-underscore emphasis keys pass',()=>{
  accepted('single star around keys',['# progress',...FIELDS.map(line=>line.replace(/^- (\S+): /,'- *$1*: '))]);
  accepted('single star with the colon inside',['# progress',...FIELDS.map(line=>line.replace(/^- (\S+): /,'- *$1:* '))]);
  accepted('single underscore around keys',['# progress',...FIELDS.map(line=>line.replace(/^- (\S+): /,(match,key)=>'- _'+key+'_: '))]);
  accepted('single underscore with the colon inside',['# progress',...FIELDS.map(line=>line.replace(/^- (\S+): /,(match,key)=>'- _'+key+':_ '))]);
});
test('ledger visibility: single-star and single-underscore table cells pass',()=>{
  const table=wrap=>['# progress','| 字段 | 值 |','|---|---|',...FIELDS.map(line=>{
    const [key,...rest]=line.slice(2).split(': ');
    return '| '+wrap(key)+' | '+rest.join(': ')+' |';
  })].join('\n')+'\n';
  accepted('single star table cells',table(key=>'*'+key+'*'));
  accepted('single underscore table cells',table(key=>'_'+key+'_'));
});
test('ledger visibility: unclosed or mismatched emphasis does not satisfy the ledger gate',()=>{
  rejected('unclosed star',['# progress',...FIELDS.map(line=>line.replace(/^- (\S+): /,'- *$1: '))]);
  rejected('unclosed underscore',['# progress',...FIELDS.map(line=>line.replace(/^- (\S+): /,(match,key)=>'- _'+key+': '))]);
  rejected('mismatched emphasis markers',['# progress',...FIELDS.map(line=>line.replace(/^- (\S+): /,(match,key)=>'- __'+key+'_: '))]);
});
test('ledger visibility: a hidden comment keeps the list container for nested fields',()=>{
  accepted('multi-line comment then 4-space list fields',['# progress','- <!-- comment','  more -->',...indent(FIELDS,4)]);
  accepted('multi-line comment then 4-space bare fields',['# progress','- <!-- comment','  more -->',...indent(BARE,4)]);
  accepted('one-line comment then a blank line still inside the item',['# progress','- <!-- comment -->','',...indent(FIELDS,4)]);
  accepted('multi-line comment then a blank line still inside the item',['# progress','- <!-- comment','  more -->','',...indent(FIELDS,4)]);
});
test('ledger visibility: a quoted paragraph lazy === before an empty item keeps fields visible',()=>{
  // commonmark.js 0.31.2 renders the 4-space fields as a visible item under `-`; the quoted
  // paragraph ends at that empty list marker, so accepting the ledger is correct.
  accepted('quoted paragraph then lazy === then -',['# progress','> 说明','===','-',...indent(BARE,4)]);
  accepted('quoted paragraph then lazy === then - (list fields)',['# progress','> 说明','===','-',...indent(FIELDS,4)]);
});
test('ledger visibility: table key cells normalize emphasis and a trailing colon',()=>{
  const table=key=>['# progress','| 字段 | 值 |','|---|---|',...FIELDS.map(line=>{
    const [name,...rest]=line.slice(2).split(': ');
    return '| '+key(name)+' | '+rest.join(': ')+' |';
  })].join('\n')+'\n';
  accepted('emphasis around the key followed by the colon',table(name=>'*'+name+'*:'));
  accepted('colon inside the emphasized key',table(name=>'*'+name+':*'));
  accepted('plain key with the colon in the key cell',table(name=>name+':'));
});
test('ledger visibility: a table key colon cannot become an empty value',()=>{
  const emptyTable=key=>['# progress','| 字段 | 值 |','|---|---|',...FIELDS.map(line=>{
    const name=line.slice(2).split(': ')[0];
    return '| '+key(name)+' | |';
  })].join('\n')+'\n';
  rejected('colon inside the emphasized key with an empty value cell',emptyTable(name=>'*'+name+':*'));
  rejected('colon after the emphasized key with an empty value cell',emptyTable(name=>'*'+name+'*:'));
  rejected('plain key colon with an empty value cell',emptyTable(name=>name+':'));
  rejected('emphasized key with an empty value cell',emptyTable(name=>'**'+name+'**'));
});

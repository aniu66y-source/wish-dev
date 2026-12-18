import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';

// Structural gate only: never executes the plan's commands or claims their success.
export function validatePlan(plan) {
  const errors=[];
  const object=v=>v!==null&&typeof v==='object'&&!Array.isArray(v);
  const text=v=>typeof v==='string'&&v.trim().length>0;
  const criterionId=v=>typeof v==='string'&&/^AC-\d{2,}$/.test(v);
  const storyId=v=>typeof v==='string'&&/^(?:T-\d+-\d{2,}|(?:S|WP)-\d{2,})$/.test(v);
  const requireText=(v,p)=>{if(!text(v))errors.push(p+' must be a non-empty string');};
  if(!object(plan))return ['plan must be an object'];
  if(plan.version!==1)errors.push('version must be 1');
  requireText(plan.wish_id,'wish_id');
  const acceptance=Array.isArray(plan.acceptance)?plan.acceptance:[];
  if(!acceptance.length)errors.push('acceptance must not be empty');
  const criteria=new Set();
  acceptance.forEach((a,i)=>{
    if(!object(a)){errors.push(`acceptance[${i}] must be an object`);return;}
    if(!criterionId(a.id))errors.push(`acceptance[${i}].id must be a string matching AC-01`);
    else{if(criteria.has(a.id))errors.push('duplicate acceptance id');criteria.add(a.id);}
    requireText(a.text,`acceptance[${i}].text`);
  });
  const research=object(plan.research)?plan.research:{};
  if(research.status!=='complete')errors.push('research.status must be complete before implementation');
  requireText(research.checked_at,'research.checked_at');
  requireText(research.decision,'research.decision');requireText(research.rationale,'research.rationale');
  const candidates=Array.isArray(research.candidates)?research.candidates:[];
  if(!candidates.length)errors.push('research.candidates must contain inspected GitHub projects');
  candidates.forEach((c,i)=>{
    const prefix=`research.candidates[${i}]`;
    if(!object(c)){errors.push(prefix+' must be an object');return;}
    let repo;
    try{if(typeof c.url==='string'){const u=new URL(c.url);if(u.protocol==='https:'&&u.hostname==='github.com'&&!u.username&&!u.password&&!u.search&&!u.hash&&/^\/[^/]+\/[^/]+\/?$/.test(u.pathname))repo=u.origin+u.pathname.replace(/\/$/,'');}}catch{}
    if(!repo)errors.push(prefix+'.url must be a GitHub repository URL');
    const revisionValid=typeof c.revision==='string'&&/^[a-f0-9]{40}$/i.test(c.revision);
    if(!revisionValid)errors.push(prefix+'.revision must be an inspected 40-character commit SHA string');
    const refs=Array.isArray(c.code_refs)?c.code_refs:[];
    const checked=refs.map(ref=>{
      try{
        if(typeof ref!=='string'||!repo||!revisionValid)return {valid:false,implementation:false};
        const u=new URL(ref),base=repo+'/blob/'+c.revision+'/';
        const tail=decodeURIComponent(u.pathname.slice(new URL(base).pathname.length));
        // An optional line fragment is only #L<start> or #L<start>-L<end>, with positive
        // integers and end >= start. Anything else (bare #, #L0, #L3-L2, #L1-2, ...) is a
        // pseudo-fragment and is refused as an invalid source link.
        const fragment=u.href.includes('#');
        const match=fragment?/^#L([1-9]\d*)(?:-L([1-9]\d*))?$/.exec(u.hash):null;
        const fragmentOk=!fragment||(match!==null&&(match[2]===undefined||Number(match[2])>=Number(match[1])));
        const valid=u.href.startsWith(base)&&!u.username&&!u.password&&(!u.search||u.search==='?plain=1')&&fragmentOk&&tail.length>0&&!tail.split('/').some(v=>v==='.'||v==='..'||v==='');
        return {valid,implementation:valid&&!/(?:^|\/)readme(?:\.[^/]*)?$/i.test(tail)};
      }catch{return {valid:false,implementation:false};}
    });
    if(checked.some(v=>!v.valid))errors.push(prefix+'.code_refs must be string URLs at the same repository and commit; only plain=1 is allowed as a query; an optional fragment must be #L<start> or #L<start>-L<end> with positive integers and end >= start');
    const implementation=checked.some(v=>v.implementation);
    if(!implementation)errors.push(prefix+'.code_refs must include implementation at the pinned commit, beyond README');
    requireText(c.fit,prefix+'.fit');requireText(c.limits,prefix+'.limits');
  });
  const architecture=object(plan.architecture)?plan.architecture:{};
  requireText(architecture.approach,'architecture.approach');
  requireText(architecture.simplification,'architecture.simplification');
  for(const name of ['concurrency','load_balancing']){
    const v=architecture[name],prefix='architecture.'+name;
    if(!object(v)||typeof v.applicable!=='boolean'){errors.push(prefix+'.applicable must be boolean');continue;}
    if(!v.applicable){requireText(v.reason,prefix+'.reason');if(name==='load_balancing')requireText(v.scale_trigger,prefix+'.scale_trigger');}
    else if(name==='concurrency'){
      for(const key of ['assumptions','controls','verification'])requireText(v[key],prefix+'.'+key);
    }else{
      for(const key of ['strategy','state','failure_handling','verification'])requireText(v[key],prefix+'.'+key);
    }
  }
  const budget=object(plan.budget)?plan.budget:{};
  const isPositive=v=>Number.isSafeInteger(v)&&v>=1;
  if(!isPositive(budget.max_fix_attempts))errors.push('budget.max_fix_attempts must be a positive integer');
  if(budget.max_tasks!==undefined&&!isPositive(budget.max_tasks))errors.push('budget.max_tasks must be a positive integer');
  const stories=Array.isArray(plan.stories)?plan.stories:[];
  if(!stories.length)errors.push('stories must not be empty');
  if(budget.max_tasks!==undefined&&stories.length>budget.max_tasks)errors.push('stories exceed budget.max_tasks');
  const ids=new Set(),covered=new Set();
  const states=new Set(['pending','running','verifying','done','blocked']);
  stories.forEach((s,i)=>{
    const prefix=`stories[${i}]`;
    if(!object(s)){errors.push(prefix+' must be an object');return;}
    const ownId=storyId(s.id);
    if(!ownId)errors.push(prefix+'.id must be a string matching T-2-01, or legacy WP-01/S-01');
    else{if(ids.has(s.id))errors.push('duplicate story id');ids.add(s.id);}
    requireText(s.title,prefix+'.title');
    // allowed_files is the writable scope only. A read-only task declares read_only and
    // must not claim writable paths; read scope never doubles as write authorisation.
    if(!Array.isArray(s.allowed_files)||s.allowed_files.some(v=>!text(v)))errors.push(prefix+'.allowed_files must be a string array of writable paths');
    else if(s.read_only===true){
      if(s.allowed_files.length)errors.push(prefix+'.read_only must not declare writable allowed_files');
    }else if(!s.allowed_files.length)errors.push(prefix+'.allowed_files must declare the writable scope, or mark the task read_only');
    if(s.read_only!==undefined&&typeof s.read_only!=='boolean')errors.push(prefix+'.read_only must be boolean');
    if(s.read_scope!==undefined&&(!Array.isArray(s.read_scope)||s.read_scope.some(v=>!text(v))))errors.push(prefix+'.read_scope must be a string array');
    if(!states.has(s.status))errors.push(prefix+'.status is invalid');
    if(!Number.isSafeInteger(s.attempts)||s.attempts<0||s.attempts>budget.max_fix_attempts)errors.push(prefix+'.attempts exceeds retry budget or is invalid');
    // attempts counts fixes already started. A running task at the limit is the last
    // legitimately started fix and stays observable; only a pending task at the limit
    // may not be dispatched again.
    else if(s.attempts>=budget.max_fix_attempts&&s.status==='pending')errors.push(prefix+'.attempts has reached the repair budget; mark it blocked or raise budget.max_fix_attempts (a running final fix may finish)');
    if(!Array.isArray(s.accept_refs)||!s.accept_refs.length)errors.push(prefix+'.accept_refs must not be empty');
    // Coverage counts only from stories with a valid id: a malformed story must not silently
    // cover an acceptance criterion, or its id error would mask the resulting coverage gap.
    else for(const id of s.accept_refs){if(!criterionId(id)||!criteria.has(id))errors.push(prefix+'.accept_refs contains an invalid or unknown criterion');else if(ownId)covered.add(id);}
    if(!Array.isArray(s.verify)||!s.verify.length)errors.push(prefix+'.verify must contain an executable or observable check');
    else s.verify.forEach((v,n)=>{
      const p=prefix+`.verify[${n}]`;
      if(!object(v)||!['command','browser','manual'].includes(v.kind)){errors.push(p+'.kind is invalid');return;}
      if(v.kind==='command')requireText(v.run,p+'.run');
      else{requireText(v.action,p+'.action');requireText(v.expected,p+'.expected');}
    });
    if(s.status==='done'&&(!Array.isArray(s.evidence)||!s.evidence.length))errors.push(prefix+'.evidence is required for done');
    if(s.status==='done'){
      const idsOf=(source,...keys)=>keys.map(key=>source?.[key]).filter(text).map(id=>id.trim().toLowerCase());
      const implementations=idsOf(s,'context_id','sessionId');
      const reviewers=idsOf(s.review,'context_id','sessionId');
      const separate=implementations.length>0&&reviewers.length>0&&reviewers.every(id=>!implementations.includes(id));
      if(!object(s.review)||s.review.spec!=='pass'||s.review.quality!=='pass'||!separate)errors.push(prefix+'.review must pass specification and quality checks in a separate actual context');
    }
    if(s.evidence!==undefined){
      if(!Array.isArray(s.evidence))errors.push(prefix+'.evidence must be an array');
      else for(const file of s.evidence){const normalized=typeof file==='string'?file.replaceAll('\\','/').toLowerCase() : '';if(!normalized.startsWith('evidence/')||normalized.split('/').some(x=>x==='..'||x==='')||normalized.includes(':'))errors.push(prefix+'.evidence must stay under evidence/');}
    }
  });
  const tasks=new Map(stories.filter(s=>object(s)&&storyId(s.id)).map(s=>[s.id,s]));
  for(const s of stories.filter(object)){
    if(s.depends_on===undefined)continue;
    if(!Array.isArray(s.depends_on)){errors.push('stories.depends_on must be an array');continue;}
    for(const id of s.depends_on){
      if(!storyId(id)||!tasks.has(id))errors.push('stories.depends_on contains an invalid or unknown task');
      else if(['running','verifying','done'].includes(s.status)&&tasks.get(id).status!=='done')errors.push('stories.depends_on must be done before this task starts');
    }
  }
  const visiting=new Set(),visited=new Set();
  function visit(id){
    if(visiting.has(id)){errors.push('stories.depends_on contains a cycle');return;}
    if(visited.has(id))return;
    visiting.add(id);
    const deps=tasks.get(id)?.depends_on;
    if(Array.isArray(deps))for(const dep of deps)if(tasks.has(dep))visit(dep);
    visiting.delete(id);visited.add(id);
  }
  for(const id of tasks.keys())visit(id);
  for(const id of criteria)if(!covered.has(id))errors.push('uncovered acceptance criterion: '+id);
  return errors;
}

// A scheduling hint, not an executor or a permission grant. Validate the plan first.
export function nextActions(plan) {
  const tasks=plan?.stories??[];
  // A pending package already at the repair budget must not be dispatched again; it needs
  // a blocked mark or an authorised budget raise. A running one is the final fix already
  // started, so it is observed instead of reported as a blocker.
  const budget=Number.isSafeInteger(plan?.budget?.max_fix_attempts)?plan.budget.max_fix_attempts:Infinity;
  const exhausted=s=>Number.isSafeInteger(s.attempts)&&s.attempts>=budget;
  const completed=new Set(tasks.filter(s=>s.status==='done').map(s=>s.id));
  const actions=[],blocked=[];
  for(const s of tasks){
    if(s.status==='running')actions.push({action:'observe',task_id:s.id});
    else if(s.status==='verifying')actions.push({action:'review',task_id:s.id});
    else if(s.status==='blocked')blocked.push(s.id);
    else if(s.status==='pending'){
      if(exhausted(s))blocked.push(s.id);
      else if((s.depends_on??[]).every(id=>completed.has(id)))actions.push({action:'execute',task_id:s.id});
    }
  }
  if(actions.length)return actions;
  if(tasks.every(s=>s.status==='done'))return [{action:'final_acceptance'}];
  return [{action:'resolve_blockers',task_ids:blocked}];
}

// Minimal ledger header at the top of progress.md: a touched-but-empty file, or a
// header appended far down the log, cannot satisfy the gate. Keys accept the English
// form and the documented Chinese alias, plain / emphasised (`**key**:`) / table row.
const LEDGER_FIELDS=[
  ['wish-id',/^(?:wish[-_ ]?id|愿望\s*id)\s*[:：]\s*\S/i],
  ['acceptance',/^(?:acceptance|ac\s*清单)\s*[:：]\s*\S/i],
  ['current-package',/^(?:current[-_ ]?package|当前包)\s*[:：]\s*\S/i],
  ['next-action',/^(?:next[-_ ]?action|下一步|下一个?动作)\s*[:：]\s*\S/i],
  ['blocker',/^(?:blocker|阻塞项?)\s*[:：]\s*\S/i]
];
const LEDGER_HEADER_START=40;
const LEDGER_HEADER_SPAN=15;
const TABLE_SEPARATOR=/^\|[\s:|-]+\|$/;
// CommonMark block recognizers used by the visibility scanner. Inputs are tab-expanded, so
// runs of spaces stand for the spaces or tabs CommonMark allows.
const THEMATIC_BREAK=/^ {0,3}(?:(?:\* *){3,}|(?:- *){3,}|(?:_ *){3,})$/;
const SETEXT_UNDERLINE=/^ {0,3}(?:=+|-+) *$/;
const ATX_HEADING=/^ {0,3}#{1,6}(?:\s|$)/;
const EMPTY_LIST_MARKER=/^ {0,3}(?:[-*+]|\d{1,9}[.)]) *$/;

// Sentinel for fully hidden lines (fence body, consumed comment rows, indented code):
// unlike the empty string it cannot read as a blank line inside the header window.
const MASKED_LINE='\u0000';

function stripLedgerPrefix(line){
  return line.trim().replace(/^[>\s]*/,'').replace(/^#{1,6}\s*/,'').replace(/^(?:[-*+]|\d+[.)])\s+/,'');
}

// One key normalizer for list/heading/quote lines and table key cells: strip an emphasis
// wrapper (the colon may sit inside or outside it) and a trailing colon, leaving the bare key.
function normalizeLedgerKey(text){
  let key=text.trim();
  for(;;){
    const colonInside=/^(\*\*|__|`|\*|_)(.+?)([:：])\1$/.exec(key);
    if(colonInside){key=colonInside[2]+colonInside[3];continue;}
    const wrapped=/^(\*\*|__|`|\*|_)(.+?)\1\s*([:：])?$/.exec(key);
    if(wrapped){key=wrapped[2]+(wrapped[3]??'');continue;}
    break;
  }
  return key.replace(/\s*[:：]\s*$/,'').trim();
}
function stripLedgerEmphasis(text){
  const wrapped=/^(\*\*|__|`|\*|_)(.+?)\1$/.exec(text.trim());
  return wrapped?wrapped[2].trim():text.trim();
}
function normalizeLedgerLine(line){
  const value=stripLedgerPrefix(line);
  if(value.startsWith('|')){
    const cells=value.split('|').map(cell=>cell.trim());
    // Rebuild the row as one `key: value` pair from the normalized key cell, so a colon left
    // in the key cell cannot be mistaken for a non-empty value (and an empty value cell stays
    // empty instead of becoming a second colon). The field pattern then rejects the row.
    if(cells.length>=4)return normalizeLedgerKey(cells[1])+': '+stripLedgerEmphasis(cells[2]);
    return value;
  }
  const colonInside=/^(\*\*|__|`|\*|_)(.+?)([:：])\1(.*)$/.exec(value);
  if(colonInside)return normalizeLedgerKey(colonInside[2]+colonInside[3])+': '+colonInside[4].trim();
  const wrapped=/^(\*\*|__|`|\*|_)(.+?)\1\s*([:：])(.*)$/.exec(value);
  if(wrapped)return normalizeLedgerKey(wrapped[2]+wrapped[3])+': '+wrapped[4].trim();
  const plain=/^(.+?)([:：])(.*)$/.exec(value);
  if(plain)return normalizeLedgerKey(plain[1])+': '+plain[3].trim();
  return value;
}

function headerLine(value,raw){
  // MASKED_LINE marks rows fully hidden by fences, comments or indented code: they are not
  // blank lines and must terminate the header block instead of bridging halves across it.
  if(raw===MASKED_LINE)return false;
  return value===''||LEDGER_FIELDS.some(([,pattern])=>pattern.test(value))||TABLE_SEPARATOR.test(raw.trim());
}

// Indented-code detection below shares the container model of ledgerFence: quote markers and
// list content columns only, no third parser. These helpers are the single source for both.
function expandLedgerTabs(line){
  let value='';
  for(const char of line)value+=char==='\t'?' '.repeat(4-value.length%4):char;
  return value;
}
function peelLedgerContainers(value,containers){
  let rest=value;
  for(const container of containers){
    if(container==='quote'){
      const quote=rest.match(/^ {0,3}> ?/);
      if(!quote)return null;
      rest=rest.slice(quote[0].length);
    }else{
      if(!rest.startsWith(' '.repeat(container)))return null;
      rest=rest.slice(container);
    }
  }
  return rest;
}
// Blank lines need no indentation to stay inside a list item (CommonMark 5.2), but they do
// not continue a block quote. Used while a fence is open to tell a body line from a line
// that has left the enclosing container (which ends the unclosed fence, CommonMark 4.5).
function peelFenceContainers(value,containers){
  const blank=/^ *$/.test(value);
  let rest=value;
  let matched=0;
  for(const container of containers){
    if(container==='quote'){
      const quote=rest.match(/^ {0,3}> ?/);
      if(!quote)break;
      rest=rest.slice(quote[0].length);
    }else{
      if(blank){matched++;continue;}
      if(!rest.startsWith(' '.repeat(container)))break;
      rest=rest.slice(container);
    }
    matched++;
  }
  return {matched,rest};
}
// Returns the container stack opened by the line, its structural remainder, and whether the
// innermost container is an empty list item (the following blank line then closes the item).
function detectLedgerContainers(value){
  const context=[];
  let rest=value;
  let empty=false;
  for(;;){
    // A thematic break takes precedence over a list marker (`- - -`, `* * *`).
    if(THEMATIC_BREAK.test(rest))break;
    const quote=rest.match(/^ {0,3}> ?/);
    if(quote){context.push('quote');rest=rest.slice(quote[0].length);empty=false;continue;}
    const marker=rest.match(/^ {0,3}(?:[-*+]|\d{1,9}[.)])(?=[ ]|$)/);
    if(!marker)break;
    const after=rest.slice(marker[0].length);
    if(/^ *$/.test(after)){
      // CommonMark 5.2 rule 3: a marker followed only by spaces (or the line end) is an
      // empty item whose content column is the marker end plus one, whatever the trailing
      // spaces; five or more spaces after a non-empty marker also claim only one column.
      context.push(marker[0].length+1);rest='';empty=true;break;
    }
    const spaces=after.match(/^ */)[0].length;
    if(spaces>=5){
      context.push(marker[0].length+1);rest=after.slice(1);
    }else{
      context.push(marker[0].length+spaces);rest=after.slice(spaces);
    }
    empty=false;
  }
  return {context,rest,empty};
}
function peelContext(value,containers){
  const stack=containers.slice();
  let rest=null;
  for(;;){
    rest=peelLedgerContainers(value,stack);
    if(rest!==null)break;
    if(!stack.length)break;
    stack.pop();
  }
  if(rest===null)rest=value;
  return {stack,rest};
}
// Peel the container stack (popping levels the line no longer carries), then consume any
// deeper container markers. Returns the structural remainder plus the relative indent of
// the line content inside the surviving containers.
function lineContext(value,containers){
  const peeled=peelContext(value,containers);
  const detected=detectLedgerContainers(peeled.rest);
  const rest=detected.rest;
  return {rest,stack:peeled.stack.concat(detected.context),rel:rest.length-rest.replace(/^ +/,'').length};
}
const sameStack=(a,b)=>a!==null&&b!==null&&a.length===b.length&&a.every((v,i)=>v===b[i]);
const stackPrefix=(a,b)=>a.length<b.length&&a.every((v,i)=>v===b[i]);

// Fence containers are syntax, not ledger decoration: a list marker or heading in code
// cannot close a fence. Remember list continuation widths and quote nesting separately.
function ledgerFence(line,containers=null){
  const value=expandLedgerTabs(line);
  let rest;
  let context;
  if(containers){
    const peeled=peelFenceContainers(value,containers);
    if(peeled.matched<containers.length)return {lost:peeled.matched};
    context=containers;
    rest=peeled.rest;
  }else{
    const detected=detectLedgerContainers(value);
    context=detected.context;
    rest=detected.rest;
  }
  const marker=rest.match(/^ {0,3}(`{3,}|~{3,})(.*)$/);
  return marker?{marker:marker[1],tail:marker[2],containers:context}:null;
}

// Hidden regions are not the ledger: an HTML comment renders nowhere, and fenced or indented
// code samples render as code, so neither can satisfy the write-ahead gate. Indented code is
// detected by container-relative indent and honours the CommonMark rule that an indented block
// cannot interrupt a paragraph: continuation lines of a visible paragraph stay visible.
// Line indexes are preserved so the first-40-lines window still means the visible file.
function maskHidden(lines){
  const visible=[];
  let fence=null;
  let inComment=false;
  let containers=[];
  // Stack of the container the open paragraph lives in, or null when no paragraph is open.
  // It tells a setext underline from a thematic break and keeps lazy indented continuation
  // visible without letting an earlier paragraph leak past a thematic break or heading.
  let paragraph=null;
  let inCode=false;
  // The previous line was an empty list item: a following blank line closes the item.
  let emptyItem=false;
  for(const line of lines){
    if(fence){
      const close=ledgerFence(line,fence.containers);
      if(close&&close.lost!==undefined){
        // Leaving the enclosing container closes an unclosed fence (CommonMark 4.5); the
        // line itself still belongs to the outer document and must be scanned again.
        const matched=close.lost;
        containers=fence.containers.slice(0,matched);
        fence=null;paragraph=null;
      }else{
        if(close&&close.marker[0]===fence.marker[0]&&close.marker.length>=fence.marker.length&&/^\s*$/.test(close.tail)){fence=null;paragraph=null;}
        visible.push(MASKED_LINE);
        continue;
      }
    }
    if(inCode){
      // An indented-code region swallows everything on its indented lines, comment tokens included.
      if(line.trim()===''){visible.push(MASKED_LINE);continue;}
      if(lineContext(expandLedgerTabs(line),containers).rel>=4){visible.push(MASKED_LINE);continue;}
      inCode=false;
    }
    if(!inComment&&line.trim()===''){
      // CommonMark 5.2: an item that begins with a blank line can contain at most one blank
      // line; the next blank line ends it, so its content column no longer applies.
      if(emptyItem&&containers.length)containers.pop();
      emptyItem=false;
      visible.push('');paragraph=null;continue;
    }
    emptyItem=false;
    const startedInComment=inComment;
    let value='';
    let cursor=0;
    let hadComment=false;
    while(cursor<line.length){
      if(inComment){
        const close=line.indexOf('-->',cursor);
        if(close<0)break;
        inComment=false;
        cursor=close+3;
      }else{
        const open=line.indexOf('<!--',cursor);
        if(open<0){value+=line.slice(cursor);break;}
        value+=line.slice(cursor,open);
        hadComment=true;
        inComment=true;
        cursor=open+4;
      }
    }
    if(value.trim()===''){
      if(line.trim()===''&&!hadComment&&!inComment){visible.push('');paragraph=null;continue;}
      // A comment line without the open container's prefix ends that container (blank lines
      // inside a comment keep it, like any blank line inside a list item). Peel the original
      // line: the container prefix can sit before the hidden comment text, which the stripped
      // value no longer carries.
      if(line.trim()!=='')containers=peelContext(expandLedgerTabs(line),containers).stack;
      visible.push(MASKED_LINE);
      // Only a comment opening on this line interrupts the paragraph; a line inside a
      // multi-line inline comment keeps it, so the comment's own indented continuation
      // still renders as text (CommonMark 4.6: inline comments do not end a paragraph).
      if(hadComment)paragraph=null;
      continue;
    }
    const peeled=peelContext(expandLedgerTabs(value),containers);
    if(paragraph!==null&&sameStack(peeled.stack,paragraph)){
      if(SETEXT_UNDERLINE.test(peeled.rest)){
        // A setext heading underline is visible and ends the paragraph it underlines.
        containers=peeled.stack;paragraph=null;visible.push(value);continue;
      }
      if(EMPTY_LIST_MARKER.test(peeled.rest)){
        // An empty list item cannot interrupt a paragraph; the line stays paragraph text.
        containers=peeled.stack;visible.push(value);continue;
      }
    }
    const detected=detectLedgerContainers(peeled.rest);
    const stack=peeled.stack.concat(detected.context);
    const rest=detected.rest;
    const rel=rest.length-rest.replace(/^ +/,'').length;
    if(THEMATIC_BREAK.test(rest)){
      // A thematic break interrupts a paragraph and ends it.
      containers=stack;paragraph=null;visible.push(value);continue;
    }
    const marker=rest.match(/^ {0,3}(`{3,}|~{3,})(.*)$/);
    // Once a fence opens, comment tokens on that line are literal code/info text.
    if(marker){fence={marker:marker[1],tail:marker[2],containers:stack.slice()};containers=stack.slice();inComment=false;paragraph=null;visible.push(MASKED_LINE);continue;}
    if(rel>=4&&paragraph===null){
      // Rendered as an indented code block: mask the region; blank lines inside it stay code.
      inCode=true;containers=stack;
      visible.push(MASKED_LINE);
      continue;
    }
    containers=stack;
    visible.push(value);
    if(ATX_HEADING.test(rest)||rest.trim()==='')paragraph=null;
    else if(paragraph===null||!(sameStack(stack,paragraph)||stackPrefix(stack,paragraph)))paragraph=stack.slice();
    // Comment text is content for list-item emptiness even though it renders nowhere.
    emptyItem=detected.empty&&!hadComment&&!startedInComment&&!inComment;
  }
  return visible;
}

function ledgerStatus(file){
  if(!fs.existsSync(file))return {ok:false,errors:['ledger missing: progress.md must sit next to prd.json before the first package fires (not_started)']};
  let text;
  try{text=fs.readFileSync(file,'utf8').replace(/^\uFEFF/,'');}
  catch{return {ok:false,errors:['ledger unreadable: '+file]};}
  const lines=maskHidden(text.split(/\r?\n/));
  // The header is one contiguous block near the top: blank lines and table separators
  // may sit between fields, but a prose line ends the block. Fields scattered through
  // the log do not satisfy it, and the block must start at the wish id so a stray
  // field line above it cannot pull the window onto itself.
  const wishId=LEDGER_FIELDS[0][1];
  const firstWish=lines.findIndex(line=>wishId.test(normalizeLedgerLine(line)));
  const firstAny=firstWish<0?lines.findIndex(line=>LEDGER_FIELDS.some(([,pattern])=>pattern.test(normalizeLedgerLine(line)))):-1;
  const start=firstWish>=0?firstWish:firstAny;
  const found=new Set();
  if(start>=0&&start<LEDGER_HEADER_START){
    const end=Math.min(start+LEDGER_HEADER_SPAN,lines.length);
    for(let i=start;i<end;i++){
      const value=normalizeLedgerLine(lines[i]);
      if(i>start&&!headerLine(value,lines[i]))break;
      for(const [name,pattern] of LEDGER_FIELDS)if(pattern.test(value))found.add(name);
    }
  }
  const missing=LEDGER_FIELDS.map(([name])=>name).filter(name=>!found.has(name));
  return {ok:!missing.length,errors:missing.length?[`ledger field missing: ${missing.join(', ')} (progress.md needs one contiguous 5-field header starting within the first ${LEDGER_HEADER_START} lines and finishing within ${LEDGER_HEADER_SPAN} lines of the start line (including the start line))`]:[]};
}

function planFailure(message,kind){
  return Object.assign(new Error(message),{kind});
}

const USAGE='usage: node check-plan.mjs <prd.json>';

function runCli(argv){
  if(argv.length!==3)throw planFailure(USAGE,'usage');
  const planPath=argv[2];
  let stat;
  try{stat=fs.statSync(planPath);}
  catch(error){
    const absent=error?.code==='ENOENT';
    throw planFailure((absent?'Plan file not found: ':'Plan file is not readable: ')+planPath,absent?'missing':'unreadable');
  }
  if(!stat.isFile())throw planFailure('Plan path is not a readable file: '+planPath,'unreadable');
  let raw;
  try{raw=fs.readFileSync(planPath,'utf8');}
  catch{throw planFailure('Plan file is not readable: '+planPath,'unreadable');}
  let plan;
  try{plan=JSON.parse(raw.replace(/^\uFEFF/,''));}
  catch{throw planFailure('Plan is not valid JSON: '+planPath,'invalid');}
  const ledgerPath=path.join(path.dirname(planPath),'progress.md');
  const ledger=ledgerStatus(ledgerPath);
  const errors=validatePlan(plan);
  // Structure errors take priority: they name the first thing to fix and do not
  // misreport the ledger as the blocker.
  if(!errors.length)errors.push(...ledger.errors);
  return {plan,errors,ledger:ledger.ok,ledger_path:ledgerPath};
}

// Entry detection through the real path: a junction or symlinked copy would otherwise
// compare two different spellings, exit 0, and gate nothing without saying so.
function realPath(file){
  try{return fs.realpathSync.native(file);}
  catch{return null;}
}

// Pure entry classification so the fail-open case stays testable without faking process.argv[1]:
// 'direct' — the entry and this module share one real path; run the CLI gate.
// 'imported' — both real paths resolve and differ (e.g. node --test loads the module);
//   stay silent and leave the exit code untouched.
// 'unresolved' — a real path could not be compared, so the entry cannot be proven either way;
//   the caller must fail closed instead of silently skipping the gate.
export function classifyEntry(invokedReal,moduleReal){
  if(!invokedReal||!moduleReal)return 'unresolved';
  const same=process.platform==='win32'?invokedReal.toLowerCase()===moduleReal.toLowerCase():invokedReal===moduleReal;
  return same?'direct':'imported';
}

const entry=classifyEntry(realPath(process.argv[1]||''),realPath(fileURLToPath(import.meta.url)));
const failGate=message=>console.log(JSON.stringify({ok:false,errors:[message],ledger:false,ledger_path:null,next_actions:[]},null,2));

if(entry==='direct'){
  try{
    const result=runCli(process.argv);
    console.log(JSON.stringify({ok:!result.errors.length,errors:result.errors,ledger:result.ledger,ledger_path:result.ledger_path,next_actions:result.errors.length?[]:nextActions(result.plan)},null,2));
    process.exitCode=result.errors.length?2:0;
  }catch(error){
    const known=['usage','missing','invalid','unreadable'].includes(error?.kind);
    failGate(known?error.message:'Check failed: '+(error?.name||'Error')+': '+(error?.message||String(error)));
    process.exitCode=2;
  }
}else if(entry==='unresolved'){
  // Fail closed: a direct invocation whose real path cannot be resolved must not exit 0
  // without output — the orchestrator would read the silence as a passing plan.
  failGate('Direct-invocation gate could not be proven: the real path of the entry or of this module is unresolvable, so the gate refuses to be skipped silently');
  process.exitCode=2;
}

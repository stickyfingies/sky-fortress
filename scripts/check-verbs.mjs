// The verb surface `dfk` advertises must be the verb surface `dfk` dispatches.
//
// This exists because it was not. `dfk help` listed `fort forts newfort save
// saves embark load doctor chronicle said playbook wiki test` -- thirteen verbs
// whose `case` arms left with the multi-fortress lifecycle (EXECUTIVE-CORE.md
// 2.1) while the help text they were documented in did not. AGENT.md tells the
// agent "Full list `dfk help`", so every turn began by reading a menu of things
// the harness could not do, and an agent that tried one got `unknown verb`.
//
// That is the house's one deadly sin wearing a different hat: an instrument
// describing a capability that is not there. A list checked by eye rots again
// the next time a verb moves, so the list is checked by machine instead.
//
// Both directions fail. Advertised-but-absent sends the agent at a verb that
// does not exist; present-but-unadvertised means a capability the agent will
// never find, which is the same waste with the sign flipped.
import { readFileSync } from 'node:fs';

const root = new URL('..', import.meta.url).pathname;
const dfk = readFileSync(root + 'container/dfkit/dfk', 'utf8');
const agent = readFileSync(root + 'container/AGENT.md', 'utf8');

// -- what dispatches -------------------------------------------------------
// The dispatch is the file's last `case`, and the help heredoc lives INSIDE
// one of its arms -- so the heredoc is cut out first, or its own text is
// scanned for arm labels.
const start = dfk.indexOf('case "${1:-help}" in');
if (start < 0) throw new Error('cannot find the dispatch in container/dfkit/dfk');
const dispatch = dfk.slice(start).replace(/<<'HELP'[\s\S]*?\nHELP\n/, '\n');
const dispatched = new Set();
for (const [, label] of dispatch.matchAll(/^ {4}([a-z|_-]+)\)/gm)) {
  for (const one of label.split('|')) dispatched.add(one);
}
if (dispatched.size < 5) throw new Error(`only found ${dispatched.size} dispatch arms; the parse is wrong`);

// -- what is advertised ----------------------------------------------------
// The verb is the first word after `dfk`. Sub-verbs (`dig home`, `gui click`)
// are the verb's own business; this is about which arm the dispatch takes.
const advertised = new Map();   // verb -> where it was claimed
function claim(text, where) {
  for (const [, verb] of text.matchAll(/(?:^|[\s`(])dfk ([a-z][a-z-]*)/g)) {
    if (!advertised.has(verb)) advertised.set(verb, where);
  }
}
const help = dfk.match(/<<'HELP'\n([\s\S]*?)\nHELP\n/);
if (!help) throw new Error('cannot find the HELP heredoc in container/dfkit/dfk');
claim(help[1], 'dfk help');
claim(agent, 'AGENT.md');


const problems = [];
for (const [verb, where] of [...advertised].sort()) {
  if (!dispatched.has(verb)) problems.push(`${where} advertises \`dfk ${verb}\`, which the dispatch does not handle`);
}
for (const verb of [...dispatched].sort()) {
  if (verb === 'help' || verb === '--help' || verb === '-h') continue;
  if (!advertised.has(verb)) problems.push(`\`dfk ${verb}\` dispatches but is advertised nowhere the agent reads`);
}

console.log(`${dispatched.size} dispatch arm(s), ${advertised.size} advertised verb(s)`);
if (problems.length) {
  for (const problem of problems) console.error('  FAIL: ' + problem);
  console.error(`\n${problems.length} verb(s) where the help and the dispatch disagree.`);
  process.exit(1);
}
console.log('the help and the dispatch agree');

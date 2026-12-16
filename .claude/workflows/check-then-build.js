export const meta = {
  name: 'check-then-build',
  description: 'Check the outside facts a task rests on against their primary sources, then build on the verified ones test-first, then review the branch adversarially',
  phases: [
    { title: 'Facts', detail: 'one agent lists the claims; two others each try to refute every one against its primary source' },
    { title: 'Build', detail: 'developer agent, test-first in its worktree, given the verified facts only' },
    { title: 'Review', detail: 'reviewer agent, adversarial, with the facts and their verdicts' },
  ],
}

// args: { task: what to build, branch: the branch (and worktree) to build it on, sources: what the task rests on
// (a spec, a report, another agent's claims), optional }. Check the facts, then build: .claude/agents/developer.md.
const { task, branch, sources = '' } = args
const VERDICTS = ['confirmed', 'contradicted', 'company practice', 'unverifiable']

const RULES = `AP Coder, this repository. Follow CLAUDE.md, and .claude/agents/developer.md's "Facts first". The facts
already checked: docs/JDE_E1_FACTS.md (JD Edwards E1, J-nn) and docs/TAX_LAW_FACTS.md (Canadian tax law, T-nn). The
repository may be public: no company's names, codes, accounts or values go into it, only made-up examples
(ap_coder/bench/jde_company.py). Never push.`

const CLAIMS = {
  type: 'object',
  properties: {
    claims: {
      type: 'array',
      items: {
        type: 'object',
        properties: {
          id: { type: 'string', description: 'C-1, C-2, ...' },
          claim: { type: 'string', description: 'one testable statement, in plain words' },
          about: { type: 'string', description: 'JD Edwards, tax law, a file format, a bank, another system, the code' },
          known: { type: 'string', description: 'its J-nn or T-nn in the facts docs, or empty' },
        },
        required: ['id', 'claim', 'about', 'known'],
      },
    },
  },
  required: ['claims'],
}
const CHECKED = {
  type: 'object',
  properties: {
    verdicts: {
      type: 'array',
      items: {
        type: 'object',
        properties: {
          id: { type: 'string' },
          verdict: { type: 'string', enum: VERDICTS },
          fact: { type: 'string', description: 'the true fact; for company practice, where AP Coder takes it from' },
          source: { type: 'string', description: 'the primary source: a URL, or file:line of the code' },
        },
        required: ['id', 'verdict', 'fact', 'source'],
      },
    },
  },
  required: ['verdicts'],
}
const BUILT = {
  type: 'object',
  properties: {
    branch: { type: 'string' },
    worktree: { type: 'string' },
    head_sha: { type: 'string' },
    commits: { type: 'array', items: { type: 'object', properties: { sha: { type: 'string' }, what: { type: 'string' } }, required: ['sha', 'what'] } },
    facts_added: { type: 'array', items: { type: 'string' }, description: 'the facts written into a facts doc' },
    left: { type: 'array', items: { type: 'string' } },
    proofs: { type: 'array', items: { type: 'object', properties: { ran: { type: 'string' }, result: { type: 'string' } }, required: ['ran', 'result'] } },
  },
  required: ['branch', 'worktree', 'head_sha', 'commits', 'facts_added', 'left', 'proofs'],
}
const REVIEWED = {
  type: 'object',
  properties: {
    verdicts: {
      type: 'array',
      items: {
        type: 'object',
        properties: {
          commit: { type: 'string' },
          verdict: { type: 'string', enum: ['keep', 'fixed', 'reverted'] },
          why: { type: 'string' },
        },
        required: ['commit', 'verdict', 'why'],
      },
    },
    head_sha: { type: 'string' },
    summary: { type: 'string' },
  },
  required: ['verdicts', 'head_sha', 'summary'],
}

phase('Facts')
const listed = await agent(`${RULES}
TASK: ${task}
${sources ? `WHAT IT RESTS ON: ${sources}` : ''}
List every claim this task depends on about something outside the code: how JD Edwards E1 behaves, a tax rule, a file
format, a bank's or another system's behaviour, or what a spec, a report or another agent says. One testable claim
each. Give its J-nn or T-nn when a facts doc already states it. Read only; change nothing.`,
  { label: 'facts:list', phase: 'Facts', schema: CLAIMS, agentType: 'developer' })
// An agent that returns nothing (skipped, or its request failed for good) gave no answer: the run stops and names
// it, never going on as if it had answered. Resumed in the same session, the answers before it are kept.
const gone = (label, left) => {
  throw new Error(`${label} returned nothing: ${left}. Run it again.`)
}
const UNCHECKED = 'the facts were not checked, so nothing was built'
if (!listed) gone('facts:list', UNCHECKED)
const claims = listed.claims || []

const check = (who) => agent(`${RULES}
Check each claim below against its primary source: Oracle's documentation (docs.oracle.com); the CRA, Revenu Québec
or the province's act and bulletins; the format's own specification; the code itself. Try to refute each one: assume
it is wrong until a primary source shows it. A claim a facts doc states is checked against the source the doc cites.
Verdicts: confirmed (a primary source says so); contradicted (a source says otherwise: give the true fact); company
practice (each company's own choice: say whether AP Coder should take it from a setting or a loaded table);
unverifiable (no public source: say what is unknown). A source for each: its URL, or file:line. Read only.
CLAIMS: ${JSON.stringify(claims)}`,
  { label: `facts:check-${who}`, phase: 'Facts', schema: CHECKED, agentType: 'developer' })
const [first, second] = await parallel([() => check('a'), () => check('b')])
if (!first) gone('facts:check-a', UNCHECKED)
if (!second) gone('facts:check-b', UNCHECKED)

// A verdict stands only when both checks give it; a claim either one contradicts is contradicted; any other
// disagreement leaves it unverifiable (made harmless or configurable, never built on as it is).
const byId = (result) => Object.fromEntries((result.verdicts || []).map((v) => [v.id, v]))
const one = byId(first)
const two = byId(second)
const facts = claims.map((claim) => {
  const a = one[claim.id]
  const b = two[claim.id]
  const agreed = Boolean(a && b && a.verdict === b.verdict)
  const contradicted = [a, b].some((v) => v && v.verdict === 'contradicted')
  const verdict = agreed ? a.verdict : contradicted ? 'contradicted' : 'unverifiable'
  const said = [a, b].filter((v) => v)
  return {
    ...claim,
    verdict,
    agreed,
    fact: said.map((v) => v.fact).join(' | '),
    sources: said.map((v) => v.source),
  }
})
const confirmed = facts.filter((f) => f.verdict === 'confirmed').length
log(`${confirmed} of ${facts.length} claims confirmed by both checks`)

phase('Build')
const built = await agent(`${RULES}
TASK: ${task}
Work on branch ${branch} in its own worktree (.claude/worktrees/${branch}, added from origin/main when it is not
there); run from its root with PYTHONPATH set to it. Build only on the facts below, as their verdicts say:
confirmed: build on it. Company practice: a setting, or read from a loaded table; never a company's values in code.
Contradicted: build on the true fact given, never on the claim. Unverifiable: make it harmless or configurable, and
say so in the entry. A confirmed fact the facts docs lack goes into docs/JDE_E1_FACTS.md or docs/TAX_LAW_FACTS.md,
with its source, in the same change. Test-first: a failing test, the change, its entry (python scripts/new_entry.py
B|D --file F), a commit each piece; python scripts/check.py passing at the end.
FACTS: ${JSON.stringify(facts)}`,
  { label: `build:${branch}`, phase: 'Build', schema: BUILT, agentType: 'developer' })
if (!built) gone(`build:${branch}`, 'what it left on the branch is not known and was not reviewed')

phase('Review')
const review = await agent(`${RULES}
Review branch ${branch} (worktree ${built.worktree}) adversarially, commit by commit, as .claude/agents/reviewer.md
says. The builder's report: ${JSON.stringify(built)}
The facts it was to build on, with their verdicts: ${JSON.stringify(facts)}
Besides the checklist: every outside claim the change rests on has a verdict and a source; spot-check at least one
source yourself; code built on a contradicted or unchecked claim, or a company's value in code, is a finding.`,
  { label: `review:${branch}`, phase: 'Review', schema: REVIEWED, agentType: 'reviewer' })
if (!review) gone(`review:${branch}`, 'the branch was built and has not been reviewed')

// Logged, not returned: a top-level return is not valid JavaScript in a module (node --check).
log(JSON.stringify({ facts, built, review }))

// Setup: the one-time steps (XternalLoad -> DAGRegistry dumps -> LLM compiles rule programs) and the
// human moderation of those programs (Approve / Edit / Reject, Test on a run, Recheck = revise one program
// with the LLM using your feedback). The app - never the LLM - runs approved programs.
import { useCallback, useEffect, useMemo, useState } from 'react'
import ChatIcon from '@mui/icons-material/Chat'
import EditIcon from '@mui/icons-material/Edit'
import PlayArrowIcon from '@mui/icons-material/PlayArrow'
import ScienceIcon from '@mui/icons-material/Science'
import {
  Accordion, AccordionDetails, AccordionSummary, Alert, Box, Button, Chip, Dialog, DialogActions, DialogContent,
  DialogTitle, FormControlLabel, IconButton, MenuItem, Paper, Stack, Switch, TextField, Tooltip, Typography,
} from '@mui/material'
import ExpandMoreIcon from '@mui/icons-material/ExpandMore'
import { api, type Row, type RunSummary } from './api'
import { EditableGrid, type GridCol } from './EditableGrid'
import { inline, programText, readable } from './programExpr'

interface Job { state: 'running' | 'ok' | 'failed'; log: string[]; started: string; ended: string | null; exit: number | null }
interface Step { id: string; label: string; help: string; outputs: { path: string; exists: boolean; modified: string | null }[]; job: Job | null }
interface Program extends Row {
  id: string; rule?: string; fields?: string[]; check: unknown; fix?: unknown
  status: 'draft' | 'approved' | 'context' | 'rejected' | 'duplicate'; errors: string[]; warnings?: string[]; stale: boolean; dump_version?: string
  covered?: string | null; kind?: string; derives?: { field: string; from: string[]; value?: unknown }
  approve_block?: string | null; similar?: string[]; count_based?: boolean; context?: string
  proposal?: { program: Row; explanation: string; feedback: string; samples: number; errors: string[]; at: string }
  history?: { at: string; feedback: string; explanation: string; outcome: string; samples: number; before: Row; after: Row }[]
}
interface TestOut {
  errors: string[]; summary: Record<string, number>
  results: { unit_id: number; key: string; status: string; ok: boolean | null; error?: string; changes: Row[]; trace: string[] }[]
}

const STATUS = ['draft', 'approved', 'context', 'rejected', 'duplicate']
const PICKABLE = ['draft', 'approved', 'rejected', 'duplicate'] // 'context' is set by 'Add context to Agent2'
interface ToolSupport { supported: boolean | null; model?: string; provider?: string; detail?: string; checked_at?: string }
const tone = (s?: string) => (s === 'ok' ? 'success' : s === 'failed' ? 'error' : s === 'running' ? 'info' : 'default') as
  'success' | 'error' | 'info' | 'default'

export default function SetupTab({ runs, notify }: { runs: RunSummary[]; notify: (t: string, e?: boolean) => void }) {
  const [rev, setRev] = useState(0) // approving / saving rules changes the Field order: reload it
  return (
    <Box>
      <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
        One-time tasks. Run the steps in order; step 5 asks the LLM once to turn the rules into step programs, which
        arrive as <b>drafts</b>. Only programs you <b>approve</b> are run by the app.
      </Typography>
      <Steps notify={notify} />
      <Mapping notify={notify} />
      <FieldOrder key={rev} notify={notify} />
      <Programs runs={runs} notify={notify} onChanged={() => setRev((r) => r + 1)} />
    </Box>
  )
}

function Steps({ notify }: { notify: (t: string, e?: boolean) => void }) {
  const [steps, setSteps] = useState<Step[]>([])
  const [running, setRunning] = useState<string | null>(null)
  const [logOf, setLogOf] = useState<string | null>(null)
  const load = useCallback(() => api<{ running: string | null; steps: Step[] }>('/setup')
    .then((s) => { setSteps(s.steps); setRunning(s.running) }).catch((e) => notify(String(e), true)), [notify])
  useEffect(() => { load() }, [load])
  useEffect(() => { // poll while a step runs
    if (!running) return
    const t = setInterval(load, 1500)
    return () => clearInterval(t)
  }, [running, load])
  const start = (id: string) => api('/setup/' + id + '/run', 'POST').then(() => { setLogOf(id); load() })
    .catch((e) => notify(String(e), true))
  const shown = steps.find((s) => s.id === logOf)
  return (
    <Paper variant="outlined" sx={{ p: 2, mb: 2 }}>
      <Typography variant="subtitle1" sx={{ mb: 1 }}>One-time steps</Typography>
      <Stack spacing={1}>
        {steps.map((s) => (
          <Stack key={s.id} direction="row" spacing={1} alignItems="center" flexWrap="wrap">
            <Button size="small" variant="outlined" startIcon={<PlayArrowIcon />} disabled={!!running}
              onClick={() => start(s.id)} sx={{ minWidth: 300, justifyContent: 'flex-start' }}>{s.label}</Button>
            <Chip size="small" color={tone(s.job?.state)} label={s.job ? s.job.state : 'not run in this session'} />
            {s.outputs.map((o) => (
              <Typography key={o.path} variant="caption" color={o.exists ? 'text.secondary' : 'error'}>
                {o.path}: {o.exists ? `updated ${o.modified}` : 'missing'}
              </Typography>
            ))}
            {s.job && <Button size="small" onClick={() => setLogOf(logOf === s.id ? null : s.id)}>{logOf === s.id ? 'Hide log' : 'Log'}</Button>}
            <Typography variant="caption" color="text.secondary" sx={{ flexBasis: '100%', pl: 1 }}>{s.help}</Typography>
          </Stack>
        ))}
      </Stack>
      {shown?.job && (
        <Box component="pre" sx={{ mt: 2, p: 1, bgcolor: '#111', color: '#ddd', fontSize: 12, maxHeight: 280, overflow: 'auto', whiteSpace: 'pre-wrap' }}>
          {`${shown.label} - ${shown.job.state}${shown.job.exit !== null ? ` (exit ${shown.job.exit})` : ''}\n`}
          {shown.job.log.join('\n') || '(no output yet)'}
        </Box>
      )}
    </Paper>
  )
}

function Mapping({ notify }: { notify: (t: string, e?: boolean) => void }) {
  const [text, setText] = useState('')
  const [orig, setOrig] = useState('')
  const load = () => api<{ text: string }>('/setup/mapping').then((m) => { setText(m.text); setOrig(m.text) })
  return (
    <Accordion variant="outlined" sx={{ mb: 2 }} onChange={(_, open) => { if (open) load() }} TransitionProps={{ unmountOnExit: true }}>
      <AccordionSummary expandIcon={<ExpandMoreIcon />}><Typography>Review mapping.json (from step 3)</Typography></AccordionSummary>
      <AccordionDetails>
        <TextField multiline fullWidth minRows={10} maxRows={30} value={text} onChange={(e) => setText(e.target.value)}
          InputProps={{ sx: { fontFamily: 'monospace', fontSize: 12 } }} />
        <Stack direction="row" spacing={1} sx={{ mt: 1 }}>
          <Button variant="contained" disabled={text === orig}
            onClick={() => api('/setup/mapping', 'PUT', { text }).then(() => { setOrig(text); notify('mapping.json saved') })
              .catch((e) => notify(String(e), true))}>Save</Button>
          <Button disabled={text === orig} onClick={() => setText(orig)}>Discard</Button>
        </Stack>
      </AccordionDetails>
    </Accordion>
  )
}

function Programs({ runs, notify, onChanged }: { runs: RunSummary[]; notify: (t: string, e?: boolean) => void; onChanged: () => void }) {
  const [showCovered, setShowCovered] = useState(false)
  const [tools, setTools] = useState<ToolSupport>({ supported: null })
  const [ctxFor, setCtxFor] = useState<string | null>(null)
  const [progs, setProgs] = useState<Program[]>([])
  const [orig, setOrig] = useState('')
  const [meta, setMeta] = useState<{ dump_version: string; compiled_at: string | null }>({ dump_version: '', compiled_at: null })
  const [editing, setEditing] = useState<Program | null>(null)
  const [testing, setTesting] = useState<Program | null>(null)
  const [recheck, setRecheck] = useState<string | null>(null)
  const apply = (v: { dump_version: string; compiled_at: string | null; programs: Program[]; tool_support?: ToolSupport }) => {
    setProgs(v.programs); setOrig(JSON.stringify(v.programs)); setMeta(v)
    if (v.tool_support) setTools(v.tool_support)
  }
  const load = useCallback(() => api<any>('/programs').then(apply).catch((e) => notify(String(e), true)), [notify])
  useEffect(() => { load() }, [load])
  const dirty = JSON.stringify(progs) !== orig
  const save = () => api<any>('/programs', 'PUT', progs).then((v) => {
    apply(v)
    onChanged()
    const back = v.programs.filter((p: Program) => p.status !== 'approved' && progs.find((q) => q.id === p.id)?.status === 'approved')
    notify(back.length ? `Saved; not approved (kept as draft): ${back.map((p: Program) => `${p.id} - ${p.errors[0] ?? p.approve_block}`).join('; ')}`
      : 'Programs saved', back.length > 0)
  }).catch((e) => notify(String(e), true))
  const setOne = (id: string, p: Partial<Program>) => setProgs((xs) => xs.map((x) => (x.id === id ? { ...x, ...p } : x)))

  const cols: GridCol[] = useMemo(() => [
    { key: 'status', header: 'Status', size: 130, filter: 'multi',
      // approve only after an accepted Recheck with a concrete fix; covered rows: the rules enforce them already
      spec: (r) => (r.covered ? null : {
        editor: 'choice',
        options: [...PICKABLE.filter((s) => s !== 'approved' || !r.approve_block || r.status === 'approved'),
          ...(r.status === 'context' ? ['context'] : [])],
        help: r.approve_block ? `Approve: ${r.approve_block}` : null,
      }),
      tone: (r) => (r.status === 'approved' ? 'llm' : r.status === 'context' ? 'changed'
        : r.status === 'rejected' || r.status === 'duplicate' ? 'muted' : undefined) },
    { key: '_context', header: 'Context for Agent2', size: 260, filter: 'text', group: false,
      render: (r) => r.covered ? '' : (
        <Stack spacing={0.5} alignItems="flex-start">
          <Button size="small" variant={r.status === 'context' ? 'contained' : 'outlined'} color="secondary" disabled={dirty}
            onClick={() => setCtxFor(r.id)}>{r.status === 'context' ? 'Edit context' : 'Add context to Agent2'}</Button>
          {r.context && <Typography variant="caption" color="text.secondary" sx={{ whiteSpace: 'pre-wrap' }}>{String(r.context).slice(0, 140)}{String(r.context).length > 140 ? '...' : ''}</Typography>}
        </Stack>
      ) },
    { key: 'id', header: 'Id', size: 220, filter: 'text', group: false },
    { key: 'rule', header: 'Rule', size: 300, filter: 'text', group: false },
    { key: '_expr', header: 'Program', size: 520, filter: 'text', group: false,
      render: (r) => (
        <Box sx={{ fontFamily: 'monospace', fontSize: 12, whiteSpace: 'pre-wrap', lineHeight: 1.5 }}>
          <Box component="span" sx={{ color: 'success.main', fontWeight: 600 }}>CHECK </Box>{r._check}
          <br /><Box component="span" sx={{ color: r._fixExpr ? 'warning.main' : 'text.disabled', fontWeight: 600 }}>FIX </Box>
          {r._fixExpr || <Box component="span" sx={{ color: 'text.disabled' }}>none - a human decides</Box>}
        </Box>
      ) },
    { key: '_dep', header: 'Dependency (Field order)', size: 320, filter: 'text', group: false,
      render: (r) => (
        <Box sx={{ fontSize: 12 }}>
          {r.derives ? <><b>derives</b> {r.derives.field} from {(r.derives.from ?? []).join(' + ')}
            <Box sx={{ fontFamily: 'monospace' }}>{r.derives.value ? `= ${inline(r.derives.value)}` : '(no formula - Faker picks it, after its inputs)'}</Box></>
            : <><b>check</b> {(r.fields ?? []).join(' <-> ')}</>}
        </Box>
      ) },
    { key: '_feedback', header: 'Feedback', size: 190, filter: 'multi', group: false,
      render: (r) => (
        <Stack spacing={0.5} alignItems="flex-start">
          <Tooltip title={dirty ? 'Save your changes first' : 'Send your feedback on this rule to the LLM and get a revised program'}>
            <span><Button size="small" variant={r.proposal ? 'contained' : 'outlined'} color={r.proposal ? 'warning' : 'primary'}
              startIcon={<ChatIcon />} disabled={dirty} onClick={() => setRecheck(r.id)}>
              {r.proposal ? 'Review proposal' : 'Recheck'}</Button></span>
          </Tooltip>
          {r._feedback !== 'none' && <Typography variant="caption" color="text.secondary">{r._feedback}</Typography>}
        </Stack>
      ) },
    { key: '_fields', header: 'Fields', size: 260, filter: 'text', group: false },
    { key: '_fix', header: 'Fix', size: 80, filter: 'multi' },
    { key: '_problems', header: 'Problems', size: 300, filter: 'text', group: false,
      tone: (r) => (r.errors?.length ? 'bad' : r.stale || r.proposal || r.warnings?.length ? 'changed' : undefined) },
  ], [dirty])
  const covered = progs.filter((p) => p.covered).length
  const toolsOk = tools.supported === true
  const hiddenCount = toolsOk ? 0 : progs.filter((p) => p.count_based && !p.covered).length
  const rows = progs.filter((p) => (showCovered || !p.covered) && (toolsOk || !p.count_based)).map((p) => ({
    ...p, _fields: (p.fields ?? []).join(', '), _fix: p.fix ? 'yes' : 'no',
    _check: p.check != null ? readable(p.check)
      : p.derives?.value ? `${p.derives.field} = ${inline(p.derives.value)}` : 'none - only shapes the Field order',
    _fixExpr: p.fix ? inline(p.fix) : '',
    _dep: p.derives ? `derives ${p.derives.field}` : `check ${(p.fields ?? []).join(' ')}`,
    _feedback: p.proposal ? 'proposal waiting' : p.history?.length ? `${p.history.length} round(s)` : 'none',
    _expr: `${inline(p.check)} ${p.fix ? inline(p.fix) : ''}`, // text the Program filter searches
    _problems: [...(p.covered ? [`covered: ${p.covered}`] : []), ...(p.proposal ? ['LLM proposal waiting (Recheck)'] : []),
      ...(p.similar?.length ? [`possible duplicate of: ${p.similar.join(', ')}`] : []),
      ...(p.status === 'draft' && p.approve_block && !p.covered ? [`to approve: ${p.approve_block}`] : []), ...p.errors,
      ...(p.warnings ?? []).map((w) => `field order: ${w}`),
      ...(p.stale ? ['compiled against older rule dumps - review'] : [])].join('; '),
  }))
  const counts = STATUS.map((s) => `${progs.filter((p) => p.status === s && !p.covered).length} ${s}`).join(' · ')
  return (
    <Paper variant="outlined" sx={{ p: 2 }}>
      <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" sx={{ mb: 1 }}>
        <Typography variant="subtitle1">Rule programs</Typography>
        <Chip size="small" label={counts} />
        <Typography variant="caption" color="text.secondary">
          dumps {meta.dump_version}{meta.compiled_at ? ` · last compiled ${meta.compiled_at}` : ' · not compiled yet (step 5)'}
        </Typography>
        <Box flexGrow={1} />
        {covered > 0 && <FormControlLabel control={<Switch size="small" checked={showCovered} onChange={(e) => setShowCovered(e.target.checked)} />}
          label={`Show covered (${covered}) - already enforced by PolRef`} />}
        <Button onClick={load}>Reload</Button>
        <Button disabled={!dirty} onClick={() => setProgs(JSON.parse(orig))}>Discard</Button>
        <Button variant="contained" disabled={!dirty} onClick={save}>Save</Button>
      </Stack>
      <Typography variant="caption" color="text.secondary" component="div" sx={{ mb: 1 }}>
        <b>approved</b> = enforced by the app and shapes the Field order (needs an accepted Recheck + a concrete fix) ·
        <b> context</b> = passed to Agent2 as a suggestion (plain English or tool calls), no approval ·
        <b> duplicate / rejected</b> = ignored.
      </Typography>
      {!toolsOk && (
        <Alert severity="warning" sx={{ mb: 1 }}>
          {tools.supported === false
            ? `Agent2's model ${tools.model}${tools.provider ? `:${tools.provider}` : ''} cannot call tools (${tools.detail}).`
            : `Agent2 tool calling not confirmed for ${tools.model ?? 'the configured model'} (${tools.detail ?? 'run Setup step 0'}).`}
          {' '}{hiddenCount} count-based rule(s) hidden. Run step 0; if it fails, try a tool-capable model / provider in
          LLMEffects/.env (e.g. Qwen/Qwen2.5-72B-Instruct, meta-llama/Llama-3.3-70B-Instruct, or a provider other than
          featherless-ai such as together, novita, fireworks-ai) and run step 0 again.
        </Alert>
      )}
      {toolsOk && <Typography variant="caption" color="success.main" component="div" sx={{ mb: 1 }}>
        Agent2 tool calling: supported ({tools.model}{tools.provider ? `:${tools.provider}` : ''}, checked {tools.checked_at}) - count-based rules shown.
      </Typography>}
      {!progs.length ? <Alert severity="info">No programs yet. Run step 5 to have the LLM compile them.</Alert> : (
        <EditableGrid rows={rows} getId={(r) => r.id} columns={cols} showFilters
          onEdit={(id, key, v) => key === 'status' && setOne(id, { status: v as Program['status'] })}
          rowAction={(r) => (
            <Stack direction="row">
              <Tooltip title="Edit the program JSON"><IconButton size="small" onClick={() => setEditing(progs.find((p) => p.id === r.id) ?? null)}><EditIcon fontSize="small" /></IconButton></Tooltip>
              <Tooltip title="Test on a run (read-only)"><IconButton size="small" onClick={() => setTesting(progs.find((p) => p.id === r.id) ?? null)}><ScienceIcon fontSize="small" /></IconButton></Tooltip>
            </Stack>
          )} />
      )}
      {editing && <EditProgram prog={editing} onClose={() => setEditing(null)}
        onSave={(p) => { setProgs((xs) => xs.map((x) => (x.id === editing.id
          ? { ...p, errors: [], stale: x.stale, proposal: x.proposal, history: x.history } : x))); setEditing(null) }} />}
      {testing && <TestProgram prog={testing} runs={runs} onClose={() => setTesting(null)} />}
      {ctxFor && progs.find((p) => p.id === ctxFor) && (
        <ContextDialog prog={progs.find((p) => p.id === ctxFor) as Program} toolsOk={toolsOk} onClose={() => setCtxFor(null)}
          onSubmit={(text, remove) => {
            const next = progs.map((x) => (x.id === ctxFor ? { ...x, context: text, status: (remove ? 'draft' : 'context') as Program['status'] } : x))
            api<any>('/programs', 'PUT', next).then((v) => {
              apply(v); onChanged(); setCtxFor(null)
              notify(remove ? 'Context withdrawn - the rule is a draft again' : 'Context submitted - Agent2 gets it on its next review')
            }).catch((e) => notify(String(e), true))
          }} />
      )}
      {recheck && progs.find((p) => p.id === recheck) && (
        <RecheckDialog prog={progs.find((p) => p.id === recheck) as Program} runs={runs} notify={notify}
          onView={(v) => { apply(v); onChanged() }} reload={load} onClose={() => setRecheck(null)} />
      )}
    </Paper>
  )
}

const strip = ({ errors: _e, stale: _s, warnings: _w, covered: _c, proposal: _p, history: _h, ...p }: Program) => p

function ContextDialog({ prog, toolsOk, onSubmit, onClose }: {
  prog: Program; toolsOk: boolean; onSubmit: (text: string, remove: boolean) => void; onClose: () => void
}) {
  const [text, setText] = useState(String(prog.context ?? ''))
  const max = 600
  return (
    <Dialog open onClose={onClose} maxWidth="md" fullWidth>
      <DialogTitle>Add context to Agent2 - {prog.id}</DialogTitle>
      <DialogContent dividers>
        <Typography variant="body2" sx={{ mb: 1 }}>{prog.rule}</Typography>
        <Box component="pre" sx={{ ...PRE, mb: 2 }}>{programText(prog)}</Box>
        <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
          Not a fix and no approval: Agent2 (the LLM reviewer) gets this as context on every review and checks the units
          against it. Write it in plain English{toolsOk ? ', and/or name tools it should call - get_value, get_values, count_values, delete_records(table, where) (proposes a deletion; the app screens it), date_status, date_difference, state_lookup, pincode_lookup' : ''}.
        </Typography>
        <TextField label="Context for Agent2" multiline fullWidth minRows={4} value={text} onChange={(e) => setText(e.target.value)}
          error={text.length > max} helperText={`${text.length}/${max}`}
          placeholder="e.g. A second INS staker under one policy: keep the oldest, propose delete_records(PolStakes, [{StakerName: <the other>}])" />
      </DialogContent>
      <DialogActions>
        {prog.status === 'context' && <Button color="warning" onClick={() => onSubmit(text, true)}>Withdraw context</Button>}
        <Box flexGrow={1} />
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="contained" disabled={!text.trim() || text.length > max} onClick={() => onSubmit(text.trim(), false)}>Submit to Agent2</Button>
      </DialogActions>
    </Dialog>
  )
}

const ORDER_COLS: GridCol[] = [
  { key: 'label', header: 'Level', size: 80, filter: 'multi' },
  { key: 'field', header: 'Field', size: 260, filter: 'text', group: false },
  { key: '_deps', header: 'Depends on', size: 260, filter: 'text', group: false },
  { key: '_children', header: 'Children', size: 300, filter: 'text', group: false },
  { key: '_fix', header: 'A fix may change it', size: 150, filter: 'multi',
    tone: (r) => (r._fix === 'yes' ? 'llm' : 'muted') },
  { key: '_checks', header: 'Checked against (no child)', size: 260, filter: 'text', group: false },
  { key: '_by', header: 'Set by approved rule', size: 240, filter: 'multi' },
]

function FieldOrder({ notify }: { notify: (t: string, e?: boolean) => void }) {
  const [order, setOrder] = useState<Row[]>([])
  const load = () => api<{ order: Row[] }>('/field-order').then((v) => setOrder(v.order)).catch((e) => notify(String(e), true))
  const rows = order.map((o) => ({
    ...o, _deps: (o.depends_on ?? []).join(', '), _children: (o.children ?? []).join(', '),
    _checks: (o.checks ?? []).join(', '), _by: (o.programs ?? []).join(', ') || (o.source === 'rules' ? 'PolRef rules' : ''),
    _fix: o.derived ? `no - derived from ${(o.derived_from ?? []).join(', ')}` : o.children?.length ? `no - ${o.dependants} dependant(s)` : 'yes',
  }))
  return (
    <Accordion variant="outlined" sx={{ mb: 2 }} onChange={(_, open) => { if (open) load() }} TransitionProps={{ unmountOnExit: true }}>
      <AccordionSummary expandIcon={<ExpandMoreIcon />}>
        <Typography>Field order (Nested dependencies) - what generation and the LLM follow</Typography>
      </AccordionSummary>
      <AccordionDetails>
        <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
          Level / rank from registry_dump.json (L0-A = depends on nothing, most dependants) plus the <b>approved</b> implied
          rules below: a rule that <i>derives</i> a field makes it a child of its inputs; any other approved rule is a check
          between its fields (no child). A fix may only change a field that is not derived and has no children.
        </Typography>
        <EditableGrid rows={rows} getId={(r) => r.field} columns={ORDER_COLS} showFilters maxHeight={420} />
      </AccordionDetails>
    </Accordion>
  )
}
const PRE = { m: 0, p: 1.5, bgcolor: '#f6f8fa', border: '1px solid #ddd', borderRadius: 1, fontSize: 13, whiteSpace: 'pre-wrap' } as const

function RecheckDialog({ prog, runs, notify, onView, reload, onClose }: {
  prog: Program; runs: RunSummary[]; notify: (t: string, e?: boolean) => void
  onView: (v: any) => void; reload: () => Promise<unknown>; onClose: () => void
}) {
  const [feedback, setFeedback] = useState('')
  const [runId, setRunId] = useState(runs[0]?.run_id ?? '')
  const [job, setJob] = useState<Job | null>(null)
  const [preview, setPreview] = useState<TestOut | null>(null)
  const key = `recheck:${prog.id}`
  useEffect(() => { // pick up a Recheck still running from before the dialog was opened
    api<{ job: Job | null }>(`/setup/jobs/${encodeURIComponent(key)}`).then((r) => { if (r.job?.state === 'running') setJob(r.job) })
  }, [key])
  useEffect(() => {
    if (job?.state !== 'running') return
    const t = setInterval(() => api<{ job: Job | null }>(`/setup/jobs/${encodeURIComponent(key)}`).then((r) => {
      setJob(r.job)
      if (r.job && r.job.state !== 'running') {
        reload()
        notify(r.job.state === 'ok' ? 'LLM proposal received - compare and Accept or Discard' : 'Recheck failed - see the log', r.job.state !== 'ok')
      }
    }), 1500)
    return () => clearInterval(t)
  }, [job?.state, key, reload, notify])
  const send = () => api<{ samples: number }>(`/programs/${encodeURIComponent(prog.id)}/recheck`, 'POST',
    { feedback, run_id: runId || null })
    .then((r) => { setJob({ state: 'running', log: [`sent with ${r.samples} sample(s)...`], started: '', ended: null, exit: null }); setFeedback('') })
    .catch((e) => notify(String(e), true))
  const decide = (what: 'accept' | 'discard') => api<any>(`/programs/${encodeURIComponent(prog.id)}/${what}`, 'POST')
    .then((v) => { onView(v); notify(what === 'accept' ? 'Accepted - the program is a draft again; Test and Approve it' : 'Proposal discarded (your feedback is kept)') })
    .catch((e) => notify(String(e), true))
  const testFirst = () => api<TestOut>('/programs/test', 'POST', { program: strip(prog), run_id: runId }).then(setPreview)
    .catch((e) => notify(String(e), true))
  const busy = job?.state === 'running'
  const prop = prog.proposal
  return (
    <Dialog open onClose={onClose} maxWidth="xl" fullWidth>
      <DialogTitle>Recheck {prog.id}</DialogTitle>
      <DialogContent dividers>
        <Typography variant="body2" sx={{ mb: 1 }}>{prog.rule}</Typography>
        {prop ? (
          <Box sx={{ mb: 2 }}>
            <Alert severity={prop.errors.length ? 'error' : 'info'} sx={{ mb: 1 }}>
              <b>LLM:</b> {prop.explanation || '(no explanation)'}
              {prop.errors.length > 0 && <><br /><b>Problems:</b> {prop.errors.join('; ')}</>}
            </Alert>
            <Box sx={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 2 }}>
              <Box><Typography variant="subtitle2">Current</Typography><Box component="pre" sx={PRE}>{programText(prog)}</Box></Box>
              <Box><Typography variant="subtitle2" color="warning.main">Proposed ({prop.at})</Typography>
                <Box component="pre" sx={{ ...PRE, bgcolor: '#fff8e1' }}>{programText(prop.program)}</Box>
                {prop.program.rule !== prog.rule && <Typography variant="caption">Rule text: {String(prop.program.rule)}</Typography>}
              </Box>
            </Box>
            <Stack direction="row" spacing={1} sx={{ mt: 1 }}>
              <Button variant="contained" onClick={() => decide('accept')}>Accept (becomes a draft)</Button>
              <Button onClick={() => decide('discard')}>Discard</Button>
            </Stack>
          </Box>
        ) : <Box component="pre" sx={{ ...PRE, mb: 2 }}>{programText(prog)}</Box>}

        {(prog.history?.length ?? 0) > 0 && (
          <Box sx={{ mb: 2 }}>
            <Typography variant="subtitle2">Earlier rounds (sent again with every Recheck)</Typography>
            {prog.history!.map((h, i) => (
              <Paper key={i} variant="outlined" sx={{ p: 1, mt: 1 }}>
                <Typography variant="caption" color="text.secondary">{h.at} · {h.outcome} · {h.samples} sample(s)</Typography>
                <Typography variant="body2"><b>You:</b> {h.feedback || '(no text)'}</Typography>
                <Typography variant="body2"><b>LLM:</b> {h.explanation || '(no explanation)'}</Typography>
              </Paper>
            ))}
          </Box>
        )}

        <TextField label="Your feedback on this rule" multiline fullWidth minRows={3} value={feedback}
          onChange={(e) => setFeedback(e.target.value)} disabled={busy}
          placeholder="e.g. Fix PolicyStatus (level 0, list Active/Cancelled/Expired/RPU), never ExpirationDate (it is EffectiveDate + Term)" />
        <Stack direction="row" spacing={1} alignItems="center" sx={{ mt: 1 }}>
          <TextField select size="small" label="Samples from run" value={runId} onChange={(e) => setRunId(e.target.value)} sx={{ minWidth: 280 }} disabled={busy}>
            <MenuItem value="">(no samples)</MenuItem>
            {runs.map((r) => <MenuItem key={r.run_id} value={r.run_id}>{r.run_id} · {r.units} units</MenuItem>)}
          </TextField>
          <Button disabled={!runId || busy} onClick={testFirst}>Test first</Button>
          {preview && !preview.errors.length && Object.entries(preview.summary).map(([k, v]) => <Chip key={k} size="small" label={`${v} ${k}`} />)}
          {preview?.errors.length ? <Chip size="small" color="error" label={preview.errors.join('; ')} /> : null}
          <Box flexGrow={1} />
          <Button variant="contained" startIcon={<ChatIcon />} disabled={busy || (!feedback.trim() && !runId)} onClick={send}>
            {busy ? 'Waiting for the LLM...' : prop ? 'Send again (replaces the proposal)' : 'Send to LLM'}
          </Button>
        </Stack>
        <Typography variant="caption" color="text.secondary">
          Sent: the program, every earlier round, your feedback and up to 5 samples (failures first) - plus the same rules
          and functions as the compile. Nothing changes until you Accept.
        </Typography>
        {job && (
          <Box component="pre" sx={{ mt: 1, p: 1, bgcolor: '#111', color: '#ddd', fontSize: 12, maxHeight: 200, overflow: 'auto', whiteSpace: 'pre-wrap' }}>
            {`${job.state}\n${job.log.join('\n')}`}
          </Box>
        )}
      </DialogContent>
      <DialogActions><Button onClick={onClose}>Close</Button></DialogActions>
    </Dialog>
  )
}

function EditProgram({ prog, onSave, onClose }: { prog: Program; onSave: (p: Program) => void; onClose: () => void }) {
  const [text, setText] = useState(JSON.stringify(strip(prog), null, 2))
  let err = ''
  let parsed: Program | null = null
  try { parsed = JSON.parse(text) } catch (e) { err = String(e) }
  if (parsed && !parsed.id) err = 'the program needs an id'
  return (
    <Dialog open onClose={onClose} maxWidth="md" fullWidth>
      <DialogTitle>Edit program {prog.id}</DialogTitle>
      <DialogContent dividers>
        {prog.errors.length > 0 && <Alert severity="error" sx={{ mb: 1 }}>{prog.errors.join('; ')}</Alert>}
        {prog.rule && <Typography variant="body2" sx={{ mb: 1 }}>{prog.rule}</Typography>}
        <Box component="pre" sx={{ m: 0, mb: 2, p: 1.5, bgcolor: '#f6f8fa', border: '1px solid #ddd', borderRadius: 1,
          fontSize: 13, whiteSpace: 'pre-wrap' }}>{parsed ? programText(parsed) : '(fix the JSON to see the program)'}</Box>
        <TextField multiline fullWidth minRows={12} maxRows={32} value={text} onChange={(e) => setText(e.target.value)}
          error={!!err} helperText={err || 'Validated on Save (in the table: Problems column)'}
          InputProps={{ sx: { fontFamily: 'monospace', fontSize: 12 } }} />
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="contained" disabled={!!err} onClick={() => parsed && onSave({ ...parsed, status: parsed.status ?? 'draft' })}>Keep edits</Button>
      </DialogActions>
    </Dialog>
  )
}

function TestProgram({ prog, runs, onClose }: { prog: Program; runs: RunSummary[]; onClose: () => void }) {
  const [runId, setRunId] = useState(runs[0]?.run_id ?? '')
  const [out, setOut] = useState<TestOut | null>(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const test = () => {
    setBusy(true); setErr('')
    api<TestOut>('/programs/test', 'POST', { program: strip(prog), run_id: runId })
      .then(setOut).catch((e) => setErr(String(e))).finally(() => setBusy(false))
  }
  const cols: GridCol[] = [
    { key: 'unit_id', header: 'Unit', size: 70, filter: 'multi' },
    { key: 'key', header: 'Key', filter: 'text' },
    { key: 'status', header: 'Unit status', filter: 'multi' },
    { key: '_result', header: 'Result', size: 90, filter: 'multi',
      tone: (r) => (r._result === 'fail' ? 'bad' : r._result === 'error' ? 'changed' : undefined) },
    { key: '_changes', header: 'Proposed fix', size: 340, filter: 'text', group: false },
    { key: '_trace', header: 'Steps / error', size: 480, filter: 'text', group: false },
  ]
  const rows = (out?.results ?? []).map((r) => ({
    ...r, _result: r.ok === true ? 'pass' : r.ok === false ? 'fail' : 'error',
    _changes: r.changes.map((c) => `${c.table}${c.record === null ? '' : `#${c.record}`}.${c.field}: ${c.from} -> ${c.to}`).join('; '),
    _trace: r.error ? `ERROR: ${r.error}` : r.trace.join(' | '),
  }))
  return (
    <Dialog open onClose={onClose} maxWidth="xl" fullWidth>
      <DialogTitle>Test {prog.id} on a run (read-only)</DialogTitle>
      <DialogContent dividers>
        <Typography variant="body2" sx={{ mb: 1 }}>{prog.rule}</Typography>
        <Box component="pre" sx={{ m: 0, mb: 2, p: 1.5, bgcolor: '#f6f8fa', border: '1px solid #ddd', borderRadius: 1,
          fontSize: 13, whiteSpace: 'pre-wrap' }}>{programText(prog)}</Box>
        <Stack direction="row" spacing={1} alignItems="center" sx={{ mb: 2 }}>
          <TextField select size="small" label="Run file" value={runId} onChange={(e) => setRunId(e.target.value)} sx={{ minWidth: 280 }}>
            {runs.map((r) => <MenuItem key={r.run_id} value={r.run_id}>{r.run_id} · {r.units} units</MenuItem>)}
          </TextField>
          <Button variant="contained" disabled={!runId || busy} onClick={test}>Test</Button>
          {out && !out.errors.length && Object.entries(out.summary).map(([k, v]) => <Chip key={k} size="small" label={`${v} ${k}`} />)}
        </Stack>
        {err && <Alert severity="error">{err}</Alert>}
        {out?.errors.length ? <Alert severity="error">{out.errors.join('; ')}</Alert> : null}
        {out && !out.errors.length && <EditableGrid rows={rows} getId={(r) => String(r.unit_id)} columns={cols} showFilters maxHeight={520} />}
      </DialogContent>
      <DialogActions><Button onClick={onClose}>Close</Button></DialogActions>
    </Dialog>
  )
}

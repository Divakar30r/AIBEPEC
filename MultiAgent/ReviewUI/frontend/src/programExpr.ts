// Renders a rule program (Tools/steps.py JSON) as a readable expression.
//   inline(node)  one line, for the grid
//   block(node)   indented lines (IF / THEN / ELSE, AND / OR), for the dialogs
type N = unknown

const SYM: Record<string, string> = { eq: '=', ne: '≠', lt: '<', le: '≤', gt: '>', ge: '≥', add: '+', sub: '−', in: 'in' }

function lit(v: N): string {
  if (v === null || v === undefined) return 'null'
  if (typeof v === 'string') return `'${v}'`
  if (Array.isArray(v)) return `[${v.map((x) => inline(x)).join(', ')}]`
  return String(v)
}

function where(w: N): string {
  const list = Array.isArray(w) ? w : w && typeof w === 'object' ? [w] : []
  if (!list.length) return ''
  const one = (f: Record<string, N>) =>
    Object.entries(f).map(([k, v]) => (Array.isArray(v) ? `${k} in ${lit(v)}` : `${k} = ${inline(v)}`)).join(' & ') || 'all'
  return `[${list.map((f) => one(f as Record<string, N>)).join(' & ')}]` // all filters must match (AND)
}

function isNode(n: N): n is Record<string, any> {
  return !!n && typeof n === 'object' && !Array.isArray(n)
}

export function inline(n: N): string {
  if (!isNode(n)) return lit(n)
  if ('get' in n) return `${n.get}${where(n.where)}`
  if ('fn' in n) {
    const args = Object.entries(n.args ?? {}).map(([k, v]) =>
      k === 'where' ? `where ${where(v)}` : k === 'field' ? String(v) : `${k}: ${inline(v)}`)
    return `${n.fn}(${args.join(', ')})${n.key ? `.${n.key}` : ''}`
  }
  if ('op' in n) {
    const a: N[] = n.args ?? []
    if (n.op === 'not') return `NOT (${inline(a[0])})`
    if (n.op === 'and' || n.op === 'or') return a.map((x) => wrap(x)).join(` ${n.op.toUpperCase()} `)
    return `${inline(a[0])} ${SYM[n.op] ?? n.op} ${inline(a[1])}`
  }
  if ('if' in n) return `IF ${inline(n.if)} THEN ${inline(n.then)}${'else' in n ? ` ELSE ${inline(n.else)}` : ''}`
  if ('do' in n) return (n.do as N[]).map(inline).join('; ')
  if ('set' in n) return `SET ${n.set}${where(n.where)} := ${inline(n.to)}${n.all ? ' (all matching)' : ''}`
  return JSON.stringify(n)
}

function wrap(n: N): string {
  return isNode(n) && (n.op === 'and' || n.op === 'or' || 'if' in n) ? `(${inline(n)})` : inline(n)
}

const NEG: Record<string, string> = { eq: 'ne', ne: 'eq', lt: 'ge', le: 'gt', gt: 'le', ge: 'lt' }

/** The condition under which a check FAILS ("broken when"): the check negated, simplified. */
export function negate(n: N): N {
  if (n === true) return false
  if (n === false) return true
  if (!isNode(n)) return { op: 'not', args: [n] }
  if ('op' in n) {
    const a: N[] = n.args ?? []
    if (NEG[n.op]) return { op: NEG[n.op], args: a }
    if (n.op === 'not') return a[0]
    if (n.op === 'and') return { op: 'or', args: a.map(negate) }
    if (n.op === 'or') return { op: 'and', args: a.map(negate) }
  }
  if ('if' in n) return { if: n.if, then: negate(n.then), else: 'else' in n ? negate(n.else) : false }
  return { op: 'not', args: [n] }
}

/** `NOT A OR B` / `A ≠ x OR B` reads better as IF A THEN B. */
function asIf(n: Record<string, any>): { cond: N; then: N } | null {
  const a: N[] = n.args ?? []
  if (n.op !== 'or' || a.length !== 2 || !isNode(a[0])) return null
  const first = a[0] as Record<string, any>
  return first.op === 'ne' || first.op === 'not' ? { cond: negate(first), then: a[1] } : null
}

export function block(n: N, d = 0): string {
  const pad = '  '.repeat(d)
  if (!isNode(n)) return pad + inline(n)
  const imp = 'op' in n ? asIf(n) : null
  if (imp) return [`${pad}IF ${inline(imp.cond)}`, `${pad}THEN`, block(imp.then, d + 1)].join('\n')
  if ('if' in n) {
    return [`${pad}IF ${inline(n.if)}`, `${pad}THEN`, block(n.then, d + 1),
      ...('else' in n ? [`${pad}ELSE`, block(n.else, d + 1)] : [])].join('\n')
  }
  if ('op' in n && (n.op === 'and' || n.op === 'or') && inline(n).length > 70) {
    return (n.args as N[]).map((x, i) => (i ? `${pad}${n.op.toUpperCase()}\n` : '') + block(x, d + 1)).join('\n')
  }
  if ('do' in n) return (n.do as N[]).map((x) => block(x, d)).join('\n')
  return pad + inline(n)
}

/** One line for the grid, with the IF ... THEN form where it applies. */
export function readable(n: N): string {
  const imp = isNode(n) && 'op' in n ? asIf(n) : null
  return imp ? `IF ${inline(imp.cond)} THEN ${inline(imp.then)}` : inline(n)
}

export function programText(p: { check?: N; fix?: N; derives?: any; kind?: string; fields?: string[] }): string {
  const d = p.derives
  const head = d ? `DERIVES (Field order: child of its inputs)\n  ${d.field} from ${(d.from ?? []).join(' + ')}` +
    `${d.value ? `\n  = ${inline(d.value)}` : '\n  (no formula - Faker picks it, after its inputs)'}\n` : ''
  if (p.check === null || p.check === undefined) {
    return head || `DEPENDENCY only (shapes the Field order, nothing runs)\n  ${(p.fields ?? []).join(' <-> ')}`
  }
  return `${head}CHECK (true = OK)\n${block(p.check, 1)}\nBROKEN WHEN\n  ${inline(negate(p.check))}\n` +
    `FIX\n${p.fix ? block(p.fix, 1) : '  none - a human decides'}`
}

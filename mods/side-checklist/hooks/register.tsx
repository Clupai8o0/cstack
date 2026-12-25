import { atom, read, update } from 'claude-code'
import type { Register } from 'claude-code'

import type { Checklist, ChecklistItem } from '../types'

const PANE = 'side-checklist'
const TOOL = 'mcp__side-checklist__checklist'
const EMPTY: Checklist = { title: 'Checklist', items: [] }
const list = atom({ plugin: 'side-checklist', key: 'list' } as const, EMPTY)

// Ticks the person made in the pane that the model has not been told about.
let isTickedByPerson = false

const GUIDE = [
  'The person keeps a checklist pane beside this session.',
  `Whenever you give them steps they must carry out themselves (a plan, a to-do list, a table of steps with who and by when), call ${TOOL} with action "set" and the whole list instead of writing the steps out in your reply.`,
  'The pane (and the checklist beside a MonoCode chat) already shows them, so a second copy in the chat is noise: say in one line that the steps are on the checklist.',
  'When they say a step is done, or you finish one that is on the list, call it with action "check" and that step\'s number.',
  'Use "add" for a new step and "remove" for one that no longer applies. Keep each item under 70 characters; put the owner in "who" and the deadline in "by".',
  'Break a list of more than about six steps into parts: give each item a short "group" and steps sharing one show under that heading ("group" with numbers files steps already on the list; "move" with numbers and "to" puts them at that step number).',
  'A step on the list that is yours to do gets who "agent": MonoCode shows those apart from the person\'s own.',
  'Do not put your own tool steps on it. Leave the list alone when the person asks an unrelated question.',
].join(' ')

function describe(c: Checklist): string
{
  if (c.items.length === 0) {
    return 'The checklist is empty.'
  }
  const rows = c.items.map((item, i) => {
    const meta = [item.who, item.by].filter(Boolean).join(', ')
    return `${i + 1}. [${item.isDone ? 'x' : ' '}] ${item.text}${meta ? ` (${meta})` : ''}${item.group ? ` [${item.group}]` : ''}`
  })
  return `${c.title}\n${rows.join('\n')}`
}

// Half of a two-part character (an emoji, say) with no other half beside it.
const HALF = /[\ud800-\udbff](?![\udc00-\udfff])|(?<![\ud800-\udbff])[\udc00-\udfff]/g

// Text with any such half shown as a "\ufffd" mark: it cannot be saved as it is.
// Swapped, not dropped, so a step stays a step and the numbers stay the same. MonoCode's fold does the same.
function whole(text: string): string
{
  return text.replace(HALF, '\ufffd')
}

function toItems(raw: unknown): ChecklistItem[]
{
  if (!Array.isArray(raw)) {
    return []
  }
  return raw.flatMap(one => {
    if (typeof one === 'string') {
      return [{ text: whole(one), isDone: false }]
    }
    if (one && typeof one === 'object' && typeof (one as { text?: unknown }).text === 'string') {
      const o = one as { text: string; done?: unknown; who?: unknown; by?: unknown; group?: unknown }
      return [{
        text: whole(o.text),
        isDone: o.done === true,
        ...(typeof o.who === 'string' && o.who ? { who: whole(o.who) } : {}),
        ...(typeof o.by === 'string' && o.by ? { by: whole(o.by) } : {}),
        ...(groupName(o.group) ? { group: groupName(o.group) } : {}),
      }]
    }
    return []
  })
}

// A heading as it is kept: trimmed and capped, '' for none. MonoCode's fold does the same.
function groupName(raw: unknown): string
{
  if (typeof raw !== 'string') {
    return ''
  }
  // Half of a two-part character with no other half beside it is dropped first.
  const cut = raw.replace(HALF, '').trim().slice(0, 80)
  // A cut inside an emoji drops the whole emoji: half of one cannot be saved.
  // Trimmed again, so a cut that ends on a space gives the same heading everywhere.
  return (/[\ud800-\udbff]$/.test(cut) ? cut.slice(0, -1) : cut).trimEnd()
}

// Applies one tool call to the list; answers the error text, or null.
function apply(c: Checklist, input: Record<string, unknown>): { next: Checklist; error: string | null }
{
  const action = input.action
  const numbers = Array.isArray(input.numbers) ? input.numbers : typeof input.number === 'number' ? [input.number] : []
  const bad = numbers.find(n => typeof n !== 'number' || n < 1 || n > c.items.length)
  if (action === 'set') {
    const title = typeof input.title === 'string' && input.title ? whole(input.title) : c.title
    return { next: { title, items: toItems(input.items) }, error: null }
  }
  if (action === 'add') {
    return { next: { ...c, items: [...c.items, ...toItems(input.items)] }, error: null }
  }
  if (action === 'clear') {
    return { next: EMPTY, error: null }
  }
  if (action === 'check' || action === 'uncheck' || action === 'remove' || action === 'move' || action === 'group') {
    if (numbers.length === 0 || bad !== undefined) {
      return { next: c, error: `No step ${bad ?? '(none given)'}; the list has ${c.items.length}.` }
    }
    const picked = new Set(numbers as number[])
    if (action === 'move') {
      // The steps named travel as one block, in the order named; the first becomes step "to".
      const to = input.to
      if (typeof to !== 'number' || !Number.isInteger(to) || to < 1 || to > c.items.length) {
        return { next: c, error: `"to" must be a step number from 1 to ${c.items.length}.` }
      }
      if (picked.size !== numbers.length) {
        return { next: c, error: 'Name each step once.' }
      }
      const block = (numbers as number[]).map(n => c.items[n - 1])
      const rest = c.items.filter((_, i) => !picked.has(i + 1))
      const at = Math.min(to - 1, rest.length)
      return { next: { ...c, items: [...rest.slice(0, at), ...block, ...rest.slice(at)] }, error: null }
    }
    if (action === 'group') {
      if (input.group !== undefined && input.group !== null && typeof input.group !== 'string') {
        return { next: c, error: '"group" must be text; "" takes the heading off.' }
      }
      const group = groupName(input.group)
      const items = c.items.map((item, i) => {
        if (!picked.has(i + 1)) {
          return item
        }
        const { group: _old, ...rest } = item
        return group ? { ...rest, group } : rest
      })
      return { next: { ...c, items }, error: null }
    }
    if (action === 'remove') {
      return { next: { ...c, items: c.items.filter((_, i) => !picked.has(i + 1)) }, error: null }
    }
    const items = c.items.map((item, i) => (picked.has(i + 1) ? { ...item, isDone: action === 'check' } : item))
    return { next: { ...c, items }, error: null }
  }
  return { next: c, error: `Unknown action ${String(action)}.` }
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    await $.tool.register({
      name: 'checklist',
      description: 'Keep the checklist pane beside the session up to date: set the whole list, add steps, check or uncheck steps by number, remove steps, move steps to another place, file steps under a group heading, or clear it. Answers the list as it now stands.',
      inputSchema: {
        type: 'object',
        properties: {
          action: { type: 'string', enum: ['set', 'add', 'check', 'uncheck', 'remove', 'move', 'group', 'clear'] },
          title: { type: 'string', description: 'Short heading, for "set".' },
          items: {
            type: 'array',
            description: 'For "set" and "add".',
            items: {
              type: 'object',
              properties: {
                text: { type: 'string' },
                done: { type: 'boolean' },
                who: { type: 'string' },
                by: { type: 'string' },
                group: { type: 'string', description: 'Short heading; steps sharing one show together.' },
              },
              required: ['text'],
            },
          },
          numbers: { type: 'array', items: { type: 'integer' }, description: 'Step numbers, from 1, for "check", "uncheck", "remove", "move" and "group".' },
          to: { type: 'integer', description: 'For "move": the step number the first moved step ends up at.' },
          group: { type: 'string', description: 'For "group": the heading to file the steps under; leave out or "" to take them out of theirs.' },
        },
        required: ['action'],
      },
    })
    await $.command.register({
      name: 'checklist',
      description: 'Show the checklist pane (or: /checklist clear)',
      argumentHint: '[clear]',
    })
    return next(e)
  })

  on('command.run', { command: 'checklist' }, async ($, e) => {
    if (e.args.trim() === 'clear') {
      await update($, list, () => EMPTY)
      await $.ui.close({ id: PANE }).catch(() => undefined)
      return { text: 'Checklist cleared.' }
    }
    await $.ui.open({ id: PANE, title: 'Checklist' })
    return { text: 'Checklist pane opened.' }
  })

  on('tool.call', { tool: TOOL }, async ($, e) => {
    // An MCP tool's arguments sit on the event itself, beside tool and tool_use_id.
    const input = e as unknown as Record<string, unknown>
    let error: string | null = null
    const after = await update($, list, c => {
      const done = apply(c ?? EMPTY, input)
      error = done.error
      return done.next
    })
    if (error) {
      return { deny: error }
    }
    isTickedByPerson = false
    if (input.action === 'clear') {
      void $.ui.close({ id: PANE }).catch(() => undefined)
    } else {
      void $.ui.open({ id: PANE, title: 'Checklist' }).catch(() => undefined)
    }
    return { result: describe(after ?? EMPTY) }
  })

  on('prompt.compose', async ($, e, next) => {
    const composed = await next(e)
    return { sections: [...composed.sections, { id: 'side-checklist:guide', text: GUIDE, scope: 'session' }] }
  })

  on('prompt.submit', async ($, e, next) => {
    if (!isTickedByPerson) {
      return next(e)
    }
    isTickedByPerson = false
    const now = await read($, list)
    const note = `The person ticked steps in the checklist pane. It now reads:\n${describe(now)}`
    return next({ ...e, context: [...(e.context ?? []), note] })
  })

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const { Box, Text, Button } = $.ui.resolve(e)
    const c = await read($, list)
    const total = c.items.length
    const doneCount = c.items.filter(item => item.isDone).length
    const nextIndex = c.items.findIndex(item => !item.isDone)
    const barWidth = 12
    const filled = total === 0 ? 0 : Math.round((doneCount / total) * barWidth)
    const toggle = (index: number) => {
      isTickedByPerson = true
      return update($, list, cur => ({
        ...cur,
        items: cur.items.map((item, i) => (i === index ? { ...item, isDone: !item.isDone } : item)),
      }))
    }

    return (
      <Box flexDirection="column" gap={1}>
        <Box flexDirection="row" gap={1}>
          <Text bold color="claude">{c.title}</Text>
          {total > 0 && <Text color="success">{'━'.repeat(filled)}</Text>}
          {total > 0 && <Text color="inactive">{'─'.repeat(barWidth - filled)}</Text>}
          {total > 0 && <Text bold>{`${doneCount}/${total}`}</Text>}
        </Box>
        {total === 0 && <Text>Nothing yet. Steps Claude gives you land here.</Text>}
        <Box flexDirection="column">
          {c.items.map((item, i) => {
            const isNext = i === nextIndex
            // "you" is the default owner, so it is left out to cut noise.
            const meta = [item.who && item.who.toLowerCase() !== 'you' ? item.who : '', item.by ?? '']
              .filter(Boolean)
              .join(' · ')
            // A heading shows where a run of steps under it starts.
            const heading = item.group && item.group !== c.items[i - 1]?.group ? item.group : ''
            return (
              <Box key={`row-${i}`} flexDirection="column">
              {heading && <Text key={`group-${i}`} color="suggestion" bold>{heading}</Text>}
              <Box flexDirection="row" gap={1}>
                <Text color="claude">{isNext ? '›' : ' '}</Text>
                <Button
                  key={`tick-${i}`}
                  label={item.isDone ? '✓' : ' '}
                  hotkey={i < 9 ? String(i + 1) : undefined}
                  onPress={() => toggle(i)}
                />
                <Box flexDirection="column" flexShrink={1}>
                  <Text color={item.isDone ? 'inactive' : 'text'} bold={isNext}>{`${i + 1}. ${item.text}`}</Text>
                  {meta && <Text color={item.isDone ? 'inactive' : 'suggestion'}>{meta}</Text>}
                </Box>
              </Box>
              </Box>
            )
          })}
        </Box>
      </Box>
    )
  })
}

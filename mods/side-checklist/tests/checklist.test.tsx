import { expect, test } from 'claude-code/testing'

const TOOL = 'mcp__side-checklist__checklist'
const SURFACES = ['terminal', 'desktop'] as const

test('set, check, and tick from the pane', async ($, on) => {
  let seen: readonly string[] = []
  on('prompt.submit', async (_, e) => {
    seen = e.context ?? []
    return { text: e.text }
  })
  let opened = 0
  on('ui.open', async () => {
    opened += 1
    return { value: { isPlaced: true as const } }
  })
  on('ui.close', async () => ({ value: undefined }))

  const set = await $.tool.call({
    tool: TOOL,
    action: 'set',
    title: 'Launch',
    items: [{ text: 'Share the folder', who: 'you', by: '14:45' }, { text: 'Send the DM' }],
  })
  expect(String(set.result)).toContain('1. [ ] Share the folder (you, 14:45)')

  const checked = await $.tool.call({ tool: TOOL, action: 'check', numbers: [1] })
  expect(String(checked.result)).toContain('1. [x] Share the folder')

  const bad = await $.tool.call({ tool: TOOL, action: 'check', numbers: [9] })
  expect(bad.deny).toContain('No step 9')
  expect(opened).toBe(2)

  for (const surface of SURFACES) {
    const pane = await $.ui.mount({
      plugin: 'side-checklist',
      surface,
      component: 'Pane',
      requestId: 'side-checklist',
      props: {
        title: 'Checklist',
        isFocused: true,
        bodyColumns: 40,
        placement: 'dock',
        scroll: { offset: 0, bodyRows: 20 },
        view: {},
      },
    })
    expect(await pane.find({ type: 'Text', text: /^\d\/2$/ })).toBeDefined()
    expect(await pane.find({ type: 'Text', text: '2. Send the DM' })).toBeDefined()
    await pane.press({ key: 'tick-1' })
  }
  await $.prompt.submit({ text: 'next?', wait: false, origin: { kind: 'composer' } })
  expect(seen.join('\n')).toContain('The person ticked steps')
  expect(seen.join('\n')).toContain('2. [ ] Send the DM')

  // Two presses (one per surface) on step 2 leave it unticked again.
  const now = await $.tool.call({ tool: TOOL, action: 'add', items: [{ text: 'Send the deck', who: 'Alex' }] })
  expect(String(now.result)).toContain('2. [ ] Send the DM')
  expect(String(now.result)).toContain('3. [ ] Send the deck (Alex)')
})

test('move steps and file them under headings', async ($, on) => {
  on('ui.open', async () => ({ value: { isPlaced: true as const } }))
  on('ui.close', async () => ({ value: undefined }))

  const set = await $.tool.call({
    tool: TOOL,
    action: 'set',
    title: 'Release',
    items: [{ text: 'Bump', group: ' Prepare ' }, { text: 'Tag' }, { text: 'Build', who: 'agent' }, { text: 'Announce' }],
  })
  expect(String(set.result)).toContain('1. [ ] Bump [Prepare]')

  const moved = await $.tool.call({ tool: TOOL, action: 'move', numbers: [4, 2], to: 1 })
  expect(String(moved.result)).toContain('1. [ ] Announce\n2. [ ] Tag\n3. [ ] Bump [Prepare]\n4. [ ] Build (agent)')

  const filed = await $.tool.call({ tool: TOOL, action: 'group', numbers: [1, 2], group: 'After' })
  expect(String(filed.result)).toContain('1. [ ] Announce [After]\n2. [ ] Tag [After]')

  const out = await $.tool.call({ tool: TOOL, action: 'group', numbers: [1] })
  expect(String(out.result)).toContain('1. [ ] Announce\n2. [ ] Tag [After]')

  expect((await $.tool.call({ tool: TOOL, action: 'move', numbers: [2] })).deny).toContain('"to" must be')
  expect((await $.tool.call({ tool: TOOL, action: 'move', numbers: [2, 2], to: 1 })).deny).toContain('once')
  expect((await $.tool.call({ tool: TOOL, action: 'move', numbers: [9], to: 1 })).deny).toContain('No step 9')

  // A long heading is cut before an emoji, never through it.
  const long = await $.tool.call({ tool: TOOL, action: 'group', numbers: [4], group: 'x'.repeat(79) + '🚀 launch' })
  expect(String(long.result)).toContain(`4. [ ] Build (agent) [${'x'.repeat(79)}]`)
  const spaced = await $.tool.call({ tool: TOOL, action: 'group', numbers: [4], group: 'y'.repeat(79) + ' yz' })
  expect(String(spaced.result)).toContain(`4. [ ] Build (agent) [${'y'.repeat(79)}]`)
  const half = await $.tool.call({ tool: TOOL, action: 'group', numbers: [4], group: 'Ship \ud83d' })
  expect(String(half.result)).toContain('4. [ ] Build (agent) [Ship]')
  // In a step's own text the half is swapped for a mark, and the step stays a step.
  const odd = await $.tool.call({ tool: TOOL, action: 'add', items: ['Tag \ud83d it', '\udc00'] })
  expect(String(odd.result)).toContain('5. [ ] Tag \ufffd it')
  expect(String(odd.result)).toContain('6. [ ] \ufffd')

  for (const surface of SURFACES) {
    const pane = await $.ui.mount({
      plugin: 'side-checklist',
      surface,
      component: 'Pane',
      requestId: 'side-checklist',
      props: {
        title: 'Checklist',
        isFocused: true,
        bodyColumns: 40,
        placement: 'dock',
        scroll: { offset: 0, bodyRows: 20 },
        view: {},
      },
    })
    expect(await pane.find({ type: 'Text', text: 'After' })).toBeDefined()
    expect(await pane.find({ type: 'Text', text: 'Prepare' })).toBeDefined()
    expect(await pane.find({ type: 'Text', text: '2. Tag' })).toBeDefined()
  }
})

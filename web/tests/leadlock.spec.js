import { test, expect } from '@playwright/test'
test('mobile visitor can inspect a decision, webhook and public dashboard', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/')
  await page.getByRole('button', { name: 'Signal parser' }).click()
  await expect(page.getByText('Match the supplier update')).toBeVisible()
  await page.getByRole('button', { name: 'Policy & outbox' }).click()
  await expect(page.locator('.badge').filter({ hasText: 'TIER_1_APPROVAL' })).toBeVisible()
  await page.getByText('Inspect webhook payloads').click()
  await page.getByLabel('Webhook event').selectOption('purchase_receive')
  await expect(page.locator('pre')).toContainText('quantity_received')
  await page.evaluate(() => window.scrollTo({ top: 0, behavior: 'instant' }))
  await page.getByRole('link', { name: 'View dashboard', exact: true }).click()
  await expect(page.getByText(/Interactive demo/)).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
})
test('owner can seed, triage, and inspect a proposal without writing to an ERP', async ({ page }) => {
  await page.goto('/signup')
  await page.getByLabel('Full name').fill('Local buyer')
  await page.getByLabel('Workspace name').fill('Test warehouse')
  await page.getByLabel('Work email').fill('buyer@example.test')
  await page.getByLabel('Password').fill('only-for-local-tests')
  await page.getByRole('button', { name: 'Create workspace' }).click()
  await page.locator('.ws-onboarding button').click()
  await expect(page.getByText(/Demo records are ready/)).toBeVisible()
  await page.getByRole('link', { name: 'Inbox Triage' }).click()
  await page.getByRole('button', { name: 'Partial shipment' }).click()
  await page.getByRole('button', { name: 'Process signal' }).click()
  await page
    .getByRole('link', { name: /Open proposal #/ })
    .first()
    .click()
  await expect(page.getByRole('heading', { name: 'PO-2026-0891' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Approve proposal' })).toBeEnabled()
  await page.route('**/v1/proposals', async (route) => {
    const res = await route.fetch(),
      json = await res.json()
    Object.assign(json.proposals[0], {
      status: 'blocked',
      policy_tier: 'BLOCKED',
      policy_reasons: ['Donor reserve exceeded'],
    })
    await route.fulfill({ response: res, json })
  })
  await page.reload()
  await expect(page.getByRole('button', { name: 'Approve proposal' })).toBeDisabled()
  await expect(page.getByText('Donor reserve exceeded')).toBeVisible()
})

test('buttons provide press feedback and respect reduced motion', async ({ page }) => {
  await page.goto('/')
  const link = page.getByRole('link', { name: 'View dashboard', exact: true })
  await expect(link).toHaveCSS('border-radius', '100px')
  await link.hover()
  await expect(link).toHaveCSS('transform', 'matrix(1, 0, 0, 1, 0, -2)')
  await page.mouse.down()
  await expect(link).toHaveCSS('transform', 'matrix(0.965, 0, 0, 0.965, 0, 1)')
  await page.mouse.move(0, 0)
  await page.mouse.up()
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await link.hover()
  await expect(link).toHaveCSS('transform', 'none')
})
test('shipment opens, closes and leaves the two product choices aligned', async ({ page }) => {
  await page.goto('/')
  await page.evaluate(() => document.fonts.ready)
  const door = page.locator('.shipment [data-door=left]')
  const closed = await door.getAttribute('transform')
  const seekTimeline = async (target) => {
    await page.locator('.shipment').evaluate(
      (el, r) =>
        window.scrollTo({
          top: el.offsetTop + (el.offsetHeight - el.querySelector('.hero').offsetHeight) * r,
          behavior: 'instant',
        }),
      target,
    )
    await expect
      .poll(async () => Number(await page.locator('.shipment').getAttribute('data-progress')))
      .toBeCloseTo(target, 2)
  }
  const seek = (ratio) => seekTimeline(ratio * 0.845 * 0.8)
  await expect(page.locator('.shipment a[href="/concepts"]')).toHaveCount(0)
  await seek(0.375)
  await expect(page.locator('.story-step')).toContainText('The first 40 units go in.')
  await expect(door).not.toHaveAttribute('transform', closed)
  const graphic = await page.locator('.graphic').boundingBox()
  expect(Math.abs(graphic.x + graphic.width / 2 - page.viewportSize().width / 2)).toBeLessThan(2)
  await seek(0.63)
  await expect(door).toHaveAttribute('transform', closed)
  await expect(page.locator('.story-step')).toContainText('Recovery options')
  await seek(0.75)
  const cargo = page.locator('.graphic [data-part=container]')
  const cargoHeight = () => cargo.evaluate((el) => el.transform.baseVal.getItem(0).matrix.f)
  await expect.poll(cargoHeight).toBeCloseTo(175, 1)
  await seek(0.835)
  await expect.poll(cargoHeight).toBeCloseTo(207, 1)
  await seek(0.925)
  await expect(page.locator('.order-state strong')).toHaveText('In transit')
  await expect(page.locator('.graphic [data-part=truck]')).not.toHaveAttribute('transform', 'translate(0 0)')
  await expect(page.locator('[data-part=exhaust] ellipse').first()).toBeVisible()
  await seekTimeline(0.76)
  const tower = page.locator('.expanded-tower')
  const pinned = await tower.boundingBox()
  await page.evaluate(() => window.scrollBy({ top: innerHeight, behavior: 'instant' }))
  expect(await tower.boundingBox()).toEqual(pinned)
  await expect(tower.locator('.tracker')).toContainText('40 in transit')
  await expect(tower.locator('.tracker')).toContainText('60 delayed')
  await expect(tower.locator('.tracker')).toContainText('0 received')
  await expect(page.locator('.tower-open')).toBeVisible()
  await expect(page.locator('[data-metric="pending_approvals"] strong')).toHaveText('2')
  await expect(page.locator('.expanded-tower .ws-recent-table')).toContainText('PO-2026-0891')
  await seek(0.375)
  await expect(door).not.toHaveAttribute('transform', closed)
  await seek(0)
  await expect(door).toHaveAttribute('transform', closed)
  const cards = await page
    .locator('.paths article')
    .evaluateAll((items) => items.map((item) => [item.offsetHeight, item.querySelector('.btn').offsetTop]))
  expect(cards[0]).toEqual(cards[1])
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await expect(page.locator('.story-frame')).toBeHidden()
})
test('sign-in offers email, Google availability and a sample preview', async ({ page }) => {
  await page.goto('/login')
  await expect(page.getByRole('button', { name: 'Sign in with email' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Continue with Google' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Copy sample email' })).toBeVisible()
  await page.getByRole('link', { name: 'Preview the dashboard' }).click()
  await expect(page.getByRole('heading', { name: 'Control Tower' })).toBeVisible()
})
test('short phone screens keep the story controls reachable', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 })
  await page.goto('/')
  await page.locator('.story-skip').click()
  await expect(page.locator('.story-step')).toContainText('40 units are ready to ship.')
  await expect(page.locator('.story-skip')).toHaveText('Skip to pipeline')
  await expect(page.locator('.story-skip')).toBeInViewport({ ratio: 1 })
  await expect(page.locator('.story-step')).toBeInViewport({ ratio: 1 })
})
test('visiting performance cards again restarts the animation without a replay button', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByRole('button', { name: 'Replay', exact: true })).toHaveCount(0)
  const card = page.locator('.proof-grid article').first()
  for (let i = 0; i < 2; i++) {
    await card.evaluate((el) => el.scrollIntoView({ block: 'center', behavior: 'instant' }))
    await expect(card).toHaveClass(/playing/)
    await expect(card.locator('.proof-track span').first()).toHaveCSS('animation-name', 'proof-fill')
    await page.evaluate(() => window.scrollTo({ top: 0, behavior: 'instant' }))
    await expect(card).not.toHaveClass(/playing/)
  }
})
test('customer guides can be searched and linked separately from Swagger', async ({ page }) => {
  await page.goto('/')
  await page.getByRole('link', { name: 'Documentation' }).first().click()
  await expect(page).toHaveURL(/\/docs$/)
  await page.getByRole('searchbox').fill('csv_text')
  await expect(page.getByRole('heading', { name: 'Import inventory CSV' })).toBeVisible()
  await page.getByRole('button', { name: 'Clear search' }).click()
  await page.getByRole('link', { name: 'API keys and webhooks' }).click()
  await expect(page).toHaveURL(/#api-keys-webhooks$/)
  await expect(page.getByRole('heading', { name: 'API keys and webhooks' })).toBeInViewport()
  await expect(page.getByRole('link', { name: 'Interactive API reference' })).toHaveAttribute(
    'href',
    /8028\/docs$/,
  )
})
test('three comparable illustrations share a timeline and have direct links', async ({ page }) => {
  await page.goto('/concepts')
  await expect(page.locator('.concept-art svg')).toHaveCount(3)
  await page.getByRole('slider').fill('95')
  await expect(page.getByText('Received · 40 / 100')).toBeVisible()
  await page.getByRole('link', { name: /From yard to road/ }).click()
  await expect(page).toHaveURL(/hero=truck/)
  await expect(page.locator('.shipment')).toHaveAttribute('data-variant', 'truck')
  await page.getByRole('button', { name: 'Front view' }).click()
  await expect(page).toHaveURL(/hero=dock/)
  await page.reload()
  await expect(page.locator('.shipment')).toHaveAttribute('data-variant', 'dock')
})

test('dashboard stays readable on mobile before yielding to the pipeline', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/')
  await page.evaluate(() => document.fonts.ready)
  await page.locator('.shipment').evaluate((el) => {
    const h = el.querySelector('.hero').offsetHeight
    window.scrollTo({
      top: el.offsetTop + Math.max(0, h - innerHeight) + 0.75 * (el.offsetHeight - h),
      behavior: 'instant',
    })
  })
  const tower = page.locator('.expanded-tower')
  await expect(tower).toHaveAttribute('aria-hidden', 'false')
  const pinned = await tower.boundingBox()
  await page.evaluate(() => window.scrollBy({ top: innerHeight, behavior: 'instant' }))
  await expect(tower.locator('[data-metric="pending_approvals"] strong')).toHaveText('2')
  expect(await tower.boundingBox()).toEqual(pinned)
  await page.evaluate(() => window.scrollBy({ top: innerHeight * 0.75, behavior: 'instant' }))
  await expect(page.locator('.pipeline-head')).toBeInViewport()
  await expect
    .poll(async () =>
      Number(await page.locator('.shipment .hero').evaluate((el) => getComputedStyle(el).opacity)),
    )
    .toBeLessThan(1)
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390)
})

test('product samples expose the API command and per-stage diagrams', async ({ page, context }) => {
  await context.grantPermissions(['clipboard-write', 'clipboard-read'])
  await page.goto('/')
  await page.getByRole('button', { name: 'Copy curl example' }).click()
  expect(await page.evaluate(() => navigator.clipboard.readText())).toContain(
    'curl "$LEADLOCK_URL/v1/proposals" -H "X-API-Key: $LEADLOCK_KEY"',
  )
  await page.getByRole('button', { name: /View sample response/ }).click()
  await expect(page.locator('.sample-window').last()).toContainText('transfer_qty: 35')
  await page.getByRole('button', { name: 'Learn from receipts' }).click()
  await expect(page.locator('.engine-flow')).toContainText('Calibrate')
})

test('scrolling advances the parcel, decision checks and reserve example', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 })
  await page.goto('/')
  await page.evaluate(() => document.fonts.ready)
  const seek = (id, progress) =>
    page.locator(id).evaluate((element, p) => {
      scrollTo({
        top:
          element.getBoundingClientRect().top +
          scrollY +
          p * (element.offsetHeight - element.firstElementChild.offsetHeight),
        behavior: 'instant',
      })
    }, progress)
  await seek('#pipeline', 0.1)
  await expect(page.locator('.pipeline-flow [aria-pressed=true]')).toHaveText('Signal parser')
  await seek('#pipeline', 0.9)
  await expect(page.locator('.pipeline-flow [aria-pressed=true]')).toHaveText('Policy & outbox')
  await seek('#architecture', 0.43)
  await expect(page.locator('.engine-flow')).toContainText('Stress test')
  const slider = page.getByLabel('Transfer units')
  await slider.focus()
  await slider.press('End')
  await expect(page.locator('.guard-demo strong')).toHaveText('Blocked')
  await slider.press('Home')
  await expect(page.locator('.guard-demo strong')).toHaveText('Reserve met')
})

test('preview keeps every workspace tab isolated from live APIs and supports the full sample workflow', async ({
  page,
}) => {
  const requests = [],
    errors = []
  page.on('pageerror', (err) => errors.push(err.message))
  page.on('request', (r) => {
    if (/\/(health|v1\/)/.test(r.url())) requests.push(r.url())
  })
  await page.goto('/preview')
  const nav = page.getByRole('navigation', { name: 'Workspace navigation' })
  const go = async (name) => nav.getByRole('link', { name, exact: true }).click()
  await expect(nav.locator('.ws-nav-link')).toHaveCount(11)
  await page.getByRole('link', { name: 'Review plan' }).click()
  await expect(page.getByLabel('Transfer quantity')).toHaveValue('35')
  await go('Control Tower')
  await page.getByLabel('Filter recent proposals').click()
  await page.getByRole('option', { name: /Blocked/ }).click()
  await expect(page.locator('.ws-recent-table tbody tr')).toHaveCount(1)
  await page.getByRole('link', { name: /PO-2026-0889/ }).click()
  await expect(page.getByRole('button', { name: 'Approve proposal' })).toBeDisabled()
  for (const name of [
    'Purchase Orders',
    'SKUs & Warehouses',
    'Suppliers',
    'Risk & Blast Radius',
    'Autonomy Policy',
    'ERP Connectors',
    'Team & API Keys',
    'Decision Queue',
  ]) {
    await go(name)
    await expect(page.locator('main .panel').first()).toBeVisible()
    await expect(page.locator('main [role=alert]')).toHaveCount(0)
  }
  await go('Inbox Triage')
  await page.getByRole('button', { name: 'Partial shipment' }).click()
  await page.getByRole('button', { name: 'Process signal' }).click()
  await page
    .getByRole('link', { name: /Open proposal #/ })
    .first()
    .click()
  await page.getByLabel('Transfer quantity').fill('60')
  await page.getByRole('button', { name: 'Approve proposal' }).click()
  await expect(page.getByText(/Donor warehouse must retain/).first()).toBeVisible()
  await page.getByLabel('Transfer quantity').fill('35')
  await page.getByRole('button', { name: 'Approve proposal' }).click()
  await expect(page.getByRole('button', { name: 'Roll back transfer' })).toBeVisible()
  await page.reload()
  await expect(page.getByRole('button', { name: 'Roll back transfer' })).toBeVisible()
  await go('Receipts & Learning')
  for (const qty of [40, 60]) {
    await page.getByRole('button', { name: 'New receipt key and form' }).click()
    await page.locator('input[name=po_number]').fill('PO-2026-0891')
    await page.locator('input[name=quantity_received]').fill(String(qty))
    await page.getByRole('button', { name: 'Record receipt', exact: true }).click()
    await expect(
      page.getByText(qty === 40 ? 'Awaiting completion' : 'Reward recorded.', { exact: true }),
    ).toBeVisible()
  }
  await go('Control Tower')
  await expect(page.locator('.tracker')).toContainText('100 received')
  page.once('dialog', (dialog) => dialog.accept())
  await page.getByRole('button', { name: 'Reset demo' }).click()
  await expect(page.locator('.tracker')).toContainText('40 in transit')
  expect(errors).toEqual([])
  expect(requests).toEqual([])
})
test('documentation highlights the section being read in both scroll directions', async ({ page }) => {
  await page.goto('/docs')
  for (const id of ['approvals', 'receipts', 'inventory-csv']) {
    await page.locator('#' + id).evaluate((el) => el.scrollIntoView({ behavior: 'instant' }))
    await expect(page.locator('.docs-sidebar [aria-current]')).toHaveAttribute('href', '#' + id)
  }
})
test('sandbox extracts text from a PDF, approves and reverses a simulated transfer', async ({
  page,
  context,
}) => {
  const slip = await context.newPage()
  await slip.setContent('<p>PO-2026-0891 shipping 40 units, remaining 60 delayed 14 days.</p>')
  const buffer = await slip.pdf()
  await slip.close()
  await page.goto('/preview/signals')
  await page.getByRole('button', { name: 'Attachment', exact: true }).click()
  await page
    .locator('input[type=file]')
    .setInputFiles({ name: 'sample.pdf', mimeType: 'application/pdf', buffer })
  await page.getByRole('button', { name: 'Process signal' }).click()
  await expect(page.getByText(/sample.pdf ·/)).toBeVisible({ timeout: 12000 })
  await page
    .getByRole('link', { name: /Open proposal #/ })
    .first()
    .click()
  await expect(page.getByLabel('Split PO quantity')).toHaveValue('60')
  await page.getByRole('button', { name: 'Approve proposal' }).click()
  await page.getByRole('button', { name: 'Roll back transfer' }).click()
  await page.getByRole('button', { name: 'Confirm rollback' }).click()
  await expect(page.locator('.dw-hero')).toContainText('rolled_back')
})
test('demo policy and team operations persist locally, keys have no live privileges', async ({ page }) => {
  await page.goto('/preview/policy')
  await page.locator('[name=budget_cap_usd]').fill('150')
  await page.getByRole('button', { name: 'Save policy' }).click()
  await expect(page.getByText('Policy saved.')).toBeVisible()
  await page.goto('/preview/proposals?id=1')
  await page.getByRole('button', { name: 'Approve proposal' }).click()
  await expect(page.getByText(/Action cost exceeds/).first()).toBeVisible()
  await page.goto('/preview/team')
  await page.getByRole('button', { name: 'Add member' }).click()
  await page.getByLabel('Full name').fill('Demo buyer')
  await page.getByLabel('Email address').fill('buyer@example.test')
  await page.getByRole('button', { name: 'Add workspace member' }).click()
  await expect(page.getByText('buyer@example.test')).toBeVisible()
  await page.getByRole('button', { name: 'Generate key' }).click()
  await page.getByLabel('Key name').fill('Sample key')
  await page.getByRole('button', { name: 'Generate API key' }).click()
  await expect(page.getByRole('dialog')).toContainText('demo_only_')
  await page.getByRole('button', { name: 'Done' }).click()
  await page.getByRole('button', { name: 'Revoke' }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Revoke' }).click()
  await expect(page.getByText('revoked', { exact: true })).toBeVisible()
})

test('first visit guides a sample delay through approval and two deliveries', async ({ page }) => {
  await page.goto('/preview')
  const tour = page.getByRole('region', { name: 'Demo walkthrough' })
  await tour.getByRole('button', { name: 'Start walkthrough' }).click()
  await expect(tour).toContainText('Step 1 of 6')
  await page.getByRole('button', { name: 'Partial shipment' }).click()
  await expect(tour).toContainText('Step 2')
  await tour.getByRole('button', { name: 'Show me' }).click()
  await expect(page.locator('[data-walk=process]')).toBeFocused()
  await page.getByRole('button', { name: 'Process signal' }).click()
  await expect(tour).toContainText('Step 3')
  await tour.getByRole('link', { name: 'Review plan' }).click()
  await expect(tour).toContainText('Step 4')
  await page.getByLabel('Transfer quantity').fill('60')
  await page.getByRole('button', { name: 'Approve proposal' }).click()
  await expect(page.getByText(/Donor warehouse must retain/).first()).toBeVisible()
  await expect(tour).toContainText('Step 4')
  await page.getByLabel('Transfer quantity').fill('35')
  await page.getByRole('button', { name: 'Approve proposal' }).click()
  await tour.getByRole('link', { name: 'Open receipts' }).click()
  await expect(tour).toContainText('Step 5')
  const record = page.getByRole('button', { name: 'Record receipt', exact: true })
  await record.click()
  await expect(tour).toContainText('Step 6')
  await page.reload()
  await expect(page.locator('input[name=quantity_received]')).toHaveValue('60')
  await record.click()
  await tour.getByRole('button', { name: 'Finish walkthrough' }).click()
  await expect(page.locator('.tracker')).toContainText('100 received')
  await page.reload()
  await expect(page.getByRole('button', { name: 'Walkthrough', exact: true })).toBeVisible()
})

test('skip persists and order status menu filters by keyboard and pointer', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/preview/orders')
  await page.getByRole('button', { name: 'Skip tour' }).click()
  await page.reload()
  await expect(page.getByRole('button', { name: 'Walkthrough', exact: true })).toBeVisible()
  const filter = page.getByRole('combobox', { name: /Order status/ })
  await filter.click()
  await page.getByRole('option', { name: /In transit/ }).click()
  await expect(page.locator('.orders-panel tbody tr')).toHaveCount(1)
  await filter.press('Home')
  await filter.press('Enter')
  await expect(page.locator('.orders-panel tbody tr')).toHaveCount(18)
  await filter.press('ArrowDown')
  await filter.press('Escape')
  await expect(filter).toHaveAttribute('aria-expanded', 'false')
})

test('phone walkthrough points to reachable actions without horizontal drift', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/preview')
  const tour = page.getByRole('region', { name: 'Demo walkthrough' })
  await tour.getByText('Start walkthrough').click()
  for (const target of ['sample', 'process', 'approve', 'receipt', 'receipt']) {
    await tour.getByText('Show me').click()
    const control = page.locator('[data-walk=' + target + ']')
    await expect(control).toBeFocused()
    await expect(control).toBeInViewport()
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390)
    await control.click()
    if (target === 'process') await tour.getByRole('link', { name: 'Review plan' }).click()
    if (target === 'approve') await tour.getByRole('link', { name: 'Open receipts' }).click()
  }
  await tour.getByText('Finish walkthrough').click()
  await expect(page.locator('.tracker')).toContainText('100 received')
})

test('shared form menus support editable lookups, keyboard selection and dialog dismissal', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/preview/orders')
  await page.getByRole('button', { name: 'Add purchase order' }).click()
  const dialog = page.getByRole('dialog')
  const field = (name) => dialog.getByRole('combobox', { name, exact: true })
  await field('SKU').fill('DSP')
  await dialog.getByRole('option', { name: /DSP-042/ }).click()
  await expect(field('SKU')).toHaveValue('DSP-042')
  await field('Status').click()
  await field('Status').press('Escape')
  await expect(dialog).toBeVisible()
  await expect(page.getByRole('listbox')).toHaveCount(0)
  await field('Status').click()
  await dialog.getByRole('option', { name: /confirmed/i }).click()
  await expect(field('Status')).toHaveText(/confirmed/i)
  await page.goto('/preview/signals')
  const connector = page.getByRole('combobox', { name: 'ERP connector' })
  await connector.click()
  await expect(page.getByRole('option', { name: /Zoho live/ })).toBeDisabled()
  await connector.press('ArrowDown')
  await connector.press('ArrowDown')
  await connector.press('Enter')
  await expect(connector).toHaveText('Generic webhook')
})

test('dependent risk dropdowns reset and submit the selected country', async ({ page }) => {
  await page.goto('/preview/risk')
  await page.getByRole('combobox', { name: 'Disruption source' }).click()
  await page.getByRole('option', { name: 'Country' }).click()
  const country = page.getByRole('combobox', { name: 'Country' })
  await expect(page.getByRole('button', { name: 'Analyze' })).toBeDisabled()
  await country.click()
  await page.getByRole('option', { name: 'China' }).click()
  await expect(country).toHaveText('China')
  await page.getByRole('button', { name: 'Analyze' }).click()
  await expect(page.getByText('SUP-SZ').first()).toBeVisible()
})

test('calendar edits local time, supports cancel and clear and stays inside the order dialog', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/preview/orders')
  await page.getByRole('button', { name: 'Add purchase order' }).click()
  const open = page.getByRole('button', { name: 'Placed at (local time)' })
  await open.click()
  const picker = page.locator('.date-menu')
  await picker.getByLabel('Next month').click()
  await picker.getByRole('button', { name: /^15 / }).click()
  await picker.getByLabel('Hours').fill('09')
  await picker.getByLabel('Minutes').fill('37')
  await picker.getByRole('button', { name: 'Apply' }).click()
  await expect(open).toContainText('09:37')
  await open.click()
  await page.keyboard.press('ArrowRight')
  await page.keyboard.press('Escape')
  await expect(open).toContainText('15 ')
  await open.click()
  await picker.getByText('Clear').click()
  await expect(open).toContainText('Select date')
  await page.goto('/preview/receipts')
  await page.getByRole('button', { name: 'Received at (local time)' }).click()
  await picker.getByLabel('Hours').fill('25')
  await expect(picker.getByText('Apply')).toBeDisabled()
  await picker.getByText('Now').click()
  await picker.getByText('Apply').click()
  await expect(page.locator('[name=received_at]')).toHaveValue(/T\d\d:\d\d$/)
})

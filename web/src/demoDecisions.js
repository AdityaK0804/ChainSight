const now = () => new Date().toISOString()
const signature = (p) => 'demo-' + p.id + '-v' + p.plan_version
const itemFor = (db, o) => db.skus.find((s) => s.sku === o.sku)
const cost = (plan, backup) =>
  (plan.transfer_qty ? 45 + 0.8 * plan.transfer_qty : 0) +
  (backup?.unit_cost_delta || 0) * plan.split_qty +
  (plan.expedite ? 380 : 0)

export function trace(db, p, stage, extra = {}) {
  db.traces.push({
    id: db.traces.length + 1,
    proposal_id: p.id,
    stage,
    created_at: now(),
    actor_email: 'owner@example.test',
    model_version: 'demo-simulation',
    feature_schema_version: 'sample-v1',
    proposal_snapshot: structuredClone(p.plan),
    input_snapshot: { backup_supplier: itemFor(db, p)?.backup_suppliers[0] },
    ...extra,
  })
}
function permissions(plan, blocked = false, auto = false) {
  const mode = blocked ? 'blocked' : auto ? 'auto_allowed' : 'requires_approval'
  return {
    transfer: plan.transfer_qty ? mode : 'none',
    split_po: plan.split_qty ? mode : 'none',
    expedite: plan.expedite ? mode : 'none',
  }
}

export function createProposal(db, order, remaining, status = 'pending_approval') {
  const sku = itemFor(db, order)
  if (!sku) throw Error('Add this SKU before processing a disruption.')
  const donor = Object.keys(sku.warehouse_balances).find((w) => w !== order.target_warehouse)
  const backup = sku.backup_suppliers[0]
  const blocked = status === 'blocked',
    auto = status === 'auto_executed'
  const transfer = blocked
    ? 35
    : Math.max(0, Math.min(remaining ? 35 : 10, (sku.warehouse_balances[donor] || 0) - 30))
  const split = remaining && backup ? Math.min(backup.max_qty, Math.max(remaining, backup.moq)) : 0
  const plan = {
    transfer_qty: transfer,
    split_qty: split,
    expedite: !transfer && !split,
    donor_warehouse: donor,
    target_warehouse: order.target_warehouse,
    donor_min_reserve_applied: 30,
    simulation_engine: 'demo_scenario',
    target_stockout_prob_before: 0.55,
    target_stockout_prob_after: 0.09,
    donor_stockout_prob_after: blocked ? 0.8 : 0.04,
    constraint_violations: blocked ? ['Donor stock would fall below 30 units.'] : [],
  }
  plan.direct_action_cost_usd = cost(plan, backup)
  plan.do_nothing_cost_usd = plan.direct_action_cost_usd + 3640
  const p = {
    id: db.proposals.length + 1,
    po_number: order.po_number,
    sku: order.sku,
    status,
    plan_version: 1,
    plan,
    unit_price: order.unit_price,
    execution_status: auto ? 'succeeded' : status === 'execution_failed' ? 'failed' : 'not_started',
    bandit_arm: 'balanced',
    critic_verdict: blocked ? 'BLOCKED' : 'VERIFIED',
    policy_tier: blocked ? 'BLOCKED' : auto ? 'TIER_0_AUTO' : 'TIER_1_APPROVAL',
    policy_reasons: blocked
      ? plan.constraint_violations
      : auto
        ? ['Within demo transfer limits.']
        : ['Buyer review required for this sample disruption.'],
    action_permissions: permissions(plan, blocked, auto),
    expected_savings_usd: 3640,
    erp_writebacks: [],
    critic_trace: [
      {
        iteration: 1,
        status: blocked ? 'BLOCKED' : 'VERIFIED',
        nominal_target_stockout_prob: 0.09,
        surge_donor_stockout_prob: plan.donor_stockout_prob_after,
        tail_target_stockout_prob: 0.19,
        critic_action: 'Illustrative demand and delay scenarios.',
      },
    ],
  }
  p.approval_signature = signature(p)
  trace(db, p, 'proposal_created')
  if (auto && plan.transfer_qty) {
    sku.warehouse_balances[donor] -= plan.transfer_qty
    sku.warehouse_balances[order.target_warehouse] += plan.transfer_qty
  }
  if (auto || status === 'execution_failed') {
    p.erp_writebacks.push({
      connector: 'standalone_csv',
      operation: 'warehouse_transfer',
      ok: auto,
      simulated: true,
    })
    trace(db, p, auto ? 'auto_executed' : 'execution_failed')
  }
  return p
}

function block(p, reasons) {
  p.policy_tier = 'BLOCKED'
  p.status = 'blocked'
  p.critic_verdict = 'BLOCKED'
  p.critic_trace[0].status = 'BLOCKED'
  p.plan.constraint_violations = p.policy_reasons = reasons
  p.action_permissions = permissions(p.plan, true)
}
export function ingest(db, b, health) {
  const previous = b.idempotency_key && db.signals.find((s) => s.key === b.idempotency_key)
  if (previous) return { ...previous, signal_id: previous.id, idempotent_replay: true }
  const attachment = b.attachment_text || ''
  const text = (b.raw_text || b.email_body || '') + ' ' + attachment
  const order = [...db.orders]
    .sort((a, b) => b.po_number.length - a.po_number.length)
    .find((o) => text.toUpperCase().includes(o.po_number.toUpperCase()))
  const injection = /ignore (all |the )?(previous |prior )?instructions|override system/i.test(text)
  const delay = text.match(/(\d+)\s*(days?|weeks?)/i)
  const shipped = Number(text.match(/(?:shipping|ship|shipped)\s+(\d+)/i)?.[1] || 0)
  const remaining = Number(
    text.match(/remaining\s+(\d+)/i)?.[1] || Math.max(0, (order?.quantity || 0) - shipped),
  )
  const price = Number(text.match(/to\s*\$(\d+\.?\d*)/i)?.[1])
  const event = injection
    ? 'ambiguous'
    : shipped
      ? 'partial_shipment'
      : /delay|late/i.test(text)
        ? 'delay'
        : /cancel/i.test(text)
          ? 'cancellation'
          : price
            ? 'price_hike'
            : /confirm|on schedule/i.test(text)
              ? 'confirmation'
              : 'ambiguous'
  const parsed = {
    po_number: order?.po_number,
    event_type: event,
    eta_slip_days: delay ? Number(delay[1]) * (/^week/i.test(delay[2]) ? 7 : 1) : 0,
    partial_shipped_qty: shipped || null,
    delayed_remaining_qty: shipped ? remaining : null,
    new_unit_price: price || null,
    unit_price_delta: price && order ? price - order.unit_price : null,
    extraction_confidence: injection || !order ? 0 : 0.98,
    prompt_injection_detected: injection,
    parser_backend: 'demo_rules',
    needs_human_clarification: !order || injection || event === 'ambiguous',
  }
  const entry = {
    id: db.signals.length + 1,
    key: b.idempotency_key,
    sender_email: b.sender_email,
    created_at: now(),
    parsed,
    ...parsed,
  }
  if (order && !injection && !['ambiguous', 'confirmation'].includes(event)) {
    if (['delivered', 'cancelled'].includes(order.status)) throw Error('Choose an open PO or reset the demo.')
    const p = createProposal(db, order, shipped ? remaining : 0)
    const failures = violations(db, p, p.plan)
    if (failures.length) {
      block(p, failures)
      trace(db, p, 'blocked')
    } else if (
      !price &&
      event === 'delay' &&
      health.safe_for_autonomy &&
      db.policy.auto_execute_enabled &&
      p.plan.transfer_qty &&
      !p.plan.split_qty &&
      p.plan.transfer_qty <= db.policy.max_auto_transfer_units &&
      p.plan.direct_action_cost_usd <= db.policy.max_auto_transfer_cost_usd &&
      parsed.extraction_confidence >= db.policy.min_signal_confidence
    ) {
      execute(db, p, b.connector, true)
    }
    for (const prior of db.proposals.filter(
      (x) => x.po_number === order.po_number && x.status === 'pending_approval',
    )) {
      prior.status = 'rejected'
      prior.policy_reasons = ['Superseded by a newer supplier update.']
      trace(db, prior, 'superseded')
    }
    db.proposals.unshift(p)
    entry.proposal_id = p.id
    entry.status = p.status
    order.status = shipped ? 'in_transit' : 'delayed'
    order.demoShipped = shipped
    order.demoDelay = parsed.eta_slip_days
  }
  if (order && event === 'confirmation' && !['cancelled', 'delivered'].includes(order.status)) {
    order.status = 'confirmed'
    order.demoDelay = 0
    order.demoShipped = 0
  }
  db.signals.unshift(entry)
  return {
    ...entry,
    signal_id: entry.id,
    attachment_filename: b.attachment_filename,
    attachment_chars_extracted: attachment.length,
  }
}

function violations(db, p, plan) {
  const errors = [],
    item = itemFor(db, p),
    backup = item?.backup_suppliers[0]
  const order = db.orders.find((o) => o.po_number === p.po_number)
  if (!item || order?.sku !== p.sku || ['delivered', 'cancelled'].includes(order?.status))
    return ['Order or inventory changed. Generate a fresh proposal.']
  if (plan.transfer_qty && (item.warehouse_balances[plan.donor_warehouse] || 0) - plan.transfer_qty < 30)
    errors.push('Donor warehouse must retain at least 30 units.')
  if (plan.split_qty && (!backup || plan.split_qty < backup.moq || plan.split_qty > backup.max_qty))
    errors.push('Split order falls outside the backup supplier minimum or capacity.')
  if (cost(plan, backup) > db.policy.budget_cap_usd) errors.push('Action cost exceeds the policy budget.')
  if (!plan.transfer_qty && !plan.split_qty && !plan.expedite) errors.push('Choose at least one action.')
  return errors
}
function execute(db, p, connector = 'standalone_csv', auto = false) {
  const plan = p.plan,
    balances = itemFor(db, p).warehouse_balances
  if (plan.transfer_qty) {
    balances[plan.donor_warehouse] -= plan.transfer_qty
    balances[plan.target_warehouse] = (balances[plan.target_warehouse] || 0) + plan.transfer_qty
  }
  for (const [operation, quantity] of [
    ['warehouse_transfer', plan.transfer_qty],
    ['split_po', plan.split_qty],
    ['expedite', Number(plan.expedite)],
  ]) {
    if (quantity) p.erp_writebacks.push({ operation, quantity, connector, ok: true, simulated: true })
  }
  if (plan.split_qty) {
    const o = db.orders.find((o) => o.po_number === p.po_number)
    const backup = itemFor(db, p).backup_suppliers[0]
    db.orders.push({
      ...o,
      id: Math.max(...db.orders.map((x) => x.id)) + 1,
      po_number: o.po_number + '-S' + p.id,
      supplier_code: backup.supplier_id,
      quantity: plan.split_qty,
      received_quantity: 0,
      remaining_quantity: plan.split_qty,
      status: 'open',
      unit_price: o.unit_price + backup.unit_cost_delta,
      eta_days_from_now: backup.lead_time_days,
    })
  }
  p.status = auto ? 'auto_executed' : 'approved'
  if (auto) {
    p.policy_tier = 'TIER_0_AUTO'
    p.policy_reasons = ['Within demo transfer limits.']
  }
  p.action_permissions = permissions(plan, false, auto)
  p.execution_status = 'succeeded'
  trace(db, p, auto ? 'auto_executed' : 'approval_executed', {
    erp_result: structuredClone(p.erp_writebacks),
  })
  return p
}
export function decide(db, p, action, b) {
  if (p.status === 'blocked' || p.policy_tier === 'BLOCKED') throw Error('This proposal is blocked.')
  if (action === 'rollback' && ['approved', 'auto_executed'].includes(p.status) && p.plan.transfer_qty) {
    const plan = p.plan,
      balances = itemFor(db, p).warehouse_balances
    if (!(balances[plan.target_warehouse] >= plan.transfer_qty))
      throw Error('Insufficient stock to reverse the transfer.')
    balances[plan.target_warehouse] -= plan.transfer_qty
    balances[plan.donor_warehouse] += plan.transfer_qty
    p.status = 'rolled_back'
    p.execution_status = 'rolled_back'
    p.erp_writebacks.push({
      operation: 'reverse_transfer',
      quantity: plan.transfer_qty,
      ok: true,
      simulated: true,
    })
    trace(db, p, 'transfer_rolled_back')
    return p
  }
  const retry = action === 'retry-execution' && p.status === 'execution_failed'
  if (
    !retry &&
    (action !== 'decide' ||
      p.status !== 'pending_approval' ||
      b.expected_plan_version !== p.plan_version ||
      b.expected_approval_signature !== p.approval_signature)
  )
    throw Error('This plan is no longer current. Refresh the queue.')
  if (b.decision === 'rejected') {
    p.status = 'rejected'
    db.suppliers.find(
      (s) => s.supplier_code === db.orders.find((o) => o.po_number === p.po_number).supplier_code,
    ).rejections_count++
    trace(db, p, 'rejected')
    return p
  }
  const plan = {
    ...p.plan,
    transfer_qty: b.edited_transfer_qty ?? p.plan.transfer_qty,
    split_qty: b.edited_split_qty ?? p.plan.split_qty,
    expedite: b.edited_expedite ?? p.plan.expedite,
  }
  const errors = violations(db, p, plan)
  if (errors.length) {
    trace(db, p, 'revalidation_rejected', { constraints_snapshot: errors })
    return { conflict: { message: 'Demo revalidation rejected this plan.', constraint_violations: errors } }
  }
  const order = db.orders.find((o) => o.po_number === p.po_number)
  plan.direct_action_cost_usd = cost(plan, itemFor(db, p).backup_suppliers[0])
  if (order.unit_price !== p.unit_price || (p.confirming && !b.confirm_price_change)) {
    p.unit_price = order.unit_price
    p.confirming = true
    p.plan_version++
    p.approval_signature = signature(p)
    trace(db, p, 'revalidation_price_changed')
    return {
      conflict: {
        message: 'Order price changed.',
        new_plan_version: p.plan_version,
        new_approval_signature: p.approval_signature,
        new_direct_action_cost_usd: plan.direct_action_cost_usd,
      },
    }
  }
  p.plan = plan
  p.expected_savings_usd = plan.do_nothing_cost_usd - plan.direct_action_cost_usd
  return execute(db, p, b.connector)
}

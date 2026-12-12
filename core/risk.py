"""Score one workspace and reconcile machine-generated alert episodes."""
from collections import Counter

from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Count, F
from django.utils import timezone

from .ml_engine import _get_country_risk, predict_order_delay_risk, stockout_scores
from .models import InventoryItem, Order, RiskAlert, open_orders, delayed_orders


@transaction.atomic
def score_workspace(owner):
    User.objects.select_for_update().get(pk=owner.pk)
    now = timezone.now()
    today = timezone.localdate(now)
    orders = list(Order.objects.filter(open_orders(), owner=owner).select_related(
        'supplier', 'item').prefetch_related('receipts').annotate(late=delayed_orders()))
    items = list(InventoryItem.objects.filter(owner=owner).select_related('supplier'))
    pending = Counter(o.item_id for o in orders if not o.late)
    incoming = Counter()
    for order in orders:
        incoming[order.item_id] += order.remaining_quantity
    delays = dict(Order.objects.filter(
        owner=owner, status='delivered', actual_delivery__gt=F('expected_delivery')
    ).order_by().values_list('supplier_id').annotate(count=Count('pk')))
    active = set()
    created = 0

    def flag(kind, item, supplier, critical, title, message, order=None):
        nonlocal created
        key = f'{kind}:{order.pk if order else item.pk}'
        active.add(key)
        _, new = RiskAlert.objects.update_or_create(
            owner=owner, active_key=key, defaults=dict(
                alert_type=kind, related_item=item, related_supplier=supplier,
                related_order=order, severity='critical' if critical else 'warning',
                title=title[:200], message=message,
            ),
        )
        created += int(new)

    for order in orders:
        supplier = order.supplier
        days = (order.expected_delivery - today).days
        late = order.late
        probability, label = predict_order_delay_risk(
            supplier.lead_time_days, supplier.on_time_delivery_rate, supplier.average_delay_days,
            order.quantity, days, delays.get(supplier.pk, 0), _get_country_risk(supplier.country),
        )
        order.delay_risk_score = 1 if late else round(probability, 3)
        if order.initial_risk is None and not late and days > 0 and not order.received_quantity:
            order.initial_risk = order.delay_risk_score
            order.original_promise = order.expected_delivery
        if late or label != 'low':
            detail = 'Delivery delayed' if late else f'{probability:.0%} estimated delay risk'
            flag('delay', order.item, supplier, late or label == 'high',
                 f'{order.item.name} · {order.order_number}',
                 f'{detail}. Expected {order.expected_delivery:%b %d, %Y} from {supplier.name}.', order)

    def features(item):
        supplier = item.supplier
        lead = supplier.lead_time_days if supplier else 7
        consumption = max(1, item.reorder_quantity / max(lead, 1) * .5)
        return (
            item.current_stock, item.reorder_point, lead, consumption,
            supplier.on_time_delivery_rate if supplier else .8, pending[item.pk],
        )

    for item, score in zip(items, stockout_scores([features(item) for item in items]), strict=True):
        supplier = item.supplier
        item.stockout_risk_score = 1 if item.current_stock == 0 else round(score, 3)
        item.last_risk_updated = now
        if score >= .5 or item.stock_status != 'ok':
            flag('stockout', item, supplier, not item.current_stock or score >= .75,
                 item.name, f'{item.current_stock:,} on hand, {incoming[item.pk]:,} on order. '
                 f'Reorder point is {item.reorder_point:,} units.')

    Order.objects.bulk_update(orders, ['delay_risk_score', 'initial_risk', 'original_promise'])
    InventoryItem.objects.bulk_update(items, ['stockout_risk_score', 'last_risk_updated'])
    RiskAlert.objects.filter(owner=owner, active_key__isnull=False).exclude(
        active_key__in=active).update(active_key=None, is_resolved=True)
    return dict(items_scored=len(items), orders_scored=len(orders), alerts_created=created)

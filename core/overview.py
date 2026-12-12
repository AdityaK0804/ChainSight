from datetime import timedelta
from statistics import mean

from django.db.models import F, Prefetch, Sum
from django.utils import timezone

from .models import InventoryItem, Order, RiskAlert, delayed_orders, open_orders


def order_projection(orders):
    """Trailing seven-day order volume, with a four-week weekday baseline."""
    today = timezone.localdate()
    daily = dict(orders.exclude(status='cancelled').filter(
        order_date__range=(today - timedelta(days=34), today)
    ).order_by().values_list('order_date').annotate(units=Sum('quantity')))
    if not daily:
        return None
    dates = [today + timedelta(days=i) for i in range(-34, 15)]
    history = dates[7:35]
    weekday_mean = {
        i: mean(daily.get(day, 0) for day in history if day.weekday() == i)
        for i in range(7)
    }
    for day in dates[-14:]:
        daily[day] = weekday_mean[day.weekday()]
    return {
        'labels': [day.strftime('%b %d') for day in dates[7:]],
        'units': [round(sum(daily.get(day - timedelta(days=j), 0) for j in range(7)))
                  for day in dates[7:]],
    }


def inventory_with_incoming(owner):
    incoming = Order.objects.filter(open_orders(), owner=owner).order_by(
        'expected_delivery', 'pk').prefetch_related('receipts')
    return InventoryItem.objects.filter(owner=owner).select_related('supplier').prefetch_related(
        Prefetch('orders', queryset=incoming, to_attr='incoming')
    )


def delivery_week(orders, today):
    """Upcoming purchase orders by promised date. A late order has no reliable arrival day."""
    days = [today + timedelta(days=i) for i in range(7)]
    totals = {day: dict(date=day, units=0, count=0) for day in days}
    for order in orders.filter(expected_delivery__range=(days[0], days[-1])).exclude(delayed_orders()):
        target = totals[order.expected_delivery]
        target['units'] += order.remaining_quantity
        target['count'] += 1
    peak = max(day['units'] for day in totals.values()) or 1
    for day in totals.values():
        day['height'] = round(100 * day['units'] / peak)
    return list(totals.values())


def overview(owner):
    items = inventory_with_incoming(owner)
    stock = items.filter(current_stock__lte=F('reorder_point')).order_by('current_stock', 'name', 'pk')
    active = Order.objects.filter(open_orders(), owner=owner).select_related(
        'supplier', 'item').prefetch_related('receipts')
    late = active.filter(delayed_orders()).order_by('expected_delivery', 'pk')
    alerts = RiskAlert.objects.filter(owner=owner, is_resolved=False)
    week = delivery_week(active, timezone.localdate())
    return dict(
        total_products=items.count(), stock=stock[:7], low_count=stock.count(),
        active_orders=active.count(), delayed=late.count(), late=late[:4],
        week=week, expected=sum(day['count'] for day in week),
        critical=alerts.filter(severity='critical').count(),
    )

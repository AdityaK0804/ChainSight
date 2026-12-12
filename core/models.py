"""
ChainSight Core Models
Supply chain risk management data models.
"""

import uuid

from django.core.exceptions import ValidationError
from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone


class Profile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='profile')
    company_name = models.CharField(max_length=200)
    role = models.CharField(max_length=40)
    team_size = models.CharField(max_length=20)
    country = models.CharField(max_length=100)
    is_demo = models.BooleanField(default=False, db_index=True)


class OwnedRecord(models.Model):
    # Legacy rows stay unassigned until an administrator identifies their owner.
    owner = models.ForeignKey(User, on_delete=models.CASCADE, null=True)

    class Meta:
        abstract = True

    def clean(self):
        super().clean()
        for field in self._meta.fields:
            if field.is_relation and field.related_model is not User and getattr(self, field.attname):
                if getattr(self, field.name).owner_id != self.owner_id:
                    raise ValidationError({field.name: 'Choose a record from the same workspace.'})


class Supplier(OwnedRecord):
    """A supplier/vendor providing goods to the supply chain."""

    RELIABILITY_CHOICES = [
        ('high', 'High'),
        ('medium', 'Medium'),
        ('low', 'Low'),
    ]

    name = models.CharField(max_length=255)
    country = models.CharField(max_length=100)
    contact_email = models.EmailField()
    reliability_rating = models.CharField(
        max_length=10, choices=RELIABILITY_CHOICES, default='medium'
    )
    lead_time_days = models.PositiveIntegerField(default=7)
    on_time_delivery_rate = models.FloatField(
        default=0.85,
        help_text="Fraction 0.0–1.0 representing on-time delivery percentage."
    )
    average_delay_days = models.FloatField(default=0.0)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return f"{self.name} ({self.country})"

    @property
    def risk_level(self):
        if self.on_time_delivery_rate >= 0.9 and self.average_delay_days <= 1:
            return 'low'
        elif self.on_time_delivery_rate >= 0.75 and self.average_delay_days <= 3:
            return 'medium'
        return 'high'


class InventoryItem(OwnedRecord):
    """A product or material tracked in inventory."""

    CATEGORY_CHOICES = [
        ('raw_material', 'Raw Material'),
        ('component', 'Component'),
        ('finished_good', 'Finished Good'),
        ('packaging', 'Packaging'),
    ]

    name = models.CharField(max_length=255)
    sku = models.CharField(max_length=50, db_index=True)
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES)
    supplier = models.ForeignKey(
        Supplier, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='inventory_items'
    )
    current_stock = models.PositiveIntegerField(default=0)
    reorder_point = models.PositiveIntegerField(default=50)
    reorder_quantity = models.PositiveIntegerField(default=200)
    unit_cost = models.DecimalField(max_digits=10, decimal_places=2)
    stockout_risk_score = models.FloatField(default=0.0)
    last_risk_updated = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']

        constraints = [models.UniqueConstraint(fields=['owner', 'sku'], name='workspace_sku')]

    def __str__(self):
        return f"{self.sku} — {self.name}"

    @property
    def stock_status(self):
        if self.current_stock == 0:
            return 'out_of_stock'
        elif self.current_stock <= self.reorder_point:
            return 'low'
        return 'ok'

    def outstanding_orders(self):
        incoming = getattr(self, 'incoming', None)
        if incoming is None:
            if not self.pk:
                return 0
            incoming = self.orders.filter(open_orders(), owner_id=self.owner_id).prefetch_related('receipts')
        return incoming

    @property
    def incoming_units(self):
        return sum(order.remaining_quantity for order in self.outstanding_orders())

    @property
    def scheduled_units(self):
        return sum(order.remaining_quantity for order in self.outstanding_orders()
                   if not order.is_overdue and order.status != 'delayed')

    @property
    def needs_order(self):
        return self.current_stock + self.scheduled_units <= self.reorder_point

    @property
    def stock_value(self):
        return float(self.unit_cost) * self.current_stock


class Order(OwnedRecord):
    """A purchase order placed with a supplier."""

    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('confirmed', 'Confirmed'),
        ('in_transit', 'In Transit'),
        ('delayed', 'Delayed'),
        ('delivered', 'Delivered'),
        ('cancelled', 'Cancelled'),
    ]

    order_number = models.CharField(max_length=50, db_index=True)
    supplier = models.ForeignKey(
        Supplier, on_delete=models.CASCADE, related_name='orders'
    )
    item = models.ForeignKey(
        InventoryItem, on_delete=models.CASCADE, related_name='orders'
    )
    quantity = models.PositiveIntegerField()
    unit_price = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default='pending')
    order_date = models.DateField(default=timezone.localdate)
    expected_delivery = models.DateField()
    actual_delivery = models.DateField(null=True, blank=True)
    delay_risk_score = models.FloatField(default=0.0)
    initial_risk = models.FloatField(null=True, editable=False)
    original_promise = models.DateField(null=True, editable=False)
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='orders'
    )
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

        constraints = [models.UniqueConstraint(fields=['owner', 'order_number'], name='workspace_order')]

    def __str__(self):
        return f"{self.order_number} — {self.item.sku}"

    @property
    def received_quantity(self):
        # Historical delivered orders predate receipt tracking. Never apply their stock again.
        if self.status == 'delivered':
            return self.quantity
        return sum(r.quantity for r in self.receipts.all())

    @property
    def remaining_quantity(self):
        return 0 if self.status == 'cancelled' else self.quantity - self.received_quantity

    @property
    def total_value(self):
        return self.quantity * self.unit_price

    @property
    def is_overdue(self):
        if self.status in ('delivered', 'cancelled'):
            return False
        return timezone.localdate() > self.expected_delivery

    @property
    def delay_days(self):
        if self.actual_delivery and self.expected_delivery:
            delta = (self.actual_delivery - self.expected_delivery).days
            return max(0, delta)
        if self.is_overdue:
            return (timezone.localdate() - self.expected_delivery).days
        return 0


class Receipt(models.Model):
    """A single stock increase recorded against an inbound order."""
    order = models.ForeignKey(Order, related_name='receipts', on_delete=models.CASCADE)
    token = models.UUIDField(editable=False)
    quantity = models.PositiveIntegerField()
    stock_after = models.PositiveIntegerField()
    warehouse = models.ForeignKey('Warehouse', null=True, blank=True, on_delete=models.RESTRICT)
    received_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL)
    reference = models.CharField(max_length=120, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-pk']
        constraints = [
            models.UniqueConstraint(fields=['order', 'token'], name='unique_receipt_submission'),
            models.CheckConstraint(condition=models.Q(quantity__gt=0), name='positive_receipt'),
        ]


def priority_rank():
    return models.Case(models.When(severity='critical', then=0),
                       models.When(severity='warning', then=1), default=2)


def open_orders():
    return ~models.Q(status__in=['cancelled', 'delivered'])


def delayed_orders():
    return open_orders() & (
        models.Q(status='delayed') | models.Q(expected_delivery__lt=timezone.localdate())
    )


class RiskAlert(OwnedRecord):
    """An actionable risk alert generated by the ML engine or manually."""

    ALERT_TYPE_CHOICES = [
        ('stockout', 'Stockout Risk'),
        ('delay', 'Delivery Delay'),
        ('supplier', 'Supplier Risk'),
        ('cost', 'Cost Anomaly'),
    ]

    SEVERITY_CHOICES = [
        ('info', 'Info'),
        ('warning', 'Warning'),
        ('critical', 'Critical'),
    ]

    alert_type = models.CharField(max_length=15, choices=ALERT_TYPE_CHOICES)
    severity = models.CharField(max_length=10, choices=SEVERITY_CHOICES)
    title = models.CharField(max_length=200)
    message = models.TextField()
    related_order = models.ForeignKey(
        Order, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='alerts'
    )
    related_item = models.ForeignKey(
        InventoryItem, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='alerts'
    )
    related_supplier = models.ForeignKey(
        Supplier, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='alerts'
    )
    # Acknowledging a risk keeps its key until the condition clears.
    active_key = models.CharField(max_length=80, null=True, blank=True, unique=True, editable=False)
    is_resolved = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"[{self.severity}] {self.title}"

class Membership(models.Model):
    ROLES = [('viewer', 'Viewer'), ('editor', 'Editor')]
    owner = models.ForeignKey(User, related_name='team', on_delete=models.CASCADE)
    member = models.ForeignKey(User, null=True, related_name='memberships', on_delete=models.CASCADE)
    email = models.EmailField()
    role = models.CharField(max_length=6, choices=ROLES)
    code = models.UUIDField(default=uuid.uuid4, unique=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['owner', 'email'], name='unique_invited_address'),
            models.UniqueConstraint(fields=['owner', 'member'], name='unique_teammate'),
        ]


class Warehouse(models.Model):
    owner = models.ForeignKey(User, on_delete=models.CASCADE)
    name = models.CharField(max_length=70)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ['name']
        constraints = [models.UniqueConstraint(fields=['owner', 'name'], name='workspace_location')]


class Balance(models.Model):
    warehouse = models.ForeignKey(Warehouse, on_delete=models.CASCADE)
    item = models.ForeignKey(InventoryItem, related_name='balances', on_delete=models.CASCADE)
    quantity = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['item', 'warehouse'], name='location_product')]


class Movement(models.Model):
    item = models.ForeignKey(InventoryItem, on_delete=models.CASCADE)
    source = models.ForeignKey(Warehouse, null=True, related_name='+', on_delete=models.CASCADE)
    destination = models.ForeignKey(Warehouse, null=True, related_name='+', on_delete=models.CASCADE)
    quantity = models.PositiveIntegerField()
    actor = models.ForeignKey(User, null=True, on_delete=models.SET_NULL)
    token = models.UUIDField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['item', 'token'], name='unique_movement')]


class SupplierMessage(models.Model):
    order = models.ForeignKey(Order, related_name='emails', on_delete=models.CASCADE)
    actor = models.ForeignKey(User, null=True, on_delete=models.SET_NULL)
    recipient = models.EmailField()
    body = models.TextField()
    token = models.UUIDField()
    status = models.CharField(max_length=16, default='pending')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['order', 'token'], name='unique_supplier_message')]


class DailyActivity(models.Model):
    day = models.DateField(default=timezone.localdate, unique=True)
    visits = models.PositiveIntegerField(default=0)
    demos = models.PositiveIntegerField(default=0)
    signups = models.PositiveIntegerField(default=0)
    first_orders = models.PositiveIntegerField(default=0)


class RequestWindow(models.Model):
    key = models.CharField(max_length=100, primary_key=True)
    started = models.DateTimeField(default=timezone.now, db_index=True)
    count = models.PositiveIntegerField(default=0)

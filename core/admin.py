"""
ChainSight Admin Configuration
"""

from django.contrib import admin
from .models import Supplier, InventoryItem, Order, RiskAlert, Profile, DailyActivity

class PlatformReadOnly(admin.ModelAdmin):
    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


admin.site.register(Profile, PlatformReadOnly)


@admin.register(Supplier)
class SupplierAdmin(PlatformReadOnly):
    list_display = ['owner', 'name', 'country', 'reliability_rating', 'on_time_delivery_rate', 'is_active']
    list_filter = ['reliability_rating', 'is_active', 'country']
    search_fields = ['name', 'country']


@admin.register(InventoryItem)
class InventoryItemAdmin(PlatformReadOnly):
    list_display = ['owner', 'sku', 'name', 'category', 'current_stock', 'reorder_point', 'stock_status', 'stockout_risk_score']
    list_filter = ['category']
    search_fields = ['sku', 'name']

    @admin.display(description='Status')
    def stock_status(self, obj):
        return obj.stock_status


@admin.register(Order)
class OrderAdmin(PlatformReadOnly):
    list_display = ['owner', 'order_number', 'item', 'supplier', 'status', 'quantity', 'expected_delivery', 'delay_risk_score']
    list_filter = ['status']
    search_fields = ['order_number', 'item__sku']
    date_hierarchy = 'order_date'


@admin.register(RiskAlert)
class RiskAlertAdmin(PlatformReadOnly):
    list_display = ['owner', 'title', 'alert_type', 'severity', 'is_resolved', 'created_at']
    list_filter = ['alert_type', 'severity', 'is_resolved']

@admin.register(DailyActivity)
class DailyActivityAdmin(PlatformReadOnly):
    list_display = ('day', 'visits', 'demos', 'signups', 'first_orders')
    ordering = ('-day',)

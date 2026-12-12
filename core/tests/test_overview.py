from datetime import timedelta

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from core.models import InventoryItem, Order, Receipt, Supplier
from core.overview import overview


class OverviewTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("buyer")
        self.client.force_login(self.owner)
        self.today = timezone.localdate()

    def product(self):
        self.supplier = Supplier.objects.create(owner=self.owner, name="Mill")
        self.item = InventoryItem.objects.create(
            owner=self.owner, supplier=self.supplier, sku="F1", name="Frame",
            category="component", current_stock=4, reorder_point=10, unit_cost=1,
        )

    def order(self, days=0, status="confirmed", quantity=10):
        return Order.objects.create(
            owner=self.owner, supplier=self.supplier, item=self.item, status=status,
            order_number=f"PO-{Order.objects.count()}", quantity=quantity, unit_price=1,
            expected_delivery=self.today + timedelta(days=days),
        )

    def test_first_visit_is_one_choice(self):
        response = self.client.get("/dashboard/")
        self.assertContains(response, "Add product")
        self.assertNotContains(response, "Run analysis")
        self.assertNotContains(response, "<table")
        self.assertNotContains(response, "Order forecast")

    def test_incoming_does_not_inflate_stock_or_prompt_a_duplicate_order(self):
        self.product()
        order = self.order()
        self.order(status="cancelled")
        self.order(status="delivered")
        self.order(days=2, quantity=5)
        Receipt.objects.create(order=order, token="00000000-0000-0000-0000-000000000001",
                               quantity=3, stock_after=4)
        response = self.client.get("/dashboard/")
        self.assertEqual(self.item.incoming_units, 12)
        row = response.context["stock"][0]
        self.assertEqual((row.current_stock, row.incoming_units), (4, 12))
        self.assertNotContains(response, f"/manage/orders/?product={self.item.pk}")
        self.assertContains(response, f"/orders/{order.pk}/receive/")
        self.assertEqual(response.context["week"][0]["units"], 7)
        self.assertEqual(response.context["week"][2]["units"], 5)

    def test_single_definition_of_late_and_day_boundaries(self):
        self.product()
        self.order(-1, "in_transit")
        self.order(1, "delayed")
        self.order(-2, "delivered")
        self.order(-3, "cancelled")
        self.order(6)
        self.order(7)
        result = overview(self.owner)
        self.assertEqual(result["delayed"], 2)
        self.assertEqual(sum(d["count"] for d in result["week"]), 1)
        self.assertEqual(self.client.get("/orders/?status=late").context["page_obj"].paginator.count, 2)
        self.assertEqual(self.client.get("/api/dashboard/stats/").json()["delayed_orders"], 2)
        self.assertEqual(self.client.get("/suppliers/").context["page_obj"][0].delayed_count, 2)
        due = (self.today + timedelta(days=6)).isoformat()
        self.assertEqual(self.client.get("/orders/", {"due": due}).context["page_obj"].paginator.count, 1)

    def test_low_stock_without_incoming_has_reorder_action(self):
        self.product()
        response = self.client.get("/dashboard/")
        self.assertContains(response, f"/manage/orders/?product={self.item.pk}")
        self.assertNotContains(response, "Recent orders")

    def test_first_order_preserves_product_through_supplier_setup(self):
        start = self.client.get("/manage/orders/")
        self.assertContains(start, "/manage/products/?for_order=1")
        self.assertNotContains(start, "Save order")
        result = self.client.post("/manage/products/?for_order=1", dict(
            name="Hinges", sku="H9", category="component", current_stock=4,
            reorder_point=10, reorder_quantity=100, unit_cost="2.50"))
        item = InventoryItem.objects.get(owner=self.owner)
        target = f"/manage/orders/?product={item.pk}"
        self.assertRedirects(result, target)
        link = f"/manage/suppliers/?for_order=1&product={item.pk}"
        self.assertContains(self.client.get(target), link.replace("&", "&amp;"))
        result = self.client.post(link, dict(
            name="Metalworks", country="India", contact_email="mill@example.com", is_active="on",
            lead_time_days=7, reliability_rating="medium", on_time_delivery_rate=85,
            average_delay_days=0), follow=True)
        initial = result.context["form"].initial
        self.assertEqual(initial["item"], item)
        self.assertEqual(initial["supplier"], Supplier.objects.get(owner=self.owner))
        self.assertEqual(initial["quantity"], 100)
        self.assertEqual(initial["expected_delivery"], self.today + timedelta(days=7))
        self.assertFalse(Order.objects.exists())

    def test_order_setup_rejects_unowned_or_invalid_links(self):
        self.product()
        user = User.objects.create_user("other")
        other = Supplier.objects.create(owner=user, name="Foreign")
        for query in (f"supplier={other.pk}", "product=abc", "product=" + "9" * 100):
            self.assertEqual(self.client.get("/manage/orders/?" + query).status_code, 404)

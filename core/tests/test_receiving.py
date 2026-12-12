from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import InventoryItem, Order, Receipt, Supplier


class ReceivingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user('receiving')
        cls.supplier = Supplier.objects.create(
            owner=cls.owner, name='Mill', country='IN', contact_email='mill@example.com')
        cls.product = InventoryItem.objects.create(
            owner=cls.owner, sku='001', name='Frame', category='component', supplier=cls.supplier,
            unit_cost=1, current_stock=45, reorder_point=80)
        cls.order = Order.objects.create(
            owner=cls.owner, order_number='PO-234', supplier=cls.supplier, item=cls.product,
            quantity=100, unit_price=1, expected_delivery=timezone.localdate() + timedelta(days=3))
        cls.url = reverse('receive', args=[cls.order.pk])

    def setUp(self):
        self.client.force_login(self.owner)

    def receive(self, units, token=None):
        return self.client.post(self.url, dict(quantity=units, token=token or uuid4(), reference='Slip 23'))

    def test_partial_full_and_replay(self):
        token = uuid4()
        self.assertRedirects(self.receive(40, token), self.url)
        self.receive(40, token)
        self.order.refresh_from_db()
        self.assertEqual(self.order.received_quantity, 40)
        self.assertEqual(self.order.status, 'in_transit')
        self.assertEqual(self.order.item.current_stock, 85)
        data = self.client.get('/api/orders/').json()['results'][0]
        self.assertEqual(data['received_quantity'], 40)
        self.assertEqual(data['remaining_quantity'], 60)
        self.assertRedirects(self.receive(60), self.url)
        self.receive(1)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, 'delivered')
        self.assertEqual(self.order.actual_delivery, timezone.localdate())
        self.assertEqual(self.order.item.current_stock, 145)
        self.assertEqual(list(self.order.receipts.values_list('stock_after', flat=True)), [145, 85])
        self.assertNotContains(self.client.get(self.url), 'Confirm receipt')

    def test_invalid_units_or_token_do_not_touch_stock(self):
        for amount in (0, -1, 101, 'abc', '2.5'):
            self.assertTrue(self.receive(amount).context['form'].errors)
        self.client.post(self.url, {'quantity': 10})
        self.product.refresh_from_db()
        self.assertEqual(self.product.current_stock, 45)
        self.assertFalse(Receipt.objects.exists())

    def test_foreign_workspace_cannot_read_or_receive(self):
        self.client.force_login(User.objects.create_user('another'))
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.receive(10).status_code, 404)
        self.assertFalse(Receipt.objects.exists())

    def test_scoring_error_rolls_back_all_changes(self):
        with patch('core.views.score_workspace', side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.receive(100)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, 'pending')
        self.assertEqual(self.order.item.current_stock, 45)
        self.assertFalse(Receipt.objects.exists())

    def test_cancelled_and_legacy_deliveries_do_not_increase_stock(self):
        for status in ['cancelled', 'delivered']:
            self.order.status = status
            self.order.save()
            self.assertRedirects(self.receive(10), self.url)
        self.product.refresh_from_db()
        self.assertEqual(self.product.current_stock, 45)
        self.assertFalse(Receipt.objects.exists())

    def test_stale_product_edit_is_rejected(self):
        self.receive(40)
        res = self.client.post(reverse('edit', args=['products', self.product.pk]), dict(
            name='Frame', sku='001', category='component', supplier=self.supplier.pk,
            unit_cost=1, current_stock=46, reorder_point=80, reorder_quantity=10, previous_stock=45))
        self.assertContains(res, 'The stock count changed')
        self.product.refresh_from_db()
        self.assertEqual(self.product.current_stock, 85)

    def test_pending_reorder_warning_and_late_queue(self):
        res = self.client.get(reverse('add', args=['orders']), {'product': self.product.pk})
        self.assertContains(res, '100 outstanding')
        self.assertContains(res, 'PO-234')
        self.order.expected_delivery = timezone.localdate() - timedelta(days=2)
        self.order.save()
        res = self.client.get('/orders/?status=late')
        self.assertContains(res, '2d late')
        self.assertEqual(res.context['counts']['late'], 1)

    def test_partial_receipt_locks_order_identity(self):
        self.receive(20)
        response = self.client.get(reverse('edit', args=['orders', self.order.pk]))
        form = response.context['form']
        for field in ['order_number', 'item', 'supplier', 'quantity', 'unit_price']:
            self.assertTrue(form.fields[field].disabled)
        self.assertNotIn('delivered', dict(form.fields['status'].choices))

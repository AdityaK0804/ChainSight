from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.core.management import call_command, CommandError
from io import StringIO
from django.utils import timezone

from core.models import InventoryItem, Order, RiskAlert, Supplier
from core.overview import order_projection
from core.risk import score_workspace


class WorkspaceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user('one')
        cls.other = User.objects.create_user('two')
        cls.supplier = Supplier.objects.create(
            owner=cls.user, name='Mill', country='UK', contact_email='me@example.org',
            on_time_delivery_rate=.92)
        cls.item = InventoryItem.objects.create(
            owner=cls.user, name='Stock', sku='00123', supplier=cls.supplier, unit_cost=3,
            category='component', current_stock=0, reorder_point=43, reorder_quantity=78)
        cls.manual = RiskAlert.objects.create(
            owner=cls.user, title='Manual review', message='Check invoice',
            alert_type='cost', severity='warning')

    def setUp(self):
        self.client.force_login(self.user)

    def test_legacy_adoption_is_atomic(self):
        supplier = Supplier.objects.create(name='Legacy', country='IN', contact_email='old@example.org')
        item = InventoryItem.objects.create(name='Legacy', supplier=supplier, sku='00123',
                                            unit_cost=1, category='component')
        with self.assertRaises(CommandError):
            call_command('adopt_legacy', self.user.username, stdout=StringIO())
        supplier.refresh_from_db()
        self.assertIsNone(supplier.owner_id)
        call_command('adopt_legacy', self.other.username, stdout=StringIO())
        item.refresh_from_db()
        self.assertEqual(item.owner, self.other)
        self.assertEqual(item.supplier.owner, self.other)

    def test_priority(self):
        for level in ('critical', 'info'):
            RiskAlert.objects.create(owner=self.user, severity=level, title=level,
                                     alert_type='supplier', message='Check supplier')
        self.assertEqual([a.severity for a in self.client.get('/alerts/').context['page_obj']],
                         ['critical', 'warning', 'info'])

    def test_private_api(self):
        anonymous = Client()
        for path in ['alerts/', 'inventory/', 'orders/', 'dashboard/stats/', 'suppliers/',
                     f'suppliers/{self.supplier.pk}/']:
            self.assertIn(anonymous.get('/api/' + path).status_code, (401, 403))
        self.assertIn(anonymous.post(f'/api/alerts/{self.manual.pk}/resolve/').status_code, (401, 403))

    def test_report_only_includes_owned_products(self):
        self.item.name = '=SUM(1)'
        self.item.save()
        response = self.client.get('/report.csv')
        self.assertContains(response, "00123,'=SUM(1)")
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get('/report.csv'), '00123')

    def test_isolation(self):
        self.client.force_login(self.other)
        self.assertEqual(self.client.get('/api/dashboard/stats/').json()['total_items'], 0)
        self.assertEqual(self.client.get('/api/inventory/').json()['results'], [])
        self.assertEqual(self.client.get(f'/api/suppliers/{self.supplier.pk}/').status_code, 404)
        self.assertEqual(self.client.post(f'/api/alerts/{self.manual.pk}/resolve/').status_code, 404)
        self.assertEqual(self.client.get(f'/manage/products/{self.item.pk}/').status_code, 404)
        self.assertNotContains(self.client.get('/products/'), '00123')
        self.assertNotContains(self.client.get('/manage/products/'), 'Mill')
        self.assertEqual(self.client.post('/run-forecast/').json()['items_scored'], 0)
        self.assertEqual(self.client.post('/retrain/').status_code, 403)

    def test_episodes_and_rollback(self):
        self.assertEqual(score_workspace(self.user)['alerts_created'], 1)
        current = RiskAlert.objects.get(active_key__isnull=False)
        self.client.post(f'/api/alerts/{current.pk}/resolve/')
        self.assertEqual(score_workspace(self.user)['alerts_created'], 0)
        current.refresh_from_db()
        self.assertTrue(current.is_resolved)
        self.item.current_stock = 3000
        self.item.save()
        with patch('core.risk.stockout_scores', return_value=[.05]):
            score_workspace(self.user)
        current.refresh_from_db()
        self.assertIsNone(current.active_key)
        self.item.current_stock = 0
        self.item.save()
        self.assertEqual(score_workspace(self.user)['alerts_created'], 1)
        with patch('core.risk.stockout_scores', side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                score_workspace(self.user)
        self.assertEqual(RiskAlert.objects.filter(is_resolved=False).count(), 2)
        self.manual.refresh_from_db()
        self.assertFalse(self.manual.is_resolved)

    def upload(self, rows):
        data = 'sku,name,category,current_stock,unit_cost\n' + rows
        return self.client.post('/upload/', {'file': SimpleUploadedFile('item.csv', data.encode())})

    def test_preserve_sku_thresholds_and_supplier(self):
        result = self.upload('00123,Updated,component,10,4.99')
        self.assertEqual(result.json()['updated'], 1)
        self.item.refresh_from_db()
        self.assertEqual(self.item.current_stock, 10)
        self.assertEqual(self.item.sku, '00123')
        self.assertEqual(self.item.supplier, self.supplier)
        self.assertEqual((self.item.reorder_point, self.item.reorder_quantity), (43, 78))
        self.client.force_login(self.other)
        self.assertEqual(self.upload('00123,New,packaging,2,1.50').json()['created'], 1)

    def test_invalid_csv_is_atomic(self):
        result = self.upload('00123,Changed,component,8,2\n002,Bad,wrong,-5,3.00')
        self.assertEqual(result.status_code, 400)
        self.assertIn('Row 3', result.json()['errors'][0])
        self.item.refresh_from_db()
        self.assertEqual(self.item.current_stock, 0)

    def test_projected_volume(self):
        today = timezone.localdate()
        self.assertIsNone(order_projection(Order.objects.all()))
        for n in range(4):
            Order.objects.create(owner=self.user, supplier=self.supplier, item=self.item,
                                 order_number=str(n), order_date=today - timedelta(weeks=n),
                                 quantity=50, unit_price=1, expected_delivery=today)
        series = order_projection(Order.objects.all())
        self.assertEqual(len(series['labels']), 42)
        self.assertEqual(series['units'][-14:], [50] * 14)

    def test_create_supplier_and_order(self):
        result = self.client.post('/manage/suppliers/', dict(
            name='Board', country='India', contact_email='sales@example.com', lead_time_days=12,
            reliability_rating='high', on_time_delivery_rate=92, average_delay_days=1, is_active=True))
        self.assertRedirects(result, '/suppliers/')
        self.assertEqual(Supplier.objects.get(name='Board').on_time_delivery_rate, .92)
        self.assertContains(self.client.get('/suppliers/'), '92%')
        result = self.client.post('/manage/orders/', dict(
            order_number='ORDER01', supplier=self.supplier.pk, item=self.item.pk, status='pending',
            quantity=12, unit_price=1.25, order_date=timezone.localdate(),
            expected_delivery=timezone.localdate() + timedelta(days=2)))
        self.assertRedirects(result, '/orders/')
        self.assertEqual(Order.objects.get().owner, self.user)

    def test_signup_and_login(self):
        self.client.logout()
        password = 'Example-password-942!'
        email = 'alex@example.com'
        self.assertRedirects(self.client.post('/signup/', dict(
            full_name='Alex Test', email=email, password=password, confirm_password=password)),
            '/signup/step2/')
        self.assertNotIn(password, str(self.client.session['signup_data']))
        self.assertRedirects(self.client.post('/signup/step2/', dict(
            company_name='Company', country='India', team_size='1-5', role='operations')), '/dashboard/')
        self.assertEqual(User.objects.get(email=email).profile.company_name, 'Company')
        self.client.logout()
        self.assertRedirects(self.client.post('/accounts/login/', dict(
            login=email, password=password)), '/dashboard/')

    def test_demo_accounts_are_independent(self):
        a, b = Client(), Client()
        for client in (a, b):
            self.assertRedirects(client.post('/demo/'), '/dashboard/')
            self.assertEqual(client.get('/api/inventory/').json()['count'], 15)
        self.assertNotEqual(a.session['_auth_user_id'], b.session['_auth_user_id'])
        self.assertEqual(self.client.get('/api/inventory/').json()['count'], 1)

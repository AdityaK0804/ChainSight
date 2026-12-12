from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest import skipUnless
import uuid

from django.contrib.auth.models import User
from django.core import mail
from django.db import connection, connections
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from core.models import InventoryItem, Order, Supplier


def fixtures(owner):
    vendor = Supplier.objects.create(
        owner=owner, name="Forge", contact_email="vendor@example.com"
    )
    item = InventoryItem.objects.create(
        owner=owner,
        sku="A",
        name="Plate",
        current_stock=4,
        supplier=vendor,
        unit_cost=2,
        reorder_point=8,
    )
    return Order.objects.create(
        owner=owner,
        supplier=vendor,
        item=item,
        quantity=10,
        order_number="PO1",
        unit_price=2,
        expected_delivery=timezone.localdate(),
    )


class Operations(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("buyer", email="buyer@example.com")
        self.member = User.objects.create_user("reader", email="reader@example.com")
        self.order = fixtures(self.owner)
        self.client.force_login(self.owner)

    def test_outcome_uses_first_estimate_and_original_promise(self):
        from core.risk import score_workspace

        self.order.expected_delivery += timedelta(days=3)
        self.order.save()
        score_workspace(self.owner)
        self.order.refresh_from_db()
        first = self.order.initial_risk
        self.assertIsNotNone(first)
        promise = self.order.expected_delivery
        self.order.expected_delivery += timedelta(days=5)
        self.order.save()
        score_workspace(self.owner)
        self.order.refresh_from_db()
        self.assertEqual(self.order.initial_risk, first)
        self.order.status = "delivered"
        self.order.actual_delivery = promise + timedelta(days=1)
        self.order.save()
        result = self.client.get("/insights/").context["outcomes"]
        self.assertEqual((result["total"], result["late"]), (1, 1))
        self.assertEqual(result["estimate"], first)

    def test_recipient_change_requires_another_preview(self):
        with self.settings(SUPPLIER_EMAIL_ENABLED=True):
            url = f"/orders/{self.order.pk}/message/"
            data = dict(self.client.get(url).context["form"].initial, confirm="on")
            Supplier.objects.filter(pk=self.order.supplier_id).update(
                contact_email="other@example.com"
            )
            self.client.post(url, data)
            self.assertFalse(mail.outbox)

    def test_other_tenant_location_and_stale_workspace_are_rejected(self):
        from core.models import Warehouse

        site = Warehouse.objects.create(name="Other", owner=self.member)
        url = f"/orders/{self.order.pk}/receive/"
        self.client.post(url, dict(warehouse=site.pk, quantity=1, token=uuid.uuid4()))
        self.assertEqual(
            self.client.post(
                url, dict(workspace_id=self.member.pk, quantity=1, token=uuid.uuid4())
            ).status_code,
            403,
        )
        self.assertFalse(self.order.receipts.exists())

    @override_settings(TRACK_ACTIVITY=True)
    def test_optional_activity_is_aggregate_only(self):
        from core.models import DailyActivity

        self.client.logout()
        self.client.get("/")
        self.assertEqual(DailyActivity.objects.get().visits, 1)

    def test_late_units_remain_outstanding_but_cannot_cover_shortage(self):
        self.order.expected_delivery -= timedelta(days=1)
        self.order.save()
        item = self.client.get("/dashboard/").context["stock"][0]
        self.assertEqual(item.incoming_units, 10)
        self.assertTrue(item.needs_order)
        self.assertContains(self.client.get("/dashboard/"), "Review options")

    def test_membership_invite_scope_and_revocation(self):
        from core.models import Membership

        self.client.post(
            "/team/", {"action": "invite", "email": self.member.email, "role": "viewer"}
        )
        invite = Membership.objects.get()
        token = invite.code
        other = Client()
        other.force_login(User.objects.create_user("wrong", email="wrong@example.com"))
        self.assertEqual(
            other.post("/team/", {"action": "join", "code": token}).status_code, 400
        )
        other.force_login(self.member)
        self.assertRedirects(
            other.post("/team/", {"action": "join", "code": token}), "/dashboard/"
        )
        self.assertEqual(other.get("/api/inventory/").json()["count"], 1)
        for url in [
            "/manage/orders/",
            "/upload/",
            "/run-forecast/",
            "/locations/",
            f"/orders/{self.order.pk}/receive/",
            "/api/alerts/1/resolve/",
        ]:
            self.assertEqual(other.post(url).status_code, 403, url)
        self.client.post("/team/", {"action": "remove", "id": invite.pk})
        self.assertEqual(other.get("/api/inventory/").json()["count"], 0)
        self.assertEqual(
            other.post("/team/", {"action": "join", "code": token}).status_code, 400
        )

    def test_warehouse_transfer_and_receiving(self):
        from core.models import Warehouse, Balance

        self.client.post("/locations/", {"action": "create", "name": "West"})
        site = Warehouse.objects.get()
        move = dict(
            action="transfer",
            item=self.order.item_id,
            destination=site.pk,
            quantity=3,
            token=uuid.uuid4(),
        )
        self.client.post("/locations/", move)
        self.client.post("/locations/", move)
        self.assertEqual(Balance.objects.get().quantity, 3)
        move["token"] = uuid.uuid4()
        self.assertEqual(self.client.post("/locations/", move).status_code, 400)
        self.client.post(
            f"/orders/{self.order.pk}/receive/",
            dict(warehouse=site.pk, quantity=5, token=uuid.uuid4()),
        )
        self.assertEqual(Balance.objects.get().quantity, 8)
        self.assertEqual(InventoryItem.objects.get().current_stock, 9)
        from django.core.files.uploadedfile import SimpleUploadedFile

        file = SimpleUploadedFile(
            "t.csv",
            b"sku,name,category,current_stock,unit_cost\nA,Plate,component,1,2\n",
        )
        self.assertEqual(self.client.post("/upload/", {"file": file}).status_code, 400)
        self.assertEqual(InventoryItem.objects.get().current_stock, 9)

    @override_settings(SUPPLIER_EMAIL_ENABLED=True)
    def test_supplier_email_is_explicit_and_replay_safe(self):
        url = f"/orders/{self.order.pk}/message/"
        form = self.client.get(url).context["form"]
        self.assertEqual(len(mail.outbox), 0)
        data = dict(form.initial, confirm="on", recipient="other@example.org")
        self.client.post(url, data)
        self.client.post(url, data)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["vendor@example.com"])
        self.assertIn("PO1", mail.outbox[0].body)


@skipUnless(connection.vendor == "postgresql", "Requires PostgreSQL row locks")
class ConcurrentReceiving(TransactionTestCase):
    def test_concurrent_receipts_cannot_overfill(self):
        owner = User.objects.create_user("buyer")
        order = fixtures(owner)
        clients = [Client(), Client()]
        for client in clients:
            client.force_login(owner)

        def receive(client):
            try:
                return client.post(
                    f"/orders/{order.pk}/receive/", dict(quantity=7, token=uuid.uuid4())
                ).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(receive, clients)), [200, 302])
        self.assertEqual(InventoryItem.objects.get().current_stock, 11)
        self.assertEqual(order.receipts.count(), 1)

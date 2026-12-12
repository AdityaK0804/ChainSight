"""Assign a pre-workspace database to its verified owner in one transaction."""
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction

from core.models import InventoryItem, Order, RiskAlert, Supplier


class Command(BaseCommand):
    help = 'Assign all unowned records from a single legacy workspace to an existing account.'

    def add_arguments(self, parser):
        parser.add_argument('username')

    @transaction.atomic
    def handle(self, *args, username, **kwargs):
        try:
            owner = User.objects.select_for_update(of=('self',)).filter(is_active=True).exclude(
                profile__is_demo=True).get(username=username)
        except User.DoesNotExist:
            raise CommandError('Choose an existing active, non-demo user.')
        try:
            for model in (Supplier, InventoryItem, Order, RiskAlert):
                records = model.objects.filter(owner=None)
                for field in model._meta.fields:
                    if field.is_relation and field.related_model is not User:
                        linked = records.exclude(**{field.name: None})
                        if linked.exclude(**{field.name + '__owner': owner}).exists():
                            raise CommandError('Related data belongs to another workspace.')
                count = records.update(owner=owner)
                self.stdout.write(f'{model.__name__}: {count}')
        except IntegrityError as exc:
            raise CommandError('Duplicate SKU or order number. No rows were assigned.') from exc

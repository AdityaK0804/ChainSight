import csv
from io import TextIOWrapper

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.contrib.auth.models import User
from django.utils import timezone

from .models import InventoryItem
from .risk import score_workspace

REQUIRED = {'sku', 'name', 'category', 'current_stock', 'unit_cost'}
OPTIONAL = {'reorder_point', 'reorder_quantity'}


@transaction.atomic
def import_inventory(owner, upload):
    reader = csv.DictReader(TextIOWrapper(upload.file, encoding='utf-8-sig', newline=''), strict=True)
    headers = reader.fieldnames or []
    if missing := REQUIRED.difference(headers):
        raise ValueError('Missing columns: ' + ', '.join(sorted(missing)))
    if len(headers) != len(set(headers)):
        raise ValueError('Remove duplicate column headers.')
    User.objects.select_for_update().get(pk=owner.pk)
    existing = {item.sku: item for item in InventoryItem.objects.filter(owner=owner).annotate(allocated=Sum('balances__quantity'))}
    seen, added, changed, errors = set(), [], [], []
    for row in reader:
        if reader.line_num > 5001:
            raise ValueError('Import up to 5,000 rows at once.')
        sku = (row['sku'] or '').strip()
        if None in row or None in row.values() or sku in seen:
            errors.append(f'Row {reader.line_num}: Duplicate SKU or incorrect column count.')
            continue
        seen.add(sku)
        item = existing.get(sku) or InventoryItem(owner=owner)
        for key in REQUIRED | OPTIONAL:
            value = row.get(key, '').strip()
            if key in REQUIRED or value:
                setattr(item, key, value)
        try:
            item.full_clean(exclude=['owner', 'supplier'], validate_constraints=False)
            if item.current_stock < (getattr(item, 'allocated', 0) or 0):
                raise ValidationError('Stock cannot be lower than units assigned to locations.')
            if item.unit_cost < 0:
                raise ValidationError('Unit cost must be positive or zero.')
        except ValidationError as exc:
            errors.append(f'Row {reader.line_num}: ' + ' '.join(exc.messages))
        else:
            (changed if item.pk else added).append(item)
    if errors:
        return dict(success=False, error='Fix the highlighted rows and try again. No changes saved.',
                    errors=errors[:30])
    if not seen:
        raise ValueError('Include at least one product row.')
    InventoryItem.objects.bulk_create(added)
    now = timezone.now()
    for item in changed:
        item.updated_at = now
    InventoryItem.objects.bulk_update(changed, sorted((REQUIRED | OPTIONAL | {'updated_at'}) - {'sku'}))
    score_workspace(owner)
    return dict(success=True, created=len(added), updated=len(changed), errors=[])

import csv
import uuid
from datetime import date, timedelta
from urllib.parse import urlencode

from allauth.account.utils import complete_signup, setup_user_email
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction, connection, DatabaseError
from django.db.models import Avg, Count, F, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .access import activity, workspace, write_access, writable, within_limit
from .operations import update_balance
from .forms import (CSVUploadForm, OrderForm, ProductForm, SignupStep1Form,
                    SignupStep2Form, SupplierForm, ReceiptForm)
from .imports import import_inventory
from .ml_engine import get_model_stats, retrain_models
from .models import InventoryItem, Order, Profile, RiskAlert, Supplier, priority_rank, delayed_orders, open_orders, Receipt
from .overview import overview, inventory_with_incoming, order_projection
from .risk import score_workspace
from .sample import populate


def landing_view(request):
    if not request.user.is_authenticated and request.method == 'GET':
        activity('visits')
    return render(request, 'landing.html')


def enter(request, user):
    login(request, user, backend='django.contrib.auth.backends.ModelBackend')
    return redirect('dashboard')


@require_POST
def demo_view(request):
    if request.user.is_authenticated:
        return redirect('dashboard')
    if not within_limit('demo', request.META.get('REMOTE_ADDR'), 30 if not settings.DEBUG else 500):
        return HttpResponse('Demo limit reached. Try again in an hour.', status=429)
    with transaction.atomic():
        user = User.objects.create_user(username='demo-' + uuid.uuid4().hex,
                                        first_name='Alex', last_name='Morgan')
        Profile.objects.create(user=user, company_name='Demo workspace', is_demo=True)
        populate(user)
    activity('demos')
    request.session.set_expiry(3600 if settings.PUBLIC_PREVIEW else 86400)
    return enter(request, user)


def signup_step1_view(request):
    if request.user.is_authenticated:
        return redirect('dashboard')
    if request.method == 'POST' and not within_limit('signup', request.META.get('REMOTE_ADDR'), 30):
        return HttpResponse('Please try again later.', status=429)
    form = SignupStep1Form(request.POST if request.method == 'POST' else None)
    if form.is_valid():
        data = form.cleaned_data
        request.session['signup_data'] = dict(
            full_name=data['full_name'], email=data['email'], hashed=make_password(data['password']))
        return redirect('signup_step2')
    return render(request, 'auth/signup_step1.html', {'form': form})


def signup_step2_view(request):
    if request.user.is_authenticated:
        return redirect('dashboard')
    data = request.session.get('signup_data', {})
    if 'hashed' not in data:
        return redirect('signup_step1')
    form = SignupStep2Form(request.POST if request.method == 'POST' else None)
    if form.is_valid():
        first, _, last = data['full_name'].partition(' ')
        try:
            with transaction.atomic():
                user = User.objects.create(username=data['email'], email=data['email'],
                                           first_name=first, last_name=last, password=data['hashed'])
                Profile.objects.create(user=user, **form.cleaned_data)
        except IntegrityError:
            messages.error(request, 'This email is already registered. Sign in to continue.')
            return redirect('account_login')
        del request.session['signup_data']
        activity('signups')
        if settings.ACCOUNT_EMAIL_VERIFICATION == 'mandatory':
            setup_user_email(request, user, [])
            return complete_signup(request, user, 'mandatory', reverse('dashboard'))
        return enter(request, user)
    return render(request, 'auth/signup_step2.html', {'form': form})


@login_required
def dashboard_view(request):
    return render(request, 'dashboard/dashboard.html', overview(workspace(request)))


def listing(request, template, records, search, **context):
    query = request.GET.copy()
    page = Paginator(records, 15).get_page(query.get('page'))
    query.pop('page', None)
    return render(request, f'dashboard/{template}.html', dict(
        page_obj=page, query=query.urlencode(), search_query=search,
        section=template if template in RECORDS else None,
        label=RECORDS[template][1] if template in RECORDS else None, **context))


@login_required
def export_report(request):
    """Export an inventory risk snapshot for the current workspace."""
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="chainsight-{timezone.localdate()}.csv"'
    writer = csv.writer(response)
    writer.writerow(['sku', 'name', 'category', 'current_stock', 'unit_cost', 'reorder_point',
                     'reorder_quantity', 'supplier', 'stock_status', 'stockout_risk_score'])

    def text_field(value):
        # Spreadsheet software may interpret text cells as formulas.
        return "'" + value if value.lstrip().startswith(('=', '+', '-', '@')) else value

    for item in InventoryItem.objects.filter(owner=workspace(request)).select_related('supplier').iterator():
        writer.writerow([text_field(item.sku), text_field(item.name), item.category, item.current_stock,
                         item.unit_cost, item.reorder_point, item.reorder_quantity,
                         text_field(item.supplier.name) if item.supplier else '', item.stock_status,
                         item.stockout_risk_score if item.last_risk_updated else ''])
    return response


@login_required
def products_view(request):
    records = inventory_with_incoming(workspace(request))
    search = request.GET.get('q', '').strip()
    if search:
        records = records.filter(Q(name__icontains=search) | Q(sku__icontains=search))
    if category := request.GET.get('category'):
        records = records.filter(category=category)
    filters = {
        'low': Q(current_stock__lte=F('reorder_point'), current_stock__gt=0),
        'out_of_stock': Q(current_stock=0),
        'ok': Q(current_stock__gt=F('reorder_point')),
        'reorder': Q(current_stock__lte=F('reorder_point')),
    }
    records = records.filter(filters.get(request.GET.get('status'), Q()))
    return listing(request, 'products', records, search, categories=InventoryItem.CATEGORY_CHOICES)


@login_required
def suppliers_view(request):
    records = Supplier.objects.filter(owner=workspace(request)).annotate(
        order_count=Count('orders'),
        completed=Count('orders', filter=Q(orders__status='delivered', orders__actual_delivery__isnull=False)),
        on_time=Count('orders', filter=Q(orders__status='delivered',
                                        orders__actual_delivery__lte=F('orders__expected_delivery'))),
        delayed_count=Count('orders', filter=Q(orders__in=Order.objects.filter(delayed_orders(), owner=workspace(request)))),
    ).order_by('name', 'pk')
    search = request.GET.get('q', '').strip()
    if search:
        records = records.filter(Q(name__icontains=search) | Q(country__icontains=search))
    return listing(request, 'suppliers', records, search)


@login_required
def orders_view(request):
    records = Order.objects.filter(owner=workspace(request)).select_related('supplier', 'item').prefetch_related('receipts')
    active = open_orders()
    counts = records.aggregate(
        total=Count('id'), open=Count('id', filter=active),
        late=Count('id', filter=delayed_orders()), delivered=Count('id', filter=Q(status='delivered')),
    )
    search = request.GET.get('q', '').strip()
    if search:
        records = records.filter(Q(order_number__icontains=search) | Q(item__name__icontains=search)
                                 | Q(supplier__name__icontains=search))
    if request.GET.get('product'):
        records = records.filter(item=selected_record(request, 'product', InventoryItem))
    if due := request.GET.get('due'):
        try:
            day = date.fromisoformat(due)
        except ValueError:
            raise Http404
        records = records.filter(active, expected_delivery=day).exclude(delayed_orders())
    if status := request.GET.get('status'):
        if status == 'open':
            records = records.filter(active)
        elif status == 'late':
            records = records.filter(delayed_orders())
        else:
            records = records.filter(status=status)
    return listing(request, 'orders', records.order_by('-order_date', '-pk'), search,
                   statuses=Order.STATUS_CHOICES, counts=counts)


@login_required
def alerts_view(request):
    records = RiskAlert.objects.filter(owner=workspace(request)).select_related('related_order', 'related_item')
    if severity := request.GET.get('severity'):
        records = records.filter(severity=severity)
    if kind := request.GET.get('type'):
        records = records.filter(alert_type=kind)
    resolved = request.GET.get('resolved', 'false')
    if resolved in ('true', 'false'):
        records = records.filter(is_resolved=resolved == 'true')
    return listing(request, 'alerts', records.order_by('is_resolved', priority_rank(), '-created_at', '-pk'), '',
                   resolved=resolved, types=RiskAlert.ALERT_TYPE_CHOICES, levels=RiskAlert.SEVERITY_CHOICES)


RECORDS = {
    'products': (ProductForm, 'product', 'sku'),
    'suppliers': (SupplierForm, 'supplier', None),
    'orders': (OrderForm, 'order', 'order_number'),
}


def selected_record(request, key, model):
    value = request.GET.get(key)
    if not value:
        return None
    if not value.isdecimal() or len(value) > 18:
        raise Http404
    return get_object_or_404(model, owner=workspace(request), pk=value)


@login_required
@write_access
@transaction.atomic
def edit_record(request, kind, pk=None):
    if kind not in RECORDS:
        raise Http404
    cls, label, unique = RECORDS[kind]
    model = cls._meta.model
    owner = workspace(request)
    if request.method == 'POST':
        User.objects.select_for_update().get(pk=owner.pk)
    obj = get_object_or_404(model, owner=owner, pk=pk) if pk else model(owner=owner)
    initial = {}
    incoming = []
    setup = not pk and kind in ('products', 'suppliers') and request.GET.get('for_order') == '1'
    product = None
    if setup and kind == 'suppliers':
        product = selected_record(request, 'product', InventoryItem)
    if not pk and kind == 'orders':
        product = selected_record(request, 'product', InventoryItem)
        supplier = selected_record(request, 'supplier', Supplier)
        initial['order_number'] = f'PO-{timezone.localdate().year}-{uuid.uuid4().hex[:6].upper()}'
        if product:
            initial.update(item=product, quantity=product.reorder_quantity, unit_price=product.unit_cost)
            supplier = supplier or product.supplier
            incoming = product.orders.filter(open_orders(), owner=owner).prefetch_related('receipts')
        if supplier:
            initial.update(supplier=supplier, expected_delivery=timezone.localdate() +
                           timedelta(days=supplier.lead_time_days))
        if request.method == 'GET':
            if not product and not InventoryItem.objects.filter(owner=owner).exists():
                return render(request, 'dashboard/order_setup.html', {'needs_product': True})
            if not supplier and not Supplier.objects.filter(owner=owner).exists():
                return render(request, 'dashboard/order_setup.html', {'product': product})
    form = cls(request.POST if request.method == 'POST' else None, instance=obj, initial=initial)
    for key in ('supplier', 'item'):
        if key in form.fields:
            field = form.fields[key]
            field.queryset = field.queryset.filter(owner=owner)
    if not writable(request):
        for field in form.fields.values():
            field.disabled = True
    if form.is_valid():
        if unique and model.objects.filter(owner=owner, **{unique: form.cleaned_data[unique]}).exclude(pk=pk).exists():
            form.add_error(unique, 'Already in use in your workspace.')
        else:
            if kind == 'orders' and not pk:
                obj.created_by = request.user
                if settings.TRACK_ACTIVITY and not Order.objects.filter(owner=owner).exists() and not getattr(
                        getattr(owner, 'profile', None), 'is_demo', False):
                    activity('first_orders')
            form.save()
            score_workspace(owner)
            messages.success(request, f'{label.capitalize()} saved. Risk scores updated.')
            if setup:
                params = {'product' if kind == 'products' else 'supplier': obj.pk}
                if product:
                    params['product'] = product.pk
                return redirect(reverse('add', args=['orders']) + '?' + urlencode(params))
            return redirect(kind)
    return render(request, 'dashboard/edit.html', dict(
        form=form, kind=kind, label=label, editing=bool(pk), incoming=incoming, setup=setup))


@login_required
@write_access
@transaction.atomic
def receive_order(request, pk):
    if request.method == 'POST':
        User.objects.select_for_update().get(pk=workspace(request).pk)
    order = get_object_or_404(
        Order.objects.select_related('item', 'supplier').prefetch_related('receipts'),
        owner=workspace(request), item__owner=workspace(request), supplier__owner=workspace(request), pk=pk,
    )
    form = ReceiptForm(request.POST if request.method == 'POST' else None, order=order,
                       initial={'token': uuid.uuid4(), 'quantity': order.remaining_quantity})
    if request.method == 'POST':
        remaining = order.remaining_quantity
        if not remaining:
            messages.info(request, 'Order closed. No stock was added.')
            return redirect('receive', pk=pk)
        if form.is_valid():
            data = form.cleaned_data
            units = data['quantity']
            stock = order.item.current_stock + units
            _, created = Receipt.objects.get_or_create(
                order=order, token=data['token'],
                defaults=dict(quantity=units, stock_after=stock, reference=data['reference'],
                              warehouse=data.get('warehouse'), received_by=request.user),
            )
            if not created:
                messages.info(request, 'Receipt already recorded. No additional stock was added.')
                return redirect('receive', pk=pk)
            update_balance(order.item, data.get('warehouse'), units)
            order.item.current_stock = stock
            order.item.save(update_fields=['current_stock', 'updated_at'])
            if units == remaining:
                order.status = 'delivered'
                order.actual_delivery = timezone.localdate()
                order.delay_risk_score = 0
                order.save(update_fields=['status', 'actual_delivery', 'delay_risk_score'])
            elif order.status in ('pending', 'confirmed'):
                order.status = 'in_transit'
                order.save(update_fields=['status'])
            score_workspace(workspace(request))
            messages.success(request, f'{units:,} units added. Stock is now {stock:,}.')
            return redirect('receive', pk=pk)
        if 'token' in form.errors:
            messages.error(request, 'Please check the current stock and submit a fresh receipt.')
            return redirect('receive', pk=pk)
    return render(request, 'dashboard/receive.html', dict(
        order=order, form=form, kind='orders', receipts=order.receipts.all(),
    ))


@login_required
@write_access
def upload_view(request):
    if request.method == 'GET':
        return render(request, 'dashboard/upload.html')
    form = CSVUploadForm(request.POST, request.FILES)
    if not form.is_valid():
        return JsonResponse(dict(success=False, error=form.errors['file'][0]), status=400)
    try:
        result = import_inventory(workspace(request), form.cleaned_data['file'])
    except (UnicodeError, csv.Error):
        result = dict(success=False, error='Use a UTF-8 CSV file with valid quoted fields.')
    except ValueError as error:
        result = dict(success=False, error=str(error))
    return JsonResponse(result, status=200 if result['success'] else 400)


@login_required
@write_access
@require_POST
def run_forecast_view(request):
    return JsonResponse(dict(success=True, **score_workspace(workspace(request))))


@login_required
def insights_view(request):
    orders = Order.objects.filter(owner=workspace(request))
    outcomes = orders.filter(status='delivered', actual_delivery__isnull=False,
                             initial_risk__isnull=False, original_promise__isnull=False).aggregate(
        total=Count('pk'), estimate=Avg('initial_risk'),
        late=Count('pk', filter=Q(actual_delivery__gt=F('original_promise'))))
    return render(request, 'dashboard/insights.html', {
        'outcomes': outcomes,
        'stats': get_model_stats(),
        'chart': order_projection(orders),
    })


@login_required
@require_POST
def retrain_models_view(request):
    if not request.user.is_superuser:
        return JsonResponse(dict(error='Only administrators can retrain shared models.'), status=403)
    if not cache.add('retraining', True, timeout=60):
        return JsonResponse(dict(error='Please wait a minute between training runs.'), status=429)
    stats = retrain_models()
    return JsonResponse(dict(success=True, delay_accuracy=stats['delay_accuracy'],
                             stockout_r2=stats['stockout_r2']))

def health(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1 FROM core_membership LIMIT 1')
    except DatabaseError:
        return JsonResponse({'ready': False}, status=503)
    return JsonResponse({'ready': True})

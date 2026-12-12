"""
ChainSight Forms
Django forms for user registration and data upload.
"""

from django import forms
from django.utils import timezone
from django.db.models import Q
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password

from .models import Supplier, InventoryItem, Order, Warehouse


class SignupStep1Form(forms.Form):
    """Step 1: Collect user credentials."""

    full_name = forms.CharField(
        max_length=150,
        widget=forms.TextInput(attrs={'placeholder': 'Alex Johnson'})
    )
    email = forms.EmailField(max_length=150,
        widget=forms.EmailInput(attrs={'placeholder': 'alex@company.com'})
    )
    password = forms.CharField(
        min_length=8,
        widget=forms.PasswordInput(attrs={'placeholder': '••••••••'})
    )
    confirm_password = forms.CharField(
        min_length=8,
        widget=forms.PasswordInput(attrs={'placeholder': '••••••••'})
    )

    def clean(self):
        cleaned = super().clean()
        pw = cleaned.get('password')
        cpw = cleaned.get('confirm_password')
        if pw and cpw and pw != cpw:
            raise forms.ValidationError("Passwords do not match.")
        if pw:
            validate_password(pw)
        email = cleaned.get('email', '').lower()
        cleaned['email'] = email
        if email and User.objects.filter(Q(email__iexact=email) | Q(username__iexact=email)).exists():
            raise forms.ValidationError("An account with this email already exists.")
        return cleaned


class SignupStep2Form(forms.Form):
    """Step 2: Collect company / profile info."""

    ROLE_CHOICES = [
        ('', 'Select your role'),
        ('supply_chain_manager', 'Supply Chain Manager'),
        ('procurement', 'Procurement'),
        ('logistics', 'Logistics'),
        ('operations', 'Operations'),
        ('executive', 'Executive'),
        ('analyst', 'Analyst'),
        ('other', 'Other'),
    ]

    TEAM_SIZE_CHOICES = [
        ('', 'Select team size'),
        ('1-5', '1–5'),
        ('6-20', '6–20'),
        ('21-50', '21–50'),
        ('51-200', '51–200'),
        ('200+', '200+'),
    ]

    company_name = forms.CharField(
        max_length=200,
        widget=forms.TextInput(attrs={'placeholder': 'Acme Logistics Inc.'})
    )
    role = forms.ChoiceField(choices=ROLE_CHOICES, required=False)
    team_size = forms.ChoiceField(choices=TEAM_SIZE_CHOICES, required=False)
    country = forms.CharField(
        required=False, max_length=100,
        widget=forms.TextInput(attrs={'placeholder': 'India'})
    )


class CSVUploadForm(forms.Form):
    """Form for validating CSV file upload."""

    file = forms.FileField()

    def clean_file(self):
        f = self.cleaned_data['file']
        if not f.name.lower().endswith('.csv'):
            raise forms.ValidationError("Only .csv files are accepted.")
        if f.size > 10 * 1024 * 1024:
            raise forms.ValidationError("File size must be under 10 MB.")
        return f


class SupplierForm(forms.ModelForm):
    on_time_delivery_rate = forms.FloatField(label='On-time deliveries (%)', min_value=0,
                                             max_value=100, initial=85)
    average_delay_days = forms.FloatField(min_value=0, initial=0)

    class Meta:
        model = Supplier
        fields = ['name', 'country', 'contact_email', 'lead_time_days', 'reliability_rating',
                  'on_time_delivery_rate', 'average_delay_days', 'is_active']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial['on_time_delivery_rate'] = round(self.instance.on_time_delivery_rate * 100, 2)

    def clean_on_time_delivery_rate(self):
        return self.cleaned_data['on_time_delivery_rate'] / 100


class ProductForm(forms.ModelForm):
    unit_cost = forms.DecimalField(decimal_places=2, max_digits=10, min_value=0)

    previous_stock = forms.IntegerField(widget=forms.HiddenInput, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.initial['previous_stock'] = self.instance.current_stock

    def clean(self):
        data = super().clean()
        if self.instance.pk and data.get('previous_stock') != self.instance.current_stock:
            raise forms.ValidationError('The stock count changed. Reload this page before updating the product.')
        if self.instance.pk and 'current_stock' in data:
            allocated = sum(b.quantity for b in self.instance.balances.all())
            if data['current_stock'] < allocated:
                self.add_error('current_stock', f'{allocated:,} units are assigned. Move stock to Unallocated first.')
        return data

    class Meta:
        model = InventoryItem
        fields = ['name', 'sku', 'category', 'supplier', 'current_stock',
                  'unit_cost', 'reorder_point', 'reorder_quantity']
        labels = {'sku': 'SKU'}


class OrderForm(forms.ModelForm):
    quantity = forms.IntegerField(min_value=1)
    unit_price = forms.DecimalField(decimal_places=2, max_digits=10, min_value=0)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        order = self.instance
        if order.status == 'delivered':
            for name in self.fields.keys() - {'notes'}:
                self.fields[name].disabled = True
        else:
            self.fields.pop('actual_delivery')
            self.fields['status'].choices = [
                option for option in Order.STATUS_CHOICES if option[0] != 'delivered'
            ]
            if order.pk and order.receipts.exists():
                for name in ('item', 'supplier', 'order_number', 'order_date', 'quantity', 'unit_price'):
                    self.fields[name].disabled = True

    def clean_order_date(self):
        value = self.cleaned_data['order_date']
        if value > timezone.localdate():
            raise forms.ValidationError('Order date cannot be in the future.')
        return value

    class Meta:
        model = Order
        fields = ['order_number', 'status', 'item', 'supplier', 'quantity', 'unit_price',
                  'order_date', 'expected_delivery', 'actual_delivery', 'notes']
        widgets = {key: forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d')
                   for key in ['order_date', 'expected_delivery', 'actual_delivery']}
        widgets['notes'] = forms.Textarea(attrs={'rows': 3})

    def clean(self):
        data = super().clean()
        for field in ('expected_delivery', 'actual_delivery'):
            if data.get(field) and data.get('order_date') and data[field] < data['order_date']:
                self.add_error(field, 'Delivery must be on or after the order date.')
        return data


class ReceiptForm(forms.Form):
    token = forms.UUIDField(widget=forms.HiddenInput)
    quantity = forms.IntegerField(label='Units received', min_value=1)
    reference = forms.CharField(label='Delivery reference (optional)', max_length=120, required=False,
                                widget=forms.TextInput(attrs={'placeholder': 'Packing slip or tracking number'}))

    def __init__(self, *args, order, **kwargs):
        super().__init__(*args, **kwargs)
        self.order = order
        sites = Warehouse.objects.filter(owner=order.owner)
        if sites.exists() or self.data.get('warehouse'):
            self.fields['warehouse'] = forms.ModelChoiceField(sites, required=False, empty_label='Unallocated')
        self.fields['quantity'].widget.attrs['max'] = order.remaining_quantity

    def clean_quantity(self):
        units = self.cleaned_data['quantity']
        if units > self.order.remaining_quantity:
            raise forms.ValidationError(f'Only {self.order.remaining_quantity:,} units remain on this order.')
        if units + self.order.item.current_stock > 2147483647:
            raise forms.ValidationError('This receipt would exceed the inventory limit.')
        return units

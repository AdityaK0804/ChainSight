"""Workspace membership, stock allocation and outbound order correspondence."""

import logging
import uuid
from datetime import timedelta
from smtplib import SMTPException

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.paginator import Paginator
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.mail import EmailMessage
from django.core import signing
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from .access import within_limit, workspace, write_access, writable
from .models import (
    Balance,
    InventoryItem,
    Membership,
    Movement,
    Order,
    SupplierMessage,
    Warehouse,
)


def demo(user):
    return getattr(getattr(user, "profile", None), "is_demo", False)


@login_required
@transaction.atomic
def team(request):
    owner = workspace(request)
    user = request.user
    error = ""
    if demo(user):
        return render(
            request,
            "dashboard/team.html",
            {"sample": True},
            status=403 if request.method == "POST" else 200,
        )
    if request.method == "POST":
        action = request.POST.get("action")
        value = request.POST.get("id", "")
        if action == "switch":
            if value == str(user.pk):
                request.session.pop("workspace", None)
            elif value.isdecimal() and len(value) <= 18:
                membership = get_object_or_404(
                    user.memberships, owner_id=value, owner__is_active=True
                )
                request.session["workspace"] = membership.owner_id
            else:
                raise PermissionDenied
            return redirect("dashboard")
        if action == "join":
            if not within_limit("join", user.pk, 20):
                error = "Too many attempts. Try again in an hour."
            else:
                try:
                    code = uuid.UUID(request.POST.get("code", "").strip())
                except ValueError:
                    code = None
                seat = (
                    Membership.objects.select_for_update()
                    .filter(
                        code=code,
                        email__iexact=user.email,
                        member=None,
                        owner__is_active=True,
                        created_at__gte=timezone.now() - timedelta(days=3),
                    )
                    .first()
                    if code
                    else None
                )
                if (
                    not seat
                    or seat.owner_id == user.pk
                    or user.memberships.filter(owner=seat.owner).exists()
                ):
                    error = "Check the code, its expiry and the email address you signed in with."
                else:
                    seat.member, seat.code = user, None
                    seat.save(update_fields=["member", "code"])
                    request.session["workspace"] = seat.owner_id
                    return redirect("dashboard")
        elif user != owner or not writable(request):
            raise PermissionDenied
        elif action == "invite":
            email = request.POST.get("email", "").strip().lower()
            role = request.POST.get("role")
            try:
                validate_email(email)
            except ValidationError:
                error = "Enter a valid email address."
            if email == user.email.lower() or role not in dict(Membership.ROLES):
                error = "Choose a teammate and a valid role."
            if not error:
                _, created = Membership.objects.get_or_create(
                    owner=user, email=email, defaults={"role": role}
                )
                if not created:
                    error = "This address is already listed. Remove it first to issue a new code."
        elif action == "remove" and value.isdecimal() and len(value) <= 18:
            get_object_or_404(user.team, pk=value).delete()
        else:
            raise PermissionDenied
        if not error:
            return redirect("team")
    return render(
        request,
        "dashboard/team.html",
        {
            "members": owner.team.order_by("email") if owner == user else [],
            "available": user.memberships.select_related("owner__profile").filter(
                owner__is_active=True
            ),
            "expired_before": timezone.now() - timedelta(days=3),
            "error": error,
        },
        status=400 if error else 200,
    )


class TransferForm(forms.Form):
    token = forms.UUIDField(widget=forms.HiddenInput)
    item = forms.ModelChoiceField(InventoryItem.objects.none(), label="Product")
    source = forms.ModelChoiceField(
        Warehouse.objects.none(), required=False, empty_label="Unallocated"
    )
    destination = forms.ModelChoiceField(
        Warehouse.objects.none(), required=False, empty_label="Unallocated"
    )
    quantity = forms.IntegerField(min_value=1, max_value=2147483647)

    def __init__(self, owner, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["item"].queryset = InventoryItem.objects.filter(owner=owner)
        for key in ("source", "destination"):
            self.fields[key].queryset = Warehouse.objects.filter(owner=owner)

    def clean(self):
        values = super().clean()
        if not self.errors and values["source"] == values["destination"]:
            raise ValidationError("Choose two different locations.")
        return values


def update_balance(item, site, change):
    if site:
        balance, _ = Balance.objects.get_or_create(item=item, warehouse=site)
        balance.quantity += change
        balance.save(update_fields=["quantity"])


@login_required
@write_access
@transaction.atomic
def locations(request):
    owner = workspace(request)
    sites = Warehouse.objects.filter(owner=owner)
    error = ""
    form = TransferForm(owner, initial={"token": uuid.uuid4()})
    if request.method == "POST":
        User.objects.select_for_update().get(pk=owner.pk)
        if request.POST.get("action") == "create":
            name = request.POST.get("name", "").strip()
            if (
                not 1 <= len(name) <= 70
                or name.lower() == "unallocated"
                or sites.filter(name__iexact=name).exists()
            ):
                error = "Use a unique location name of up to 70 characters."
            else:
                Warehouse.objects.create(owner=owner, name=name)
                return redirect("locations")
        else:
            form = TransferForm(owner, request.POST)
            if form.is_valid():
                data = form.cleaned_data
                item, source = data["item"], data["source"]
                if Movement.objects.filter(item=item, token=data["token"]).exists():
                    return redirect("locations")
                available = (
                    item.balances.filter(warehouse=source)
                    .values_list("quantity", flat=True)
                    .first()
                    or 0
                    if source
                    else item.current_stock
                    - sum(b.quantity for b in item.balances.all())
                )
                if data["quantity"] > available:
                    form.add_error(
                        "quantity", f"Only {available:,} units available here."
                    )
                else:
                    Movement.objects.create(actor=request.user, **data)
                    update_balance(item, source, -data["quantity"])
                    update_balance(item, data["destination"], data["quantity"])
                    messages.success(
                        request, "Stock transferred. Total on hand is unchanged."
                    )
                    return redirect("locations")
    stock = InventoryItem.objects.filter(owner=owner).annotate(
        allocated=Sum("balances__quantity", default=0)
    )
    search = request.GET.get("q", "").strip()
    if search:
        stock = stock.filter(sku__icontains=search)
    page = Paginator(
        stock.prefetch_related("balances__warehouse").order_by("sku"), 25
    ).get_page(request.GET.get("page"))
    for item in page:
        item.free_units = item.current_stock - item.allocated
    return render(
        request,
        "dashboard/locations.html",
        {
            "sites": sites,
            "form": form,
            "stock": page,
            "search": search,
            "error": error,
            "moves": Movement.objects.filter(item__owner=owner)
            .select_related("item", "source", "destination", "actor")
            .order_by("-pk")[:10],
        },
        status=400 if error or form.errors else 200,
    )


class MessageForm(forms.Form):
    token = forms.UUIDField(widget=forms.HiddenInput)
    preview = forms.CharField(widget=forms.HiddenInput)
    body = forms.CharField(
        max_length=3000, label="Message", widget=forms.Textarea(attrs={"rows": 7})
    )
    confirm = forms.BooleanField(label="I have checked the message and recipient.")


@login_required
@write_access
def supplier_message(request, pk):
    owner = workspace(request)
    order = get_object_or_404(
        Order.objects.select_related("item", "supplier"),
        owner=owner,
        supplier__owner=owner,
        item__owner=owner,
        pk=pk,
    )
    recipient = order.supplier.contact_email
    enabled = (
        settings.SUPPLIER_EMAIL_ENABLED
        and not demo(owner)
        and writable(request)
        and bool(recipient)
    )
    subject = f"Purchase order {order.order_number}"
    body = (
        f"Hello {order.supplier.name},\n\nPlease confirm the delivery date for {order.order_number}.\n"
        f"{order.item.name} ({order.item.sku}) · {order.remaining_quantity:,} units outstanding\n"
        f"Expected {order.expected_delivery:%d %b %Y}\n\nThank you,\n{request.user.get_full_name() or request.user.username}"
    )
    preview = [
        order.pk,
        recipient,
        order.order_number,
        order.remaining_quantity,
        str(order.expected_delivery),
    ]
    form = MessageForm(
        request.POST if request.method == "POST" else None,
        initial={
            "token": uuid.uuid4(),
            "body": body,
            "preview": signing.dumps(preview),
        },
    )
    if request.method == "POST":
        if not enabled:
            raise PermissionDenied
        if form.is_valid():
            try:
                reviewed = signing.loads(form.cleaned_data["preview"], max_age=3600)
            except signing.BadSignature:
                reviewed = None
            if reviewed != preview:
                messages.error(
                    request,
                    "Order or recipient changed, or the preview expired. Review it again.",
                )
                return redirect("supplier_message", pk=pk)
            token = form.cleaned_data["token"]
            if order.emails.filter(token=token).exists():
                messages.info(request, "That submission has already been recorded.")
                return redirect("supplier_message", pk=pk)
            if not within_limit("supplier", owner.pk, 30):
                form.add_error(None, "Hourly email limit reached. Try again later.")
            else:
                entry, created = SupplierMessage.objects.get_or_create(
                    order=order,
                    token=token,
                    defaults=dict(
                        recipient=recipient,
                        actor=request.user,
                        body=form.cleaned_data["body"],
                    ),
                )
                if created:
                    try:
                        sent = EmailMessage(
                            subject,
                            entry.body,
                            to=[recipient],
                            reply_to=[request.user.email] if request.user.email else [],
                        ).send()
                        entry.status = "accepted" if sent else "failed"
                    except (OSError, SMTPException, ValueError):
                        entry.status = "unconfirmed"
                        logging.getLogger(__name__).warning(
                            "Unconfirmed supplier message %s", entry.pk
                        )
                    entry.save(update_fields=["status"])
                    if entry.status == "accepted":
                        messages.success(request, "Email accepted by the mail server.")
                    else:
                        messages.error(
                            request,
                            "Delivery unconfirmed. Check the mail server before retrying.",
                        )
                return redirect("supplier_message", pk=pk)
    return render(
        request,
        "dashboard/message.html",
        {
            "form": form,
            "order": order,
            "subject": subject,
            "recipient": recipient,
            "enabled": enabled,
            "history": order.emails.select_related("actor").order_by("-pk")[:20],
        },
    )

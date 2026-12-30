from functools import wraps

from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.core.exceptions import PermissionDenied
from django.dispatch import receiver

from .models import Audit, Owner
from shop.presentation import manager, request_roles


def actor_name(user):
    return (user.get_full_name() or user.get_username())[:150]


def audit(action, user=None, **details):
    return Audit.objects.create(
        action=action, actor=user, actor_name=actor_name(user) if user else "", details=details,
    )


def owner_id():
    roles = request_roles.get()
    if roles is not None and "owner" in roles:
        return roles["owner"]
    owner = Owner.objects.values_list("user_id", flat=True).first()
    if roles is not None:
        roles["owner"] = owner
    return owner


def is_owner(user):
    return user.is_authenticated and user.pk == owner_id()


def allowed(user, *permissions, legacy=False):
    if not user.is_authenticated:
        return False
    primary = owner_id()
    if primary is None and legacy:
        return True
    return user.pk == primary or all(user.has_perm(f"accounting.{permission}") for permission in permissions)


def can_manage_customer_club(user):
    return manager(user) or is_owner(user)


def can_read_customer_club(user):
    return can_manage_customer_club(user) or allowed(user, "read_customers", legacy=True)


def require(*permissions, legacy=False, owner=False):
    def decorate(view):
        @wraps(view)
        def guarded(request, *args, **kwargs):
            permitted = is_owner(request.user) if owner else allowed(request.user, *permissions, legacy=legacy)
            if request.method not in {"GET", "HEAD", "OPTIONS"}:
                permitted = permitted and (manager(request.user) or is_owner(request.user))
            if not permitted:
                raise PermissionDenied
            return view(request, *args, **kwargs)
        return guarded
    return decorate


def context(request):
    from .counter_services import can_post, can_view
    from .documents import Document

    user = request.user
    owner = is_owner(user)
    can_manage = manager(user)
    return {
        "ledger_owner": owner,
        "ledger_read": allowed(user, "read_ledger"),
        "ledger_post": (can_manage or owner) and allowed(user, "post_trade"),
        "ledger_photos": allowed(user, "read_ledger", "read_evidence"),
        "ledger_export": allowed(user, "read_ledger", "export_ledger"),
        "customer_read": allowed(user, "read_customers", legacy=True),
        "customer_club_access": can_read_customer_club(user),
        "checkout_write": can_post(user, Document.Direction.SALE),
        "counter_access": can_view(user) or can_post(user, Document.Direction.SALE),
        "counter_read": can_view(user),
    }


class AuditDenied:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = request_roles.set({} if request.method in ("GET", "HEAD") else None)
        try:
            response = self.get_response(request)
        finally:
            request_roles.reset(token)
        redirected_to_login = (
            response.status_code == 302 and response.get("Location", "").startswith("/login/?next=")
        )
        if response.status_code == 403 or redirected_to_login:
            user = getattr(request, "user", None)
            audit("denied", user if user and user.is_authenticated else None,
                  path=request.path[:300], method=request.method)
        return response


@receiver(user_logged_in)
def logged_in(sender, request, user, **kwargs):
    audit("login", user)


@receiver(user_logged_out)
def logged_out(sender, request, user, **kwargs):
    audit("logout", user)


@receiver(user_login_failed)
def login_failed(sender, credentials, **kwargs):
    audit("login_denied", username=str(credentials.get("username", ""))[:150])

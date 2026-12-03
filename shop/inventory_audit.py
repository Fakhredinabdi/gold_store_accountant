from functools import wraps

from django.db import connection, transaction


def log_actor(actor, action):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT set_config('ganjineh.audit_actor', %s, true), "
            "set_config('ganjineh.audit_name', %s, true), "
            "set_config('ganjineh.audit_action', %s, true)",
            [str(actor.pk), (actor.get_full_name() or actor.get_username())[:150], action],
        )


def audited(action):
    def decorate(view):
        @wraps(view)
        def recorded(request, *args, **kwargs):
            if request.method != "POST":
                return view(request, *args, **kwargs)
            with transaction.atomic():
                log_actor(request.user, action)
                return view(request, *args, **kwargs)
        return recorded
    return decorate

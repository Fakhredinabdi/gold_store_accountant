from PIL import Image
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from shop.forms import PhotoField
from . import vault_services
from .access import allowed
from .models import TransactionAttachment


def read_attachment(request):
    file = request.FILES.get("attachment")
    if not file:
        raise ValidationError("فایل را انتخاب کنید.")
    if file.size > 15 * 1024 * 1024:
        raise ValidationError("حداکثر حجم فایل ۱۵ مگابایت است.")
    if file.read(5) == b"%PDF-":
        file.seek(0)
        content = file.read()
        if b"%%EOF" not in content[-1024:]:
            raise ValidationError("فایل PDF کامل نیست.")
        return {"extension": "pdf", "content": content}
    file.seek(0)
    PhotoField().clean(file)
    with Image.open(file) as image:
        extension = image.format.lower()
    file.seek(0)
    return {"extension": extension, "content": file.read()}


def files_for(record, *, vault=False):
    # Corrections replace immutable records. Keep originals accessible across revisions.
    if vault:
        root = record.source_id or record.pk
        target = Q(event_id=root) | Q(event__source_id=root)
    else:
        root = record.revision.root_id if hasattr(record, "revision") else record.pk
        target = Q(document_id=root) | Q(document__revision__root_id=root)
    return TransactionAttachment.objects.filter(target).defer("content").select_related("actor")


@never_cache
@require_GET
def download(request, pk):
    from .counter_services import can_post

    file = get_object_or_404(TransactionAttachment.objects.defer("content").select_related("document"), pk=pk)
    if file.event_id:
        vault_services.require_manager(request.user)
    elif not (allowed(request.user, "read_ledger", "read_evidence") or (
        can_post(request.user, file.document.direction) and (
            file.document.actor_id == request.user.pk or file.actor_id == request.user.pk
        )
    )):
        raise PermissionDenied
    if not file.extension.isalnum():
        raise Http404
    response = HttpResponse(bytes(file.content), content_type="application/octet-stream")
    response["Content-Disposition"] = f'attachment; filename="kamand-{pk}.{file.extension}"'
    return response

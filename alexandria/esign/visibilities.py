"""Visibility classes for signatures, add them to `ALEXANDRIA_VISIBILITY_CLASSES`.

Without them, all signatures and signature requests are visible, like any
model without a visibility. A host can also write its own handlers with the
querysets of the models (`for_files`, `for_documents`, `created_by`).
"""

from generic_permissions.config import VisibilitiesConfig
from generic_permissions.visibilities import filter_queryset_for

from alexandria.core.models import File
from alexandria.core.utils import get_user_and_group_from_request

from .models import Signature, SignatureRequest


def visible_files(request):
    """Return the files visible to the user of `request`.

    Applies the configured `File` visibilities, like the file endpoint does.
    """
    files = File.objects.all()
    for handler in VisibilitiesConfig.get_handlers(File):
        files = handler(files, request)
    return files


class OwnSignatureRequestsVisibility:
    """Only the requesting user and group see a signature request.

    Requests contain personal data like the registration link of the provider.
    Finished signatures are shown with `Signature` instead.
    """

    @filter_queryset_for(SignatureRequest)
    def filter_queryset_for_signature_request(self, queryset, request):
        user, group = get_user_and_group_from_request(request)
        return queryset.created_by(user, group)


class SignatureFileVisibility:
    """Signatures are visible to everyone who sees their file."""

    @filter_queryset_for(Signature)
    def filter_queryset_for_signature(self, queryset, request):
        return queryset.for_files(visible_files(request))

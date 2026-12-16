from django_filters import FilterSet, UUIDFilter

from . import models


class SignatureRequestFilterSet(FilterSet):
    document = UUIDFilter(field_name="source_file__document")

    class Meta:
        model = models.SignatureRequest
        fields = ["source_file", "document", "status", "kind", "signature_type"]


class SignatureFilterSet(FilterSet):
    document = UUIDFilter(field_name="signed_file__document")

    class Meta:
        model = models.Signature
        fields = [
            "signed_file",
            "document",
            "kind",
            "signature_type",
            "signature_request",
        ]

from generic_permissions.visibilities import VisibilityViewMixin
from rest_framework.mixins import CreateModelMixin, ListModelMixin, RetrieveModelMixin
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.status import HTTP_200_OK, HTTP_201_CREATED
from rest_framework.viewsets import GenericViewSet
from rest_framework_json_api.views import (
    AutoPrefetchMixin,
    PreloadIncludesMixin,
    RelatedMixin,
)

from . import api, models, serializers
from .filters import SignatureFilterSet, SignatureRequestFilterSet


class SignatureRequestViewSet(
    VisibilityViewMixin,
    AutoPrefetchMixin,
    PreloadIncludesMixin,
    RelatedMixin,
    CreateModelMixin,
    RetrieveModelMixin,
    ListModelMixin,
    GenericViewSet,
):
    """Start signing or stamping (POST) and poll (GET) signature requests.

    The frontend does not know which backend implementation is used. It
    starts a request, shows `action_url` if set, and polls until the request
    is completed. Stamps are finished right away.

    Only one unfinished request per document is allowed. A running request
    of the same user and group is returned instead of creating a new one.
    See `alexandria.esign.visibilities` for who sees which requests.

    Write access is checked as `sign` or `stamp` object permission on the
    document (see `alexandria.esign.permissions`), not with permissions on
    this model.
    """

    # Signing needs a user and group, also with anonymous write enabled
    permission_classes = (IsAuthenticated,)
    serializer_class = serializers.SignatureRequestSerializer
    queryset = models.SignatureRequest.objects.select_related(
        "source_file__document"
    ).prefetch_related(
        "signatures", "source_file__document__files__contained_signatures"
    )
    filterset_class = SignatureRequestFilterSet

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()

        # A running request of the same user and group is resumed
        status = HTTP_201_CREATED if serializer.created else HTTP_200_OK
        return Response(serializer.data, status=status)

    def retrieve(self, request, *args, **kwargs):
        signature_request = api.poll_signature_request(self.get_object())
        return Response(self.get_serializer(signature_request).data)


class SignatureViewSet(
    VisibilityViewMixin,
    AutoPrefetchMixin,
    PreloadIncludesMixin,
    RelatedMixin,
    RetrieveModelMixin,
    ListModelMixin,
    GenericViewSet,
):
    """Signatures and stamps, read only.

    Created by the backend when a signature request finishes.
    """

    permission_classes = (IsAuthenticated,)
    serializer_class = serializers.SignatureSerializer
    queryset = models.Signature.objects.select_related(
        "signed_file__document", "signature_request"
    ).prefetch_related("signed_file__document__files__contained_signatures")
    filterset_class = SignatureFilterSet

import json

from django.conf import settings
from django.http import Http404, HttpResponseBadRequest, HttpResponseRedirect
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.module_loading import import_string
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from generic_permissions.permissions import PermissionViewMixin
from generic_permissions.visibilities import VisibilityViewMixin
from rest_framework.exceptions import NotFound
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

from alexandria.core.utils import get_user_and_group_from_request

from . import api, models, serializers
from .backends.deepsign_hash_sign import DeepSignHashSignBackend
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


def deepsign_enabled() -> bool:
    """Whether DeepSign is the configured backend.

    The connection endpoints return 404 otherwise.
    """
    backend = settings.ALEXANDRIA_ESIGN_BACKEND
    return bool(backend) and issubclass(import_string(backend), DeepSignHashSignBackend)


class DeepSignServiceAccountViewSet(
    PermissionViewMixin,
    VisibilityViewMixin,
    CreateModelMixin,
    RetrieveModelMixin,
    ListModelMixin,
    GenericViewSet,
):
    """Connection state of the DeepSign service account of the user's group.

    POST starts the connection and returns the DeepSign `connection_url`.
    """

    permission_classes = (IsAuthenticated,)
    serializer_class = serializers.DeepSignServiceAccountSerializer
    queryset = models.DeepSignServiceAccount.objects.all()

    def initial(self, request, *args, **kwargs):
        # Authentication first, anonymous users don't learn the backend
        super().initial(request, *args, **kwargs)
        if not deepsign_enabled():
            raise NotFound()

    def get_queryset(self):
        # The connection URL contains the state token, only expose own group
        _user, group = get_user_and_group_from_request(self.request)
        return super().get_queryset().for_group(group)


@method_decorator(csrf_exempt, name="dispatch")
class DeepSignCallbackView(View):
    """Receive service account credentials from DeepSign.

    DeepSign makes the admin's browser post a form (`response_mode=form_post`)
    to this endpoint, so it is unauthenticated. The request is authenticated
    by the state token handed out with the connection URL.
    """

    http_method_names = ["post"]

    def post(self, request):
        if not deepsign_enabled():
            raise Http404()
        try:
            state = json.loads(request.POST["state"])
            account = models.DeepSignServiceAccount.objects.get(
                group=state["group"], state_token=state["token"]
            )
            account.account_id = request.POST["service_account_id"]
            account.username = request.POST["service_account_username"]
            account.password = request.POST["service_account_password"]
        except (
            KeyError,
            TypeError,
            json.JSONDecodeError,
            models.DeepSignServiceAccount.DoesNotExist,
        ):
            return HttpResponseBadRequest()

        account.connected_at = timezone.now()
        # Invalidate the state, a callback can only be used once
        account.state_token = models.make_state_token()
        account.save()

        return HttpResponseRedirect(settings.ALEXANDRIA_DEEPSIGN_CALLBACK_REDIRECT_URL)

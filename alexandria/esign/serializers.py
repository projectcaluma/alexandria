from django.utils.translation import gettext as _
from generic_permissions.visibilities import VisibilityResourceRelatedField
from rest_framework.exceptions import PermissionDenied
from rest_framework_json_api import serializers

from alexandria.core.models import File
from alexandria.core.serializers import BaseSerializer
from alexandria.core.utils import get_user_and_group_from_request

from . import api, models
from .backends.deepsign_hash_sign import build_connection_url
from .permissions import has_document_permission
from .visibilities import visible_files


class CurrentMixin:
    """`is_current` of signatures and signature requests."""

    def _current_signature_ids(self, document):
        """Ids of the signatures contained in the latest file.

        Empty once the document got a new version unrelated to signatures,
        see `api.current_signatures`.
        """
        # Shared by all records of a list response
        cache = self.context.setdefault("esign_current_signatures", {})
        if document.pk not in cache:
            cache[document.pk] = {s.pk for s in api.current_signatures(document)}
        return cache[document.pk]


class SignatureRequestSerializer(CurrentMixin, BaseSerializer):
    """Start signing or stamping a file (POST), poll the state (GET).

    Only the latest original of a document can be signed or stamped, in a
    file type the backend supports, by a user who sees it, has the `sign` or
    `stamp` permission and whose group is enabled at the backend.
    """

    source_file = VisibilityResourceRelatedField(queryset=File.objects.all())
    kind = serializers.ChoiceField(
        choices=models.SignatureKind.choices,
        default=models.SignatureKind.SIGNATURE,
    )
    is_current = serializers.SerializerMethodField()

    included_serializers = {
        "source_file": "alexandria.core.serializers.FileSerializer",
    }

    def get_is_current(self, signature_request):
        """Whether the request is on, or its result in, the latest file."""
        document = signature_request.source_file.document
        if api.latest_original(document) == signature_request.source_file:
            return True
        current = self._current_signature_ids(document)
        return any(s.pk in current for s in signature_request.signatures.all())

    def validate_source_file(self, source_file):
        request = self.context.get("request")
        # The relation field only applies visibilities when reading
        if not visible_files(request).filter(pk=source_file.pk).exists():
            raise serializers.ValidationError(_("File not found."))
        return source_file

    def validate(self, data):
        data = super().validate(data)
        request = self.context.get("request")
        user, group = get_user_and_group_from_request(request)

        kind = models.SignatureKind(data["kind"])
        if not has_document_permission(
            request, data["source_file"].document, kind.permission_action
        ):
            raise PermissionDenied()
        # The backend signs with the account of `created_by_group` for the
        # person `created_by_user`, never values passed by the client
        data["created_by_user"] = user
        data["created_by_group"] = group
        return data

    def create(self, validated_data):
        """Start the request, see `api.start_signature_request`.

        `self.created` tells the view whether a running request of the same
        user and group was returned instead.
        """
        signature_request, self.created = api.start_signature_request(
            validated_data["source_file"],
            validated_data["kind"],
            user=validated_data["created_by_user"],
            group=validated_data["created_by_group"],
        )
        return signature_request

    class Meta:
        model = models.SignatureRequest
        fields = BaseSerializer.Meta.fields + (
            "source_file",
            "kind",
            "signature_type",
            "status",
            "timeout",
            "action_url",
            "provider_status",
            "is_current",
        )
        read_only_fields = (
            "signature_type",
            "status",
            "timeout",
            "action_url",
            "provider_status",
        )
        # The unique constraint on active requests is handled by
        # `api.start_signature_request`
        validators = []


class SignatureSerializer(CurrentMixin, BaseSerializer):
    """Signatures and stamps, created by the backend, never changed."""

    is_current = serializers.SerializerMethodField()

    included_serializers = {
        "signed_file": "alexandria.core.serializers.FileSerializer",
        "signature_request": SignatureRequestSerializer,
    }

    def get_is_current(self, signature):
        """Whether the signature is still contained in the latest file."""
        current = self._current_signature_ids(signature.signed_file.document)
        return signature.pk in current

    class Meta:
        model = models.Signature
        fields = BaseSerializer.Meta.fields + (
            "signed_file",
            "signature_request",
            "kind",
            "signature_type",
            "signer_name",
            "signed_at",
            "signature_hash",
            "is_current",
        )
        read_only_fields = fields


class DeepSignServiceAccountSerializer(BaseSerializer):
    connection_url = serializers.SerializerMethodField()

    def get_connection_url(self, account):
        """Only returned to the user starting the connection.

        The URL contains the state token which authenticates the callback,
        anyone knowing it could replace the credentials of the group.
        """
        view = self.context.get("view")
        if getattr(view, "action", None) != "create":
            return None
        return build_connection_url(account)

    def create(self, validated_data):
        """Start (or restart) the connection for the group of the user.

        A new state token invalidates connection URLs handed out before.
        """
        _user, group = get_user_and_group_from_request(self.context.get("request"))
        account, _created = models.DeepSignServiceAccount.objects.update_or_create(
            group=group,
            defaults={
                "state_token": models.make_state_token(),
                "modified_by_user": validated_data["modified_by_user"],
                "modified_by_group": validated_data["modified_by_group"],
            },
            create_defaults={**validated_data, "group": group},
        )
        return account

    class Meta:
        model = models.DeepSignServiceAccount
        # Same as the URL, the default would be "deep-sign-service-accounts"
        resource_name = "deepsign-service-accounts"
        fields = BaseSerializer.Meta.fields + (
            "group",
            "connected_at",
            "connection_url",
        )
        read_only_fields = ("group", "connected_at")

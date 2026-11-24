from django.utils.translation import gettext as _
from generic_permissions.visibilities import VisibilityResourceRelatedField
from rest_framework.exceptions import PermissionDenied
from rest_framework_json_api import serializers
from rest_framework_json_api.relations import SerializerMethodResourceRelatedField

from alexandria.core.models import File
from alexandria.core.serializers import BaseSerializer
from alexandria.core.utils import get_user_and_group_from_request

from . import api, models
from .backends.deepsign_hash_sign import build_connection_url
from .permissions import has_document_permission
from .visibilities import visible_files


class CurrentMixin:
    """`is_current` of signatures and signature requests."""

    def _is_current_file(self, file):
        """Whether `file` is still part of the latest version.

        False once the document got a new version unrelated to signatures,
        see `api.current_files`.
        """
        # Shared by all records of a list response
        cache = self.context.setdefault("esign_current_files", {})
        if file.document_id not in cache:
            cache[file.document_id] = {f.pk for f in api.current_files(file.document)}
        return file.pk in cache[file.document_id]


class SignatureRequestSerializer(CurrentMixin, BaseSerializer):
    """Start signing or stamping a file (POST), poll the state (GET).

    Only the latest original of a document can be signed or stamped, in a
    file type the backend supports, by a user who sees it, has the `sign` or
    `stamp` permission and whose group is enabled at the backend.
    """

    file = VisibilityResourceRelatedField(queryset=File.objects.all())
    kind = serializers.ChoiceField(
        choices=models.SignatureKind.choices,
        default=models.SignatureKind.SIGNATURE,
    )
    is_current = serializers.SerializerMethodField()
    signer_name = serializers.SerializerMethodField()
    # `SerializerMethodResourceRelatedField` instead of
    # `VisibilitySerializerMethodResourceRelatedField`: the latter fails while
    # no signed file exists yet (before the request is done). The visibility
    # check isn't needed, the signed file belongs to the same document as `file`.
    signed_file = SerializerMethodResourceRelatedField(model=File, read_only=True)

    included_serializers = {
        "file": "alexandria.core.serializers.FileSerializer",
        "signed_file": "alexandria.core.serializers.FileSerializer",
    }

    def _signature(self, signature_request):
        return next(iter(signature_request.signatures.all()), None)

    def get_is_current(self, signature_request):
        """Whether the result is still part of the latest file."""
        return self._is_current_file(signature_request.file)

    def get_signer_name(self, signature_request):
        """Name in the signing certificate, may differ from the user."""
        signature = self._signature(signature_request)
        return signature.signer_name if signature else None

    def get_signed_file(self, signature_request):
        """New version created by the signature, unset until done."""
        signature = self._signature(signature_request)
        return signature.file if signature else None

    def validate_file(self, file):
        request = self.context.get("request")
        # The relation field only applies visibilities when reading
        if not visible_files(request).filter(pk=file.pk).exists():
            raise serializers.ValidationError(_("File not found."))
        return file

    def validate(self, data):
        data = super().validate(data)
        request = self.context.get("request")
        user, group = get_user_and_group_from_request(request)

        kind = models.SignatureKind(data["kind"])
        if not has_document_permission(
            request, data["file"].document, kind.permission_action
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
            validated_data["file"],
            validated_data["kind"],
            user=validated_data["created_by_user"],
            group=validated_data["created_by_group"],
        )
        return signature_request

    class Meta:
        model = models.SignatureRequest
        fields = BaseSerializer.Meta.fields + (
            "file",
            "kind",
            "signature_type",
            "status",
            "timeout",
            "action_url",
            "provider_status",
            "is_current",
            "signer_name",
            "signed_file",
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

    # With an explicit queryset: for `read_only=True`, generic_permissions
    # filters the queryset of the parent model (`Signature`) instead of the
    # related one and always returns null. The view is read only anyway.
    file = VisibilityResourceRelatedField(queryset=File.objects.all())
    signature_request = VisibilityResourceRelatedField(
        queryset=models.SignatureRequest.objects.all()
    )
    is_current = serializers.SerializerMethodField()

    included_serializers = {
        "file": "alexandria.core.serializers.FileSerializer",
        "signature_request": SignatureRequestSerializer,
    }

    def get_is_current(self, signature):
        """Whether the signature is still part of the latest file."""
        return self._is_current_file(signature.file)

    class Meta:
        model = models.Signature
        fields = BaseSerializer.Meta.fields + (
            "file",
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

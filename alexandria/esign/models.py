import secrets

from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from alexandria.core.models import File, UUIDModel

from .fields import EncryptedTextField
from .permissions import SIGN, STAMP


def make_state_token():
    return secrets.token_urlsafe(32)


class SignatureType(models.TextChoices):
    TIMESTAMP = "timestamp", _("Timestamp")
    ADVANCED = "advanced", _("Advanced")
    QUALIFIED = "qualified", _("Qualified")


class SignatureKind(models.TextChoices):
    """What was requested, independent of the technical `SignatureType`.

    Depending on the provider a stamp is e.g. a timestamp or a qualified seal.
    """

    SIGNATURE = "signature", _("Signature")
    STAMP = "stamp", _("Stamp")

    @property
    def permission_action(self) -> str:
        """Object permission on the document needed to start this kind."""
        return {self.SIGNATURE: SIGN, self.STAMP: STAMP}[self]


class SignatureRequestStatus(models.TextChoices):
    OPEN = "open", _("Open")
    REQUESTED = "requested", _("Requested")
    DONE = "done", _("Done")
    # Past the timeout, the cleanup task fetches the final state (the user
    # may have confirmed in the meantime)
    EXPIRED = "expired", _("Expired")
    TIMEOUT = "timeout", _("Timeout")
    REJECTED = "rejected", _("Rejected")
    # The user has to register with the provider first (`action_url`). Ends
    # the request, the user starts a new one after registering.
    REGISTRATION_REQUIRED = "registration_required", _("Registration required")
    # The document got a newer version while signing, signing it would undo
    # those changes
    OUTDATED = "outdated", _("Outdated")
    # The signature could not be embedded into the PDF
    FAILED = "failed", _("Failed")


ACTIVE_SIGNATURE_REQUEST_STATUSES = (
    SignatureRequestStatus.OPEN,
    SignatureRequestStatus.REQUESTED,
)


class FileRelatedQuerySet(models.QuerySet):
    """Building blocks for visibilities, both models belong to a `File`.

    `file_field` is the relation to that file, set by the subclasses.
    """

    file_field: str

    def _filter_file(self, lookup, value):
        return self.filter(**{f"{self.file_field}{lookup}": value})

    def for_files(self, files):
        """Limit to `files`, e.g. the files visible to a user."""
        return self._filter_file("__in", files)

    def for_document(self, document):
        return self._filter_file("__document", document)

    def for_documents(self, documents):
        return self._filter_file("__document__in", documents)

    def created_by(self, user, group):
        """Created by `user` acting for `group`.

        The same user acting for another group (organisation) is someone else,
        e.g. signs with the account of that group.
        """
        return self.filter(created_by_user=user, created_by_group=group)


class SignatureQuerySet(FileRelatedQuerySet):
    file_field = "signed_file"


class SignatureRequestQuerySet(FileRelatedQuerySet):
    file_field = "source_file"

    def for_file(self, file):
        return self._filter_file("", file)

    def active(self):
        """Waiting for the provider, including requests past the timeout."""
        return self.filter(status__in=ACTIVE_SIGNATURE_REQUEST_STATUSES)

    def expired(self):
        """Still active, but past the timeout.

        `end_expired_request` sets them to `expired`.
        """
        return self.active().filter(timeout__lte=timezone.now())

    def awaiting_final_check(self):
        """Status `expired`: waiting for the final state from the provider.

        Fetched by the cleanup task, see `api.fetch_final_state`.
        """
        return self.filter(status=SignatureRequestStatus.EXPIRED)

    def blocking(self):
        """Active and not expired: no other request or stamp may start.

        Finishing it creates a new version, signing or stamping the current
        version in the meantime would make it outdated.
        """
        return self.active().filter(
            models.Q(timeout__isnull=True) | models.Q(timeout__gt=timezone.now())
        )


class SignatureRequest(UUIDModel):
    """A signature or stamp started by a user, with its state at the provider.

    The requesting user is stored in `created_by_user`. The `provider_*`
    fields and `prepared_content` are managed by the configured backend.
    """

    Status = SignatureRequestStatus
    Kind = SignatureKind
    Type = SignatureType

    source_file = models.ForeignKey(
        File,
        on_delete=models.CASCADE,
        related_name="signature_requests",
        help_text=_("File to be signed"),
    )
    kind = models.CharField(
        _("Kind"), max_length=16, choices=Kind.choices, default=Kind.SIGNATURE
    )
    signature_type = models.CharField(
        _("Signature type"),
        max_length=16,
        choices=Type.choices,
        null=True,
        blank=True,
        help_text=_("Technical type of the signature, set by the backend"),
    )
    status = models.CharField(
        _("Status"),
        max_length=32,
        choices=Status.choices,
        default=Status.OPEN,
        db_index=True,
    )
    timeout = models.DateTimeField(
        _("Timeout"),
        null=True,
        blank=True,
        help_text=_("After this point in time the request is cleaned up"),
    )
    action_url = models.URLField(
        _("Action URL"),
        max_length=2048,
        null=True,
        blank=True,
        help_text=_("URL the user has to open, e.g. an external signing tool"),
    )
    provider_reference = models.CharField(
        _("Provider reference"),
        max_length=255,
        null=True,
        blank=True,
        help_text=_("ID of the request at the provider"),
    )
    provider_status = models.CharField(
        _("Provider status"),
        max_length=255,
        null=True,
        blank=True,
        help_text=_("Raw status of the request at the provider"),
    )
    provider_data = models.JSONField(
        _("Provider data"),
        default=dict,
        help_text=_("Backend specific state kept between polls"),
    )
    prepared_content = models.BinaryField(
        _("Prepared content"),
        null=True,
        blank=True,
        help_text=_("PDF with reserved signature space, kept between polls"),
    )

    objects = SignatureRequestQuerySet.as_manager()

    class Meta:
        verbose_name = _("Signature request")
        verbose_name_plural = _("Signature requests")
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["source_file"],
                condition=models.Q(status__in=ACTIVE_SIGNATURE_REQUEST_STATUSES),
                name="unique_active_signature_request_per_file",
                violation_error_message=_(
                    "A signature process for this file is already in progress."
                ),
            )
        ]

    def __str__(self):
        return f"{self.source_file_id} ({self.status})"

    @property
    def is_active(self):
        return self.status in ACTIVE_SIGNATURE_REQUEST_STATUSES


class Signature(UUIDModel):
    """Metadata of a signature embedded in a file."""

    Kind = SignatureKind
    Type = SignatureType

    signed_file = models.ForeignKey(
        File,
        on_delete=models.CASCADE,
        related_name="created_signatures",
        help_text=_("New file version containing the signature"),
    )
    containing_files = models.ManyToManyField(
        File,
        related_name="contained_signatures",
        help_text=_("Files containing this signature"),
    )
    signature_request = models.ForeignKey(
        SignatureRequest,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="signatures",
    )
    kind = models.CharField(
        _("Kind"), max_length=16, choices=Kind.choices, default=Kind.SIGNATURE
    )
    signature_type = models.CharField(
        _("Signature type"), max_length=16, choices=Type.choices
    )
    signer_name = models.CharField(
        _("Signer name"),
        max_length=255,
        blank=True,
        help_text=_("Name read from the signature certificate"),
    )
    signed_at = models.DateTimeField(_("Signed at"))
    signature_hash = models.CharField(_("Signature hash"), max_length=255)

    objects = SignatureQuerySet.as_manager()

    class Meta:
        verbose_name = _("Signature")
        verbose_name_plural = _("Signatures")
        ordering = ["-signed_at"]

    def __str__(self):
        return (
            f"{self.get_signature_type_display()} {self.signer_name} ({self.signed_at})"
        )


class DeepSignServiceAccountQuerySet(models.QuerySet):
    def for_group(self, group):
        return self.filter(group=group)

    def connected(self):
        return self.filter(connected_at__isnull=False)


class DeepSignServiceAccount(UUIDModel):
    """DeepSign service account of a group (organisation).

    Created when the connection is started. DeepSign delivers the credentials
    through the callback, which is authenticated with `state_token`.
    """

    group = models.CharField(_("Group"), max_length=255, unique=True)
    state_token = models.CharField(
        _("State token"), max_length=64, unique=True, default=make_state_token
    )
    account_id = models.CharField(_("Account ID"), max_length=255, blank=True)
    username = models.CharField(_("Username"), max_length=255, blank=True)
    password = EncryptedTextField(_("Password"), blank=True)
    connected_at = models.DateTimeField(_("Connected at"), null=True, blank=True)

    objects = DeepSignServiceAccountQuerySet.as_manager()

    class Meta:
        verbose_name = _("DeepSign service account")
        verbose_name_plural = _("DeepSign service accounts")

    def __str__(self):
        return self.group

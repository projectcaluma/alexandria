import hashlib
import logging
from datetime import timedelta

from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import APIException, ValidationError

from alexandria.core.api import create_file
from alexandria.core.models import Document, File
from alexandria.core.utils import get_user_and_group_from_request

from . import models, pdf
from .backends import get_backend
from .backends.base import SignatureBackend, SignatureProviderError
from .permissions import SIGN, STAMP, has_document_permission

log = logging.getLogger(__name__)

# Timeout of a new request until the backend sets its own. Ends the request if
# the process dies while waiting for the provider, otherwise it would block the
# document forever.
START_TIMEOUT = timedelta(minutes=10)


def is_signable(file: File, backend: SignatureBackend) -> bool:
    """Return whether `backend` can sign or stamp `file`."""
    return (
        file.variant == File.Variant.ORIGINAL
        and file.mime_type in backend.signable_mime_types
    )


class OutdatedFileError(APIException):
    """The file to sign is no longer the latest version of its document."""

    status_code = 409
    default_detail = _(
        "The document was changed, only the latest version can be signed."
    )
    default_code = "outdated_file"


def _cached_originals(document: Document) -> list[File]:
    """Return the original files of `document`, newest first.

    Uses the prefetched `files`, so document lists don't make extra queries
    per document. The result is stored on the document object, `can_sign` and
    `current_signatures` both need it. It is not refreshed: load the document
    again after adding files.
    """
    if not hasattr(document, "_esign_originals"):
        # Newest first because of `File.Meta.ordering`
        document._esign_originals = [
            f for f in document.files.all() if f.variant == File.Variant.ORIGINAL
        ]
    return document._esign_originals


def latest_original(document: Document) -> File | None:
    """Return the latest original of `document`, from the prefetched `files`.

    May be outdated, for display only. Check with `is_latest` before signing,
    it queries the database.
    """
    originals = _cached_originals(document)
    return originals[0] if originals else None


def current_signatures(document: Document) -> list[models.Signature]:
    """Return the signatures created here that the latest file still contains.

    Signing and stamping add incremental updates and keep the existing
    signatures, so `store_signed_file` copies them into the new version. Any
    other new version (replace, WebDAV, conversion) has no recorded
    signatures, even if the PDF contains some.

    Uses `files` and `files__contained_signatures` if prefetched. Cached on
    the document and not refreshed, like `_cached_originals`.
    """
    if not hasattr(document, "_esign_current_signatures"):
        latest = latest_original(document)
        document._esign_current_signatures = (
            list(latest.contained_signatures.all()) if latest else []
        )
    return document._esign_current_signatures


def is_latest(file: File) -> bool:
    """Return whether `file` is the latest original of its document.

    Always queries the database: signing an older version would store its
    content as newest version and undo later changes.
    """
    return file.document.get_latest_original().pk == file.pk


def end_expired_request(signature_request: models.SignatureRequest) -> None:
    """Set an active request past its timeout to `expired`.

    No provider call, so ending it never fails or waits for the provider.
    The cleanup task fetches the final state, see `fetch_final_state`.
    """
    if (
        not signature_request.is_active
        # Not started at the provider yet
        or signature_request.timeout is None
        or signature_request.timeout > timezone.now()
    ):
        return

    signature_request.status = models.SignatureRequest.Status.EXPIRED
    signature_request.save()


def fetch_final_state(signature_request: models.SignatureRequest) -> None:
    """Fetch the final state of an expired request from the provider.

    A signature confirmed in the meantime is stored, unless the document got
    a newer version since (`outdated`). If the provider is not available,
    the request stays `expired` and is retried until the backend's
    `final_check_max_age` after the timeout, then it ends with `timeout`.
    """
    if signature_request.status != models.SignatureRequest.Status.EXPIRED:
        return

    backend = get_backend()
    try:
        if backend:
            backend.fetch_final_state(signature_request)
    except SignatureProviderError:
        if timezone.now() < signature_request.timeout + backend.final_check_max_age:
            log.warning(
                "Final state of signature request %s not available, retrying",
                signature_request.pk,
            )
            return
        log.exception(
            "Final state of signature request %s not available", signature_request.pk
        )
    except OutdatedFileError:
        # Storing the signature would undo the changes of the newer version
        signature_request.status = models.SignatureRequest.Status.OUTDATED
    except Exception:
        log.exception(
            "Final state of signature request %s failed", signature_request.pk
        )

    if signature_request.status == models.SignatureRequest.Status.EXPIRED:
        signature_request.status = models.SignatureRequest.Status.TIMEOUT
    if signature_request.status != models.SignatureRequest.Status.DONE:
        signature_request.prepared_content = None
    signature_request.save()


def can_sign(document: Document, request, cache: dict | None = None) -> bool:
    """Return whether the user of `request` can sign the latest file.

    Pass the same `cache` dict for all documents of a request, so the
    backend's group check runs once per group.
    """
    return _is_allowed(document, request, SIGN, cache)


def can_stamp(document: Document, request, cache: dict | None = None) -> bool:
    """Return whether the user of `request` can stamp the latest file.

    See `can_sign`, both can share the same `cache`.
    """
    return _is_allowed(document, request, STAMP, cache)


def _is_allowed(document: Document, request, action: str, cache: dict | None) -> bool:
    _user, group = get_user_and_group_from_request(request)
    if not group:
        return False

    backend = get_backend()
    originals = _cached_originals(document)
    if backend is None or not originals or not is_signable(originals[0], backend):
        return False

    cache = {} if cache is None else cache
    if group not in cache:
        cache[group] = backend.is_enabled_for(group)

    return cache[group] and has_document_permission(request, document, action)


class SignatureInProgressError(APIException):
    """Another signature process on the document is not finished yet."""

    status_code = 400
    default_detail = _("A signature process for this document is already in progress.")
    default_code = "signature_in_progress"


def end_expired_requests(file: File) -> None:
    """Set the requests of all users on `file` past their timeout to `expired`.

    Normally done by the cleanup task. Requests past their timeout don't block
    new ones (see `SignatureRequestQuerySet.blocking`). They are still active
    in the database though, and the unique constraint allows only one active
    request per file, so they have to be set to `expired` first.
    """
    for expired in models.SignatureRequest.objects.expired().for_file(file):
        end_expired_request(expired)


def start_signature_request(
    file: File,
    kind: models.SignatureKind,
    user: str | None,
    group: str | None,
    data: dict | None = None,
) -> tuple[models.SignatureRequest, bool]:
    """Start signing or stamping `file`.

    Returns `(signature_request, created)`. `created` is false if the same
    user and group already has a running signature request for the file,
    that request is returned instead of starting a new one.

    Checks that the backend is enabled for `group`, supports the file type
    and that `file` is the latest original of its document. Visibility and
    permissions are checked by the caller.

    Only one request per document can run at a time: finishing it creates a
    new version, which would make any other request on the document
    outdated. Raises `SignatureInProgressError` otherwise.

    Stamps need no confirmation and are finished right away. `data` is passed
    to the backend when stamping, e.g. a visible stamp image.
    """
    backend = get_backend()
    if backend is None or not backend.is_enabled_for(group):
        raise ValidationError(_("Your organisation is not configured for signing."))
    if not is_signable(file, backend):
        raise ValidationError(_("This file type can't be signed."))
    if not is_latest(file):
        # The signed file becomes the newest version
        raise ValidationError(_("Only the latest version of a document can be signed."))

    end_expired_requests(file)

    blocking = models.SignatureRequest.objects.blocking().for_document(file.document)
    if kind == models.SignatureKind.SIGNATURE:
        own = blocking.created_by(user, group).for_file(file).first()
        if own:
            return own, False
    if blocking.exists():
        raise SignatureInProgressError()

    try:
        # Committed before calling the provider, so the unique constraint on
        # active requests holds while waiting for it. The timeout ends the
        # request if this process dies, the backend sets the actual one.
        signature_request = models.SignatureRequest.objects.create(
            source_file=file,
            kind=kind,
            timeout=timezone.now() + START_TIMEOUT,
            created_by_user=user,
            created_by_group=group,
            modified_by_user=user,
            modified_by_group=group,
        )
    except IntegrityError:
        # Started concurrently
        raise SignatureInProgressError()

    try:
        if kind == models.SignatureKind.STAMP:
            backend.stamp(signature_request, data=data or {})
        else:
            backend.request_signature(signature_request)
    except Exception:
        signature_request.status = models.SignatureRequest.Status.FAILED
        signature_request.prepared_content = None
        raise
    finally:
        signature_request.save()

    return signature_request, True


def poll_signature_request(
    signature_request: models.SignatureRequest,
) -> models.SignatureRequest:
    """Fetch the state of an active request from the backend.

    Finishes the signature once the provider returns it. Returns the updated
    request. Without backend (signing disabled afterwards) the state is kept,
    so a running request continues once the backend is back.

    If the provider is not available (`SignatureProviderError`), the state is
    kept for the next poll. Any other error ends the request as `failed`,
    polling again would fail the same way.
    """
    backend = get_backend()
    if not signature_request.is_active or backend is None:
        return signature_request

    with transaction.atomic():
        # Lock, so concurrent polls don't finish the signature twice. A poll
        # already running holds the lock, skip instead of waiting for its
        # provider calls.
        locked = (
            models.SignatureRequest.objects.select_for_update(
                skip_locked=True, of=("self",)
            )
            .filter(pk=signature_request.pk)
            .first()
        )
        if locked is None or not locked.is_active:
            return signature_request

        if not is_latest(locked.source_file):
            # Finishing would undo the changes of the newer version
            locked.status = models.SignatureRequest.Status.OUTDATED
            locked.prepared_content = None
        elif locked.timeout and locked.timeout <= timezone.now():
            end_expired_request(locked)
            return locked
        else:
            try:
                # Savepoint, so a failed poll leaves no partial changes
                with transaction.atomic():
                    backend.poll_signature(locked)
            except SignatureProviderError:
                raise
            except Exception:
                log.exception("Polling signature request %s failed", locked.pk)
                locked.status = models.SignatureRequest.Status.FAILED
                locked.prepared_content = None
        locked.save()
        return locked


def stamp_file(
    file: File, user: str | None, group: str | None, data: dict | None = None
) -> models.Signature:
    """Stamp `file`, e.g. by an automated process of the host.

    Same rules as stamping through the API, without visibility and permission
    checks. Returns the new signature, its `signed_file` is the stamped version.
    """
    signature_request, _created = start_signature_request(
        file, models.SignatureKind.STAMP, user=user, group=group, data=data
    )
    # `store_signed_file` records one signature per request
    return signature_request.signatures.get()


@transaction.atomic()
def store_signed_file(
    original: File,
    content: bytes,
    signature: bytes,
    signature_type: models.SignatureType,
    user: str | None,
    group: str | None,
    signature_request: models.SignatureRequest | None = None,
) -> models.Signature:
    """Store the signed file as new version of the document.

    The original file stays untouched. Signer name and date are read from
    the embedded signature, so they may differ from the requesting user.
    If `signature_request` is given, it is set to `done`, the caller saves it.

    Limitations: records one `Signature`, read from the last signature in the
    PDF, and stores the new version with the name and MIME type of the
    original. Enough for backends adding one signature to the PDF itself, not
    for services returning several signatures or a different file type.
    """
    if not is_latest(original):
        # Would undo the changes of the newer version
        raise OutdatedFileError()

    signed_file = create_file(
        document=original.document,
        user=user,
        group=group,
        name=original.name,
        content=ContentFile(content, name=original.name),
        mime_type=original.mime_type,
        size=len(content),
    )

    embedded = pdf.last_signature(content)
    signature = models.Signature.objects.create(
        signed_file=signed_file,
        signature_request=signature_request,
        # A stamp may technically be a signature, e.g. a qualified seal
        kind=(
            signature_request.kind
            if signature_request
            else models.SignatureKind.SIGNATURE
        ),
        signature_type=signature_type,
        signer_name=embedded.signer_name or "",
        signed_at=embedded.signed_at or timezone.now(),
        signature_hash=hashlib.sha256(signature).hexdigest(),
        created_by_user=user,
        created_by_group=group,
        modified_by_user=user,
        modified_by_group=group,
    )

    # Copy all signatures which were contained in the previous version
    # into the new one including the just created signature.
    signed_file.contained_signatures.add(
        *original.contained_signatures.all(), signature
    )

    if signature_request:
        signature_request.status = models.SignatureRequest.Status.DONE
        signature_request.prepared_content = None

    return signature

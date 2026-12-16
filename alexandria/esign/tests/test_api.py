from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from alexandria.esign import api
from alexandria.esign.backends.base import SignatureProviderError
from alexandria.esign.models import Signature, SignatureRequest
from alexandria.esign.tests.backends import FakeBackend


@pytest.mark.django_db
def test_stamp_file(file_factory):
    file = file_factory(mime_type="application/pdf")

    signature = api.stamp_file(file, user="system", group="admin")

    assert signature.kind == Signature.Kind.STAMP
    assert signature.signature_request.status == SignatureRequest.Status.DONE
    assert signature.signature_request.created_by_user == "system"


@pytest.mark.django_db
def test_stamp_file_blocked(signature_request_factory):
    running = signature_request_factory(status=SignatureRequest.Status.REQUESTED)

    with pytest.raises(api.SignatureInProgressError):
        api.stamp_file(running.source_file, user="system", group="admin")


@pytest.mark.django_db
@pytest.mark.parametrize(
    "file_kwargs,group",
    [
        ({"mime_type": "text/plain"}, "admin"),
        # Not enabled at the backend
        ({"mime_type": "application/pdf"}, "other"),
    ],
)
def test_stamp_file_rejected(file_factory, file_kwargs, group):
    file = file_factory(**file_kwargs)

    with pytest.raises(ValidationError):
        api.stamp_file(file, user="system", group=group)

    assert not SignatureRequest.objects.exists()


@pytest.mark.django_db
def test_store_outdated_file(document_factory, file_factory):
    document = document_factory()
    old = file_factory(document=document, mime_type="application/pdf")
    file_factory(document=document, mime_type="application/pdf")

    with pytest.raises(api.OutdatedFileError):
        api.store_signed_file(
            old, b"%PDF", b"sig", "qualified", user="admin", group="admin"
        )


@pytest.mark.django_db
def test_end_expired_request_ignores_running(signature_request_factory):
    running = signature_request_factory(
        status=SignatureRequest.Status.REQUESTED,
        timeout=timezone.now() + timedelta(minutes=1),
    )

    api.end_expired_request(running)

    running.refresh_from_db()
    assert running.status == SignatureRequest.Status.REQUESTED


@pytest.mark.django_db
def test_poll_finished_in_the_meantime(signature_request_factory):
    signature_request = signature_request_factory(
        status=SignatureRequest.Status.REQUESTED
    )
    # e.g. finished by a concurrent poll
    SignatureRequest.objects.filter(pk=signature_request.pk).update(
        status=SignatureRequest.Status.DONE
    )

    result = api.poll_signature_request(signature_request)

    assert result is signature_request


@pytest.mark.django_db
@pytest.mark.parametrize(
    "error,expected_status",
    [
        # Not available right now, the next poll retries
        (SignatureProviderError(), SignatureRequest.Status.REQUESTED),
        # Polling again would fail the same way
        (ValueError(), SignatureRequest.Status.FAILED),
    ],
)
def test_poll_error(mocker, signature_request_factory, error, expected_status):
    signature_request = signature_request_factory(
        status=SignatureRequest.Status.REQUESTED, prepared_content=b"%PDF"
    )

    def poll(request):
        # Partial changes of the failed poll are rolled back
        Signature.objects.create(
            signed_file=request.source_file,
            signature_request=request,
            signature_type=Signature.Type.QUALIFIED,
            signed_at=timezone.now(),
            signature_hash="hash",
        )
        raise error

    mocker.patch.object(FakeBackend, "poll_signature", side_effect=poll)

    if isinstance(error, SignatureProviderError):
        with pytest.raises(SignatureProviderError):
            api.poll_signature_request(signature_request)
    else:
        api.poll_signature_request(signature_request)

    signature_request.refresh_from_db()
    assert signature_request.status == expected_status
    assert not Signature.objects.exists()
    # Kept while it may still finish
    assert (signature_request.prepared_content is None) == (
        expected_status == SignatureRequest.Status.FAILED
    )


@pytest.mark.django_db
def test_queryset_building_blocks(signature_factory, signature_request_factory):
    signature = signature_factory()
    signature_factory()
    own = signature_request_factory(created_by_user="host", created_by_group="org")
    signature_request_factory()

    assert list(Signature.objects.for_documents([signature.signed_file.document])) == [
        signature
    ]
    assert list(Signature.objects.for_files([signature.signed_file])) == [signature]
    assert list(SignatureRequest.objects.created_by("host", "org")) == [own]

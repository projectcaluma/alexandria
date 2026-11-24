from datetime import timedelta

import pytest
from django.db import IntegrityError
from django.urls import reverse
from django.utils import timezone
from rest_framework.status import HTTP_200_OK, HTTP_201_CREATED, HTTP_400_BAD_REQUEST

from alexandria.core.models import File
from alexandria.esign.models import Signature, SignatureRequest
from alexandria.esign.tests.backends import FakeBackend
from alexandria.esign.tests.helpers import create_signature_request


@pytest.mark.django_db
def test_create_signature_request(admin_client, file_factory):
    file = file_factory(mime_type="application/pdf")

    response = create_signature_request(admin_client, file)

    assert response.status_code == HTTP_201_CREATED, response.json()
    attributes = response.json()["data"]["attributes"]
    assert attributes["kind"] == "signature"
    assert attributes["status"] == SignatureRequest.Status.REQUESTED
    assert attributes["action-url"] == "https://signing.example.com/fake-ref"

    request = SignatureRequest.objects.get()
    assert request.source_file == file
    assert request.provider_reference == "fake-ref"
    assert request.created_by_user == "admin"


@pytest.mark.django_db
@pytest.mark.parametrize("stamp_type", ["timestamp", "qualified"])
def test_stamp(admin_client, file_factory, mocker, stamp_type):
    # The type depends on the provider, e.g. a timestamp or a qualified seal
    mocker.patch.object(FakeBackend, "stamp_type", stamp_type)
    file = file_factory(mime_type="application/pdf")

    response = create_signature_request(admin_client, file, "stamp")

    # Finished right away
    assert response.status_code == HTTP_201_CREATED, response.json()
    data = response.json()["data"]
    assert data["attributes"]["status"] == "done"
    assert data["attributes"]["signature-type"] == stamp_type
    signature = Signature.objects.get()
    assert signature.kind == Signature.Kind.STAMP
    assert signature.signature_request.kind == SignatureRequest.Kind.STAMP
    assert signature.signature_request.source_file == file
    assert signature.created_by_user == "admin"


@pytest.mark.django_db
def test_create_ignores_client_group(admin_client, file_factory):
    file = file_factory(mime_type="application/pdf")
    # Signing in the name of someone else
    response = create_signature_request(
        admin_client,
        file,
        **{"created-by-group": "other", "created-by-user": "someone-else"},
    )

    assert response.status_code == HTTP_201_CREATED, response.json()
    signature_request = SignatureRequest.objects.get()
    assert signature_request.created_by_group == "admin"
    assert signature_request.created_by_user == "admin"


@pytest.mark.django_db
@pytest.mark.parametrize("kind", ["signature", "stamp"])
@pytest.mark.parametrize(
    "file_kwargs,outdated",
    [
        ({"mime_type": "image/png"}, False),
        ({"variant": File.Variant.THUMBNAIL, "mime_type": "application/pdf"}, False),
        # Only the latest version can be signed, the signed file becomes the
        # newest version and would undo the changes of the newer one
        ({"mime_type": "application/pdf"}, True),
    ],
)
def test_create_rejects_invalid_file(
    admin_client, file_factory, kind, file_kwargs, outdated
):
    file = file_factory(**file_kwargs)
    if outdated:
        file_factory(document=file.document, mime_type="application/pdf")

    response = create_signature_request(admin_client, file, kind)

    assert response.status_code == HTTP_400_BAD_REQUEST
    assert not SignatureRequest.objects.exists()


@pytest.mark.django_db
def test_file_types_of_backend(admin_client, file_factory, mocker):
    # e.g. a provider signing the whole file and returning a signed PDF
    mocker.patch.object(FakeBackend, "signable_mime_types", ("text/plain",))
    file = file_factory(mime_type="text/plain")

    response = create_signature_request(admin_client, file)
    document = admin_client.get(reverse("document-detail", args=[file.document.pk]))

    assert response.status_code == HTTP_201_CREATED, response.json()
    assert document.json()["data"]["attributes"]["can-sign"] is True
    assert document.json()["data"]["attributes"]["can-stamp"] is True


@pytest.mark.django_db
@pytest.mark.parametrize("kind", ["signature", "stamp"])
@pytest.mark.parametrize("backend", ["no-group", "none"])
def test_create_requires_enabled_group(
    admin_client, file_factory, mocker, settings, kind, backend
):
    if backend == "none":
        settings.ALEXANDRIA_ESIGN_BACKEND = None
    else:
        mocker.patch.object(FakeBackend, "enabled_groups", set())
    file = file_factory(mime_type="application/pdf")

    response = create_signature_request(admin_client, file, kind)
    document = admin_client.get(reverse("document-detail", args=[file.document.pk]))

    assert response.status_code == HTTP_400_BAD_REQUEST
    assert not SignatureRequest.objects.exists()
    assert document.json()["data"]["attributes"]["can-sign"] is False
    assert document.json()["data"]["attributes"]["can-stamp"] is False


@pytest.mark.django_db
def test_create_returns_own_running_request(admin_client, signature_request_factory):
    existing = signature_request_factory(status=SignatureRequest.Status.REQUESTED)

    response = create_signature_request(admin_client, existing.source_file)

    assert response.status_code == HTTP_200_OK, response.json()
    assert response.json()["data"]["id"] == str(existing.pk)
    assert SignatureRequest.objects.count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize(
    "kind,created_by_user,created_by_group,on_older_version",
    [
        ("signature", "someone-else", "admin", False),
        ("stamp", "someone-else", "admin", False),
        # Same user acting for another organisation
        ("signature", "admin", "other", False),
        # A stamp can't resume the own signature request
        ("stamp", "admin", "admin", False),
        # Finishing it would make the latest version outdated
        ("signature", "admin", "admin", True),
    ],
)
def test_running_request_blocks_document(
    admin_client,
    signature_request_factory,
    file_factory,
    kind,
    created_by_user,
    created_by_group,
    on_older_version,
):
    running = signature_request_factory(
        created_by_user=created_by_user,
        created_by_group=created_by_group,
        status=SignatureRequest.Status.REQUESTED,
        timeout=timezone.now() + timedelta(minutes=1),
    )
    file = running.source_file
    if on_older_version:
        file = file_factory(document=file.document, mime_type="application/pdf")

    response = create_signature_request(admin_client, file, kind)

    assert response.status_code == HTTP_400_BAD_REQUEST
    assert response.json()["errors"][0]["code"] == "signature_in_progress"
    assert SignatureRequest.objects.count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize(
    "kind,status,timeout_delta,expected_status",
    [
        ("signature", "timeout", None, "timeout"),
        ("stamp", "done", None, "done"),
        # Past the timeout, the final state is fetched by the cleanup task
        ("signature", "requested", timedelta(minutes=-1), "expired"),
    ],
)
def test_finished_request_does_not_block(
    admin_client,
    signature_request_factory,
    kind,
    status,
    timeout_delta,
    expected_status,
):
    previous = signature_request_factory(
        created_by_user="someone-else",
        status=status,
        timeout=timeout_delta and timezone.now() + timeout_delta,
    )

    response = create_signature_request(admin_client, previous.source_file, kind)

    assert response.status_code == HTTP_201_CREATED, response.json()
    previous.refresh_from_db()
    assert previous.status == expected_status


@pytest.mark.django_db
def test_concurrent_request(admin_client, file_factory, mocker):
    # Started by someone else between the check and creating it
    mocker.patch.object(SignatureRequest.objects, "create", side_effect=IntegrityError)
    file = file_factory(mime_type="application/pdf")

    response = create_signature_request(admin_client, file)

    assert response.status_code == HTTP_400_BAD_REQUEST
    assert response.json()["errors"][0]["code"] == "signature_in_progress"


@pytest.mark.django_db
def test_provider_error_ends_request(admin_client, file_factory, mocker):
    mocker.patch.object(FakeBackend, "request_signature", side_effect=ValueError)
    file = file_factory(mime_type="application/pdf")

    with pytest.raises(ValueError):
        create_signature_request(admin_client, file)

    # Does not block the document
    assert SignatureRequest.objects.get().status == SignatureRequest.Status.FAILED


@pytest.mark.django_db
@pytest.mark.parametrize(
    "status,timeout_delta,newer_version,expected_status",
    [
        ("requested", timedelta(minutes=1), False, "done"),
        ("rejected", timedelta(minutes=1), False, "rejected"),
        ("requested", timedelta(minutes=-1), False, "expired"),
        # New version while waiting for the confirmation
        ("requested", timedelta(minutes=1), True, "outdated"),
    ],
)
def test_retrieve_polls_active_request(
    admin_client,
    signature_request_factory,
    file_factory,
    status,
    timeout_delta,
    newer_version,
    expected_status,
):
    signature_request = signature_request_factory(
        status=status, timeout=timezone.now() + timeout_delta
    )
    if newer_version:
        file_factory(document=signature_request.source_file.document)

    response = admin_client.get(
        reverse("signaturerequest-detail", args=[signature_request.pk])
    )

    assert response.status_code == HTTP_200_OK
    assert response.json()["data"]["attributes"]["status"] == expected_status
    signature_request.refresh_from_db()
    assert signature_request.status == expected_status


@pytest.mark.django_db
def test_poll_signing_disabled(settings, admin_client, signature_request_factory):
    signature_request = signature_request_factory()
    settings.ALEXANDRIA_ESIGN_BACKEND = None

    response = admin_client.get(
        reverse("signaturerequest-detail", args=[signature_request.pk])
    )

    # Kept, continues once the backend is back
    assert response.status_code == HTTP_200_OK
    assert response.json()["data"]["attributes"]["status"] == "open"


@pytest.mark.django_db
def test_filter_signature_requests_by_document(
    admin_client, signature_request_factory, file_factory
):
    own = signature_request_factory()
    newer_version = file_factory(document=own.source_file.document)
    on_newer_version = signature_request_factory(source_file=newer_version)
    signature_request_factory()

    response = admin_client.get(
        reverse("signaturerequest-list"),
        {"filter[document]": str(own.source_file.document.pk)},
    )

    assert response.status_code == HTTP_200_OK
    assert {r["id"] for r in response.json()["data"]} == {
        str(own.pk),
        str(on_newer_version.pk),
    }


@pytest.mark.django_db
@pytest.mark.parametrize(
    "url_name", ["signaturerequest-list", "deepsignserviceaccount-list"]
)
def test_signing_requires_authentication(client, settings, url_name):
    # Anonymous write is enabled in development, signing needs a user anyway
    settings.REST_FRAMEWORK = {
        **settings.REST_FRAMEWORK,
        "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.AllowAny"],
    }

    response = client.post(reverse(url_name), {})

    assert response.status_code in (401, 403)

from datetime import timedelta

import pytest
from django.utils import timezone

from alexandria.esign import api, tasks
from alexandria.esign.backends.base import SignatureProviderError
from alexandria.esign.models import Signature, SignatureRequest
from alexandria.esign.tests.backends import FakeBackend


def _expired(signature_request_factory, minutes_ago=1, **kwargs):
    return signature_request_factory(
        status=SignatureRequest.Status.EXPIRED,
        timeout=timezone.now() - timedelta(minutes=minutes_ago),
        prepared_content=b"%PDF",
        **kwargs,
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    "status,timeout_delta,expected_status",
    [
        # Set to expired, then the final state is fetched
        (
            SignatureRequest.Status.REQUESTED,
            timedelta(minutes=-1),
            SignatureRequest.Status.TIMEOUT,
        ),
        (
            SignatureRequest.Status.EXPIRED,
            timedelta(minutes=-1),
            SignatureRequest.Status.TIMEOUT,
        ),
        (
            SignatureRequest.Status.REQUESTED,
            timedelta(minutes=1),
            SignatureRequest.Status.REQUESTED,
        ),
        (
            SignatureRequest.Status.DONE,
            timedelta(minutes=-1),
            SignatureRequest.Status.DONE,
        ),
    ],
)
def test_cleanup_expired_signature_requests(
    signature_request_factory, status, timeout_delta, expected_status
):
    signature_request = signature_request_factory(
        status=status, timeout=timezone.now() + timeout_delta
    )

    tasks.cleanup_expired_signature_requests()

    signature_request.refresh_from_db()
    assert signature_request.status == expected_status


@pytest.mark.django_db
def test_cleanup_skips_request_handled_by_poll(mocker, signature_request_factory):
    """A poll handling the request at the same time wins.

    The task lists the expired requests first, then locks each one with
    `select_for_update(skip_locked=True)`, still `expired`. If a poll locks
    or finishes the request in between, that query returns nothing and the
    task must not fetch the final state, otherwise the signature could be
    stored twice. Two concurrent sessions can't be simulated here, so the
    second query is mocked to return nothing.
    """
    signature_request = _expired(signature_request_factory)
    fetch = mocker.patch("alexandria.esign.api.fetch_final_state")
    mocker.patch.object(
        SignatureRequest.objects,
        "awaiting_final_check",
        side_effect=[
            SignatureRequest.objects.filter(pk=signature_request.pk),
            SignatureRequest.objects.none(),
        ],
    )

    tasks.cleanup_expired_signature_requests()

    fetch.assert_not_called()


@pytest.mark.django_db
def test_final_state_confirmed(mocker, signature_request_factory):
    signature_request = _expired(signature_request_factory)

    def confirmed(request):
        # The user confirmed after the timeout, e.g. after closing the browser
        Signature.objects.create(
            signed_file=request.source_file,
            signature_request=request,
            signature_type=Signature.Type.QUALIFIED,
            signed_at=timezone.now(),
            signature_hash="hash",
        )
        request.status = SignatureRequest.Status.DONE
        request.prepared_content = None

    mocker.patch.object(FakeBackend, "fetch_final_state", side_effect=confirmed)

    api.fetch_final_state(signature_request)

    signature_request.refresh_from_db()
    assert signature_request.status == SignatureRequest.Status.DONE
    assert signature_request.signatures.exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "error,minutes_ago,expected_status",
    [
        # Provider not available: retried by the next run
        (SignatureProviderError(), 1, SignatureRequest.Status.EXPIRED),
        # ... until `final_check_max_age` (10 minutes for the fake backend)
        (SignatureProviderError(), 11, SignatureRequest.Status.TIMEOUT),
        # Confirmed, but the document got a newer version since
        (api.OutdatedFileError(), 1, SignatureRequest.Status.OUTDATED),
        (ValueError(), 1, SignatureRequest.Status.TIMEOUT),
    ],
)
def test_final_state_error(
    mocker, signature_request_factory, error, minutes_ago, expected_status
):
    mocker.patch.object(FakeBackend, "fetch_final_state", side_effect=error)
    signature_request = _expired(signature_request_factory, minutes_ago=minutes_ago)

    api.fetch_final_state(signature_request)

    signature_request.refresh_from_db()
    assert signature_request.status == expected_status
    # Kept while it is retried, needed if the provider returns the signature
    assert (signature_request.prepared_content is None) == (
        expected_status != SignatureRequest.Status.EXPIRED
    )


@pytest.mark.django_db
def test_final_state_signing_disabled(settings, signature_request_factory):
    signature_request = _expired(signature_request_factory)
    settings.ALEXANDRIA_ESIGN_BACKEND = None

    api.fetch_final_state(signature_request)

    signature_request.refresh_from_db()
    assert signature_request.status == SignatureRequest.Status.TIMEOUT


@pytest.mark.django_db
def test_final_state_only_expired(signature_request_factory):
    signature_request = signature_request_factory(status=SignatureRequest.Status.DONE)

    api.fetch_final_state(signature_request)

    signature_request.refresh_from_db()
    assert signature_request.status == SignatureRequest.Status.DONE

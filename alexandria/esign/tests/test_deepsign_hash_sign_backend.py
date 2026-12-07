import base64
from datetime import timedelta
from io import BytesIO

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.core.files.base import ContentFile
from django.utils import timezone
from PIL import Image
from pyhanko.pdf_utils.reader import PdfFileReader
from rest_framework.exceptions import ValidationError

from alexandria.core.models import File
from alexandria.esign import pdf, pdf_hash_sign
from alexandria.esign.backends.base import SignatureProviderError
from alexandria.esign.backends.deepsign_hash_sign import DeepSignHashSignBackend
from alexandria.esign.backends.local import SIGNER_NAME
from alexandria.esign.dev import example_stamp_data
from alexandria.esign.models import Signature, SignatureRequest
from alexandria.esign.tests.helpers import (
    data_file,
    encrypted_pdf,
    sign_digest,
    timestamp_token,
)

TOKEN_URL = "https://deepsign.example.com/token"
GATEWAY_URL = "https://deepsign.example.com/gateway"
SIGN_URL = "https://deepsign.example.com/sign"


@pytest.fixture(autouse=True)
def deepsign_api(settings, requests_mock):
    settings.ALEXANDRIA_DEEPSIGN_TOKEN_URL = TOKEN_URL
    settings.ALEXANDRIA_DEEPSIGN_GATEWAY_URL = GATEWAY_URL
    settings.ALEXANDRIA_DEEPSIGN_SIGN_URL = SIGN_URL
    settings.ALEXANDRIA_DEEPSIGN_SIGNATURE_BYTES_RESERVED = 16384
    settings.ALEXANDRIA_DEEPSIGN_STAMP_DATA_FUNCTION = None
    settings.ALEXANDRIA_DEEPSIGN_PERSON_REF_FUNCTION = (
        "alexandria.esign.backends.deepsign_hash_sign.default_person_ref"
    )
    requests_mock.post(TOKEN_URL, json={"access_token": "token", "expires_in": 900})
    requests_mock.post(
        f"{GATEWAY_URL}/persons/register", json={"personIdentityUid": "identity"}
    )
    requests_mock.post(
        f"{SIGN_URL}/service/hash/sign",
        json={"hashKey": "hash-key", "signStatus": "in-progress"},
    )
    return requests_mock


@pytest.fixture
def started_request(
    signature_request_factory, pdf_file, deep_sign_service_account, deepsign_api
):
    signature_request = signature_request_factory(
        source_file=pdf_file, created_by_user="admin", created_by_group="admin"
    )
    DeepSignHashSignBackend().request_signature(signature_request)
    signature_request.save()
    return signature_request


def _mock_status(deepsign_api, status, signature=None):
    body = {"signStatus": status}
    if signature:
        body["signatureData"] = {
            "signatures": [{"signature": base64.b64encode(signature).decode()}]
        }
    deepsign_api.get(f"{SIGN_URL}/service/hash/hash-key/status", json=body)


@pytest.mark.django_db
def test_start(started_request, deepsign_api):
    assert started_request.status == SignatureRequest.Status.REQUESTED
    assert started_request.signature_type == SignatureRequest.Type.QUALIFIED
    assert started_request.provider_reference == "hash-key"
    assert started_request.provider_status == "in-progress"
    assert started_request.timeout > timezone.now()
    assert started_request.prepared_content

    sign_body = deepsign_api.request_history[-1].json()
    digest = pdf_hash_sign.deserialize_digest(started_request.provider_data["digest"])
    assert (
        sign_body["hashes"][0]["digestValue"]
        == base64.b64encode(digest.document_digest).decode()
    )
    assert sign_body["signatureMode"] == "qualified"
    assert sign_body["didIdentityId"] == "identity"
    assert sign_body["documentName"] == "decision.pdf"

    register_body = deepsign_api.request_history[1].json()
    assert register_body == {"personRef": "alexandria-admin"}


@pytest.mark.django_db
def test_start_registration_required(
    signature_request_factory, deep_sign_service_account, deepsign_api
):
    deepsign_api.post(
        f"{GATEWAY_URL}/persons/register",
        json={"registrationDeepLink": "https://deepid.example.com/register"},
    )
    signature_request = signature_request_factory(created_by_group="admin")

    DeepSignHashSignBackend().request_signature(signature_request)

    assert signature_request.status == SignatureRequest.Status.REGISTRATION_REQUIRED
    assert signature_request.action_url == "https://deepid.example.com/register"
    assert not signature_request.is_active


def person_ref(user, group):
    return {"admin": f"ebauso-test-{group}-uuid"}.get(user)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "user,expected", [("admin", "ebauso-test-admin-uuid"), ("other", None)]
)
def test_person_ref_function(
    settings,
    signature_request_factory,
    pdf_file,
    deep_sign_service_account,
    deepsign_api,
    user,
    expected,
):
    settings.ALEXANDRIA_DEEPSIGN_PERSON_REF_FUNCTION = (
        "alexandria.esign.tests.test_deepsign_hash_sign_backend.person_ref"
    )
    signature_request = signature_request_factory(
        source_file=pdf_file, created_by_user=user, created_by_group="admin"
    )

    if expected:
        DeepSignHashSignBackend().request_signature(signature_request)
        register_body = deepsign_api.request_history[1].json()
        assert register_body == {"personRef": expected}
    else:
        # No stable id for the user, signing is not possible
        with pytest.raises(SignatureProviderError):
            DeepSignHashSignBackend().request_signature(signature_request)
        assert not any(
            "persons/register" in r.url for r in deepsign_api.request_history
        )


@pytest.mark.django_db
def test_poll_signed(started_request, deepsign_api):
    digest = pdf_hash_sign.deserialize_digest(started_request.provider_data["digest"])
    signature = sign_digest(digest.document_digest)
    _mock_status(deepsign_api, "signed", signature)

    DeepSignHashSignBackend().poll_signature(started_request)

    assert started_request.status == SignatureRequest.Status.DONE
    assert started_request.prepared_content is None

    result = Signature.objects.get()
    assert result.signature_request == started_request
    assert result.signature_type == Signature.Type.QUALIFIED
    assert result.signer_name == SIGNER_NAME

    signed_file = result.signed_file
    assert signed_file != started_request.source_file
    assert signed_file.document == started_request.source_file.document
    assert signed_file.variant == File.Variant.ORIGINAL
    assert signed_file.name == "decision.pdf"
    assert pdf.last_signature(signed_file.content.read()).signer_name == (SIGNER_NAME)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "provider_status,timeout_delta,expected_status",
    [
        ("in-progress", timedelta(minutes=1), SignatureRequest.Status.REQUESTED),
        ("rejected", timedelta(minutes=1), SignatureRequest.Status.REJECTED),
    ],
)
def test_poll(
    started_request, deepsign_api, provider_status, timeout_delta, expected_status
):
    _mock_status(deepsign_api, provider_status)
    started_request.timeout = timezone.now() + timeout_delta

    DeepSignHashSignBackend().poll_signature(started_request)

    assert started_request.status == expected_status
    assert started_request.provider_status == provider_status
    assert (started_request.prepared_content is None) == (not started_request.is_active)
    assert not Signature.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "mock_kwargs",
    [
        {"json": {"signStatus": "in-progress"}},
        # Unknown to DeepSign, e.g. no longer kept
        {"status_code": 404},
    ],
)
def test_fetch_final_state_not_signed(started_request, deepsign_api, mock_kwargs):
    deepsign_api.get(f"{SIGN_URL}/service/hash/hash-key/status", **mock_kwargs)
    started_request.status = SignatureRequest.Status.EXPIRED

    DeepSignHashSignBackend().fetch_final_state(started_request)

    assert started_request.status == SignatureRequest.Status.TIMEOUT
    assert started_request.prepared_content is None


@pytest.mark.django_db
def test_fetch_final_state_signed_in_the_meantime(started_request, deepsign_api):
    digest = pdf_hash_sign.deserialize_digest(started_request.provider_data["digest"])
    _mock_status(deepsign_api, "signed", sign_digest(digest.document_digest))
    started_request.status = SignatureRequest.Status.EXPIRED

    DeepSignHashSignBackend().fetch_final_state(started_request)

    assert started_request.status == SignatureRequest.Status.DONE
    assert Signature.objects.exists()


@pytest.mark.django_db
def test_fetch_final_state_provider_error(started_request, deepsign_api):
    deepsign_api.get(f"{SIGN_URL}/service/hash/hash-key/status", status_code=503)
    started_request.status = SignatureRequest.Status.EXPIRED

    # Retried by the cleanup task, see `api.fetch_final_state`
    with pytest.raises(SignatureProviderError):
        DeepSignHashSignBackend().fetch_final_state(started_request)


def test_final_check_max_age(settings):
    settings.ALEXANDRIA_DEEPSIGN_FINAL_CHECK_MAX_AGE_SECONDS = 60

    assert DeepSignHashSignBackend().final_check_max_age == timedelta(minutes=1)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "make_content,message",
    [
        (
            lambda content: data_file("pyhanko/minimal-hybrid-xref.pdf"),
            "outdated format",
        ),
        (encrypted_pdf, "protected"),
        (lambda content: b"not a pdf", "can't be signed"),
    ],
)
def test_start_unsignable_pdf(
    signature_request_factory,
    file_factory,
    pdf_content,
    deep_sign_service_account,
    deepsign_api,
    make_content,
    message,
):
    file = file_factory(
        mime_type="application/pdf",
        content=ContentFile(make_content(pdf_content), name="decision.pdf"),
    )
    signature_request = signature_request_factory(
        source_file=file, created_by_group="admin"
    )

    with pytest.raises(ValidationError, match=message):
        DeepSignHashSignBackend().request_signature(signature_request)

    assert not any(
        "service/hash/sign" in request.url for request in deepsign_api.request_history
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    "url,mock_kwargs",
    [
        (f"{SIGN_URL}/service/hash/sign", {"status_code": 500}),
        (f"{SIGN_URL}/service/hash/sign", {"text": "no json"}),
        # No `hashKey`
        (f"{SIGN_URL}/service/hash/sign", {"json": {"signStatus": "in-progress"}}),
        (TOKEN_URL, {"status_code": 401}),
        # Neither `personIdentityUid` nor `registrationDeepLink`
        (f"{GATEWAY_URL}/persons/register", {"json": {}}),
    ],
)
def test_start_provider_error(
    signature_request_factory,
    pdf_file,
    deep_sign_service_account,
    deepsign_api,
    url,
    mock_kwargs,
):
    deepsign_api.post(url, **mock_kwargs)
    signature_request = signature_request_factory(source_file=pdf_file)

    with pytest.raises(SignatureProviderError):
        DeepSignHashSignBackend().request_signature(signature_request)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "setting",
    [
        "ALEXANDRIA_DEEPSIGN_TOKEN_URL",
        "ALEXANDRIA_DEEPSIGN_GATEWAY_URL",
        "ALEXANDRIA_DEEPSIGN_SIGN_URL",
    ],
)
def test_start_missing_setting(
    signature_request_factory, deep_sign_service_account, settings, setting
):
    setattr(settings, setting, "")
    signature_request = signature_request_factory(created_by_group="admin")

    with pytest.raises(ImproperlyConfigured, match=setting):
        DeepSignHashSignBackend().request_signature(signature_request)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "mock_kwargs",
    [
        {"json": {"signStatus": "signed"}},
        # Unknown to DeepSign
        {"status_code": 404},
    ],
)
def test_poll_provider_error(started_request, deepsign_api, mock_kwargs):
    deepsign_api.get(f"{SIGN_URL}/service/hash/hash-key/status", **mock_kwargs)

    with pytest.raises(SignatureProviderError):
        DeepSignHashSignBackend().poll_signature(started_request)


@pytest.mark.django_db
def test_access_token_is_reused(started_request, deepsign_api):
    _mock_status(deepsign_api, "in-progress")

    DeepSignHashSignBackend().poll_signature(started_request)
    DeepSignHashSignBackend().poll_signature(started_request)

    token_requests = [r for r in deepsign_api.request_history if r.url == TOKEN_URL]
    assert len(token_requests) == 1
    assert token_requests[0].text and "grant_type=password" in token_requests[0].text


def _stamp(signature_request_factory, file, data=None):
    signature_request = signature_request_factory(
        source_file=file, kind=SignatureRequest.Kind.STAMP
    )
    DeepSignHashSignBackend().stamp(signature_request, data=data or {})
    return signature_request.signatures.get()


def _stamp_response(crls=()):
    """Timestamp the digest DeepSign receives, like the real API."""

    def callback(request, context):
        digest = base64.b64decode(request.json()["hashes"][0]["digestValue"])
        return {
            "hashKey": "hash-key",
            "signStatus": "signed",
            "signatureData": {
                "signatures": [
                    {"signature": base64.b64encode(timestamp_token(digest)).decode()}
                ],
                "crls": list(crls),
            },
        }

    return callback


@pytest.mark.django_db
def test_stamp(
    pdf_file, deep_sign_service_account, deepsign_api, signature_request_factory
):
    deepsign_api.post(f"{SIGN_URL}/service/hash/sign", json=_stamp_response())

    result = _stamp(signature_request_factory, pdf_file)

    sign_body = deepsign_api.request_history[-1].json()
    assert sign_body["signatureMode"] == "timestamp"
    assert "didIdentityId" not in sign_body
    # No DeepID identity needed
    assert not any("persons/register" in r.url for r in deepsign_api.request_history)

    assert result.signature_type == Signature.Type.TIMESTAMP
    assert result.kind == Signature.Kind.STAMP
    assert result.signature_request.status == SignatureRequest.Status.DONE
    assert result.created_by_user == "admin"
    assert result.signed_file != pdf_file
    assert result.signed_file.document == pdf_file.document
    stamped = result.signed_file.content.read()
    embedded = PdfFileReader(BytesIO(stamped)).embedded_signatures[-1]
    assert embedded.sig_object_type == "/DocTimeStamp"
    assert pdf.last_signature(stamped).signer_name == SIGNER_NAME


@pytest.mark.django_db
def test_stamp_polls_status(
    mocker, pdf_file, deep_sign_service_account, deepsign_api, signature_request_factory
):
    sleep = mocker.patch("alexandria.esign.backends.deepsign_hash_sign.time.sleep")
    signed = {}

    def sign_callback(request, context):
        signed.update(_stamp_response()(request, context))
        return {"hashKey": "hash-key", "signStatus": "in-progress"}

    deepsign_api.post(f"{SIGN_URL}/service/hash/sign", json=sign_callback)
    deepsign_api.get(
        f"{SIGN_URL}/service/hash/hash-key/status", json=lambda *_args: signed
    )

    result = _stamp(signature_request_factory, pdf_file)

    assert result.signature_type == Signature.Type.TIMESTAMP
    assert sleep.call_count == 1


@pytest.mark.django_db
@pytest.mark.parametrize(
    "sign_response",
    [
        {"hashKey": "hash-key", "signStatus": "rejected"},
        {"signStatus": "in-progress"},
        # Invalid revocation info
        _stamp_response(crls=["a"]),
    ],
)
def test_stamp_provider_error(
    mocker,
    pdf_file,
    deep_sign_service_account,
    deepsign_api,
    sign_response,
    signature_request_factory,
):
    mocker.patch("alexandria.esign.backends.deepsign_hash_sign.time.sleep")
    deepsign_api.post(f"{SIGN_URL}/service/hash/sign", json=sign_response)

    with pytest.raises(SignatureProviderError):
        _stamp(signature_request_factory, pdf_file)

    assert not Signature.objects.exists()


@pytest.mark.django_db
def test_stamp_status_never_signed(
    mocker, pdf_file, deep_sign_service_account, deepsign_api, signature_request_factory
):
    sleep = mocker.patch("alexandria.esign.backends.deepsign_hash_sign.time.sleep")
    _mock_status(deepsign_api, "in-progress")

    with pytest.raises(SignatureProviderError):
        _stamp(signature_request_factory, pdf_file)

    assert sleep.call_count == 5


@pytest.mark.django_db
def test_stamp_with_image(
    pdf_file, deep_sign_service_account, deepsign_api, signature_request_factory
):
    deepsign_api.post(f"{SIGN_URL}/service/hash/sign", json=_stamp_response())
    image = BytesIO()
    Image.new("RGB", (60, 40), (0, 128, 0)).save(image, format="PNG")

    result = _stamp(
        signature_request_factory,
        pdf_file,
        data={"image": image.getvalue(), "text": "17.11.2026"},
    )

    reader = PdfFileReader(BytesIO(result.signed_file.content.read()))
    stamp = reader.embedded_signatures[-1]
    assert stamp.sig_object_type == "/DocTimeStamp"
    # Visible at the configured position, covered by the timestamp
    assert [float(v) for v in stamp.sig_field["/Rect"]] == [415, 722, 565, 812]
    assert "/N" in stamp.sig_field["/AP"]
    # Long-term validation info
    assert len(reader.root["/DSS"]["/Certs"]) == 1


def stamp_data(file, user, group):
    return {"image": example_stamp_data(file, user, group)["image"], "text": group}


@pytest.mark.django_db
def test_stamp_data_function(
    settings,
    pdf_file,
    deep_sign_service_account,
    deepsign_api,
    signature_request_factory,
):
    settings.ALEXANDRIA_DEEPSIGN_STAMP_DATA_FUNCTION = (
        "alexandria.esign.tests.test_deepsign_hash_sign_backend.stamp_data"
    )
    deepsign_api.post(f"{SIGN_URL}/service/hash/sign", json=_stamp_response())

    result = _stamp(signature_request_factory, pdf_file)

    stamp = PdfFileReader(
        BytesIO(result.signed_file.content.read())
    ).embedded_signatures[-1]
    assert [float(v) for v in stamp.sig_field["/Rect"]] == [415, 722, 565, 812]


@pytest.mark.django_db
def test_embedding_failure_ends_request(started_request):
    # e.g. bigger than the reserved space
    started_request.prepared_content = b"not a prepared pdf"
    started_request.provider_data = {
        "digest": {
            "document_digest": "",
            "reserved_region_start": 0,
            "reserved_region_end": 1,
        }
    }

    DeepSignHashSignBackend()._finish(
        started_request,
        {"signatureData": {"signatures": [{"signature": "c2ln"}]}},
    )

    assert started_request.status == SignatureRequest.Status.FAILED
    assert started_request.prepared_content is None
    assert not Signature.objects.exists()

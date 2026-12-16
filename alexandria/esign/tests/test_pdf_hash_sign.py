from io import BytesIO

import pytest
from PIL import Image
from pyhanko.pdf_utils.reader import PdfFileReader
from pyhanko.sign.diff_analysis import ModificationLevel
from pyhanko.sign.validation import validate_pdf_signature, validate_pdf_timestamp
from pyhanko_certvalidator import ValidationContext

from alexandria.esign import pdf, pdf_hash_sign
from alexandria.esign.backends.local import SIGNER_NAME
from alexandria.esign.tests.helpers import (
    data_file,
    encrypted_pdf,
    sign_digest,
    signer,
    timestamp_token,
)

BYTES_RESERVED = 16384


def test_prepare_and_finish(pdf_content):
    prepared = pdf_hash_sign.prepare(pdf_content, bytes_reserved=BYTES_RESERVED)

    # State survives the round trip through the database
    digest = pdf_hash_sign.deserialize_digest(
        pdf_hash_sign.serialize_digest(prepared.digest)
    )
    assert digest == prepared.digest

    signed = pdf_hash_sign.finish(
        prepared.content, digest, sign_digest(digest.document_digest)
    )

    assert signed.startswith(pdf_content)
    embedded = pdf.last_signature(signed)
    assert embedded.signer_name == SIGNER_NAME
    assert embedded.signed_at is not None

    # A second signature gets a new field, the first stays unchanged
    second = pdf_hash_sign.prepare(signed, bytes_reserved=BYTES_RESERVED)
    signed_twice = pdf_hash_sign.finish(
        second.content, second.digest, sign_digest(second.digest.document_digest)
    )
    assert signed_twice.startswith(signed)


def _stamp_image():
    output = BytesIO()
    Image.new("RGBA", (60, 40), (0, 128, 0, 255)).save(output, format="PNG")
    return output.getvalue()


@pytest.mark.parametrize("visible", [False, True])
def test_timestamp(pdf_content, visible):
    prepared = pdf_hash_sign.prepare(pdf_content, bytes_reserved=BYTES_RESERVED)
    signed = pdf_hash_sign.finish(
        prepared.content, prepared.digest, sign_digest(prepared.digest.document_digest)
    )
    box = (400, 700, 560, 800)
    appearance = (
        pdf_hash_sign.StampAppearance(
            box=box, image=_stamp_image(), text="17.11.2026 100%"
        )
        if visible
        else None
    )

    stamped = pdf_hash_sign.timestamp(
        signed,
        bytes_reserved=BYTES_RESERVED,
        request_token=timestamp_token,
        appearance=appearance,
    )

    assert stamped.startswith(signed)
    reader = PdfFileReader(BytesIO(stamped))
    stamp = reader.embedded_signatures[-1]
    # A timestamp token must not be embedded as CMS signature
    assert stamp.sig_object_type == "/DocTimeStamp"
    assert stamp.sig_object["/SubFilter"] == "/ETSI.RFC3161"
    if visible:
        # The timestamp field has the stamp as appearance
        assert [float(v) for v in stamp.sig_field["/Rect"]] == list(box)
        assert "/N" in stamp.sig_field["/AP"]

    context = ValidationContext(
        trust_roots=[signer().signing_cert], allow_fetching=False
    )
    stamp_status = validate_pdf_timestamp(stamp, validation_context=context)
    assert stamp_status.intact and stamp_status.valid
    status = validate_pdf_signature(reader.embedded_signatures[0], context)
    # A new signature field is an allowed change after a signature
    assert status.intact and status.valid
    assert status.modification_level <= ModificationLevel.FORM_FILLING

    embedded = pdf.last_signature(stamped)
    assert embedded.signer_name == SIGNER_NAME
    assert embedded.signed_at is not None


def test_add_validation_info(pdf_content):
    cert = signer().signing_cert.dump()

    result = pdf_hash_sign.add_validation_info(pdf_content, certs=[cert])

    assert result.startswith(pdf_content)
    dss = PdfFileReader(BytesIO(result)).root["/DSS"]
    assert len(dss["/Certs"]) == 1


def test_timestamp_certificates():
    token = timestamp_token(bytes(64))

    assert pdf_hash_sign.timestamp_certificates(token) == [signer().signing_cert.dump()]


@pytest.mark.parametrize("sign", ["prepare", "timestamp"])
@pytest.mark.parametrize(
    "make_content,error",
    [
        # Hybrid cross-reference sections can't be parsed unambiguously,
        # files from pyHanko's tests
        (
            lambda content: data_file("pyhanko/minimal-hybrid-xref.pdf"),
            pdf_hash_sign.HybridXrefPdfError,
        ),
        (
            lambda content: data_file("pyhanko/minimal-hybrid-xref-mswordstyle.pdf"),
            pdf_hash_sign.HybridXrefPdfError,
        ),
        (
            encrypted_pdf,
            pdf_hash_sign.EncryptedPdfError,
        ),
        (lambda content: b"not a pdf", pdf_hash_sign.UnsignablePdfError),
    ],
)
def test_unsignable_pdf(pdf_content, sign, make_content, error):
    kwargs = {"request_token": timestamp_token} if sign == "timestamp" else {}

    with pytest.raises(error):
        getattr(pdf_hash_sign, sign)(
            make_content(pdf_content),
            bytes_reserved=BYTES_RESERVED,
            **kwargs,
        )

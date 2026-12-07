"""Hash signing helpers based on pyHanko, for providers that sign a digest.

The PDF is hashed here, the provider only gets the digest and returns a CMS
signature or a RFC 3161 timestamp token, which is embedded into the PDF.
Providers that take the whole PDF and return it signed don't need this.

Interrupted signing: the signer certificate is only known once the provider
returned the signature, so the PDF is prepared with reserved space for the
signature, the digest is sent to the provider, and the returned CMS signature
is embedded later. See
https://docs.pyhanko.eu/en/latest/lib-guide/signing.html#interrupted-signing-when-the-signer-s-certificate-is-not-known-a-priori

Document timestamps are added in one go by `timestamp`.
"""

import asyncio
import base64
import logging
from collections.abc import Callable
from dataclasses import dataclass
from io import BytesIO

from asgiref.sync import async_to_sync
from asn1crypto import cms, crl, ocsp
from asn1crypto.x509 import Certificate
from django.utils.translation import gettext as _
from PIL import Image
from pyhanko.pdf_utils import generic, layout
from pyhanko.pdf_utils.images import PdfImage
from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
from pyhanko.pdf_utils.misc import PdfReadError
from pyhanko.sign import signers
from pyhanko.sign.fields import SigFieldSpec, SigSeedSubFilter, append_signature_field
from pyhanko.sign.general import SigningError
from pyhanko.sign.signers.pdf_byterange import PreparedByteRangeDigest
from pyhanko.sign.signers.pdf_cms import ExternalSigner
from pyhanko.sign.signers.pdf_signer import PdfTBSDocument
from pyhanko.sign.timestamps import TimeStamper
from pyhanko.sign.validation.dss import DocumentSecurityStore
from pyhanko.stamp import TextStampStyle
from rest_framework.exceptions import ValidationError

from alexandria.esign import pdf

log = logging.getLogger(__name__)

DIGEST_ALGORITHM = "sha512"


class UnsignablePdfError(Exception):
    """The PDF can't be read or signed, e.g. it is broken."""


class HybridXrefPdfError(UnsignablePdfError):
    """The PDF has hybrid cross-reference sections.

    They can't be parsed unambiguously, pyHanko only signs them when parsing
    leniently, which also skips other checks. Signing ambiguous documents
    defeats the purpose, see
    https://docs.pyhanko.eu/en/latest/faq.html
    """


class EncryptedPdfError(UnsignablePdfError):
    """The PDF is encrypted, signing it is not supported (permissions)."""


def validation_error(error: UnsignablePdfError) -> ValidationError:
    """Return the validation error telling the user why the PDF can't be signed.

    For backends using this module. The request ends as `failed` (see
    `api.start_signature_request`).
    """
    if isinstance(error, HybridXrefPdfError):
        return ValidationError(
            _(
                "This PDF uses an outdated format and can't be signed. Save it "
                'as PDF again, e.g. with "Print to PDF", and upload it.'
            )
        )
    if isinstance(error, EncryptedPdfError):
        return ValidationError(
            _(
                "This PDF is protected and can't be signed. Remove the "
                "protection and upload it again."
            )
        )
    log.warning("PDF can't be signed: %s", error.__cause__)
    return ValidationError(_("This PDF can't be signed."))


def _writer(content: bytes) -> IncrementalPdfFileWriter:
    """Open the PDF for an incremental update, strictly parsed."""
    try:
        writer = IncrementalPdfFileWriter(BytesIO(content))
    except PdfReadError as e:
        raise UnsignablePdfError() from e
    if writer.prev.encrypted:
        raise EncryptedPdfError()
    if writer.prev.xrefs.hybrid_xrefs_present:
        raise HybridXrefPdfError()
    return writer


@dataclass
class PreparedPdf:
    digest: PreparedByteRangeDigest
    content: bytes


def prepare(content: bytes, bytes_reserved: int) -> PreparedPdf:
    """Add an empty signature field to the PDF and compute its digest.

    `bytes_reserved` must be big enough for the CMS signature returned by the
    provider, including certificates and revocation info.
    """
    writer = _writer(content)
    pdf_signer = signers.PdfSigner(
        signers.PdfSignatureMetadata(
            field_name=pdf.new_field_name(writer.prev),
            md_algorithm=DIGEST_ALGORITHM,
            subfilter=SigSeedSubFilter.PADES,
        ),
        # The signer certificate is not known yet. The signature value is a
        # placeholder, the real signature is embedded in `finish`.
        signer=ExternalSigner(
            signing_cert=None, cert_registry=None, signature_value=bytes(512)
        ),
    )
    try:
        digest, _tbs_document, output = async_to_sync(
            pdf_signer.async_digest_doc_for_signing
        )(writer, bytes_reserved=bytes_reserved)
    except (PdfReadError, SigningError) as e:
        raise UnsignablePdfError() from e
    return PreparedPdf(digest=digest, content=output.getvalue())


def serialize_digest(digest: PreparedByteRangeDigest) -> dict:
    return {
        "document_digest": base64.b64encode(digest.document_digest).decode("ascii"),
        "reserved_region_start": digest.reserved_region_start,
        "reserved_region_end": digest.reserved_region_end,
    }


def deserialize_digest(data: dict) -> PreparedByteRangeDigest:
    return PreparedByteRangeDigest(
        document_digest=base64.b64decode(data["document_digest"]),
        reserved_region_start=data["reserved_region_start"],
        reserved_region_end=data["reserved_region_end"],
    )


def finish(
    prepared_content: bytes, digest: PreparedByteRangeDigest, signature: bytes
) -> bytes:
    """Embed the DER encoded CMS `signature` into the prepared PDF."""
    output = BytesIO(prepared_content)
    PdfTBSDocument.finish_signing(output, digest, signature)
    return output.getvalue()


class _CallbackTimeStamper(TimeStamper):
    """Timestamp source for pyHanko that calls a function instead of a TSA.

    pyHanko adds document timestamps with a `TimeStamper`. Its own
    implementation sends the digest to a timestamp authority (TSA) URL with
    the RFC 3161 protocol. Backends often have no such URL: a provider
    returns the token through its own API, the local backend creates it
    itself. So pyHanko asks this class, which passes the digest to the
    backend's `request_token` and gets back the DER encoded RFC 3161
    timestamp token.
    """

    def __init__(self, request_token: Callable[[bytes], bytes]):
        super().__init__()
        self._request_token = request_token

    async def async_timestamp(self, message_digest, md_algorithm):
        # The callback is blocking (HTTP), keep it out of the event loop
        token = await asyncio.to_thread(self._request_token, message_digest)
        return cms.ContentInfo.load(token)


# Top right corner of an A4 page, `(x1, y1, x2, y2)` in PDF points
DEFAULT_STAMP_BOX = (415, 722, 565, 812)


@dataclass
class StampAppearance:
    """Visible stamp, `box` is `(x1, y1, x2, y2)` in PDF points from the
    bottom left corner of page `page`."""

    box: tuple[float, float, float, float]
    image: bytes | None = None
    text: str | None = None
    page: int = 0
    opacity: float = 0.6


def _add_visible_field(writer, field_name: str, appearance: StampAppearance):
    """Create the timestamp field with the stamp as its appearance.

    A new signature field with appearance is an allowed change after earlier
    signatures. A separate annotation or drawing into the page content would
    make them report "document modified after signing".
    """
    x1, y1, x2, y2 = appearance.box
    append_signature_field(
        writer,
        SigFieldSpec(
            sig_field_name=field_name, on_page=appearance.page, box=appearance.box
        ),
    )
    style = TextStampStyle(
        # Interpolated by pyhanko, a literal `%` has to be escaped
        stamp_text=(appearance.text or "").replace("%", "%%"),
        background=(
            PdfImage(Image.open(BytesIO(appearance.image)))
            if appearance.image
            else None
        ),
        background_opacity=appearance.opacity,
        border_width=0,
    )
    stamp = style.create_stamp(
        writer, layout.BoxConstraints(width=x2 - x1, height=y2 - y1), text_params={}
    )
    field = next(
        ref.get_object()
        for ref in writer.root["/AcroForm"]["/Fields"]
        if ref.get_object().get("/T") == field_name
    )
    field["/AP"] = generic.DictionaryObject({generic.pdf_name("/N"): stamp.register()})


def timestamp(
    content: bytes,
    bytes_reserved: int,
    request_token: Callable[[bytes], bytes],
    appearance: StampAppearance | None = None,
) -> bytes:
    """Add a document timestamp (stamp) to the PDF.

    A RFC 3161 timestamp token is no CMS signature, it has to be embedded as
    `/DocTimeStamp` with subfilter `/ETSI.RFC3161`, otherwise validators
    reject it. `request_token` receives the SHA-512 document digest and
    returns the DER encoded timestamp token.

    With `appearance`, the timestamp field shows the stamp, the timestamp
    covers it.
    """
    writer = _writer(content)
    field_name = pdf.new_field_name(writer.prev)
    if appearance:
        _add_visible_field(writer, field_name, appearance)

    stamper = signers.PdfTimeStamper(
        timestamper=_CallbackTimeStamper(request_token), field_name=field_name
    )
    try:
        output = async_to_sync(stamper.async_timestamp_pdf)(
            writer, DIGEST_ALGORITHM, bytes_reserved=bytes_reserved
        )
    except (PdfReadError, SigningError) as e:
        raise UnsignablePdfError() from e
    return output.getvalue()


def add_validation_info(
    content: bytes,
    certs: list[bytes] = (),
    ocsps: list[bytes] = (),
    crls: list[bytes] = (),
) -> bytes:
    """Store certificates and revocation info in the PDF (DSS).

    Long-term validation (LTV): validators can still check the signatures
    after the certificates expired or the revocation services are offline.
    Values are DER encoded.
    """
    output = BytesIO(content)
    DocumentSecurityStore.add_dss(
        output,
        sig_contents=None,
        certs=[Certificate.load(c) for c in certs],
        ocsps=[ocsp.OCSPResponse.load(o) for o in ocsps],
        crls=[crl.CertificateList.load(c) for c in crls],
    )
    return output.getvalue()


def timestamp_certificates(token: bytes) -> list[bytes]:
    """Return the DER encoded certificates embedded in a timestamp token."""
    signed_data = cms.ContentInfo.load(token)["content"]
    return [cert.chosen.dump() for cert in signed_data["certificates"] or []]

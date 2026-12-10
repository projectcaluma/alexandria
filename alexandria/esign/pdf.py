"""Read signatures embedded in PDFs."""

from dataclasses import dataclass
from datetime import datetime
from io import BytesIO

from pyhanko.pdf_utils.reader import PdfFileReader


@dataclass
class EmbeddedSignature:
    signer_name: str | None
    signed_at: datetime | None


def new_field_name(reader: PdfFileReader) -> str:
    """Return a signature field name that does not exist in the PDF yet."""
    existing = {sig.field_name for sig in reader.embedded_signatures}
    index = len(existing) + 1
    while f"Signature{index}" in existing:  # pragma: no cover
        index += 1
    return f"Signature{index}"


def last_signature(content: bytes) -> EmbeddedSignature:
    """Return signer and signing time of the last signature in the PDF."""
    signature = PdfFileReader(BytesIO(content)).embedded_signatures[-1]
    if signature.sig_object_type == "/DocTimeStamp":
        # Signed by the timestamp authority, the time is in the token
        tst_info = signature.signed_data["encap_content_info"]["content"].parsed
        signed_at = tst_info["gen_time"].native
    else:
        signed_at = signature.self_reported_timestamp
    return EmbeddedSignature(
        signer_name=signature.signer_cert.subject.native.get("common_name"),
        signed_at=signed_at,
    )

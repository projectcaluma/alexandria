import pytest
from django.core.files.base import ContentFile


@pytest.fixture
def pdf_content(testfile):
    return testfile("pdf-test-en.pdf").read_bytes()


@pytest.fixture
def pdf_file(file_factory, pdf_content):
    return file_factory(
        name="decision.pdf",
        mime_type="application/pdf",
        content=ContentFile(pdf_content, name="decision.pdf"),
    )

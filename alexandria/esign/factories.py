from django.utils import timezone
from factory import Faker, LazyFunction, SubFactory, post_generation

from alexandria.core.factories import BaseFactory, FileFactory

from . import models


class SignatureRequestFactory(BaseFactory):
    source_file = SubFactory(FileFactory, mime_type="application/pdf")

    class Meta:
        model = models.SignatureRequest


class SignatureFactory(BaseFactory):
    signed_file = SubFactory(FileFactory, mime_type="application/pdf")
    signature_type = models.Signature.Type.QUALIFIED
    signer_name = Faker("name")
    signed_at = LazyFunction(timezone.now)
    signature_hash = Faker("sha256")

    @post_generation
    def containing_files(self, create, extracted, **kwargs):
        # Like `api.store_signed_file`, the new version contains the signature
        if create:
            self.containing_files.add(*(extracted or [self.signed_file]))

    class Meta:
        model = models.Signature
        skip_postgeneration_save = True


class DeepSignServiceAccountFactory(BaseFactory):
    group = "admin"
    account_id = Faker("uuid4")
    username = Faker("user_name")
    password = Faker("password")
    connected_at = LazyFunction(timezone.now)

    class Meta:
        model = models.DeepSignServiceAccount
        django_get_or_create = ("group",)

# Alexandria

[![Build Status](https://github.com/projectcaluma/alexandria/workflows/Tests/badge.svg)](https://github.com/projectcaluma/alexandria/actions?query=workflow%3ATests)
[![Coverage](https://img.shields.io/badge/coverage-100%25-brightgreen.svg)](https://github.com/projectcaluma/alexandria/blob/master/pyproject.toml#L107)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![License: GPL-3.0-or-later](https://img.shields.io/github/license/projectcaluma/alexandria)](https://spdx.org/licenses/GPL-3.0-or-later.html)

Our goal is to implement an external document management service to hold and provide uploaded documents.
Documents can be uploaded and, depending on user access, managed by internal as well as external users.

The goal is NOT to re implement a complex [DMS](https://en.wikipedia.org/wiki/Document_management_system) but rather to have a simple and user-friendly way of managing documents with different permissions.

All User Interface interactions should be as simple as possible and easily understandable.

[Original RFC that led to alexandria](docs/original_alexandria_rfc.md)

## Getting started

### Installation

**Requirements**

- docker
- docker-compose

After installing and configuring those, download [compose.yml](https://raw.githubusercontent.com/projectcaluma/alexandria/refs/heads/main/compose.yaml) and run the following commands:

```bash
# only needs to be run once
echo UID=$UID > .env

docker compose up -d
```

You can now access the api at [http://localhost:8000/api/v1/](http://localhost:8000/api/v1/).

### Example data

To load a set of categories run the following command:

```bash
make load_example_data
```

### Usage

If alexandria is installed as a package you can use [PYTHON_API](PYTHON_API.md) for interacting with the models in an easier way.

Various additional features can be configured:

- Storage: Store uploaded content in S3, locally or anywhere else with [django-storages](https://github.com/jschneier/django-storages).

- Thumbnails: Generate small preview images for the uploaded content with [preview-generator](https://github.com/algoo/preview-generator). Package required by preview-generator must be handled by yourself when using Alexandria as a package.

- [ClamAV](https://www.clamav.net/): Virus scanning with ClamAV of uploaded content before it is saved to storage.

- [Document Merge Service](https://github.com/adfinis/document-merge-service): Conversion of DOCX/ODT files to pdf through Alexandria. Creates a new Document and File for the converted DOCX/ODT.

- WebDAV: Edit DOCX/ODT while directly saving to Alexandria storage.

- File content search: Search through the text content of uploaded data, such as PDF, DOCX or images. Alexandria extracts content with [Apache Tika](https://tika.apache.org/) and makes it searchable through [full text search](https://docs.djangoproject.com/en/dev/ref/contrib/postgres/search/). Currently only English, German, French, Italian are configured.

### Allowed mime types

Each category defines which files may be uploaded into it with its
`allowed_mime_types` field. It maps an allowed mime type to the list of file
extensions that are allowed for it:

```json
{
  "application/pdf": null,
  "text/plain": ["ili", "txt"]
}
```

- A `null` or empty list allows any file extension for that mime type, e.g.
  `application/pdf` above accepts both `document.pdf` and `document.PDF`.
- An empty object (`{}`, the default) allows all mime types and therefore all
  files.
- Extensions are written without a leading dot and are compared case
  insensitively.

Both the mime type and the file extension are validated when a file is uploaded
and when a document is moved to another category. The mime type of an upload
must additionally be detectable by Python's `mimetypes` module - see [Custom
mime types](#custom-mime-types-optional) for types it does not know out of the
box.

### Configuration

Alexandria is a [12factor app](https://12factor.net/) which means that configuration is stored in environment variables.
Different environment variable types are explained at [django-environ](https://github.com/joke2k/django-environ#supported-types).

Additional authorization and validation of the models is handled by [DGAP](https://github.com/adfinis/django-generic-api-permissions/?tab=readme-ov-file#usage---for-people-deploying-a-dgap-equipped-app).

Below is the list of configuration options which are available. Minimal example is available in [docker-compose.yml](docker-compose.yml)

#### Django configuration

- `SECRET_KEY`: A secret key used for cryptography. This needs to be a random string of a certain length. See [more](https://docs.djangoproject.com/en/2.1/ref/settings/#std:setting-SECRET_KEY).
- `ALLOWED_HOSTS`: A list of hosts/domains your service will be served from. See [more](https://docs.djangoproject.com/en/2.1/ref/settings/#allowed-hosts).
- `DATABASE_ENGINE`: Database backend to use. See [more](https://docs.djangoproject.com/en/2.1/ref/settings/#std:setting-DATABASE-ENGINE). (default: django.db.backends.postgresql)
- `DATABASE_HOST`: Host to use when connecting to database (default: localhost)
- `DATABASE_PORT`: Port to use when connecting to database (default: 5432)
- `DATABASE_NAME`: Name of database to use (default: alexandria)
- `DATABASE_USER`: Username to use when connecting to the database (default: alexandria)
- `DATABASE_PASSWORD`: Password to use when connecting to database

#### Authentication configuration

- `OIDC_OP_USER_ENDPOINT`: Userinfo endpoint for OIDC
- `OIDC_VERIFY_SSL`: Set to `false` if you want to disable verifying SSL certs. Useful for development
- `OIDC_DRF_AUTH_BACKEND`: Overwrite the default authentication backend with your own
- `ALEXANDRIA_OIDC_USER_FACTORY`: Overwrite the default user with your own
- `ALEXANDRIA_CREATED_BY_USER_PROPERTY`: Overwrite the default user property which is used for `..._by_user` (default: username)
- `ALEXANDRIA_CREATED_BY_GROUP_PROPERTY`: Overwrite the default group property which is used for `..._by_group` (default: group)
- `ALEXANDRIA_GET_USER_AND_GROUP_FUNCTION`: Overwrite the import string if further configuration how user and group are determined is needed.

#### Authorization configurations (optional)

- `ALEXANDRIA_VISIBILITY_CLASSES`: Comma-separated list of [DGAP](https://github.com/adfinis/django-generic-api-permissions/?tab=readme-ov-file#visibilities) classes that define visibility for all models. For signatures see [Digital signatures](#digital-signatures-optional).
- `ALEXANDRIA_PERMISSION_CLASSES`: Comma-separated list of [DGAP](https://github.com/adfinis/django-generic-api-permissions/?tab=readme-ov-file#permissions) classes that define permissions for all models
- Data validation configuration
  - `ALEXANDRIA_VALIDATION_CLASSES`: Comma-separated list of [DGAP](https://github.com/adfinis/django-generic-api-permissions/?tab=readme-ov-file#data-validation) classes that define custom validations. A default base class is used for file validation. Extend `AlexandriaValidator` for own validations.

#### Thumbnail configuration (optional)

- `ALEXANDRIA_ENABLE_THUMBNAIL_GENERATION`: Set to `false` to disable thumbnail generation
  - Check the docker-compose file for an example on how to set up generation with s3 hooks
- `ALEXANDRIA_THUMBNAIL_WIDTH`: Width of generated thumbnails
- `ALEXANDRIA_THUMBNAIL_HEIGHT`: Height of generated thumbnails
- `ALEXANDRIA_ENABLE_CHECKSUM`: Set to `false` to disable file checksums. Checksums are calculated after upload to allow later verification (not implemented in Alexandria)

#### PDF version (optional)

- `ALEXANDRIA_MIN_PDF_VERSION`: Minimum acceptable PDF version required

#### Custom mime types (optional)

- `ALEXANDRIA_CUSTOM_MIME_TYPES`: Mime types that are not known by Python's
  [`mimetypes`](https://docs.python.org/3/library/mimetypes.html) module, mapping
  a mime type to its file extensions (default: `application/vnd.ms-outlook=msg`)
  - Format: `text/plain=ili,itf;application/vnd.ms-outlook=msg`
  - Uploads of a file whose extension is unknown are rejected so any mime type
    used in a category's `allowed_mime_types` must be detectable
  - They are registered as non-standard types, therefore own code must use
    non-strict lookups to detect them, e.g. `mimetypes.guess_type(name, strict=False)`

#### Storage configuration (optional)

Storage backends are configured globally. The storable object bears information on the encryption status allowing the ORM appropriate handling of the data.

- `ALEXANDRIA_FILE_STORAGE`: Set the backend for file uploads. [django-storages](https://github.com/jschneier/django-storages) is available (default: `alexandria.storages.backends.s3.S3Storage`)

Encryption:

- `ALEXANDRIA_ENABLE_AT_REST_ENCRYPTION`: Set to `true` to enable at-rest encryption of files (enabling this causes an error unless `ALEXANDRIA_ENCRYPTRION_METHOD` is set to a supported method)
- `ALEXANDRIA_ENCRYPTION_METHOD`: Define encryption method that is applied to uploaded objects. Available values depend on storage backend's capabilities (default: `None`)
  - available methods
    - None: no at-rest encryption
    - `ssec-global`: encrypt all files with the same key (requires: `ALEXANDRIA_FILE_STORAGE`: `alexandria.storages.backends.s3.S3Storage`)

Supported backends:

- `FileSystemStorage`: files are stored to the `MEDIA_ROOT` directory
- `S3Storage`: files are uploaded to the S3 object storage configured accordingly

  required configuations:

  - `ALEXANDRIA_S3_ACCESS_KEY`: identity
  - `ALEXANDRIA_S3_SECRET_KEY`: password to authorize identity
  - `ALEXANDRIA_S3_ENDPOINT_URL`: the url of the service
  - `ALEXANDRIA_S3_BUCKET_NAME`: the bucket name of the storage to access objects in path notation (not subdomain)

  The development setup features a [Garage](https://garagehq.deuxfleurs.fr/) service, implementing the S3 protocol.
  Its configuration lives in `garage.toml`. Garage supports SSE-C without TLS, so no certificate is needed in development.

#### ClamAV (optional)

- `ALEXANDRIA_CLAMD_ENABLED`: Set this to `True` to enable ClamAV (virus scanner).
- `ALEXANDRIA_CLAMD_TCP_SOCKET`: ClamAV service socket
- `ALEXANDRIA_CLAMD_TCP_ADDR`: ClamAV service address

#### [Document Merge Service](https://github.com/adfinis/document-merge-service) (optional)

- `ALEXANDRIA_ENABLE_PDF_CONVERSION`: Set this to `True` to enable the pdf conversion endpoint.
- `ALEXANDRIA_DMS_URL`: URL where the document merge service is running

Since v10, the document merge service delegates the PDF conversion to a [Gotenberg](https://gotenberg.dev/) sidecar (see `compose.yaml`).

#### WebDAV (optional)

- `ALEXANDRIA_USE_MANABI`: Set to `true` to enable WebDAV via Manabi
- `ALEXANDRIA_MANABI_DAV_URL_PATH`: Set the path segement where WebDAV is being served
- `ALEXANDRIA_MANABI_ALLOWED_MIMETYPES`: List of which mime types can be served through WebDAV. (default: docx, xlsx)
- `ALEXANDRIA_MANABI_DAV_URI_SCHEMES`: Dictionary of which mime types will be mapped to which WebDAV URI scheme. (default: docx, xlsx for editing in MS Word / Excel)
- `ALEXANDRIA_MANABI_VERSION_CREATION_THRESHOLD_ENABLED`: If enabled, alexandria will create a new version of a file being edited via WebDAV every `n` seconds (see option below). Default is `False`.
- `ALEXANDRIA_MANABI_VERSION_CREATION_THRESHOLD_SECONDS`: Seconds after which a new version of a file being edited via WebDAV will be created. Default is `1800` (30 minutes).
- `MANABI_TOKEN_REFRESH_TIMEOUT`: Defines how often tokens are refreshed in seconds during an active WebDAV editing session. The default is `3600` (60 minutes). This is set to a relatively long timeout because since MS Word 2509, the server-sent lock timeout is ignored and re-locking is done after ~40 minutes, see [Microsoft Docs](https://learn.microsoft.com/en-us/answers/questions/5629856/webdav-lock-issues-with-ms-office-v2509-monthly-cu).
- `MANABI_TOKEN_ACTIVATE_TIMEOUT`: Maximum time in seconds from when a token is generated by Alexandria until it must be activated/used for the first time. This timeout should be kept short to minimize security risk. After this initial activation, tokens are kept alive via `MANABI_TOKEN_REFRESH_TIMEOUT`. Default is `600` (10 minutes).
- `MANABI_DEBUG`: Enables verbose logging for WebDAV.
- `MANABI_SHARED_KEY`: Can be generated with:

```py
import manabi

manabi.keygen()
```

If you want to enable WebDAV for e.g. MS Powerpoint files you can do that by configuring `ALEXANDRIA_MANABI_ALLOWED_MIMETYPES` and `ALEXANDRIA_MANABI_DAV_URI_SCHEMES`:

```py
ALEXANDRIA_MANABI_ALLOWED_MIMETYPES = [
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",  # New
]
ALEXANDRIA_MANABI_DAV_URI_SCHEMES = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "ms-word:ofe|u|",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "ms-excel:ofe|u|",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "ms-powerpoint:ofe|u|",  # New, see https://learn.microsoft.com/en-us/office/client-developer/office-uri-schemes for more information
}
```

#### Digital signatures (optional)

The `esign` module signs PDFs (e.g. QES via DeepSign) and stamps them (e.g. with a timestamp or a qualified seal, depending on the provider). Signed and stamped PDFs are stored as new version of the document. One signature provider is configured per deployment, the frontend doesn't know which one (enable it in ember-alexandria with `enableSignatures`). Which file types can be signed depends on the provider (`signable_mime_types` of the backend), the included ones sign PDFs.

Setup:

1. Add `alexandria.esign.apps.DefaultConfig` to `INSTALLED_APPS`, run its migrations and include `alexandria.esign.urls` next to `alexandria.core.urls`. Without the module, `can-sign`, `can-stamp`, `is-signed` and `is-stamped` on documents are always false.
2. Set `ALEXANDRIA_ESIGN_BACKEND` and the settings of the backend, see below.
3. Add the visibility classes, see [Signature visibility](#signature-visibility).
4. Handle the actions `sign` and `stamp` in your permission classes, see [Signature permissions](#signature-permissions).
5. Run the cleanup task periodically with Celery beat, see [Cleanup of expired requests](#cleanup-of-expired-requests).
6. Enable `enableSignatures` in ember-alexandria. The buttons can be hidden individually with `enableSignButton` and `enableStampButton`.

- `ALEXANDRIA_ESIGN_BACKEND`: Signature provider. Signing is disabled without one, existing signatures are still shown (default: none, in development `alexandria.esign.backends.local.LocalBackend`)
  - `alexandria.esign.backends.deepsign_hash_sign.DeepSignHashSignBackend`: DeepSign hash signing, qualified signatures confirmed in the DeepID app, stamps are timestamps, see [DeepSign (hash signing)](#deepsign-hash-signing)
  - `alexandria.esign.backends.local.LocalBackend`: Development only (requires `DEBUG`). Signs and stamps with a self-signed certificate, without confirmation. Validators report these signatures as untrusted.

Signing and stamping both start a signature request (`POST /api/v1/signature-requests` with a `source-file` relationship and `kind` set to `signature` or `stamp`). Stamps need no confirmation, so the response already has status `done`. The resulting signature resource (`/api/v1/signatures`, e.g. `?filter[document]=...`) links to the output version through its `signed-file` relationship. Signatures are only created by the backend and can't be changed. While a request on a document is not finished, no other signature or stamp can be started on it, since finishing creates a new version. A running request of the same user and group is returned instead. From Python (e.g. automated stamping), use the functions in [PYTHON_API.md](PYTHON_API.md#digital-signatures).

##### Stamping documents

Alexandria never stamps on its own. Users can stamp with the button in ember-alexandria, for automated stamping the host decides when. To stamp documents, e.g. all decisions once a process is finished:

1. Choose a mark for documents to be stamped. It only expresses the intent: setting it stamps nothing, and it is not removed after stamping.
2. Set it as `stampMark` in ember-alexandria (with `enableSignatures`). Its icon turns green once the document is stamped, stamped documents without the mark get a green `stamp` icon.
3. Stamp the marked documents from your code with `stamp_file` (see [PYTHON_API.md](PYTHON_API.md#stamp_file)), or with `POST /api/v1/signature-requests` and `kind` `stamp`.
4. Allow the action `stamp`, see [Signature permissions](#signature-permissions).

Whether a document is stamped is not a mark, it comes from the signatures: `is-stamped` on the document is true while a stamp is part of the latest version. A new version unrelated to signatures (replace, WebDAV, conversion) contains no stamp, so `is-stamped` becomes false again. Whether the mark can be removed after stamping is up to your permission classes.

##### Signature permissions

Signing and stamping are checked as object permission on the document with the actions `sign` and `stamp`, for every handler of `Document` in your permission classes. `can-sign` and `can-stamp` on the document reflect this, so the frontend hides the actions. The file must also be visible to the user.

Without permission classes, everyone who sees the file can sign and stamp. With an object permission handler for `Document`, it is called with these actions too, so it has to handle them. A handler that raises for unknown actions breaks every document response. A handler that ignores the action allows signing wherever it allows the request. Example, signing only in certain categories:

```python
from generic_permissions.permissions import object_permission_for

from alexandria.core.models import Document


class MyPermission:
    @object_permission_for(Document)
    def has_object_permission_for_document(
        self, request, document, action, *args, **kwargs
    ):
        if action == "sign":
            return document.category.slug in ("decisions", "contracts")
        if action == "stamp":
            return request.user.group == "secretariat"
        ...  # your existing rules for the other actions
```

##### Signature visibility

Without visibility classes for them, all signatures and signature requests are visible to every user, like any other model. Add these classes to `ALEXANDRIA_VISIBILITY_CLASSES` (development uses both by default):

- `alexandria.esign.visibilities.OwnSignatureRequestsVisibility`: Signature requests are only visible to the user and group that created them. They contain personal data like the registration link of the provider. The same user acting for another group is someone else, e.g. signs with the account of that group.
- `alexandria.esign.visibilities.SignatureFileVisibility`: Signatures are visible to everyone who sees the version they created (`signed_file`), according to your `File` visibility. The frontend shows the history of a document from these, including whether a signature is still part of the latest version.

To write your own rules instead, use the querysets of the models in your visibility class: `for_files(files)`, `for_documents(documents)` and `created_by(user, group)`, e.g. `queryset.for_files(self.filter_queryset_for_file(File.objects.all(), request))`. `alexandria.esign.visibilities.visible_files(request)` returns the files visible according to the configured `File` visibilities.

##### Cleanup of expired requests

Requests the frontend stopped polling are set to `expired` after their timeout. The Celery task `alexandria.esign.tasks.cleanup_expired_signature_requests` (see [Celery](#celery-optional)) then asks the provider for the final state, so a signature confirmed after the browser was closed is still stored. If the provider is not available, the task retries on its next runs, until the maximum age of the backend after the timeout. Run it periodically with Celery beat, e.g. every 10 minutes. Running Alexandria standalone, the beat schedule is included (`celery -A alexandria beat`, development runs it in the worker), set the interval with `ALEXANDRIA_ESIGN_CLEANUP_INTERVAL_SECONDS` (default: 600, in development 60). Embedding Alexandria, add it to your own beat schedule. Without it, expired requests are never finished. They don't block new requests either way.

##### Signature request states

States of a signature request (`status`) and when they change. A `Signature` itself never changes. The transitions happen in:

- start: `start_signature_request`, called by `POST /api/v1/signature-requests`, `stamp_file` or your own code
- poll: `poll_signature_request`, called by `GET /api/v1/signature-requests/{id}` (the frontend polls) or your own code
- cleanup task: `cleanup_expired_signature_requests`, see [Cleanup of expired requests](#cleanup-of-expired-requests)

```mermaid
stateDiagram-v2
    direction LR

    state "active, no other signature or stamp can be started on the document" as active {
        open --> requested: start, provider asked for the signature
        requested --> requested: poll, not confirmed yet or provider not available
    }

    state result <<choice>>

    [*] --> open: start
    open --> done: start, stamp returned
    open --> failed: start, provider error
    open --> registration_required: start, signer not registered

    requested --> result: poll, provider answered
    requested --> failed: poll, unexpected error
    active --> outdated: poll, document has a newer version
    active --> expired: timeout passed
    expired --> expired: cleanup task, provider not available
    expired --> result: cleanup task, provider answered
    expired --> timeout: cleanup task, not signed or past the maximum age

    result --> done: signed
    result --> rejected: signer rejected
    result --> failed: signature not embeddable
    result --> outdated: signed, but document has a newer version
```

- States outside the box don't block the document, `expired` included.
- `expired` is set once the timeout passed, by the next poll, by a new start on the same file or by the cleanup task. `open` expires too if the process dies while waiting for the provider (after 10 minutes).
- If the provider is not available, the cleanup task retries on its next runs until the maximum age of the backend, then the request ends with `timeout`. It also ends with `timeout` if the signer didn't confirm, the provider doesn't know the request, signing was disabled or the final check failed unexpectedly.
- Providers that sign without confirmation can answer during start already, the request then goes from `requested` to the result right away.
- A poll keeps the state while the provider is not available. Any other error during a poll ends the request with `failed`.
- If signing was disabled, a poll keeps the state, the request continues once a backend is configured again.
- After `registration_required`, the user registers and starts a new request.

##### Switching the signature provider in development

1. Development uses the local provider by default. For DeepSign, set `ALEXANDRIA_ESIGN_BACKEND=alexandria.esign.backends.deepsign_hash_sign.DeepSignHashSignBackend` in `.env` together with the partner credentials and URLs of the DeepCloud integration environment (`ALEXANDRIA_DEEPSIGN_PARTNER_CLIENT_ID`, `ALEXANDRIA_DEEPSIGN_PARTNER_CLIENT_SECRET`, `ALEXANDRIA_DEEPSIGN_CONNECTION_URL`, `ALEXANDRIA_DEEPSIGN_TOKEN_URL`, `ALEXANDRIA_DEEPSIGN_GATEWAY_URL`, `ALEXANDRIA_DEEPSIGN_SIGN_URL`, `ALEXANDRIA_DEEPSIGN_CALLBACK_URL`). Remove the line to use the local provider again.
2. Restart the backend: `docker compose up -d alexandria` (or restart your `docker compose run` session)
3. DeepSign only: connect a service account for your group (dev auth: `dev-group`, or `secondary-group` with the token `secondary-group`), see [DeepSign (hash signing)](#deepsign-hash-signing). The local provider is enabled for every group.
4. Reload the frontend (`enableSignatures` is enabled in the ember-alexandria dummy app)

Existing signatures and requests stay, they are not tied to the provider.

##### DeepSign (hash signing)

Each group (organisation) connects its own DeepSign service account: `POST /api/v1/deepsign-service-accounts` returns the `connection-url`, DeepSign then sends the credentials to `/api/v1/deepsign/callback`. Connecting replaces the account the group signs with, so allow it only for admins of the group with a permission for `DeepSignServiceAccount` in `ALEXANDRIA_PERMISSION_CLASSES`. Without one, every member of the group can connect it. Both endpoints return 404 unless DeepSign is the configured backend.

- `ALEXANDRIA_ESIGN_ENCRYPTION_KEY`: Fernet key to encrypt the stored DeepSign credentials. Required to connect service accounts, generate with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. Changing it makes stored credentials unreadable.
- `ALEXANDRIA_DEEPSIGN_PARTNER_CLIENT_ID` / `ALEXANDRIA_DEEPSIGN_PARTNER_CLIENT_SECRET`: Partner credentials issued by DeepCloud
- `ALEXANDRIA_DEEPSIGN_CONNECTION_URL`: DeepBox third party connection URL, provided by DeepCloud
- `ALEXANDRIA_DEEPSIGN_CALLBACK_URL`: Public URL of `/api/v1/deepsign/callback`
- `ALEXANDRIA_DEEPSIGN_CALLBACK_REDIRECT_URL`: Where the browser is redirected to after connecting (default: `/`)
- `ALEXANDRIA_DEEPSIGN_TOKEN_URL`, `ALEXANDRIA_DEEPSIGN_GATEWAY_URL`, `ALEXANDRIA_DEEPSIGN_SIGN_URL`: DeepSign API URLs, provided by DeepCloud
- `ALEXANDRIA_DEEPSIGN_JURISDICTION`: `zertes` (default) or `eidas`
- `ALEXANDRIA_DEEPSIGN_PERSON_REF_FUNCTION`: Function `(user, group) -> str` returning the DeepID person reference of the signer (default: `alexandria-<username>`, for development). DeepSign links the reference to the person's DeepID once registered, so it must be unique per deployment and stage and always belong to the same person, e.g. `ebauso-prod-<stable id of the person>`, not a user id that can be reused after a database reset. Signing fails for users it returns nothing for.
- `ALEXANDRIA_DEEPSIGN_TIMEOUT_SECONDS`: Time to confirm a signature in the DeepID app (default: `150`)
- `ALEXANDRIA_DEEPSIGN_FINAL_CHECK_MAX_AGE_SECONDS`: How long the final state of an expired request is retried while DeepSign is not available (default: `3600`). DeepSign doesn't document how long it keeps the state of a hash signing request, requests unknown to DeepSign end right away.
- `ALEXANDRIA_DEEPSIGN_SIGNATURE_BYTES_RESERVED`: Space reserved in the PDF for the signature (default: `59898`)
- `ALEXANDRIA_DEEPSIGN_STAMP_DATA_FUNCTION`: Function `(file, user, group) -> {"image": bytes, "text": str}` returning the visible stamp, e.g. the stamp image of the municipality. Without it, stamps are invisible timestamps. Development default: `alexandria.esign.dev.example_stamp_data`
- `ALEXANDRIA_DEEPSIGN_STAMP_PAGE` / `ALEXANDRIA_DEEPSIGN_STAMP_BOX` / `ALEXANDRIA_DEEPSIGN_STAMP_OPACITY`: Position (page index, `x1,y1,x2,y2` in PDF points from the bottom left corner) and opacity of the visible stamp (default: top right corner of page 1, `0.6`)

#### File content search (optional)

- `ALEXANDRIA_ENABLE_CONTENT_SEARCH`: Set to `True` to enable file content extraction
- `ALEXANDRIA_ISO_639_TO_PSQL_SEARCH_CONFIG`: Mapping from language code from tika to django search vector language config. Also defines which languages are supported by the search. (default: `{"en":"english","de":"german","fr":"french","it":"italian"}`)
- `ALEXANDRIA_CONTENT_SEARCH_TYPE`: Django full text search type. (default: phrase)
- `TIKA_SERVER_URL`: URL of the Apache Tika server. (default: `http://tika:9998`)

#### Celery (optional)

For checksums and file content search [celery](https://docs.celeryq.dev) with a redis broker is used.

- `REDIS_HOST`: Redis host (default: redis)
- `REDIS_PORT`: Redis port (default: 6379)
- `REDIS_USER`: Redis user (default: default)
- `REDIS_PASSWORD`: Redis password (default: redis)
- `CELERY_BROKER_URL`: Broker url (default: `redis://{REDIS_USER}:{REDIS_PASSWORD}@{REDIS_HOST}:{REDIS_PORT}/0`)
- `CELERY_TASK_ACKS_LATE`: Tasks only are marked complete after finishing (default: True)
- `CELERY_TASK_SOFT_TIME_LIMIT`: Prevents task existing forever (default: 60)

> [!TIP]
> Alexandria no longer routes its tasks to specific queues itself. If you need
> to run Alexandria's tasks (e.g. `alexandria.core.tasks.set_content_vector`) on
> a dedicated queue, configure this in the consuming application via Celery's
> [`CELERY_TASK_ROUTES`](https://docs.celeryq.dev/en/stable/userguide/routing.html#routing-tasks)
> setting.
>
> Only when running Alexandria standalone, set the equivalent mapping via
> the `CELERY_TASK_ROUTES` environment variable as JSON string, e.g.
> `CELERY_TASK_ROUTES='{"alexandria.core.tasks.set_content_vector": {"queue": "tika"}}'`

#### Development

For development, you can also set the following environemnt variables to help you:

- `ALEXANDRIA_DEV_AUTH_BACKEND`: Set this to "true" to enable a fake auth backend that simulates an authenticated user. Requires `DEBUG` to be set to `True` as well. The user `dev` is in the groups `dev-group` and `secondary-group`. The token selects the active group: `Bearer secondary-group` acts as `secondary-group`, any other token as `dev-group`, e.g. to test signing with two groups.
- `DEBUG`: Set this to true for debugging during development. Never enable this in production, as it **will** leak sensitive information to the public if you do.

## Contributing

Look at our [contributing guidelines](CONTRIBUTING.md) to start with your first contribution.

## Maintainer's Handbook

Some notes for maintaining this project can be found in [the maintainer's handbook](MAINTAINING.md).

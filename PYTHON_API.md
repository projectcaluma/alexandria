# API Functions

Functions which make interacting with the models easier.

## `create_document_file`

Creates a document and file

### Parameters

- `user` The user creating the document and file.
- `group` The group creating the document and file.
- `category` models.Category,
- `document_title` Name of the document
- `file_name` Name of the file
- `file_content` File object
- `mime_type` File mime type
- `file_size` File size 
- `additional_document_attributes` A dictionary containing the optional fields for the document.
- `additional_file_attributes` A dictionary containing the optional fields for the file.

### Return

- A tuple containing the created document and file.

## `create_file`

Creates a file with thumbnail

### Parameters

- `document` The document associated with the file.
- `user` The user who created the file.
- `group` The group who created the file.
- `name` Name of the file
- `content` File object
- `mime_type` File mime type
- `size` File size
- `additional_attributes` Kwargs containing the optional fields for the file. 

### Return

- The created file object.

## Digital signatures

Functions in `alexandria.esign.api`. They apply the same rules as the API (only the latest original, of a file type the backend can sign, nothing else while a request on the document is not finished), but check neither visibility nor permissions.

### `stamp_file`

Stamps a file right away, e.g. in an automated process.

#### Parameters

- `file` The file to stamp, the latest original of its document.
- `user` The user stamping, stored as `created_by_user`.
- `group` The group stamping, its account at the provider is used.
- `data` Optional backend specific data, e.g. a visible stamp image.

#### Return

- The created signature, its `signed_file` is the stamped new version.

#### Raises

- `SignatureInProgressError` if a signature process on the document is not finished.
- `ValidationError` if the group is not configured for signing, the backend can't sign the file type or the file is not the latest version.
- Errors of the provider, e.g. `SignatureProviderError`. The signature request is set to `failed`.

### `start_signature_request`

Starts signing or stamping a file. Used by the API.

#### Parameters

- `file` The file to sign or stamp.
- `kind` `SignatureKind.SIGNATURE` or `SignatureKind.STAMP`.
- `user` The requesting user.
- `group` The group of the user, its account at the provider is used.
- `data` Optional backend specific data for stamps.

#### Return

- A tuple of the signature request and whether it was created. A running signature request of the same user and group is returned instead of creating a new one.

#### Raises

Same as `stamp_file`.

### `poll_signature_request`

Fetches the state of an active request from the provider and finishes the signature once it is confirmed.

#### Parameters

- `signature_request` The request to poll.

#### Return

- The updated signature request.

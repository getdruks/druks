---
title: "File and secret fields"
---

## UploadField

```python
class UploadField:
    field: Literal["upload"] = "upload"
    name: str
    label: str
    value: FileSummary | None = None
    accept: str = ""
    help_text: str = ""
    is_required: bool = False
```

Select **Choose a file** or drop a file on the row. The row shows its name, size and an image preview when available.

Pass a stored `druks.files.File` as `value` to satisfy `is_required=True`. An unchanged field sends nothing. **Replace** sends the new ID. **Remove** sends `null`, even after a replacement. Give optional route parameters a default.

`accept` filters the file picker, for example `"image/*"` or `".csv,.tsv"`. Check the file contents in the operation if your app depends on the format.

On submit the shell sends the bytes to `POST /api/apps/<app>/uploads`, which stores
them and answers with a `FileSummary`. The shell then submits `id` as the
field's value. The operation takes a plain string. In this example `Photo.image` is a [file field](/build/python/files).

```python
@router.post("/photos", operation_id="add_photo")
async def add_photo(photo: Annotated[str, Body(embed=True)]) -> None:
    await Photo.create(image=File(id=photo))
```

A `FileField` column takes a `File` and stores its id as a foreign key. The
database refuses an id that names no file.

Druks records the app and operator from the request. The upload limit is 25 MiB per file. A successful upload can remain stored if the operation fails.

## MultiUploadField

```python
class MultiUploadField:
    field: Literal["multi_upload"] = "multi_upload"
    name: str
    label: str
    value: list[FileSummary] = []
    accept: str = ""
    help_text: str = ""
    is_required: bool = False
```

Set `value` to a list of stored `druks.files.File` objects. A new selection replaces only the files chosen in the picker. **Remove** drops one file. The operation receives the remaining stored IDs first, then the new IDs.

`accept` has the same file-dialog filter syntax as
[`UploadField`](#uploadfield). It does not validate the bytes. `is_required=True`
requires at least one selected file. Clearing an optional list submits `[]`.

You can put the field in `Action.fields` and in `Form.fields`. For example, this
action collects photos before it calls the operation:

```python
ui.Action(
    label="Add photos",
    operation="add_photos",
    fields=[ui.MultiUploadField(name="photos", label="Photos", accept="image/*")],
)
```

On submit, the shell uploads each new file through `POST /api/apps/<app>/uploads`.
The same limit applies to each file. After all uploads
succeed, the shell sends `{"photos": ["file-id-1", "file-id-2"]}` to the
operation. Its parameter is `photos: Annotated[list[str], Body(embed=True)]`.

If an upload fails, the shell marks the field in error and does not call the
operation. It keeps the selected files for correction or another attempt.
Files from successful uploads remain stored even if a later upload fails.
After a successful submit, the shell clears the selection.

## SecretField

```python
class SecretField:
    field: Literal["secret"] = "secret"
    name: str
    label: str
    help_text: str = ""
    is_required: bool = False
```

```python
ui.SecretField(name="token", label="Access token", help_text="From your account settings.")
```

A secret has no initial `value`. The shell masks the input, clears it after success and hides error text that could expose it. The route receives plain text. Use `EncryptedTextField` from `druks.db.fields` for a record secret or a `Secret` in `AppSettings` for an app credential.

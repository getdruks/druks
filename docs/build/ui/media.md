---
title: "Images and files"
---

## Image

```python
class Image:
    block: Literal["image"] = "image"
    url: str
    alternative_text: str
    caption: str = ""
```

Give `alternative_text` a nonblank description. The dashboard displays it if the image fails to load.

## Video

```python
class Video:
    block: Literal["video"] = "video"
    url: str
    title: str
```

Use an MP4 file and a nonblank `title` for screen readers. The browser loads metadata before playback and shows its own controls. Browsers without playback support, Slack and Teams show a link.

## Files

```python
class FileSummary:
    id: str
    name: str
    content_type: str
    size: int
    url: str

class Files:
    block: Literal["files"] = "files"
    title: str = ""
    files: list[FileSummary] = []
```

`files` accepts [stored files](/build/python/files) as `druks.files.File` objects. Druks reads the name, media type,
and size from the file record. It derives `url` from the id. A download of the file then
always uses the platform route.

The shell previews an image. Every file gets a download through
`/api/files/{id}`, which keeps the platform's own authentication.

## ImageGallery

```python
class ImageGallery:
    block: Literal["image_gallery"] = "image_gallery"
    title: str = ""
    images: list[Image] = []
```

## Thumbnails

`GET /api/files/{file_id}/thumbnail` requires access to the file. Druks creates a PNG of up to 88 × 88 pixels on the first request. A deleted file or a file without a preview returns 404.
